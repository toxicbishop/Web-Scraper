"""Shared text identity rules for new scrapes and legacy snapshots."""
import hashlib
import json

LEGACY_TEXT_LIMIT = 50000


def content_digest(content, fields):
    if fields:
        content = f"{content}\n{json.dumps(fields, sort_keys=True)}"
    return hashlib.sha256(content.encode()).hexdigest()


def legacy_truncation(page, extracted):
    # A complete 50,000-character page will still match its original digest.
    if len(page.content or "") != LEGACY_TEXT_LIMIT:
        return False
    fields = extracted.get("fields") if isinstance(extracted, dict) else None
    return content_digest(page.content, fields) != page.content_hash
