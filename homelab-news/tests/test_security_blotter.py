"""Blotter parsing: access-log hits, probes, CrowdSec merge, bans, ASN blocks."""

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import security

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _line(status, path="/x", ip="203.0.113.5", ts=None):
    ts = ts or NOW
    return json.dumps({
        "DownstreamStatus": status, "RequestPath": path,
        "ClientHost": ip, "StartUTC": ts.isoformat().replace("+00:00", "Z"),
    }, separators=(",", ":"))


class ParseAccessLogTests(unittest.TestCase):
    cutoff = NOW - timedelta(hours=26)

    def parse(self, *lines):
        return security._parse_access_log_hits("\n".join(lines), self.cutoff)

    def test_403_kept(self):
        hits = self.parse(_line(403, "/.env"))
        self.assertEqual([p for _, p in hits["203.0.113.5"]], ["/.env"])

    def test_401_only_on_auth_endpoint(self):
        hits = self.parse(_line(401, "/api/firstfactor"), _line(401, "/foo", ip="203.0.113.6"))
        self.assertIn("203.0.113.5", hits)
        self.assertNotIn("203.0.113.6", hits)

    def test_old_entry_dropped(self):
        old = NOW - timedelta(hours=40)
        self.assertEqual(self.parse(_line(403, ts=old)), {})

    def test_non_json_and_allowlisted_dropped(self):
        raw = ['"DownstreamStatus":403 not json', _line(403, ip="10.0.0.9"), _line(200)]
        self.assertEqual(self.parse(*raw), {})

    def test_missing_host_or_bad_timestamp_dropped(self):
        bad_ts = json.dumps({"DownstreamStatus": 403, "RequestPath": "/a",
                             "ClientHost": "203.0.113.5", "StartUTC": "garbage"}, separators=(",", ":"))
        no_host = json.dumps({"DownstreamStatus": 403, "RequestPath": "/a", "StartUTC": "x"}, separators=(",", ":"))
        self.assertEqual(self.parse(bad_ts, no_host), {})

    def test_extract_real_ip_takes_last_public(self):
        self.assertEqual(security._extract_real_ip("127.0.0.1,198.51.100.7"), "198.51.100.7")
        self.assertEqual(security._extract_real_ip("10.0.0.1,10.0.0.2"), "10.0.0.1")
        self.assertEqual(security._extract_real_ip("198.51.100.7"), "198.51.100.7")

    def test_read_tail_skips_partial_first_line(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.log")
            with open(p, "w") as f:
                f.write("aaaa\nbbbb\ncccc\n")
            self.assertEqual(security._read_access_log_tail(p, 100), "aaaa\nbbbb\ncccc\n")
            self.assertEqual(security._read_access_log_tail(p, 7), "cccc\n")


class BuildProbesTests(unittest.TestCase):
    def hits(self, n, paths=None):
        paths = paths or ["/a"] * n
        return [(NOW - timedelta(minutes=i), paths[i % len(paths)]) for i in range(n)]

    def test_threshold_ban_and_old_hits(self):
        hits = {
            "203.0.113.1": self.hits(2),
            "203.0.113.2": self.hits(5),
            "203.0.113.3": [(NOW - timedelta(hours=3), "/a")] * 5,
        }
        probes = security._build_probes(hits, {"203.0.113.2"}, NOW)
        self.assertEqual(probes, [])

    def test_paths_deduped_capped_and_sorted_capped(self):
        paths = [f"/p{i}" for i in range(8)]
        hits = {"203.0.113.1": self.hits(16, paths + paths)}
        for i in range(2, 14):
            hits[f"203.0.113.{i}"] = self.hits(3 + i)
        probes = security._build_probes(hits, set(), NOW)
        self.assertEqual(len(probes), 10)
        counts = [p["hit_count"] for p in probes]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertEqual(probes[0]["ip"], "203.0.113.1")
        self.assertEqual(probes[0]["paths"], paths[:5])

    def test_auth_paths_excluded(self):
        hits = {"203.0.113.1": [(NOW, "/api/firstfactor")] * 5}
        self.assertEqual(security._build_probes(hits, set(), NOW), [])


class HelpersTests(unittest.TestCase):
    def test_parse_cs_duration(self):
        self.assertEqual(security._parse_cs_duration("3h59m"), 3 * 3600 + 59 * 60)
        self.assertAlmostEqual(security._parse_cs_duration("1h2m3.5s"), 3723.5)
        self.assertEqual(security._parse_cs_duration("-5m"), -300)
        self.assertIsNone(security._parse_cs_duration("garbage"))

    def test_classify_ban(self):
        self.assertEqual(security._classify_ban([]), "unknown")
        self.assertEqual(security._classify_ban(["/.env"]), "env file sweep")
        self.assertEqual(security._classify_ban(["/wp-login.php"]), "WordPress probe")
        self.assertEqual(security._classify_ban(["/", ""]), "root scan")
        self.assertEqual(security._classify_ban(["/zzz-unmatched"]), "vulnerability scan")

    def test_fmt_duration(self):
        self.assertEqual(security._fmt_duration(0), "<1m")
        self.assertEqual(security._fmt_duration(-5), "<1m")
        self.assertEqual(security._fmt_duration(3 * 3600 + 120), "3h 2m")
        self.assertEqual(security._fmt_duration(31 * 86400 + 8 * 86400), "1mo 1w 2d")

    def test_cs_scenario_category(self):
        self.assertEqual(security._cs_scenario_to_category("crowdsecurity/some-new-thing"), "some new thing")

    def test_merge_crowdsec(self):
        bans = [{"ip": "203.0.113.1"}]
        decisions = [
            {"value": "203.0.113.1", "scope": "Ip", "duration": "1h"},      # already tracked
            {"value": "203.0.113.2", "scope": "Ip", "duration": "3h59m", "origin": "CAPI",
             "scenario": "crowdsecurity/ssh-bf"},
            {"value": "203.0.113.3", "scope": "Ip", "duration": "-1m"},     # expired
            {"value": "203.0.113.4", "scope": "Range", "duration": "1h"},   # not ip scope
            {"value": "203.0.113.5", "scope": "Ip", "duration": "junk"},    # unparseable
        ]
        out = security._merge_crowdsec(bans, decisions)
        self.assertEqual([b["ip"] for b in out], ["203.0.113.1", "203.0.113.2"])
        self.assertEqual(out[1]["source"], "crowdsec")
        self.assertEqual(out[1]["cs_origin"], "CAPI")
        self.assertEqual(out[1]["expires_in"], "3h 59m")
        self.assertEqual(out[1]["ban_length"], "4h")
        self.assertTrue(out[1]["fresh"])

    def test_merge_crowdsec_empty_returns_same(self):
        bans = [{"ip": "1"}]
        self.assertIs(security._merge_crowdsec(bans, []), bans)


class AsnBlockTests(unittest.TestCase):
    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(security, "CF_FAIL2BAN_STATE", os.path.join(d, "none.json")):
                self.assertEqual(security.check_asn_blocks(), [])

    def test_reads_and_sorts_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "state.json")
            with open(p, "w") as f:
                json.dump({"banned_asns": {
                    "AS200": {"org": "B Hosting", "blocked_at": 0, "cf_rule_id": "r2"},
                    "AS100": {"org": "A Hosting", "blocked_at": "bad", "notes": "n"},
                }}, f)
            with patch.object(security, "CF_FAIL2BAN_STATE", p):
                out = security.check_asn_blocks()
        self.assertEqual([a["asn"] for a in out], ["AS100", "AS200"])
        self.assertEqual(out[0]["blocked_at"], "unknown")
        self.assertEqual(out[1]["blocked_at"], "1970-01-01 00:00 UTC")

    def test_suggest_asn_blocks(self):
        intel = {
            "203.0.113.1": {"asn": "AS100", "org": "Evil Co", "abuse_score": 100,
                            "usage_type": "Data Center/Web Hosting"},
            "203.0.113.2": {"asn": "AS100", "abuse_score": 90},
            "203.0.113.3": {"asn": "AS300", "abuse_score": 100},   # single IP
            "203.0.113.4": {"asn": "AS400", "abuse_score": 10},
            "203.0.113.5": {"asn": "AS400", "abuse_score": 20},    # low abuse, no DC
            "203.0.113.6": {"asn": "AS16509", "abuse_score": 100},
            "203.0.113.7": {"asn": "AS16509", "abuse_score": 100},
            "203.0.113.8": {"asn": "AS500", "abuse_score": 100},
            "203.0.113.9": {"asn": "AS500", "abuse_score": 100},   # already blocked
        }
        state = {"banned_asns": {"AS500": {}}}

        bans = [{"ip": ip} for ip in intel]
        bans.append({"ip": "203.0.113.99", "source": "crowdsec", "cs_origin": "CAPI"})
        with patch.object(security.newsroom_db, "ip_intel_load", return_value=intel) as load, \
                patch.object(security, "load_json", return_value=state):
            out = security._suggest_asn_blocks(bans)
        # Only the banned IPs are read from the store, never the whole cache.
        self.assertEqual(set(load.call_args.args[0]), {ban["ip"] for ban in bans})
        self.assertEqual([s["asn"] for s in out], ["AS16509", "AS100"])  # equal ip_count: higher avg abuse first
        self.assertEqual(out[1]["org"], "Evil Co")
        self.assertEqual(out[1]["avg_abuse"], 95.0)
        self.assertTrue(out[0]["large_asn"])
        self.assertFalse(out[1]["large_asn"])

    def test_suggest_returns_empty_when_cache_unreadable(self):
        with patch.object(security.newsroom_db, "ip_intel_load", side_effect=OSError("x")):
            self.assertEqual(security._suggest_asn_blocks([{"ip": "203.0.113.1"}]), [])


