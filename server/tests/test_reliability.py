import os
import csv
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch, Mock

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
URL = "https://example.org/page"


class RecentHashes:
    def __init__(self):
        self.keys = set()

    def exists(self, key):
        return int(key in self.keys)

    def ping(self):
        raise ConnectionError("offline")

    def setex(self, key, ttl, value):
        self.keys.add(key)


class ScraperTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = patch.dict(os.environ, DATABASE_URL="sqlite://", AUTH_USERNAME="check",
                         AUTH_PASSWORD="temporary", AUTH_PASSWORD_HASH="",
                         SECRET_KEY="temporary-secret-only-for-reliability-tests",
                         REDIS_URL="redis://localhost:6379/0", PYTHON_DOTENV_DISABLED="1")
        env.start()
        cls.addClassCleanup(env.stop)
        from api import main
        from models import db
        from pipeline import store, export
        from workers import tasks
        cls.main, cls.db, cls.store, cls.export, cls.tasks = main, db, store, export, tasks

    def setUp(self):
        self.main.limiter.reset()
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        engine = create_engine(f"sqlite:///{root.name}/db.sqlite", connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        self.enterContext(patch.object(self.db, "engine", engine))
        self.session = sessionmaker(bind=engine)
        for module in [self.db, self.tasks, self.store, self.export]:
            self.enterContext(patch.object(module, "SessionLocal", self.session))
        self.enterContext(patch.object(self.store, "r", RecentHashes()))
        self.enterContext(patch("scraper.security.socket.getaddrinfo",
                                return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]))
        self.client = self.enterContext(TestClient(self.main.app, raise_server_exceptions=False))
        login = self.client.post("/api/token", json={"username": "check", "password": "temporary"})
        self.client.headers.update({"Authorization": "Bearer " + login.json()["access_token"]})

    def set_eager(self, enabled):
        config = self.tasks.app.conf
        self.addCleanup(config.update, task_always_eager=config.task_always_eager)
        config.update(task_always_eager=enabled)

    def save(self, title="A", url=URL):
        return self.store.save_page({"url": url, "title": title, "content": title,
                                     "content_hash": "hash-" + title})

    def schedule(self, **options):
        return self.client.post("/api/schedules", json={"url": URL, **options})

    def run_schedule(self, schedule_id):
        with self.session() as db:
            generation = db.get(self.db.ScheduledScrape, schedule_id).generation
        return self.tasks.run_scheduled_scrape.run(schedule_id, generation)

    def enqueue(self, **options):
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="job-test")):
            response = self.client.post("/api/scrape", json={"url": URL, **options})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["job_id"]


