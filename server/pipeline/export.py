import csv
import io
import json
import os
from datetime import datetime, timezone
from tempfile import SpooledTemporaryFile

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from boto3.exceptions import S3UploadFailedError

from models.db import SessionLocal, ScrapedPage

S3_BUCKET = os.getenv("S3_BUCKET", "")
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")


def _parse_extracted(raw: str | None):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _pages():
    with SessionLocal() as db:
        yield from (
            db.query(ScrapedPage)
            .filter_by(status="done")
            .order_by(ScrapedPage.scraped_at.desc(), ScrapedPage.id.desc())
            .yield_per(100)
        )


def pages_to_csv(full: bool = False):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    content_col = "content" if full else "content_preview"
    writer.writerow(["id", "url", "title", "content_hash", "scraped_at", "last_seen_at", content_col, "extracted_data"])
    yield buffer.getvalue()
    for page in _pages():
        buffer.seek(0)
        buffer.truncate()
        content = page.content or ""
        if not full:
            content = content[:500].replace("\n", " ")
        writer.writerow([
            page.id, page.url, page.title or "", page.content_hash or "",
            page.scraped_at.isoformat() if page.scraped_at else "",
            page.last_seen_at.isoformat() if page.last_seen_at else "",
            content, page.extracted_data or "",
        ])
        yield buffer.getvalue()


def pages_to_json():
    yield "["
    for index, page in enumerate(_pages()):
        prefix = ",\n" if index else ""
        yield prefix + json.dumps({
            "id": page.id,
            "url": page.url,
            "title": page.title or "",
            "content": page.content or "",
            "content_hash": page.content_hash or "",
            "extracted_data": _parse_extracted(page.extracted_data),
            "scraped_at": page.scraped_at.isoformat() if page.scraped_at else None,
            "last_seen_at": page.last_seen_at.isoformat() if page.last_seen_at else None,
        })
    yield "]"


def pages_to_markdown():
    yield "# Scraped Pages\n\n"
    for p in _pages():
        heading = p.title or p.url
        scraped = p.scraped_at.isoformat() if p.scraped_at else ""
        lines = [
            f"## {heading}",
            f"- **URL**: {p.url}",
            f"- **Scraped**: {scraped}",
        ]
        extracted = _parse_extracted(p.extracted_data)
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


def upload_csv_to_s3(bucket: str = None, key_prefix: str = "scraper-exports") -> dict:
    bucket = bucket or S3_BUCKET
    if not bucket:
        raise ValueError("No S3 bucket configured (set S3_BUCKET or pass one explicitly)")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = f"{key_prefix}/scraped_pages_{timestamp}.csv"
    try:
        with SpooledTemporaryFile(max_size=8 * 1024 * 1024) as buffer:
            for chunk in pages_to_csv():
                buffer.write(chunk.encode("utf-8"))
            buffer.seek(0)
            s3 = boto3.client("s3", region_name=AWS_REGION)
            s3.upload_fileobj(buffer, bucket, key, ExtraArgs={"ContentType": "text/csv"})
    except (ClientError, BotoCoreError, S3UploadFailedError) as exc:
        raise RuntimeError("S3 upload failed. Check the bucket, credentials and region.") from exc

    return {
        "bucket": bucket,
        "key": key,
        "url": f"https://{bucket}.s3.{AWS_REGION}.amazonaws.com/{key}",
    }
