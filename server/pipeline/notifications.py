"""Opt-in, best-effort delivery after a job reaches a committed final state."""
import hashlib
import hmac
import json
import logging
import os

import requests

from models import db as database
from models.db import JobEvent, PageVersion, ScrapeJob, ScrapedPage
from scraper.security import validate_public_http_url

logger = logging.getLogger(__name__)


def deliver(payload):
    url = validate_public_http_url(os.getenv("WEBHOOK_URL", ""))
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    secret = os.getenv("WEBHOOK_SECRET")
    if secret:
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-Scraper-Signature"] = "sha256=" + digest
    response = requests.post(url, data=body, headers=headers, timeout=(3, 5),
                             allow_redirects=False, stream=True)
    try:
        return 200 <= response.status_code < 300
    finally:
        response.close()


def notify_job(job_id, notify_on):
    if notify_on not in ("changes", "finished"):
        return
    try:
        with database.SessionLocal() as db:
            job = db.get(ScrapeJob, job_id)
            rows = (db.query(PageVersion.page_id, PageVersion.number, ScrapedPage.url)
                    .join(ScrapedPage, ScrapedPage.id == PageVersion.page_id)
                    .filter(ScrapedPage.owner_id == job.owner_id, PageVersion.job_id == job_id, PageVersion.number > 1)
                    .order_by(PageVersion.id).all())
            if not rows and notify_on == "changes":
                job.webhook_status = "unchanged"
                db.commit()
                return
            payload = {
                "event": "page.changed" if notify_on == "changes" else "job.finished",
                "job_id": job.id, "url": job.url, "status": job.status,
                "finished_at": job.finished_at.isoformat() + "Z",
                "changes": [{"page_id": pid, "version": number, "url": url} for pid, number, url in rows],
            }
            progress = job.progress
        try:
            success = deliver(payload)
        except Exception:
            # Request errors can contain a private webhook path or query string.
            success = False
        with database.SessionLocal.begin() as db:
            db.get(ScrapeJob, job_id).webhook_status = "delivered" if success else "failed"
            db.add(JobEvent(job_id=job_id, status=payload["status"], progress=progress,
                            message="Webhook delivered" if success else "Webhook delivery failed"))
    except Exception:
        # A notification failure must never trigger a retry of the scrape itself.
        logger.warning("Could not process webhook for job %s", job_id)
