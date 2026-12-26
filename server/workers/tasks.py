import json
import os
from celery import Celery
from celery.exceptions import Retry
from dotenv import load_dotenv

load_dotenv()
from models.db import SessionLocal, ScrapeJob, ScheduledScrape, utcnow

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
    # RedBeat: Redis-backed dynamic schedule store. Entries can be added/removed
    # at runtime (via scheduler/manager.py) without restarting the beat process —
    # that's what makes this "dynamic" rather than a static celeryconfig schedule.
    redbeat_redis_url=REDIS_URL,
    beat_scheduler="redbeat.RedBeatScheduler",
    redbeat_key_prefix="scraper:redbeat:",
)


class DispatchError(RuntimeError):
    pass


def dispatch_scrape(db, url, mode, **options):
    job = ScrapeJob(url=url, mode=mode, status="queued")
    db.add(job)
    db.commit()  # Workers need to see this row before dispatch.
    try:
        task = scrape_url.delay(url, job_id=job.id, mode=mode, **options)
    except Exception as exc:
        db.rollback()
        job.status = "failed"
        job.finished_at = utcnow()
        job.error = "Could not submit the scrape to the queue."
        db.commit()
        raise DispatchError(job.error) from exc

    job.celery_task_id = task.id
    db.commit()
    db.refresh(job)  # Inline execution may already be finished.
    return job


def set_job_state(job_id, status, error=None):
    if job_id is None:
        return
    with SessionLocal.begin() as db:
        job = db.get(ScrapeJob, job_id)
        if job:
            job.status = status
            job.error = error
            job.finished_at = utcnow() if status in ("done", "failed", "skipped") else None


@app.task(bind=True, max_retries=3, default_retry_delay=10)
def scrape_url(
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
):
    from scraper.fetcher import (
        fetch_page,
        fetch_page_static,
        fetch_infinite_scroll,
        fetch_with_click_through,
    )
    from pipeline.store import save_page

    try:
        set_job_state(job_id, "running")
        saved_count = 0

        if mode == "playwright":
            data = fetch_page(url, selectors=selectors)
            page = save_page(data)
            saved_count = 1 if page else 0

        elif mode == "scroll":
            data = fetch_infinite_scroll(
                url, feed_selector=feed_selector, max_scrolls=max_scrolls, selectors=selectors
            )
            page = save_page(data)
            saved_count = 1 if page else 0

        elif mode == "click_through":
            if not item_selector:
                raise ValueError("item_selector is required for click_through mode")
            results = fetch_with_click_through(
                url,
                item_selector=item_selector,
                detail_wait_selector=detail_wait_selector,
                max_items=max_items,
                selectors=selectors,
            )
            for data in results:
                page = save_page(data)
                if page:
                    saved_count += 1

        else:
            data = fetch_page_static(url, selectors=selectors)
            page = save_page(data)
            saved_count = 1 if page else 0

        if saved_count:
            set_job_state(job_id, "done")
        else:
            set_job_state(job_id, "skipped", "No pages saved. Results were empty, low quality or duplicates.")
        return {"status": "ok" if saved_count else "skipped", "url": url, "mode": mode, "saved": saved_count}
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            set_job_state(job_id, "failed", str(exc))
            raise
        set_job_state(job_id, "retrying", str(exc))
        try:
            raise self.retry(exc=exc)
        except Retry:
            raise
        except Exception as retry_error:
            set_job_state(job_id, "failed", f"Retry failed: {retry_error}")
            raise


@app.task
def run_scheduled_scrape(schedule_id: int):
    """
    Fired by RedBeat on the configured cron. Creates a fresh ScrapeJob row
    (so it shows up in the normal job history/UI) then delegates to scrape_url,
    and stamps last_triggered_at on the schedule.
    """
    db = SessionLocal()
    try:
        schedule = db.query(ScheduledScrape).filter_by(id=schedule_id).first()
        if not schedule or not schedule.enabled:
            return {"status": "skipped", "reason": "schedule missing or disabled"}

        selectors = json.loads(schedule.selectors_json) if schedule.selectors_json else None
        job = dispatch_scrape(
            db, schedule.url, schedule.mode,
            feed_selector=schedule.feed_selector,
            max_scrolls=schedule.max_scrolls,
            item_selector=schedule.item_selector,
            detail_wait_selector=schedule.detail_wait_selector,
            max_items=schedule.max_items,
            selectors=selectors,
        )
        schedule.last_triggered_at = utcnow()
        db.commit()
        return {"status": "ok", "schedule_id": schedule_id, "job_id": job.id}
    finally:
        db.close()
