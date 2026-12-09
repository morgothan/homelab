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
    return {"subject": subject, "lookup_title": lookup or subject, "media": {"mediaType": kind}}


class PosterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.requests = []
        self.items = {"movie-1": {"Type": "Movie"},
                      "ep-1": {"Type": "Episode", "SeriesId": "series-1"}}
        self.error = None
        self.null_items = set()
        self.seen = []
        self.item_status = 200
        self.images = {}  # item id -> (status, content type, body) when not a good JPEG
        links = os.path.join(tmp.name, "links.json")
        with open(links, "w", encoding="utf-8") as handle:
            json.dump({"gone (2026)": {"item_id": "gone"},
                       "movie (2026)": {"item_id": "movie-1"},
                       "show s01e01 — pilot": {"item_id": "ep-1"}}, handle)
        for name, value in {"IMAGE_DIR": tmp.name, "MEDIA_LINKS_FILE": links,
                            "JELLYFIN_URL": "http://jellyfin.test", "JELLYFIN_KEY": "k"}.items():
            patcher = patch.object(posters, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(posters.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
            transport=httpx.MockTransport(self._handle), **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _handle(self, request):
        self.requests.append(request.url.path)
        self.seen.append(request)
        if self.error:
            raise self.error
        if request.url.path == "/Items":
            item_id = request.url.params["Ids"]
            if self.item_status != 200:
                return httpx.Response(self.item_status, json={"Items": [{"Type": "Movie"}]})
            if item_id in self.null_items:
                return httpx.Response(200, content=b"null",
                                      headers={"content-type": "application/json"})
            item = self.items.get(item_id)
            return httpx.Response(200, json={"Items": [item] if item else []})
        status, kind, body = self.images.get(
            request.url.path.split("/")[2], (200, "image/jpeg", JPEG))
        return httpx.Response(status, content=body, headers={"content-type": kind})

    def _attach(self, *events):
        card = {"headline": "New", "source": "seerr-library-additions"}
        other = {"headline": "Other"}
        asyncio.run(posters.attach_poster([other, card], list(events)))
        self.assertNotIn("image", other)
        return card

    def test_movie_poster_is_fetched_once_then_reused(self):
        card = self._attach(_event("Movie (2026)"))
        self.assertRegex(card["image"], r"^/images/posters/[0-9a-f]{20}\.jpg$")
        self.assertEqual(card["image_alt"], "Poster: Movie (2026)")
        path = os.path.join(posters.IMAGE_DIR, card["image"].removeprefix("/images/"))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), JPEG)
        self.requests.clear()
        self.assertEqual(self._attach(_event("Movie (2026)")), card)
        self.assertEqual(self.requests, [])

    def test_episode_uses_the_series_poster_and_title(self):
        card = self._attach(_event("Show S01E01 — Pilot", "episode", "Show"))
        self.assertIn("/Items/series-1/Images/Primary", self.requests)
        self.assertEqual(card["image_alt"], "Poster: Show")

    def test_unresolved_and_deleted_items_fall_through_to_the_next_title(self):
        card = self._attach(_event("Unknown"), _event("Gone (2026)"), _event("Movie (2026)"))
        self.assertEqual(card["image_alt"], "Poster: Movie (2026)")

    def test_null_item_payload_falls_through_to_the_next_candidate(self):
        self.null_items.add("movie-1")
        card = self._attach(_event("Movie (2026)"),
                            _event("Show S01E01 — Pilot", "episode", "Show"))
        self.assertEqual(card["image_alt"], "Poster: Show")

    def test_unreachable_jellyfin_stops_after_one_request(self):
        self.error = httpx.ConnectError("down")
        self.assertNotIn("image", self._attach(_event("Gone (2026)"), _event("Movie (2026)")))
        self.assertEqual(len(self.requests), 1)

    def test_newer_title_replaces_an_older_cached_poster(self):
        older, newer = _event("Movie (2026)"), _event("Show S01E01 — Pilot", "episode", "Show")
        self._attach(older)
        self.assertEqual(self._attach(newer, older)["image_alt"], "Poster: Show")

    def test_unreachable_jellyfin_falls_back_to_an_older_cached_poster(self):
        older = _event("Movie (2026)")
        self._attach(older)
        self.requests.clear()
        self.error = httpx.ConnectError("down")
        card = self._attach(_event("Gone (2026)"), _event("Show S01E01 — Pilot"), older)
        self.assertEqual(card["image_alt"], "Poster: Movie (2026)")
        self.assertEqual(len(self.requests), 1)

    def test_connection_lost_during_image_download_stops_requests(self):
        def handle(request):
            if request.url.path != "/Items":
                self.error = httpx.ReadTimeout("slow")
            return self._handle(request)
        with patch.object(posters.httpx, "AsyncClient", lambda **kw: REAL_CLIENT(
                transport=httpx.MockTransport(handle), **kw)):
            card = self._attach(_event("Movie (2026)"), _event("Show S01E01 — Pilot"))
        self.assertNotIn("image", card)
        self.assertEqual(self.requests, ["/Items", "/Items/movie-1/Images/Primary"])

    def test_unusable_images_are_not_saved_and_fall_through(self):
        for bad in ((404, "image/jpeg", JPEG), (200, "text/html", b"<html>login</html>"),
                    (200, "image/jpeg", b"")):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(posters, "IMAGE_DIR", tmp):
                self.images = {"movie-1": bad}
                card = self._attach(_event("Movie (2026)"),
                                    _event("Show S01E01 — Pilot", "episode", "Show"))
                self.assertEqual(card["image_alt"], "Poster: Show")
                self.assertEqual(len(os.listdir(os.path.join(tmp, "posters"))), 1)

    def test_failed_item_lookup_downloads_nothing(self):
        self.item_status = 500
        self.assertNotIn("image", self._attach(_event("Movie (2026)")))
        self.assertEqual(self.requests, ["/Items"])

    def test_failed_save_leaves_the_card_alone(self):
        with patch.object(posters, "save_bytes", return_value=False):
            self.assertNotIn("image", self._attach(_event("Movie (2026)")))

    def test_every_request_is_authenticated_and_the_image_is_bounded(self):
        self._attach(_event("Movie (2026)"))
        expected = posters.jellyfin_auth_headers("k")
        self.assertTrue(expected)
        for request in self.seen:
            for name, value in expected.items():
                self.assertEqual(request.headers[name], value)
        self.assertEqual(dict(self.seen[-1].url.params), {"maxWidth": "512", "quality": "90"})

    def test_item_id_on_the_event_wins_over_the_link_cache(self):
        self._attach({**_event("Movie (2026)"), "item_id": "ep-1"})
        self.assertIn("/Items/series-1/Images/Primary", self.requests)

    def test_at_most_ten_titles_are_tried(self):
        self._attach(*[{**_event(f"Deleted {n}"), "item_id": f"deleted-{n}"} for n in range(15)])
        self.assertEqual(len(self.requests), 10)

    def test_unconfigured_jellyfin_makes_no_requests(self):
        for name in ("JELLYFIN_URL", "JELLYFIN_KEY"):
            with self.subTest(name), patch.object(posters, name, ""):
                self.assertNotIn("image", self._attach(_event("Movie (2026)")))
        self.assertEqual(self.requests, [])

    def test_existing_card_image_is_kept(self):
        card = {"source": "seerr-library-additions", "image": "/images/x.png"}
        asyncio.run(posters.attach_poster([card], [_event("Movie (2026)")]))
        self.assertEqual(card["image"], "/images/x.png")

    def test_unexpected_errors_never_escape(self):
        with patch.object(posters, "load_json", side_effect=RuntimeError("boom")), \
                self.assertLogs(posters.log, level="WARNING"):
            self.assertNotIn("image", self._attach(_event("Movie (2026)")))


if __name__ == "__main__":
    unittest.main()
