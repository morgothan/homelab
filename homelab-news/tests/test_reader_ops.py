"""Operational reader API: current, wire, blotter, entertainment, trends, services, investigations."""

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import article_snapshots
import blotter as blotter_module
import investigations
import reader_ops
import storage
from templates import update_howto


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _app():
    app = FastAPI()
    app.include_router(reader_ops.router)
    return app


def _cf_ban(ip="203.0.113.10", hit_count=9):
    return {
        "ip": ip,
        "banned_since": "2026-11-27 10:00 UTC",
        "expires_at": "permanent",
        "blocked_for": "2h",
        "expires_in": "permanent",
        "hit_count": hit_count,
        "paths": ["/wp-login.php"],
        "category": "wordpress",
        "offense_count": 2,
    }


def _cs_ban(ip="198.51.100.20", origin="crowdsec"):
    return {
        "ip": ip,
        "banned_since": "2026-11-27 09:00 UTC",
        "expires_at": "2026-11-27 11:00 UTC",
        "blocked_for": "3h",
        "expires_in": "1h",
        "hit_count": 4,
        "paths": ["/phpmyadmin"],
        "category": "phpmyadmin",
        "source": "crowdsec",
        "cs_origin": origin,
    }


class ReaderOpsTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.paths = {}
        for attribute, name in (
            ("ROLLING_FILE", "rolling.json"),
            ("HOMELAB_INTEL_FILE", "homelab_intel.json"),
            ("UPDATES_FILE", "updates.json"),
            ("IP_INTEL_FILE", "ip_intel.json"),
            ("RECENT_MEDIA_FILE", "recent_media.json"),
            ("LIBRARY_SCAN_FILE", "library-dupe-scan.json"),
            ("PERIODIC_FILE", "periodic.json"),
            ("TREND_INTELLIGENCE_FILE", "trend_intelligence.json"),
            ("EVENT_LEDGER_FILE", "events.json"),
            ("INVESTIGATIONS_ARCHIVE_FILE", "investigations_archive.json"),
        ):
            path = os.path.join(self.root, name)
            patcher = patch.object(
                investigations.config if attribute == "INVESTIGATIONS_ARCHIVE_FILE" else reader_ops,
                attribute, path)
            patcher.start()
            self.addCleanup(patcher.stop)
            self.paths[attribute] = path
        self.snapshots_path = os.path.join(self.root, "article_snapshots.json")
        snapshots_patcher = patch.object(
            article_snapshots, "ARTICLE_SNAPSHOTS_FILE", self.snapshots_path)
        snapshots_patcher.start()
        self.addCleanup(snapshots_patcher.stop)
        cache_patcher = patch.object(blotter_module, "_cache", None)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)
        grouped_patcher = patch.object(investigations, "_grouped_cache", None)
        grouped_patcher.start()
        self.addCleanup(grouped_patcher.stop)
        self.client = TestClient(_app())

    def _set_blotter(self, bans, probes=()):
        """Patch the shared blotter cache source and record enrichment calls."""
        async def fake_bans():
            return list(bans), list(probes)

        calls = []

        def fake_enrich(ips, abuse_only_ips=None):
            calls.append((list(ips), set(abuse_only_ips or ())))

        suggestions = [{
            "asn": "AS64500", "org": "Test Hosting", "ip_count": 2,
            "avg_abuse": 100.0, "usage_type": "Data Center", "crowdsec_count": 1,
            "ips": ["203.0.113.10"], "large_asn": True,
        }]
        blocks = [{
            "asn": "AS64501", "org": "Blocked Org", "blocked_at": "2026-11-20 08:00 UTC",
            "cf_rule_id": "rule-1", "notes": "manual",
        }]
        for module, attribute, value in (
            (blotter_module, "check_fail2ban_bans", fake_bans),
            (reader_ops, "schedule_enrichment", fake_enrich),
            (reader_ops, "_suggest_asn_blocks", lambda rows: suggestions),
            (reader_ops, "check_asn_blocks", lambda: blocks),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return calls


class CurrentTests(ReaderOpsTestCase):
    def test_current_projects_rolling_report(self):
        _write_json(self.paths["ROLLING_FILE"], {
            "built_at": "2026-11-27T12:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [
                {"headline": "Rolling Lead", "blurb": "Rolling blurb", "section": "Weather"},
                {"headline": "Rolling Second", "blurb": "Second blurb", "section": "City Hall"},
            ],
            "docker_issues": [{"message": "secret noise"}],
            "investigations": [{"id": "inv-1", "headline": "Investigated",
                                "investigated_at": "2026-11-27T11:00:00+00:00",
                                "confidence": "high", "status": "complete", "finding": "hidden"}],
        })
        # The front page is a separate document; current must never serve it.
        _write_json(os.path.join(self.root, "today.json"), {
            "built_at": "2026-11-27T13:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [{"headline": "Today Front Page", "blurb": "", "section": "Weather"}],
        })
        patcher = patch.object(reader_ops, "REFRESH_INTERVAL", 900)
        patcher.start()
        self.addCleanup(patcher.stop)

        response = self.client.get("/api/reader/current")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["refresh_interval"], 900)
        self.assertEqual(body["built_at"], "2026-11-27T12:00:00+00:00")
        self.assertEqual(body["edition"]["date"], "2026-11-27")
        self.assertEqual(body["edition"]["lead"]["headline"], "Rolling Lead")
        self.assertEqual(body["edition"]["sections"][0]["name"], "City Hall")
        self.assertEqual(body["edition"]["investigations"], [{
            "id": "inv-1", "headline": "Investigated",
            "investigated_at": "2026-11-27T11:00:00+00:00",
            "confidence": "high", "status": "complete",
        }])
        self.assertNotIn("Today Front Page", response.text)
        self.assertNotIn("docker_issues", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_current_edition_is_marked_live(self):
        _write_json(self.paths["ROLLING_FILE"], {
            "built_at": "2026-11-27T12:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [{"headline": "Rolling Lead", "blurb": "", "section": "Weather"}],
        })

        body = self.client.get("/api/reader/current").json()

        self.assertIs(body["edition"]["live"], True)

    def test_current_records_snapshots_for_the_rolling_edition(self):
        _write_json(self.paths["ROLLING_FILE"], {
            "built_at": "2026-11-27T12:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [{"headline": "Rolling Snapshot Story",
                           "blurb": "Rolling blurb", "section": "Weather"}],
        })

        self.client.get("/api/reader/current")

        with open(self.snapshots_path, encoding="utf-8") as handle:
            entries = json.load(handle)["articles"]
        article_id = investigations.article_fingerprint(
            {"headline": "Rolling Snapshot Story", "blurb": "Rolling blurb"})
        self.assertEqual(entries[article_id]["date"], "2026-11-27")
        self.assertEqual(entries[article_id]["section"], "Weather")

    def test_current_uses_eastern_date_for_evening_build(self):
        # 00:07 UTC on Nov 28 is still the evening of Nov 27 in Eastern time.
        _write_json(self.paths["ROLLING_FILE"], {
            "built_at": "2026-11-28T00:07:00+00:00",
            "generation_status": "ok",
            "newspaper": [{"headline": "Evening Rolling", "blurb": "", "section": "Weather"}],
        })

        body = self.client.get("/api/reader/current").json()

        self.assertEqual(body["edition"]["date"], "2026-11-27")

    def test_current_without_live_document_is_empty(self):
        response = self.client.get("/api/reader/current")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIsNone(body["edition"])
        self.assertEqual(body["built_at"], "")
        self.assertIsInstance(body["refresh_interval"], int)

    def test_current_ignores_today_front_page(self):
        _write_json(os.path.join(self.root, "today.json"), {
            "built_at": "2026-11-27T13:00:00+00:00",
            "generation_status": "ok",
            "newspaper": [{"headline": "Today Front Page", "blurb": "", "section": "Weather"}],
        })

        body = self.client.get("/api/reader/current").json()

        self.assertIsNone(body["edition"])
        self.assertEqual(body["built_at"], "")


