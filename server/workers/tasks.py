import json
import os
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import or_, update
from celery import Celery
from celery.exceptions import Retry, SoftTimeLimitExceeded
from celery.signals import worker_process_init
from dotenv import load_dotenv

load_dotenv()
from models.db import Account, PRIMARY, SessionLocal, ScrapeJob, ScheduledScrape, utcnow
from models.jobs import ACTIVE, transition, JobStopped, worker_lease
from pipeline.notifications import notify_job
from scraper.throttle import RateLimitUnavailable
from workers import limits

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CELERY_ALWAYS_EAGER = os.getenv("CELERY_ALWAYS_EAGER", "false").lower() in ("true", "1", "yes")

app = Celery(
    "scraper",
    broker=REDIS_URL,
    backend="cache+memory://" if CELERY_ALWAYS_EAGER else REDIS_URL,
)

app.conf.update(
    task_always_eager=CELERY_ALWAYS_EAGER,
    task_eager_propagates=False,
    # SQL owns job state. Subscribing to a Redis result before publishing
    # would block the API on a second retry loop during a broker outage.
    task_ignore_result=True,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 3, "max_retries": 1},
    task_publish_retry_policy={"max_retries": 1, "interval_start": 0.2},
    redbeat_redis_options={"socket_connect_timeout": 2, "socket_timeout": 3},
    beat_max_loop_interval=5,
    redbeat_lock_timeout=30,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=limits.CONCURRENCY,
    worker_max_tasks_per_child=limits.TASKS_PER_CHILD,
    worker_max_memory_per_child=limits.MEMORY_KIB,
    task_soft_time_limit=limits.SOFT_SECONDS,
    task_time_limit=limits.HARD_SECONDS,
    worker_send_task_events=True,
    beat_schedule={"recover-and-reconcile": {
        "task": "workers.tasks.maintain_reliability", "schedule": 30.0,
    }},
    # RedBeat: Redis-backed dynamic schedule store. Entries can be added/removed
    # at runtime (via scheduler/manager.py) without restarting the beat process —
    # that's what makes this "dynamic" rather than a static celeryconfig schedule.
    redbeat_redis_url=REDIS_URL,
    beat_scheduler="redbeat.RedBeatScheduler",
    redbeat_key_prefix="scraper:redbeat:",
)


@worker_process_init.connect
def reset_pool(**kwargs):
    from models import db as database
    database.engine.dispose(close=False)


class DispatchError(RuntimeError):
    pass


def dispatch_scrape(db, url, mode, *, owner_id, retry_of=None, background_tasks=None, **options):
    job = ScrapeJob(owner_id=owner_id, url=url, mode=mode, status="queued", options_json=json.dumps(options),
                    webhook_status="pending" if options.get("notify_on") in ("finished", "changes") else None,
                    retry_of=retry_of)
    db.add(job)
    db.flush()
    message = f"Retry of job #{retry_of} queued" if retry_of else "Job queued"
    transition(db, job.id, "queued", message, 0)
    if app.conf.task_always_eager and background_tasks is not None:
        job.celery_task_id = str(uuid4())
        db.commit()
        background_tasks.add_task(
            scrape_url.apply, args=[url], kwargs=dict(job_id=job.id, mode=mode, **options),
            task_id=job.celery_task_id,
        )
        return job

    db.commit()  # Workers need to see this row before dispatch.
    try:
        task = scrape_url.delay(url, job_id=job.id, mode=mode, **options)
    except Exception as exc:
        message = "Could not submit the scrape to the queue."
        try:
            transition(db, job.id, "failed", message, error=message)
            db.commit()
            notify_job(job.id, options.get("notify_on"))
        except JobStopped:
            db.rollback()
        raise DispatchError(message) from exc

    job.celery_task_id = task.id
    job.published_at = utcnow()
    db.commit()
    db.refresh(job)
    return job


def retryable(exc):
    import requests
    from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout
    from sqlalchemy.exc import OperationalError
    from scraper.fetcher import DocumentError

    if isinstance(exc, DocumentError):
        return exc.status in (408, 425, 429) or 500 <= exc.status < 600
    if isinstance(exc, BrowserError):
        return isinstance(exc, BrowserTimeout) or "net::ERR_" in str(exc)
    return isinstance(exc, (ConnectionError, TimeoutError, requests.ConnectionError, requests.Timeout,
                            requests.exceptions.ChunkedEncodingError, RateLimitUnavailable, OperationalError))


