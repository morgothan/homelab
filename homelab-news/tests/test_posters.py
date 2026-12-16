import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import posters

JPEG = b"\xff\xd8\xff\xe0poster"
REAL_CLIENT = httpx.AsyncClient


def _event(subject, kind="movie", lookup=""):
    return {"notification_type": "MEDIA_AVAILABLE", "event": "Media Available",
            "subject": subject, "lookup_title": lookup or subject,
            "media": {"mediaType": kind}}


class PosterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.requests = []
        self.seen = []
        self.images = {}  # rating key -> (status, content type, body) when not a good JPEG
        self.error = None
        links = os.path.join(tmp.name, "links.json")
        with open(links, "w", encoding="utf-8") as handle:
            json.dump({
                "gone (2026)": {},
                "movie (2026)": {"source": "plex", "rating_key": "26722",
                                 "series_rating_key": "", "machine_id": "m1",
                                 "media_type": "movie"},
                "show s01e01 — pilot": {"source": "plex", "rating_key": "900",
                                        "series_rating_key": "18528",
                                        "machine_id": "m1", "media_type": "episode"},
            }, handle)
        for name, value in {"IMAGE_DIR": tmp.name, "MEDIA_LINKS_FILE": links}.items():
            patcher = patch.object(posters, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, value in {"TAUTULLI_URL": "http://tautulli.test",
                            "TAUTULLI_KEY": "k"}.items():
            patcher = patch.object(posters.tautulli, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(posters.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
            transport=httpx.MockTransport(self._handle), **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _handle(self, request):
        self.seen.append(request)
        self.requests.append((request.url.path, dict(request.url.params)))
        if self.error:
            raise self.error
        rating_key = request.url.params.get("rating_key")
        status, kind, body = self.images.get(
            rating_key, (200, "image/jpeg", JPEG))
        return httpx.Response(status, content=body, headers={"content-type": kind})

    def _attach(self, *events):
        card = {"headline": "New", "source": "seerr-library-additions"}
        other = {"headline": "Other"}
        asyncio.run(posters.attach_poster([other, card], list(events)))
        self.assertNotIn("image", other)
        return card

    def test_movie_cache_entry_yields_a_cached_jpeg(self):
        card = self._attach(_event("Movie (2026)"))
        self.assertRegex(card["image"], r"^/images/posters/[0-9a-f]{20}\.jpg$")
        self.assertEqual(card["image_alt"], "Poster: Movie (2026)")
        path = os.path.join(posters.IMAGE_DIR, card["image"].removeprefix("/images/"))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), JPEG)
        self.assertEqual(self.requests[0][0], "/api/v2")
        self.assertEqual(self.requests[0][1]["cmd"], "pms_image_proxy")
        self.assertEqual(self.requests[0][1]["rating_key"], "26722")
        self.assertEqual(self.requests[0][1]["width"], "512")
        self.assertEqual(self.requests[0][1]["height"], "768")
        self.assertEqual(self.requests[0][1]["img_format"], "jpg")

    def test_episode_cache_entry_uses_the_series_poster_and_title(self):
        card = self._attach(_event("Show S01E01 — Pilot", "episode", "Show"))
        self.assertEqual(self.requests[0][1]["rating_key"], "18528")
        self.assertEqual(card["image_alt"], "Poster: Show")

    def test_unresolved_lead_produces_no_image_and_no_image_request(self):
        card = self._attach(_event("Unknown"), _event("Gone (2026)"),
                            _event("Movie (2026)"))
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, [])

    def test_cached_poster_is_reused_without_a_second_request(self):
        self._attach(_event("Movie (2026)"))
        self.requests.clear()
        card = self._attach(_event("Movie (2026)"))
        self.assertRegex(card["image"], r"^/images/posters/[0-9a-f]{20}\.jpg$")
        self.assertEqual(self.requests, [])

    def test_unusable_image_leaves_the_card_text_only_and_saves_nothing(self):
        for bad in ((400, "text/html", b"no poster"),
                    (200, "text/html", b"<html>login</html>"),
                    (200, "image/jpeg", b"")):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(posters, "IMAGE_DIR", tmp):
                self.images = {"26722": bad}
                card = self._attach(_event("Movie (2026)"),
                                    _event("Show S01E01 — Pilot", "episode", "Show"))
                self.assertNotIn("image", card)
                poster_dir = os.path.join(tmp, "posters")
                self.assertEqual(os.listdir(poster_dir) if os.path.isdir(poster_dir) else [], [])

    def test_event_rating_keys_win_over_the_link_cache(self):
        event = _event("Movie (2026)")
        event.update({"rating_key": "900", "series_rating_key": "", "machine_id": "m1"})
        card = self._attach(event)
        self.assertEqual(self.requests[0][1]["rating_key"], "900")
        self.assertIn("image", card)

    def test_event_episode_keys_use_the_series_rating_key(self):
        event = _event("Show S01E01 — Pilot", "episode", "Show")
        event.update({"rating_key": "900", "series_rating_key": "18528", "machine_id": "m1"})
        self._attach(event)
        self.assertEqual(self.requests[0][1]["rating_key"], "18528")

    def test_unreachable_tautulli_stops_after_one_request(self):
        self.error = httpx.ConnectError("down")
        self.assertNotIn("image", self._attach(_event("Movie (2026)")))
        self.assertEqual(len(self.requests), 1)

    def test_connection_lost_during_image_download_stops_requests(self):
        def handle(request):
            self.error = httpx.ReadTimeout("slow")
            return self._handle(request)
        with patch.object(posters.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
                transport=httpx.MockTransport(handle), **kw)):
            card = self._attach(_event("Movie (2026)"),
                                _event("Show S01E01 — Pilot", "episode", "Show"))
        self.assertNotIn("image", card)
        self.assertEqual(len(self.requests), 1)

    def test_newer_title_replaces_an_older_cached_poster(self):
        older = _event("Movie (2026)")
        newer = _event("Show S01E01 — Pilot", "episode", "Show")
        self._attach(older)
        self.assertEqual(self._attach(newer, older)["image_alt"], "Poster: Show")

    def test_unresolved_lead_does_not_reuse_an_older_poster(self):
        older = _event("Movie (2026)")
        self._attach(older)
        self.requests.clear()
        card = self._attach(_event("Gone (2026)"), older)
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, [])

    def test_unreachable_tautulli_does_not_reuse_an_older_poster(self):
        older = _event("Movie (2026)")
        self._attach(older)
        self.requests.clear()
        self.error = httpx.ConnectError("down")
        card = self._attach(_event("Show S01E01 — Pilot", "episode", "Show"), older)
        self.assertNotIn("image", card)
        self.assertEqual(len(self.requests), 1)

    def test_failed_save_leaves_the_card_alone(self):
        with patch.object(posters, "save_bytes", return_value=False):
            self.assertNotIn("image", self._attach(_event("Movie (2026)")))

    def test_every_request_is_authenticated(self):
        self._attach(_event("Movie (2026)"))
        self.assertTrue(self.seen)
        for request in self.seen:
            self.assertEqual(request.headers["X-Api-Key"], "k")

    def test_cached_poster_renders_with_unconfigured_tautulli(self):
        name = posters._poster_name("26722")
        path = os.path.join(posters.IMAGE_DIR, "posters", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(JPEG)
        with patch.object(posters.tautulli, "configured", lambda: False):
            card = self._attach(_event("Movie (2026)"))
        self.assertEqual(card["image"], f"/images/posters/{name}")
        self.assertEqual(card["image_alt"], "Poster: Movie (2026)")
        self.assertEqual(self.requests, [])

    def test_unconfigured_tautulli_makes_no_requests(self):
        for name in ("TAUTULLI_URL", "TAUTULLI_KEY"):
            with self.subTest(name), patch.object(posters.tautulli, name, ""):
                self.assertNotIn("image", self._attach(_event("Movie (2026)")))
        self.assertEqual(self.requests, [])

    def test_existing_card_image_is_kept(self):
        card = {"source": "seerr-library-additions", "image": "/images/x.png"}
        asyncio.run(posters.attach_poster([card], [_event("Movie (2026)")]))
        self.assertEqual(card["image"], "/images/x.png")
        self.assertEqual(self.requests, [])

    def test_unexpected_errors_never_escape(self):
        with patch.object(posters, "load_json", side_effect=RuntimeError("boom")), \
                self.assertLogs(posters.log, level="WARNING"):
            self.assertNotIn("image", self._attach(_event("Movie (2026)")))

    def test_unresolved_episode_lead_uses_same_series_sibling_poster(self):
        lead = _event("Show S01E02 — Part Two", "episode", "Show")
        sibling = _event("Show S01E01 — Pilot", "episode", "Show")
        card = self._attach(lead, sibling)
        self.assertRegex(card["image"], r"^/images/posters/[0-9a-f]{20}\.jpg$")
        self.assertEqual(card["image_alt"], "Poster: Show")
        self.assertEqual(self.requests[0][1]["rating_key"], "18528")

    def test_unresolved_episode_lead_does_not_use_a_different_series_poster(self):
        lead = _event("Other S01E02 — Part Two", "episode", "Other")
        sibling = _event("Show S01E01 — Pilot", "episode", "Show")
        card = self._attach(lead, sibling)
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, [])

    def test_unresolved_episode_lead_does_not_use_a_movie_poster(self):
        lead = _event("Show S01E02 — Part Two", "episode", "Show")
        movie = _event("Movie (2026)", lookup="Show")
        card = self._attach(lead, movie)
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, [])

    def test_unresolved_episode_lead_ignores_non_addition_sibling(self):
        lead = _event("Show S01E02 — Part Two", "episode", "Show")
        sibling = {"notification_type": "MEDIA_AUTO_APPROVED",
                   "event": "Series Request Automatically Approved",
                   "subject": "Show S01E01 — Pilot", "lookup_title": "Show",
                   "media": {"mediaType": "episode"}}
        card = self._attach(lead, sibling)
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
