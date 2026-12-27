"""Keep each state change and its execution log in the same transaction."""
from sqlalchemy import update

from models.db import JobEvent, ScrapeJob, utcnow

ACTIVE = ("queued", "running", "retrying")


class JobStopped(Exception):
    """A cancelled or completed job cannot be restarted by a late delivery."""


def transition(db, job_id, status, message, progress=None, error=None, page=None):
    values = dict(status=status, error=error, finished_at=None if status in ACTIVE else utcnow())
    if progress is not None:
        values["progress"] = progress
    # An atomic condition prevents a late worker from overwriting a cancellation.
    current = db.execute(
        update(ScrapeJob)
        .where(ScrapeJob.id == job_id, ScrapeJob.status.in_(ACTIVE))
        .values(**values)
        .returning(ScrapeJob.progress)
    ).one_or_none()
    if current is None:
        raise JobStopped
    db.add(JobEvent(
        job_id=job_id, status=status, message=message, progress=current[0] or 0,
        page_id=page.id if page else None, page_hash=page.content_hash if page else None,
        page_version=page.version_count if page else None,
    ))
