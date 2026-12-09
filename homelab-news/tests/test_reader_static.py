"""FastAPI servicing for the Solid client at root, with classic fallback."""

import importlib
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import web

SHELL = (
    "<!DOCTYPE html><html><head><title>The Sketchy As Fuckistan Times</title>"
    '<script type="module" src="/assets/app-deadbeef.js"></script>'
    "</head><body></body></html>"
)


def _write(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class ReaderStaticTests(unittest.TestCase):
    """Point READER_STATIC_DIR at a fixture build, then exercise root routing."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        _write(os.path.join(cls.tmp, "index.html"), SHELL)
        assets = os.path.join(cls.tmp, "assets")
        os.makedirs(assets)
        _write(os.path.join(assets, "app-deadbeef.js"), "console.log('reader');\n")
        cls.previous_static_dir = os.environ.get("READER_STATIC_DIR")
        os.environ["READER_STATIC_DIR"] = cls.tmp
        cls.web = importlib.reload(web)
        cls.client = TestClient(cls.web.app)

    @classmethod
    def tearDownClass(cls):
        if cls.previous_static_dir is None:
            os.environ.pop("READER_STATIC_DIR", None)
        else:
            os.environ["READER_STATIC_DIR"] = cls.previous_static_dir
        importlib.reload(web)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_root_serves_the_shell(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])
        self.assertIn("The Sketchy As Fuckistan Times", response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-cache")

    def test_shell_served_for_client_routes(self):
        for path in ("/archive", "/wire", "/blotter", "/trends", "/services", "/investigations"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text, SHELL)

    def test_assets_served_with_immutable_cache(self):
        response = self.client.get("/assets/app-deadbeef.js")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "console.log('reader');\n")
        self.assertEqual(
            response.headers.get("cache-control"),
            "public, max-age=31536000, immutable",
        )

    def test_missing_asset_is_not_masked_by_shell(self):
        response = self.client.get("/assets/missing.js")
        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(response.text, SHELL)

    def test_reader_api_is_not_shadowed(self):
        response = self.client.get("/api/reader/meta")
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/json", response.headers["content-type"])
        self.assertIn("sections", response.json())
        self.assertEqual(response.json()["site_name"], "The Sketchy As Fuckistan Times")

    def test_unknown_api_is_not_masked_by_shell(self):
        response = self.client.get("/api/does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(response.text, SHELL)

    def test_classic_paths_redirect_to_reader(self):
        for path, status, expected in (
            ("/classic", 308, "/"),
            ("/classic/archive/2026-11-01", 308, "/archive/2026-11-01"),
            ("/classic/search?q=kopia", 308, "/search?q=kopia"),
            ("/classic/detailed", 301, "/current"),
            ("/detailed", 301, "/current"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers["location"], expected)

    def test_classic_redirect_stays_onsite(self):
        for path in ("/classic//evil.example", "/classic/%5Cevil.example"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                location = response.headers["location"]
                self.assertTrue(location.startswith("/"))
                self.assertNotIn(location[1:2], ("/", "\\"))

    def test_classic_api_removed(self):
        self.assertEqual(self.client.get("/api/bans").status_code, 404)

    def test_legacy_reader_paths_redirect_to_root(self):
        response = self.client.get("/reader", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "/")

        response = self.client.get("/reader/archive", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "/archive")

        response = self.client.get("/reader/search?q=traefik", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "/search?q=traefik")

        response = self.client.get("/reader/archive/2026-11-25?x=1", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "/archive/2026-11-25?x=1")

    def test_bare_reader_ignores_a_path_query(self):
        response = self.client.get("/reader?path=//evil.com", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        location = response.headers["location"]
        self.assertEqual(location, "/?path=//evil.com")
        self.assertFalse(location.startswith("//"))

    def test_double_slash_reader_path_stays_on_site(self):
        for path, expected in (
            ("/reader//evil.com", "/evil.com"),
            ("/reader/%5Cevil.com", "/evil.com"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 308)
                self.assertEqual(response.headers["location"], expected)
                self.assertFalse(response.headers["location"].startswith("//"))

    def test_reader_trailing_slash_redirects_to_root(self):
        response = self.client.get("/reader/", follow_redirects=False)
        self.assertEqual(response.status_code, 308)
        self.assertEqual(response.headers["location"], "/")

    def test_root_favicon_and_health_stay_unshadowed(self):
        self.assertEqual(self.client.get("/health").json()["status"], "ok")
        self.assertIn("svg", self.client.get("/favicon.svg").headers["content-type"])

    def test_story_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            images = os.path.join(tmp, "images")  # does not exist yet
            with patch("config.IMAGE_DIR", images):
                client = TestClient(importlib.reload(web).app)
            try:
                missing = client.get("/images/charts/a.svg")
                self.assertEqual(missing.status_code, 404)
                self.assertNotEqual(missing.text, SHELL)
                os.makedirs(os.path.join(images, "charts"))
                _write(os.path.join(images, "charts", "a.svg"), "<svg/>")
                found = client.get("/images/charts/a.svg")
                self.assertEqual(found.status_code, 200)
                self.assertEqual(found.headers["cache-control"], "no-cache")
                self.assertIn("image/svg+xml", found.headers["content-type"])
            finally:
                importlib.reload(web)


if __name__ == "__main__":
    unittest.main()