class WireTests(ReaderOpsTestCase):
    def test_wire_returns_structured_sources_and_updates(self):
        _write_json(self.paths["HOMELAB_INTEL_FILE"], {
            "checked_at": "2026-11-27T10:30:00+00:00",
            "articles": [{"headline": "Wire Story", "blurb": "Blurb", "section": "Weather"}],
            "sources": {
                "adguard": {"label": "AdGuard Home", "status": "update_available",
                            "ts": "2026-11-27T10:00:00+00:00", "error": "",
                            "updates": [{"package": "adguardhome", "new_version": "0.107.60",
                                         "current_version": "0.107.59"}]},
                "apprise": {"label": "Apprise", "status": "update_available", "ts": "",
                            "error": "", "updates": [{"app": "apprise", "new_version": "1.9.1"}]},
                "plex": {"label": "Plex", "status": "error", "ts": "2026-11-27T09:00:00+00:00",
                         "error": "connection timed out"},
                "traefik": {"label": "Traefik", "status": "current", "ts": "", "error": ""},
            },
        })
        _write_json(self.paths["UPDATES_FILE"], {
            "checked_at": "2026-11-27T09:45:00+00:00",
            "alerts": ["Disk almost full",
                       {"label": "lab-monitor", "detail": "LXC down"},
                       {"label": "beszel", "detail": "check failed"}],
            "hosts": {
                "traefik.example.invalid": {
                    "results": [
                        {"status": "update_available", "container": "mealie", "image": "mealie:latest",
                         "new_version": "v3.1"},
                        {"status": "update_available", "container": "c1", "image": "c1:latest", "new_version": "1"},
                        {"status": "update_available", "container": "c2", "image": "c2:latest", "new_version": "2"},
                        {"status": "update_available", "container": "c3", "image": "c3:latest", "new_version": "3"},
                        {"status": "update_available", "container": "c4", "image": "c4:latest", "new_version": "4"},
                        {"status": "update_available", "container": "c5", "image": "c5:latest", "new_version": "5"},
                        {"status": "up_to_date", "container": "redis", "image": "redis:latest"},
                    ],
                },
            },
        })

        response = self.client.get("/api/reader/wire")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["checked_at"], "2026-11-27T10:30:00+00:00")
        self.assertEqual(body["articles"][0]["headline"], "Wire Story")
        self.assertEqual(body["alerts"], [
            "Disk almost full", "lab-monitor: LXC down", "beszel: check failed",
        ])
        sources = {source["label"]: source for source in body["sources"]}
        self.assertEqual(set(sources), {"AdGuard Home", "Apprise", "Plex", "Traefik"})
        self.assertEqual(sources["AdGuard Home"]["status"], "update_available")
        self.assertEqual(sources["AdGuard Home"]["updates"], [
            {"package": "adguardhome", "new_version": "0.107.60"},
        ])
        self.assertEqual(sources["Apprise"]["updates"], [
            {"package": "apprise", "new_version": "1.9.1"},
        ])
        self.assertEqual(sources["Plex"]["error"], "connection timed out")
        self.assertEqual(sources["Traefik"]["updates"], [])
        self.assertEqual(len(body["docker_updates"]), 5)
        first = body["docker_updates"][0]
        self.assertEqual(first["host"], "traefik.example.invalid")
        self.assertEqual(first["container"], "mealie")
        self.assertEqual(first["image"], "mealie:latest")
        self.assertEqual(first["new_version"], "v3.1")
        self.assertEqual(first["howto"], update_howto(container="mealie", host="traefik.example.invalid"))
        self.assertNotIn("redis", [row["container"] for row in body["docker_updates"]])
        self.assertNotIn("<div", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_wire_falls_back_to_updates_checked_at(self):
        _write_json(self.paths["UPDATES_FILE"], {
            "checked_at": "2026-11-27T09:45:00+00:00", "alerts": [], "hosts": {},
        })

        response = self.client.get("/api/reader/wire")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["checked_at"], "2026-11-27T09:45:00+00:00")
        self.assertEqual(body["articles"], [])
        self.assertEqual(body["sources"], [])
        self.assertEqual(body["docker_updates"], [])

    def test_wire_source_update_howto_is_structured(self):
        _write_json(self.paths["HOMELAB_INTEL_FILE"], {
            "checked_at": "", "articles": [],
            "sources": {"plex": {"label": "Plex", "status": "update_available", "ts": "",
                                 "error": "", "updates": [{"package": "plex", "new_version": "2"}]}},
        })

        body = self.client.get("/api/reader/wire").json()

        self.assertEqual(body["sources"][0]["label"], "Plex")


