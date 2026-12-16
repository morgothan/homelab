import asyncio
import json
import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import config
import lib
import llm
import daily
from homelab_news.newsroom.coverage import (
    build_operational_alerts_article,
    issue_escalation_reason,
    select_news_issues,
)
from security import _fetch_loki_complete


class _LokiResponse:
    def __init__(self, values):
        self._values = values

    def raise_for_status(self):
        return None

    def json(self):
        result = []
        if self._values:
            result.append({"stream": {"job": "test"}, "values": self._values})
        return {"data": {"result": result}}


class _LokiClient:
    def __init__(self, values):
        self.values = values

    async def get(self, _url, params):
        start = int(params["start"])
        end = int(params["end"])
        limit = int(params["limit"])
        selected = [value for value in self.values if start <= int(value[0]) <= end][:limit]
        return _LokiResponse(selected)


class _TimeoutClient:
    def __init__(self, failures=1):
        self.calls = 0
        self.failures = failures

    async def get(self, _url, params):
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx.ReadTimeout("simulated timeout")
        return _LokiResponse([])


class _StatusClient:
    def __init__(self, status_code, failures=1):
        self.calls = 0
        self.status_code = status_code
        self.failures = failures

    async def get(self, _url, params):
        self.calls += 1
        if self.calls <= self.failures:
            return httpx.Response(self.status_code, request=httpx.Request("GET", "http://loki/test"))
        return _LokiResponse([])


class _ConnectErrorClient:
    async def get(self, _url, params):
        raise httpx.ConnectError("simulated connection failure")


class LokiCollectionTests(unittest.TestCase):
    def test_saturated_windows_are_split_without_boundary_loss(self):
        values = [[str(timestamp), f"error {timestamp}"] for timestamp in range(1, 8)]
        entries, metadata = asyncio.run(_fetch_loki_complete(
            _LokiClient(values), "query", 1, 7, page_size=3,
        ))
        self.assertEqual([int(entry[1]) for entry in entries], list(range(1, 8)))
        self.assertEqual(len({(entry[1], entry[2]) for entry in entries}), 7)
        self.assertTrue(metadata["collection_complete"])
        self.assertGreater(metadata["split_windows"], 0)

    def test_irreducible_saturated_timestamp_is_reported_incomplete(self):
        values = [["5", f"error {number}"] for number in range(4)]
        entries, metadata = asyncio.run(_fetch_loki_complete(
            _LokiClient(values), "query", 5, 5, page_size=3,
        ))
        self.assertEqual(len(entries), 3)
        self.assertFalse(metadata["collection_complete"])
        self.assertEqual(metadata["truncated_slices"], [{"start_ns": 5, "end_ns": 5}])

    def test_timeout_slice_is_split_and_recovered(self):
        client = _TimeoutClient(failures=1)
        entries, metadata = asyncio.run(_fetch_loki_complete(
            client, "query", 0, 10_000_000_000, page_size=3, max_error_splits=3,
        ))
        self.assertEqual(entries, [])
        self.assertTrue(metadata["collection_complete"])
        self.assertEqual(metadata["error_splits"], 1)
        self.assertEqual(metadata["truncated_slices"], [])
        self.assertEqual(metadata["errors"], [])

    def test_persistent_timeout_is_bounded_and_reported_incomplete(self):
        client = _TimeoutClient(failures=99)
        entries, metadata = asyncio.run(_fetch_loki_complete(
            client, "query", 0, 10_000_000_000, page_size=3, max_error_splits=2,
        ))
        self.assertEqual(entries, [])
        self.assertFalse(metadata["collection_complete"])
        self.assertEqual(metadata["error_splits"], 2)
        self.assertTrue(metadata["truncated_slices"])
        self.assertTrue(metadata["errors"])
        self.assertLessEqual(client.calls, 6)

    def test_http_500_slice_is_split_and_recovered(self):
        client = _StatusClient(500, failures=1)
        entries, metadata = asyncio.run(_fetch_loki_complete(
            client, "query", 0, 10_000_000_000, page_size=3, max_error_splits=3,
        ))
        self.assertEqual(entries, [])
        self.assertTrue(metadata["collection_complete"])
        self.assertEqual(metadata["error_splits"], 1)

    def test_non_retryable_error_is_not_split(self):
        client = _ConnectErrorClient()
        entries, metadata = asyncio.run(_fetch_loki_complete(
            client, "query", 0, 10_000_000_000, page_size=3, max_error_splits=3,
        ))
        self.assertEqual(entries, [])
        self.assertFalse(metadata["collection_complete"])
        self.assertEqual(metadata["error_splits"], 0)
        self.assertEqual(len(metadata["truncated_slices"]), 1)


