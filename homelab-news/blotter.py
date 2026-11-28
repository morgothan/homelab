"""Shared Police Blotter source cache.

``check_fail2ban_bans`` reads up to 60 MB of Traefik access log and queries the
CrowdSec LAPI on every call. Both the classic ``/api/bans`` endpoints and the
reader blotter render the same data, so they share one short-lived cache here
instead of running duplicate access-log scans per page load.
"""

import asyncio
import time
from typing import Optional

from security import check_fail2ban_bans

# Bans change at most every few minutes; this only absorbs page-load bursts.
BLOTTER_TTL = 60

_cache: Optional[tuple[list[dict], list[dict], float]] = None  # (bans, probes, ts)
_lock: Optional[asyncio.Lock] = None
_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _lock_for_loop() -> asyncio.Lock:
    """Return the refresh lock, rebinding it when the running loop changes."""
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock = asyncio.Lock()
        _lock_loop = loop
    return _lock


def _fresh() -> bool:
    return _cache is not None and time.monotonic() - _cache[2] <= BLOTTER_TTL


async def get_blotter() -> tuple[list[dict], list[dict]]:
    """Return ``(bans, probes)`` from the shared 60 s cache, scanning when stale."""
    global _cache
    if not _fresh():
        async with _lock_for_loop():
            if not _fresh():
                bans, probes = await check_fail2ban_bans()
                _cache = (bans, probes, time.monotonic())
    bans, probes, _ = _cache
    return bans, probes