class BlotterTests(ReaderOpsTestCase):
    def _fixture(self):
        bans = [
            _cf_ban("203.0.113.10", 9),
            _cf_ban("203.0.113.11", 3),
            _cs_ban("198.51.100.20"),
            _cs_ban("198.51.100.21", origin="cscli"),
            _cs_ban("198.51.100.22"),
        ]
        probes = [{"ip": "192.0.2.30", "hit_count": 6, "paths": ["/.env"],
                   "category": "credential probe"}]
        _write_json(self.paths["IP_INTEL_FILE"], {
            "203.0.113.10": {"country_code": "US", "org": "Acme", "abuse_score": 100,
                             "note": "token=TESTVALUE"},
            "203.0.113.11": {"country_code": "NL"},
            "198.51.100.20": {"country_code": "DE"},
            "192.0.2.30": {"country_code": "RU"},
        })
        self.enrich_calls = self._set_blotter(bans, probes)
        return bans, probes

    def test_blotter_splits_bans_and_paginates_crowdsec(self):
        self._fixture()

        response = self.client.get("/api/reader/blotter", params={"offset": 1, "limit": 2})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual([row["ip"] for row in body["cf"]], ["203.0.113.10", "203.0.113.11"])
        self.assertEqual([row["ip"] for row in body["cs"]], ["198.51.100.21", "198.51.100.22"])
        self.assertEqual(body["cs_total"], 3)
        self.assertEqual(body["probes"], [{"ip": "192.0.2.30", "hit_count": 6,
                                           "paths": ["/.env"], "category": "credential probe"}])
        self.assertEqual(body["asn_blocks"][0]["asn"], "AS64501")
        self.assertEqual(body["asn_suggestions"][0]["asn"], "AS64500")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("<div", response.text)

    def test_blotter_intel_map_is_keyed_by_row_ip_and_redacted(self):
        self._fixture()

        response = self.client.get("/api/reader/blotter")
        body = response.json()

        intel = body["intel"]
        self.assertEqual(intel["203.0.113.10"]["org"], "Acme")
        self.assertEqual(intel["198.51.100.20"]["country_code"], "DE")
        self.assertEqual(intel["192.0.2.30"]["country_code"], "RU")
        self.assertNotIn("TESTVALUE", response.text)
        for row in body["cf"] + body["cs"]:
            self.assertIn(row["ip"], intel)

    def test_blotter_limit_clamps_crowdsec_rows(self):
        self._fixture()

        body = self.client.get("/api/reader/blotter", params={"limit": 500}).json()
        self.assertEqual(len(body["cs"]), 3)
        body = self.client.get("/api/reader/blotter", params={"limit": 0}).json()
        self.assertEqual(len(body["cs"]), 1)
        body = self.client.get("/api/reader/blotter", params={"offset": 99}).json()
        self.assertEqual(body["cs"], [])
        self.assertEqual(body["cs_total"], 3)

    def test_blotter_ban_rows_are_structured_fields(self):
        self._fixture()

        body = self.client.get("/api/reader/blotter").json()

        self.assertEqual(body["cf"][0], {
            "ip": "203.0.113.10",
            "banned_since": "2026-11-27 10:00 UTC",
            "expires_at": "permanent",
            "blocked_for": "2h",
            "expires_in": "permanent",
            "hit_count": 9,
            "paths": ["/wp-login.php"],
            "category": "wordpress",
            "offense_count": 2,
        })
        self.assertEqual(body["cs"][0]["source"], "crowdsec")
        self.assertEqual(body["cs"][0]["cs_origin"], "crowdsec")

    def test_blotter_schedules_enrichment_like_classic_bans(self):
        self._fixture()

        self.client.get("/api/reader/blotter")

        # Enrichment scheduling must cover every ban, restricting abuse lookups to CF rows.
        self.assertEqual(self.enrich_calls[0][1], {"203.0.113.10", "203.0.113.11"})
        self.assertEqual(set(self.enrich_calls[0][0]), {
            "203.0.113.10", "203.0.113.11", "198.51.100.20", "198.51.100.21", "198.51.100.22",
        })

    def test_shared_cache_prevents_duplicate_access_log_scans(self):
        self._fixture()

        async def fail():
            raise AssertionError("access-log scan must not run with a warm cache")

        blotter_module._cache = (list(self._fixture()[0]), [], time.monotonic())
        patcher = patch.object(blotter_module, "check_fail2ban_bans", fail)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.assertEqual(self.client.get("/api/reader/blotter").status_code, 200)

        import web

        async def no_enrich(ips, abuse_only_ips=None):
            return {}

        for module, attribute, value in (
            (web, "schedule_enrichment", lambda ips, abuse_only_ips=None: False),
            (web, "_suggest_asn_blocks", lambda bans: []),
            (web, "check_asn_blocks", lambda: []),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        response = TestClient(web.app).get("/api/bans")
        self.assertEqual(response.status_code, 200)


class EntertainmentTests(ReaderOpsTestCase):
    def test_additions_dedupe_titles_and_map_links(self):
        _write_json(self.paths["RECENT_MEDIA_FILE"], {
            "refreshed_at": "2026-11-27T09:00:00+00:00",
            "media_events": [
                {"notification_type": "MEDIA_AVAILABLE", "subject": "Alpha Movie"},
                {"notification_type": "MEDIA_AVAILABLE", "subject": "alpha movie"},
                {"notification_type": "MEDIA_IMPORTED", "subject": "Beta Show"},
                {"notification_type": "TEST", "subject": "Gamma"},
            ],
            "media_links": {"Alpha Movie": "https://example.invalid/alpha",
                            "Beta Show": "/media/beta"},
        })
        _write_json(self.paths["LIBRARY_SCAN_FILE"], {
            "generated_at": "2026-11-27T08:00:00+00:00",
            "confirmed_dupes": [{"series": "Beta Show",
                                 "episodes": [{"season": 1, "episode": 2, "title": "Ep",
                                               "path": "/media/beta/ep2"}]}],
            "lang_flags": [{"series": "Beta Show", "season": 1, "episode": 2,
                            "title": "Ep", "expected_lang": "en", "actual_lang": "de",
                            "path": "/media/beta/ep2"}],
        })

        response = self.client.get("/api/reader/entertainment")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["refreshed_at"], "2026-11-27T09:00:00+00:00")
        self.assertEqual(body["additions"], [
            {"title": "Alpha Movie", "href": "https://example.invalid/alpha"},
            {"title": "Beta Show", "href": "/media/beta"},
        ])
        self.assertEqual(body["library_scan"]["generated_at"], "2026-11-27T08:00:00+00:00")
        self.assertEqual(body["library_scan"]["confirmed_dupes"][0]["series"], "Beta Show")
        self.assertEqual(body["library_scan"]["lang_flags"][0]["actual_lang"], "de")
        self.assertEqual(response.headers["cache-control"], "max-age=300")

    def test_additions_without_links_have_null_href(self):
        _write_json(self.paths["RECENT_MEDIA_FILE"], {
            "refreshed_at": "", "media_events": [
                {"notification_type": "MEDIA_AVAILABLE", "subject": "No Link"},
            ], "media_links": {},
        })

        body = self.client.get("/api/reader/entertainment").json()

        self.assertEqual(body["additions"], [{"title": "No Link", "href": None}])
        self.assertIsNone(body["library_scan"])


