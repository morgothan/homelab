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


class MediaEventTests(unittest.TestCase):
    def test_jellyfin_episode_link_uses_full_episode_identity(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        class Client:
            search_params = None

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                if url.endswith("/System/Info"):
                    return Response({"Id": "server-1"})
                Client.search_params = kwargs["params"]
                return Response({"Items": [
                    {"Id": "special", "Type": "Episode", "Name": "NOVA",
                     "SeriesName": "NOVA", "ParentIndexNumber": 0,
                     "IndexNumber": 15},
                    {"Id": "episode-1", "Type": "Episode",
                     "Name": "Athens: Birth of Democracy", "SeriesName": "NOVA",
                     "ParentIndexNumber": 53, "IndexNumber": 8},
                ]})

        event = {
            "event": "Episode Download Imported",
            "subject": "NOVA S53E08 — Athens: Birth of Democracy",
            "lookup_title": "NOVA",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(media, "MEDIA_LINKS_FILE", os.path.join(tmp, "links.json")), \
             patch.object(media, "JELLYFIN_URL", "http://jellyfin"), \
             patch.object(media, "JELLYFIN_KEY", "key"), \
             patch.object(media, "JELLYFIN_WEB_URL", "https://watch.example"), \
             patch.object(media.httpx, "AsyncClient", Client):
            links = asyncio.run(media.resolve_jellyfin_links([event]))

        self.assertEqual(Client.search_params["SearchTerm"], "Athens: Birth of Democracy")
        self.assertIn("id=episode-1", links[event["subject"]])

    def test_jellyfin_episode_link_matches_series_year_suffix(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                if url.endswith("/System/Info"):
                    return Response({"Id": "server-1"})
                term = kwargs.get("params", {}).get("SearchTerm", "")
                if term == "My Wonderful Life":
                    return Response({"Items": [
                        {"Id": "old-scrubs", "Type": "Episode", "Name": "My Wonderful Life",
                         "SeriesName": "Scrubs", "ProductionYear": 2001,
                         "ParentIndexNumber": 2, "IndexNumber": 10},
                        {"Id": "new-scrubs", "Type": "Episode", "Name": "My Wonderful Life",
                         "SeriesName": "Scrubs", "ProductionYear": 2026,
                         "ParentIndexNumber": 2, "IndexNumber": 10},
                    ]})
                return Response({"Items": []})

        event = {
            "event": "Episode Download Imported",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(media, "MEDIA_LINKS_FILE", os.path.join(tmp, "links.json")), \
             patch.object(media, "JELLYFIN_URL", "http://jellyfin"), \
             patch.object(media, "JELLYFIN_KEY", "key"), \
             patch.object(media, "JELLYFIN_WEB_URL", "https://watch.example"), \
             patch.object(media.httpx, "AsyncClient", Client):
            links = asyncio.run(media.resolve_jellyfin_links([event]))

        self.assertEqual(links[event["subject"]],
                         "https://watch.example/web/#/details?id=new-scrubs"
                         "&serverId=server-1")

    def test_jellyfin_episode_link_finds_series_by_stripped_year(self):
        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        class Client:
            search_terms = []

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                if url.endswith("/System/Info"):
                    return Response({"Id": "server-1"})
                if url.endswith("/Episodes"):
                    return Response({"Items": [
                        {"Id": "new-episode", "Type": "Episode",
                         "Name": "My Wonderful Life", "SeriesName": "Scrubs",
                         "ProductionYear": 2026, "ParentIndexNumber": 2,
                         "IndexNumber": 10},
                    ]})
                term = kwargs.get("params", {}).get("SearchTerm", "")
                Client.search_terms.append(term)
                if term == "Scrubs":
                    return Response({"Items": [
                        {"Id": "old-series", "Type": "Series", "Name": "Scrubs",
                         "ProductionYear": 2001},
                        {"Id": "new-series", "Type": "Series", "Name": "Scrubs",
                         "ProductionYear": 2026},
                    ]})
                return Response({"Items": []})

        event = {
            "event": "Episode Download Imported",
            "subject": "Scrubs (2026) S02E10 — My Wonderful Life",
            "lookup_title": "Scrubs (2026)",
            "media": {"mediaType": "episode"},
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(media, "MEDIA_LINKS_FILE", os.path.join(tmp, "links.json")), \
             patch.object(media, "JELLYFIN_URL", "http://jellyfin"), \
             patch.object(media, "JELLYFIN_KEY", "key"), \
             patch.object(media, "JELLYFIN_WEB_URL", "https://watch.example"), \
             patch.object(media.httpx, "AsyncClient", Client):
            links = asyncio.run(media.resolve_jellyfin_links([event]))

        self.assertIn("Scrubs", Client.search_terms)
        self.assertNotIn("Scrubs (2026)", Client.search_terms)
        self.assertEqual(links[event["subject"]],
                         "https://watch.example/web/#/details?id=new-episode"
                         "&serverId=server-1")

    def test_jellyfin_recent_items_include_movies_and_episodes(self):
        now = datetime.now(timezone.utc)

        class Response:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def get(self, url, **kwargs):
                if url.endswith("/System/Info"):
                    return Response({"Id": "server-1"})
                return Response({"Items": [
                    {"Id": "movie-1", "Type": "Movie", "Name": "Backrooms",
                     "ProductionYear": 2026, "DateCreated": now.isoformat()},
                    {"Id": "episode-1", "Type": "Episode", "Name": "Gray Goo",
                     "SeriesName": "Silo", "ParentIndexNumber": 3, "IndexNumber": 8,
                     "DateCreated": (now - timedelta(days=1)).isoformat()},
                    {"Id": "old", "Type": "Movie", "Name": "Old Movie",
                     "DateCreated": (now - timedelta(days=8)).isoformat()},
                ]})

        with patch.object(media, "JELLYFIN_URL", "http://jellyfin"), \
             patch.object(media, "JELLYFIN_KEY", "key"), \
             patch.object(media, "RADARR_URL", ""), \
             patch.object(media, "RADARR_API_KEY", ""), \
             patch.object(media, "SONARR_URL", ""), \
             patch.object(media, "SONARR_API_KEY", ""), \
             patch.object(media, "SEERR_SETTINGS_FILE", ""), \
             patch.object(media.httpx, "AsyncClient", Client):
            events = asyncio.run(media.fetch_recent_media(now - timedelta(days=7)))

        self.assertEqual(
            [event["subject"] for event in events],
            ["Backrooms (2026)", "Silo S03E08 — Gray Goo"],
        )
        self.assertEqual(events[0]["item_id"], "movie-1")
        self.assertEqual(events[0]["server_id"], "server-1")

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
                 patch.object(media, "resolve_jellyfin_links",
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
