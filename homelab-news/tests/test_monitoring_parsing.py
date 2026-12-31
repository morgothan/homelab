"""Prometheus-derived checks and earlyoom journal parsing."""

import json
import logging
import os
import sys
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from homelab_news.collectors import monitoring


class ScalarHelperTests(unittest.TestCase):
    def test_numeric_or_zero(self):
        self.assertEqual(monitoring._numeric_or_zero("12.5"), 12.5)
        self.assertEqual(monitoring._numeric_or_zero(3), 3.0)
        for bad in (None, "", "abc", [], 0):
            self.assertEqual(monitoring._numeric_or_zero(bad), 0.0)

    def test_prom_val(self):
        self.assertEqual(monitoring._prom_val([{"value": [1, "0.75"]}]), 0.75)
        self.assertEqual(monitoring._prom_val([]), 0.0)
        self.assertEqual(monitoring._prom_val([], default=9.0), 9.0)
        self.assertEqual(monitoring._prom_val([{"value": [1]}], default=2.0), 2.0)
        self.assertEqual(monitoring._prom_val([{}], default=2.0), 2.0)
        self.assertEqual(monitoring._prom_val([{"value": [1, "NaNx"]}], default=4.0), 4.0)


class EarlyoomParsingTests(unittest.TestCase):
    KILL = ('2026-10-27T10:00:00+0000 host earlyoom[1]: sending SIGTERM to process 4321 '
            'uid 1000 "python3  worker": badness 800, VmRSS 5120 MiB')

    def test_real_line_with_noise(self):
        text = "\n".join([
            "-- Journal begins --",
            self.KILL,
            "2026-10-27T10:00:05+00:00 host earlyoom[1]: mem avail: 3000 of 120000 MiB (2 %)",
            '2026-10-27T10:01:00.123+00:00 host earlyoom[1]: sending SIGKILL to process 99 '
            'uid 0 "": badness 1, VmRSS 7 MiB',
            'no timestamp sending SIGTERM to process 1 uid 1 "x": badness 1, VmRSS 1 MiB',
        ])
        events = monitoring._parse_earlyoom_events(text)
        self.assertEqual(len(events), 2)
        first = datetime(2026, 10, 27, 10, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(events[0], (first, "SIGTERM", 4321, 1000, "python3 worker", 5120))
        self.assertEqual(events[1][1:], ("SIGKILL", 99, 0, "unknown", 7))
        self.assertAlmostEqual(events[1][0], first + 60.123, places=2)

    def test_empty(self):
        self.assertEqual(monitoring._parse_earlyoom_events(""), [])


def _vec(value, **metric):
    return {"metric": metric, "value": [0, str(value)]}


class PrometheusCheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        httpx_log = logging.getLogger("httpx")
        previous = httpx_log.level
        httpx_log.setLevel(logging.WARNING)  # keep mock-transport request lines out of test output
        self.addCleanup(httpx_log.setLevel, previous)

    def run_check(self, data, fail=()):
        """Run check_prometheus against canned {substring: [vectors]} responses."""
        def handler(request):
            query = request.url.params["query"]
            for needle in fail:
                if needle in query:
                    return httpx.Response(500)
            # longest needle first so 'adguard_queries_blocked' beats 'adguard_queries'
            for needle in sorted(data, key=len, reverse=True):
                if needle in query:
                    return httpx.Response(200, json={"status": "success", "data": {"result": data[needle]}})
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})

        real = httpx.AsyncClient
        factory = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)  # noqa: E731
        return patch.object(monitoring.httpx, "AsyncClient", factory)

    def _without_ups(self):
        return patch.object(monitoring, "_check_ups", AsyncMock(return_value=([], [])))

    async def test_alert_and_info_split(self):
        soon = time.time() + 3 * 86400
        later = time.time() + 10 * 86400
        data = {
            "nut_battery_charge": [_vec(0.4, ups="rack")],
            "nut_battery_runtime_seconds": [_vec(1200)],
            "nut_load": [_vec(0.35)],
            "node_filesystem_avail_bytes": [_vec(3e9, mountpoint="/"), _vec(10e9, mountpoint="/data"),
                                            _vec(500e9, mountpoint="/big")],
            "node_filesystem_size_bytes": [_vec(100e9, mountpoint="/"), _vec(100e9, mountpoint="/data"),
                                           _vec(1000e9, mountpoint="/big")],
            "traefik_tls_certs_not_after": [
                _vec(soon, cn="a.example.test", sans="a.example.test"),
                _vec(soon, cn="a.example.test", sans="a.example.test"),   # duplicate
                _vec(later, cn="b.example.test", sans="*.example.test"),
                _vec(time.time() + 60 * 86400, cn="fine.example.test"),
            ],
            "adguard_queries_blocked": [_vec(250000, server="http://dns.example.test")],
            "adguard_queries": [_vec(1000000, server="http://dns.example.test")],
            "adguard_protection_enabled": [_vec(0, server="dns2")],
            "sonarr_queue_count": [_vec(3)],
            "sonarr_queue_error": [_vec(2)],
            "sonarr_missing_episodes": [_vec(40)],
            "radarr_queue_count": [_vec(1)],
            "radarr_queue_error": [_vec(0)],
            "radarr_missing_movies": [_vec(5)],
        }
        with self.run_check(data):
            out = await monitoring.check_prometheus()
        alerts, info = out["alerts"], out["info"]
        self.assertIn("UPS WARNING: rack battery at 40%", alerts)
        self.assertTrue(any(a.startswith("DISK CRITICAL: /") for a in alerts))
        self.assertTrue(any(a.startswith("DISK WARNING: /data") for a in alerts))
        self.assertFalse(any("/big" in a for a in alerts))
        self.assertEqual(sum("a.example.test" in a for a in alerts), 1)
        self.assertTrue(any(a.startswith("CERT CRITICAL: a.example.test") for a in alerts))
        self.assertTrue(any(a.startswith("CERT WARNING: b.example.test (*.example.test)") for a in alerts))
        self.assertFalse(any("fine.example.test" in a for a in alerts))
        self.assertIn("ADGUARD CRITICAL: protection disabled on dns2", alerts)
        self.assertIn("Sonarr: 2 queue error(s)", alerts)
        self.assertFalse(any(a.startswith("Radarr") for a in alerts))
        self.assertIn("UPS (rack): battery 40%, runtime 20m, load 35%", info)
        self.assertTrue(any(i.startswith("Disk /big") for i in info))
        self.assertIn("AdGuard (dns.example.test): 1.0M lifetime queries, 25.0% blocked", info)
        self.assertIn("Sonarr: 3 downloads in queue, 2 errors, 40 missing episodes", info)
        self.assertIn("Radarr: 1 downloads in queue, 0 errors, 5 missing movies", info)

    async def test_ups_on_battery_and_low_battery(self):
        base = {"nut_battery_charge": [_vec(0.9, ups="u")], "nut_battery_runtime_seconds": [_vec(600)],
                "nut_load": [_vec(0.1)]}
        with self.run_check({**base, 'nut_ups_status{status="OB"}': [_vec(1)]}):
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"], ["UPS ON BATTERY: u running on battery power, 90% charge, 10m runtime remaining"])
        self.assertTrue(out["info"][0].startswith("UPS (u): ON BATTERY"))
        with self.run_check({**base, 'nut_ups_status{status="LB"}': [_vec(1)]}):
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"], ["UPS LOW BATTERY: u at 90%, 10m remaining"])

    async def test_failed_queries_yield_ups_telemetry_alert(self):
        with self.run_check({}, fail=("",)):
            out = await monitoring.check_prometheus()
        self.assertEqual(out["info"], [])
        self.assertEqual(len(out["alerts"]), 1)
        self.assertIn("UPS TELEMETRY UNAVAILABLE", out["alerts"][0])

    async def test_sub_check_exception_is_logged_not_fatal(self):
        data = {"sonarr_queue_count": [_vec(1)], "sonarr_queue_error": [_vec(0)],
                "sonarr_missing_episodes": [_vec(0)]}

        async def boom(client):
            raise RuntimeError("ups exploded")

        with self.run_check(data), patch.object(monitoring, "_check_ups", boom), \
             self.assertLogs(monitoring.log, level="WARNING"):
            out = await monitoring.check_prometheus()
        self.assertEqual(out["info"], ["Sonarr: 1 downloads in queue, 0 errors, 0 missing episodes"])

    async def test_backup_repos_healthy(self):
        now = time.time()
        km = lambda value, repo, name: _vec(value, repo=repo, name=name, provider="rsync.net")  # noqa: E731
        data = {
            "kopia_repo_metrics_timestamp_seconds": [_vec(now)],
            "kopia_repo_probe_success": [
                km(1, "rsync-main", "rsync.net main"),
                km(1, "gdrive", "Google Drive"),
            ],
            "kopia_repo_used_bytes": [
                km(90158000000, "rsync-main", "rsync.net main"),
                km(1686366362133, "gdrive", "Google Drive"),
            ],
            "kopia_repo_quota_bytes": [
                km(1000000000000, "rsync-main", "rsync.net main"),
                km(2203318222848, "gdrive", "Google Drive"),
            ],
            "kopia_repo_newest_snapshot_timestamp_seconds": [
                km(now - 3 * 3600, "rsync-main", "rsync.net main"),
            ],
            "kopia_repo_active_sources": [km(17, "rsync-main", "rsync.net main")],
            "kopia_repo_stale_sources": [km(0, "rsync-main", "rsync.net main")],
            "kopia_repo_snapshot_errors": [km(0, "rsync-main", "rsync.net main")],
        }
        with self.run_check(data), self._without_ups():
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"], [])
        self.assertEqual(out["info"], [
            "Offsite backup Google Drive: 1.69 TB of 2.20 TB used (77%), 517.0 GB free",
            "Offsite backup rsync.net main: 90.2 GB of 1.00 TB used (9%), 909.8 GB free, "
            "newest snapshot 3h ago, 17 sources",
        ])

    async def test_backup_repo_pct_thresholds(self):
        now = time.time()

        def data_for(used):
            return {
                "kopia_repo_metrics_timestamp_seconds": [_vec(now)],
                "kopia_repo_probe_success": [_vec(1, repo="rsync-main", name="rsync.net main")],
                "kopia_repo_used_bytes": [_vec(used, repo="rsync-main", name="rsync.net main")],
                "kopia_repo_quota_bytes": [_vec(10**12, repo="rsync-main", name="rsync.net main")],
            }

        cases = [
            (840_000_000_000, 84, None),
            (850_000_000_000, 85,
             "BACKUP REPO WARNING: rsync.net main at 85% of quota, 150.0 GB free"),
            (900_000_000_000, 90,
             "BACKUP REPO WARNING: rsync.net main at 90% of quota, 100.0 GB free"),
            (960_000_000_000, 96,
             "BACKUP REPO CRITICAL: rsync.net main at 96% of quota, 40.0 GB free"),
        ]
        for used, pct, expected in cases:
            with self.subTest(pct=pct):
                with self.run_check(data_for(used)), self._without_ups():
                    out = await monitoring.check_prometheus()
                if expected is None:
                    self.assertEqual(out["alerts"], [])
                else:
                    self.assertEqual(out["alerts"], [expected])
                self.assertIn(f"({pct}%)", out["info"][0])

    async def test_backup_repo_probe_failed_without_size(self):
        data = {
            "kopia_repo_metrics_timestamp_seconds": [_vec(time.time())],
            "kopia_repo_probe_success": [
                _vec(0, repo="rsync-main", name="rsync.net main"),
            ],
        }
        with self.run_check(data), self._without_ups():
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"],
                         ["BACKUP REPO WARNING: rsync.net main status check failed"])
        self.assertEqual(out["info"],
                         ["Offsite backup rsync.net main: status unavailable"])

    async def test_backup_repo_metrics_timestamp_stale(self):
        now = time.time()
        data = {
            "kopia_repo_metrics_timestamp_seconds": [_vec(now - 5 * 3600 - 60)],
            "kopia_repo_probe_success": [
                _vec(1, repo="gdrive", name="Google Drive"),
            ],
            "kopia_repo_used_bytes": [
                _vec(1686366362133, repo="gdrive", name="Google Drive"),
            ],
            "kopia_repo_quota_bytes": [
                _vec(2203318222848, repo="gdrive", name="Google Drive"),
            ],
        }
        with self.run_check(data), self._without_ups():
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"],
                         ["BACKUP REPO WARNING: repo status not collected for 5h"])
        self.assertIn(
            "Offsite backup Google Drive: 1.69 TB of 2.20 TB used (77%), 517.0 GB free",
            out["info"],
        )

    async def test_backup_repo_stale_sources_and_errors(self):
        now = time.time()
        data = {
            "kopia_repo_metrics_timestamp_seconds": [_vec(now)],
            "kopia_repo_probe_success": [_vec(1, repo="rsync-main", name="rsync.net main")],
            "kopia_repo_used_bytes": [_vec(90158000000, repo="rsync-main", name="rsync.net main")],
            "kopia_repo_quota_bytes": [_vec(1000000000000, repo="rsync-main", name="rsync.net main")],
            "kopia_repo_stale_sources": [_vec(2, repo="rsync-main", name="rsync.net main")],
            "kopia_repo_snapshot_errors": [_vec(3, repo="rsync-main", name="rsync.net main")],
        }
        with self.run_check(data), self._without_ups():
            out = await monitoring.check_prometheus()
        self.assertEqual(out["alerts"], [
            "BACKUP REPO WARNING: rsync.net main: 2 source(s) without a snapshot in 36h",
            "BACKUP REPO WARNING: rsync.net main: 3 file error(s) in latest snapshots",
        ])

    async def test_no_kopia_metrics_yields_no_backup_lines(self):
        with self.run_check({}), self._without_ups():
            out = await monitoring.check_prometheus()
        self.assertEqual(out, {"alerts": [], "info": []})

    def test_fmt_bytes_boundaries(self):
        self.assertEqual(monitoring._fmt_bytes(0), "0.0 GB")
        self.assertEqual(monitoring._fmt_bytes(90_158_000_000), "90.2 GB")
        self.assertEqual(monitoring._fmt_bytes(999_999_999_999), "1000.0 GB")
        self.assertEqual(monitoring._fmt_bytes(1_000_000_000_000), "1.00 TB")
        self.assertEqual(monitoring._fmt_bytes(2_203_318_222_848), "2.20 TB")

    def test_fmt_age_boundaries(self):
        self.assertEqual(monitoring._fmt_age(0), "0m")
        self.assertEqual(monitoring._fmt_age(119 * 60), "119m")
        self.assertEqual(monitoring._fmt_age(2 * 3600), "2h")
        self.assertEqual(monitoring._fmt_age(47 * 3600 + 59 * 60), "47h")
        self.assertEqual(monitoring._fmt_age(48 * 3600), "2d")
        self.assertEqual(monitoring._fmt_age(3 * 86400 + 5), "3d")


if __name__ == "__main__":
    unittest.main()