def _run_scrape(
    self,
    url: str,
    job_id: int = None,
    mode: str = "static",
    feed_selector: str = "body",
    max_scrolls: int = 10,
    item_selector: str = None,
    detail_wait_selector: str = "h1",
    max_items: int = 10,
    selectors: dict = None,
    max_pages: int = 10,
    max_depth: int = 1,
    next_selector: str = None,
    notify_on: str = "off",
):
    from scraper.fetcher import (
        fetch_page,
        fetch_page_static,
        fetch_infinite_scroll,
        fetch_with_click_through,
    )
    from pipeline.store import save_page
    from scraper.traversal import traverse

    def record(status, message, progress=None, error=None):
        if job_id is not None:
            with SessionLocal.begin() as db:
                transition(db, job_id, status, message, progress, error)
            if status not in ACTIVE:
                notify_job(job_id, notify_on)

    def step(label, index, total):
        record("running", f"{label} {index} of {total}", 15 + 50 * index // total)

    def extract():
        # Existing schedules and queued messages may predate API step limits.
        if mode in ("crawl", "pagination"):
            yield from traverse(url, mode, max_pages, max_depth, next_selector, selectors, record)
            return
        record("running", f"Fetching page in {mode} mode", 15)
        if mode == "playwright":
            results = [fetch_page(url, selectors=selectors)]
        elif mode == "scroll":
            results = [fetch_infinite_scroll(
                url, feed_selector=feed_selector, max_scrolls=min(max_scrolls, limits.MAX_STEPS),
                selectors=selectors, on_step=step,
            )]
        elif mode == "click_through":
            if not item_selector:
                raise ValueError("item_selector is required for click_through mode")
            results = fetch_with_click_through(
                url, item_selector=item_selector, detail_wait_selector=detail_wait_selector,
                max_items=min(max_items, limits.MAX_STEPS), selectors=selectors, on_step=step,
            )
        else:
            results = [fetch_page_static(url, selectors=selectors)]

        record("running", f"Extracted {len(results)} result(s). Checking content", 70)
        for index, data in enumerate(results, 1):
            yield data, 70 + 25 * index // len(results)

    try:
        if job_id is not None:
            with SessionLocal() as db:
                job = db.get(ScrapeJob, job_id)
                if not job or job.status not in ACTIVE:
                    raise JobStopped
                disabled = job.owner_id != PRIMARY and not db.query(Account.id).filter_by(
                    id=job.owner_id, enabled=True).first()
            if disabled:
                record("cancelled", "Account disabled")
                return {"status": "cancelled"}
        record("running", f"Attempt {self.request.retries + 1} started", 5)
        saved_count = 0
        for index, (data, progress) in enumerate(extract(), 1):
            if save_page(data, job_id=job_id, progress=progress):
                saved_count += 1
            else:
                record("running", f"Skipped duplicate or low-quality result {index}", progress)

        if saved_count:
            record("done", f"Completed with {saved_count} page(s) saved", 100)
        else:
            message = "No pages saved. Results were empty, low quality or duplicates."
            record("skipped", message, 100, message)
        return {"status": "ok" if saved_count else "skipped", "url": url, "mode": mode, "saved": saved_count}
    except JobStopped:
        return {"status": "cancelled"}
    except SoftTimeLimitExceeded:
        try:
            record("failed", "Worker soft time limit reached", error="Worker soft time limit reached")
        except JobStopped:
            return {"status": "cancelled"}
        return {"status": "failed"}
    except Exception as exc:
        try:
            if self.request.retries >= self.max_retries or not retryable(exc):
                record("failed", f"Scrape failed: {exc}", error=str(exc))
                raise
            record("retrying", f"Retry scheduled: {exc}", error=str(exc))
            try:
                raise self.retry(exc=exc)
            except Retry:
                raise
            except Exception as retry_error:
                message = f"Retry failed: {retry_error}"
                record("failed", message, error=message)
                raise
        except JobStopped:
            return {"status": "cancelled"}


def claim_job(job_id):
    token = uuid4().hex
    now = utcnow()
    with SessionLocal.begin() as db:
        claimed = db.execute(update(ScrapeJob).where(
            ScrapeJob.id == job_id, ScrapeJob.status.in_(ACTIVE),
            or_(ScrapeJob.lease_token.is_(None), ScrapeJob.lease_until <= now),
        ).values(lease_token=token, lease_until=now + timedelta(seconds=limits.HARD_SECONDS + 60))
          .returning(ScrapeJob.id)).scalar_one_or_none()
    return token if claimed is not None else None


@app.task(bind=True, base=limits.ScrapeTask, max_retries=3, default_retry_delay=10)
def scrape_url(self, url, job_id=None, **options):
    if job_id is None:
        return _run_scrape(self, url, job_id=None, **options)
    lease = claim_job(job_id)
    if not lease:
        with SessionLocal() as db:
            job = db.get(ScrapeJob, job_id)
            if not job or job.status not in ACTIVE:
                return {"status": "cancelled"}
        return {"status": "duplicate"}
    context = worker_lease.set(lease)
    try:
        return _run_scrape(self, url, job_id=job_id, **options)
    finally:
        worker_lease.reset(context)


@app.task
def maintain_reliability():
    """Recover unpublished messages and expired worker leases, then repair Beat."""
    from scheduler.manager import reconcile_schedules
    now = utcnow()
    with SessionLocal.begin() as db:
        expired = db.query(ScrapeJob).filter(or_(
            (ScrapeJob.status == "running") & or_(ScrapeJob.lease_until.is_(None), ScrapeJob.lease_until <= now),
            (ScrapeJob.status == "retrying") & or_(ScrapeJob.published_at.is_(None),
                ScrapeJob.published_at < now - timedelta(minutes=2)),
            (ScrapeJob.status == "queued") & (ScrapeJob.lease_until <= now),
        )).with_for_update(skip_locked=True).limit(100).all()
        for job in expired:
            job.recovery_count += 1
            if job.recovery_count > 3:
                transition(db, job.id, "failed", "Worker recovery limit reached", error="Worker recovery limit reached")
            else:
                transition(db, job.id, "queued", "Recovering interrupted job")
                job.published_at = None
        ids = db.query(ScrapeJob.id).filter(
            ScrapeJob.status == "queued",
            ScrapeJob.lease_token.is_(None),
            or_(ScrapeJob.published_at.is_(None),
                ScrapeJob.published_at < now - timedelta(minutes=2)),
        ).limit(100).all()
    for (job_id,) in ids:
        with SessionLocal() as db:
            reserved = db.execute(update(ScrapeJob).where(
                ScrapeJob.id == job_id, ScrapeJob.status == "queued", ScrapeJob.lease_token.is_(None),
                or_(ScrapeJob.published_at.is_(None), ScrapeJob.published_at < now - timedelta(minutes=2)),
            ).values(published_at=now).returning(ScrapeJob.id)).scalar_one_or_none()
            db.commit()
            if reserved is None:
                continue
            job = db.get(ScrapeJob, job_id)
            if not job or job.status != "queued":
                continue
            try:
                options = json.loads(job.options_json or "{}")
                scrape_url.delay(job.url, job_id=job.id, mode=job.mode or "static", **options)
            except Exception:
                db.rollback()  # Leave the intent available for the next pass.
                db.execute(update(ScrapeJob).where(ScrapeJob.id == job_id,
                    ScrapeJob.status == "queued", ScrapeJob.published_at == now).values(published_at=None))
                db.commit()
    reconcile_schedules()


@app.task
def run_scheduled_scrape(schedule_id: int, generation=None):
    """
    Fired by RedBeat on the configured cron. Creates a fresh ScrapeJob row
    (so it shows up in the normal job history/UI) then delegates to scrape_url,
    and stamps last_triggered_at on the schedule.
    """
    db = SessionLocal()
    try:
        schedule = db.query(ScheduledScrape).filter_by(id=schedule_id).with_for_update().first()
        if not schedule or not schedule.enabled or generation != schedule.generation:
            return {"status": "skipped", "reason": "schedule missing or disabled"}
        if schedule.owner_id != PRIMARY and not db.query(Account.id).filter_by(
                id=schedule.owner_id, enabled=True).first():
            return {"status": "skipped", "reason": "account disabled"}

        selectors = json.loads(schedule.selectors_json) if schedule.selectors_json else None
        job = dispatch_scrape(
            db, schedule.url, schedule.mode,
            owner_id=schedule.owner_id,
            feed_selector=schedule.feed_selector,
            max_scrolls=schedule.max_scrolls,
            item_selector=schedule.item_selector,
            detail_wait_selector=schedule.detail_wait_selector,
            max_items=schedule.max_items,
            max_pages=schedule.max_pages,
            max_depth=schedule.max_depth,
            next_selector=schedule.next_selector,
            notify_on=schedule.notify_on,
            selectors=selectors,
        )
        schedule.last_triggered_at = utcnow()
        db.commit()
        return {"status": "ok", "schedule_id": schedule_id, "job_id": job.id}
    finally:
        db.close()