class SecurityPromptBlockTests(unittest.TestCase):
    def test_scanner_ban_reports_ban_length_and_expiry(self):
        bans = [{
            "ip": "203.0.113.1",
            "hit_count": 37,
            "category": "PHP exploit probe",
            "blocked_for": "3w 3d 21h",
            "ban_length": "365d",
            "expires_in": "11mo 10d",
        }]
        out = security._security_prompt_block(bans, [])
        self.assertIn(
            "banned 3w 3d 21h ago, 365d ban, expires in 11mo 10d", out,
        )

    def test_permanent_scanner_ban_reports_permanent(self):
        bans = [{
            "ip": "203.0.113.2",
            "hit_count": 1,
            "category": "env file sweep",
            "blocked_for": "2d",
            "ban_length": "permanent",
            "expires_in": "permanent",
        }]
        out = security._security_prompt_block(bans, [])
        self.assertIn("banned 2d ago, permanent ban", out)
        self.assertNotIn("expires in permanent", out)

    def test_ongoing_scanner_ban_is_background_only(self):
        bans = [
            {
                "ip": "203.0.113.1", "hit_count": 37,
                "category": "PHP exploit probe", "blocked_for": "3w 3d",
                "ban_length": "365d", "expires_in": "11mo", "fresh": False,
            },
            {
                "ip": "203.0.113.2", "hit_count": 2,
                "category": "env file sweep", "blocked_for": "1h",
                "ban_length": "1d", "expires_in": "23h", "fresh": True,
            },
        ]
        out = security._security_prompt_block(bans, [])
        self.assertNotIn("203.0.113.1", out)
        self.assertIn("203.0.113.2", out)
        self.assertIn("ONGOING BANS", out)
        self.assertIn("1 older IP", out)

    def test_only_ongoing_bans_reports_no_new_attacks(self):
        bans = [{
            "ip": "203.0.113.1", "hit_count": 37,
            "category": "PHP exploit probe", "blocked_for": "3w 3d",
            "ban_length": "365d", "expires_in": "11mo", "fresh": False,
        }]
        out = security._security_prompt_block(bans, [])
        self.assertNotIn("203.0.113.1", out)
        self.assertIn("0 IPs newly blocked", out)


