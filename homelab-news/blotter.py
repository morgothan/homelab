"""Shared Police Blotter source cache.

``check_fail2ban_bans`` reads up to 60 MB of Traefik access log and queries the
CrowdSec LAPI on every call. Both the classic ``/api/bans`` endpoints and the
reader blotter render the same data, so they share one short-lived cache here
instead of running duplicate access-log scans per page load.
"""

import time
from typing import Optional

from security import check_fail2ban_bans

# Bans change at most every few minutes; this only absorbs page-load bursts.
BLOTTER_TTL = 60

_cache: Optional[tuple[list[dict], list[dict], float]] = None  # (bans, probes, ts)


async def get_blotter() -> tuple[list[dict], list[dict]]:
    """Return ``(bans, probes)`` from the shared 60 s cache, scanning when stale."""
    global _cache
    now = time.monotonic()
    if _cache is None or now - _cache[2] > BLOTTER_TTL:
        bans, probes = await check_fail2ban_bans()
        _cache = (bans, probes, now)
    else:
        bans, probes, _ = _cache
    return bans, probes