class IssueCoverageTests(unittest.TestCase):
    def test_escalations_survive_noisy_top_five_and_receive_coverage(self):
        issues = [
            {"source": f"noise-{number}", "level": "error", "count": 1000 - number,
             "message": "routine request failed"}
            for number in range(8)
        ]
        backup = {"source": "pve", "level": "error", "count": 1,
                  "message": "ERROR: Backup of VM 109 failed"}
        disk = {"source": "host", "level": "error", "count": 1,
                "message": "I/O error, dev mmcblk0, sector 42"}
        issues.extend([backup, disk])

        selected = select_news_issues(issues, limit=5)
        article = build_operational_alerts_article(issues)

        self.assertIn(backup, selected)
        self.assertIn(disk, selected)
        self.assertTrue(backup["selected_for_news"])
        self.assertEqual(backup["article_coverage"], "deterministic operational alerts")
        self.assertIn("backup failure", article["blurb"])
        self.assertIn("storage I/O error", article["blurb"])

    def test_operational_alert_blurb_is_not_clipped(self):
        issues = [
            {"source": chr(97 + i) * 80, "level": "error", "count": 1, "message": msg}
            for i, msg in enumerate([
                "ERROR: Backup of VM 109 failed",
                "I/O error, dev mmcblk0, sector 42",
                "kernel panic: fatal error",
                "certificate expired",
                "loki collection incomplete",
            ])
        ]
        article = build_operational_alerts_article(issues)
        self.assertGreater(len(article["blurb"]), 600)
        self.assertIn("log collection incomplete", article["blurb"])
        self.assertTrue(article["blurb"].endswith("."))

    def test_high_volume_warning_beats_error_only_ranking(self):
        warning = {"source": "ap", "level": "warn", "count": 1566,
                   "message": "ntpd: send failed: Network unreachable"}
        selected = select_news_issues([
            {"source": f"service-{number}", "level": "error", "count": 1,
             "message": "ordinary error"}
            for number in range(10)
        ] + [warning], limit=5)
        self.assertIn(warning, selected)
        # A single daemon spamming "network unreachable" is a stuck daemon on one
        # host, not an outage — it still escalates, but with an honestly scoped label.
        self.assertIn("NTP time-sync failures on one host", warning["selection_reason"])

    def test_broad_network_unreachable_still_escalates_as_outage(self):
        warning = {"source": "gateway", "level": "warn", "count": 40,
                   "message": "route add failed: Network is unreachable"}
        selected = select_news_issues([warning], limit=5)
        self.assertIn(warning, selected)
        self.assertIn("sustained network outage", warning["selection_reason"])

    def test_known_benign_noise_does_not_consume_selection_slots(self):
        noise = {"source": "edge", "level": "error", "count": 5000,
                 "message": "Process stime is unknown (not an error); failed to parse"}
        useful = {"source": "dns", "level": "error", "count": 2,
                  "message": "upstream lookup failed"}
        self.assertEqual(select_news_issues([noise, useful], limit=1), [useful])

    def test_grafana_session_rotation_is_not_selected(self):
        noise = {
            "source": "grafana",
            "level": "warn",
            "count": 65,
            "message": (
                'Failed to authenticate request client=auth.client.session '
                'error="[session.token.rotate] token needs to be rotated"'
            ),
        }

        self.assertEqual(select_news_issues([noise]), [])
        self.assertFalse(noise["selected_for_news"])

    def test_fwupd_no_upgrade_warnings_are_not_selected(self):
        issues = [
            {"source": host, "level": "error", "count": 1,
             "message": f'WRN No upgrades detected for this device error="{detail}" current_version=2025'}
            for host, detail in (
                ("compute-a.example.invalid", "Device is not updatable"),
                ("compute-b.example.invalid", "current version is 2025: 2025=same"),
                ("compute-b.example.invalid", "No releases found"),
            )
        ]
        self.assertEqual(select_news_issues(issues), [])
        self.assertTrue(all(not issue["selected_for_news"] for issue in issues))

    def test_nvrm_fallback_is_not_escalated_as_process_crash(self):
        nvrm = {
            "source": "nas",
            "level": "error",
            "count": 6,
            "message": (
                "NVRM: nvCheckOkFailedNoLog: Check failed: Out of memory "
                "[NV_ERR_NO_MEMORY] (0x00000051) returned from "
                "_memdescAllocInternal(pMemDesc) @ mem_desc.c:1359"
            ),
        }
        self.assertIsNone(issue_escalation_reason(nvrm))
        self.assertEqual(select_news_issues([nvrm]), [])

    def test_real_oom_kill_still_escalates_as_process_crash(self):
        oom = {
            "source": "host",
            "level": "error",
            "count": 1,
            "message": "Out of memory: Killed process 12345 (python3)",
        }
        self.assertEqual(issue_escalation_reason(oom), "process crash")

    def test_manual_stop_restart_cancel_warning_is_not_selected(self):
        noise = {
            "source": "nas",
            "level": "warning",
            "count": 4,
            "message": (
                'time="..." level=warning msg="ShouldRestart failed, container '
                'will not be restarted" container=abc error="restart canceled" '
                'hasBeenManuallyStopped=true'
            ),
        }
        self.assertEqual(select_news_issues([noise]), [])


