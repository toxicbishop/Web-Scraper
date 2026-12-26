import csv
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SERVER_DIR = Path(__file__).resolve().parent.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from api.auth import hash_password
from scraper.fetcher import parse_html


class StructuredExtractionAndFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._orig_env = os.environ.copy()
        os.environ["DATABASE_URL"] = f"sqlite:///{cls._tmpdir.name}/features.db"
        os.environ["SECRET_KEY"] = "test-secret-key-for-feature-tests-only-98765"
        os.environ["AUTH_USERNAME"] = "featureadmin"
        os.environ["AUTH_PASSWORD_HASH"] = hash_password("feature-pass-123", iterations=1000)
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
        cls.export_mod = export_mod
        cls.store_mod = store_mod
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
        resp = self.client.post(
            "/api/token",
            json={"username": "featureadmin", "password": "feature-pass-123"},
        )
        self.assertEqual(resp.status_code, 200)
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def test_parse_html_extracts_metadata_links_and_custom_selectors(self):
        html = """
        <html>
          <head>
            <title>Product Page</title>
            <meta name="description" content="Widget details and pricing">
          </head>
          <body>
            <h1>Super Widget</h1>
            <span class="price">$19.99</span>
            <a href="/specs">Specs</a>
            <a href="https://docs.example.com/manual">Manual</a>
            <a href="javascript:void(0)">Ignore</a>
          </body>
        </html>
        """
        parsed = parse_html(
            "https://shop.example.com/widget",
            html,
            selectors={"heading": "h1", "price": ".price", "missing": ".nope"},
        )
        self.assertEqual(parsed["title"], "Product Page")
        extracted = parsed["extracted_data"]
        self.assertEqual(extracted["meta_description"], "Widget details and pricing")
        self.assertEqual(
            extracted["links"],
            ["https://shop.example.com/specs", "https://docs.example.com/manual"],
        )
        self.assertEqual(
            extracted["fields"],
            {"heading": "Super Widget", "price": "$19.99", "missing": None},
        )

    def test_jobs_stats_search_delete_and_exports(self):
        headers = self._auth_header()
        fake_addrinfo = [(2, 1, 6, "", ("93.184.216.34", 443))]

        # Queue 2 jobs via API
        with patch("scraper.security.socket.getaddrinfo", return_value=fake_addrinfo), \
             patch("workers.tasks.scrape_url.delay", side_effect=[MagicMock(id="t-1"), MagicMock(id="t-2")]):
            r1 = self.client.post("/api/scrape", json={"url": "https://alpha.example.com/a", "mode": "static"}, headers=headers)
            r2 = self.client.post("/api/scrape", json={"url": "https://beta.example.com/b", "mode": "playwright"}, headers=headers)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

        # Save 2 pages directly via store (avoiding Redis dependency via in-memory fallback)
        with patch.object(self.store_mod, "is_duplicate", return_value=False), \
             patch.object(self.store_mod, "mark_seen"):
            p1 = self.store_mod.save_page({
                "url": "https://alpha.example.com/a",
                "title": "Alpha Guide",
                "content": "Alpha body " + ("x" * 600),
                "content_hash": "hash_alpha",
                "extracted_data": {"fields": {"heading": "Alpha"}},
            })
            p2 = self.store_mod.save_page({
                "url": "https://beta.example.com/b",
                "title": "Beta Notes",
                "content": "Beta body content that is sufficiently long for quality gate",
                "content_hash": "hash_beta",
                "extracted_data": None,
            })
        self.assertIsNotNone(p1)
        self.assertIsNotNone(p2)

        # /api/jobs
        jobs_resp = self.client.get("/api/jobs", params={"status": "queued"}, headers=headers)
        self.assertEqual(jobs_resp.status_code, 200)
        jobs_data = jobs_resp.json()
        self.assertEqual(jobs_data["total"], 2)
        self.assertEqual(len(jobs_data["items"]), 2)
        self.assertEqual({j["mode"] for j in jobs_data["items"]}, {"static", "playwright"})

        # /api/stats
        stats_resp = self.client.get("/api/stats", headers=headers)
        self.assertEqual(stats_resp.status_code, 200)
        stats = stats_resp.json()
        self.assertEqual(stats["total_pages"], 2)
        self.assertEqual(stats["total_jobs"], 2)
        self.assertEqual(stats["jobs_by_status"]["queued"], 2)

        # /api/data search and domain filter
        search_resp = self.client.get("/api/data", params={"q": "Alpha"}, headers=headers)
        self.assertEqual(search_resp.status_code, 200)
        self.assertEqual(search_resp.json()["total"], 1)
        self.assertEqual(search_resp.json()["items"][0]["title"], "Alpha Guide")
        self.assertTrue(search_resp.json()["items"][0]["has_extracted_data"])

        domain_resp = self.client.get("/api/data", params={"domain": "beta.example.com"}, headers=headers)
        self.assertEqual(domain_resp.status_code, 200)
        self.assertEqual(domain_resp.json()["total"], 1)
        self.assertEqual(domain_resp.json()["items"][0]["title"], "Beta Notes")

        # /api/data/{id} returns parsed extracted_data
        detail_resp = self.client.get(f"/api/data/{p1.id}", headers=headers)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.json()["extracted_data"], {"fields": {"heading": "Alpha"}})

        # /api/export formats: csv preview, csv full, json, md, invalid
        csv_preview = self.client.get("/api/export", params={"format": "csv", "full": False}, headers=headers)
        self.assertEqual(csv_preview.status_code, 200)
        rows_preview = list(csv.reader(io.StringIO(csv_preview.text)))
        self.assertEqual(rows_preview[0][-2], "content_preview")

        csv_full = self.client.get("/api/export", params={"format": "csv", "full": True}, headers=headers)
        self.assertEqual(csv_full.status_code, 200)
        rows_full = list(csv.reader(io.StringIO(csv_full.text)))
        self.assertEqual(rows_full[0][-2], "content")
        self.assertTrue(any(len(r[-2]) > 550 for r in rows_full[1:]))

        json_exp = self.client.get("/api/export", params={"format": "json"}, headers=headers)
        self.assertEqual(json_exp.status_code, 200)
        parsed_json = json.loads(json_exp.text)
        self.assertEqual(len(parsed_json), 2)

        md_exp = self.client.get("/api/export", params={"format": "md"}, headers=headers)
        self.assertEqual(md_exp.status_code, 200)
        self.assertIn("# Scraped Pages", md_exp.text)
        self.assertIn("Alpha Guide", md_exp.text)

        bad_exp = self.client.get("/api/export", params={"format": "xml"}, headers=headers)
        self.assertEqual(bad_exp.status_code, 400)

        # Root and health endpoints (Render root & /api/health)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        self.assertEqual(self.client.get("/api/health").json(), {"status": "ok"})

        # DELETE /api/data/{id}
        del_resp = self.client.delete(f"/api/data/{p2.id}", headers=headers)
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(self.client.get(f"/api/data/{p2.id}", headers=headers).status_code, 404)
        self.assertEqual(self.client.get("/api/stats", headers=headers).json()["total_pages"], 1)

    def test_store_quality_gate_dedup_and_upsert(self):
        # Low-quality page (empty title + short content) is rejected
        low = self.store_mod.save_page({
            "url": "https://low.example.com",
            "title": "",
            "content": "too short",
            "content_hash": "hash_low",
        })
        self.assertIsNone(low)

        # A cache hit only suppresses content that is still stored.
        with patch.object(self.store_mod, "is_duplicate", return_value=True), \
             patch.object(self.store_mod, "mark_seen"):
            self.store_mod.save_page({
                "url": "https://original.example.com",
                "title": "Valid Title",
                "content": "Valid content " * 10,
                "content_hash": "hash_dup",
            })
            dup = self.store_mod.save_page({
                "url": "https://dup.example.com",
                "title": "Valid Title",
                "content": "Valid content " * 10,
                "content_hash": "hash_dup",
            })
        self.assertIsNone(dup)

        # Re-scraping same URL with new hash updates in place rather than duplicating rows
        with patch.object(self.store_mod, "is_duplicate", return_value=False), \
             patch.object(self.store_mod, "mark_seen"):
            first = self.store_mod.save_page({
                "url": "https://upsert.example.com/item",
                "title": "V1",
                "content": "First version content " * 5,
                "content_hash": "hash_v1",
            })
            second = self.store_mod.save_page({
                "url": "https://upsert.example.com/item",
                "title": "V2",
                "content": "Second version content " * 5,
                "content_hash": "hash_v2",
            })
        self.assertEqual(first.id, second.id)
        self.assertEqual(second.title, "V2")
        self.assertEqual(second.content_hash, "hash_v2")


if __name__ == "__main__":
    unittest.main()
