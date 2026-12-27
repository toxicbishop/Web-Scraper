import csv
import io
import json
import os
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import func, select
from boto3.s3.transfer import TransferConfig

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from boto3.exceptions import S3UploadFailedError

from models.db import PRIMARY, SessionLocal, ScrapedPage
from scraper.content import legacy_truncation

S3_BUCKET = os.getenv("S3_BUCKET", "")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")


def _parse_extracted(raw: str | None):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _pages(owner_id, *, preview=False):
    """Read a stable, descending ID range and return the connection between batches."""
    # Full bodies may now approach the 2 MiB document limit.
    batch_size = 100 if preview else 8
    content = func.substr(ScrapedPage.content, 1, 500) if preview else ScrapedPage.content
    query = (select(ScrapedPage.id, ScrapedPage.url, ScrapedPage.title, ScrapedPage.content_hash,
                    ScrapedPage.scraped_at, ScrapedPage.last_seen_at, content.label("content"),
                    ScrapedPage.extracted_data)
             .where(ScrapedPage.owner_id == owner_id, ScrapedPage.status == "done")
             .order_by(ScrapedPage.id.desc()).limit(batch_size))
    cursor = None
    while True:
        stmt = query if cursor is None else query.where(ScrapedPage.id < cursor)
        with SessionLocal() as db:
            batch = db.execute(stmt).all()
        yield from batch
        if len(batch) < batch_size:
            return
        cursor = batch[-1].id


def pages_to_csv(full: bool = False, *, owner_id=PRIMARY):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    content_col = "content" if full else "content_preview"
    writer.writerow(["id", "url", "title", "content_hash", "scraped_at", "last_seen_at",
                     *(["content_truncated"] if full else []), content_col, "extracted_data"])
    yield buffer.getvalue()
    for page in _pages(owner_id, preview=not full):
        buffer.seek(0)
        buffer.truncate()
        content = page.content or ""
        if not full:
            content = content[:500].replace("\n", " ")
        flags = [str(legacy_truncation(page, _parse_extracted(page.extracted_data))).lower()] if full else []
        writer.writerow([
            page.id, page.url, page.title or "", page.content_hash or "",
            page.scraped_at.isoformat() if page.scraped_at else "",
            page.last_seen_at.isoformat() if page.last_seen_at else "",
            *flags, content, page.extracted_data or "",
        ])
        yield buffer.getvalue()


def pages_to_json(*, owner_id=PRIMARY):
    yield "["
    for index, page in enumerate(_pages(owner_id)):
        prefix = ",\n" if index else ""
        extracted = _parse_extracted(page.extracted_data)
        yield prefix + json.dumps({
            "id": page.id,
            "url": page.url,
            "title": page.title or "",
            "content": page.content or "",
            "content_hash": page.content_hash or "",
            "extracted_data": extracted,
            "content_truncated": legacy_truncation(page, extracted),
            "scraped_at": page.scraped_at.isoformat() if page.scraped_at else None,
            "last_seen_at": page.last_seen_at.isoformat() if page.last_seen_at else None,
        })
    yield "]"


def pages_to_markdown(*, owner_id=PRIMARY):
    yield "# Scraped Pages\n\n"
    for p in _pages(owner_id):
        heading = p.title or p.url
        scraped = p.scraped_at.isoformat() if p.scraped_at else ""
        lines = [
            f"## {heading}",
            f"- **URL**: {p.url}",
            f"- **Scraped**: {scraped}",
        ]
        extracted = _parse_extracted(p.extracted_data)
        if legacy_truncation(p, extracted):
            lines.append("- Saved text was truncated at 50,000 characters.")
        if extracted and isinstance(extracted, dict):
            if extracted.get("meta_description"):
                lines.append(f"- **Description**: {extracted['meta_description']}")
            if extracted.get("fields"):
                lines.append("- **Extracted Fields**:")
                for k, v in extracted["fields"].items():
                    lines.append(f"  - `{k}`: {v}")
        lines.append("")
        lines.append(p.content or "")
        lines.append("\n---\n")
        yield "\n".join(lines) + "\n"


class CSVStream(io.RawIOBase):
    """Give boto3 a non-seekable stream so multipart uploads start before the last row."""
    def __init__(self, owner_id):
        self.chunks = pages_to_csv(owner_id=owner_id)
        self.remaining = memoryview(b"")

    def readable(self):
        return True

    def readinto(self, target):
        if not self.remaining:
            chunk = next(self.chunks, None)
            if chunk is None:
                return 0
            self.remaining = memoryview(chunk.encode("utf-8"))
        count = min(len(target), len(self.remaining))
        target[:count] = self.remaining[:count]
        self.remaining = self.remaining[count:]
        return count

    def close(self):
        self.chunks.close()
        super().close()


def upload_csv_to_s3(bucket: str = None, key_prefix: str = "scraper-exports", *, owner_id=PRIMARY) -> dict:
    bucket = bucket or S3_BUCKET
    if not bucket:
        raise ValueError("No S3 bucket configured (set S3_BUCKET or pass one explicitly)")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if any(part in (".", "..") for part in key_prefix.split("/")):
        raise ValueError("Invalid key prefix")
    prefix = key_prefix.strip("/")
    if owner_id != PRIMARY:
        prefix = f"accounts/{owner_id}/{prefix}"
    key = f"{prefix}/scraped_pages_{timestamp}_{uuid4().hex}.csv"
    try:
        with io.BufferedReader(CSVStream(owner_id), buffer_size=65536) as buffer:
            s3 = boto3.client("s3", region_name=AWS_REGION)
            s3.upload_fileobj(buffer, bucket, key, ExtraArgs={"ContentType": "text/csv"},
                              Config=TransferConfig(use_threads=False))
    except (ClientError, BotoCoreError, S3UploadFailedError) as exc:
        raise RuntimeError("S3 upload failed. Check the bucket, credentials and region.") from exc

    return {
        "bucket": bucket,
        "key": key,
        "url": f"https://{bucket}.s3.{AWS_REGION}.amazonaws.com/{key}",
    }
