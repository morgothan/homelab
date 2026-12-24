"""News reader API: feed, archive, search, and meta endpoints."""

import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import article_snapshots
import investigations
import reader_api
import storage
from articles import SECTION_ORDER


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _article(headline, section="Weather", blurb=""):
    return {"headline": headline, "blurb": blurb, "section": section}


def _edition(date_str, headlines, built_at=None):
    articles = [_article(headline) for headline in headlines]
    lead = articles[0] if articles else None
    sections = [{"name": "Weather", "articles": articles[1:]}] if len(articles) > 1 else []
    return {
        "date": date_str,
        "built_at": built_at or f"{date_str}T12:00:00+00:00",
        "generation_status": "ok",
        "lead": lead,
        "sections": sections,
        "investigations": [],
    }


def _feed(editions):
    return {"generated_at": "2026-11-27T12:00:00+00:00", "editions": editions}


def _today(date_str, headline, built_at=None, issues=None):
    return {
        "built_at": built_at or f"{date_str}T12:00:00+00:00",
        "generation_status": "ok",
        "newspaper": [_article(headline)],
        "loki_issues": issues or [],
        "investigations": [],
    }


def _dates_span(start, count):
    first = date.fromisoformat(start)
    return [(first + timedelta(days=offset)).isoformat() for offset in range(count)]


def _app():
    app = FastAPI()
    app.include_router(reader_api.router)
    return app


class ReaderApiTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.feed_path = os.path.join(self.root, "reader_feed.json")
        self.today_path = os.path.join(self.root, "today.json")
        self.rolling_path = os.path.join(self.root, "rolling.json")
        self.archive_dir = os.path.join(self.root, "archive")
        os.makedirs(self.archive_dir)
        self.index_path = os.path.join(self.archive_dir, "index.json")
        self.search_path = os.path.join(self.root, "search_index.db")
        self.snapshots_path = os.path.join(self.root, "article_snapshots.json")
        for module, attribute, value in (
            (article_snapshots, "ARTICLE_SNAPSHOTS_FILE", self.snapshots_path),
            (reader_api, "READER_FEED_FILE", self.feed_path),
            (reader_api, "TODAY_FILE", self.today_path),
            (reader_api, "ROLLING_FILE", self.rolling_path),
            (reader_api, "ARCHIVE_DIR", self.archive_dir),
            (reader_api, "ARCHIVE_INDEX", self.index_path),
            (reader_api, "SEARCH_INDEX_FILE", self.search_path),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        cache_patcher = patch.object(reader_api, "_feed_cache", None)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)
        self.client = TestClient(_app())

    def _write_feed(self, editions):
        _write_json(self.feed_path, _feed(editions))

    def _write_day(self, date_str, newspaper):
        _write_json(os.path.join(self.archive_dir, f"{date_str}.json"), {
            "date": date_str,
            "built_at": f"{date_str}T12:00:00+00:00",
            "newspaper": newspaper,
        })


class MetaTests(ReaderApiTestCase):
    def test_meta_returns_publication_name_and_sections(self):
        response = self.client.get("/api/reader/meta")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "site_name": "The Sketchy As Fuckistan Times",
            "sections": list(SECTION_ORDER),
        })

    def test_router_is_included_in_web_app(self):
        import web

        client = TestClient(web.app)
        self.assertEqual(
            client.get("/api/reader/meta").json()["site_name"],
            "The Sketchy As Fuckistan Times",
        )
        self.assertEqual(client.get("/api/reader/feed").status_code, 200)
        self.assertEqual(client.get("/api/reader/search", params={"q": ""}).status_code, 200)


