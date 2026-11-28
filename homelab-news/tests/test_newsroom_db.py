"""SQLite store for IP intel, investigations, and the event ledger."""

import json
import logging
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import config
import newsroom_db


def _iso(days_ago: float = 0, seconds: int = 0) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=days_ago) + timedelta(seconds=seconds)
    return moment.isoformat()


def _event(event_id: str, observed_at: str, service: str = "traefik", **extra) -> dict:
    return {"event_id": event_id, "observed_at": observed_at, "service": service,
            "event_type": "logs.error_observed", "severity": "warn", "source": "loki",
            "attributes": {}, **extra}


def _report(report_id: str, days_ago: float | None = 0, **extra) -> dict:
    report = {"id": report_id, "headline": f"Report {report_id}", "finding": "x", **extra}
    if days_ago is not None:
        report["investigated_at"] = _iso(days_ago)
    return report


class NewsroomDbTestCase(unittest.TestCase):
    """Each test gets its own database and legacy file paths in a temp dir."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = self.temp.name
        self.db = os.path.join(self.root, "newsroom.db")
        self.ip_file = os.path.join(self.root, "ip_intel.json")
        self.inv_file = os.path.join(self.root, "investigations_archive.json")
        self.events_file = os.path.join(self.root, "events.json")
        for name, value in (
            ("NEWSROOM_DB", self.db),
            ("IP_INTEL_FILE", self.ip_file),
            ("INVESTIGATIONS_ARCHIVE_FILE", self.inv_file),
            ("EVENT_LEDGER_FILE", self.events_file),
        ):
            patcher = patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Keep the per-migration INFO line out of the test output.
        newsroom_db.log.setLevel(logging.WARNING)
        self.addCleanup(newsroom_db.log.setLevel, logging.NOTSET)

    def _write(self, path, data):
        with open(path, "w", encoding="utf-8") as handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)

    def _reset_process_state(self):
        """Simulate a fresh process: forget which paths were initialized/migrated."""
        newsroom_db._reset_process_state()


class MigrationTests(NewsroomDbTestCase):
    def test_imports_each_legacy_file_and_renames_it(self):
        self._write(self.ip_file, {"203.0.113.1": {"_ts": 1.0, "country_code": "US"}})
        self._write(self.inv_file, [_report("a", 1), _report("b", 2)])
        self._write(self.events_file, [_event("e2", _iso(0, 10)), _event("e1", _iso(0))])

        self.assertEqual(newsroom_db.ip_intel_load(),
                         {"203.0.113.1": {"_ts": 1.0, "country_code": "US"}})
        self.assertEqual([r["id"] for r in newsroom_db.investigations_all()], ["a", "b"])
        self.assertEqual([e["event_id"] for e in newsroom_db.events_all()], ["e2", "e1"])

        for path in (self.ip_file, self.inv_file, self.events_file):
            self.assertFalse(os.path.exists(path))
            self.assertTrue(os.path.exists(path + ".migrated"))

    def test_migration_is_idempotent_within_and_across_processes(self):
        self._write(self.inv_file, [_report("a", 1)])
        self.assertEqual(len(newsroom_db.investigations_all()), 1)
        self.assertEqual(len(newsroom_db.investigations_all()), 1)

        # A legacy file reappearing must not be imported again by a second process.
        self._write(self.inv_file, [_report("a", 1), _report("z", 1)])
        self._reset_process_state()
        self.assertEqual([r["id"] for r in newsroom_db.investigations_all()], ["a"])
        self.assertTrue(os.path.exists(self.inv_file))

    def test_missing_legacy_file_still_marks_store_migrated(self):
        self.assertEqual(newsroom_db.events_all(), [])
        self._write(self.events_file, [_event("late", _iso())])
        self._reset_process_state()
        self.assertEqual(newsroom_db.events_all(), [])

    def test_malformed_json_imports_nothing_and_is_not_renamed(self):
        self._write(self.ip_file, "{not json")
        with self.assertLogs("newsroom_db", level="WARNING"):
            self.assertEqual(newsroom_db.ip_intel_load(), {})
        self.assertTrue(os.path.exists(self.ip_file))
        self.assertFalse(os.path.exists(self.ip_file + ".migrated"))

    def test_legacy_import_is_redacted(self):
        self._write(self.events_file, [_event("e1", _iso(), note="token=fake-secret-value")])
        stored = newsroom_db.events_all()
        self.assertNotIn("fake-secret-value", json.dumps(stored))


class IpIntelTests(NewsroomDbTestCase):
    def test_load_returns_requested_subset(self):
        newsroom_db.ip_intel_save({
            "203.0.113.1": {"_ts": 1.0, "asn": "AS1"},
            "203.0.113.2": {"_ts": 2.0, "asn": "AS2"},
            "203.0.113.3": {"_ts": 3.0, "asn": "AS3"},
        })
        self.assertEqual(
            newsroom_db.ip_intel_load(["203.0.113.1", "203.0.113.3", "192.0.2.99"]),
            {"203.0.113.1": {"_ts": 1.0, "asn": "AS1"}, "203.0.113.3": {"_ts": 3.0, "asn": "AS3"}},
        )
        self.assertEqual(len(newsroom_db.ip_intel_load()), 3)
        self.assertEqual(newsroom_db.ip_intel_load([]), {})

    def test_load_handles_more_than_500_ips(self):
        entries = {f"198.51.{i // 256}.{i % 256}": {"_ts": float(i)} for i in range(1200)}
        newsroom_db.ip_intel_save(entries)
        loaded = newsroom_db.ip_intel_load(list(entries) + ["192.0.2.1"])
        self.assertEqual(loaded, entries)

    def test_save_upserts(self):
        newsroom_db.ip_intel_save({"203.0.113.1": {"_ts": 1.0, "asn": "AS1"}})
        newsroom_db.ip_intel_save({"203.0.113.1": {"_ts": 2.0, "asn": "AS1", "abuse_score": 50},
                                   "203.0.113.2": {"_ts": 2.0}})
        self.assertEqual(newsroom_db.ip_intel_load(), {
            "203.0.113.1": {"_ts": 2.0, "asn": "AS1", "abuse_score": 50},
            "203.0.113.2": {"_ts": 2.0},
        })

    def test_saved_values_are_redacted(self):
        newsroom_db.ip_intel_save({"203.0.113.1": {"note": "token=fake-secret-value"}})
        self.assertNotIn("fake-secret-value", json.dumps(newsroom_db.ip_intel_load()))


class InvestigationTests(NewsroomDbTestCase):
    RETENTION = 60

    def test_append_returns_only_new_and_is_idempotent(self):
        self.assertEqual([r["id"] for r in newsroom_db.investigations_append(
            [_report("a"), _report("b")], self.RETENTION)], ["a", "b"])
        self.assertEqual([r["id"] for r in newsroom_db.investigations_append(
            [_report("a"), _report("c")], self.RETENTION)], ["c"])
        self.assertEqual(newsroom_db.investigations_append([_report("a")], self.RETENTION), [])
        self.assertEqual([r["id"] for r in newsroom_db.investigations_all()], ["a", "b", "c"])

    def test_empty_append_is_a_noop(self):
        before = newsroom_db.investigations_revision()
        self.assertEqual(newsroom_db.investigations_append([], self.RETENTION), [])
        self.assertEqual(newsroom_db.investigations_revision(), before)

    def test_order_is_oldest_appended_first(self):
        newsroom_db.investigations_append([_report("z", 1)], self.RETENTION)
        newsroom_db.investigations_append([_report("a", 2)], self.RETENTION)
        self.assertEqual([r["id"] for r in newsroom_db.investigations_all()], ["z", "a"])

    def test_prunes_old_reports_and_keeps_untimestamped(self):
        self._write(self.inv_file, [
            _report("old", 61), _report("recent", 10), _report("no-ts", None),
            _report("bad-ts", investigated_at="not a time"),
            {"id": "naive-old", "investigated_at": "2000-01-01T00:00:00"},
        ])
        new = newsroom_db.investigations_append([_report("new", 0)], self.RETENTION)
        self.assertEqual([r["id"] for r in new], ["new"])
        self.assertEqual({r["id"] for r in newsroom_db.investigations_all()},
                         {"recent", "no-ts", "bad-ts", "new"})

    def test_revision_changes_on_append_and_on_prune(self):
        self._write(self.inv_file, [_report("old", 90), _report("recent", 1)])
        first = newsroom_db.investigations_revision()
        newsroom_db.investigations_append([_report("recent", 1)], self.RETENTION)  # prune only
        pruned = newsroom_db.investigations_revision()
        self.assertNotEqual(pruned, first)
        self.assertEqual(pruned[1], 1)
        newsroom_db.investigations_append([_report("new")], self.RETENTION)
        self.assertNotEqual(newsroom_db.investigations_revision(), pruned)


class EventTests(NewsroomDbTestCase):
    def test_append_upserts_by_id_and_returns_newest_first(self):
        retained = newsroom_db.events_append([_event("a", _iso(0, 0)), _event("b", _iso(0, 5))])
        self.assertEqual([e["event_id"] for e in retained], ["b", "a"])
        retained = newsroom_db.events_append([_event("a", _iso(0, 10), severity="error")])
        self.assertEqual([e["event_id"] for e in retained], ["a", "b"])
        self.assertEqual(retained[0]["severity"], "error")
        self.assertEqual(len(newsroom_db.events_all()), 2)

    def test_empty_append_returns_the_ledger(self):
        newsroom_db.events_append([_event("a", _iso())])
        self.assertEqual([e["event_id"] for e in newsroom_db.events_append([])], ["a"])

    def test_retention_drops_old_and_unparseable(self):
        self._write(self.events_file, [
            _event("bad", "garbage"), _event("old", _iso(100)), _event("kept", _iso(1)),
        ])
        retained = newsroom_db.events_append([_event("new", _iso())], retention_days=90)
        self.assertEqual([e["event_id"] for e in retained], ["new", "kept"])
        self.assertEqual([e["event_id"] for e in newsroom_db.events_all()], ["new", "kept"])

    def test_cap_keeps_only_the_newest(self):
        events = [_event(f"e{i}", _iso(0, i)) for i in range(10)]
        retained = newsroom_db.events_append(events, max_events=4)
        self.assertEqual([e["event_id"] for e in retained], ["e9", "e8", "e7", "e6"])
        self.assertEqual(len(newsroom_db.events_all()), 4)

    def test_service_counts_and_paging(self):
        newsroom_db.events_append([
            _event("t1", _iso(0, 1), "traefik"), _event("t2", _iso(0, 2), "traefik"),
            _event("t3", _iso(0, 3), "traefik"), _event("p1", _iso(0, 4), "plex"),
            _event("a1", _iso(0, 0), "adguard"), _event("n1", _iso(0, 5), ""),
        ])
        self.assertEqual(newsroom_db.event_service_counts(),
                         [("traefik", 3), ("plex", 1), ("adguard", 1)])
        total, page = newsroom_db.events_for_service("traefik", 1, 1)
        self.assertEqual(total, 3)
        self.assertEqual([e["event_id"] for e in page], ["t2"])
        total, page = newsroom_db.events_for_service("traefik", 0, 10)
        self.assertEqual([e["event_id"] for e in page], ["t3", "t2", "t1"])
        self.assertEqual(newsroom_db.events_for_service("nope", 0, 10), (0, []))


class ConcurrencyTests(NewsroomDbTestCase):
    def _race(self, work):
        start = threading.Barrier(2)
        errors = []

        def run(prefix):
            try:
                start.wait()
                work(prefix)
            except Exception as error:  # pragma: no cover - surfaced below
                errors.append(error)

        threads = [threading.Thread(target=run, args=(p,)) for p in ("x", "y")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])

    def test_concurrent_event_appends_lose_nothing(self):
        def work(prefix):
            for i in range(200):
                newsroom_db.events_append([_event(f"{prefix}{i}", _iso(0, i))])

        self._race(work)
        self.assertEqual(len(newsroom_db.events_all()), 400)

    def test_concurrent_report_appends_lose_nothing(self):
        def work(prefix):
            for i in range(200):
                newsroom_db.investigations_append([_report(f"{prefix}{i}")], 60)

        self._race(work)
        self.assertEqual(len(newsroom_db.investigations_all()), 400)
        self.assertEqual(newsroom_db.investigations_revision()[1], 400)


def _first_start_worker(barrier, results):
    """One supervisor process's first store call on a brand-new database."""
    imported = []

    class Capture(logging.Handler):
        def emit(self, record):
            if record.getMessage().startswith("Migrated"):
                imported.append(record.getMessage())

    newsroom_db._reset_process_state()
    newsroom_db.log.addHandler(Capture())
    newsroom_db.log.propagate = False  # count in this child without printing
    newsroom_db.log.setLevel(logging.INFO)
    try:
        barrier.wait(timeout=10)
        newsroom_db.investigations_revision()
        results.put(("ok", len(imported)))
    except Exception as error:  # surfaced through the queue
        results.put(("error", repr(error)))


