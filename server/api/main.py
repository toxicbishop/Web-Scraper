import json
import logging
from contextlib import asynccontextmanager
import os
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import parse_qs
from dotenv import load_dotenv

load_dotenv()

import jwt
import soupsieve
from fastapi import BackgroundTasks, FastAPI, APIRouter, Depends, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from starlette.requests import Request

from api.auth import load_secret_key
from api import accounts
from models.jobs import ACTIVE, JobStopped, transition
from models.db import JobEvent, init_db, get_db, PageVersion, ScrapedPage, ScrapeJob, ScheduledScrape
from workers.tasks import dispatch_scrape, DispatchError, app as celery_app
from workers.limits import MAX_STEPS, worker_report
from models import db as database
from pipeline import store
from pipeline.notifications import notify_job
from redbeat.schedulers import ensure_conf
from scheduler.manager import upsert_beat_entry, remove_beat_entry, schedule_cron
from pipeline.export import pages_to_csv, pages_to_json, pages_to_markdown, upload_csv_to_s3
from scraper.fetcher import compile_fields
from scraper.content import legacy_truncation
from scraper.hosts import hostname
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
@limiter.limit("30/minute")
def get_token(request: Request, body: TokenRequest):
    identity = accounts.authenticate(body.username, body.password)
    payload = {"sub": identity.username, "owner": identity.owner, "version": identity.version,
               "exp": datetime.now(timezone.utc) + timedelta(hours=24)}
    token = jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)
    return {"access_token": token, "token_type": "bearer"}


