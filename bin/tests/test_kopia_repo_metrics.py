"""Unit tests for bin/kopia-repo-metrics."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import re
import subprocess
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_kopia_repo_metrics():
    loader = importlib.machinery.SourceFileLoader(
        "kopia_repo_metrics", str(REPO_ROOT / "bin" / "kopia-repo-metrics")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


MAIN_QUOTA = (
    "Disk Quotas for User rsync-main\n"
    "Filesystem      Usage   SoftQuota       HardQuota       Files           "
    "BilledUsage     FreeSnaps       CustomSnaps\n"
    "data1           90.158  1000            1100            7191            90.158\n"
    "\n"
    "   *All figures reported in GB\n"
)

PHOTOS_QUOTA = (
    "Disk Quotas for User rsync-photos\n"
    "Filesystem      Usage   SoftQuota       HardQuota       Files           "
    "BilledUsage     FreeSnaps       CustomSnaps\n"
    "data1           484.262 1000            1100            27674           484.262         0.076\n"
)

RCLONE_ABOUT = (
    '{"total": 2203318222848, "used": 1111371608650, "trashed": 118073255155, '
    '"other": 574994753483, "free": 516951860715}'
)

SNAPSHOT_JSON = json.dumps([{
    "id": "6c8c...",
    "source": {"host": "SPARK1", "userName": "nat", "path": "/home/nat/kopia-src"},
    "startTime": "2026-12-17T14:42:05.706363009Z",
    "endTime": "2026-12-17T14:42:06.206898685Z",
    "stats": {"totalSize": 5192886, "fileCount": 450, "errorCount": 0,
              "ignoredErrorCount": 0},
}])


class _ModuleTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_kopia_repo_metrics()


class ParsingTests(_ModuleTestCase):
    def test_parse_rsync_quota(self):
        self.assertEqual(self.mod.parse_rsync_quota(MAIN_QUOTA),
                         (90158000000, 1000000000000))
        self.assertEqual(self.mod.parse_rsync_quota(PHOTOS_QUOTA),
                         (484262000000, 1000000000000))

    def test_parse_rsync_quota_garbage(self):
        for text in ("", "No quota here\n", "data1 nope 1000\n"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    self.mod.parse_rsync_quota(text)

    def test_parse_rclone_about(self):
        self.assertEqual(self.mod.parse_rclone_about(RCLONE_ABOUT),
                         (1686366362133, 2203318222848))

    def test_parse_rclone_about_missing_fields(self):
        for text in ('{"free": 1}', '{"total": 2}', "{}", "not json"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    self.mod.parse_rclone_about(text)


class SnapshotFreshnessTests(_ModuleTestCase):
    NOW_DT = datetime(2026, 12, 17, 15, 0, 0, tzinfo=timezone.utc)
    NOW = int(NOW_DT.timestamp())

    def _iso(self, when):
        return when.strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"

    def _snap(self, host, path, when, error_count=None, stats=True):
        snap = {
            "source": {"host": host, "userName": "nat", "path": path},
            "startTime": self._iso(when),
        }
        if stats:
            snap["stats"] = {} if error_count is None else {"errorCount": error_count}
        return snap

    def test_latest_per_source_active_stale_and_errors(self):
        snaps = [
            self._snap("h1", "/a", self.NOW_DT - timedelta(days=2), 99),
            self._snap("h1", "/a", self.NOW_DT - timedelta(hours=1), 3),
            self._snap("h1", "/b", self.NOW_DT - timedelta(days=40), 5),
            self._snap("h2", "/c", self.NOW_DT - timedelta(days=2)),
            self._snap("h2", "/d", self.NOW_DT - timedelta(hours=10), stats=False),
        ]
        self.assertEqual(self.mod.snapshot_freshness(snaps, self.NOW), {
            "newest": (self.NOW_DT - timedelta(hours=1)).timestamp(),
            "active": 3, "stale": 1, "errors": 3,
        })

    def test_retired_source_is_ignored(self):
        retired = self._snap("h1", "/gone", self.NOW_DT - timedelta(hours=95))
        live = self._snap("h1", "/live", self.NOW_DT - timedelta(hours=1))
        with mock.patch.object(self.mod, "RETIRED_SOURCES", {"nat@h1:/gone"}):
            self.assertEqual(self.mod.snapshot_freshness([retired, live], self.NOW), {
                "newest": (self.NOW_DT - timedelta(hours=1)).timestamp(),
                "active": 1, "stale": 0, "errors": 0,
            })

    def test_source_40_days_old_is_inactive(self):
        snaps = [self._snap("h1", "/old", self.NOW_DT - timedelta(days=40), 7)]
        self.assertEqual(self.mod.snapshot_freshness(snaps, self.NOW), {
            "newest": (self.NOW_DT - timedelta(days=40)).timestamp(),
            "active": 0, "stale": 0, "errors": 0,
        })

    def test_nanosecond_fraction_is_trimmed(self):
        snap = {
            "source": {"host": "SPARK1", "userName": "nat", "path": "/src"},
            "startTime": "2026-12-17T14:42:05.706363009Z",
            "stats": {"errorCount": 0},
        }
        expected = datetime(2026, 12, 17, 14, 42, 5, 706363,
                            tzinfo=timezone.utc).timestamp()
        result = self.mod.snapshot_freshness([snap], self.NOW)
        self.assertEqual(result, {"newest": expected, "active": 1,
                                  "stale": 0, "errors": 0})

    def test_empty_list(self):
        self.assertEqual(self.mod.snapshot_freshness([], self.NOW),
                         {"newest": None, "active": 0, "stale": 0, "errors": 0})


class RenderTests(_ModuleTestCase):
    METRICS = [
        "kopia_repo_probe_success",
        "kopia_repo_used_bytes",
        "kopia_repo_quota_bytes",
        "kopia_repo_newest_snapshot_timestamp_seconds",
        "kopia_repo_active_sources",
        "kopia_repo_stale_sources",
        "kopia_repo_snapshot_errors",
        "kopia_repo_metrics_timestamp_seconds",
    ]

    def _result(self, repo, name, provider, success, quota=None, snapshots=None):
        return {"repo": repo, "name": name, "provider": provider,
                "probe_success": success, "quota": quota, "snapshots": snapshots}

    def _samples(self, text):
        return [line for line in text.splitlines()
                if line and not line.startswith("#")
                and not line.startswith("kopia_repo_metrics_timestamp_seconds ")]

    def test_render_labels_integers_failed_repo_and_timestamp(self):
        results = [
            self._result("gdrive", "Google Drive", "google-drive", True,
                         quota=(1686366362133, 2203318222848)),
            self._result("rsync-main", "rsync.net main", "rsync.net", True,
                         quota=(90158000000, 1000000000000),
                         snapshots={"newest": 1797518525.706363, "active": 17,
                                    "stale": 3, "errors": 0}),
            self._result("rsync-photos", "rsync.net photos", "rsync.net", False),
        ]
        text = self.mod.render(results, 1797529200.9)
        lines = text.splitlines()

        for name in self.METRICS:
            self.assertEqual(lines.count(f"# TYPE {name} gauge"), 1)
            self.assertEqual(
                sum(line.startswith(f"# HELP {name} ") for line in lines), 1)

        samples = self._samples(text)
        self.assertTrue(samples)
        label_re = re.compile(
            r'^kopia_repo_[a-z_]+\{repo="[^"]+",name="[^"]+",provider="[^"]+"\} \d+$')
        for line in samples:
            self.assertRegex(line, label_re)

        for expected in [
            'kopia_repo_used_bytes{repo="gdrive",name="Google Drive",provider="google-drive"} 1686366362133',
            'kopia_repo_quota_bytes{repo="gdrive",name="Google Drive",provider="google-drive"} 2203318222848',
            'kopia_repo_used_bytes{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 90158000000',
            'kopia_repo_quota_bytes{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 1000000000000',
            'kopia_repo_newest_snapshot_timestamp_seconds{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 1797518525',
            'kopia_repo_active_sources{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 17',
            'kopia_repo_stale_sources{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 3',
            'kopia_repo_snapshot_errors{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 0',
        ]:
            self.assertIn(expected, lines)

        self.assertEqual([line for line in samples if 'repo="rsync-photos"' in line], [
            'kopia_repo_probe_success{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 0'])
        self.assertEqual({line.split("{", 1)[0] for line in samples if 'repo="gdrive"' in line},
                         {"kopia_repo_probe_success", "kopia_repo_used_bytes",
                          "kopia_repo_quota_bytes"})
        self.assertEqual(lines[-1], "kopia_repo_metrics_timestamp_seconds 1797529200")
        self.assertNotIn("e+", text)
        self.assertNotIn("E+", text)

    def test_render_omits_newest_when_none(self):
        results = [self._result("rsync-main", "rsync.net main", "rsync.net", True,
                                quota=(1000, 2000),
                                snapshots={"newest": None, "active": 0,
                                           "stale": 0, "errors": 0})]
        metrics = {line.split("{", 1)[0]
                   for line in self._samples(self.mod.render(results, 1000))}
        self.assertNotIn("kopia_repo_newest_snapshot_timestamp_seconds", metrics)
        self.assertIn("kopia_repo_active_sources", metrics)
        self.assertIn("kopia_repo_stale_sources", metrics)
        self.assertIn("kopia_repo_snapshot_errors", metrics)

    def test_render_independent_probe_failure(self):
        results = [self._result("rsync-main", "rsync.net main", "rsync.net", False,
                                quota=(90158000000, 1000000000000))]
        metrics = {line.split("{", 1)[0]
                   for line in self._samples(self.mod.render(results, 1000))}
        self.assertIn("kopia_repo_used_bytes", metrics)
        self.assertIn("kopia_repo_quota_bytes", metrics)
        self.assertNotIn("kopia_repo_active_sources", metrics)


class MainTests(_ModuleTestCase):
    NOW_DT = datetime(2026, 12, 17, 15, 0, 0, tzinfo=timezone.utc)
    NOW = int(NOW_DT.timestamp())
    SECRET = "test-secret-pw"

    def _fake_run(self, calls=None, fail_target=None, fail_snapshot=False):
        def fake(argv, env=None):
            if calls is not None:
                calls.append((list(argv), env))
            if argv[:2] == ["docker", "exec"] and "rclone" in argv:
                return RCLONE_ABOUT
            if argv and argv[0] == "ssh":
                target = argv[-2]
                if target == fail_target:
                    raise subprocess.CalledProcessError(1, argv, stderr="ssh failed")
                if target == "rsync-main":
                    return MAIN_QUOTA
                if target == "rsync-photos":
                    return PHOTOS_QUOTA
            if "snapshot" in argv and "list" in argv:
                if fail_snapshot:
                    raise subprocess.CalledProcessError(1, argv, stderr="kopia failed")
                return SNAPSHOT_JSON
            raise AssertionError(f"unexpected command: {argv}")
        return fake

    def _invoke(self, fake, fetch, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(self.mod, "run", side_effect=fake), \
             mock.patch.object(self.mod, "fetch_secrets", fetch), \
             mock.patch.object(self.mod, "time", types.SimpleNamespace(time=lambda: self.NOW)), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.mod.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_one_failed_probe_exits_1_writes_file_and_leaves_no_tmp(self):
        calls = []
        fetch = mock.Mock(return_value={"KOPIA_REPO_PW": self.SECRET})
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "kopia_repos.prom"
            rc, _, err = self._invoke(
                self._fake_run(calls, fail_target="rsync-photos"),
                fetch, ["--out", str(out)])
            self.assertEqual(rc, 1)
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], ["kopia_repos.prom"])
            text = out.read_text(encoding="utf-8")
            for expected in [
                'kopia_repo_probe_success{repo="gdrive",name="Google Drive",provider="google-drive"} 1',
                'kopia_repo_probe_success{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 1',
                'kopia_repo_probe_success{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 0',
                'kopia_repo_used_bytes{repo="gdrive",name="Google Drive",provider="google-drive"} 1686366362133',
                'kopia_repo_used_bytes{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 90158000000',
                'kopia_repo_active_sources{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 1',
            ]:
                self.assertIn(expected, text)
            self.assertEqual([line for line in text.splitlines() if 'repo="rsync-photos"' in line], [
                'kopia_repo_probe_success{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 0'])
            self.assertIn("kopia-repo-metrics: rsync-photos quota failed:", err)
            self.assertNotIn(self.SECRET, err)
            self.assertNotIn("KOPIA_PASSWORD", err)
            self.assertEqual(fetch.call_count, 1)
            argvs = [argv for argv, _ in calls]
            self.assertIn(["docker", "exec", "kopia-webui", "rclone", "about", "Gdrive:", "--json"], argvs)
            self.assertIn(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                           "rsync-main", "quota"], argvs)
            self.assertIn(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                           "rsync-photos", "quota"], argvs)
            snap_calls = [(argv, env) for argv, env in calls if "snapshot" in argv]
            self.assertEqual(len(snap_calls), 1)
            snap_argv, snap_env = snap_calls[0]
            self.assertEqual(snap_argv, [
                "docker", "exec", "-e", "KOPIA_PASSWORD",
                "-e", "KOPIA_CACHE_DIRECTORY=/app/cache/rsync",
                "kopia-webui", "kopia", "--config-file=/app/config/rsync.config",
                "snapshot", "list", "--all", "--json"])
            self.assertNotIn(self.SECRET, " ".join(snap_argv))
            self.assertEqual(snap_env["KOPIA_PASSWORD"], self.SECRET)

    def test_missing_password_fails_rsync_main_snapshot_probe(self):
        calls = []
        fetch = mock.Mock(return_value={})
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "kopia_repos.prom"
            rc, _, err = self._invoke(self._fake_run(calls), fetch, ["--out", str(out)])
            self.assertEqual(rc, 1)
            text = out.read_text(encoding="utf-8")
            self.assertIn('kopia_repo_probe_success{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 0', text)
            self.assertIn('kopia_repo_used_bytes{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 90158000000', text)
            self.assertIn('kopia_repo_used_bytes{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 484262000000', text)
            fm_metrics = {line.split("{", 1)[0] for line in text.splitlines() if 'repo="rsync-main"' in line}
            self.assertEqual(fm_metrics, {"kopia_repo_probe_success",
                                          "kopia_repo_used_bytes", "kopia_repo_quota_bytes"})
            self.assertIn("kopia-repo-metrics: rsync-main snapshot failed:", err)
            self.assertFalse(any("snapshot" in argv for argv, _ in calls))
            self.assertEqual(fetch.call_count, 1)

    def test_openbao_failure_is_caught_per_probe(self):
        calls = []
        fetch = mock.Mock(side_effect=RuntimeError("bao unreachable"))
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "kopia_repos.prom"
            rc, _, err = self._invoke(self._fake_run(calls), fetch, ["--out", str(out)])
            self.assertEqual(rc, 1)
            text = out.read_text(encoding="utf-8")
            self.assertIn('kopia_repo_probe_success{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 0', text)
            self.assertIn('kopia_repo_probe_success{repo="gdrive",name="Google Drive",provider="google-drive"} 1', text)
            self.assertIn('kopia_repo_probe_success{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 1', text)
            self.assertIn("kopia-repo-metrics: rsync-main snapshot failed: bao unreachable", err)

    def test_snapshot_command_failure_does_not_leak_password(self):
        calls = []
        fetch = mock.Mock(return_value={"KOPIA_REPO_PW": self.SECRET})
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "kopia_repos.prom"
            rc, _, err = self._invoke(
                self._fake_run(calls, fail_snapshot=True), fetch, ["--out", str(out)])
            self.assertEqual(rc, 1)
            self.assertIn("kopia-repo-metrics: rsync-main snapshot failed:", err)
            self.assertNotIn(self.SECRET, err)
            text = out.read_text(encoding="utf-8")
            fm_metrics = {line.split("{", 1)[0] for line in text.splitlines() if 'repo="rsync-main"' in line}
            self.assertNotIn("kopia_repo_active_sources", fm_metrics)
            self.assertIn("kopia_repo_used_bytes", fm_metrics)

    def test_stdout_all_success_exits_0_without_writing_file(self):
        calls = []
        fetch = mock.Mock(return_value={"KOPIA_REPO_PW": self.SECRET})
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "should-not-write.prom"
            rc, out, _ = self._invoke(self._fake_run(calls), fetch,
                                      ["--stdout", "--out", str(out_path)])
            self.assertEqual(rc, 0)
            self.assertFalse(out_path.exists())
            self.assertIn('kopia_repo_probe_success{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 1', out)
            self.assertIn('kopia_repo_used_bytes{repo="rsync-photos",name="rsync.net photos",provider="rsync.net"} 484262000000', out)
            self.assertIn('kopia_repo_active_sources{repo="rsync-main",name="rsync.net main",provider="rsync.net"} 1', out)
            self.assertIn(f"kopia_repo_metrics_timestamp_seconds {self.NOW}", out)


if __name__ == "__main__":
    unittest.main()
