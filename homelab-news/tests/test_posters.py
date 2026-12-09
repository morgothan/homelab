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
        if self.error:
            raise self.error
        if request.url.path == "/Items":
            item_id = request.url.params["Ids"]
            if item_id in self.null_items:
                return httpx.Response(200, content=b"null",
                                      headers={"content-type": "application/json"})
            item = self.items.get(item_id)
            return httpx.Response(200, json={"Items": [item] if item else []})
        return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})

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


if __name__ == "__main__":
    unittest.main()