def require_auth(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing token")
    try:
        claims = jwt.decode(authorization[7:], SECRET_KEY, algorithms=[ALGORITHM],
                            options={"require": ["sub", "exp"]})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")
    return accounts.from_claims(claims)


def require_admin(identity: accounts.Identity = Depends(require_auth)):
    if not identity.admin:
        raise HTTPException(status_code=403, detail="Administrator access required.")


def workspace(identity: accounts.Identity = Depends(require_auth), db: Session = Depends(get_db)):
    db.info["owner_id"] = identity.owner
    return db


def owned(db, model):
    return db.query(model).filter(model.owner_id == db.info["owner_id"])


@router.get("/me")
def current_account(identity: accounts.Identity = Depends(require_auth)):
    return {"username": identity.username, "admin": identity.admin}


@router.get("/accounts", dependencies=[Depends(require_admin)])
def list_accounts(db: Session = Depends(get_db)):
    return [accounts.public_account(member) for member in db.query(database.Account).order_by(database.Account.username)]


@router.post("/accounts", dependencies=[Depends(require_admin)], status_code=201)
def create_account(body: TokenRequest, db: Session = Depends(get_db)):
    return accounts.provision(db, body.username.strip(), body.password)


class AccountAccess(BaseModel):
    enabled: bool


@router.patch("/accounts/{account_id}", dependencies=[Depends(require_admin)])
def update_account(account_id: str, body: AccountAccess, db: Session = Depends(get_db)):
    member = db.get(database.Account, account_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if member.enabled != body.enabled:
        member.enabled = body.enabled
        member.session_version += 1
        db.commit()
    return accounts.public_account(member)


class ScrapeRequest(BaseModel):
    url: str
    mode: str = "static"
    feed_selector: str = "body"
    max_scrolls: int = 10
    item_selector: Optional[str] = None
    detail_wait_selector: str = "h1"
    max_items: int = 10
    selectors: Optional[dict[str, str]] = None
    max_pages: int = 10
    max_depth: int = 1
    next_selector: Optional[str] = None
    notify_on: str = "off"


def validate_scrape(body: ScrapeRequest):
    try:
        target_url = validate_public_http_url(body.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if body.mode not in ("static", "playwright", "scroll", "click_through", "crawl", "pagination"):
        raise HTTPException(status_code=400, detail="Invalid mode")
    if not 1 <= body.max_pages <= 50 or not 0 <= body.max_depth <= 5:
        raise HTTPException(status_code=400, detail="Use 1–50 pages and a depth of 0–5.")
    if body.next_selector:
        try:
            soupsieve.compile(body.next_selector)
        except (ValueError, soupsieve.SelectorSyntaxError, NotImplementedError) as exc:
            raise HTTPException(status_code=400, detail="Invalid next page CSS selector.") from exc
    if body.notify_on not in ("off", "changes", "finished"):
        raise HTTPException(status_code=400, detail="Invalid notification setting.")
    if body.notify_on != "off":
        try:
            validate_public_http_url(os.getenv("WEBHOOK_URL", ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Configure a public WEBHOOK_URL on the server first.") from exc
    if body.mode == "click_through" and not (body.item_selector or "").strip():
        raise HTTPException(status_code=400, detail="item_selector is required for click_through mode")
    if not 1 <= body.max_items <= MAX_STEPS or not 1 <= body.max_scrolls <= MAX_STEPS:
        raise HTTPException(status_code=400, detail=f"Use 1–{MAX_STEPS} items or scrolls.")
    if body.selectors and (len(body.selectors) > 50 or any(len(k) > 128 or len(v) > 1024
                                                        for k, v in body.selectors.items())):
        raise HTTPException(status_code=400, detail="Use up to 50 fields, 128 characters per name and 1024 per selector.")
    try:
        compile_fields(body.selectors)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return target_url


class PreviewRequest(BaseModel):
    url: str
    browser: bool = False


@router.post("/selectors/preview", dependencies=[Depends(require_auth)])
@limiter.limit("10/minute")
def preview_selectors(request: Request, body: PreviewRequest):
    from scraper.preview import preview
    try:
        return preview(body.url, body.browser)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Could not load this preview. Check the URL or enter CSS manually.") from exc


@router.post("/scrape", dependencies=[Depends(require_auth)])
@limiter.limit("10/minute")
def trigger_scrape(request: Request, body: ScrapeRequest, tasks: BackgroundTasks,
                   background: bool = False, db: Session = Depends(workspace)):
    return submit_job(db, body, tasks if background else None)


def submit_job(db, body, tasks, retry_of=None):
    url = validate_scrape(body)
    try:
        job = dispatch_scrape(db, url, owner_id=db.info["owner_id"], background_tasks=tasks, retry_of=retry_of,
                              **body.model_dump(exclude={"url"}))
    except DispatchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {**job_summary(job), "task_id": job.celery_task_id}


def job_summary(job):
    delivery = job.webhook_status
    # Do not leave clients polling indefinitely if a worker exits after saving.
    if delivery == "pending" and job.finished_at and database.utcnow() - job.finished_at > timedelta(minutes=1):
        delivery = "unknown"
    return {
        "job_id": job.id, "url": job.url, "mode": job.mode or "static", "status": job.status,
        "webhook_status": delivery,
        "created_at": job.created_at, "finished_at": job.finished_at, "error": job.error,
        "progress": 100 if job.status in ("done", "skipped") else job.progress or 0,
        "retry_of": job.retry_of, "can_retry": job.options_json is not None and job.status not in ACTIVE,
    }


def require_job(db, job_id):
    job = owned(db, ScrapeJob).filter_by(id=job_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(require_auth)])
def cancel_job(job_id: int, db: Session = Depends(workspace)):
    job = require_job(db, job_id)
    try:
        transition(db, job_id, "cancelled", "Cancelled by user")
    except JobStopped as exc:
        raise HTTPException(status_code=409, detail="This job has already finished.") from exc
    options = json.loads(job.options_json or "{}")
    db.commit()
    notify_job(job_id, options.get("notify_on"))
    return job_summary(job)


@router.post("/jobs/{job_id}/retry", dependencies=[Depends(require_auth)])
@limiter.limit("10/minute")
def retry_job(request: Request, job_id: int, tasks: BackgroundTasks,
              background: bool = False, db: Session = Depends(workspace)):
    job = require_job(db, job_id)
    if job.status in ACTIVE:
        raise HTTPException(status_code=409, detail="This job is still active.")
    if not job.options_json:
        raise HTTPException(status_code=409, detail="Settings unavailable for this older job.")
    body = ScrapeRequest(url=job.url, mode=job.mode, **json.loads(job.options_json))
    return submit_job(db, body, tasks if background else None, retry_of=job.id)


@router.get("/status/{job_id}", dependencies=[Depends(require_auth)])
def job_status(job_id: int, db: Session = Depends(workspace)):
    job = require_job(db, job_id)
    events = (db.query(JobEvent).filter_by(job_id=job_id)
              .order_by(JobEvent.id.desc()).limit(200).all())
    # Never link to a newer scrape at the same URL or a deleted page.
    pages = (page_previews(db).join(JobEvent, JobEvent.page_id == ScrapedPage.id)
             .filter(JobEvent.job_id == job_id, JobEvent.page_hash == ScrapedPage.content_hash)
             .filter(or_(JobEvent.page_version == ScrapedPage.version_count,
                         JobEvent.page_version.is_(None) & (ScrapedPage.version_count <= 1)))
             .group_by(ScrapedPage.id).order_by(func.min(JobEvent.id)).limit(20).all())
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
    db: Session = Depends(workspace),
):
    limit = max(1, min(limit, 100))
    skip = max(0, skip)
    query = owned(db, ScrapeJob)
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
def get_stats(db: Session = Depends(workspace)):
    total_pages = owned(db, ScrapedPage).filter_by(status="done").count()
    status_rows = (
        db.query(ScrapeJob.status, func.count(ScrapeJob.id))
        .filter(ScrapeJob.owner_id == db.info["owner_id"])
        .group_by(ScrapeJob.status)
        .all()
    )
    jobs_by_status = dict.fromkeys(("queued", "running", "retrying", "done", "failed", "skipped", "cancelled"), 0)
    for st, cnt in status_rows:
        if st in jobs_by_status:
            jobs_by_status[st] = cnt

    total_jobs = sum(jobs_by_status.values())
    schedules = owned(db, ScheduledScrape)
    total_schedules = schedules.count()
    active_schedules = schedules.filter_by(enabled=True).count()
    return {
        "total_pages": total_pages,
        "total_jobs": total_jobs,
        "jobs_by_status": jobs_by_status,
        "active_schedules": active_schedules,
        "total_schedules": total_schedules,
    }


def page_previews(db):
    # Keep full documents and extracted fields out of polling and list responses.
    return owned(db, ScrapedPage).with_entities(
        ScrapedPage.id, ScrapedPage.url, ScrapedPage.title, ScrapedPage.scraped_at,
        ScrapedPage.version_count, ScrapedPage.changed_at,
        func.substr(ScrapedPage.content, 1, 300).label("content"),
        ScrapedPage.extracted_data.is_not(None).label("extracted_data"),
    )


def page_summary(page):
    return {
        "id": page.id, "url": page.url, "title": page.title, "scraped_at": page.scraped_at,
        "content_preview": (page.content or "")[:300], "has_extracted_data": bool(page.extracted_data),
        "version_count": page.version_count or 1, "changed_at": page.changed_at,
    }


@router.get("/data", dependencies=[Depends(require_auth)])
@limiter.limit("30/minute")
def list_data(
    request: Request,
    q: Optional[str] = None,
    domain: Optional[str] = None,
    changed: bool = False,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(workspace),
):
    limit = max(1, min(limit, 100))
    skip = max(0, skip)
    query = page_previews(db).filter(ScrapedPage.status == "done")
    if changed:
        query = query.filter(ScrapedPage.version_count > 1)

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
        try:
            dom = hostname(domain)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Enter a domain name or website URL.") from exc
        query = query.filter(or_(ScrapedPage.hostname == dom,
                                 ScrapedPage.hostname.endswith("." + dom, autoescape=True)))

    total = query.count()
    pages = (
        query.order_by((ScrapedPage.changed_at if changed else ScrapedPage.scraped_at).desc(), ScrapedPage.id.desc())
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


def require_page(db, page_id):
    page = owned(db, ScrapedPage).filter_by(id=page_id).first()
    if not page:
        raise HTTPException(status_code=404, detail="Page not found")
    return page


def page_content(page):
    extracted_data = None
    if page.extracted_data:
        try:
            extracted_data = json.loads(page.extracted_data)
        except ValueError:
            extracted_data = None
    return {
        "title": page.title, "content": page.content,
        "content_truncated": legacy_truncation(page, extracted_data),
        "content_hash": page.content_hash, "extracted_data": extracted_data,
    }


@router.get("/data/{page_id}", dependencies=[Depends(require_auth)])
def get_page(page_id: int, db: Session = Depends(workspace)):
    page = require_page(db, page_id)
    return {**page_summary(page), **page_content(page), "last_seen_at": page.last_seen_at}


@router.get("/data/{page_id}/versions", dependencies=[Depends(require_auth)])
def versions(page_id: int, skip: int = 0, limit: int = 20, db: Session = Depends(workspace)):
    page = require_page(db, page_id)
    skip, limit = max(skip, 0), max(1, min(100, limit))
    rows = (db.query(PageVersion.number, PageVersion.title, PageVersion.created_at)
            .filter_by(page_id=page_id).order_by(PageVersion.number.desc())
            .offset(skip).limit(limit).all())
    items = [dict(row._mapping) for row in rows]
    if not page.version_count and not skip and not items:
        items.append({"number": 1, "title": page.title, "created_at": page.last_seen_at})
    return {"items": items, "total": page.version_count or 1, "skip": skip, "limit": limit}


@router.get("/data/{page_id}/versions/{number}", dependencies=[Depends(require_auth)])
def get_version(page_id: int, number: int, db: Session = Depends(workspace)):
    page = require_page(db, page_id)
    if not page.version_count and number == 1:
        return {**page_content(page), "number": 1, "created_at": page.last_seen_at}
    row = db.query(PageVersion).filter_by(page_id=page_id, number=number).first()
    if not row:
        raise HTTPException(status_code=404, detail="Version not found")
    return {**page_content(row), "number": number, "created_at": row.created_at}


@router.delete("/data/{page_id}", dependencies=[Depends(require_auth)])
def delete_page(page_id: int, db: Session = Depends(workspace)):
    page = owned(db, ScrapedPage).filter_by(id=page_id).with_for_update().first()
    if not page:
        raise HTTPException(status_code=404, detail="Page not found")
    # Detach historical job events so reused primary keys never resurface a different page.
    db.query(JobEvent).filter_by(page_id=page_id).update(
        {JobEvent.page_id: None, JobEvent.page_hash: None, JobEvent.page_version: None},
        synchronize_session=False,
    )
    db.query(PageVersion).filter_by(page_id=page_id).delete(synchronize_session=False)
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
def create_schedule(body: ScheduleRequest, db: Session = Depends(workspace)):
    target_url = validate_scrape(body)
    data = body.model_dump()
    selectors = data.pop("selectors", None)
    data["url"] = target_url
    data["selectors_json"] = json.dumps(selectors) if selectors else None
    schedule = ScheduledScrape(owner_id=db.info["owner_id"], **data)
    db.add(schedule)
    sync_schedule(db, schedule)
    return {"id": schedule.id, "status": "scheduled"}


@router.get("/schedules", dependencies=[Depends(require_auth)])
def list_schedules(db: Session = Depends(workspace)):
    schedules = owned(db, ScheduledScrape).all()
    return [
        {
            "id": s.id, "url": s.url, "mode": s.mode,
            "max_pages": s.max_pages, "max_depth": s.max_depth,
            "next_selector": s.next_selector, "notify_on": s.notify_on,
            "cron": f"{s.minute} {s.hour} {s.day_of_month} {s.month_of_year} {s.day_of_week}",
            "enabled": s.enabled, "created_at": s.created_at, "last_triggered_at": s.last_triggered_at,
        }
        for s in schedules
    ]


@router.patch("/schedules/{schedule_id}", dependencies=[Depends(require_auth)])
def toggle_schedule(schedule_id: int, enabled: bool, db: Session = Depends(workspace)):
    schedule = owned(db, ScheduledScrape).filter_by(id=schedule_id).with_for_update().first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    if schedule.enabled != enabled:
        schedule.generation = uuid4().hex
        schedule.enabled = enabled
    sync_schedule(db, schedule, remove=not enabled)
    return {"id": schedule_id, "enabled": enabled}


@router.delete("/schedules/{schedule_id}", dependencies=[Depends(require_auth)])
def delete_schedule(schedule_id: int, db: Session = Depends(workspace)):
    schedule = owned(db, ScheduledScrape).filter_by(id=schedule_id).with_for_update().first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    db.delete(schedule)
    sync_schedule(db, schedule, remove=True)
    return {"id": schedule_id, "status": "deleted"}


# ── Export ────────────────────────────────────────────────────────────────────

class DownloadOptions(BaseModel):
    format: str = "csv"
    full: bool = False


@router.post("/export/ticket")
def download_ticket(body: DownloadOptions, identity: accounts.Identity = Depends(require_auth)):
    # Native browser downloads cannot attach our Authorization header. Issue a
    # short-lived permission for this format only, never a token in the URL.
    if body.format not in ("csv", "json", "md"):
        raise HTTPException(status_code=400, detail="Unsupported export format")
    claims = {"sub": identity.username, "owner": identity.owner, "version": identity.version,
              "aud": "download", "exp": datetime.now(timezone.utc) + timedelta(seconds=60),
              "format": body.format, "full": body.full}
    return {"ticket": jwt.encode(claims, SECRET_KEY, algorithm=ALGORITHM)}


async def read_ticket(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 8192:
            raise HTTPException(status_code=413, detail="Download request too large")
        raw.extend(chunk)
    return parse_qs(raw.decode(errors="replace")).get("ticket", [""])[0]


@router.post("/export/download")
def download_file(ticket: str = Depends(read_ticket)):
    try:
        claims = jwt.decode(ticket, SECRET_KEY, algorithms=[ALGORITHM], audience="download",
                            options={"require": ["sub", "owner", "exp", "aud", "version", "format", "full"]})
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired download ticket") from exc
    return export_data(claims["format"], claims["full"], accounts.from_claims(claims))


@router.get("/export")
def export_data(format: str = "csv", full: bool = False, identity: accounts.Identity = Depends(require_auth)):
    fmt = format.lower().strip()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    headers = {"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"}

    if fmt == "csv":
        return StreamingResponse(
            pages_to_csv(full=full, owner_id=identity.owner),
            media_type="text/csv",
            headers={**headers, "Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.csv"},
        )
    if fmt == "json":
        payload = pages_to_json(owner_id=identity.owner)
        return StreamingResponse(
            payload,
            media_type="application/json",
            headers={**headers, "Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.json"},
        )
    if fmt in ("md", "markdown"):
        payload = pages_to_markdown(owner_id=identity.owner)
        return StreamingResponse(
            payload,
            media_type="text/markdown; charset=utf-8",
            headers={**headers, "Content-Disposition": f"attachment; filename=scraped_pages_{stamp}.md"},
        )
    raise HTTPException(status_code=400, detail="Unsupported export format (use csv, json, or md)")


class S3ExportRequest(BaseModel):
    bucket: Optional[str] = None
    key_prefix: str = "scraper-exports"


@router.post("/export/s3", dependencies=[Depends(require_auth)])
def export_to_s3(body: S3ExportRequest, identity: accounts.Identity = Depends(require_auth)):
    if not identity.admin and body.bucket:
        raise HTTPException(status_code=403, detail="Member exports use the configured bucket.")
    try:
        result = upload_csv_to_s3(owner_id=identity.owner, bucket=body.bucket, key_prefix=body.key_prefix)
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


@router.get("/health/workers", dependencies=[Depends(require_admin)])
def workers():
    return worker_report(celery_app)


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
