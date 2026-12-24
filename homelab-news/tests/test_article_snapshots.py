"""Article snapshots: remembered live story text, bounded store, and lookup."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import article_snapshots
import investigations


def _article(headline, blurb="", section="Weather"):
    return {"headline": headline, "blurb": blurb, "section": section}


def _edition(date_str, live=True, lead=None, sections=None, built_at=None):
    return {
        "date": date_str,
        "built_at": built_at or f"{date_str}T12:00:00+00:00",
        "lead": lead,
        "sections": sections or [],
        "live": live,
    }


def _projected(article):
    return {
        "article_id": investigations.article_fingerprint(article),
        **article,
    }


class ArticleSnapshotsTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "article_snapshots.json")
        patcher = patch.object(article_snapshots, "ARTICLE_SNAPSHOTS_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _stored(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)


class RememberTests(ArticleSnapshotsTestCase):
    def test_remember_records_live_lead_and_section_story_fields(self):
        lead = _projected(_article("Lead Story", "Lead blurb", "Weather"))
        story = _projected(_article("Section Story", "Section blurb", "City Hall"))
        edition = _edition("2026-11-27", lead=lead,
                          sections=[{"name": "City Hall", "articles": [story]}])

        article_snapshots.remember([edition])

        stored = self._stored()["articles"]
        self.assertEqual(set(stored), {lead["article_id"], story["article_id"]})
        entry = stored[story["article_id"]]
        self.assertEqual(entry["date"], "2026-11-27")
        self.assertEqual(entry["headline"], "Section Story")
        self.assertEqual(entry["blurb"], "Section blurb")
        self.assertEqual(entry["section"], "City Hall")
        self.assertTrue(entry["captured_at"])

    def test_remember_ignores_archived_and_malformed_editions(self):
        article = _projected(_article("Archived Story"))
        article_snapshots.remember([
            _edition("2026-11-26", live=False, lead=article),
            {"date": "", "live": True, "lead": _projected(_article("Dateless"))},
            "not-an-edition",
        ])

        self.assertFalse(os.path.exists(self.path))
        self.assertIsNone(article_snapshots.find(article["article_id"], "2026-11-26"))

    def test_remember_keeps_the_first_snapshot_for_an_id(self):
        article = _projected(_article("Stable Story", "Original blurb"))
        article_snapshots.remember([_edition("2026-11-27", lead=article)])
        article_snapshots.remember([_edition("2026-11-27", lead=article)])

        entries = self._stored()["articles"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[article["article_id"]]["blurb"], "Original blurb")

    def test_remember_redacts_credentials_from_story_text(self):
        article = _projected(_article("Leaky Story", "api_key=TESTVALUE appeared in logs"))
        article_snapshots.remember([_edition("2026-11-27", lead=article)])

        entry = self._stored()["articles"][article["article_id"]]
        self.assertNotIn("TESTVALUE", entry["blurb"])
        self.assertIn("[REDACTED]", entry["blurb"])

    def test_remember_skips_file_read_for_known_ids(self):
        article = _projected(_article("Lead Story", "Lead blurb", "Weather"))
        edition = _edition("2026-11-27", lead=article)
        article_snapshots.remember([edition])
        with patch.object(article_snapshots.storage, "load_json", side_effect=AssertionError("read")):
            article_snapshots.remember([edition])

    def test_failed_save_is_retried_on_next_remember(self):
        article = _projected(_article("Lead Story", "Lead blurb", "Weather"))
        edition = _edition("2026-11-27", lead=article)
        with patch.object(article_snapshots.storage, "save_json", return_value=False):
            article_snapshots.remember([edition])
        self.assertFalse(os.path.exists(self.path))
        article_snapshots.remember([edition])
        self.assertIn(article["article_id"], self._stored()["articles"])

    def test_remember_caps_the_store_at_the_newest_entries(self):
        editions = [
            _edition("2026-11-27", lead=_projected(_article(f"Story {index}")))
            for index in range(article_snapshots.MAX_SNAPSHOTS + 5)
        ]

        article_snapshots.remember(editions)

        entries = self._stored()["articles"]
        self.assertEqual(len(entries), article_snapshots.MAX_SNAPSHOTS)
        self.assertNotIn(
            investigations.article_fingerprint({"headline": "Story 0", "blurb": ""}),
            entries,
        )
        self.assertIn(
            investigations.article_fingerprint({"headline": "Story 504", "blurb": ""}),
            entries,
        )


    def test_remember_records_bounded_issue_rows_for_live_edition_dates(self):
        article = _projected(_article("Issue Story"))
        record = {
            "docker_issues": [
                {"source": "unifi-poller", "level": "error", "count": 12,
                 "message": "Failed to collect events", "first_seen": "t1", "last_seen": "t2",
                 "extra": "dropped"},
            ],
            "loki_issues": [
                {"source": "resolver", "level": "warn", "count": 2, "message": "slow"},
            ],
        }

        article_snapshots.remember([_edition("2026-11-27", lead=article)],
                                   {"2026-11-27": record})

        stored = self._stored()["issues"]["2026-11-27"]
        self.assertEqual(len(stored), 2)
        self.assertEqual(stored[0]["source"], "unifi-poller")
        self.assertEqual(stored[0]["level"], "error")
        self.assertEqual(stored[0]["first_seen"], "t1")
        self.assertNotIn("extra", stored[0])
        self.assertEqual(stored[1]["source"], "resolver")

    def test_remember_keeps_the_first_issue_capture_for_a_date(self):
        article = _projected(_article("Issue Story"))
        edition = _edition("2026-11-27", lead=article)
        article_snapshots.remember([edition], {"2026-11-27": {
            "docker_issues": [{"source": "first", "level": "error", "count": 1, "message": "one"}]}})
        article_snapshots.remember([edition], {"2026-11-27": {
            "docker_issues": [{"source": "second", "level": "error", "count": 1, "message": "two"}]}})

        stored = self._stored()["issues"]["2026-11-27"]
        self.assertEqual([row["source"] for row in stored], ["first"])

    def test_remember_caps_issue_rows_and_dates(self):
        for index in range(article_snapshots.MAX_ISSUE_DATES + 2):
            date = f"2026-{index // 28 + 1:02d}-{index % 28 + 1:02d}"
            article = _projected(_article(f"Issue Story {index}"))
            rows = [{"source": f"svc-{row}", "level": "error", "count": 1, "message": "m"}
                    for row in range(article_snapshots.MAX_ISSUES_PER_DATE + 3)]
            article_snapshots.remember([_edition(date, lead=article)],
                                       {date: {"docker_issues": rows}})

        stored = self._stored()["issues"]
        self.assertEqual(len(stored), article_snapshots.MAX_ISSUE_DATES)
        self.assertNotIn("2026-01-01", stored)
        newest_date = f"2026-{article_snapshots.MAX_ISSUE_DATES // 28 + 1:02d}-" \
                      f"{(article_snapshots.MAX_ISSUE_DATES + 1) % 28 + 1:02d}"
        self.assertIn(newest_date, stored)
        newest_rows = stored[newest_date]
        self.assertEqual(len(newest_rows), article_snapshots.MAX_ISSUES_PER_DATE)
        self.assertEqual(newest_rows[0]["source"], "svc-0")
        self.assertNotIn(f"svc-{article_snapshots.MAX_ISSUES_PER_DATE}",
                         [row["source"] for row in newest_rows])


class FindTests(ArticleSnapshotsTestCase):
    def test_find_returns_story_copy_for_a_matching_date(self):
        article = _projected(_article("Found Story", "Found blurb", "Public Works"))
        article_snapshots.remember([_edition("2026-11-27", lead=article)])

        found = article_snapshots.find(article["article_id"], "2026-11-27")

        self.assertEqual(found, {"headline": "Found Story", "blurb": "Found blurb",
                                 "section": "Public Works"})

    def test_find_returns_story_image_fields_when_remembered(self):
        article = _projected({
            **_article("Chart Story", "Chart blurb", "Weather"),
            "image": "/images/charts/2026-11-27-ups-load.svg",
            "image_alt": "UPS load (%), last 24 hours",
        })
        article_snapshots.remember([_edition("2026-11-27", lead=article)])

        found = article_snapshots.find(article["article_id"], "2026-11-27")

        self.assertEqual(found["image"], "/images/charts/2026-11-27-ups-load.svg")
        self.assertEqual(found["image_alt"], "UPS load (%), last 24 hours")
        self.assertEqual(found["headline"], "Chart Story")

    def test_find_rejects_a_date_mismatch(self):
        article = _projected(_article("Yesterday Story"))
        article_snapshots.remember([_edition("2026-11-26", lead=article)])

        self.assertIsNone(article_snapshots.find(article["article_id"], "2026-11-27"))

    def test_find_returns_none_for_an_unknown_id(self):
        self.assertIsNone(article_snapshots.find("0" * 20, "2026-11-27"))

    def test_find_issues_returns_remembered_rows_for_the_story_date(self):
        article = _projected(_article("Issue Story"))
        article_snapshots.remember(
            [_edition("2026-11-27", lead=article)],
            {"2026-11-27": {"loki_issues": [
                {"source": "resolver", "level": "error", "count": 3, "message": "failed"}]}})

        issues = article_snapshots.find_issues(article["article_id"], "2026-11-27")

        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["message"], "failed")

    def test_find_issues_returns_empty_for_unknown_or_mismatched_story(self):
        article = _projected(_article("Issue Story"))
        article_snapshots.remember(
            [_edition("2026-11-27", lead=article)],
            {"2026-11-27": {"loki_issues": [
                {"source": "resolver", "level": "error", "count": 3, "message": "failed"}]}})

        self.assertEqual(article_snapshots.find_issues("0" * 20, "2026-11-27"), [])
        self.assertEqual(article_snapshots.find_issues(article["article_id"], "2026-11-26"), [])
