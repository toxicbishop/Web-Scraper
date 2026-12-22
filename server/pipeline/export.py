import csv
import io
import json
import os
from datetime import datetime

import boto3
from botocore.exceptions import ClientError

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


def pages_to_csv(full: bool = False) -> io.StringIO:
    """Streams all scraped pages into an in-memory CSV buffer."""
    db = SessionLocal()
    try:
        pages = (
            db.query(ScrapedPage)
            .filter_by(status="done")
            .order_by(ScrapedPage.scraped_at.desc(), ScrapedPage.id.desc())
            .all()
        )

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        content_col = "content" if full else "content_preview"
        writer.writerow(["id", "url", "title", "content_hash", "scraped_at", "last_seen_at", content_col, "extracted_data"])

        for p in pages:
            text_val = p.content or ""
            if not full:
                text_val = text_val[:500].replace("\n", " ")
            writer.writerow([
                p.id,
                p.url,
                p.title or "",
                p.content_hash or "",
                p.scraped_at.isoformat() if p.scraped_at else "",
                p.last_seen_at.isoformat() if p.last_seen_at else "",
                text_val,
                p.extracted_data or "",
            ])

        buffer.seek(0)
        return buffer
    finally:
        db.close()


def pages_to_json() -> str:
    """Serializes all scraped pages as formatted JSON."""
    db = SessionLocal()
    try:
        pages = (
            db.query(ScrapedPage)
            .filter_by(status="done")
            .order_by(ScrapedPage.scraped_at.desc(), ScrapedPage.id.desc())
            .all()
        )
        payload = [
            {
                "id": p.id,
                "url": p.url,
                "title": p.title or "",
                "content": p.content or "",
                "content_hash": p.content_hash or "",
                "extracted_data": _parse_extracted(p.extracted_data),
                "scraped_at": p.scraped_at.isoformat() if p.scraped_at else None,
                "last_seen_at": p.last_seen_at.isoformat() if p.last_seen_at else None,
            }
            for p in pages
        ]
        return json.dumps(payload, indent=2)
    finally:
        db.close()


def pages_to_markdown() -> str:
    """Formats all scraped pages as a Markdown document."""
    db = SessionLocal()
    try:
        pages = (
            db.query(ScrapedPage)
            .filter_by(status="done")
            .order_by(ScrapedPage.scraped_at.desc(), ScrapedPage.id.desc())
            .all()
        )
        sections = ["# Scraped Pages\n"]
        for p in pages:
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
            sections.append("\n".join(lines))
        return "\n".join(sections)
    finally:
        db.close()


def upload_csv_to_s3(bucket: str = None, key_prefix: str = "scraper-exports") -> dict:
    """
    Generates the CSV and uploads it to S3. Requires standard AWS credentials
    to be available in the environment (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
    or an attached IAM role) — this function doesn't handle credential setup.
    """
    bucket = bucket or S3_BUCKET
    if not bucket:
        raise ValueError("No S3 bucket configured (set S3_BUCKET or pass one explicitly)")

    buffer = pages_to_csv()
    timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    key = f"{key_prefix}/scraped_pages_{timestamp}.csv"

    s3 = boto3.client("s3", region_name=AWS_REGION)
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=buffer.getvalue().encode("utf-8"), ContentType="text/csv")
    except ClientError as e:
        raise RuntimeError(f"S3 upload failed: {e}")

    return {
        "bucket": bucket,
        "key": key,
        "url": f"https://{bucket}.s3.{AWS_REGION}.amazonaws.com/{key}",
    }
