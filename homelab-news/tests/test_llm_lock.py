"""Tests for the cross-process newsroom LLM lock used by ``llm.complete``."""

import asyncio
import os
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import llm


class LockPathTests(unittest.TestCase):
    def test_lock_path_lives_in_data_dir_when_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(llm, "DATA_DIR", tmp):
                self.assertEqual(llm._lock_path(), os.path.join(tmp, "llm.lock"))

    def test_lock_path_falls_back_to_temp_dir_when_data_dir_unwritable(self):
        with patch.object(llm, "DATA_DIR", "/proc/homelab-news-unwritable"), \
                patch.object(llm.os, "access", lambda *args, **kwargs: False):
            self.assertEqual(
                llm._lock_path(),
                os.path.join(tempfile.gettempdir(), "homelab-news-llm.lock"))


class NewsroomLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock_path = os.path.join(self.temp.name, "llm.lock")
        patcher = patch.object(llm, "_lock_path", lambda: self.lock_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lock_serializes_concurrent_acquisitions(self):
        events = []

        async def worker(name):
            async with llm._newsroom_lock():
                events.append(f"{name}:start")
                await asyncio.sleep(0.05)
                events.append(f"{name}:end")

        async def run():
            await asyncio.gather(worker("a"), worker("b"))

        asyncio.run(run())
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0].split(":")[1], "start")
        self.assertEqual(events[1].split(":")[1], "end")
        self.assertEqual(events[0].split(":")[0], events[1].split(":")[0])
        self.assertEqual(events[2].split(":")[1], "start")
        self.assertEqual(events[3].split(":")[1], "end")
        self.assertEqual(events[2].split(":")[0], events[3].split(":")[0])
        self.assertNotEqual(events[0], events[2])
        self.assertTrue(os.path.exists(self.lock_path))

    def test_lock_releases_on_exception(self):
        events = []

        async def failing():
            try:
                async with llm._newsroom_lock():
                    events.append("held")
                    raise RuntimeError("boom")
            except RuntimeError:
                events.append("raised")

        asyncio.run(failing())
        self.assertEqual(events, ["held", "raised"])
        # The lock must be free for the next acquisition.
        asyncio.run(self._acquire_and_mark(events))
        self.assertEqual(events[-1], "reacquired")

    async def _acquire_and_mark(self, events):
        async with llm._newsroom_lock():
            events.append("reacquired")

    def test_release_runs_on_the_event_loop_thread(self):
        threads = []
        original = llm._release_lock

        def recording_release(handle):
            threads.append(threading.current_thread())
            original(handle)

        with patch.object(llm, "_release_lock", recording_release):
            asyncio.run(self._acquire_and_mark([]))
        self.assertEqual(threads, [threading.main_thread()])


class CompleteUsesLockTests(unittest.TestCase):
    def test_complete_wraps_the_http_request_in_the_newsroom_lock(self):
        events = []

        @asynccontextmanager
        async def fake_lock():
            events.append("lock:enter")
            try:
                yield
            finally:
                events.append("lock:exit")

        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        post = AsyncMock(return_value=resp)
        client = MagicMock()
        client.post = post
        cm = MagicMock()
        cm.__aenter__.return_value = client
        cm.__exit__ = AsyncMock(return_value=False)

        with patch.object(llm, "_newsroom_lock", fake_lock), \
                patch.object(llm.httpx, "AsyncClient", return_value=cm):
            result = asyncio.run(llm.complete(
                [{"role": "user", "content": "hi"}],
                max_tokens=10, temperature=0.1, url="http://model", model="m",
            ))

        self.assertEqual(result, {"choices": [{"message": {"content": "ok"}}]})
        self.assertEqual(events, ["lock:enter", "lock:exit"])
        post.assert_awaited_once()

    def test_lock_acquisition_failure_returns_none(self):
        @asynccontextmanager
        async def broken_lock():
            raise OSError("lock unavailable")
            yield  # pragma: no cover

        with patch.object(llm, "_newsroom_lock", broken_lock), \
                patch.object(llm.httpx, "AsyncClient") as client:
            result = asyncio.run(llm.complete(
                [{"role": "user", "content": "hi"}],
                max_tokens=10, temperature=0.1, url="http://model", model="m",
            ))
        self.assertIsNone(result)
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
