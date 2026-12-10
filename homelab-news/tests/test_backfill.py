"""Backfill: per-day processing and daily/weekly/monthly archive writes."""

import logging
import os
import sys
import tempfile
import unittest
from datetime import date
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# backfill.py calls logging.basicConfig at import; keep that from leaking a
# stdout handler / INFO level into the rest of the suite.
_root = logging.getLogger()
_saved = (list(_root.handlers), _root.level)
import backfill  # noqa: E402
import lib  # noqa: E402
_root.handlers[:] = _saved[0]
_root.setLevel(_saved[1])

from storage import load_json, save_json  # noqa: E402

DAY = date(2026, 1, 5)
ISSUE = {"message": "disk error on example.test", "count": 2}
UNREACHABLE = {"message": "Could not reach Loki at example.test"}


class _Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = os.path.join(self.tmp.name, "archive.json")
        self.periodic = os.path.join(self.tmp.name, "periodic.json")
        for p in (
            patch.object(backfill, "ARCHIVE_FILE", self.archive),
            patch.object(backfill, "PERIODIC_FILE", self.periodic),
            patch.object(backfill, "log", MagicMock()),
        ):
            p.start()
            self.addCleanup(p.stop)


class ProcessDayTests(_Base):
    async def process(self, issues, **kw):
        loki = AsyncMock(return_value=issues)
        news = create_autospec(lib.generate_newspaper, return_value=[{"headline": "H"}])
        analysis = AsyncMock(return_value="analysis")
        with patch.object(backfill, "check_loki", loki), \
             patch.object(backfill, "generate_newspaper", news), \
             patch.object(backfill, "llm_analysis", analysis):
            entry = await backfill.process_day(DAY, **kw)
        return entry, loki, news, analysis

    async def test_dry_run_skips_llm_and_writes_nothing(self):
        entry, loki, news, analysis = await self.process([ISSUE, UNREACHABLE], dry_run=True, no_llm=True)
        self.assertEqual(set(entry), {"date", "newspaper", "docker_issues", "loki_issues",
                                      "loki_collection", "loki_analysis", "bans", "backfilled"})
        self.assertEqual(entry["date"], "2026-01-05")
        self.assertEqual(entry["loki_issues"], [ISSUE])  # unreachable marker filtered
        self.assertEqual(entry["newspaper"], [])
        self.assertIsNone(entry["loki_analysis"])
        self.assertTrue(entry["backfilled"])
        news.assert_not_awaited()
        analysis.assert_not_awaited()
        self.assertEqual(loki.await_args.kwargs["start"].isoformat(), "2026-01-05T00:00:00+00:00")
        self.assertEqual(loki.await_args.kwargs["end"].isoformat(), "2026-01-06T00:00:00+00:00")
        self.assertFalse(os.path.exists(self.archive))

    async def test_no_llm_without_dry_run_still_skips_llm(self):
        entry, _, news, _ = await self.process([ISSUE], dry_run=False, no_llm=True)
        self.assertEqual(entry["newspaper"], [])
        news.assert_not_awaited()

    async def test_llm_path_generates_newspaper(self):
        entry, _, news, analysis = await self.process([ISSUE], dry_run=False, no_llm=False)
        self.assertEqual(entry["newspaper"], [{"headline": "H"}])
        self.assertEqual(entry["loki_analysis"], "analysis")
        self.assertEqual(news.await_args.kwargs["loki_issues"], [ISSUE])
        self.assertEqual(analysis.await_args.args[1], "network/syslog (2026-01-05)")

    async def test_no_real_issues_skips_llm(self):
        entry, _, news, _ = await self.process([UNREACHABLE], dry_run=False, no_llm=False)
        self.assertEqual(entry["loki_issues"], [])
        news.assert_not_awaited()

    async def test_falsy_newspaper_becomes_empty_list(self):
        loki = AsyncMock(return_value=[ISSUE])
        with patch.object(backfill, "check_loki", loki), \
             patch.object(backfill, "generate_newspaper", AsyncMock(return_value=None)), \
             patch.object(backfill, "llm_analysis", AsyncMock(return_value=None)):
            entry = await backfill.process_day(DAY, dry_run=False, no_llm=False)
        self.assertEqual(entry["newspaper"], [])