class DailyArchiveTests(unittest.TestCase):
    def test_empty_newspaper_still_archives_operational_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            today_path = os.path.join(tmp, "today.json")
            archive_dir = os.path.join(tmp, "archive")
            with open(today_path, "w", encoding="utf-8") as destination:
                json.dump({
                    "newspaper": [],
                    "loki_issues": [{"source": "pve"}],
                    "capabilities": {"loki": {"enabled": True}},
                    "configuration": {"features": {"loki": True}},
                }, destination)
            with patch.object(daily, "TODAY_FILE", today_path), \
                 patch.object(daily, "ARCHIVE_DIR", archive_dir), \
                 patch.object(daily, "ARCHIVE_INDEX", os.path.join(archive_dir, "index.json")):
                record = daily.snapshot("2026-08-27")
            self.assertEqual(record["newspaper"], [])
            self.assertEqual(record["generation_status"], "empty")
            self.assertTrue(record["capabilities"]["loki"]["enabled"])
            self.assertTrue(record["configuration"]["features"]["loki"])
            self.assertTrue(os.path.exists(os.path.join(archive_dir, "2026-08-27.json")))


class OperationalAlertFallbackTests(unittest.TestCase):
    """Regression coverage for the 2026-10-06 'Mystery Host' incident: a total LLM
    outage must be reported as a failed generation, not masked as a successful one
    just because a deterministic operational_alert was available as a fallback."""

    def test_llm_failure_returns_none_even_with_operational_alert(self):
        alert = {"headline": "1 Operational Alert", "blurb": "x", "section": "City Hall",
                  "source": "deterministic-operational-alerts"}
        with (
            # generate_newspaper dispatches through llm.complete, so the failure
            # seam lives on llm.httpx (the lib.httpx copy is no longer used).
            patch.object(llm, "httpx") as mock_httpx,
            patch.object(lib, "hindsight_recall", AsyncMock(return_value="")),
        ):
            mock_httpx.AsyncClient.return_value.__aenter__.return_value.post = AsyncMock(
                side_effect=ConnectionError("All connection attempts failed"))
            result = asyncio.run(lib.generate_newspaper(
                docker_issues=[], loki_issues=[], update_hosts={}, unhealthy_names=[],
                operational_alert=alert,
            ))
        self.assertIsNone(result)

    def test_run_news_cycle_merges_fresh_alert_into_preserved_edition_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "today.json")
            previous = {
                "built_at": "2026-08-14T12:00:00+00:00",
                "generation_status": "ok",
                "newspaper": [
                    {"headline": "Stale alert", "blurb": "old", "section": "City Hall",
                     "source": "deterministic-operational-alerts"},
                    {"headline": "Unrelated story", "blurb": "still good", "section": "Weather"},
                ],
            }
            with open(target, "w") as f:
                json.dump(previous, f)

            loki_issue = {"source": "unidentified host (reported as 'localhost')", "level": "error",
                          "message": "Buffer I/O error on dev mmcblk0p2, logical block 123", "count": 10}
            empty = AsyncMock(return_value=[])
            checks = {
                "check_docker_logs": empty,
                "check_loki": AsyncMock(return_value=[loki_issue]),
                "check_fail2ban_bans": AsyncMock(return_value=([], [])),
                "check_prometheus": AsyncMock(return_value={}),
                "check_kopia": AsyncMock(return_value={}),
                "check_beszel": AsyncMock(return_value={}),
                "check_oom": AsyncMock(return_value={}),
                "check_plex": AsyncMock(return_value={}),
                "fetch_recent_media": AsyncMock(return_value=[]),
                "get_container_status_async": AsyncMock(return_value=([], [], 0)),
                "llm_analysis": AsyncMock(return_value=None),
                "hindsight_targeted_recall": AsyncMock(return_value=""),
                "generate_newspaper": AsyncMock(return_value=None),  # simulated total LLM outage
            }
            with (
                patch.multiple(lib, **checks),
                patch.object(lib, "UPDATES_FILE", target + ".updates"),
                patch.object(config, "NEWSROOM_DB", target + ".db"),
                patch.object(config, "EVENT_LEDGER_FILE", target + ".events"),
                patch.object(lib, "UPDATE_DETECTION_STATE_FILE", target + ".update_state"),
            ):
                asyncio.run(lib.run_news_cycle(datetime.now(timezone.utc), target))

            with open(target) as f:
                result = json.load(f)
            self.assertEqual(result["generation_status"], "stale")
            self.assertEqual(result["built_at"], previous["built_at"])
            # the unrelated preserved story must survive untouched
            self.assertIn({"headline": "Unrelated story", "blurb": "still good", "section": "Weather"},
                          result["newspaper"])
            # the stale alert must be replaced by exactly one fresh one, not duplicated
            alerts = [a for a in result["newspaper"] if a.get("source") == "deterministic-operational-alerts"]
            self.assertEqual(len(alerts), 1)
            self.assertNotEqual(alerts[0]["headline"], "Stale alert")


