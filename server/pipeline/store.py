import json
import redis
import os
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from dotenv import load_dotenv

load_dotenv()
from models.db import SessionLocal, ScrapedPage, PageVersion, utcnow
from models.jobs import transition

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
r = redis.from_url(
    REDIS_URL, socket_connect_timeout=1, socket_timeout=1,
    retry=redis.retry.Retry(redis.backoff.NoBackoff(), 0),
)

DEDUP_KEY_PREFIX = "scraper:seen:"
DEDUP_TTL = 60 * 60 * 24 * 7

MIN_CONTENT_CHARS = 40  # below this, treat as empty/garbage


def is_duplicate(content_hash: str) -> bool:
    try:
        return r.exists(f"{DEDUP_KEY_PREFIX}{content_hash}") == 1
    except redis.RedisError:
        return True  # Fall back to checking the database on cache failure.


def mark_seen(content_hash: str):
    try:
        r.setex(f"{DEDUP_KEY_PREFIX}{content_hash}", DEDUP_TTL, "1")
    except redis.RedisError:
        pass  # A cache outage must not invalidate a committed page.


def is_low_quality(data: dict) -> bool:
    """
    Data-quality gate: reject pages with no usable signal.
    Mirrors the lead-scraper pattern of `if not phone and not website: return None`
    — here, no title AND near-empty content means the fetch likely failed silently
    (blocked, redirected to a captcha, JS didn't render, etc.) rather than
    genuinely having nothing to scrape.
    """
    title = (data.get("title") or "").strip()
    content = (data.get("content") or "").strip()
    return not title and len(content) < MIN_CONTENT_CHARS


def snapshot(db, page, when, job_id):
    page.version_count += 1
    db.add(PageVersion(
        page_id=page.id, number=page.version_count, job_id=job_id, created_at=when,
        title=page.title, content=page.content, content_hash=page.content_hash,
        extracted_data=page.extracted_data,
    ))


def save_page(data: dict, *, job_id=None, progress=90):
    if is_low_quality(data):
        print(f"[pipeline] Low-quality result skipped: {data['url']}")
        return None

    # Redis remembers historical versions. Only suppress a new URL when a
    # current page still owns the matching content. Revisits always refresh.
    with SessionLocal() as db:
        if is_duplicate(data["content_hash"]):
            current = db.query(ScrapedPage.id).filter_by(url=data["url"]).first()
            if not current and db.query(ScrapedPage.id).filter_by(
                content_hash=data["content_hash"], status="done"
            ).first():
                return None

        fields = data.get("extracted_data")
        values = dict(
            title=data["title"], content=data["content"], content_hash=data["content_hash"],
            extracted_data=json.dumps(fields) if fields else None,
            last_seen_at=utcnow(), status="done",
        )
        # Insert or lock the current row before comparing versions. The no-op
        # conflict update returns the previous contents even for racing writers.
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        statement = insert(ScrapedPage).values(url=data["url"], **values)
        statement = statement.on_conflict_do_update(index_elements=["url"], set_={"url": data["url"]})
        page = db.scalars(statement.returning(ScrapedPage)).one()
        changed = page.content_hash != values["content_hash"] or page.title != values["title"]
        if not page.version_count:
            # Older installations have a current page but no version rows yet.
            snapshot(db, page, page.last_seen_at or page.scraped_at, None)
        for key, value in values.items():
            setattr(page, key, value)
        if changed:
            page.changed_at = values["last_seen_at"]
            snapshot(db, page, page.changed_at, job_id)
        if job_id is not None:
            # If cancellation won the race, JobStopped rolls back the page too.
            label = "Content changed" if changed else "Saved page"
            transition(db, job_id, "running", f"{label} #{page.id} · v{page.version_count}", progress, page=page)
        db.commit()
        db.refresh(page)

    mark_seen(data["content_hash"])
    return page
