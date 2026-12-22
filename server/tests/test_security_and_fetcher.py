import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SERVER_DIR = Path(__file__).resolve().parent.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from api.auth import (
    hash_password,
    load_secret_key,
    verify_configured_credentials,
    verify_password,
)
from scraper import fetcher
from scraper.security import validate_public_http_url


class SecurityUrlValidationTests(unittest.TestCase):
    def test_rejects_non_http_schemes_and_credentials(self):
        for bad in [
            "",
            "file:///etc/passwd",
            "ftp://example.com/data",
            "javascript:alert(1)",
            "https://user:pass@example.com",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_public_http_url(bad, resolve_dns=False)

    def test_rejects_local_and_private_ip_literals(self):
        for bad in [
            "http://localhost:8000",
            "http://sub.localhost/api",
            "http://service.internal/metrics",
            "http://printer.local",
            "http://127.0.0.1:8000",
            "http://10.0.0.1",
            "http://172.16.0.5",
            "http://192.168.1.1",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://0.0.0.0/",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    validate_public_http_url(bad, resolve_dns=False)

    def test_rejects_dns_resolving_to_private_ip(self):
        fake_addrinfo = [(2, 1, 6, "", ("127.0.0.1", 80))]
        with patch("scraper.security.socket.getaddrinfo", return_value=fake_addrinfo):
            with self.assertRaises(ValueError):
                validate_public_http_url("https://rebind.example.com", resolve_dns=True)

    def test_accepts_public_ip_and_public_dns(self):
        self.assertEqual(
            validate_public_http_url("https://93.184.216.34/page", resolve_dns=False),
            "https://93.184.216.34/page",
        )
        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("scraper.security.socket.getaddrinfo", return_value=fake_addrinfo):
            self.assertEqual(
                validate_public_http_url("https://example.com/articles", resolve_dns=True),
                "https://example.com/articles",
            )


class AuthHelperTests(unittest.TestCase):
    def test_secret_key_never_falls_back_to_changeme(self):
        with patch.dict(os.environ, {"SECRET_KEY": "changeme", "ENVIRONMENT": "development"}, clear=False):
            secret = load_secret_key()
            self.assertNotEqual(secret, "changeme")
            self.assertGreaterEqual(len(secret), 32)

    def test_secret_key_requires_non_placeholder_in_production(self):
        with patch.dict(os.environ, {"SECRET_KEY": "", "ENVIRONMENT": "production"}, clear=False):
            with self.assertRaises(RuntimeError):
                load_secret_key()

    def test_pbkdf2_password_hash_and_verify(self):
        stored = hash_password("s3cur3-pass!", iterations=1000)
        self.assertTrue(stored.startswith("pbkdf2_sha256$1000$"))
        self.assertTrue(verify_password("s3cur3-pass!", stored))
        self.assertFalse(verify_password("wrong-pass", stored))
        self.assertFalse(verify_password("s3cur3-pass!", "invalid-format"))

    def test_verify_configured_credentials_requires_env(self):
        with patch.dict(os.environ, {"AUTH_USERNAME": "", "AUTH_PASSWORD_HASH": "", "AUTH_PASSWORD": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                verify_configured_credentials("admin", "admin")

    def test_verify_configured_credentials_with_hash(self):
        stored = hash_password("top-secret", iterations=1000)
        with patch.dict(
            os.environ,
            {"AUTH_USERNAME": "scraper_admin", "AUTH_PASSWORD_HASH": stored, "AUTH_PASSWORD": ""},
            clear=False,
        ):
            self.assertTrue(verify_configured_credentials("scraper_admin", "top-secret"))
            self.assertFalse(verify_configured_credentials("admin", "top-secret"))
            self.assertFalse(verify_configured_credentials("scraper_admin", "wrong"))


class FetcherSecurityAndBugfixTests(unittest.TestCase):
    def _mock_playwright(self, page):
        browser = MagicMock()
        context = MagicMock()
        context.new_page.return_value = page
        browser.new_context.return_value = context
        pw = MagicMock()
        pw.chromium.launch.return_value = browser
        cm = MagicMock()
        cm.__enter__.return_value = pw
        cm.__exit__.return_value = False
        return cm

    def test_infinite_scroll_parameterizes_selector(self):
        malicious_selector = 'body"); window.pwned = true; ("'
        page = MagicMock()
        page.url = "https://example.com/feed"
        page.evaluate.side_effect = [None, 1200, None, 1200]
        page.content.return_value = "<html><title>Feed</title><body><p>Hello world content here enough chars</p></body></html>"

        with patch("scraper.fetcher.validate_public_http_url", side_effect=lambda u, **_: u), \
             patch("scraper.fetcher.sync_playwright", return_value=self._mock_playwright(page)), \
             patch("scraper.fetcher.time.sleep"):
            result = fetcher.fetch_infinite_scroll("https://example.com/feed", feed_selector=malicious_selector, max_scrolls=3)

        self.assertEqual(result["title"], "Feed")
        for call in page.evaluate.call_args_list:
            js_expr = call.args[0]
            self.assertNotIn(malicious_selector, js_expr)
            self.assertNotIn("window.pwned", js_expr)

    def test_click_through_avoids_url_collision_for_inline_panels(self):
        page = MagicMock()
        page.url = "https://example.com/list"
        item1, item2 = MagicMock(), MagicMock()
        page.query_selector_all.return_value = [item1, item2]
        page.content.side_effect = [
            "<html><title>Item 1</title><body><p>Detail one content is long enough to keep</p></body></html>",
            "<html><title>Item 2</title><body><p>Detail two content is long enough to keep</p></body></html>",
        ]

        with patch("scraper.fetcher.validate_public_http_url", side_effect=lambda u, **_: u), \
             patch("scraper.fetcher.sync_playwright", return_value=self._mock_playwright(page)), \
             patch("scraper.fetcher.time.sleep"):
            results = fetcher.fetch_with_click_through("https://example.com/list", item_selector=".card", max_items=2)

        self.assertEqual([r["url"] for r in results], [
            "https://example.com/list#item-1",
            "https://example.com/list#item-2",
        ])

    def test_click_through_uses_navigated_url_and_returns_to_list(self):
        page = MagicMock()
        page.url = "https://example.com/list"
        item1, item2 = MagicMock(), MagicMock()

        def click_item1():
            page.url = "https://example.com/items/1"

        def click_item2():
            page.url = "https://example.com/items/2"

        def goto(target, **_kwargs):
            page.url = target

        item1.click.side_effect = click_item1
        item2.click.side_effect = click_item2
        page.goto.side_effect = goto
        page.query_selector_all.side_effect = [[item1, item2], [item1, item2]]
        page.content.side_effect = [
            "<html><title>One</title><body><p>First detail page</p></body></html>",
            "<html><title>Two</title><body><p>Second detail page</p></body></html>",
        ]

        with patch("scraper.fetcher.validate_public_http_url", side_effect=lambda u, **_: u), \
             patch("scraper.fetcher.sync_playwright", return_value=self._mock_playwright(page)), \
             patch("scraper.fetcher.time.sleep"):
            results = fetcher.fetch_with_click_through("https://example.com/list", item_selector=".card", max_items=2)

        self.assertEqual([r["url"] for r in results], [
            "https://example.com/items/1",
            "https://example.com/items/2",
        ])
        self.assertEqual(page.goto.call_count, 3)

    def test_static_fetch_blocks_redirect_to_private_ip(self):
        redirect_resp = MagicMock(status_code=302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("scraper.security.socket.getaddrinfo", return_value=fake_addrinfo), \
             patch("requests.get", return_value=redirect_resp) as mock_get, \
             patch("scraper.fetcher.time.sleep"):
            with self.assertRaises(ValueError):
                fetcher.fetch_page_static("https://example.com/redirect")
            mock_get.assert_called_once()
            self.assertFalse(mock_get.call_args.kwargs["allow_redirects"])


class ApiEndpointSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "redbeat" not in sys.modules:
            redbeat_stub = types.ModuleType("redbeat")
            redbeat_stub.RedBeatSchedulerEntry = MagicMock()
            sys.modules["redbeat"] = redbeat_stub

        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_env = os.environ.copy()
        os.environ["DATABASE_URL"] = f"sqlite:///{cls._tmpdir.name}/test.db"
        os.environ["SECRET_KEY"] = "test-secret-key-for-unit-tests-only-12345"
        os.environ["AUTH_USERNAME"] = "testadmin"
        os.environ["AUTH_PASSWORD_HASH"] = hash_password("correct-horse-battery", iterations=1000)
        os.environ.pop("AUTH_PASSWORD", None)

        from fastapi.testclient import TestClient
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        import api.main as main_mod
        import models.db as db_mod
        import pipeline.export as export_mod
        import pipeline.store as store_mod

        cls._orig_engine = db_mod.engine
        cls._orig_session_local = db_mod.SessionLocal
        cls._orig_secret_key = main_mod.SECRET_KEY
        test_engine = create_engine(
            os.environ["DATABASE_URL"], connect_args={"check_same_thread": False}
        )
        db_mod.engine = test_engine
        db_mod.SessionLocal = sessionmaker(bind=test_engine)
        store_mod.SessionLocal = db_mod.SessionLocal
        export_mod.SessionLocal = db_mod.SessionLocal
        main_mod.init_db = db_mod.init_db
        main_mod.SECRET_KEY = os.environ["SECRET_KEY"]

        cls.main_mod = main_mod
        cls.db_mod = db_mod
        cls.store_mod = store_mod
        cls.export_mod = export_mod
        cls.client = TestClient(main_mod.app)
        cls.db_mod.init_db()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.db_mod.engine.dispose()
        cls.db_mod.engine = cls._orig_engine
        cls.db_mod.SessionLocal = cls._orig_session_local
        cls.store_mod.SessionLocal = cls._orig_session_local
        cls.export_mod.SessionLocal = cls._orig_session_local
        cls.main_mod.SECRET_KEY = cls._orig_secret_key
        os.environ.clear()
        os.environ.update(cls._orig_env)
        cls._tmpdir.cleanup()

    def _auth_header(self):
        resp = self.client.post("/api/token", json={"username": "testadmin", "password": "correct-horse-battery"})
        self.assertEqual(resp.status_code, 200)
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def test_token_rejects_default_admin_admin_and_unconfigured_env(self):
        bad = self.client.post("/api/token", json={"username": "admin", "password": "admin"})
        self.assertEqual(bad.status_code, 401)

        with patch.dict(os.environ, {"AUTH_USERNAME": "", "AUTH_PASSWORD_HASH": "", "AUTH_PASSWORD": ""}):
            unconfigured = self.client.post("/api/token", json={"username": "testadmin", "password": "correct-horse-battery"})
            self.assertEqual(unconfigured.status_code, 503)

    def test_scrape_and_schedules_reject_ssrf_urls(self):
        headers = self._auth_header()
        for bad_url in [
            "http://127.0.0.1:8000/api/health",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:3000",
            "file:///etc/passwd",
        ]:
            with self.subTest(url=bad_url):
                r1 = self.client.post("/api/scrape", json={"url": bad_url}, headers=headers)
                self.assertEqual(r1.status_code, 400)
                r2 = self.client.post("/api/schedules", json={"url": bad_url}, headers=headers)
                self.assertEqual(r2.status_code, 400)

    def test_scrape_accepts_public_url(self):
        headers = self._auth_header()
        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]
        with patch("scraper.security.socket.getaddrinfo", return_value=fake_addrinfo), \
             patch.object(self.main_mod.scrape_url, "delay", return_value=MagicMock(id="task-123")):
            resp = self.client.post("/api/scrape", json={"url": "https://example.com"}, headers=headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "queued")


if __name__ == "__main__":
    unittest.main()
