import json
import redis
import os
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()
from models.db import SessionLocal, ScrapedPage

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
r = redis.from_url(REDIS_URL)

DEDUP_KEY_PREFIX = "scraper:seen:"
DEDUP_TTL = 60 * 60 * 24 * 7

MIN_CONTENT_CHARS = 40  # below this, treat as empty/garbage

_memory_seen = set()


def is_duplicate(content_hash: str) -> bool:
    try:
        return r.exists(f"{DEDUP_KEY_PREFIX}{content_hash}") == 1
    except Exception:
        return content_hash in _memory_seen


def mark_seen(content_hash: str):
    try:
        r.setex(f"{DEDUP_KEY_PREFIX}{content_hash}", DEDUP_TTL, "1")
    except Exception:
        _memory_seen.add(content_hash)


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


def save_page(data: dict):
    if is_low_quality(data):
        print(f"[pipeline] Low-quality result skipped: {data['url']}")
        return None

    if is_duplicate(data["content_hash"]):
        print(f"[pipeline] Duplicate skipped: {data['url']}")
        return None

    extracted = data.get("extracted_data")
    extracted_json = json.dumps(extracted) if extracted else None

    db = SessionLocal()
    try:
        existing = db.query(ScrapedPage).filter_by(url=data["url"]).first()

        if existing:
            existing.content = data["content"]
            existing.title = data["title"]
            existing.content_hash = data["content_hash"]
            existing.extracted_data = extracted_json
            existing.last_seen_at = datetime.utcnow()
            existing.status = "done"
            db.commit()
            db.refresh(existing)
            page = existing
        else:
            page = ScrapedPage(
                url=data["url"],
                title=data["title"],
                content=data["content"],
                content_hash=data["content_hash"],
                extracted_data=extracted_json,
                status="done",
            )
            db.add(page)
            db.commit()
            db.refresh(page)

        mark_seen(data["content_hash"])
        return page

    except Exception as e:
        db.rollback()
        raise e
    finally:
        db.close()