class TrendsTests(ReaderOpsTestCase):
    def test_trends_returns_intelligence_and_periodic(self):
        _write_json(self.paths["TREND_INTELLIGENCE_FILE"], {
            "overview": "Steady", "generated_at": "2026-11-27T00:00:00+00:00",
            "archive_range": {"editions": 30}, "measurements": {"7d": {"editions": 7}},
            "findings": [{"window": "7d", "direction": "up", "confidence": "low",
                          "title": "T", "summary": "S", "evidence_dates": ["2026-11-27"]}],
            "watchlist": ["watch"],
        })
        _write_json(self.paths["PERIODIC_FILE"], {
            "yearly": [{"year": "2026", "built_at": "2026-01-01T00:00:00+00:00",
                        "articles": [{"headline": "Y", "blurb": "", "section": "Weather"}],
                        "ban_summary": []}],
            "monthly": [{"period": "2026-11", "articles": [], "ban_summary": []}],
            "weekly": [],
        })

        response = self.client.get("/api/reader/trends")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["intelligence"]["overview"], "Steady")
        self.assertEqual(body["periodic"]["yearly"][0]["year"], "2026")
        self.assertEqual(body["periodic"]["monthly"][0]["period"], "2026-11")
        self.assertEqual(body["periodic"]["weekly"], [])
        self.assertEqual(response.headers["cache-control"], "max-age=300")

    def test_trends_without_data_is_empty(self):
        body = self.client.get("/api/reader/trends").json()

        self.assertIsNone(body["intelligence"])
        self.assertEqual(body["periodic"], {"yearly": [], "monthly": [], "weekly": []})


