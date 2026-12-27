from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock, patch

from test_reliability import ScraperTestCase, URL


class RecoveryTests(ScraperTestCase):
    def test_duplicate_claims_and_expired_worker_are_fenced(self):
        from models.jobs import JobStopped, transition, worker_lease
        job_id = self.enqueue()
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(self.tasks.claim_job, [job_id] * 4))
        self.assertEqual(sum(token is not None for token in claims), 1)
        old = next(token for token in claims if token)
        with self.session.begin() as db:
            job = db.get(self.db.ScrapeJob, job_id)
            job.status = "running"
            job.lease_until = self.db.utcnow() - timedelta(seconds=1)
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="recovered")) as publish, \
                patch("scheduler.manager.reconcile_schedules"):
            self.tasks.maintain_reliability.run()
            self.tasks.maintain_reliability.run()
        publish.assert_called_once()
        new = self.tasks.claim_job(job_id)
        self.assertTrue(new)
        token = worker_lease.set(old)
        try:
            with self.session.begin() as db, self.assertRaises(JobStopped):
                transition(db, job_id, "done", "Stale result")
        finally:
            worker_lease.reset(token)
        with self.session() as db:
            self.assertEqual(db.get(self.db.ScrapeJob, job_id).lease_token, new)

    def test_unpublished_and_abandoned_retries_recover_once(self):
        job_id = self.enqueue()
        with self.session.begin() as db:
            job = db.get(self.db.ScrapeJob, job_id)
            job.status = "retrying"
            job.published_at = self.db.utcnow() - timedelta(minutes=3)
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="retry")) as publish, \
                patch("scheduler.manager.reconcile_schedules"):
            self.tasks.maintain_reliability.run()
            self.tasks.maintain_reliability.run()
        publish.assert_called_once()
        with self.session() as db:
            job = db.get(self.db.ScrapeJob, job_id)
            self.assertEqual((job.status, job.recovery_count), ("queued", 1))

    def test_recovery_limit_and_failed_publish(self):
        job_id = self.enqueue()
        with self.session.begin() as db:
            job = db.get(self.db.ScrapeJob, job_id)
            job.status = "running"
            job.recovery_count = 3
            job.lease_until = self.db.utcnow() - timedelta(seconds=1)
        with patch("scheduler.manager.reconcile_schedules"):
            self.tasks.maintain_reliability.run()
        with self.session() as db:
            self.assertEqual(db.get(self.db.ScrapeJob, job_id).status, "failed")
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="second-job")):
            response = self.client.post("/api/scrape", json={"url": URL})
        self.assertEqual(response.status_code, 200, response.text)
        job_id = response.json()["job_id"]
        with self.session.begin() as db:
            db.get(self.db.ScrapeJob, job_id).published_at = None
        with patch.object(self.tasks.scrape_url, "delay", side_effect=ConnectionError), \
                patch("scheduler.manager.reconcile_schedules"):
            self.tasks.maintain_reliability.run()
        with self.session() as db:
            self.assertIsNone(db.get(self.db.ScrapeJob, job_id).published_at)

    def test_old_schedule_messages_cannot_run_after_pause_and_resume(self):
        with patch("api.main.upsert_beat_entry"), patch("api.main.remove_beat_entry"):
            schedule_id = self.schedule().json()["id"]
            with self.session() as db:
                old = db.get(self.db.ScheduledScrape, schedule_id).generation
            path = f"/api/schedules/{schedule_id}"
            self.assertEqual(self.client.patch(path, params={"enabled": False}).status_code, 200)
            self.assertEqual(self.client.patch(path, params={"enabled": True}).status_code, 200)
        with patch.object(self.tasks, "dispatch_scrape") as dispatch:
            for generation in (None, old):
                result = self.tasks.run_scheduled_scrape.run(schedule_id, generation)
                self.assertEqual(result["status"], "skipped")
            dispatch.assert_not_called()

    def test_redelivered_schedule_trigger_creates_only_one_job(self):
        with patch("api.main.upsert_beat_entry"):
            schedule_id = self.schedule().json()["id"]
        with self.session() as db:
            generation = db.get(self.db.ScheduledScrape, schedule_id).generation
        with patch.object(self.tasks.scrape_url, "delay", return_value=Mock(id="child")) as publish:
            task = self.tasks.run_scheduled_scrape
            first = task.apply(args=(schedule_id, generation), task_id="trigger-1").get()
            second = task.apply(args=(schedule_id, generation), task_id="trigger-1").get()
        self.assertEqual(first["status"], "ok")
        self.assertEqual(second, {"status": "duplicate", "job_id": first["job_id"]})
        publish.assert_called_once()

    def test_upgrade_adds_schedule_run_uniqueness_to_existing_database(self):
        from sqlalchemy import inspect
        with self.db.engine.begin() as conn:
            conn.exec_driver_sql("DROP INDEX uq_job_schedule_run")
            conn.exec_driver_sql("ALTER TABLE scrape_jobs DROP COLUMN schedule_run_id")
            conn.exec_driver_sql("DELETE FROM schema_migrations WHERE version = 6")
        self.db.init_db()
        with self.db.engine.connect() as conn:
            indexes = inspect(conn).get_indexes("scrape_jobs")
            self.assertTrue(any(i["name"] == "uq_job_schedule_run" and i["unique"] for i in indexes))