class FeedTests(ReaderApiTestCase):
    def test_live_edition_is_marked_live_and_archived_editions_are_not(self):
        self._write_feed([
            _edition("2026-11-27", ["Archive Twenty Seven"]),
            _edition("2026-11-26", ["Archive Twenty Six"]),
        ])
        _write_json(self.today_path, _today("2026-11-28", "Live Edition"))

        editions = self.client.get("/api/reader/feed").json()["editions"]

        self.assertEqual(editions[0]["date"], "2026-11-28")
        self.assertIs(editions[0]["live"], True)
        for edition in editions[1:]:
            self.assertNotIn("live", edition)

    def test_first_page_prepends_live_edition(self):
        self._write_feed([
            _edition("2026-11-27", ["Archive Twenty Seven"]),
            _edition("2026-11-26", ["Archive Twenty Six"]),
            _edition("2026-11-25", ["Archive Twenty Five"]),
        ])
        _write_json(self.today_path, _today("2026-11-28", "Live Edition"))

        response = self.client.get("/api/reader/feed", params={"limit": 2})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual([edition["date"] for edition in payload["editions"]],
                         ["2026-11-28", "2026-11-27"])
        self.assertEqual(payload["editions"][0]["lead"]["headline"], "Live Edition")
        self.assertEqual(payload["next_before"], "2026-11-26")

    def test_feed_records_snapshots_for_the_live_edition_only(self):
        self._write_feed([_edition("2026-11-27", ["Archive Twenty Seven"])])
        _write_json(self.today_path, _today("2026-11-28", "Live Edition"))

        self.client.get("/api/reader/feed")

        with open(self.snapshots_path, encoding="utf-8") as handle:
            entries = json.load(handle)["articles"]
        live_id = investigations.article_fingerprint({"headline": "Live Edition", "blurb": ""})
        self.assertEqual(set(entries), {live_id})
        self.assertEqual(entries[live_id]["date"], "2026-11-28")
        self.assertEqual(entries[live_id]["headline"], "Live Edition")

    def test_feed_records_issue_evidence_for_the_live_edition(self):
        _write_json(self.today_path, _today("2026-11-28", "Live Issue Edition", issues=[
            {"source": "unifi-poller", "level": "error", "count": 12,
             "message": "Failed to collect events"}]))

        self.client.get("/api/reader/feed")

        with open(self.snapshots_path, encoding="utf-8") as handle:
            issues = json.load(handle)["issues"]["2026-11-28"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["source"], "unifi-poller")
        self.assertEqual(issues[0]["count"], 12)

    def test_cursor_page_records_the_live_edition_it_serves(self):
        self._write_feed([_edition("2026-11-26", ["Archive Twenty Six"])])
        _write_json(self.today_path, _today("2026-11-27", "Live Cursor Edition"))

        payload = self.client.get("/api/reader/feed", params={"before": "2026-11-27"}).json()

        self.assertEqual(payload["editions"][0]["date"], "2026-11-27")
        with open(self.snapshots_path, encoding="utf-8") as handle:
            entries = json.load(handle)["articles"]
        live_id = investigations.article_fingerprint(
            {"headline": "Live Cursor Edition", "blurb": ""})
        self.assertEqual(entries[live_id]["date"], "2026-11-27")

    def test_archive_day_live_fallback_records_snapshots(self):
        _write_json(self.today_path, _today("2026-11-28", "Live Fallback Edition"))

        self.client.get("/api/reader/archive/2026-11-28")

        with open(self.snapshots_path, encoding="utf-8") as handle:
            entries = json.load(handle)["articles"]
        live_id = investigations.article_fingerprint(
            {"headline": "Live Fallback Edition", "blurb": ""})
        self.assertEqual(entries[live_id]["date"], "2026-11-28")

    def test_archive_day_live_fallback_records_issue_evidence(self):
        _write_json(self.today_path, _today("2026-11-28", "Live Fallback Edition", issues=[
            {"source": "unifi-poller", "level": "error", "count": 12,
             "message": "Failed to collect events"}]))

        self.client.get("/api/reader/archive/2026-11-28")

        with open(self.snapshots_path, encoding="utf-8") as handle:
            issues = json.load(handle)["issues"]["2026-11-28"]
        self.assertEqual(issues[0]["source"], "unifi-poller")

    def test_live_edition_uses_eastern_date_for_evening_build(self):
        # 00:07 UTC on Nov 28 is still the evening of Nov 27 in Eastern time.
        _write_json(self.today_path, _today("2026-11-28", "Evening Edition",
                                            built_at="2026-11-28T00:07:00+00:00"))

        payload = self.client.get("/api/reader/feed").json()

        self.assertEqual(payload["editions"][0]["date"], "2026-11-27")
        self.assertEqual(payload["editions"][0]["lead"]["headline"], "Evening Edition")

    def test_live_edition_replaces_archived_copy_without_duplication(self):
        self._write_feed([
            _edition("2026-11-27", ["Archived Today"], built_at="2026-11-27T01:00:00+00:00"),
            _edition("2026-11-26", ["Archive Twenty Six"]),
        ])
        _write_json(self.today_path, _today("2026-11-27", "Live Today", built_at="2026-11-27T12:00:00+00:00"))

        payload = self.client.get("/api/reader/feed", params={"limit": 5}).json()

        dates = [edition["date"] for edition in payload["editions"]]
        self.assertEqual(dates, ["2026-11-27", "2026-11-26"])
        self.assertEqual(payload["editions"][0]["built_at"], "2026-11-27T12:00:00+00:00")
        self.assertEqual(payload["editions"][0]["lead"]["headline"], "Live Today")

    def _feed_pages(self, limit=1):
        pages = []
        before = None
        while True:
            params = {"limit": limit}
            if before:
                params["before"] = before
            payload = self.client.get("/api/reader/feed", params=params).json()
            pages.append(payload)
            before = payload["next_before"]
            if before is None:
                return pages

    def test_stale_live_date_does_not_hide_newer_archive_edition(self):
        self._write_feed([
            _edition("2026-11-27", ["Archive Twenty Seven"]),
            _edition("2026-11-26", ["Archived Twenty Six"], built_at="2026-11-26T01:00:00+00:00"),
        ])
        _write_json(self.today_path, _today("2026-11-26", "Live Twenty Six",
                                            built_at="2026-11-26T12:00:00+00:00"))

        pages = self._feed_pages()

        self.assertEqual([page["editions"][0]["date"] for page in pages],
                         ["2026-11-27", "2026-11-26"])
        self.assertEqual(pages[1]["editions"][0]["lead"]["headline"], "Live Twenty Six")
        self.assertEqual(pages[1]["editions"][0]["built_at"], "2026-11-26T12:00:00+00:00")
        self.assertIsNone(pages[1]["next_before"])

    def test_stale_live_date_is_reachable_when_archive_has_no_copy(self):
        self._write_feed([_edition("2026-11-27", ["Archive Twenty Seven"])])
        _write_json(self.today_path, _today("2026-11-26", "Live Twenty Six",
                                            built_at="2026-11-26T12:00:00+00:00"))

        pages = self._feed_pages()

        self.assertEqual(pages[0]["editions"][0]["date"], "2026-11-27")
        self.assertEqual(pages[1]["editions"][0]["date"], "2026-11-26")
        self.assertEqual(pages[1]["editions"][0]["lead"]["headline"], "Live Twenty Six")
        self.assertIsNone(pages[1]["next_before"])

    def test_cursor_pages_tile_feed_without_gaps_or_overlap(self):
        dates = list(reversed(_dates_span("2026-11-20", 8)))
        self._write_feed([_edition(date_str, [f"Story {date_str}"]) for date_str in dates])

        collected = []
        before = None
        while True:
            params = {"limit": 3}
            if before:
                params["before"] = before
            payload = self.client.get("/api/reader/feed", params=params).json()
            collected.extend(edition["date"] for edition in payload["editions"])
            before = payload["next_before"]
            if before is None:
                break

        self.assertEqual(collected, dates)
        self.assertEqual(len(collected), len(set(collected)))

    def test_limit_is_clamped_to_one_through_thirty(self):
        self._write_feed([
            _edition(date_str, [f"Story {date_str}"])
            for date_str in reversed(_dates_span("2026-11-01", 32))
        ])

        lowest = self.client.get("/api/reader/feed", params={"limit": 0}).json()
        highest = self.client.get("/api/reader/feed", params={"limit": 999}).json()

        self.assertEqual(len(lowest["editions"]), 1)
        self.assertEqual(len(highest["editions"]), 30)

    def test_invalid_before_returns_400(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])

        for bad in ("not-a-date", "2026-11-32", "2026-13-01", "20261120"):
            response = self.client.get("/api/reader/feed", params={"before": bad})
            self.assertEqual(response.status_code, 400, bad)

    def test_exhausted_page_returns_null_cursor(self):
        self._write_feed([_edition("2026-11-20", ["Only Story"])])

        payload = self.client.get("/api/reader/feed").json()

        self.assertEqual([edition["date"] for edition in payload["editions"]], ["2026-11-20"])
        self.assertIsNone(payload["next_before"])

    def test_cursor_after_oldest_returns_empty_page_and_null(self):
        self._write_feed([_edition("2026-11-20", ["Only Story"])])

        payload = self.client.get("/api/reader/feed", params={"before": "2026-11-18"}).json()

        self.assertEqual(payload["editions"], [])
        self.assertIsNone(payload["next_before"])

    def test_missing_feed_file_yields_empty_editions(self):
        payload = self.client.get("/api/reader/feed").json()

        self.assertEqual(payload, {"editions": [], "next_before": None})

    def test_feed_is_not_cached_by_clients(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])

        response = self.client.get("/api/reader/feed")

        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_feed_does_not_open_archive_day_files(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])
        real_load = storage.load_json

        def guard(path):
            self.assertFalse(str(path).startswith(self.archive_dir), f"opened {path}")
            return real_load(path)

        with patch("storage.load_json", side_effect=guard):
            response = self.client.get("/api/reader/feed")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["editions"][0]["date"], "2026-11-20")


