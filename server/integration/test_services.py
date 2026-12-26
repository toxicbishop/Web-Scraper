"""Use a dedicated PostgreSQL database and Redis instance, as in CI."""
import os
import secrets
import sys
import unittest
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
        self.assertGreater(self.store.r.ttl(key), 0)
        self.assertEqual(self.client.delete(f"/api/data/{ids[0]}").status_code, 200)
        restored = self.store.save_page(data)
        self.addCleanup(self.client.delete, f"/api/data/{restored.id}")
        self.assertEqual(self.client.get(f"/api/data/{restored.id}").json()["url"], self.url)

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
