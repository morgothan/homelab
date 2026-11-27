"""Daily worker integration with the reader feed: startup backfill and rebuilds."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import daily
import reader


def _article(headline, section="Weather"):
    return {"headline": headline, "blurb": "", "section": section}


class DailyReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive_dir = os.path.join(self.temp.name, "archive")
        os.makedirs(self.archive_dir)
        self.today_path = os.path.join(self.temp.name, "today.json")
        self.index_path = os.path.join(self.archive_dir, "index.json")
        self.feed_path = os.path.join(self.temp.name, "reader_feed.json")
        for module, attribute, value in (
            (daily, "ARCHIVE_DIR", self.archive_dir),
            (daily, "ARCHIVE_INDEX", self.index_path),
            (daily, "READER_FEED_FILE", self.feed_path),
            (daily, "TODAY_FILE", self.today_path),
        ):
            patcher = patch.object(module, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_day(self, date, newspaper, **extra):
        record = {"date": date, "built_at": f"{date}T12:00:00+00:00", "newspaper": newspaper}
        record.update(extra)
        path = os.path.join(self.archive_dir, f"{date}.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        return path

    def _read_json(self, path):
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def _feed_dates(self):
        return [edition["date"] for edition in self._read_json(self.feed_path)["editions"]]

    def _age(self, path, seconds):
        """Set PATH's mtime SECONDS in the past relative to the newest file."""
        stamp = os.path.getmtime(path)
        os.utime(path, (stamp - seconds, stamp - seconds))

    def test_startup_without_feed_creates_feed_and_index(self):
        self._write_day("2026-11-19", [_article("Older Story")])
        self._write_day("2026-11-20", [_article("Newer Story")])

        count = daily.ensure_reader_feed()

        self.assertEqual(count, 2)
        self.assertEqual(self._feed_dates(), ["2026-11-20", "2026-11-19"])
        self.assertEqual(
            [entry["date"] for entry in self._read_json(self.index_path)],
            ["2026-11-20", "2026-11-19"],
        )

    def test_fresh_feed_is_not_rewritten(self):
        self._write_day("2026-11-20", [_article("Story")])
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        with open(self.feed_path, "rb") as handle:
            before = handle.read()

        count = daily.ensure_reader_feed()

        self.assertEqual(count, 0)
        with open(self.feed_path, "rb") as handle:
            self.assertEqual(handle.read(), before)

    def test_stale_feed_is_rebuilt_for_new_archive_day(self):
        self._write_day("2026-11-19", [_article("Older Story")])
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        day_path = self._write_day("2026-11-20", [_article("Newer Story")])
        stamp = os.path.getmtime(self.feed_path) + 10
        os.utime(day_path, (stamp, stamp))

        count = daily.ensure_reader_feed()

        self.assertEqual(count, 2)
        self.assertEqual(self._feed_dates(), ["2026-11-20", "2026-11-19"])

    def test_snapshot_includes_new_day_in_feed_and_index(self):
        self._write_day("2026-11-19", [_article("Older Story")])
        reader.rebuild_archive_and_feed(self.archive_dir, self.index_path, self.feed_path)
        with open(self.today_path, "w", encoding="utf-8") as handle:
            json.dump({"newspaper": [_article("Fresh Story", "City Hall")], "built_at": "2026-11-20T12:00:00+00:00"}, handle)

        record = daily.snapshot("2026-11-20")

        self.assertIsNotNone(record)
        self.assertEqual(self._feed_dates(), ["2026-11-20", "2026-11-19"])
        self.assertEqual(self._read_json(self.feed_path)["editions"][0]["lead"]["headline"], "Fresh Story")
        self.assertEqual(
            [entry["date"] for entry in self._read_json(self.index_path)],
            ["2026-11-20", "2026-11-19"],
        )

    def test_rebuild_failure_logs_and_returns_zero(self):
        self._write_day("2026-11-20", [_article("Story")])
        with patch.object(daily.reader, "rebuild_archive_and_feed", side_effect=RuntimeError("boom")):
            with self.assertLogs("daily", level="WARNING") as captured:
                count = daily.ensure_reader_feed()
        self.assertEqual(count, 0)
        self.assertTrue(any("_rebuild_index failed" in message for message in captured.output))

    def test_rebuild_loads_each_day_file_once(self):
        self._write_day("2026-11-19", [_article("Older Story")])
        self._write_day("2026-11-20", [_article("Newer Story")])
        calls = []
        original_load = reader.load_json

        def counting_load(path):
            calls.append(path)
            return original_load(path)

        with patch.object(daily.reader, "load_json", side_effect=counting_load):
            daily.ensure_reader_feed()

        self.assertEqual(len(calls), 2)
        self.assertEqual(len(set(calls)), 2)


if __name__ == "__main__":
    unittest.main()