class MemoryKillPromptTests(unittest.TestCase):
    def test_oom_alert_and_interpretation_guide_reach_the_prompt(self):
        captured = {}

        async def fake_generate_articles(messages, **kwargs):
            captured["messages"] = messages
            return [{"headline": "Kernel kills one process", "blurb": "x", "section": "Weather"}]

        with (
            patch.object(lib, "generate_articles", fake_generate_articles),
            patch.object(lib, "hindsight_recall", AsyncMock(return_value="")),
            patch.object(lib, "_load_context", return_value=""),
        ):
            result = asyncio.run(lib.generate_newspaper(
                docker_issues=[], loki_issues=[], update_hosts={}, unhealthy_names=[],
                oom={
                    "alerts": ["KERNEL OOM KILL: node-a.example.invalid:9100 — 1 process(es) killed"],
                    "info": [],
                },
            ))
        self.assertEqual(result[0]["headline"], "Kernel kills one process")
        prompt = "\n".join(message["content"] for message in captured["messages"])
        self.assertIn("KERNEL OOM KILL: node-a.example.invalid:9100", prompt)
        self.assertIn("MEMORY-KILL INTERPRETATION GUIDE", prompt)
        self.assertIn("actually killed a process", prompt)


class ConcisePromptTests(unittest.TestCase):
    def test_newspaper_prompt_uses_full_analysis_and_asks_for_concise_prose(self):
        captured = {}

        async def fake_generate_articles(messages, **kwargs):
            captured["messages"] = messages
            return []

        long_analysis = "A" * 500
        hosts = {"host.example.invalid": {"results": [{
            "status": "update_available", "container": "mealie", "image": "mealie:latest",
            "new_version": "v3.2", "changelog_analysis": long_analysis,
        }]}}
        with patch.object(lib, "generate_articles", fake_generate_articles), \
             patch.object(lib, "hindsight_recall", AsyncMock(return_value="")), \
             patch.object(lib, "_load_context", return_value=""):
            asyncio.run(lib.generate_newspaper(
                docker_issues=[], loki_issues=[], update_hosts=hosts, unhealthy_names=[],
            ))
        prompt = "\n".join(message["content"] for message in captured["messages"])
        self.assertIn(long_analysis, prompt)
        self.assertIn("concise", prompt.lower())

    def test_periodic_prompt_uses_full_article_prose_and_asks_for_concise_prose(self):
        captured = {}

        async def fake_generate_articles(messages, **kwargs):
            captured["messages"] = messages
            return []

        long_blurb = "B" * 500
        entries = [{"period": "2026-12-15", "articles": [
            {"headline": "H" * 250, "blurb": long_blurb},
        ]}]
        with patch.object(lib, "generate_articles", fake_generate_articles), \
             patch.object(lib, "_load_context", return_value=""):
            asyncio.run(lib.generate_periodic_summary("week", "Dec 15 2026", entries))
        prompt = "\n".join(message["content"] for message in captured["messages"])
        self.assertIn("H" * 250, prompt)
        self.assertIn(long_blurb, prompt)
        self.assertIn("concise", prompt.lower())


