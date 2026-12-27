import json
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, inspect
from test_reliability import ScraperTestCase, URL


class ScalabilityTests(ScraperTestCase):
    def member(self):
        body = {"username": "member", "password": "a-long-test-password"}
        response = self.client.post("/api/accounts", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("password", response.text)
        account = response.json()
        login = self.client.post("/api/token", json=body)
        self.assertEqual(login.status_code, 200, login.text)
        return account["id"], {"Authorization": "Bearer " + login.json()["access_token"]}

    def test_account_permissions_and_revocation(self):
        account, headers = self.member()
        self.assertTrue(self.client.get("/api/me").json()["admin"])
        self.assertFalse(self.client.get("/api/me", headers=headers).json()["admin"])
        self.assertEqual(self.client.get("/api/accounts", headers=headers).status_code, 403)
        self.assertEqual(self.client.get("/api/health/workers", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/accounts", headers=headers, json={
            "username": "another", "password": "a-long-test-password"}).status_code, 403)
        self.assertEqual(self.client.patch(f"/api/accounts/{account}", headers=headers,
                                           json={"enabled": False}).status_code, 403)
        self.assertEqual(self.client.post("/api/accounts", json={
            "username": "check", "password": "a-long-test-password"}).status_code, 409)
        self.assertEqual(self.client.patch(f"/api/accounts/{account}", json={"enabled": False}).status_code, 200)
        self.assertEqual(self.client.get("/api/jobs", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/token", json={
            "username": "member", "password": "a-long-test-password"}).status_code, 401)
        self.client.patch(f"/api/accounts/{account}", json={"enabled": True})
        self.assertEqual(self.client.get("/api/jobs", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/token", json={
            "username": "member", "password": "a-long-test-password"}).status_code, 200)

    def test_owners_isolate_jobs_same_url_versions_cache_and_exports(self):
        self.set_eager(True)
        account, headers = self.member()
        original = self.save("Private")
        self.save("Shared")
        self.save("Hidden", URL + "/private")
        job_id = self.enqueue()
        for path in (f"status/{job_id}", f"data/{original.id}", f"data/{original.id}/versions",
                     f"data/{original.id}/versions/1"):
            self.assertEqual(self.client.get("/api/" + path, headers=headers).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/data/{original.id}", headers=headers).status_code, 404)
        for action in ("retry", "cancel"):
            self.assertEqual(self.client.post(f"/api/jobs/{job_id}/{action}", headers=headers).status_code, 404)
        for name in ("jobs", "data"):
            self.assertEqual(self.client.get("/api/" + name, headers=headers).json()["total"], 0)
        for fmt in ("csv", "json", "md"):
            self.assertNotIn("Hidden", self.client.get("/api/export?format=" + fmt, headers=headers).text)
        self.assertEqual(self.client.get("/api/stats", headers=headers).json()["total_pages"], 0)
        item = {"url": URL, "title": "Shared", "content": "Shared", "content_hash": "hash-Shared"}
        with patch("scraper.fetcher.fetch_page_static", return_value=item):
            response = self.client.post("/api/scrape", headers=headers, json={"url": URL, "owner_id": "primary"})
            member_job = response.json()["job_id"]
            details = self.client.get(f"/api/status/{member_job}", headers=headers).json()
            self.assertEqual(details["status"], "done")
            member_page = details["results"][0]["id"]
            self.assertNotEqual(member_page, original.id)
            item.update(title="Revised", content="Revised", content_hash="revised")
            self.client.post(f"/api/jobs/{member_job}/retry", headers=headers)
        self.assertEqual(self.client.get("/api/stats", headers=headers).json()["total_jobs"], 2)
        self.assertEqual(self.client.get(f"/api/status/{member_job}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/data/{member_page}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/data/{original.id}").json()["title"], "Shared")
        self.assertEqual(self.client.get("/api/data?changed=true", headers=headers).json()["total"], 1)
        self.assertNotIn("Revised", self.client.get("/api/export?format=json").text)
        self.assertIn("Revised", self.client.get("/api/export?format=json", headers=headers).text)
        with patch.object(self.export, "S3_BUCKET", "configured"), patch("boto3.client") as boto:
            self.assertEqual(self.client.post("/api/export/s3", headers=headers,
                                               json={"bucket": "elsewhere"}).status_code, 403)
            response = self.client.post("/api/export/s3", headers=headers, json={})
            self.assertIn(account, response.json()["key"])
            boto.return_value.upload_fileobj.assert_called_once()

    def test_schedules_and_worker_use_schedule_owner(self):
        self.set_eager(True)
        account, headers = self.member()
        with patch("api.main.upsert_beat_entry"):
            other_id = self.client.post("/api/schedules", json={"url": URL}, headers=headers).json()["id"]
        self.assertEqual(self.client.get("/api/schedules").json(), [])
        self.assertEqual(self.client.get("/api/stats").json()["active_schedules"], 0)
        self.assertEqual(self.client.delete(f"/api/schedules/{other_id}").status_code, 404)
        self.assertEqual(self.client.patch(f"/api/schedules/{other_id}?enabled=false").status_code, 404)
        with patch("scraper.fetcher.fetch_page_static", return_value={
                "url": URL, "title": "Scheduled", "content": "Member", "content_hash": "member"}):
            self.tasks.run_scheduled_scrape.run(other_id)
        self.assertEqual(self.client.get("/api/stats", headers=headers).json()["total_pages"], 1)
        self.assertEqual(self.client.get("/api/stats").json()["total_jobs"], 0)
        self.client.patch(f"/api/accounts/{account}", json={"enabled": False})
        self.assertEqual(self.tasks.run_scheduled_scrape.run(other_id)["status"], "skipped")

    def test_upgrade_legacy_unique_url_and_indexes(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("""CREATE TABLE scraped_pages(
                id INTEGER PRIMARY KEY, url VARCHAR NOT NULL UNIQUE, title VARCHAR, content TEXT,
                content_hash VARCHAR, status VARCHAR, scraped_at DATETIME, last_seen_at DATETIME)""")
            conn.exec_driver_sql("INSERT INTO scraped_pages(id,url,title) VALUES (7, 'https://example.org', 'Old')")
        with patch.object(self.db, "engine", engine):
            self.db.init_db()
            self.db.init_db()
        with engine.begin() as conn:
            self.assertEqual(tuple(conn.exec_driver_sql("SELECT id,title,owner_id FROM scraped_pages").one()),
                             (7, "Old", "primary"))
            self.assertEqual(conn.exec_driver_sql("SELECT hostname FROM scraped_pages").scalar(), "example.org")
            conn.exec_driver_sql("INSERT INTO scraped_pages(owner_id,url) VALUES ('b','https://example.org')")
            self.assertGreaterEqual(conn.exec_driver_sql("SELECT COUNT(*) FROM schema_migrations").scalar(), 2)
        indexes = inspect(engine).get_indexes("scrape_jobs")
        self.assertIn(["owner_id", "status", "created_at", "id"], [i["column_names"] for i in indexes])

    def test_stream_releases_connection_and_batches_are_stable(self):
        with self.session.begin() as db:
            db.add_all(self.db.ScrapedPage(url=f"{URL}/{i}", title=str(i), status="done", content="x"*600)
                       for i in range(220))
        iterator = self.export.pages_to_json()
        self.assertEqual(next(iterator), "[")
        first = next(iterator)
        self.assertEqual(self.db.engine.pool.checkedout(), 0)
        self.save("Inserted later", URL + "/added")
        rows = json.loads("[" + first + "".join(iterator))
        self.assertEqual(len(rows), 220)
        self.assertEqual(len({row["id"] for row in rows}), 220)
        self.assertEqual(self.db.engine.pool.checkedout(), 0)

    def test_download_ticket_is_scoped_short_lived_and_revocable(self):
        from datetime import datetime, timedelta, timezone
        import jwt
        self.save("Owner only")
        account, headers = self.member()
        ticket = self.client.post("/api/export/ticket", headers=headers, json={"format": "json"}).json()["ticket"]
        self.assertEqual(self.client.get("/api/jobs", headers={"Authorization": "Bearer " + ticket}).status_code, 401)
        url = "/api/export/download"
        response = self.client.post(url, data={"ticket": ticket, "format": "csv"})
        self.assertEqual(response.json(), [])
        self.assertIn(".json", response.headers["content-disposition"])
        self.assertEqual(self.client.post(url, data={"ticket": headers["Authorization"][7:]}).status_code, 401)
        expired = jwt.encode({"exp": datetime.now(timezone.utc) - timedelta(seconds=1), "sub": "check",
                              "owner": "primary", "version": 1,
                              "aud": "download", "format": "csv", "full": False},
                             self.main.SECRET_KEY, algorithm=self.main.ALGORITHM)
        self.assertEqual(self.client.post(url, data={"ticket": expired}).status_code, 401)
        self.client.patch(f"/api/accounts/{account}", json={"enabled": False})
        self.assertEqual(self.client.post(url, data={"ticket": ticket}).status_code, 401)

    def test_worker_metrics_limits_and_privacy(self):
        self.set_eager(False)
        inspector = Mock()
        inspector.stats.return_value = {"test@worker": {"pool": {"max-concurrency": 3},
                                                      "uptime": 400, "broker": {"password": "secret"}}}
        inspector.active.return_value = {"test@worker": [{"args": ["private-url"]}]}
        with patch.object(self.tasks.app.control, "inspect", return_value=inspector):
            result = self.client.get("/api/health/workers")
        self.assertEqual(result.status_code, 200, result.text)
        worker = result.json()["workers"][0]
        self.assertEqual((worker["active"], worker["capacity"]), (1, 3))
        self.assertNotIn("secret", result.text)
        self.assertNotIn("private-url", result.text)
        self.assertGreater(self.tasks.app.conf.task_soft_time_limit, 0)
        self.assertGreater(self.tasks.app.conf.task_time_limit, self.tasks.app.conf.task_soft_time_limit)
        self.assertGreater(self.tasks.app.conf.worker_max_tasks_per_child, 0)
        self.assertGreater(self.tasks.app.conf.worker_max_memory_per_child, 0)
        with patch.object(self.tasks.app.control, "inspect", side_effect=ConnectionError()):
            self.assertEqual(self.client.get("/api/health/workers").json()["status"], "unavailable")

    def test_reject_excessive_work_and_fail_timeouts_once(self):
        from celery.exceptions import SoftTimeLimitExceeded
        for field in ("max_scrolls", "max_items"):
            self.assertEqual(self.schedule(**{field: 10000}).status_code, 400)
        job_id = self.enqueue()
        task = self.tasks.scrape_url
        with patch("scraper.fetcher.fetch_page_static", side_effect=SoftTimeLimitExceeded()), patch.object(task, "retry") as retry:
            task.run(URL, job_id=job_id)
            retry.assert_not_called()
        result = self.client.get(f"/api/status/{job_id}").json()
        self.assertEqual(result["status"], "failed")
        self.assertIn("time limit", result["error"].lower())

    def test_pre_upgrade_tasks_cannot_exceed_browser_step_limits(self):
        for mode, fetch, options, field in [
            ("scroll", "fetch_infinite_scroll", {"max_scrolls": 10000}, "max_scrolls"),
            ("click_through", "fetch_with_click_through",
             {"item_selector": ".item", "max_items": 10000}, "max_items"),
        ]:
            result = {"url": URL, "title": "Test", "content": "Test", "content_hash": "hash"} if mode == "scroll" else []
            with self.subTest(mode=mode), patch("scraper.fetcher." + fetch, return_value=result) as browser:
                self.tasks.scrape_url.run(URL, mode=mode, **options)
                self.assertEqual(browser.call_args.kwargs[field], 100)

    def test_outgoing_pages_redirects_and_navigation_share_domain_limit(self):
        from scraper import fetcher
        redirect = Mock(status_code=302, headers={"location": "/more"})
        page = Mock(status_code=200, headers={}, encoding="utf-8")
        page.iter_content.return_value = [b"<title>Final</title>"]
        with patch("scraper.fetcher.public_get", side_effect=[redirect, page]), patch.object(fetcher, "wait_for_domain") as wait:
            fetcher.fetch_page_static(URL)
            view = Mock()
            fetcher._attach_ssrf_guard(view)
            handle = view.route.call_args.args[1]
            route = Mock()
            route.request.url = URL
            route.request.is_navigation_request.return_value = True
            handle(route)
            route.request.is_navigation_request.return_value = False
            handle(route)
            self.assertEqual([c.args[0] for c in wait.call_args_list],
                             [URL, "https://example.org/more", URL])

    def test_domain_limits_fail_closed_and_expire(self):
        from scraper.throttle import wait_for_domain
        import redis
        client = Mock()
        client.set.side_effect = [False, True]
        client.pttl.return_value = 80
        with patch("scraper.throttle.time.sleep") as sleep:
            wait_for_domain("https://EXAMPLE.org.:8080/foo", 0.1, client=client)
            sleep.assert_called_once()
        self.assertEqual(client.set.call_count, 2)
        self.assertEqual(client.set.call_args.args[0], "scraper:rate:example.org")
        self.assertEqual(client.set.call_args.kwargs, {"nx": True, "px": 100})
        client.set.side_effect = redis.ConnectionError("down")
        with self.assertRaises(RuntimeError):
            wait_for_domain(URL, 1, client=client)

    def test_hard_timeout_does_not_overwrite_cancel(self):
        from workers.limits import fail_interrupted_job
        cancelled = self.enqueue()
        self.client.post(f"/api/jobs/{cancelled}/cancel")
        fail_interrupted_job(cancelled, "Hard time limit reached")
        self.assertEqual(self.client.get(f"/api/status/{cancelled}").json()["status"], "cancelled")
        with self.session.begin() as db:
            active = self.db.ScrapeJob(url=URL, status="running")
            db.add(active)
            db.flush()
            job_id = active.id
        fail_interrupted_job(job_id, "Hard time limit reached")
        self.assertEqual(self.client.get(f"/api/status/{job_id}").json()["status"], "failed")
