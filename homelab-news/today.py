"""Hourly worker: fetches today's logs (midnight to now) and generates the front-page newspaper."""

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import TODAY_FILE, UPDATE_INTERVAL
from lib import run_news_cycle
from runtime import run_loop, configure_logging

configure_logging("today")
log = logging.getLogger("today")

_ET = ZoneInfo("America/New_York")


# The run at the midnight tick closes out the previous day, so daily.py's 00:01
# snapshot archives that day rather than the first seconds of the new one.
_MIDNIGHT_GRACE = timedelta(minutes=5)


def edition_since(now: datetime) -> datetime:
    """Return local midnight of the edition day (NOW minus a short grace)."""
    return (now.astimezone(_ET) - _MIDNIGHT_GRACE).replace(
        hour=0, minute=0, second=0, microsecond=0)


async def run() -> None:
    since = edition_since(datetime.now(_ET))
    log.info("Refreshing today's front page (since %s ET)", since.strftime("%Y-%m-%d"))
    await run_news_cycle(since, TODAY_FILE)


async def main() -> None:
    await run_loop(run, UPDATE_INTERVAL, log)


if __name__ == "__main__":
    asyncio.run(main())