class DailyBackfillTests(_Base):
    async def run_daily(self, start, end, dry_run, existing=None, fail_on=None):
        if existing is not None:
            save_json(self.archive, existing)

        async def fake_process(d, dry_run, no_llm):
            if d == fail_on:
                raise RuntimeError("loki down")
            return {"date": d.isoformat(), "newspaper": [], "loki_issues": [], "bans": [], "backfilled": True}

        with patch.object(backfill, "process_day", side_effect=fake_process) as pd:
            await backfill.run_daily_backfill(start, end, dry_run=dry_run, no_llm=True)
        return pd

    async def test_saves_new_days_newest_first_and_skips_existing(self):
        pd = await self.run_daily(date(2026, 1, 1), date(2026, 1, 3), False,
                                  existing=[{"date": "2026-01-02"}])
        self.assertEqual([c.args[0] for c in pd.call_args_list], [date(2026, 1, 1), date(2026, 1, 3)])
        self.assertEqual([r["date"] for r in load_json(self.archive)],
                         ["2026-01-03", "2026-01-02", "2026-01-01"])

    async def test_dry_run_writes_nothing(self):
        pd = await self.run_daily(date(2026, 1, 1), date(2026, 1, 2), True)
        self.assertEqual(pd.call_count, 2)
        self.assertFalse(os.path.exists(self.archive))

    async def test_failed_day_is_skipped_not_fatal(self):
        await self.run_daily(date(2026, 1, 1), date(2026, 1, 2), False, fail_on=date(2026, 1, 1))
        self.assertEqual([r["date"] for r in load_json(self.archive)], ["2026-01-02"])

    async def test_nothing_to_do(self):
        pd = await self.run_daily(date(2026, 1, 1), date(2026, 1, 1), False, existing=[{"date": "2026-01-01"}])
        pd.assert_not_called()


class WeeklyMonthlyTests(_Base):
    def seed_archive(self):
        # Mon 2026-01-05 .. Tue 2026-01-06 (ISO week 2); one empty-newspaper day ignored.
        save_json(self.archive, [
            {"date": "2026-01-05", "newspaper": [{"headline": "a"}], "bans": [{"ip": "203.0.113.1", "category": "env file sweep"}]},
            {"date": "2026-01-06", "newspaper": [{"headline": "b"}], "bans": []},
            {"date": "2026-01-07", "newspaper": [], "bans": []},
        ])

    async def test_weekly_dry_run_writes_nothing(self):
        self.seed_archive()
        gen = AsyncMock()
        with patch.object(backfill, "generate_periodic_summary", gen):
            await backfill.run_weekly_backfill(dry_run=True)
        gen.assert_not_awaited()
        self.assertFalse(os.path.exists(self.periodic))

    async def test_weekly_builds_and_is_idempotent(self):
        self.seed_archive()
        gen = AsyncMock(return_value=[{"headline": "week"}])
        with patch.object(backfill, "generate_periodic_summary", gen):
            await backfill.run_weekly_backfill(dry_run=False)
            await backfill.run_weekly_backfill(dry_run=False)
        self.assertEqual(gen.await_count, 1)
        weekly = load_json(self.periodic)["weekly"]
        self.assertEqual(len(weekly), 1)
        self.assertEqual(weekly[0]["week_start"], "2026-01-05")
        self.assertEqual(weekly[0]["period"], "2026-01-05 to 2026-01-06")
        self.assertEqual(weekly[0]["articles"], [{"headline": "week"}])
        entries = gen.await_args.args[2]
        self.assertEqual([e["period"] for e in entries], ["2026-01-05", "2026-01-06"])

    async def test_weekly_no_articles_saves_nothing(self):
        self.seed_archive()
        with patch.object(backfill, "generate_periodic_summary", AsyncMock(return_value=[])):
            await backfill.run_weekly_backfill(dry_run=False)
        self.assertFalse(os.path.exists(self.periodic))

    async def test_weekly_empty_archive(self):
        gen = AsyncMock()
        with patch.object(backfill, "generate_periodic_summary", gen):
            await backfill.run_weekly_backfill(dry_run=False)
        gen.assert_not_awaited()

    async def test_monthly_builds_from_weeklies(self):
        save_json(self.periodic, {"weekly": [
            {"week_start": "2026-01-05", "period": "2026-01-05 to 2026-01-11", "articles": [{"h": 1}]},
            {"week_start": "2026-01-12", "period": "2026-01-12 to 2026-01-18", "articles": []},
        ]})
        gen = AsyncMock(return_value=[{"headline": "month"}])
        with patch.object(backfill, "generate_periodic_summary", gen):
            await backfill.run_monthly_backfill(dry_run=False)
            await backfill.run_monthly_backfill(dry_run=False)
        self.assertEqual(gen.await_count, 1)
        self.assertEqual(gen.await_args.args[:2], ("month", "January 2026"))
        monthly = load_json(self.periodic)["monthly"]
        self.assertEqual([m["month"] for m in monthly], ["2026-01"])

    async def test_monthly_without_weeklies_and_dry_run(self):
        gen = AsyncMock()
        with patch.object(backfill, "generate_periodic_summary", gen):
            await backfill.run_monthly_backfill(dry_run=False)
            save_json(self.periodic, {"weekly": [
                {"week_start": "2026-01-05", "period": "p", "articles": [{"h": 1}]}]})
            await backfill.run_monthly_backfill(dry_run=True)
        gen.assert_not_awaited()
        self.assertNotIn("monthly", load_json(self.periodic))


if __name__ == "__main__":
    unittest.main()
