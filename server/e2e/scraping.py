"""Real browser + worker + SQLite. Only the site's HTTP responses are fixtures."""
import os
import socket
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import BrowserType, Error as BrowserError, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_reliability import ScraperTestCase
from scraper.browser_proxy import public_proxy
from scraper.fetcher import PROXY_ARGS

ROOT = "https://example.org"


class BrowserProxyTests(unittest.TestCase):
    def test_proxy_pins_public_host_and_blocks_loopback(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<title>Proxy fixture</title>")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", server.server_address)
        try:
            with patch("scraper.browser_proxy.public_addresses", return_value=[address]), \
                    public_proxy() as proxy, sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"), headless=True,
                    args=PROXY_ARGS, proxy={"server": proxy, "bypass": "<-loopback>"})
                try:
                    page = browser.new_page()
                    page.goto("http://example.org/")
                    self.assertEqual(page.title(), "Proxy fixture")
                    try:
                        response = page.goto(f"http://127.0.0.1:{server.server_port}/")
                    except BrowserError as exc:
                        self.assertIn("ERR_HTTP_RESPONSE_CODE_FAILURE", str(exc))
                    else:
                        self.assertEqual(response.status, 403)
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class BrowserScrapeTests(ScraperTestCase):
    def setUp(self):
        super().setUp()
        self.set_eager(True)
        self.site = {}
        launch = BrowserType.launch

        def launch_fixture(browser_type, **options):
            return launch(browser_type, channel=os.getenv("BROWSER_CHANNEL"), **options)

        def serve(route):
            status, body = self.site.get(urlsplit(route.request.url).path, (404, "Missing"))
            route.fulfill(status=status, body=body, content_type="text/html")

        self.enterContext(patch.object(BrowserType, "launch", new=launch_fixture))
        self.enterContext(patch("scraper.fetcher._attach_ssrf_guard", lambda page: page.route("**/*", serve)))
        self.enterContext(patch("scraper.fetcher._jitter", lambda *args: time.sleep(0.25)))
        self.enterContext(patch.dict(os.environ, WEBHOOK_URL=ROOT + "/notify"))
        self.deliveries = []
        self.enterContext(patch("pipeline.notifications.deliver", side_effect=self.deliveries.append))

    def run_scrape(self, mode, url=ROOT, **options):
        submitted = self.client.post("/api/scrape", json=dict(url=url, mode=mode, **options))
        self.assertEqual(submitted.status_code, 200, submitted.text)
        return self.client.get(f"/api/status/{submitted.json()['job_id']}").json()

    def exported(self):
        return self.client.get("/api/export?format=json").json()

    def test_error_documents_cannot_replace_a_good_page(self):
        self.site["/"] = (200, "<title>Listing</title><p>Original</p><img src='/missing'>")
        self.assertEqual(self.run_scrape("playwright")["status"], "done")
        original = self.exported()
        for mode, status in [("playwright", 503), ("scroll", 429), ("click_through", 404)]:
            with self.subTest(mode=mode):
                self.site["/"] = (status, "<title>Unavailable</title><h1>Try later</h1>")
                job = self.run_scrape(mode, notify_on="changes", max_scrolls=1, item_selector="button")
                self.assertEqual(job["status"], "failed")
                self.assertIn(str(status), job["error"])
                attempts = sum(e["message"].startswith("Attempt ") for e in job["events"])
                self.assertEqual(attempts, 1 if status == 404 else 4)
                self.assertEqual(self.exported(), original)
                self.assertEqual(self.client.get("/api/data?changed=true").json()["total"], 0)
                self.assertEqual(self.deliveries, [])

    def test_inline_items_keep_identity_after_list_url_normalization(self):
        for start in (ROOT, ROOT + "/", ROOT + "/redirect"):
            with self.subTest(url=start):
                self.site["/redirect"] = (200, "<script>location.replace('/')</script>")
                self.site["/"] = (200, """<!doctype html><title>Catalog</title>
                    <button onclick="document.querySelector('h1').textContent='Apple'">One</button>
                    <button onclick="document.querySelector('h1').textContent='Pear'">Two</button><h1></h1>""")
                job = self.run_scrape("click_through", url=start, item_selector="button", max_items=2)
                self.assertEqual([row["url"] for row in job["results"]], [ROOT + "/#item-1", ROOT + "/#item-2"])
                self.assertEqual(len(self.exported()), 2)
                self.assertEqual([row["version_count"] for row in job["results"]], [1, 1])

    def test_inline_items_keep_stable_ids_when_reordered(self):
        for order in (("red", "blue"), ("blue", "red")):
            self.site["/"] = (200, "<title>Colors</title><dialog><h1></h1></dialog>" + "".join(
                f"""<button data-id="{name}" onclick="document.querySelector('h1').textContent='{name}';
                   document.querySelector('dialog').showModal()">Open</button>""" for name in order))
            job = self.run_scrape("click_through", item_selector="button", max_items=2)
            self.assertEqual(len(job["results"]), 2)
            self.assertEqual([row["version_count"] for row in job["results"]], [1, 1])
        self.assertEqual(len(self.exported()), 2)

    def test_failed_detail_is_excluded_and_other_items_are_saved(self):
        self.site["/"] = (200, '<a href="/gone">Gone</a><a href="/ok">Available</a>')
        self.site["/gone"] = (404, "<title>Missing</title><h1>Removed</h1>")
        self.site["/ok"] = (200, "<title>Item</title><h1>Good</h1>")
        job = self.run_scrape("click_through", item_selector="a", max_items=2)
        self.assertEqual([row["url"] for row in self.exported()], [ROOT + "/ok"])
        self.assertTrue(any("404" in e["message"] for e in job["events"]))

    def test_document_and_nested_feed_reach_delayed_next_batch(self):
        for selector in ("body", "#feed"):
            with self.subTest(selector=selector):
                nested = selector == "#feed"
                style = "height:400px;overflow:auto" if nested else ""
                self.site["/"] = (200, f"""<!doctype html><title>Feed</title>
                    <div id="feed" style="{style}"><p style="height:9000px">Start {selector}</p></div>
                    <script>
                    const view = {'feed' if nested else 'document.scrollingElement'};
                    let loaded = false;
                    {'feed' if nested else 'window'}.addEventListener('scroll', () => {{
                      if (!loaded && view.scrollTop + view.clientHeight >= view.scrollHeight - 1) {{
                        loaded = true;
                        setTimeout(() => feed.insertAdjacentHTML('beforeend', '<p>Loaded {selector}</p>'), 180);
                      }}
                    }});
                    </script>""")
                job = self.run_scrape("scroll", url=ROOT + "/?target=" + str(nested),
                                      feed_selector=selector, max_scrolls=10)
                self.assertEqual(job["status"], "done")
                self.assertIn("Loaded " + selector, job["results"][0]["content_preview"])


if __name__ == "__main__":
    unittest.main()