class ServicesTests(ReaderOpsTestCase):
    def _write_events(self):
        _write_json(self.paths["EVENT_LEDGER_FILE"], [
            {"event_id": "1", "service": "traefik", "event_type": "ban", "observed_at": "2026-11-27T10:00:00+00:00",
             "severity": "warn", "source": "fail2ban", "attributes": {}},
            {"event_id": "2", "service": "traefik", "event_type": "ban", "observed_at": "2026-11-27T12:00:00+00:00",
             "severity": "warn", "source": "fail2ban", "attributes": {}},
            {"event_id": "3", "service": "plex", "event_type": "error", "observed_at": "2026-11-27T11:00:00+00:00",
             "severity": "error", "source": "loki", "attributes": {"msg": "boom"}},
            {"event_id": "4", "service": "adguard", "event_type": "info", "observed_at": "2026-11-27T09:00:00+00:00",
             "severity": "info", "source": "loki", "attributes": {}},
        ])

    def test_services_order_by_count_desc(self):
        self._write_events()

        response = self.client.get("/api/reader/services")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["services"], [
            {"name": "traefik", "count": 2},
            {"name": "plex", "count": 1},
            {"name": "adguard", "count": 1},
        ])
        self.assertEqual(response.headers["cache-control"], "max-age=300")

    def test_service_detail_events_newest_first(self):
        self._write_events()

        response = self.client.get("/api/reader/service/traefik")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["name"], "traefik")
        self.assertEqual(body["total"], 2)
        self.assertEqual([event["event_id"] for event in body["events"]], ["2", "1"])
        self.assertEqual(body["events"][0]["attributes"], {})
        self.assertIs(body["has_more"], False)

    def test_service_detail_paginates_events(self):
        self._write_events()

        first = self.client.get("/api/reader/service/traefik", params={"offset": 0, "limit": 1}).json()
        self.assertEqual([event["event_id"] for event in first["events"]], ["2"])
        self.assertEqual(first["total"], 2)
        self.assertIs(first["has_more"], True)

        second = self.client.get("/api/reader/service/traefik", params={"offset": 1, "limit": 1}).json()
        self.assertEqual([event["event_id"] for event in second["events"]], ["1"])
        self.assertIs(second["has_more"], False)

        past = self.client.get("/api/reader/service/traefik", params={"offset": 9}).json()
        self.assertEqual(past["events"], [])
        self.assertIs(past["has_more"], False)

    def test_service_detail_limit_is_clamped(self):
        self._write_events()

        body = self.client.get("/api/reader/service/traefik", params={"limit": 0}).json()
        self.assertEqual(len(body["events"]), 1)
        body = self.client.get("/api/reader/service/traefik", params={"limit": 5000}).json()
        self.assertEqual(len(body["events"]), 2)

    def test_service_detail_scales_to_thousands(self):
        base = datetime(2026, 11, 1, tzinfo=timezone.utc)
        events = [
            {"event_id": f"evt-{index}", "service": "lab-monitor",
             "event_type": "logs.error_spike", "severity": "error", "source": "loki",
             "observed_at": (base + timedelta(seconds=index)).isoformat(), "attributes": {}}
            for index in range(3200)
        ]
        _write_json(self.paths["EVENT_LEDGER_FILE"], events)

        default = self.client.get("/api/reader/service/lab-monitor").json()
        self.assertEqual(default["total"], 3200)
        self.assertEqual(len(default["events"]), 100)
        self.assertEqual(default["events"][0]["event_id"], "evt-3199")
        self.assertIs(default["has_more"], True)

        capped = self.client.get("/api/reader/service/lab-monitor", params={"limit": 5000}).json()
        self.assertEqual(len(capped["events"]), 500)
        self.assertIs(capped["has_more"], True)

        tail = self.client.get("/api/reader/service/lab-monitor",
                               params={"offset": 3100, "limit": 100}).json()
        self.assertEqual(len(tail["events"]), 100)
        self.assertEqual(tail["events"][0]["event_id"], "evt-99")
        self.assertEqual(tail["events"][-1]["event_id"], "evt-0")
        self.assertIs(tail["has_more"], False)

    def test_unknown_service_is_404(self):
        self._write_events()

        self.assertEqual(self.client.get("/api/reader/service/nope").status_code, 404)

    def test_empty_ledger_has_no_services(self):
        self.assertEqual(self.client.get("/api/reader/services").json()["services"], [])


