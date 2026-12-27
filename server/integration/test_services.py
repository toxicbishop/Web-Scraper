"""Use a dedicated PostgreSQL database and Redis instance, as in CI."""
import os
import json
import secrets
import sys
import unittest
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@unittest.skipUnless(os.getenv("SCRAPER_TEST_DATABASE") and os.getenv("SCRAPER_TEST_REDIS"),
                     "Requires isolated PostgreSQL and Redis services")
class ServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.dict(
            os.environ, PYTHON_DOTENV_DISABLED="1", DATABASE_URL=os.environ["SCRAPER_TEST_DATABASE"],
            REDIS_URL=os.environ["SCRAPER_TEST_REDIS"], CELERY_ALWAYS_EAGER="false",
            AUTH_USERNAME="integration", AUTH_PASSWORD=secrets.token_urlsafe(24),
            AUTH_PASSWORD_HASH="", SECRET_KEY=secrets.token_urlsafe(32),
        ))
        from api.main import app
        from pipeline import store
        cls.store = store
        cls.client = cls.enterClassContext(TestClient(app))
        login = cls.client.post("/api/token", json={"username": "integration",
                                                    "password": os.environ["AUTH_PASSWORD"]})
        cls.client.headers.update({"Authorization": "Bearer " + login.json()["access_token"]})

    def setUp(self):
        self.url = f"https://example.org/{uuid4().hex}"

    def test_concurrent_writes_and_restoration_with_a_warm_cache(self):
        from scraper.fetcher import parse_html
        data = parse_html(self.url, f"<title>{self.url}</title>")
        key = "scraper:seen:" + data["content_hash"]
        self.addCleanup(self.store.r.delete, key)
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: self.store.save_page(data).id, range(8)))
        self.assertEqual(len(set(ids)), 1)
        history = self.client.get(f"/api/data/{ids[0]}/versions").json()
        self.assertEqual(history["total"], 1)
        self.assertGreater(self.store.r.ttl(key), 0)
        self.assertEqual(self.client.delete(f"/api/data/{ids[0]}").status_code, 200)
        restored = self.store.save_page(data)
        self.addCleanup(self.client.delete, f"/api/data/{restored.id}")
        self.assertEqual(self.client.get(f"/api/data/{restored.id}").json()["url"], self.url)

    def test_concurrent_page_changes_keep_every_version_in_order(self):
        from scraper.fetcher import parse_html
        pages = [parse_html(self.url, f"<title>{self.url} version {n}</title>") for n in range(8)]
        for data in pages:
            self.addCleanup(self.store.r.delete, "scraper:seen:" + data["content_hash"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda data: self.store.save_page(data).id, pages))
        self.assertEqual(len(set(ids)), 1)
        path = f"/api/data/{ids[0]}"
        self.addCleanup(self.client.delete, path)
        current = self.client.get(path).json()
        history = self.client.get(path + "/versions").json()["items"]
        self.assertEqual([v["number"] for v in history], list(range(8, 0, -1)))
        self.assertEqual(history[0]["title"], current["title"])
        self.assertEqual({v["title"] for v in history}, {p["title"] for p in pages})

    def test_schedule_lifecycle_updates_live_redis_entry(self):
        # No outbound DNS or worker is needed to exercise schedule registration.
        with patch("api.main.validate_public_http_url", return_value=self.url):
            created = self.client.post("/api/schedules", json={"url": self.url, "minute": "*/15"})
        self.assertEqual(created.status_code, 200)
        schedule_id = created.json()["id"]
        path = f"/api/schedules/{schedule_id}"
        key = f"scraper:redbeat:schedule:{schedule_id}"
        self.addCleanup(self.client.delete, path)
        self.assertTrue(self.store.r.exists(key))
        for enabled in [False, True]:
            response = self.client.patch(path, params={"enabled": enabled})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(bool(self.store.r.exists(key)), enabled)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertFalse(self.store.r.exists(key))

    def test_queued_pagination_and_change_notification(self):
        from celery.contrib.testing.worker import start_worker
        from requests import Response
        from workers.tasks import app

        # Real broker, worker and storage, with only the external HTTP boundary stubbed.
        url = f"https://93.184.216.34/{uuid4().hex}"
        site = {url: f'<title>{url}</title><a href="?p=2" rel="next">More</a>',
                url + "?p=2": "<title>Products</title><b>$15</b>"}
        notifications = []

        def serve(target, **kwargs):
            response = Response()
            response.status_code = 200
            response._content = site[target].encode()
            response._content_consumed = True
            return response

        def receive(target, **kwargs):
            notifications.append(json.loads(kwargs["data"]))
            response = Response()
            response.status_code = 204
            response._content_consumed = True
            return response

        def wait_for_job(job_id, expect_delivery=False):
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                result = self.client.get(f"/api/status/{job_id}").json()
                if result["status"] in ("failed", "retrying", "skipped"):
                    self.fail(result["error"])
                if result["status"] == "done" and (not expect_delivery or
                        result["events"][-1]["message"] == "Webhook delivered"):
                    return result
                time.sleep(0.15)
            self.fail(f"Job {job_id} did not finish")

        with patch.dict(os.environ, WEBHOOK_URL="https://93.184.216.34/events"), \
                patch("requests.get", side_effect=serve), patch("requests.post", side_effect=receive), \
                patch("scraper.fetcher.RATE_LIMIT_DELAY", 0), \
                start_worker(app, pool="solo", perform_ping_check=False, concurrency=1):
            first = self.client.post("/api/scrape", json={
                "url": url, "mode": "pagination", "max_pages": 2,
                "selectors": {"price": "b"}, "notify_on": "changes",
            }).json()
            original = wait_for_job(first["job_id"])
            self.assertEqual(len(original["results"]), 2)
            for page in original["results"]:
                self.addCleanup(self.client.delete, f"/api/data/{page['id']}")
            self.assertEqual(notifications, [])
            site[url + "?p=2"] = "<title>Products</title><b>$20</b>"
            retry = self.client.post(f"/api/jobs/{first['job_id']}/retry").json()
            updated = wait_for_job(retry["job_id"], expect_delivery=True)
            self.assertEqual([p["version_count"] for p in updated["results"]], [1, 2])
            self.assertEqual(len(notifications), 1)
            self.assertEqual(notifications[0]["changes"], [
                {"page_id": original["results"][1]["id"], "url": url + "?p=2", "version": 2},
            ])