class ReliabilityTests(ScraperTestCase):
    def test_cancel_before_delivery_is_terminal(self):
        job_id = self.enqueue()
        path = f"/api/jobs/{job_id}/cancel"
        self.assertEqual(self.client.post(path).status_code, 200)
        with patch("scraper.fetcher.fetch_page_static", side_effect=AssertionError("fetched after cancel")):
            self.assertEqual(self.tasks.scrape_url.run(URL, job_id=job_id)["status"], "cancelled")
        self.assertEqual(self.client.get("/api/stats").json()["jobs_by_status"]["cancelled"], 1)
        self.assertEqual(self.client.get("/api/jobs?status=cancelled").json()["total"], 1)
        self.assertEqual(self.client.post(path).status_code, 409)

    def test_cancel_during_fetch_prevents_write_and_retry(self):
        job_id = self.enqueue()
        statuses = []

        def slow_fetch(*args, **kwargs):
            statuses.append(self.client.get(f"/api/status/{job_id}").json()["status"])
            statuses.append(self.client.post(f"/api/jobs/{job_id}/cancel").status_code)
            return {"url": URL, "title": "A", "content": "A", "content_hash": "hash-A"}

        with patch("scraper.fetcher.fetch_page_static", side_effect=slow_fetch):
            self.tasks.scrape_url.run(URL, job_id=job_id)
        self.assertEqual(statuses, ["running", 200])
        self.assertEqual(self.client.get("/api/stats").json()["total_pages"], 0)
        self.assertEqual(self.client.get(f"/api/status/{job_id}").json()["status"], "cancelled")

    def test_retry_preserves_options_and_history(self):
        options = dict(mode="click_through", item_selector=".product", max_items=3,
                       detail_wait_selector="h2", selectors={"title": "h2"})
        job_id = self.enqueue(**options)
        path = f"/api/jobs/{job_id}"
        self.assertEqual(self.client.post(path + "/retry").status_code, 409)
        self.client.post(path + "/cancel")
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="job-retry")) as send:
            response = self.client.post(path + "/retry")
        self.assertEqual(response.status_code, 200, response.text)
        new_id = response.json()["job_id"]
        self.assertNotEqual(new_id, job_id)
        for key, value in options.items():
            self.assertEqual(send.call_args.kwargs[key], value)
        self.assertEqual(self.client.get(f"/api/status/{new_id}").json()["retry_of"], job_id)
        self.assertEqual(self.client.get(f"/api/status/{job_id}").json()["status"], "cancelled")

    def test_actions_require_access_and_existing_jobs(self):
        for action in ["cancel", "retry"]:
            path = f"/api/jobs/999/{action}"
            self.assertEqual(self.client.post(path, headers={"Authorization": ""}).status_code, 401)
            self.assertEqual(self.client.post(path).status_code, 404)

    def test_cancel_pending_retry_prevents_delayed_delivery(self):
        from celery.exceptions import Retry
        job_id = self.enqueue()
        task = self.tasks.scrape_url
        with patch("scraper.fetcher.fetch_page_static", side_effect=TimeoutError("timeout")), \
                patch.object(task, "retry", side_effect=Retry()):
            with self.assertRaises(Retry):
                task.run(URL, job_id=job_id)
        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/cancel").status_code, 200)
        self.assertEqual(task.run(URL, job_id=job_id)["status"], "cancelled")
        detail = self.client.get(f"/api/status/{job_id}").json()
        self.assertEqual([event["status"] for event in detail["events"][-2:]], ["retrying", "cancelled"])
        self.assertIsNone(detail["error"])

    def test_legacy_job_has_no_invented_options_or_results(self):
        with self.session.begin() as db:
            db.add(self.db.ScrapeJob(url=URL, mode="click_through", status="done"))
        self.save()
        job = self.client.get("/api/status/1").json()
        self.assertFalse(job["can_retry"])
        self.assertEqual(job["results"], [])
        self.assertEqual(self.client.post("/api/jobs/1/retry").status_code, 409)

    def test_deleted_result_does_not_reappear_if_sqlite_reuses_the_id(self):
        job_id = self.enqueue()
        item = {"url": URL, "title": "A", "content": "A", "content_hash": "hash-A"}
        with patch("scraper.fetcher.fetch_page_static", return_value=item):
            self.tasks.scrape_url.run(URL, job_id=job_id)
        path = f"/api/status/{job_id}"
        saved_id = self.client.get(path).json()["results"][0]["id"]
        self.client.delete(f"/api/data/{saved_id}")
        self.save("A", "https://example.org/another-page")
        self.assertEqual(self.client.get(path).json()["results"], [])

    def test_live_log_and_results_are_scoped_to_the_job(self):
        self.save("other", "https://other.example.org")
        job_id = self.enqueue(mode="click_through", item_selector=".item")
        path = f"/api/status/{job_id}"
        self.assertEqual(self.client.get(path).json()["progress"], 0)
        results = [{"url": f"{URL}/{i}", "title": f"Title {i}", "content": f"Preview {i}",
                    "content_hash": f"hash-{i}"} for i in range(2)]
        with patch("scraper.fetcher.fetch_with_click_through", return_value=results):
            self.tasks.scrape_url.run(URL, job_id=job_id, mode="click_through", item_selector=".item")
        result = self.client.get(path).json()
        self.assertEqual(result["progress"], 100)
        self.assertEqual([p["content_preview"] for p in result["results"]], ["Preview 0", "Preview 1"])
        self.assertEqual(result["events"][0]["status"], "queued")
        self.assertEqual(result["events"][-1]["status"], "done")
        self.assertTrue(any(0 < event["progress"] < 100 for event in result["events"]))
        self.assertEqual(self.client.post(f"/api/jobs/{job_id}/cancel").status_code, 409)
        self.client.delete("/api/data/" + str(result["results"][0]["id"]))
        self.assertEqual(len(self.client.get(path).json()["results"]), 1)

    def test_background_demo_returns_queued_then_completes(self):
        self.set_eager(True)
        item = {"url": URL, "title": "local", "content": "text", "content_hash": "local-hash"}
        with patch("scraper.fetcher.fetch_page_static", return_value=item):
            response = self.client.post("/api/scrape?background=true", json={"url": URL})
        self.assertEqual(response.json()["status"], "queued")
        self.assertEqual(self.client.get("/api/status/1").json()["status"], "done")

    def test_deleted_page_can_be_saved_again(self):
        row = self.save()
        self.assertEqual(self.client.delete(f"/api/data/{row.id}").status_code, 200)
        self.save()
        self.assertEqual(self.client.get("/api/stats").json()["total_pages"], 1)

    def test_reverted_content_is_current_again(self):
        row = self.save()
        self.save("B")
        self.save("A")
        self.assertEqual(self.client.get(f"/api/data/{row.id}").json()["title"], "A")

    def test_unchanged_page_refreshes_last_seen_without_creating_a_copy(self):
        row = self.save()
        with self.session.begin() as session:
            session.get(self.db.ScrapedPage, row.id).last_seen_at = datetime(2001, 1, 1)
        self.save()
        with self.session() as session:
            current = session.query(self.db.ScrapedPage).one()
            self.assertEqual(current.id, row.id)
            self.assertGreater(current.last_seen_at, datetime(2001, 1, 1))

    def test_invalid_cron_and_missing_selector_never_become_active(self):
        with patch("scheduler.manager.RedBeatSchedulerEntry.save"):
            for params in [{"minute": "90"}, {"minute": "*/0"}, {"hour": "*/2xyz"},
                           {"mode": "click_through", "item_selector": "  "}]:
                with self.subTest(params=params):
                    self.assertEqual(self.schedule(**params).status_code, 400)
        self.assertEqual(self.client.get("/api/schedules").json(), [])

    def test_scheduler_write_failure_does_not_create_a_phantom_schedule(self):
        with patch("scheduler.manager.RedBeatSchedulerEntry.save", side_effect=ConnectionError):
            self.assertEqual(self.schedule().status_code, 503)
        self.assertEqual(self.client.get("/api/stats").json()["active_schedules"], 0)

    def test_failed_pause_delete_and_resume_preserve_previous_state(self):
        with patch("scheduler.manager.RedBeatSchedulerEntry.save"):
            schedule_id = self.schedule().json()["id"]
        path = f"/api/schedules/{schedule_id}"
        with patch("scheduler.manager.RedBeatSchedulerEntry.from_key", side_effect=ConnectionError):
            self.assertEqual(self.client.patch(path, params={"enabled": False}).status_code, 503)
            self.assertEqual(self.client.delete(path).status_code, 503)
        self.assertEqual(self.client.get("/api/stats").json()["active_schedules"], 1)
        with patch("scheduler.manager.RedBeatSchedulerEntry.from_key", side_effect=KeyError):
            self.assertEqual(self.client.patch(path, params={"enabled": False}).status_code, 200)
        with patch("scheduler.manager.RedBeatSchedulerEntry.save", side_effect=ConnectionError):
            self.assertEqual(self.client.patch(path, params={"enabled": True}).status_code, 503)
        self.assertEqual(self.client.get("/api/stats").json()["active_schedules"], 0)

    def test_dispatch_failure_records_failed_manual_and_scheduled_jobs(self):
        with patch("scheduler.manager.RedBeatSchedulerEntry.save"):
            schedule_id = self.schedule().json()["id"]
        with patch.object(self.tasks.scrape_url, "delay", side_effect=ConnectionError("offline")):
            response = self.client.post("/api/scrape", json={"url": URL})
            self.assertEqual(response.status_code, 503)
            with self.assertRaises(RuntimeError):
                self.run_schedule(schedule_id)
        jobs = self.client.get("/api/jobs").json()["items"]
        self.assertEqual([job["status"] for job in jobs], ["failed", "failed"])
        self.assertTrue(all(job["finished_at"] and job["error"] for job in jobs))
        self.assertIsNone(self.client.get("/api/schedules").json()[0]["last_triggered_at"])

    def test_retries_stay_active_and_final_success_has_no_stale_error(self):
        from celery.exceptions import Retry
        with self.session.begin() as session:
            session.add(self.db.ScrapeJob(url=URL))
        task = self.tasks.scrape_url
        with patch("scraper.fetcher.fetch_page_static", side_effect=TimeoutError("timeout")), \
                patch.object(task, "retry", side_effect=Retry()):
            with self.assertRaises(Retry):
                task.run(URL, job_id=1)
        pending = self.client.get("/api/status/1").json()
        self.assertEqual(pending["status"], "retrying")
        self.assertIsNone(pending["finished_at"])
        with patch("scraper.fetcher.fetch_page_static", return_value={
                "url": URL, "title": "OK", "content": "OK", "content_hash": "ok"}):
            task.run(URL, job_id=1)
        result = self.client.get("/api/status/1").json()
        self.assertEqual(result["status"], "done")
        self.assertIsNone(result["error"])
        self.assertIsNotNone(result["finished_at"])

    def test_eager_exhaustion_finishes_job_instead_of_returning_queued(self):
        self.set_eager(True)
        with patch("scraper.fetcher.fetch_page_static", side_effect=TimeoutError("timeout")):
            response = self.client.post("/api/scrape", json={"url": URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "failed")
        job = self.client.get("/api/status/1").json()
        self.assertEqual(job["error"], "timeout")
        self.assertIsNotNone(job["finished_at"])

    def test_no_usable_result_is_not_reported_as_done(self):
        with self.session.begin() as session:
            session.add(self.db.ScrapeJob(url=URL))
        with patch("scraper.fetcher.fetch_with_click_through", return_value=[]):
            self.tasks.scrape_url.run(URL, job_id=1, mode="click_through", item_selector=".card")
        job = self.client.get("/api/status/1").json()
        self.assertEqual(job["status"], "skipped")
        self.assertTrue(job["error"])

    def test_dependency_health_reports_db_and_queue_separately(self):
        self.set_eager(False)
        response = self.client.get("/api/health/services")
        self.assertEqual(response.status_code, 200)
        services = response.json()
        self.assertEqual(services["database"], "online")
        self.assertEqual(services["redis"], "offline")
        self.assertEqual(services["worker"], "unknown")
        self.assertEqual(services["beat"], "unknown")

    def test_service_checks_use_inline_state_and_report_db_outages(self):
        self.set_eager(True)
        with patch.object(self.db.engine, "connect", side_effect=ConnectionError):
            response = self.client.get("/api/health/services")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["database"], "offline")
        self.assertEqual(response.json()["worker"], "inline")
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})

    def test_all_downloads_stream_without_materializing_the_page_table(self):
        with self.session.begin() as db:
            db.add_all(self.db.ScrapedPage(url=f"{URL}/{i}", title=f"page {i}", status="done")
                       for i in range(105))
        with patch("sqlalchemy.orm.Query.all", side_effect=AssertionError("unbounded read")):
            for fmt in ["csv", "json", "md"]:
                with self.subTest(fmt=fmt):
                    resp = self.client.get("/api/export", params={"format": fmt})
                    self.assertEqual(resp.status_code, 200)
                    if fmt == "csv":
                        self.assertEqual(len(list(csv.DictReader(io.StringIO(resp.text)))), 105)
                    elif fmt == "json":
                        self.assertEqual(len(resp.json()), 105)
                    else:
                        self.assertEqual(resp.text.count("## page "), 105)

    def test_s3_export_does_not_materialize_the_page_table(self):
        self.save("sample")
        uploaded = {}

        class Bucket:
            def upload_fileobj(self, stream, bucket, key, **kwargs):
                uploaded[bucket] = stream.read().decode()

        with patch("boto3.client", return_value=Bucket()), \
                patch("sqlalchemy.orm.Query.all", side_effect=AssertionError("unbounded read")):
            resp = self.client.post("/api/export/s3", json={"bucket": "test-bucket"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("sample", uploaded["test-bucket"])

    def test_streams_are_valid_even_with_zero_pages(self):
        response = self.client.get("/api/export?format=json")
        self.assertEqual(json.loads(response.text), [])
        self.assertIn("content_preview", self.client.get("/api/export").text)
        self.assertIn("# Scraped Pages", self.client.get("/api/export?format=md").text)

    def test_worker_and_beat_status_are_independent(self):
        self.set_eager(False)
        with patch.object(self.store.r, "ping", return_value=True), \
                patch.object(self.store.r, "ttl", create=True, return_value=-2), \
                patch.object(self.tasks.app.control, "ping", return_value=[{"worker": {"ok": "pong"}}]):
            services = self.client.get("/api/health/services").json()
        self.assertEqual(services["beat"], "offline")
        self.assertEqual(services["worker"], "online")