class InvestigationsTests(ReaderOpsTestCase):
    def _write_reports(self, count=55):
        reports = []
        for index in range(count):
            reports.append({
                "id": f"report-{index}",
                "headline": f"Unique{index} Zebra{index} fault",
                "investigated_at": f"2026-11-{(index % 27) + 1:02d}T10:00:00+00:00",
                "confidence": "medium",
                "status": "complete",
                "triage_reason": f"evidence{index} present",
                "finding": f"finding{index} alpha{index}",
                "impact": f"impact{index} effect{index}",
                "evidence": [f"evidence{index}a", f"evidence{index}b"],
                "alternatives": [f"alternative{index}"],
                "next_checks": [f"check{index}"],
                "limitations": f"limited{index}",
            })
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], reports)
        return reports

    def _write_identical_reports(self, count=200):
        base = datetime(2026, 11, 1, tzinfo=timezone.utc)
        reports = []
        for index in range(count):
            reports.append({
                "id": f"same-{index}",
                "headline": "Shared outage incident",
                "investigated_at": (base + timedelta(seconds=index)).isoformat(),
                "confidence": "medium",
                "status": "complete",
                "triage_reason": "same evidence",
                "finding": "same finding text",
                "impact": "same impact",
                "evidence": ["same evidence"],
                "alternatives": ["same alternative"],
                "next_checks": ["same check"],
                "limitations": "same limits",
            })
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], reports)
        return reports

    def test_investigations_paginate_groups_with_summaries(self):
        self._write_reports(55)

        response = self.client.get("/api/reader/investigations", params={"offset": 50, "limit": 50})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 55)
        self.assertEqual(len(body["groups"]), 5)
        group = body["groups"][0]
        self.assertEqual(set(group), {"group_id", "count", "latest"})
        self.assertEqual(group["count"], 1)
        latest = group["latest"]
        self.assertEqual(set(latest), {"id", "headline", "investigated_at", "confidence", "status"})
        self.assertEqual(group["group_id"], latest["id"])
        self.assertNotIn("finding", latest)
        self.assertEqual(response.headers["cache-control"], "max-age=300")

    def test_investigations_limit_is_clamped(self):
        self._write_reports(55)

        body = self.client.get("/api/reader/investigations", params={"limit": 500}).json()

        self.assertEqual(len(body["groups"]), 50)
        self.assertEqual(body["total"], 55)

    def test_investigations_list_is_bounded_on_large_groups(self):
        self._write_identical_reports(200)

        response = self.client.get("/api/reader/investigations", params={"limit": 2})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(len(body["groups"]), 1)
        group = body["groups"][0]
        self.assertEqual(set(group), {"group_id", "count", "latest"})
        self.assertEqual(group["count"], 200)
        self.assertEqual(group["group_id"], "same-199")
        self.assertEqual(group["latest"]["id"], "same-199")
        self.assertLess(len(response.content), 50_000)
        # No member report summaries (let alone full reports) ride along.
        self.assertNotIn('"finding"', response.text)

    def test_investigation_group_paginates_full_member_reports(self):
        self._write_identical_reports(200)

        response = self.client.get(
            "/api/reader/investigations/group/same-199", params={"limit": 50})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["group_id"], "same-199")
        self.assertEqual(body["count"], 200)
        self.assertEqual(len(body["reports"]), 50)
        self.assertEqual(body["reports"][0]["id"], "same-199")
        self.assertEqual(body["reports"][-1]["id"], "same-150")
        self.assertEqual(body["reports"][0]["finding"], "same finding text")
        self.assertIs(body["has_more"], True)
        self.assertLess(len(response.content), 50_000)
        self.assertEqual(response.headers["cache-control"], "max-age=300")

        middle = self.client.get(
            "/api/reader/investigations/group/same-199", params={"offset": 150, "limit": 50}).json()
        self.assertEqual(len(middle["reports"]), 50)
        self.assertEqual(middle["reports"][0]["id"], "same-49")
        self.assertEqual(middle["reports"][-1]["id"], "same-0")
        self.assertIs(middle["has_more"], False)

        past = self.client.get(
            "/api/reader/investigations/group/same-199", params={"offset": 200}).json()
        self.assertEqual(past["reports"], [])
        self.assertIs(past["has_more"], False)

        capped = self.client.get(
            "/api/reader/investigations/group/same-199", params={"limit": 5000}).json()
        self.assertEqual(len(capped["reports"]), 100)
        self.assertIs(capped["has_more"], True)

    def test_unknown_investigation_group_is_404(self):
        self._write_identical_reports(3)

        self.assertEqual(
            self.client.get("/api/reader/investigations/group/nope").status_code, 404)

    def test_investigation_detail_404_for_pruned_id(self):
        self._write_reports(2)
        self.assertEqual(
            self.client.get("/api/reader/investigations/pruned-id").status_code, 404)

    def test_grouped_archive_loads_once_for_list_group_and_detail(self):
        self._write_reports(55)
        loads = []
        original = storage.load_json

        def counting_load(path):
            loads.append(path)
            return original(path)

        patcher = patch.object(storage, "load_json", counting_load)
        patcher.start()
        self.addCleanup(patcher.stop)

        listed = self.client.get("/api/reader/investigations", params={"limit": 1}).json()
        group_id = listed["groups"][0]["group_id"]
        self.assertEqual(self.client.get(f"/api/reader/investigations/group/{group_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/reader/investigations/{group_id}").status_code, 200)
        self.client.get("/api/reader/investigations", params={"limit": 1})

        self.assertEqual(len(loads), 1)

    def test_grouped_archive_reloads_when_mtime_changes(self):
        self._write_reports(3)
        self.assertEqual(
            self.client.get("/api/reader/investigations").json()["total"], 3)
        self._write_reports(1)
        path = self.paths["INVESTIGATIONS_ARCHIVE_FILE"]
        stamp = os.stat(path).st_mtime_ns
        os.utime(path, ns=(stamp + 1, stamp + 1))

        self.assertEqual(
            self.client.get("/api/reader/investigations").json()["total"], 1)

    def test_investigation_detail_returns_full_report_redacted(self):
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], [{
            "id": "report-1",
            "headline": "Detailed Delta incident",
            "investigated_at": "2026-11-27T10:00:00+00:00",
            "confidence": "high",
            "status": "complete",
            "finding": "finding secret=TESTVALUE9",
            "evidence": ["evidence1a", "evidence1b"],
        }])

        response = self.client.get("/api/reader/investigations/report-1")

        self.assertEqual(response.status_code, 200)
        report = response.json()["report"]
        self.assertEqual(report["id"], "report-1")
        self.assertEqual(report["evidence"], ["evidence1a", "evidence1b"])
        self.assertNotIn("TESTVALUE9", response.text)
        self.assertIn("[REDACTED]", report["finding"])

    def test_unknown_investigation_is_404(self):
        self._write_reports(3)

        self.assertEqual(self.client.get("/api/reader/investigations/missing").status_code, 404)


