import hashlib
import hmac
import json
import os
from unittest.mock import Mock, patch

from test_reliability import ScraperTestCase, URL
from scraper.fetcher import parse_html

ROOT = "https://example.org"
HOOK = "https://notify.example.org/secret-path"


class AdvancedTests(ScraperTestCase):
    def setUp(self):
        super().setUp()
        self.set_eager(True)
        self.enterContext(patch.dict(os.environ, WEBHOOK_URL="", WEBHOOK_SECRET=""))
        self.enterContext(patch("scraper.fetcher.time.sleep"))
        self.enterContext(patch("scraper.fetcher.RATE_LIMIT_DELAY", 0))
        self.get = self.enterContext(patch("requests.get", side_effect=self.html))
        self.site = {URL: "<title>Index</title>"}

    def html(self, url, **kwargs):
        content = self.site[url]
        if isinstance(content, Exception):
            raise content
        if not isinstance(content, str):
            return content
        response = Mock(status_code=200, headers={}, encoding="utf-8", text=content)
        response.iter_content.return_value = [content.encode()]
        return response

    def scrape(self, **options):
        response = self.client.post("/api/scrape", json={"url": URL, **options})
        self.assertEqual(response.status_code, 200, response.text)
        return self.client.get(f"/api/status/{response.json()['job_id']}").json()

    def test_crawl_breadth_first_fragments_limits_and_cycles(self):
        self.site.update({
            URL: '<title>A</title><a href="/b">B</a><a href="/b#x">B2</a>'
                 '<a href="//other.org/">offsite</a><a href="http://127.0.0.1/">private</a>'
                 '<a href="https://example.org:444/">port</a><a href="/c">C</a>',
            ROOT + "/b": '<title>B</title><a href="/page#start">A</a><a href="/d">D</a>',
            ROOT + "/c": '<title>C</title><a href="/d">D</a>',
            ROOT + "/d": '<title>D</title><h1>Deep</h1>',
        })
        for depth, limit, expected in [(0, 10, "A"), (1, 10, "ABC"), (3, 2, "AB"), (2, 10, "ABCD")]:
            with self.subTest(depth=depth, limit=limit):
                self.get.reset_mock()
                job = self.scrape(mode="crawl", max_depth=depth, max_pages=limit, selectors={"h": "h1"})
                self.assertEqual(job["status"], "done")
                self.assertEqual("".join(p["title"] for p in job["results"]), expected)
                self.assertEqual(self.get.call_count, len(expected))
        last = job["results"][-1]
        self.assertEqual(self.client.get(f"/api/data/{last['id']}").json()["extracted_data"]["fields"]["h"], "Deep")

    def test_crawl_child_error_and_external_redirect_are_isolated(self):
        self.site[URL] += '<a href="/out">away</a><a href="/bad">error</a><a href="/ok">ok</a>'
        self.site[ROOT + "/out"] = Mock(status_code=302, headers={"location": "https://other.org/"})
        self.site[ROOT + "/bad"] = TimeoutError()
        self.site[ROOT + "/ok"] = "<title>Kept</title>"
        job = self.scrape(mode="crawl")
        self.assertEqual([p["title"] for p in job["results"]], ["Index", "Kept"])
        self.assertEqual(self.get.call_count, 4)
        self.assertTrue(any("could not fetch" in e["message"].lower() for e in job["events"]))

    def test_cancel_mid_crawl_stops_before_next_request(self):
        self.site[URL] += '<a href="/b">B</a><a href="/c">C</a>'
        self.site[ROOT + "/b"] = "<title>B</title>"

        def fetch(url, **kwargs):
            if url.endswith("/b"):
                self.client.post("/api/jobs/1/cancel")
            return self.html(url)

        self.get.side_effect = fetch
        job = self.scrape(mode="crawl")
        self.assertEqual(job["status"], "cancelled")
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual([p["title"] for p in job["results"]], ["Index"])

    def test_pagination_prefers_rel_then_next_text_and_stops_on_loop(self):
        self.site.update({
            URL: '<title>A</title><a href="/else">Next</a><link rel="next" href="?p=2">',
            URL + "?p=2": '<title>B</title><a href="?p=3">Next page →</a>',
            URL + "?p=3": '<title>C</title><a rel="next" href="/page#top">Next</a>',
            ROOT + "/else": "<title>D</title>",
        })
        job = self.scrape(mode="pagination")
        self.assertEqual([p["title"] for p in job["results"]], ["A", "B", "C"])
        self.assertEqual(self.get.call_count, 3)
        job = self.scrape(mode="pagination", next_selector="a", max_pages=2)
        self.assertEqual([p["title"] for p in job["results"]], ["A", "D"])
        self.assertEqual(len(self.scrape(mode="pagination", max_pages=1)["results"]), 1)

    def test_reject_invalid_limits_selectors_and_unconfigured_webhook(self):
        for options in (dict(mode="crawl", max_pages=51), dict(mode="crawl", max_depth=-1),
                        dict(mode="pagination", max_pages=0), dict(mode="pagination", next_selector="a["),
                        dict(mode="crawl", max_depth=6), dict(notify_on="changes"), dict(notify_on="bogus")):
            with self.subTest(options=options):
                response = self.client.post("/api/scrape", json={"url": URL, **options})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.schedule(**options).status_code, 400)
        self.assertEqual(self.get.call_count, 0)

    def test_preview_is_inert_and_selectors_round_trip(self):
        self.site[URL] = ('<h1 id="topic">News</h1><p class="price">$3</p><p class="price">$4</p>'
                          '<script>secret()</script><style>secret</style><div hidden>secret</div>'
                          '<iframe src="https://secret.example.com"></iframe>')
        path = "/api/selectors/preview"
        self.assertEqual(self.client.post(path, json={"url": URL}, headers={"Authorization": ""}).status_code, 401)
        self.assertEqual(self.client.post(path, json={"url": "http://localhost/"}).status_code, 400)
        response = self.client.post(path, json={"url": URL})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("secret", response.text)
        nodes = {n["text"]: n for n in response.json()["elements"]}
        for text, node in nodes.items():
            fields = parse_html(URL, self.site[URL], {"x": node["selector"]})["extracted_data"]["fields"]
            self.assertEqual(fields["x"], text)
        self.assertEqual(nodes["News"]["selector"], "#topic")
        self.assertEqual(nodes["$3"]["group_count"], 2)
        group = nodes["$3"]["group_selector"]
        self.assertEqual(parse_html(URL, self.site[URL], {"x": group})["extracted_data"]["fields"]["x"], ["$3", "$4"])
        self.assertEqual(self.client.get("/api/stats").json()["total_pages"], 0)

    def test_history_unchanged_changes_reverts_and_delete(self):
        job = self.scrape()
        page_id = job["results"][0]["id"]
        path = f"/api/data/{page_id}"
        self.scrape()
        self.assertEqual(self.client.get(path + "/versions").json()["total"], 1)
        self.assertEqual(self.client.get("/api/data?changed=true").json()["total"], 0)
        self.site[URL] = "<title>New</title>"
        change = self.scrape()
        self.assertEqual(change["results"][0]["version_count"], 2)
        self.assertEqual(self.client.get("/api/data?changed=true").json()["total"], 1)
        self.site[URL] = "<title>Index</title>"
        self.scrape()
        history = self.client.get(path + "/versions?limit=2").json()
        self.assertEqual(history["total"], 3)
        self.assertEqual([v["number"] for v in history["items"]], [3, 2])
        self.assertEqual(self.client.get(f"/api/status/{job['job_id']}").json()["results"], [])
        self.assertEqual(self.client.get(path + "/versions/2").json()["content"], "New")
        self.assertEqual(self.client.get(path + "/versions/4").status_code, 404)
        self.assertEqual(self.client.get(path + "/versions", headers={"Authorization": ""}).status_code, 401)
        self.client.delete(path)
        self.assertEqual(self.client.get(path + "/versions/2").status_code, 404)
        replacement = self.save("Reuse")
        self.assertNotEqual(replacement.id, page_id)
        self.assertEqual(self.client.get(path + "/versions").status_code, 404)
        self.assertEqual(self.client.get(f"/api/data/{replacement.id}/versions").json()["total"], 1)

    def test_picker_handles_overlapping_classes_and_unstyled_siblings(self):
        html = ('<div><p>First</p><p class="price">Second</p>'
                '<p class="featured price">Third</p></div>')
        with patch("scraper.preview.fetch_browser_html", return_value=(URL, html)):
            result = self.client.post("/api/selectors/preview", json={"url": URL, "browser": True})
        elements = result.json()["elements"]
        self.assertEqual([e["group_count"] for e in elements], [3, 2, 1])
        for element in elements:
            self.assertEqual(parse_html(URL, html, {"x": element["selector"]})["extracted_data"]["fields"]["x"],
                             element["text"])

    def test_numbered_pagination_and_empty_link_stop(self):
        self.site[URL] += '<nav><span aria-current="page">1</span><a href="?p=2">2</a></nav>'
        self.site[URL + "?p=2"] = '<title>Two</title><a rel="next" href="">Next</a>'
        job = self.scrape(mode="pagination")
        self.assertEqual([p["title"] for p in job["results"]], ["Index", "Two"])
        self.assertEqual(self.get.call_count, 2)

    def test_preview_rejects_large_or_non_text_responses(self):
        self.site[URL] = "a" * (2 * 1024 * 1024 + 1)
        self.assertEqual(self.client.post("/api/selectors/preview", json={"url": URL}).status_code, 400)
        self.site[URL] = Mock(status_code=200, headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(self.client.post("/api/selectors/preview", json={"url": URL}).status_code, 400)

    def test_only_final_failure_sends_a_notification(self):
        self.site[URL] = TimeoutError()
        with patch.dict(os.environ, WEBHOOK_URL=HOOK), patch("requests.post", return_value=Mock(status_code=200)) as send:
            job = self.scrape(notify_on="finished")
            self.assertEqual(job["status"], "failed")
            send.assert_called_once()
            self.assertEqual(json.loads(send.call_args.kwargs["data"])["status"], "failed")

    def test_first_edit_of_legacy_page_preserves_original(self):
        with self.session.begin() as db:
            db.add(self.db.ScrapedPage(url=URL, title="Old", content="original", content_hash="old", status="done"))
        self.save("new")
        self.assertEqual(self.client.get("/api/data/1/versions/1").json()["content"], "original")

    def test_upgrade_keeps_existing_rows_and_defaults(self):
        from sqlalchemy import create_engine
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE scraped_pages (id INTEGER PRIMARY KEY, title TEXT)")
            conn.exec_driver_sql("INSERT INTO scraped_pages VALUES (1, 'Legacy')")
            conn.exec_driver_sql("CREATE TABLE scheduled_scrapes (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO scheduled_scrapes VALUES (1)")
        with patch.object(self.db, "engine", engine):
            self.db.init_db()
            self.db.init_db()
        with engine.connect() as conn:
            self.assertEqual(tuple(conn.exec_driver_sql("SELECT title,version_count FROM scraped_pages").one()),
                             ("Legacy", 0))
            self.assertEqual(tuple(conn.exec_driver_sql(
                "SELECT max_depth,max_pages,notify_on FROM scheduled_scrapes").one()), (1, 10, "off"))

    def test_schedule_retry_and_signed_changes_notification(self):
        options = dict(mode="pagination", next_selector=".more", max_pages=3, notify_on="changes")
        with patch.dict(os.environ, WEBHOOK_URL=HOOK, WEBHOOK_SECRET="key"), \
                patch("requests.post", return_value=Mock(status_code=204)) as post, \
                patch("scheduler.manager.RedBeatSchedulerEntry.save"):
            schedule = self.schedule(**options)
            self.assertEqual(schedule.status_code, 200, schedule.text)
            job_id = self.tasks.run_scheduled_scrape.run(schedule.json()["id"])["job_id"]
            self.assertEqual(self.client.get(f"/api/status/{job_id}").json()["webhook_status"], "unchanged")
            self.tasks.run_scheduled_scrape.run(schedule.json()["id"])
            post.assert_not_called()
            self.site[URL] = "<title>Update</title>"
            retried = self.client.post(f"/api/jobs/{job_id}/retry").json()
            self.assertEqual(retried["status"], "done")
            self.assertEqual(retried["webhook_status"], "delivered")
            post.assert_called_once()
            kw = post.call_args.kwargs
            self.assertFalse(kw["allow_redirects"])
            self.assertEqual(kw["headers"]["X-Scraper-Signature"],
                             "sha256=" + hmac.new(b"key", kw["data"], hashlib.sha256).hexdigest())
            body = json.loads(kw["data"])
            self.assertEqual(body["changes"][0]["version"], 2)
            self.assertEqual(body["job_id"], retried["job_id"])
            with self.session() as db:
                saved = db.get(self.db.ScrapeJob, retried["job_id"]).options_json
                self.assertNotIn(HOOK, saved)
                self.assertEqual(json.loads(saved)["next_selector"], ".more")

    def test_webhook_failure_does_not_retry_scrape_or_disclose_destination(self):
        with patch.dict(os.environ, WEBHOOK_URL=HOOK), patch("requests.post", side_effect=TimeoutError(HOOK)) as post:
            job = self.scrape(notify_on="finished")
            post.assert_called_once()
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(job["status"], "done")
        self.assertNotIn(HOOK, json.dumps(job))
        self.assertEqual(job["webhook_status"], "failed")
        self.assertTrue(any("webhook delivery failed" in e["message"].lower() for e in job["events"]))

    def test_webhook_does_not_follow_redirect_or_contact_private_host(self):
        with patch.dict(os.environ, WEBHOOK_URL="https://127.0.0.1/"), patch("requests.post") as post:
            self.assertEqual(self.schedule(notify_on="finished").status_code, 400)
            post.assert_not_called()
        with patch.dict(os.environ, WEBHOOK_URL=HOOK), patch("requests.post", return_value=Mock(status_code=302)) as post:
            job_id = self.enqueue(notify_on="finished")
            self.client.post(f"/api/jobs/{job_id}/cancel")
            post.assert_called_once()
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            self.assertEqual(json.loads(post.call_args.kwargs["data"])["status"], "cancelled")
