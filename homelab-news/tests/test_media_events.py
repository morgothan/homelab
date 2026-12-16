import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import lib
import media
import web
import webhooks


class _Client:
    """Stand-in httpx.AsyncClient; Tautulli calls are patched out in tests."""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class _PlexLibrary:
    """Fake Tautulli command handler backed by a small Plex library."""

    def __init__(self, shows=(), seasons=None, episodes=None, movies=(),
                 fail_query="", fail_error=RuntimeError):
        self.shows = list(shows)
        self.movies = list(movies)
        self.seasons = seasons or {}
        self.episodes = episodes or {}
        self.fail_query = fail_query
        self.fail_error = fail_error
        self.calls = []

    async def command(self, client, name, **params):
        self.calls.append((name, dict(params)))
        if name == "server_status":
            return {"connected": True}
        if name == "get_server_info":
            return {"pms_identifier": "machine-1"}
        if name == "search":
            query = str(params.get("query") or "")
            if self.fail_query and query.casefold() == self.fail_query.casefold():
                raise self.fail_error("Tautulli search failed")
            key = query.casefold()
            return {"results_list": {
                "show": [r for r in self.shows if key in r["title"].casefold()],
                "movie": [r for r in self.movies if key in r["title"].casefold()],
            }}
        if name == "get_children_metadata":
            source = self.seasons if params.get("media_type") == "show" else self.episodes
            rows = source.get(str(params.get("rating_key")), [])
            return {"children_list": [dict(row) for row in rows]}
        raise AssertionError(name)