class ArchiveTests(ReaderApiTestCase):
    def test_archive_months_group_newest_first(self):
        self._write_feed([
            _edition("2026-11-02", ["Nov Two A", "Nov Two B", "Nov Two C"]),
            _edition("2026-11-01", ["Nov One"]),
            _edition("2026-10-31", ["Oct Thirty One"]),
        ])

        payload = self.client.get("/api/reader/archive").json()

        self.assertEqual([month["month"] for month in payload["months"]],
                         ["2026-11", "2026-10"])
        self.assertEqual([month["label"] for month in payload["months"]],
                         ["November 2026", "October 2026"])
        self.assertEqual([entry["date"] for entry in payload["months"][0]["editions"]],
                         ["2026-11-02", "2026-11-01"])
        self.assertEqual(payload["months"][0]["editions"][0]["article_count"], 3)
        self.assertEqual(payload["months"][0]["editions"][0]["headline"], "Nov Two A")
        self.assertEqual(payload["months"][1]["editions"][0]["date"], "2026-10-31")

    def test_archive_day_returns_projection_without_operational_fields(self):
        edition = _edition("2026-11-20", ["Lead Story", "Second Story"])
        edition.update({
            "bans": [{"ip": "198.51.100.1"}],
            "docker_issues": [{"message": "boom"}],
            "docker_analysis": "internal analysis",
        })
        self._write_feed([edition])

        response = self.client.get("/api/reader/archive/2026-11-20")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(set(payload), {
            "date", "built_at", "generation_status", "lead", "sections", "investigations",
        })
        self.assertEqual(payload["lead"]["headline"], "Lead Story")
        self.assertNotIn("bans", payload)

    def test_archived_day_is_not_marked_live(self):
        self._write_feed([_edition("2026-11-20", ["Lead Story", "Second Story"])])

        payload = self.client.get("/api/reader/archive/2026-11-20").json()

        self.assertNotIn("live", payload)

    def test_live_edition_archive_link_resolves_before_daily_archive(self):
        # The live edition is not in the feed until the daily archive job runs,
        # so its headline link must resolve from the live document instead.
        _write_json(self.today_path, _today("2026-11-28", "Live Evening Lead",
                                            built_at="2026-11-28T00:07:00+00:00"))
        real_load = storage.load_json

        def guard(path):
            self.assertFalse(str(path).startswith(self.archive_dir), f"opened {path}")
            return real_load(path)

        feed_payload = self.client.get("/api/reader/feed", params={"limit": 1}).json()
        live_date = feed_payload["editions"][0]["date"]
        with patch("storage.load_json", side_effect=guard):
            response = self.client.get(f"/api/reader/archive/{live_date}")

        self.assertEqual(live_date, "2026-11-27")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["lead"]["headline"], "Live Evening Lead")
        self.assertTrue(response.json()["live"])
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_archive_day_404_for_unknown_and_400_for_malformed(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])

        self.assertEqual(self.client.get("/api/reader/archive/2026-01-01").status_code, 404)
        self.assertEqual(self.client.get("/api/reader/archive/not-a-date").status_code, 400)
        self.assertEqual(self.client.get("/api/reader/archive/2026-13-01").status_code, 400)

    def test_archive_cache_headers(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])

        months = self.client.get("/api/reader/archive")
        day = self.client.get("/api/reader/archive/2026-11-20")

        self.assertEqual(months.headers["cache-control"], "max-age=300")
        self.assertEqual(day.headers["cache-control"], "max-age=3600")

    def test_archive_day_never_opens_archive_day_files(self):
        self._write_feed([_edition("2026-11-20", ["Story"])])
        real_load = storage.load_json

        def guard(path):
            self.assertFalse(str(path).startswith(self.archive_dir), f"opened {path}")
            return real_load(path)

        with patch("storage.load_json", side_effect=guard):
            months = self.client.get("/api/reader/archive")
            day = self.client.get("/api/reader/archive/2026-11-20")

        self.assertEqual(months.status_code, 200)
        self.assertEqual(day.status_code, 200)
        self.assertEqual(day.json()["date"], "2026-11-20")

    def test_sixteen_article_day_response_stays_under_50_kb(self):
        headlines = [f"Story number {index}" for index in range(1, 17)]
        edition = _edition("2026-11-20", headlines)
        edition["lead"]["blurb"] = "B" * 600
        for article in edition["sections"][0]["articles"]:
            article["blurb"] = "B" * 600
        self._write_feed([edition])

        response = self.client.get("/api/reader/archive/2026-11-20")

        self.assertEqual(response.status_code, 200)
        self.assertLess(len(response.content), 50_000)


