import json
import logging
from contextlib import asynccontextmanager
import os
from datetime import datetime, timedelta, timezone
from typing import Optional
from dotenv import load_dotenv

load_dotenv()

import jwt
from fastapi import BackgroundTasks, FastAPI, APIRouter, Depends, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from starlette.requests import Request

from api.auth import load_secret_key, verify_configured_credentials
from models.jobs import ACTIVE, JobStopped, transition
from models.db import JobEvent, init_db, get_db, ScrapedPage, ScrapeJob, ScheduledScrape
from workers.tasks import dispatch_scrape, DispatchError, app as celery_app
from models import db as database
from pipeline import store
from redbeat.schedulers import ensure_conf
from scheduler.manager import upsert_beat_entry, remove_beat_entry, schedule_cron
from pipeline.export import pages_to_csv, pages_to_json, pages_to_markdown, upload_csv_to_s3
from scraper.security import validate_public_http_url
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SECRET_KEY = load_secret_key()
ALGORITHM = "HS256"
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:3000")

@asynccontextmanager
async def lifespan(app):
    init_db()
    yield


limiter = Limiter(key_func=get_remote_address)
app = FastAPI(
    lifespan=lifespan,
    title="Portfolio Scraper API",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

allowed_origins = list(
    {
        origin
        for origin in [
            FRONTEND_ORIGIN,
            "http://localhost:3000",
            f"https://{os.getenv('VERCEL_URL')}" if os.getenv("VERCEL_URL") else None,
            (
                f"https://{os.getenv('VERCEL_PROJECT_PRODUCTION_URL')}"
                if os.getenv("VERCEL_PROJECT_PRODUCTION_URL")
                else None
            ),
        ]
        if origin
    }
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

router = APIRouter()


class TokenRequest(BaseModel):
    username: str
    password: str


@router.post("/token")
def get_token(body: TokenRequest):
    try:
        ok = verify_configured_credentials(body.username, body.password)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    payload = {"sub": body.username, "exp": datetime.now(timezone.utc) + timedelta(hours=24)}
    token = jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)
    return {"access_token": token, "token_type": "bearer"}


def require_auth(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing token")
    token = authorization.split(" ")[1]
    try:
        jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


class ScrapeRequest(BaseModel):
    url: str
    mode: str = "static"
    feed_selector: str = "body"
    max_scrolls: int = 10
    item_selector: Optional[str] = None
    detail_wait_selector: str = "h1"
    max_items: int = 10
    selectors: Optional[dict[str, str]] = None


def validate_scrape(body: ScrapeRequest):
    try:
        target_url = validate_public_http_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if body.mode not in ("static", "playwright", "scroll", "click_through"):
        raise HTTPException(status_code=400, detail="Invalid mode")
    if body.mode == "click_through" and not (body.item_selector or "").strip():
        raise HTTPException(status_code=400, detail="item_selector is required for click_through mode")
    if body.max_items < 1 or body.max_scrolls < 1:
        raise HTTPException(status_code=400, detail="max_items and max_scrolls must be positive")
    return target_url


@router.post("/scrape", dependencies=[Depends(require_auth)])
@limiter.limit("10/minute")
def trigger_scrape(request: Request, body: ScrapeRequest, tasks: BackgroundTasks,
                   background: bool = False, db: Session = Depends(get_db)):
    return submit_job(db, body, tasks if background else None)


def submit_job(db, body, tasks, retry_of=None):
    url = validate_scrape(body)
    try:
        job = dispatch_scrape(db, url, background_tasks=tasks, retry_of=retry_of,
                              **body.model_dump(exclude={"url"}))
    except DispatchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {**job_summary(job), "task_id": job.celery_task_id}


def job_summary(job):
    return {
        "job_id": job.id, "url": job.url, "mode": job.mode or "static", "status": job.status,
        "created_at": job.created_at, "finished_at": job.finished_at, "error": job.error,
        "progress": 100 if job.status in ("done", "skipped") else job.progress or 0,
        "retry_of": job.retry_of, "can_retry": job.options_json is not None and job.status not in ACTIVE,
    }


def require_job(db, job_id):
    job = db.get(ScrapeJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(require_auth)])
def cancel_job(job_id: int, db: Session = Depends(get_db)):
    job = require_job(db, job_id)
    try:
        transition(db, job_id, "cancelled", "Cancelled by user")
    except JobStopped as exc:
        raise HTTPException(status_code=409, detail="This job has already finished.") from exc
    db.commit()
    return job_summary(job)


@router.post("/jobs/{job_id}/retry", dependencies=[Depends(require_auth)])
@limiter.limit("10/minute")
def retry_job(request: Request, job_id: int, tasks: BackgroundTasks,
              background: bool = False, db: Session = Depends(get_db)):
    job = require_job(db, job_id)
    if job.status in ACTIVE:
        raise HTTPException(status_code=409, detail="This job is still active.")
    if not job.options_json:
        raise HTTPException(status_code=409, detail="Settings unavailable for this older job.")
    body = ScrapeRequest(url=job.url, mode=job.mode, **json.loads(job.options_json))
    return submit_job(db, body, tasks if background else None, retry_of=job.id)


@router.get("/status/{job_id}", dependencies=[Depends(require_auth)])
def job_status(job_id: int, db: Session = Depends(get_db)):
    job = require_job(db, job_id)
    events = (db.query(JobEvent).filter_by(job_id=job_id)
              .order_by(JobEvent.id.desc()).limit(200).all())
    # Never link to a newer scrape at the same URL or a deleted page.
    pages = (db.query(ScrapedPage).join(JobEvent, JobEvent.page_id == ScrapedPage.id)
             .filter(JobEvent.job_id == job_id, JobEvent.page_hash == ScrapedPage.content_hash)
             .order_by(JobEvent.id).limit(20).all())
    return {
        **job_summary(job),
        "events": [{"status": e.status, "message": e.message, "created_at": e.created_at,
                    "progress": e.progress} for e in reversed(events)],
        "results": [page_summary(page) for page in pages],
    }


@router.get("/jobs", dependencies=[Depends(require_auth)])
def list_jobs(
    status: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
):
    limit = max(1, min(limit, 100))
    skip = max(0, skip)
    query = db.query(ScrapeJob)
    if status:
        query = query.filter_by(status=status)

    total = query.count()
    jobs = (
        query.order_by(ScrapeJob.created_at.desc(), ScrapeJob.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return {
        "items": [job_summary(job) for job in jobs],
        "total": total,
        "skip": skip,
        "limit": limit,
    }


@router.get("/stats", dependencies=[Depends(require_auth)])
def get_stats(db: Session = Depends(get_db)):
    total_pages = db.query(func.count(ScrapedPage.id)).filter(ScrapedPage.status == "done").scalar() or 0
    total_jobs = db.query(func.count(ScrapeJob.id)).scalar() or 0
    status_rows = (
        db.query(ScrapeJob.status, func.count(ScrapeJob.id))
        .group_by(ScrapeJob.status)
        .all()
    )
    jobs_by_status = dict.fromkeys(("queued", "running", "retrying", "done", "failed", "skipped", "cancelled"), 0)
    for st, cnt in status_rows:
        if st in jobs_by_status:
            jobs_by_status[st] = cnt

    total_schedules = db.query(func.count(ScheduledScrape.id)).scalar() or 0
    active_schedules = (
        db.query(func.count(ScheduledScrape.id))
        .filter(ScheduledScrape.enabled.is_(True))
        .scalar()
        or 0
    )
    return {
        "total_pages": total_pages,
        "total_jobs": total_jobs,
        "jobs_by_status": jobs_by_status,
        "active_schedules": active_schedules,
        "total_schedules": total_schedules,
    }


def page_summary(page):
    return {
        "id": page.id, "url": page.url, "title": page.title, "scraped_at": page.scraped_at,
        "content_preview": (page.content or "")[:300], "has_extracted_data": bool(page.extracted_data),
    }


@router.get("/data", dependencies=[Depends(require_auth)])
@limiter.limit("30/minute")
def list_data(
    request: Request,
    q: Optional[str] = None,
    domain: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
):
    limit = max(1, min(limit, 100))
    skip = max(0, skip)
    query = db.query(ScrapedPage).filter(ScrapedPage.status == "done")

    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            or_(
                ScrapedPage.title.ilike(term),
                ScrapedPage.url.ilike(term),
                ScrapedPage.content.ilike(term),
            )
        )

    if domain and domain.strip():
        dom = domain.strip().lower()
        query = query.filter(ScrapedPage.url.ilike(f"%{dom}%"))

    total = query.count()
    pages = (
        query.order_by(ScrapedPage.scraped_at.desc(), ScrapedPage.id.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return {
        "items": [page_summary(page) for page in pages],
        "total": total,
        "skip": skip,
        "limit": limit,
    }


@router.get("/data/{page_id}", dependencies=[Depends(require_auth)])
def get_page(page_id: int, db: Session = Depends(get_db)):
    page = db.query(ScrapedPage).filter_by(id=page_id).first()
    if not page:
        raise HTTPException(status_code=404, detail="Page not found")
    extracted_data = None
    if page.extracted_data:
        try:
            extracted_data = json.loads(page.extracted_data)
        except ValueError:
            extracted_data = None
    return {
        "id": page.id, "url": page.url, "title": page.title, "content": page.content,
        "content_hash": page.content_hash, "extracted_data": extracted_data,
        "scraped_at": page.scraped_at, "last_seen_at": page.last_seen_at,
    }


@router.delete("/data/{page_id}", dependencies=[Depends(require_auth)])
def delete_page(page_id: int, db: Session = Depends(get_db)):
    page = db.query(ScrapedPage).filter_by(id=page_id).first()
    if not page:
        raise HTTPException(status_code=404, detail="Page not found")
    # Detach historical job events so reused primary keys never resurface a different page.
    db.query(JobEvent).filter_by(page_id=page_id).update(
        {JobEvent.page_id: None, JobEvent.page_hash: None},
        synchronize_session=False,
    )
    db.delete(page)
    db.commit()
    return {"id": page_id, "status": "deleted"}


# ── Scheduling ──────────────────────────────────────────────────────────────────

class ScheduleRequest(ScrapeRequest):
    minute: str = "*"
    hour: str = "*"
    day_of_week: str = "*"
    day_of_month: str = "*"
    month_of_year: str = "*"


def sync_schedule(db, schedule, *, remove=False):
    if not remove:
        try:
            schedule_cron(schedule)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Flush for a generated ID and check SQL constraints before touching Redis.
    db.flush()
    try:
        if remove:
            remove_beat_entry(schedule.id)
        else:
            upsert_beat_entry(schedule)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Could not update the scheduler. Try again.") from exc
    db.commit()


@router.post("/schedules", dependencies=[Depends(require_auth)])
def create_schedule(body: ScheduleRequest, db: Session = Depends(get_db)):
    target_url = validate_scrape(body)
    data = body.model_dump()
    selectors = data.pop("selectors", None)
    data["url"] = target_url
    data["selectors_json"] = json.dumps(selectors) if selectors else None
    schedule = ScheduledScrape(**data)
    db.add(schedule)
    sync_schedule(db, schedule)
    return {"id": schedule.id, "status": "scheduled"}


@router.get("/schedules", dependencies=[Depends(require_auth)])
def list_schedules(db: Session = Depends(get_db)):
    schedules = db.query(ScheduledScrape).all()
    return [
        {
            "id": s.id, "url": s.url, "mode": s.mode,
            "cron": f"{s.minute} {s.hour} {s.day_of_month} {s.month_of_year} {s.day_of_week}",
            "enabled": s.enabled, "created_at": s.created_at, "last_triggered_at": s.last_triggered_at,
        }
        for s in schedules
    ]


@router.patch("/schedules/{schedule_id}", dependencies=[Depends(require_auth)])
def toggle_schedule(schedule_id: int, enabled: bool, db: Session = Depends(get_db)):
    schedule = db.query(ScheduledScrape).filter_by(id=schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    schedule.enabled = enabled
    sync_schedule(db, schedule, remove=not enabled)
    return {"id": schedule_id, "enabled": enabled}


@router.delete("/schedules/{schedule_id}", dependencies=[Depends(require_auth)])
def delete_schedule(schedule_id: int, db: Session = Depends(get_db)):
    schedule = db.query(ScheduledScrape).filter_by(id=schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    db.delete(schedule)
    sync_schedule(db, schedule, remove=True)
    return {"id": schedule_id, "status": "deleted"}


# ── Export ────────────────────────────────────────────────────────────────────

@router.get("/export", dependencies=[Depends(require_auth)])
def export_data(format: str = "csv", full: bool = False):
    fmt = format.lower().strip()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    if fmt == "csv":
        return StreamingResponse(
            pages_to_csv(full=full),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.csv"},
        )
    if fmt == "json":
        payload = pages_to_json()
        return StreamingResponse(
            payload,
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.json"},
        )
    if fmt in ("md", "markdown"):
        payload = pages_to_markdown()
        return StreamingResponse(
            payload,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.md"},
        )
    raise HTTPException(status_code=400, detail="Unsupported export format (use csv, json, or md)")


class S3ExportRequest(BaseModel):
    bucket: Optional[str] = None
    key_prefix: str = "scraper-exports"


@router.post("/export/s3", dependencies=[Depends(require_auth)])
def export_to_s3(body: S3ExportRequest):
    try:
        result = upload_csv_to_s3(bucket=body.bucket, key_prefix=body.key_prefix)
        return result
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/")
def root():
    return {
        "service": "web-scraper-api",
        "status": "ok",
        "docs": "/api/docs",
        "health": "/api/health",
    }


@app.get("/health")
def root_health():
    return {"status": "ok"}


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/health/services", dependencies=[Depends(require_auth)])
def service_health():
    services = {"database": "offline", "redis": "offline", "worker": "unknown", "beat": "unknown"}
    if celery_app.conf.task_always_eager:
        services["worker"] = "inline"
    try:
        with database.engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        services["database"] = "online"
    except Exception as exc:
        logger.warning("Database health check failed: %r", exc)
        services["database"] = "offline"

    try:
        if not store.r.ping():
            return services
        services["redis"] = "online"
        # RedBeat renews this expiring lock while the scheduler is running.
        lock_key = ensure_conf(celery_app).lock_key
        services["beat"] = "online" if store.r.ttl(lock_key) > 0 else "offline"
    except Exception:
        return services

    if services["worker"] != "inline":
        try:
            replies = celery_app.control.ping(timeout=1)
            services["worker"] = "online" if any(
                result.get("ok") == "pong" for reply in replies for result in reply.values()
            ) else "offline"
        except Exception:
            services["worker"] = "offline"
    return services


app.include_router(router, prefix="/api")