class MediaEventTests(unittest.TestCase):
    def test_tautulli_recent_items_include_movies_and_episodes(self):
        now = datetime.now(timezone.utc)
        now_ts = int(now.timestamp())
        since_ts = int((now - timedelta(days=7)).timestamp())

        async def command(client, name, **params):
            if name == "server_status":
                return {"connected": True}
            if name == "get_server_info":
                return {"pms_identifier": "machine-1"}
            if name == "get_recently_added" and params["media_type"] == "movie":
                return {"recently_added": [
                    {"media_type": "movie", "rating_key": "26722", "title": "It",
                     "year": "2017", "added_at": str(now_ts - 1)},
                    {"media_type": "movie", "rating_key": "1",
                     "title": "Old Movie", "year": "1999",
                     "added_at": str(since_ts - 1)},
                    {"media_type": "movie", "rating_key": "2",
                     "title": "Future Movie", "year": "2030",
                     "added_at": str(now_ts + 60)},
                ]}
            if name == "get_recently_added":
                return {"recently_added": [
                    {"media_type": "season", "rating_key": "scrubs-s2",
                     "title": "Season 2", "added_at": str(now_ts)},
                ]}
            if name == "get_children_metadata":
                return {"children_list": [
                    {"media_type": "episode", "rating_key": "26721",
                     "title": "My Wonderful Life", "grandparent_title": "Scrubs (2026)",
                     "grandparent_rating_key": "18528",
                     "parent_media_index": "2", "media_index": "10",
                     "added_at": str(now_ts)},
                    {"media_type": "episode", "rating_key": "26720",
                     "title": "Too Old", "grandparent_title": "Scrubs (2026)",
                     "grandparent_rating_key": "18528",
                     "parent_media_index": "2", "media_index": "9",
                     "added_at": str(since_ts - 1)},
                ]}
            raise AssertionError(name)

        with patch.object(media.tautulli, "command", command), \
             patch.object(media.tautulli, "configured", lambda: True), \
             patch.object(media, "RADARR_URL", ""), \
             patch.object(media, "RADARR_API_KEY", ""), \
             patch.object(media, "SONARR_URL", ""), \
             patch.object(media, "SONARR_API_KEY", ""), \
             patch.object(media, "SEERR_SETTINGS_FILE", ""), \
             patch.object(media.httpx, "AsyncClient", _Client):
            events = asyncio.run(
                media.fetch_recent_media(now - timedelta(days=7)))

        self.assertEqual([event["subject"] for event in events], [
            "Scrubs (2026) S02E10 — My Wonderful Life",
            "It (2017)",
        ])
        self.assertEqual(events[0]["lookup_title"], "Scrubs (2026)")
        self.assertEqual(events[0]["media"], {"mediaType": "episode"})
        self.assertEqual(events[0]["rating_key"], "26721")
        self.assertEqual(events[0]["series_rating_key"], "18528")
        self.assertEqual(events[1]["lookup_title"], "It")
        self.assertEqual(events[1]["media"], {"mediaType": "movie"})
        self.assertEqual(events[1]["rating_key"], "26722")
        self.assertEqual(events[1]["series_rating_key"], "")
        for event in events:
            self.assertEqual(event["machine_id"], "machine-1")
            self.assertEqual(event["notification_type"], "MEDIA_AVAILABLE")
            datetime.fromisoformat(event["received_at"])
        self.assertEqual(media.library_addition_titles(events), [
            "Scrubs (2026) S02E10 — My Wonderful Life",
            "It (2017)",
        ])

    def test_tautulli_disconnected_plex_falls_back_to_seerr_events(self):
        now = datetime.now(timezone.utc)
        stored = [{
            "received_at": (now - timedelta(hours=1)).isoformat(),
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Series Request Now Available",
            "subject": "Dig (2026)",
        }]

        async def command(client, name, **params):
            if name == "server_status":
                return {"connected": False}
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "media_events.json")
            with open(path, "w") as f:
                json.dump(stored, f)
            with patch.object(media.tautulli, "command", command), \
                 patch.object(media.tautulli, "configured", lambda: True), \
                 patch.object(media, "MEDIA_EVENTS_FILE", path), \
                 patch.object(media.httpx, "AsyncClient", _Client):
                events = asyncio.run(media._fetch_recent_tautulli_media(
                    now - timedelta(days=7)))

        self.assertEqual([event["subject"] for event in events], ["Dig (2026)"])

    def test_tautulli_connected_with_empty_library_returns_no_events(self):
        now = datetime.now(timezone.utc)
        stored = [{
            "received_at": (now - timedelta(hours=1)).isoformat(),
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Series Request Now Available",
            "subject": "Dig (2026)",
        }]

        async def command(client, name, **params):
            if name == "server_status":
                return {"connected": True}
            if name == "get_server_info":
                return {"pms_identifier": "machine-1"}
            if name == "get_recently_added":
                return {"recently_added": []}
            raise AssertionError(name)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "media_events.json")
            with open(path, "w") as f:
                json.dump(stored, f)
            with patch.object(media.tautulli, "command", command), \
                 patch.object(media.tautulli, "configured", lambda: True), \
                 patch.object(media, "MEDIA_EVENTS_FILE", path), \
                 patch.object(media.httpx, "AsyncClient", _Client):
                events = asyncio.run(media._fetch_recent_tautulli_media(
                    now - timedelta(days=7)))

        self.assertEqual(events, [])

    def test_tautulli_direct_episode_row_is_kept_once(self):
        now = datetime.now(timezone.utc)
        now_ts = int(now.timestamp())
        since_ts = int((now - timedelta(days=7)).timestamp())
        direct = {
            "media_type": "episode", "rating_key": "26721",
            "title": "My Wonderful Life", "grandparent_title": "Scrubs (2026)",
            "grandparent_rating_key": "18528", "parent_media_index": "2",
            "media_index": "10", "added_at": str(now_ts),
        }
        duplicate = dict(direct)
        too_old = {
            "media_type": "episode", "rating_key": "26720",
            "title": "Too Old", "grandparent_title": "Scrubs (2026)",
            "grandparent_rating_key": "18528", "parent_media_index": "2",
            "media_index": "9", "added_at": str(since_ts - 1),
        }
        direct_too_old = {
            "media_type": "episode", "rating_key": "26719",
            "title": "Too Old Direct", "grandparent_title": "Scrubs (2026)",
            "grandparent_rating_key": "18528", "parent_media_index": "2",
            "media_index": "8", "added_at": str(since_ts - 1),
        }
        calls = []

        async def command(client, name, **params):
            calls.append((name, dict(params)))
            if name == "server_status":
                return {"connected": True}
            if name == "get_server_info":
                return {"pms_identifier": "machine-1"}
            if name == "get_recently_added":
                if params["media_type"] == "movie":
                    return {"recently_added": []}
                return {"recently_added": [
                    direct,
                    direct_too_old,
                    {"media_type": "season", "rating_key": "scrubs-s2",
                     "title": "Season 2", "added_at": str(now_ts)},
                ]}
            if name == "get_children_metadata":
                return {"children_list": [duplicate, too_old]}
            raise AssertionError(name)

        with patch.object(media.tautulli, "command", command), \
             patch.object(media.tautulli, "configured", lambda: True), \
             patch.object(media, "MEDIA_EVENTS_FILE", ""), \
             patch.object(media.httpx, "AsyncClient", _Client):
            events = asyncio.run(media._fetch_recent_tautulli_media(
                now - timedelta(days=7)))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["subject"],
                         "Scrubs (2026) S02E10 — My Wonderful Life")
        self.assertEqual(events[0]["rating_key"], "26721")
        self.assertEqual(events[0]["series_rating_key"], "18528")
        self.assertNotIn("26719", [event["rating_key"] for event in events])
        self.assertFalse(any(
            name == "get_children_metadata"
            and params.get("rating_key") == "26721"
            for name, params in calls))

    def _resolve(self, events, library, links_file, web="https://plex.example.test/web"):
        with patch.object(media.tautulli, "command", library.command), \
             patch.object(media.tautulli, "configured", lambda: True), \
             patch.object(media, "PLEX_WEB_URL", web), \
             patch.object(media, "MEDIA_LINKS_FILE", links_file), \
             patch.object(media.httpx, "AsyncClient", _Client):
            return asyncio.run(media.resolve_plex_links(events))

    def _scrubs_library(self):
        return _PlexLibrary(
            shows=[
                {"title": "Scrubs", "year": "2001", "rating_key": "18337"},
                {"title": "Scrubs (2026)", "year": "2026", "rating_key": "18528"},
            ],
            seasons={
                "18337": [{"media_type": "season", "title": "Season 2",
                           "media_index": "2", "rating_key": "18338"}],
                "18528": [{"media_type": "season", "title": "Season 2",
                           "media_index": "2", "rating_key": "18530"}],
            },
            episodes={
                "18338": [{"media_type": "episode", "title": "My Wonderful Life",
                           "media_index": "10", "rating_key": "18373"}],
                "18530": [{"media_type": "episode", "title": "My Wonderful Life",
                           "media_index": "10", "rating_key": "26721"}],
            },
        )

    def test_plex_link_resolution_matches_year_suffixed_series(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], self._scrubs_library(), path)
            with open(path) as f:
                cache = json.load(f)

        self.assertEqual(links[event["subject"]], (
            "https://plex.example.test/web/index.html#!/server/machine-1"
            "/details?key=%2Flibrary%2Fmetadata%2F26721"))
        entry = cache[event["subject"].casefold()]
        self.assertEqual(entry["source"], "plex")
        self.assertEqual(entry["rating_key"], "26721")
        self.assertEqual(entry["series_rating_key"], "18528")
        self.assertEqual(entry["machine_id"], "machine-1")
        self.assertEqual(entry["media_type"], "episode")

    def test_plex_link_resolution_keeps_unsuffixed_series_separate(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs S02E10 — My Monster",
            "lookup_title": "Scrubs",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            links = self._resolve([event], self._scrubs_library(),
                                  os.path.join(tmp, "links.json"))

        self.assertIn("%2Flibrary%2Fmetadata%2F18373", links[event["subject"]])

    def test_plex_link_resolution_strips_year_when_plex_omits_it(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "The Paper (2025) S01E01 — Pilot",
            "lookup_title": "The Paper (2025)",
            "media": {"mediaType": "episode"},
        }
        seasons = {"200": [{"media_type": "season", "media_index": "1",
                            "rating_key": "201"}]}
        episodes = {"201": [{"media_type": "episode", "media_index": "1",
                             "rating_key": "202"}]}
        matching = _PlexLibrary(
            shows=[{"title": "The Paper", "year": "2025", "rating_key": "200"}],
            seasons=seasons, episodes=episodes)
        other_year = _PlexLibrary(
            shows=[{"title": "The Paper", "year": "1994", "rating_key": "300"}],
            seasons={"300": [{"media_type": "season", "media_index": "1",
                              "rating_key": "301"}]},
            episodes={"301": [{"media_type": "episode", "media_index": "1",
                               "rating_key": "302"}]})
        with tempfile.TemporaryDirectory() as tmp:
            links = self._resolve([event], matching, os.path.join(tmp, "a.json"))
        with tempfile.TemporaryDirectory() as tmp:
            skipped = self._resolve([event], other_year,
                                    os.path.join(tmp, "b.json"))

        self.assertIn("202", links[event["subject"]])
        self.assertEqual(skipped, {})

    def test_plex_link_resolution_matches_movie_title_and_year(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "It (2017)",
            "lookup_title": "It",
            "media": {"mediaType": "movie"},
        }
        library = _PlexLibrary(movies=[
            {"title": "It's a Wonderful Life", "year": "1946",
             "rating_key": "301"},
            {"title": "It", "year": "2017", "rating_key": "300"},
        ])
        with tempfile.TemporaryDirectory() as tmp:
            links = self._resolve([event], library, os.path.join(tmp, "links.json"))

        self.assertIn("%2Flibrary%2Fmetadata%2F300", links[event["subject"]])

    def test_plex_link_resolution_uses_subject_year_for_movies(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "It (2017)",
            "lookup_title": "It",
            "media": {"mediaType": "movie"},
        }
        library = _PlexLibrary(movies=[
            {"title": "It", "year": "1990", "rating_key": "302"},
            {"title": "It", "year": "2017", "rating_key": "300"},
        ])
        with tempfile.TemporaryDirectory() as tmp:
            links = self._resolve([event], library, os.path.join(tmp, "links.json"))

        self.assertIn("%2Flibrary%2Fmetadata%2F300", links[event["subject"]])

    def test_plex_link_resolution_links_series_event_to_show(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Series Request Now Available",
            "subject": "Dig (2026)",
            "message": "Requested by a viewer",
            "media": {"tmdbId": "1", "tvdbId": "2"},
        }
        library = _PlexLibrary(
            shows=[{"title": "Dig", "year": "2026", "rating_key": "18528"}],
            movies=[{"title": "Dig", "year": "2026", "rating_key": "26722"}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn("%2Flibrary%2Fmetadata%2F18528",
                      links[event["subject"]])
        entry = cache[event["subject"].casefold()]
        self.assertEqual(entry["rating_key"], "18528")
        self.assertEqual(entry["series_rating_key"], "")
        self.assertEqual(entry["media_type"], "show")

    def test_plex_link_resolution_links_movie_event_to_movie(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Movie Request Now Available",
            "subject": "Dig (2026)",
            "media": {"tmdbId": "1"},
        }
        library = _PlexLibrary(
            shows=[{"title": "Dig", "year": "2026", "rating_key": "18528"}],
            movies=[{"title": "Dig", "year": "2026", "rating_key": "26722"}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn("%2Flibrary%2Fmetadata%2F26722",
                      links[event["subject"]])
        entry = cache[event["subject"].casefold()]
        self.assertEqual(entry["rating_key"], "26722")
        self.assertEqual(entry["series_rating_key"], "")
        self.assertEqual(entry["media_type"], "movie")

    def test_plex_link_resolution_unknown_kind_with_both_is_ambiguous(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Media Request Now Available",
            "subject": "Dig (2026)",
        }
        library = _PlexLibrary(
            shows=[{"title": "Dig", "year": "2026", "rating_key": "18528"}],
            movies=[{"title": "Dig", "year": "2026", "rating_key": "26722"}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], library, path)
            cache = {}
            if os.path.exists(path):
                with open(path) as f:
                    cache = json.load(f)

        self.assertEqual(links, {})
        self.assertNotIn(event["subject"].casefold(), cache)

    def test_plex_link_resolution_unknown_kind_with_only_show_links_show(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Media Request Now Available",
            "subject": "Dig (2026)",
        }
        library = _PlexLibrary(
            shows=[{"title": "Dig", "year": "2026", "rating_key": "18528"}],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn("%2Flibrary%2Fmetadata%2F18528",
                      links[event["subject"]])
        self.assertEqual(cache[event["subject"].casefold()]["media_type"],
                         "show")

    def test_plex_link_resolution_skips_reboot_without_source_year(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs S02E10 — My Monster",
            "lookup_title": "Scrubs",
            "media": {"mediaType": "episode"},
        }
        library = _PlexLibrary(
            shows=[{"title": "Scrubs (2026)", "year": "2026",
                    "rating_key": "18528"}],
            seasons={"18528": [{"media_type": "season", "media_index": "2",
                                "rating_key": "18530"}]},
            episodes={"18530": [{"media_type": "episode",
                                 "media_index": "10",
                                 "rating_key": "26721"}]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], library, path)
            cache = {}
            if os.path.exists(path):
                with open(path) as f:
                    cache = json.load(f)

        self.assertEqual(links, {})
        self.assertNotIn(event["subject"].casefold(), cache)
        self.assertEqual(media._pick_plex_show(
            [{"title": "Scrubs (2026)", "year": "2026",
              "rating_key": "18528"}],
            "Scrubs (2026)", "Scrubs", 2026)["rating_key"], "18528")
        self.assertEqual(media._pick_plex_show(
            [{"title": "Scrubs", "year": "2026", "rating_key": "18337"}],
            "Scrubs (2026)", "Scrubs", 2026)["rating_key"], "18337")

    def test_plex_link_resolution_continues_after_one_title_error(self):
        first = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        second = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Movie Download Imported",
            "subject": "It (2017)",
            "lookup_title": "It",
            "media": {"mediaType": "movie"},
        }
        third = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Movie Download Imported",
            "subject": "The Paper (2025)",
            "lookup_title": "The Paper",
            "media": {"mediaType": "movie"},
        }
        library = _PlexLibrary(
            shows=[{"title": "Scrubs (2026)", "year": "2026",
                    "rating_key": "18528"}],
            seasons={"18528": [{"media_type": "season", "media_index": "2",
                                "rating_key": "18530"}]},
            episodes={"18530": [{"media_type": "episode",
                                 "media_index": "10",
                                 "rating_key": "26721"}]},
            movies=[{"title": "It", "year": "2017", "rating_key": "300"},
                    {"title": "The Paper", "year": "2025",
                     "rating_key": "400"}],
            fail_query="It",
            fail_error=media.tautulli.TautulliError,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([first, second, third], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn(first["subject"], links)
        self.assertNotIn(second["subject"], links)
        self.assertIn(third["subject"], links)
        self.assertEqual(cache[first["subject"].casefold()]["rating_key"],
                         "26721")
        self.assertEqual(cache[third["subject"].casefold()]["rating_key"],
                         "400")

    def test_plex_link_resolution_stops_on_transport_error(self):
        first = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        second = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Movie Download Imported",
            "subject": "It (2017)",
            "lookup_title": "It",
            "media": {"mediaType": "movie"},
        }
        third = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Movie Download Imported",
            "subject": "The Paper (2025)",
            "lookup_title": "The Paper",
            "media": {"mediaType": "movie"},
        }
        library = _PlexLibrary(
            shows=[{"title": "Scrubs (2026)", "year": "2026",
                    "rating_key": "18528"}],
            seasons={"18528": [{"media_type": "season", "media_index": "2",
                                "rating_key": "18530"}]},
            episodes={"18530": [{"media_type": "episode",
                                 "media_index": "10",
                                 "rating_key": "26721"}]},
            movies=[{"title": "It", "year": "2017", "rating_key": "300"},
                    {"title": "The Paper", "year": "2025",
                     "rating_key": "400"}],
            fail_query="It",
            fail_error=media.httpx.ConnectError,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([first, second, third], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn(first["subject"], links)
        self.assertNotIn(third["subject"], links)
        self.assertEqual(cache[first["subject"].casefold()]["rating_key"],
                         "26721")
        self.assertNotIn(third["subject"].casefold(), cache)
        queries = [
            params.get("query") for name, params in library.calls
            if name == "search"
        ]
        self.assertNotIn("The Paper", queries)

    def test_plex_link_resolution_fetches_each_season_once(self):
        subjects = [
            "Scrubs (2026) S02E10 — My Wonderful Life",
            "Scrubs (2026) S02E11 — My Nightingale",
            "Scrubs (2026) S02E12 — My New Old Friend",
        ]
        events = [{
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": subject,
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        } for subject in subjects]
        library = _PlexLibrary(
            shows=[{"title": "Scrubs (2026)", "year": "2026",
                    "rating_key": "18528"}],
            seasons={"18528": [{"media_type": "season", "media_index": "2",
                                "rating_key": "18530"}]},
            episodes={"18530": [
                {"media_type": "episode", "media_index": "10",
                 "rating_key": "26721"},
                {"media_type": "episode", "media_index": "11",
                 "rating_key": "26723"},
                {"media_type": "episode", "media_index": "12",
                 "rating_key": "26724"},
            ]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            links = self._resolve(events, library, os.path.join(tmp, "links.json"))

        names = [name for name, _ in library.calls]
        self.assertEqual(names.count("search"), 1)
        self.assertEqual(names.count("get_children_metadata"), 2)
        self.assertEqual(len(links), 3)

    def test_plex_link_resolution_saves_progress_on_failure(self):
        first = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        second = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "It (2017)",
            "lookup_title": "It",
            "media": {"mediaType": "movie"},
        }
        library = self._scrubs_library()
        library.fail_query = "It"
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([first, second], library, path)
            with open(path) as f:
                cache = json.load(f)

        self.assertIn(first["subject"], links)
        self.assertNotIn(second["subject"], links)
        self.assertEqual(cache[first["subject"].casefold()]["rating_key"], "26721")

    def test_plex_link_resolution_leaves_unmatched_title_uncached(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Unknown Show (2020) S01E01 — Pilot",
            "lookup_title": "Unknown Show (2020)",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            links = self._resolve([event], _PlexLibrary(), path)
            cache = {}
            if os.path.exists(path):
                with open(path) as f:
                    cache = json.load(f)

        self.assertEqual(links, {})
        self.assertNotIn(event["subject"].casefold(), cache)

    def test_plex_link_resolution_ignores_jellyfin_cache_entries(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Movie",
            "lookup_title": "Movie",
            "media": {"mediaType": "movie"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            with open(path, "w") as f:
                json.dump({"movie": {"item_id": "old", "server_id": "srv"}}, f)
            links = self._resolve([event], _PlexLibrary(), path)

        self.assertEqual(links, {})

    def test_plex_link_resolution_uses_cache_when_tautulli_unconfigured(self):
        event = {
            "notification_type": "MEDIA_AVAILABLE",
            "event": "Plex Library Item Added",
            "subject": "Movie",
            "lookup_title": "Movie",
            "media": {"mediaType": "movie"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "links.json")
            with open(path, "w") as f:
                json.dump({
                    "movie": {"source": "plex", "rating_key": "26722",
                              "series_rating_key": "", "machine_id": "m1",
                              "media_type": "movie"},
                }, f)
            with patch.object(media.tautulli, "configured", lambda: False), \
                 patch.object(media, "PLEX_WEB_URL", "https://plex.example.test/web"), \
                 patch.object(media, "MEDIA_LINKS_FILE", path):
                links = asyncio.run(media.resolve_plex_links([event]))

        self.assertEqual(links[event["subject"]], (
            "https://plex.example.test/web/index.html#!/server/m1"
            "/details?key=%2Flibrary%2Fmetadata%2F26722"))

    def test_arr_history_excludes_upgrades_and_deduplicates_redownloads(self):
        now = datetime.now(timezone.utc)
        initial = (now - timedelta(days=2)).isoformat()
        redownload = (now - timedelta(days=1)).isoformat()
        upgrade = now.isoformat()

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"records": [
                    {"eventType": "downloadFolderImported", "date": upgrade,
                     "movieId": 1, "movie": {"title": "Backrooms", "year": 2026}},
                    {"eventType": "movieFileDeleted", "date": upgrade,
                     "movieId": 1, "data": {"reason": "Upgrade"}},
                    {"eventType": "downloadFolderImported", "date": redownload,
                     "movieId": 1, "movie": {"title": "Backrooms", "year": 2026}},
                    {"eventType": "downloadFolderImported", "date": initial,
                     "movieId": 1, "movie": {"title": "Backrooms", "year": 2026}},
                ]}

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, *args, **kwargs):
                return Response()

        with patch.object(media.httpx, "AsyncClient", Client):
            events = asyncio.run(media._fetch_arr_history(
                "http://radarr", "key", now - timedelta(days=7), "movie",
            ))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["subject"], "Backrooms (2026)")
        self.assertEqual(events[0]["received_at"], initial)

    def _arr_history_events(self, records, since, kind="episode"):
        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"records": records}

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, *args, **kwargs):
                return Response()

        with patch.object(media.httpx, "AsyncClient", Client):
            return asyncio.run(media._fetch_arr_history(
                "http://arr.example.test", "key", since, kind,
            ))

    def test_arr_history_excludes_upgrade_when_delete_and_import_dates_differ(self):
        now = datetime(2026, 12, 16, 16, 5, 4, tzinfo=timezone.utc)
        records = [
            {"eventType": "downloadFolderImported", "date": now.isoformat(),
             "episodeId": 6541, "series": {"title": "Star Trek: Deep Space Nine"},
             "episode": {"seasonNumber": 4, "episodeNumber": 2,
                         "title": "The Way of the Warrior (2)"}},
            {"eventType": "episodeFileDeleted",
             "date": (now - timedelta(seconds=1)).isoformat(),
             "episodeId": 6541, "data": {"reason": "Upgrade"}},
            {"eventType": "downloadFolderImported", "date": now.isoformat(),
             "episodeId": 6540, "series": {"title": "Star Trek: Deep Space Nine"},
             "episode": {"seasonNumber": 4, "episodeNumber": 1,
                         "title": "The Way of the Warrior (1)"}},
            {"eventType": "episodeFileDeleted",
             "date": (now - timedelta(seconds=1)).isoformat(),
             "episodeId": 6540, "data": {"reason": "Upgrade"}},
        ]
        events = self._arr_history_events(records, since=now - timedelta(hours=1))
        self.assertEqual(events, [])

    def test_arr_history_excludes_manual_redownload_replacement(self):
        now = datetime(2026, 12, 15, 1, 48, tzinfo=timezone.utc)
        records = [
            {"eventType": "downloadFolderImported", "date": now.isoformat(),
             "movieId": 1122, "movie": {"title": "Home Alone 2", "year": 1992}},
            {"eventType": "movieFileDeleted",
             "date": (now - timedelta(seconds=6)).isoformat(),
             "movieId": 1122, "data": {"reason": "Manual"}},
        ]
        events = self._arr_history_events(
            records, since=now - timedelta(hours=1), kind="movie")
        self.assertEqual(events, [])

    def test_arr_history_keeps_initial_import_before_same_window_upgrade(self):
        now = datetime(2026, 12, 15, 10, 24, 2, tzinfo=timezone.utc)
        initial = now - timedelta(minutes=16)
        records = [
            {"eventType": "downloadFolderImported", "date": now.isoformat(),
             "episodeId": 27939, "series": {"title": "The Fall and Rise of Reggie Dinkins"},
             "episode": {"seasonNumber": 2, "episodeNumber": 6,
                         "title": "Reggie Finally Kills Dracula"}},
            {"eventType": "episodeFileDeleted",
             "date": (now - timedelta(seconds=1)).isoformat(),
             "episodeId": 27939, "data": {"reason": "Upgrade"}},
            {"eventType": "downloadFolderImported", "date": initial.isoformat(),
             "episodeId": 27939, "series": {"title": "The Fall and Rise of Reggie Dinkins"},
             "episode": {"seasonNumber": 2, "episodeNumber": 6,
                         "title": "Reggie Finally Kills Dracula"}},
        ]
        events = self._arr_history_events(records, since=now - timedelta(hours=1))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["received_at"], initial.isoformat())

    def test_arr_history_excludes_import_replacing_pre_window_delete(self):
        since = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)
        records = [
            {"eventType": "downloadFolderImported",
             "date": (since + timedelta(seconds=1)).isoformat(),
             "episodeId": 101, "series": {"title": "Show"},
             "episode": {"seasonNumber": 1, "episodeNumber": 1, "title": "Pilot"}},
            {"eventType": "episodeFileDeleted",
             "date": (since - timedelta(seconds=1)).isoformat(),
             "episodeId": 101, "data": {"reason": "Upgrade"}},
        ]
        events = self._arr_history_events(records, since=since)
        self.assertEqual(events, [])

    def test_webhook_persists_normalized_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "media_events.json")
            with patch.object(web, "MEDIA_EVENTS_FILE", path), patch.object(
                webhooks, "webhook_authorization", return_value="Bearer test-webhook-secret"
            ):
                response = TestClient(web.app).post("/api/events/seerr", headers={
                    "Authorization": "Bearer test-webhook-secret"
                }, json={
                    "notification_type": "MEDIA_AVAILABLE",
                    "event": "Movie Request Now Available",
                    "subject": "Example Movie (2026)",
                    "message": "Requested by a viewer",
                    "movie": {"tmdbId": "123"},
                })
            self.assertEqual(response.status_code, 202)
            with open(path) as f:
                events = json.load(f)
            self.assertEqual(events[0]["event"], "Movie Request Now Available")
            self.assertEqual(events[0]["notification_type"], "MEDIA_AVAILABLE")
            self.assertEqual(events[0]["subject"], "Example Movie (2026)")

    def test_webhook_rejects_empty_payload(self):
        with patch.object(webhooks, "webhook_authorization", return_value="Bearer test-webhook-secret"):
            response = TestClient(web.app).post("/api/events/seerr", json={}, headers={
                "Authorization": "Bearer test-webhook-secret"
            })
        self.assertEqual(response.status_code, 400)

    def test_load_media_events_filters_by_window(self):
        now = datetime.now(timezone.utc)
        events = [
            {"received_at": (now - timedelta(hours=1)).isoformat(), "event": "recent"},
            {"received_at": (now - timedelta(days=2)).isoformat(), "event": "old"},
            {"received_at": "invalid", "event": "broken"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "media_events.json")
            with open(path, "w") as f:
                json.dump(events, f)
            with patch.object(media, "MEDIA_EVENTS_FILE", path):
                result = media.load_media_events(now - timedelta(hours=12))
        self.assertEqual([event["event"] for event in result], ["recent"])

    def test_library_additions_are_one_deduplicated_story(self):
        events = [
            {"notification_type": "MEDIA_AVAILABLE", "event": "Movie Request Now Available",
             "subject": "Example Movie (2026)"},
            {"event": "Series Request Now Available", "subject": "Example Series (2025)"},
            {"event": "Movie Request Now Available", "subject": "example movie (2026)"},
            {"event": "Movie Request Automatically Approved", "subject": "Pending Movie (2026)"},
        ]
        article = media.build_library_additions_article(events)
        self.assertEqual(article["headline"], "2 New Library Additions")
        self.assertEqual(article["section"], "Arts & Entertainment")
        self.assertIn("Example Movie (2026)", article["blurb"])
        self.assertIn("Example Series (2025)", article["blurb"])
        self.assertNotIn("Pending Movie", article["blurb"])

    def test_bulletin_groups_multiple_episodes_but_keeps_full_count(self):
        events = [
            {"event": "Episode Download Imported", "subject": "Shōgun S01E01 — Anjin",
             "lookup_title": "Shōgun", "media": {"mediaType": "episode"}},
            {"event": "Episode Download Imported", "subject": "Shōgun S01E02 — Servants",
             "lookup_title": "Shōgun", "media": {"mediaType": "episode"}},
            {"event": "Movie Download Imported", "subject": "Example Movie (2026)",
             "lookup_title": "Example Movie", "media": {"mediaType": "movie"}},
        ]

        article = media.build_library_additions_article(events)

        self.assertEqual(article["headline"], "3 New Library Additions")
        self.assertIn("2 new episodes of Shōgun", article["blurb"])
        self.assertIn("Example Movie (2026)", article["blurb"])
        self.assertNotIn("Shōgun S01E01", article["blurb"])

    def test_library_card_is_first_in_arts_and_entertainment(self):
        articles = [
            {"headline": "City", "blurb": "Status", "section": "City Hall"},
            {"headline": "Review", "blurb": "A review", "section": "Arts & Entertainment"},
            {"headline": "Feature", "blurb": "A feature", "section": "Arts & Entertainment"},
        ]
        events = [{
            "notification_type": "MEDIA_AVAILABLE",
            "subject": "Example Movie (2026)",
        }]

        merged = media.merge_library_additions(articles, events)

        arts = [a for a in merged if a["section"] == "Arts & Entertainment"]
        self.assertEqual(arts[0]["source"], "seerr-library-additions")
        self.assertEqual(arts[1]["headline"], "Review")

    def test_media_refresh_persists_events_and_links(self):
        now = datetime.now(timezone.utc)
        events = [{"notification_type": "MEDIA_AVAILABLE", "subject": "Movie"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "recent_media.json")
            with patch.object(media, "RECENT_MEDIA_FILE", path), \
                 patch.object(media, "fetch_recent_media", return_value=events) as fetch, \
                 patch.object(media, "resolve_plex_links",
                              return_value={"Movie": "https://jellyfin/item"}):
                asyncio.run(media.refresh_recent_media())
            with open(path) as f:
                snapshot = json.load(f)

        self.assertEqual(snapshot["media_events"], events)
        self.assertEqual(snapshot["media_links"]["Movie"], "https://jellyfin/item")
        self.assertGreaterEqual(fetch.call_args.args[0], now - timedelta(days=7))

    def test_media_worker_waits_until_next_hour(self):
        now = datetime(2026, 8, 24, 14, 37, 20, tzinfo=timezone.utc)
        self.assertEqual(media.seconds_until_next_hour(now), 1360)


if __name__ == "__main__":
    unittest.main()