class SearchTests(ReaderApiTestCase):
    def _write_search_archive(self, day, newspaper, date_str="2026-11-20"):
        self._write_day(date_str, newspaper)
        _write_json(self.index_path, [{"date": date_str, "headline": newspaper[0]["headline"], "n_issues": 0}])

    def test_search_combines_live_and_archived_hits(self):
        _write_json(self.today_path, _today("2026-11-27", "Council Live Update"))
        _write_json(self.rolling_path, _today("2026-11-27", "Council Rolling Report"))
        self._write_search_archive("2026-11-20", [_article("Council Budget Meeting")])

        payload = self.client.get("/api/reader/search", params={"q": "council"}).json()

        self.assertEqual(payload["query"], "council")
        hrefs = {result["href"] for result in payload["results"]}
        self.assertEqual(hrefs, {"/", "/current", "/archive/2026-11-20"})
        for result in payload["results"]:
            self.assertEqual(set(result), {"date", "headline", "blurb", "section", "href"})

    def test_live_search_dates_use_eastern_calendar_date(self):
        _write_json(self.today_path, _today("2026-11-28", "Council Live Evening",
                                            built_at="2026-11-28T00:07:00+00:00"))
        _write_json(self.rolling_path, _today("2026-11-28", "Council Rolling Evening",
                                              built_at="2026-11-28T00:07:00+00:00"))

        payload = self.client.get("/api/reader/search", params={"q": "council"}).json()

        dates = {result["href"]: result["date"] for result in payload["results"]}
        self.assertEqual(dates, {"/": "2026-11-27", "/current": "2026-11-27"})

    def test_empty_query_returns_no_results(self):
        response = self.client.get("/api/reader/search", params={"q": "   "})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [])

    def test_search_limit_is_clamped_to_fifty(self):
        newspaper = [_article(f"Council Story {index}") for index in range(60)]
        self._write_search_archive("2026-11-20", newspaper)

        payload = self.client.get("/api/reader/search", params={"q": "council", "limit": 999}).json()
        smallest = self.client.get("/api/reader/search", params={"q": "council", "limit": 0}).json()

        self.assertEqual(len(payload["results"]), 50)
        self.assertEqual(len(smallest["results"]), 1)

    def test_search_quotes_fts_input_safely(self):
        self._write_search_archive("2026-11-20", [_article("Council Budget Meeting")])

        response = self.client.get("/api/reader/search", params={"q": 'council OR "budget*"'})

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.json()["results"], list)

    def test_search_is_not_cached_by_clients(self):
        self._write_search_archive("2026-11-20", [_article("Council Budget Meeting")])

        response = self.client.get("/api/reader/search", params={"q": "council"})

        self.assertEqual(response.headers["cache-control"], "no-store")