class NewsCyclePersistenceTests(unittest.TestCase):
    def _run_cycle(self, target_file: str, generated_articles, oom=None):
        empty = AsyncMock(return_value=[])
        generate = AsyncMock(return_value=generated_articles)
        checks = {
            "check_docker_logs": empty,
            "check_loki": empty,
            "check_fail2ban_bans": AsyncMock(return_value=([], [])),
            "check_prometheus": AsyncMock(return_value={}),
            "check_kopia": AsyncMock(return_value={}),
            "check_beszel": AsyncMock(return_value={}),
            "check_oom": AsyncMock(return_value=oom or {}),
            "check_plex": AsyncMock(return_value={}),
            "fetch_recent_media": AsyncMock(return_value=[]),
            "get_container_status_async": AsyncMock(return_value=([], [], 0)),
            "llm_analysis": AsyncMock(return_value=None),
            "hindsight_targeted_recall": AsyncMock(return_value=""),
            "generate_newspaper": generate,
            "attach_charts": AsyncMock(),
        }
        with (
            patch.multiple(lib, **checks),
            patch.object(lib, "UPDATES_FILE", target_file + ".updates"),
            patch.object(config, "NEWSROOM_DB", target_file + ".db"),
            patch.object(config, "EVENT_LEDGER_FILE", target_file + ".events"),
            patch.object(lib, "UPDATE_DETECTION_STATE_FILE", target_file + ".update_state"),
        ):
            asyncio.run(lib.run_news_cycle(datetime.now(timezone.utc), target_file))
        return generate

    def test_edition_key_follows_the_edition_not_the_clock(self):
        # 23:50 ET on Dec 8 is already Dec 9 in UTC, and the build may finish on Dec 9 ET.
        since = datetime(2026, 12, 9, 4, 50, tzinfo=timezone.utc)
        self.assertEqual(lib._edition_key(since, lib.TODAY_FILE), "2026-12-08")
        self.assertEqual(lib._edition_key(since, "/data/rolling.json"), "rolling")

    def _run_image_cycle(self, generated, *, today=True, prometheus=True):
        """Run a cycle with stub producers; return (saved edition, poster mock, chart mock)."""
        events = [{"subject": "Movie (2026)", "media": {"mediaType": "movie"}}]
        card = {"headline": "1 New Library Addition", "blurb": "",
                "section": "Arts & Entertainment", "source": "seerr-library-additions"}

        async def add_poster(articles, media_events):
            next(a for a in articles if a.get("source") == card["source"])["image"] = "/images/p.jpg"

        async def add_chart(articles, edition):
            articles[0]["image"] = f"/images/{edition}.svg"

        poster, chart = AsyncMock(side_effect=add_poster), AsyncMock(side_effect=add_chart)
        features = SimpleNamespace(**{**{name: False for name in (
            "loki", "docker", "security", "backups", "host_monitoring", "updates",
            "trend_intelligence", "investigations")}, "media": True, "prometheus": prometheus})
        settings = SimpleNamespace(features=features, public_dict=lambda: {})
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "edition.json")
            with open(target, "w") as f:
                json.dump({"newspaper": [{"headline": "Existing", "blurb": "", "section": "Weather",
                                          "image": "/images/old.svg"}]}, f)
            with (
                patch.multiple(
                    lib, APP_SETTINGS=settings, attach_poster=poster, attach_charts=chart,
                    TODAY_FILE=target if today else target + ".today",
                    UPDATES_FILE=target + ".updates",
                    UPDATE_DETECTION_STATE_FILE=target + ".state",
                    check_prometheus=AsyncMock(return_value={}),
                    check_plex=AsyncMock(return_value={}),
                    fetch_recent_media=AsyncMock(return_value=events),
                    merge_library_additions=lambda articles, _events: [*articles, dict(card)],
                    get_container_status_async=AsyncMock(return_value=([], [], 0)),
                    llm_analysis=AsyncMock(return_value=None),
                    hindsight_targeted_recall=AsyncMock(return_value=""),
                    generate_newspaper=AsyncMock(return_value=generated),
                ),
                patch.object(config, "NEWSROOM_DB", target + ".db"),
                patch.object(config, "EVENT_LEDGER_FILE", target + ".events"),
            ):
                # 23:50 ET on Dec 8, so the edition date differs from the UTC date.
                asyncio.run(lib.run_news_cycle(
                    datetime(2026, 12, 9, 4, 50, tzinfo=timezone.utc), target))
            with open(target) as f:
                result = json.load(f)
        if poster.await_args:
            self.assertEqual(poster.await_args.args[1], events)
        return result, poster, chart

    def test_new_edition_is_saved_with_its_poster_and_charts(self):
        for today, edition in ((True, "2026-12-08"), (False, "rolling")):
            with self.subTest(edition):
                result, poster, chart = self._run_image_cycle(
                    [{"headline": "Fresh", "blurb": "", "section": "Weather"}], today=today)
                self.assertEqual([a.get("image") for a in result["newspaper"]],
                                 [f"/images/{edition}.svg", "/images/p.jpg"])
                poster.assert_awaited_once()
                chart.assert_awaited_once()

    def test_preserved_edition_gets_a_poster_but_keeps_its_charts(self):
        result, _, chart = self._run_image_cycle(None)
        self.assertEqual([a.get("image") for a in result["newspaper"]],
                         ["/images/old.svg", "/images/p.jpg"])
        chart.assert_not_awaited()

    def test_disabled_prometheus_draws_no_charts(self):
        _, poster, chart = self._run_image_cycle(
            [{"headline": "Fresh", "blurb": "", "section": "Weather"}], prometheus=False)
        poster.assert_awaited_once()
        chart.assert_not_awaited()

    def test_oom_events_are_passed_to_newspaper(self):
        oom = {
            "alerts": ["KERNEL OOM KILL: node-a.example.invalid:9100 — 1 process(es) killed"],
            "info": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "today.json")
            generate = self._run_cycle(
                target,
                [{"headline": "Kernel kills one process", "blurb": "x", "section": "Weather"}],
                oom=oom,
            )
        self.assertEqual(generate.await_args.kwargs["oom"], oom)

    def test_failed_generation_preserves_last_successful_edition(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "today.json")
            previous = {
                "built_at": "2026-08-14T12:00:00+00:00",
                "generation_status": "ok",
                "newspaper": [{"headline": "Existing", "blurb": "Still useful", "section": "City Hall"}],
            }
            with open(target, "w") as f:
                json.dump(previous, f)

            with self.assertLogs(logging.getLogger("lib"), level="WARNING"):
                self._run_cycle(target, None)

            with open(target) as f:
                result = json.load(f)
            self.assertEqual(result["newspaper"], previous["newspaper"])
            self.assertEqual(result["built_at"], previous["built_at"])
            self.assertEqual(result["generation_status"], "stale")
            self.assertIn("last_attempt_at", result)

    def test_successful_generation_replaces_edition_and_clears_stale_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "rolling.json")
            with open(target, "w") as f:
                json.dump({
                    "built_at": "2026-08-14T12:00:00+00:00",
                    "generation_status": "stale",
                    "generation_error": "LLM generation unavailable",
                    "newspaper": [{"headline": "Old", "blurb": "Old", "section": "City Hall"}],
                }, f)
            fresh = [{"headline": "Fresh", "blurb": "New", "section": "City Hall"}]

            self._run_cycle(target, fresh)

            with open(target) as f:
                result = json.load(f)
            self.assertEqual(result["newspaper"], fresh)
            self.assertEqual(result["generation_status"], "ok")
            self.assertTrue(result["loki_collection"]["collection_complete"])
            self.assertNotIn("generation_error", result)
            self.assertNotEqual(result["built_at"], "2026-08-14T12:00:00+00:00")

    def test_store_failures_do_not_abort_the_cycle(self):
        # A locked/full newsroom db must not throw away the cycle's finished LLM work.
        import correlations
        import hindsight
        import investigations

        report = {"id": "r1", "headline": "Resolver Agent Failed", "finding": "Cause A."}
        locked = sqlite3.OperationalError("database is locked")
        investigate = AsyncMock(return_value=[report])
        retain = AsyncMock()
        fresh = [{"headline": "Fresh", "blurb": "New", "section": "City Hall"}]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(correlations, "append_events", side_effect=locked), \
                patch.object(investigations, "investigate_edition", investigate), \
                patch.object(investigations, "persist_investigations", side_effect=locked), \
                patch.object(hindsight, "hindsight_retain_investigations", retain):
            target = os.path.join(tmp, "today.json")
            with self.assertLogs(logging.getLogger("lib"), level="ERROR") as logs:
                self._run_cycle(target, fresh)
            with open(target) as f:
                result = json.load(f)

        self.assertEqual(result["newspaper"], fresh)
        self.assertEqual(result["generation_status"], "ok")
        self.assertEqual(result["investigations"], [report])
        self.assertEqual(investigate.await_args.kwargs["events"], [])  # cycle events only
        retain.assert_not_awaited()
        messages = "\n".join(logs.output)
        self.assertIn("Event ledger append failed", messages)
        self.assertIn("Investigation archive write failed", messages)

    def test_disabled_features_do_not_call_optional_collectors(self):
        names = (
            "loki", "docker", "security", "prometheus", "backups",
            "host_monitoring", "media", "updates", "trend_intelligence",
        )
        settings = SimpleNamespace(
            features=SimpleNamespace(**{name: False for name in names}),
            public_dict=lambda: {"features": {name: False for name in names}},
        )
        forbidden = AsyncMock(side_effect=AssertionError("disabled collector called"))
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "today.json")
            with (
                patch.object(lib, "APP_SETTINGS", settings),
                patch.multiple(
                    lib,
                    check_docker_logs=forbidden,
                    check_loki=forbidden,
                    check_fail2ban_bans=forbidden,
                    check_prometheus=forbidden,
                    check_kopia=forbidden,
                    check_beszel=forbidden,
                    check_oom=forbidden,
                    check_plex=forbidden,
                    fetch_recent_media=forbidden,
                    get_container_status_async=AsyncMock(return_value=([], [], 0)),
                    llm_analysis=AsyncMock(return_value=None),
                    hindsight_targeted_recall=AsyncMock(return_value=""),
                    generate_newspaper=AsyncMock(return_value=[]),
                ),
                patch.object(lib, "UPDATES_FILE", os.path.join(tmp, "updates.json")),
                patch.object(config, "NEWSROOM_DB", os.path.join(tmp, "newsroom.db")),
                patch.object(config, "EVENT_LEDGER_FILE", os.path.join(tmp, "events.json")),
                patch.object(lib, "UPDATE_DETECTION_STATE_FILE", os.path.join(tmp, "state.json")),
            ):
                asyncio.run(lib.run_news_cycle(datetime.now(timezone.utc), target))
            with open(target, encoding="utf-8") as source:
                result = json.load(source)
        self.assertTrue(result["loki_collection"]["disabled"])
        self.assertFalse(result["capabilities"]["media"]["enabled"])


