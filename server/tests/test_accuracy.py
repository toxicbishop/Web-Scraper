import csv
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import requests

from test_reliability import ScraperTestCase, URL
from scraper.fetcher import parse_html


class AccuracyTests(ScraperTestCase):
    def setUp(self):
        super().setUp()
        self.set_eager(True)
        self.enterContext(patch("scraper.fetcher.RATE_LIMIT_DELAY", 0))

    def test_permanent_errors_stop_and_transient_http_failures_retry(self):
        for status, attempts in [(404, 1), (410, 1), (429, 4), (503, 4)]:
            with self.subTest(status=status):
                def reply(*args, **kwargs):
                    response = requests.Response()
                    response.status_code = status
                    response._content_consumed = True
                    return response

                with patch("scraper.fetcher.public_get", side_effect=reply):
                    job = self.client.post("/api/scrape", json={"url": URL}).json()
                self.assertEqual(job["status"], "failed")
                events = self.client.get(f"/api/status/{job['job_id']}").json()["events"]
                self.assertEqual(sum(e["message"].startswith("Attempt ") for e in events), attempts)

        with patch("scraper.fetcher.fetch_page_static", side_effect=ValueError("Page exceeds the 2 MiB limit")):
            job = self.client.post("/api/scrape", json={"url": URL}).json()
        self.assertEqual(job["status"], "failed")
        events = self.client.get(f"/api/status/{job['job_id']}").json()["events"]
        self.assertFalse(any(e["status"] == "retrying" for e in events))

    def test_selector_errors_are_rejected_for_jobs_and_schedules(self):
        with patch("api.main.upsert_beat_entry"), patch("scraper.fetcher.fetch_page_static", return_value=None):
            for selectors in ({"price": "p["}, {"price": " "}, {"price": "p", " price ": "b"}):
                for path in ("scrape", "schedules"):
                    with self.subTest(path=path, selectors=selectors):
                        result = self.client.post("/api/" + path, json={"url": URL, "selectors": selectors})
                        self.assertEqual(result.status_code, 400)
                        self.assertIn("price", result.json()["detail"])
        self.assertEqual(self.client.get("/api/stats").json()["total_jobs"], 0)
        self.assertEqual(self.client.get("/api/schedules").json(), [])

    def test_bad_legacy_selector_cannot_turn_into_a_missing_field(self):
        with self.assertRaisesRegex(ValueError, "price"):
            parse_html(URL, "<title>Listing</title>", {"price": "p["})
        item = parse_html(URL, "<title>Listing</title>", {"price": ".price"})
        self.assertIsNone(item["extracted_data"]["fields"]["price"])

    def test_duplicate_suppression_survives_cache_loss_and_allows_revisits(self):
        page = self.save("A")
        self.store.r.keys.clear()
        self.assertIsNone(self.save("A", URL + "/second"))
        other = self.save("B", URL + "/second")
        self.assertEqual(self.save("A", URL + "/second").id, other.id)
        self.client.delete(f"/api/data/{page.id}")
        self.client.delete(f"/api/data/{other.id}")
        self.assertIsNotNone(self.save("A", URL + "/new"))

    def test_concurrent_first_writes_of_identical_content(self):
        barrier = threading.Barrier(4)

        def save(i):
            barrier.wait(timeout=5)
            return self.save("Identical", f"{URL}/{i}")

        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(save, range(4)))
        self.assertEqual(sum(row is not None for row in rows), 1)
        self.assertEqual(self.client.get("/api/stats").json()["total_pages"], 1)

    def test_long_changes_survive_history_and_full_exports(self):
        for ending in ("first ending", "second ending"):
            item = parse_html(URL, "<title>Report</title><p>" + "x" * 52000 + ending + "</p>")
            page = self.store.save_page(item)
        self.assertEqual(page.version_count, 2)
        for version, ending in enumerate(("first ending", "second ending"), 1):
            data = self.client.get(f"/api/data/{page.id}/versions/{version}").json()
            self.assertTrue(data["content"].endswith(ending))
        self.assertTrue(self.client.get("/api/export?format=json").json()[0]["content"].endswith("second ending"))
        self.assertIn("second ending", self.client.get("/api/export?format=md").text)
        full = self.client.get("/api/export?full=true").text
        self.assertTrue(next(csv.DictReader(io.StringIO(full)))["content"].endswith("second ending"))
        preview = self.client.get("/api/export").text
        self.assertEqual(len(next(csv.DictReader(io.StringIO(preview)))["content_preview"]), 500)

    def test_large_page_previews_keep_bodies_and_fields_out_of_memory(self):
        import tracemalloc
        job_id = self.enqueue()
        for i in range(12):
            self.store.save_page(dict(url=f"{URL}/{i}", title=str(i), content_hash=str(i),
                                      content="x" * 1000000, extracted_data={"fields": {"data": "y" * 500000}}),
                                 job_id=job_id)
        for path, key in [("/api/data", "items"), (f"/api/status/{job_id}", "results")]:
            with self.subTest(path=path):
                tracemalloc.start()
                try:
                    previews = self.client.get(path).json()[key]
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                self.assertEqual(len(previews), 12)
                self.assertTrue(all(len(p["content_preview"]) == 300 and p["has_extracted_data"] for p in previews))
                self.assertLess(peak, 8 * 1024 * 1024)

    def test_same_hash_rescrape_recovers_legacy_clipped_current_snapshot(self):
        item = parse_html(URL, "<title>Report</title><p>" + "a" * 52000 + "the end</p>")
        page = self.store.save_page({**item, "content": item["content"][:50000]})
        self.store.save_page(item)
        detail = self.client.get(f"/api/data/{page.id}").json()
        snapshot = self.client.get(f"/api/data/{page.id}/versions/1").json()
        self.assertEqual(detail["version_count"], 1)
        self.assertTrue(snapshot["content"].endswith("the end"))
        self.assertEqual(detail["content"], snapshot["content"])

    def test_existing_clipped_text_is_identified_in_history_and_exports(self):
        item = parse_html(URL, "<p>" + "a" * 51000 + "</p>")
        page = self.store.save_page({**item, "content": "a" * 50000})
        path = f"/api/data/{page.id}"
        self.assertTrue(self.client.get(path).json().get("content_truncated"))
        self.assertTrue(self.client.get("/api/export?format=json").json()[0]["content_truncated"])
        self.assertIn("truncated", self.client.get("/api/export?format=md").text)
        full = self.client.get("/api/export?full=true").text
        self.assertEqual(next(csv.DictReader(io.StringIO(full)))["content_truncated"], "true")
        self.store.save_page(parse_html(URL, "<p>" + "b" * 50000 + "</p>"))
        self.assertFalse(self.client.get(path).json()["content_truncated"])
        self.assertTrue(self.client.get(path + "/versions/1").json()["content_truncated"])

    def test_domain_filter_matches_only_host_or_subdomain(self):
        urls = ["https://EXAMPLE.net.:8443/page", "http://docs.example.net/",
                "https://notexample.net/", "https://example.net.org/", "https://example.org/example.net",
                "https://example.org/?domain=example.net", "https://xn--bcher-kva.example/"]
        for i, url in enumerate(urls):
            self.save(str(i), url)
        for query, expected in (("EXAMPLE.net.", urls[:2]), ("example.net", urls[:2]),
                                ("bücher.example", urls[-1:]), ("https://docs.example.net/path", urls[1:2])):
            with self.subTest(query=query):
                response = self.client.get("/api/data", params={"domain": query})
                self.assertEqual(response.status_code, 200)
                self.assertCountEqual([r["url"] for r in response.json()["items"]], expected)
        self.assertEqual(self.client.get("/api/data", params={"domain": "%"}).status_code, 400)
