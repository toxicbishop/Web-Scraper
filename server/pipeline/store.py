import json
import redis
import os
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from dotenv import load_dotenv

load_dotenv()
from models.db import PRIMARY, SessionLocal, ScrapedPage, ScrapeJob, PageVersion, utcnow
from models.jobs import ACTIVE, JobStopped, transition
from scraper.content import LEGACY_TEXT_LIMIT

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
r = redis.from_url(
    REDIS_URL, socket_connect_timeout=1, socket_timeout=1,
    retry=redis.retry.Retry(redis.backoff.NoBackoff(), 0),
)

DEDUP_KEY_PREFIX = "scraper:seen:"
DEDUP_TTL = 60 * 60 * 24 * 7

MIN_CONTENT_CHARS = 40  # below this, treat as empty/garbage


def seen_key(content_hash, owner_id):
    namespace = "" if owner_id == PRIMARY else owner_id + ":"
    return DEDUP_KEY_PREFIX + namespace + content_hash


def is_duplicate(content_hash: str, owner_id=PRIMARY) -> bool:
    try:
        return r.exists(seen_key(content_hash, owner_id)) == 1
    except redis.RedisError:
        return True  # Fall back to checking the database on cache failure.


def mark_seen(content_hash: str, owner_id=PRIMARY):
    try:
        r.setex(seen_key(content_hash, owner_id), DEDUP_TTL, "1")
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


def duplicate_new_url(db, owner_id, url, content_hash):
    pages = db.query(ScrapedPage.id).filter_by(owner_id=owner_id)
    duplicate = (pages.filter_by(content_hash=content_hash, status="done").exists()
                 & ~pages.filter_by(url=url).exists())
    # Warm duplicates can be skipped without taking a write lock. The cache
    # alone never decides whether a page is saved.
    if is_duplicate(content_hash, owner_id) and db.query(duplicate).scalar():
        return True
    # Serialize first writers of this content. A unique constraint on the
    # hash would incorrectly prevent two existing URLs from converging.
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": seen_key(content_hash, owner_id)})
    return db.query(duplicate).scalar()


def save_page(data: dict, *, job_id=None, progress=90):
    if is_low_quality(data):
        print(f"[pipeline] Low-quality result skipped: {data['url']}")
        return None

    with SessionLocal() as db:
        owner_id = PRIMARY
        if job_id is not None:
            job = db.get(ScrapeJob, job_id)
            if not job or job.status not in ACTIVE:
                raise JobStopped
            owner_id = job.owner_id
        if duplicate_new_url(db, owner_id, data["url"], data["content_hash"]):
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
        statement = insert(ScrapedPage).values(owner_id=owner_id, url=data["url"], **values)
        statement = statement.on_conflict_do_update(index_elements=["owner_id", "url"], set_={"url": data["url"]})
        page = db.scalars(statement.returning(ScrapedPage)).one()
        changed = page.content_hash != values["content_hash"] or page.title != values["title"]
        # Legacy hashes covered all text even when storage clipped the body.
        # A matching revisit can restore that snapshot without a false change.
        if (page.content_hash == values["content_hash"] and len(page.content or "") == LEGACY_TEXT_LIMIT
                and len(values["content"]) > LEGACY_TEXT_LIMIT and values["content"].startswith(page.content)):
            page.content = values["content"]
            db.query(PageVersion).filter_by(page_id=page.id, number=page.version_count,
                                             content_hash=page.content_hash).update({"content": page.content})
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

    mark_seen(data["content_hash"], owner_id)
    return page
