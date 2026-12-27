"""Celery prefork limits and terminal state recovery in the parent process."""
import json
import logging
import os

from celery import Task
from celery.exceptions import WorkerLostError
from celery.worker.request import Request

from models import db as database
from models.jobs import JobStopped, transition
from pipeline.notifications import notify_job

logger = logging.getLogger(__name__)


def positive(name, default):
    value = int(os.getenv(name, default))
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


SOFT_SECONDS = positive("SCRAPE_SOFT_LIMIT_SECONDS", 300)
HARD_SECONDS = positive("SCRAPE_HARD_LIMIT_SECONDS", SOFT_SECONDS + 30)
if HARD_SECONDS <= SOFT_SECONDS:
    raise ValueError("SCRAPE_HARD_LIMIT_SECONDS must exceed SCRAPE_SOFT_LIMIT_SECONDS")
MEMORY_KIB = positive("WORKER_MEMORY_KIB", 512 * 1024)
TASKS_PER_CHILD = positive("WORKER_TASKS_PER_CHILD", 100)
CONCURRENCY = positive("WORKER_CONCURRENCY", 2)
MAX_STEPS = 100


def fail_interrupted_job(job_id, message):
    if job_id is None:
        return
    try:
        with database.SessionLocal.begin() as db:
            transition(db, job_id, "failed", message, error=message)
            job = db.get(database.ScrapeJob, job_id)
            notify_on = json.loads(job.options_json or "{}").get("notify_on")
        notify_job(job_id, notify_on)
    except JobStopped:
        return
    except Exception:
        logger.exception("Could not record an interrupted scrape for job %s", job_id)


class ScrapeRequest(Request):
    def on_timeout(self, soft, timeout):
        super().on_timeout(soft, timeout)
        if not soft:
            fail_interrupted_job(self.kwargs.get("job_id"), "Worker hard time limit reached")

    def on_failure(self, exc_info, *args, **kwargs):
        exc = exc_info.exception
        if isinstance(getattr(exc, "exc", exc), WorkerLostError):
            fail_interrupted_job(self.kwargs.get("job_id"), "Worker exited before the scrape completed")
        return super().on_failure(exc_info, *args, **kwargs)


class ScrapeTask(Task):
    Request = ScrapeRequest


def worker_report(app):
    report = {
        "status": "inline" if app.conf.task_always_eager else "unavailable",
        "workers": [],
        "limits": {"soft_seconds": SOFT_SECONDS, "hard_seconds": HARD_SECONDS,
                   "memory_kib": MEMORY_KIB, "tasks_per_child": TASKS_PER_CHILD},
    }
    if app.conf.task_always_eager:
        return report
    try:
        inspector = app.control.inspect(timeout=1)
        stats = inspector.stats() or {}
        active = inspector.active(safe=True) or {} if stats else {}
        # Never expose broker credentials, job arguments, or raw inspect data.
        for name, info in sorted(stats.items()):
            pool = info.get("pool") or {}
            report["workers"].append({
                "name": name, "capacity": pool.get("max-concurrency"),
                "active": len(active[name]) if name in active else None,
                "uptime": info.get("uptime"),
                "received": sum((info.get("total") or {}).values()),
            })
        if report["workers"]:
            report["status"] = "online"
    except Exception:
        logger.warning("Worker inspection unavailable")
    return report