class InvestigationLookupTests(ReaderOpsTestCase):
    REPORTS = [
        {"id": "old-1", "headline": "Recurring Resolver Failure", "incident_key": "key-a",
         "investigated_at": "2026-11-20T10:00:00+00:00", "confidence": "low", "status": "complete"},
        {"id": "new-1", "headline": "Recurring Resolver Failure Again", "incident_key": "key-a",
         "investigated_at": "2026-11-21T10:00:00+00:00", "confidence": "medium", "status": "complete"},
        {"id": "other-1", "headline": "Disk Nearly Full", "incident_key": "key-b",
         "investigated_at": "2026-11-19T10:00:00+00:00", "confidence": "high", "status": "complete"},
    ]

    def test_find_investigation_report_by_id(self):
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], self.REPORTS)
        found = investigations.find_investigation_report("new-1")
        self.assertEqual(found["id"], "new-1")
        self.assertEqual(found["headline"], "Recurring Resolver Failure Again")
        self.assertIsNone(investigations.find_investigation_report("missing"))
        self.assertIsNone(investigations.find_investigation_report(""))

    def test_find_investigation_by_incident_key_prefers_newest(self):
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], self.REPORTS)
        found = investigations.find_investigation_by_incident_key("key-a")
        self.assertEqual(found["id"], "new-1")
        self.assertIsNone(investigations.find_investigation_by_incident_key("key-c"))
        self.assertIsNone(investigations.find_investigation_by_incident_key(""))

    def test_lookup_uses_the_grouped_archive_cache(self):
        _write_json(self.paths["INVESTIGATIONS_ARCHIVE_FILE"], self.REPORTS)
        loads = []
        original = storage.load_json

        def counting_load(path):
            loads.append(path)
            return original(path)

        patcher = patch.object(storage, "load_json", counting_load)
        patcher.start()
        self.addCleanup(patcher.stop)

        investigations.find_investigation_report("new-1")
        investigations.find_investigation_report("other-1")
        investigations.find_investigation_by_incident_key("key-a")

        self.assertEqual(len(loads), 1)


