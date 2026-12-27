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

    def test_concurrent_new_urls_with_the_same_content_are_deduplicated(self):
        from scraper.fetcher import parse_html
        from threading import Barrier
        data = parse_html(self.url, f"<title>{self.url}</title>")
        self.addCleanup(self.store.r.delete, "scraper:seen:" + data["content_hash"])
        ready = Barrier(4)

        def save(index):
            ready.wait(timeout=5)
            return self.store.save_page(dict(data, url=f"{self.url}/{index}"))

        with ThreadPoolExecutor(max_workers=4) as pool:
            pages = [page for page in pool.map(save, range(4)) if page]
        for page in pages:
            self.addCleanup(self.client.delete, f"/api/data/{page.id}")
        self.assertEqual(len(pages), 1)
        self.assertEqual(self.client.get("/api/data", params={"domain": "example.org", "q": self.url}).json()["total"], 1)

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

    def test_reconciliation_repairs_missing_stale_and_orphaned_entries(self):
        from redbeat import RedBeatSchedulerEntry
        from redbeat.schedulers import ensure_conf, get_redis
        from scheduler.manager import reconcile_schedules
        from workers.tasks import app

        with patch("api.main.validate_public_http_url", return_value=self.url):
            created = self.client.post("/api/schedules", json={"url": self.url, "minute": "*/15"})
        self.assertEqual(created.status_code, 200)
        schedule_id = created.json()["id"]
        path = f"/api/schedules/{schedule_id}"
        self.addCleanup(self.client.delete, path)
        conf = ensure_conf(app)
        redis = get_redis(app)
        key = f"{conf.key_prefix}schedule:{schedule_id}"
        orphan = f"{conf.key_prefix}schedule:-{uuid4().int}"
        self.addCleanup(lambda: redis.pipeline().zrem(conf.schedule_key, orphan).delete(orphan).execute())
        original = RedBeatSchedulerEntry.from_key(key, app=app)
        generation = original.args[1]
        original.args = [schedule_id, "stale"]
        original.save()
        redis.zadd(conf.schedule_key, {orphan: 0})
        reconcile_schedules()
        self.assertEqual(RedBeatSchedulerEntry.from_key(key, app=app).args, [schedule_id, generation])
        self.assertIsNone(redis.zscore(conf.schedule_key, orphan))
        redis.delete(key)
        reconcile_schedules()
        self.assertEqual(RedBeatSchedulerEntry.from_key(key, app=app).args, [schedule_id, generation])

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
            return None

        with patch.dict(os.environ, WEBHOOK_URL="https://93.184.216.34/events"), \
                patch("scraper.fetcher.public_get", side_effect=serve), patch("pipeline.notifications.public_post", side_effect=receive), \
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

    def test_separate_clients_share_one_domain_limit(self):
        import redis
        from scraper.throttle import wait_for_domain
        host = f"{uuid4().hex}.example.org"
        clients = [redis.from_url(os.environ["SCRAPER_TEST_REDIS"]) for _ in range(4)]
        for client in clients:
            self.addCleanup(client.close)

        def acquire(i):
            wait_for_domain(f"https://{host}/page{i}", 0.10, client=clients[i])
            return time.monotonic()

        with ThreadPoolExecutor(max_workers=4) as pool:
            times = sorted(pool.map(acquire, range(4)))
        self.assertGreaterEqual(times[-1] - times[0], 0.26)
        self.assertGreater(clients[0].pttl("scraper:rate:" + host), 0)

    def test_upgrade_previous_postgres_schema(self):
        from sqlalchemy import create_engine, make_url
        from models.migrations import upgrade
        from models.db import Base
        schema = "migration_" + uuid4().hex
        test_url = make_url(os.environ["SCRAPER_TEST_DATABASE"]).set(drivername="postgresql+psycopg2")
        engine = create_engine(test_url, connect_args={"options": "-csearch_path=" + schema})
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            conn.exec_driver_sql("CREATE TABLE scraped_pages (id SERIAL PRIMARY KEY, "
                                 "url VARCHAR NOT NULL UNIQUE, title VARCHAR, content TEXT, "
                                 "content_hash VARCHAR, status VARCHAR, scraped_at TIMESTAMP, last_seen_at TIMESTAMP)")
            conn.exec_driver_sql("INSERT INTO scraped_pages(url,title) VALUES ('https://example.org','Original')")
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda e: upgrade(e, Base.metadata), [engine, engine]))
            with engine.begin() as conn:
                self.assertEqual(tuple(conn.exec_driver_sql("SELECT title,owner_id FROM scraped_pages").one()),
                                 ("Original", "primary"))
                self.assertEqual(conn.exec_driver_sql("SELECT hostname FROM scraped_pages").scalar(), "example.org")
                conn.exec_driver_sql("INSERT INTO scraped_pages(url,owner_id) VALUES ('https://example.org','member')")
                self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM scraped_pages").scalar(), 2)
        finally:
            with engine.begin() as conn:
                conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