class MultiProcessFirstStartTests(NewsroomDbTestCase):
    PROCESSES = 8

    def test_simultaneous_first_start_initializes_and_imports_once(self):
        self._write(self.inv_file, [_report(f"r{i}", 1) for i in range(50)])
        context = multiprocessing.get_context("fork")
        barrier, results = context.Barrier(self.PROCESSES), context.Queue()
        processes = [context.Process(target=_first_start_worker, args=(barrier, results))
                     for _ in range(self.PROCESSES)]
        for process in processes:
            process.start()
        outcomes = [results.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
        results.close()
        results.join_thread()

        self.assertEqual([status for status, _ in outcomes], ["ok"] * self.PROCESSES, outcomes)
        self.assertEqual(sum(count for _, count in outcomes), 1)
        self.assertEqual([p.exitcode for p in processes], [0] * self.PROCESSES)
        self.assertEqual(newsroom_db.investigations_revision()[1], 50)
        self.assertTrue(os.path.exists(self.inv_file + ".migrated"))


class BackupTests(NewsroomDbTestCase):
    def test_backup_is_a_readable_copy_with_the_same_counts(self):
        newsroom_db.ip_intel_save({"203.0.113.1": {"_ts": 1.0}, "203.0.113.2": {"_ts": 1.0}})
        newsroom_db.investigations_append([_report("a"), _report("b"), _report("c")], 60)
        newsroom_db.events_append([_event("e1", _iso())])
        dest = os.path.join(self.root, "backups", "newsroom.backup.db")
        os.makedirs(os.path.dirname(dest))

        self.assertTrue(newsroom_db.backup(dest))
        self.assertTrue(newsroom_db.backup(dest))  # overwrites an existing copy

        with closing(sqlite3.connect(dest)) as conn:
            counts = [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                      for table in ("ip_intel", "investigations", "events")]
        self.assertEqual(counts, [2, 3, 1])
        self.assertEqual(sorted(os.listdir(os.path.dirname(dest))), ["newsroom.backup.db"])

    def test_backup_failure_returns_false(self):
        newsroom_db.events_append([_event("e1", _iso())])
        with self.assertLogs("newsroom_db", level="WARNING"):
            self.assertFalse(newsroom_db.backup(os.path.join(self.root, "missing", "x.db")))


class RedactionTests(NewsroomDbTestCase):
    def test_writes_are_redacted(self):
        newsroom_db.investigations_append(
            [_report("a", finding="saw token=fake-secret-value in logs")], 60)
        newsroom_db.events_append([_event("e1", _iso(), note="token=fake-secret-value")])
        self.assertNotIn("fake-secret-value", json.dumps(newsroom_db.investigations_all()))
        self.assertNotIn("fake-secret-value", json.dumps(newsroom_db.events_all()))


if __name__ == "__main__":
    unittest.main()
