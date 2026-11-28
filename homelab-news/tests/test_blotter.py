"""Single-flight enrichment and single-scan blotter refresh."""

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import blotter
import security


class ScheduleEnrichmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        security._enrichment_task = None

    async def test_schedule_enrichment_single_flight(self):
        gate = asyncio.Event()

        async def slow(ips, abuse_only_ips=None):
            await gate.wait()
            return {}

        with patch.object(security, "enrich_ips", AsyncMock(side_effect=slow)):
            self.assertTrue(security.schedule_enrichment(["192.0.2.1"], set()))
            self.assertFalse(security.schedule_enrichment(["192.0.2.1"], set()))
            task = security._enrichment_task
            gate.set()
            await task
            await asyncio.sleep(0)
            self.assertTrue(security.schedule_enrichment(["192.0.2.1"], set()))
            await security._enrichment_task

    async def test_failed_enrichment_clears_guard(self):
        with patch.object(security, "enrich_ips", AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertTrue(security.schedule_enrichment(["192.0.2.1"], set()))
            task = security._enrichment_task
            with self.assertLogs(security.log, level="WARNING"):
                await asyncio.wait([task])
                await asyncio.sleep(0)
            self.assertIsNone(security._enrichment_task)
            self.assertTrue(security.schedule_enrichment(["192.0.2.1"], set()))
            await asyncio.wait([security._enrichment_task])
            await asyncio.sleep(0)


class GetBlotterTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_blotter_concurrent_misses_scan_once(self):
        async def scan():
            await asyncio.sleep(0.01)
            return [], []

        mock = AsyncMock(side_effect=scan)
        blotter._cache = None
        with patch.object(blotter, "check_fail2ban_bans", mock):
            await asyncio.gather(blotter.get_blotter(), blotter.get_blotter(), blotter.get_blotter())
        self.assertEqual(mock.await_count, 1)
        blotter._cache = None


if __name__ == "__main__":
    unittest.main()