def _frozen_datetime(moment):
    """Return a datetime class whose now() is frozen to MOMENT."""
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return moment.astimezone(timezone.utc).replace(tzinfo=None)
            return moment.astimezone(tz)
    return FrozenDatetime


class LibraryAdditionsWindowTests(unittest.TestCase):
    def _run_cycle(self, since, target_file, now):
        empty = AsyncMock(return_value=[])
        fetch = AsyncMock(return_value=[])
        checks = {
            "check_docker_logs": empty,
            "check_loki": empty,
            "check_fail2ban_bans": AsyncMock(return_value=([], [])),
            "check_prometheus": AsyncMock(return_value={}),
            "check_kopia": AsyncMock(return_value={}),
            "check_beszel": AsyncMock(return_value={}),
            "check_oom": AsyncMock(return_value={}),
            "check_plex": AsyncMock(return_value={}),
            "fetch_recent_media": fetch,
            "get_container_status_async": AsyncMock(return_value=([], [], 0)),
            "llm_analysis": AsyncMock(return_value=None),
            "hindsight_targeted_recall": AsyncMock(return_value=""),
            "generate_newspaper": AsyncMock(return_value=[]),
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "edition.json")
            with (
                patch.multiple(lib, **checks),
                patch.object(lib, "datetime", _frozen_datetime(now)),
                patch.object(lib, "UPDATES_FILE", target + ".updates"),
                patch.object(lib, "UPDATE_DETECTION_STATE_FILE", target + ".state"),
                patch.object(config, "NEWSROOM_DB", target + ".db"),
                patch.object(config, "EVENT_LEDGER_FILE", target + ".events"),
            ):
                asyncio.run(lib.run_news_cycle(since, target_file))
        return fetch

    def test_winter_window_starts_at_local_midnight_in_utc(self):
        now = datetime(2026, 12, 10, 20, 4, tzinfo=timezone.utc)  # 15:04 EST
        fetch = self._run_cycle(now, "/data/today.json", now)
        self.assertEqual(fetch.await_args.args[0],
                         datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc))

    def test_summer_window_starts_at_local_midnight_in_utc(self):
        now = datetime(2026, 7, 15, 16, 4, tzinfo=timezone.utc)  # 12:04 EDT
        fetch = self._run_cycle(now, "/data/today.json", now)
        self.assertEqual(fetch.await_args.args[0],
                         datetime(2026, 7, 15, 4, 0, tzinfo=timezone.utc))

    def test_rolling_edition_ignores_its_previous_day_since(self):
        now = datetime(2026, 12, 10, 20, 4, tzinfo=timezone.utc)  # 15:04 EST
        since = datetime(2026, 12, 9, 20, 4, tzinfo=timezone.utc)  # previous day
        fetch = self._run_cycle(since, "/data/rolling.json", now)
        self.assertEqual(fetch.await_args.args[0],
                         datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc))

    def test_midnight_close_out_keeps_the_previous_day(self):
        now = datetime(2026, 12, 11, 5, 0, 30, tzinfo=timezone.utc)  # 00:00:30 EST
        since = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)  # 12-10 midnight
        fetch = self._run_cycle(since, lib.TODAY_FILE, now)
        self.assertEqual(fetch.await_args.args[0], since)


class TodayEditionSinceTests(unittest.TestCase):
    def test_midnight_tick_closes_out_the_previous_day(self):
        import today
        et = today._ET
        self.assertEqual(today.edition_since(datetime(2026, 12, 11, 0, 0, 0, tzinfo=et)),
                         datetime(2026, 12, 10, tzinfo=et))
        self.assertEqual(today.edition_since(datetime(2026, 12, 11, 1, 0, 0, tzinfo=et)),
                         datetime(2026, 12, 11, tzinfo=et))


if __name__ == "__main__":
    unittest.main()