class ClassicBansTests(ReaderOpsTestCase):
    """The shared cache refactor must not change the classic ban endpoints."""

    def _warm(self):
        bans = [_cf_ban("203.0.113.10", 9), _cs_ban("198.51.100.20"),
                _cs_ban("198.51.100.21")]
        blotter_module._cache = (bans, [], time.monotonic())

        async def fail():
            raise AssertionError("warm cache must not scan the access log")

        async def no_enrich(ips, abuse_only_ips=None):
            return {}

        import web
        for module, attribute, value in (
            (blotter_module, "check_fail2ban_bans", fail),
            (web, "schedule_enrichment", lambda ips, abuse_only_ips=None: False),
            (web, "_suggest_asn_blocks", lambda rows: []),
            (web, "check_asn_blocks", lambda: []),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return TestClient(web.app)

    def test_api_bans_still_returns_html_ban_rows(self):
        client = self._warm()

        response = client.get("/api/bans")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"cf", "cs", "cs_total", "asn_blocks_html",
                                     "asn_suggestions_html"})
        self.assertEqual(body["cs_total"], 2)
        self.assertEqual(len(body["cf"]), 1)
        self.assertIn("np-blotter-item", body["cf"][0])
        self.assertIn("203.0.113.10", body["cf"][0])

    def test_api_cs_bans_still_pages_html_rows(self):
        client = self._warm()

        response = client.get("/api/cs-bans", params={"offset": 1})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["has_more"], False)
        self.assertEqual(len(body["rows"]), 1)
        self.assertIn("198.51.100.21", body["rows"][0])


class WiringTests(ReaderOpsTestCase):
    def setUp(self):
        super().setUp()
        self._set_blotter([])

    def test_router_is_included_in_web_app(self):
        import web

        client = TestClient(web.app)
        for path in ("/api/reader/current", "/api/reader/wire", "/api/reader/blotter",
                     "/api/reader/entertainment", "/api/reader/trends", "/api/reader/services",
                     "/api/reader/investigations"):
            self.assertNotEqual(client.get(path).status_code, 404, path)


if __name__ == "__main__":
    unittest.main()
