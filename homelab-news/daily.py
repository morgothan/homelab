"""Daily worker: snapshots today.json into the archive at midnight UTC.

No LLM calls — the last hourly today.py run already covers ~23h of the day.
"""

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import reader
import newsroom_db
from config import ARCHIVE_DIR, ARCHIVE_FILE, ARCHIVE_INDEX, DATA_DIR, READER_FEED_FILE, TODAY_FILE
from hindsight import hindsight_retain_newspaper
from storage import load_json, save_json
from runtime import configure_logging

_ET = ZoneInfo("America/New_York")

configure_logging("daily")
log = logging.getLogger("daily")


def _rebuild_index() -> int:
    """Rebuild the archive index and reader feed from a single archive scan.

    Returns the number of editions written, or 0 when the rebuild failed.
    """
    try:
        count = reader.rebuild_archive_and_feed(ARCHIVE_DIR, ARCHIVE_INDEX, READER_FEED_FILE)
    except Exception as e:
        log.warning("_rebuild_index failed: %s", e)
        return 0
    log.info("Rebuilt archive index and reader feed (%d editions)", count)
    return count


def _newest_archive_day_mtime() -> float:
    """Return the newest mtime among per-day archive files, or 0 if none."""
    newest = 0.0
    try:
        names = os.listdir(ARCHIVE_DIR)
    except OSError:
        return newest
    for name in names:
        if not name.endswith(".json") or name == "index.json":
            continue
        try:
            newest = max(newest, os.path.getmtime(os.path.join(ARCHIVE_DIR, name)))
        except OSError:
            continue
    return newest


def ensure_reader_feed() -> int:
    """Backfill the reader feed when missing or older than the archive.

    The worker owns index freshness while running, so a feed newer than both the
    archive index and the newest archive day file is left alone. Returns the
    edition count rebuilt, or 0 when the feed was already fresh or the rebuild failed.
    """
    try:
        feed_mtime = os.path.getmtime(READER_FEED_FILE)
    except OSError:
        feed_mtime = None
    fresh = False
    if feed_mtime is not None:
        try:
            index_mtime = os.path.getmtime(ARCHIVE_INDEX)
        except OSError:
            index_mtime = None
        fresh = (
            index_mtime is not None
            and feed_mtime >= index_mtime
            and feed_mtime >= _newest_archive_day_mtime()
        )
    if fresh:
        log.info("Reader feed is up to date")
        return 0
    return _rebuild_index()


def _migrate_archive_if_needed() -> None:
    """One-time migration: split legacy archive.json into per-day files."""
    if not os.path.exists(ARCHIVE_FILE):
        return
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    records = load_json(ARCHIVE_FILE) or []
    migrated = 0
    for rec in records:
        date_str = rec.get("date")
        if not date_str:
            continue
        day_path = os.path.join(ARCHIVE_DIR, f"{date_str}.json")
        if not os.path.exists(day_path):
            save_json(day_path, rec)
            migrated += 1
    _rebuild_index()
    os.rename(ARCHIVE_FILE, ARCHIVE_FILE + ".migrated")
    log.info("Migrated %d archive records to per-day files", migrated)


def snapshot(date_str: str) -> "dict | None":
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    day_path = os.path.join(ARCHIVE_DIR, f"{date_str}.json")

    if os.path.exists(day_path):
        log.info("Archive already exists for %s, skipping", date_str)
        return None

    today = load_json(TODAY_FILE)
    if not today:
        log.warning("No today.json available to archive for %s", date_str)
        return None

    newspaper = today.get("newspaper") or []
    if not newspaper:
        log.warning("Today's newspaper is empty for %s — archiving operational data", date_str)

    record = {
        "date": date_str,
        "built_at": today.get("built_at", datetime.now(timezone.utc).isoformat()),
        "docker_issues":   today.get("docker_issues") or [],
        "docker_analysis": today.get("docker_analysis"),
        "loki_issues":     today.get("loki_issues") or [],
        "loki_collection": today.get("loki_collection") or {},
        "loki_analysis":   today.get("loki_analysis"),
        "bans":            today.get("bans") or [],
        "newspaper":       newspaper,
        "investigations":  today.get("investigations") or [],
        "generation_status": today.get("generation_status", "ok" if newspaper else "empty"),
        "capabilities":    today.get("capabilities") or {},
        "configuration":   today.get("configuration") or {},
    }
    save_json(day_path, record)
    _rebuild_index()
    log.info("Archived %s edition (%d articles)", date_str, len(newspaper))
    return record


async def main() -> None:
    _migrate_archive_if_needed()
    ensure_reader_feed()

    while True:
        now = datetime.now(_ET)
        next_run = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        wait = (next_run - now).total_seconds()
        log.info("Next daily archive in %.0fs (at %s ET)", wait, next_run.strftime("%Y-%m-%d %H:%M"))
        await asyncio.sleep(wait)

        yesterday = (datetime.now(_ET) - timedelta(days=1)).strftime("%Y-%m-%d")
        try:
            record = snapshot(yesterday)
            if record:
                await hindsight_retain_newspaper(yesterday, record["newspaper"])
        except Exception as e:
            log.error("Daily archive failed: %s", e)
        # A live WAL database copied mid-write may be torn; Kopia snapshots this copy.
        await asyncio.to_thread(newsroom_db.backup, os.path.join(DATA_DIR, "newsroom.backup.db"))


if __name__ == "__main__":
    asyncio.run(main())