class CheckFail2banBansTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, "state.json")
        self.access = os.path.join(self.tmp.name, "access.log")

    def _patches(self):
        return (
            patch.object(security, "CF_FAIL2BAN_STATE", self.state),
            patch.object(security, "TRAEFIK_ACCESS_LOG", self.access),
            patch.object(security, "fetch_crowdsec_decisions", AsyncMock(return_value=[])),
        )

    async def test_state_file_bans(self):
        now = time.time()
        with open(self.state, "w") as f:
            json.dump({"banned": {
                "203.0.113.1": {"banned_at": now - 3600, "expires_at": now + 7200, "offense_count": 2},
                "203.0.113.2": {"banned_at": now - 9000, "expires_at": now - 100},
                "203.0.113.3": {"banned_at": now - 9000, "expires_at": None,
                                "paths": ["/.env"], "hit_count": 4},
            }}, f)
        stamp = datetime.now(timezone.utc) - timedelta(minutes=5)
        with open(self.access, "w") as f:
            for _ in range(3):
                f.write(_line(403, "/wp-login.php", ip="203.0.113.1", ts=stamp) + "\n")
        p1, p2, p3 = self._patches()
        with p1, p2, p3:
            bans, probes = await security.check_fail2ban_bans()
        by_ip = {b["ip"]: b for b in bans}
        self.assertNotIn("203.0.113.2", by_ip)
        self.assertEqual(bans[0]["ip"], "203.0.113.3")  # permanent sorts first
        self.assertEqual(by_ip["203.0.113.3"]["expires_at"], "permanent")
        self.assertEqual(by_ip["203.0.113.3"]["hit_count"], 4)
        self.assertEqual(by_ip["203.0.113.3"]["category"], "env file sweep")
        self.assertEqual(by_ip["203.0.113.1"]["hit_count"], 3)
        self.assertEqual(by_ip["203.0.113.1"]["category"], "WordPress probe")
        self.assertEqual(by_ip["203.0.113.1"]["offense_count"], 2)
        self.assertEqual(probes, [])  # the only prober is already banned

    async def test_fallback_to_access_log_reconstructs_ban(self):
        stamp = datetime.now(timezone.utc) - timedelta(minutes=30)
        with open(self.access, "w") as f:
            for i in range(security.FAIL2BAN_MAXRETRY):
                f.write(_line(403, f"/p{i}", ip="203.0.113.7", ts=stamp + timedelta(seconds=i)) + "\n")
            for _ in range(3):
                f.write(_line(403, "/q", ip="203.0.113.8", ts=stamp) + "\n")
        p1, p2, p3 = self._patches()
        with p1, p2, p3:
            bans, probes = await security.check_fail2ban_bans()
        self.assertEqual([b["ip"] for b in bans], ["203.0.113.7"])
        self.assertEqual(bans[0]["hit_count"], security.FAIL2BAN_MAXRETRY)
        self.assertEqual(bans[0]["ban_length"], "1d")
        self.assertTrue(bans[0]["fresh"])
        self.assertEqual([p["ip"] for p in probes], ["203.0.113.8"])

    async def test_ban_length_is_total_not_elapsed(self):
        now = int(time.time())
        banned_at = now - 24 * 86400
        with open(self.state, "w") as f:
            json.dump({"banned": {
                "203.0.113.1": {"banned_at": banned_at,
                                "expires_at": banned_at + 365 * 86400},
            }}, f)
        p1, p2, p3 = self._patches()
        with p1, p2, p3:
            bans, _ = await security.check_fail2ban_bans()
        self.assertEqual(bans[0]["blocked_for"], "3w 3d")
        self.assertEqual(bans[0]["ban_length"], "365d")
        self.assertFalse(bans[0]["fresh"])

    async def test_fresh_flag_distinguishes_new_from_ongoing(self):
        now = int(time.time())
        with open(self.state, "w") as f:
            json.dump({"banned": {
                "203.0.113.1": {"banned_at": now - 3600, "expires_at": now + 3600},
                "203.0.113.2": {"banned_at": now - 2 * 86400,
                                "expires_at": now + 365 * 86400},
            }}, f)
        p1, p2, p3 = self._patches()
        with p1, p2, p3:
            bans, _ = await security.check_fail2ban_bans()
        by_ip = {b["ip"]: b for b in bans}
        self.assertTrue(by_ip["203.0.113.1"]["fresh"])
        self.assertFalse(by_ip["203.0.113.2"]["fresh"])

    async def test_nothing_available_logs_and_returns_empty(self):
        p1, p2, p3 = self._patches()
        with p1, p2, p3, self.assertLogs(security.log, level="WARNING"):
            self.assertEqual(await security.check_fail2ban_bans(), ([], []))


if __name__ == "__main__":
    unittest.main()