class ArchiveReportTests(ReaderApiTestCase):
    def _write_report_day(self, date_str, cf=2, cs=120, issues=None):
        def ban(index, source=None):
            row = {
                "ip": f"198.51.100.{index % 250}", "banned_since": "2026-11-27 01:00",
                "expires_at": "2026-11-28 01:00", "blocked_for": "24h",
                "expires_in": "3h", "hit_count": 3, "paths": ["/probe"],
                "category": "scan", "offense_count": 1,
            }
            if source:
                row["source"] = source
            return row

        bans = [ban(i) for i in range(cf)]
        bans += [ban(i, "crowdsec") for i in range(cs)]
        _write_json(os.path.join(self.archive_dir, f"{date_str}.json"), {
            "date": date_str,
            "docker_issues": issues if issues is not None else [{
                "source": "app.example.test", "level": "error", "count": 4,
                "message": "boom", "first_seen": "a", "last_seen": "b",
            }],
            "docker_analysis": "docker looks fine",
            "loki_issues": [],
            "loki_analysis": "syslog quiet",
            "bans": bans,
        })

    def test_archive_report_pages_crowdsec_bans(self):
        self._write_report_day("2026-11-27")

        first = self.client.get("/api/reader/archive/2026-11-27/report", params={"limit": 50})
        body = first.json()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(len(body["bans"]["cs"]), 50)
        self.assertEqual(body["bans"]["cs_total"], 120)
        self.assertTrue(body["bans"]["has_more"])
        self.assertEqual(len(body["bans"]["cf"]), 2)
        self.assertEqual(body["docker"]["analysis"], "docker looks fine")
        self.assertEqual(body["docker"]["issues"][0]["source"], "app.example.test")
        self.assertEqual(first.headers["cache-control"], "max-age=3600")

        last = self.client.get(
            "/api/reader/archive/2026-11-27/report", params={"offset": 100, "limit": 50},
        ).json()
        self.assertEqual(len(last["bans"]["cs"]), 20)
        self.assertFalse(last["bans"]["has_more"])

    def test_archive_report_tolerates_malformed_record(self):
        _write_json(os.path.join(self.archive_dir, "2026-11-27.json"), {
            "date": "2026-11-27",
            "docker_issues": [{"source": "s", "message": "m"}],
            "bans": 5,
        })

        response = self.client.get("/api/reader/archive/2026-11-27/report")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        issue = body["docker"]["issues"][0]
        self.assertEqual(issue["count"], 1)
        self.assertEqual(issue["level"], "")
        self.assertEqual(body["bans"]["cf"], [])
        self.assertEqual(body["bans"]["cs"], [])
        self.assertEqual(body["bans"]["cs_total"], 0)

    def test_archive_report_404_and_400(self):
        self.assertEqual(
            self.client.get("/api/reader/archive/2026-11-26/report").status_code, 404)
        self.assertEqual(
            self.client.get("/api/reader/archive/2026-13-01/report").status_code, 400)

    def test_archive_report_redacts_and_truncates(self):
        self._write_report_day("2026-11-27", cf=0, cs=0, issues=[{
            "source": "s", "level": "error", "count": 1,
            "message": "token=fake-secret-value " + "x" * 400,
            "first_seen": "a", "last_seen": "b",
        }])

        body = self.client.get("/api/reader/archive/2026-11-27/report").json()

        message = body["docker"]["issues"][0]["message"]
        self.assertLessEqual(len(message), 220)
        self.assertNotIn("fake-secret-value", message)


if __name__ == "__main__":
    unittest.main()
