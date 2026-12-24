"""Read-only news reader API.

Serves the SPA from the pre-built reader feed index. Feed and
archive requests never open per-day archive files; the feed file is the single
source for published editions. Search is the only endpoint that needs the
archive directory, because its FTS index is built from article text there.

This module deliberately does not import ``web``: web includes this router, so
importing it back would be circular.
"""

import logging
import os
from datetime import date as calendar_date, datetime, timedelta

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from articles import SECTION_ORDER
import article_snapshots
from config import (
    ARCHIVE_DIR, ARCHIVE_INDEX, READER_FEED_FILE, ROLLING_FILE,
    SEARCH_INDEX_FILE, SITE_NAME, TODAY_FILE,
)
from reader_common import (
    cache_headers, clamp, clean, load_redacted, offset as offset_value, record_date, text, valid_date,
)
from reader_ops import ban_view
from reader import project_edition
from search import ensure_index, search_archive, search_current_articles

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reader")

FEED_LIMIT_MAX = 30
SEARCH_LIMIT_MAX = 50
_DAY_KEYS = ("date", "built_at", "generation_status", "lead", "sections", "investigations")


_feed_cache: tuple[str, int | None, dict] | None = None


def _load_feed() -> dict:
    """Return the reader feed, reloading it only when its mtime changes."""
    global _feed_cache
    try:
        stamp = os.stat(READER_FEED_FILE).st_mtime_ns
    except OSError:
        stamp = None
    if _feed_cache is not None and _feed_cache[0] == READER_FEED_FILE and _feed_cache[1] == stamp:
        return _feed_cache[2]
    data = load_redacted(READER_FEED_FILE)
    if not isinstance(data, dict):
        data = {"editions": []}
    _feed_cache = (READER_FEED_FILE, stamp, data)
    return data


def _reader_view(edition: dict) -> dict:
    """Whitelist one feed edition to the reader-facing projection shape."""
    return {key: edition.get(key) for key in _DAY_KEYS}


def _editions() -> list[dict]:
    """Return feed editions newest-first, deduplicated by date."""
    editions = []
    seen = set()
    for item in _load_feed().get("editions") or []:
        if not isinstance(item, dict):
            continue
        edition = _reader_view(item)
        edition_date = str(edition.get("date") or "")
        if not valid_date(edition_date) or edition_date in seen:
            continue
        seen.add(edition_date)
        editions.append(edition)
    editions.sort(key=lambda edition: edition["date"], reverse=True)
    return editions


def _live_edition() -> tuple[dict, dict] | tuple[None, None]:
    """Project the live today document and its source record, or (None, None)."""
    record = load_redacted(TODAY_FILE)
    if not isinstance(record, dict):
        return None, None
    newspaper = record.get("newspaper")
    if not isinstance(newspaper, list) or not newspaper:
        return None, None
    edition = project_edition(record)
    edition["date"] = record_date(record)
    edition["live"] = True
    return edition, record


def _feed_stream() -> tuple[list[dict], dict | None]:
    """Return live and archived editions as one deduplicated newest-first stream.

    The live projection replaces an archived copy of the same date. It stays in
    the stream for cursor pages too, so a stale live date cannot be skipped.
    Returns the stream and the live source record, when a live edition exists.
    """
    editions = _editions()
    live, record = _live_edition()
    if live is None:
        return editions, None
    stream = [live] + [edition for edition in editions if edition["date"] != live["date"]]
    stream.sort(key=lambda edition: edition["date"], reverse=True)
    return stream, record


def _article_count(edition: dict) -> int:
    count = 1 if edition.get("lead") else 0
    for section in edition.get("sections") or []:
        if isinstance(section, dict):
            count += len(section.get("articles") or [])
    return count


def _headline(edition: dict) -> str:
    lead = edition.get("lead")
    if isinstance(lead, dict) and lead.get("headline"):
        return str(lead["headline"])
    for section in edition.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for article in section.get("articles") or []:
            if isinstance(article, dict) and article.get("headline"):
                return str(article["headline"])
    return ""


@router.get("/meta")
def meta():
    """Return the publication name and ordered section list."""
    return JSONResponse(
        {"site_name": SITE_NAME, "sections": list(SECTION_ORDER)},
        headers=cache_headers(300),
    )


@router.get("/feed")
def feed(before: str | None = None, limit: int = 8):
    """Return a page of published editions, newest-first."""
    limit = clamp(limit, 1, FEED_LIMIT_MAX)
    if before is not None and not valid_date(before):
        raise HTTPException(status_code=400, detail="before must be YYYY-MM-DD")
    stream, live_record = _feed_stream()
    if before is None:
        pool = stream
    else:
        # ``before`` is an inclusive upper bound so the cursor returned as the
        # previous page's oldest date minus one day tiles every date without gaps.
        pool = [edition for edition in stream if edition["date"] <= before]
    page = pool[:limit]
    records_by_date = {}
    if live_record is not None:
        live = next((edition for edition in page if edition.get("live") is True), None)
        if live is not None:
            records_by_date[live["date"]] = live_record
    article_snapshots.remember(page, records_by_date)
    if not page:
        next_before = None
    else:
        oldest = page[-1]["date"]
        has_older = any(edition["date"] < oldest for edition in stream)
        next_before = ((calendar_date.fromisoformat(oldest) - timedelta(days=1)).isoformat()
                       if has_older else None)
    return JSONResponse(
        {"editions": page, "next_before": next_before},
        headers=cache_headers(None),
    )


@router.get("/archive")
def archive_index():
    """Return archive editions grouped by month, newest-first."""
    months: dict[str, list[dict]] = {}
    for edition in _editions():
        editions = months.setdefault(edition["date"][:7], [])
        editions.append({
            "date": edition["date"],
            "headline": _headline(edition),
            "article_count": _article_count(edition),
        })
    grouped = [
        {
            "month": month,
            "label": datetime.strptime(month, "%Y-%m").strftime("%B %Y"),
            "editions": months[month],
        }
        for month in sorted(months, reverse=True)
    ]
    return JSONResponse({"months": grouped}, headers=cache_headers(300))


@router.get("/archive/{date}")
def archive_day(date: str):
    """Return one projected edition from the feed index.

    The live edition stays out of the feed until the daily archive job runs, so
    its own date falls back to the live document; no per-day archive file is read.
    """
    if not valid_date(date):
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    for edition in _editions():
        if edition["date"] == date:
            return JSONResponse(edition, headers=cache_headers(3600))
    live, record = _live_edition()
    if live is not None and live["date"] == date:
        article_snapshots.remember([live], {date: record})
        return JSONResponse({**live, "live": True}, headers=cache_headers(None))
    raise HTTPException(status_code=404, detail="edition not found")


REPORT_MESSAGE_MAX = 220
_ISSUE_FIELDS = ("source", "level", "count", "first_seen", "last_seen")


def _report_issues(records) -> list[dict]:
    issues = []
    for record in records if isinstance(records, list) else []:
        if isinstance(record, dict):
            issue = {field: record.get(field) for field in _ISSUE_FIELDS}
            issue["message"] = clean(record.get("message"), REPORT_MESSAGE_MAX)
            try:
                issue["count"] = int(issue.get("count") or 1)
            except (TypeError, ValueError):
                issue["count"] = 1
            issue["level"] = text(issue.get("level"))
            issues.append(issue)
    return issues


@router.get("/archive/{date}/report")
def archive_report(date: str, offset: int = 0, limit: int = 50):
    """Return one archived day's operational report; only CrowdSec bans are paged."""
    if not valid_date(date):
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
    path = os.path.join(ARCHIVE_DIR, f"{date}.json")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="report not found")
    record = load_redacted(path)
    if not isinstance(record, dict):
        raise HTTPException(status_code=404, detail="report not found")
    offset = offset_value(offset)
    limit = clamp(limit, 1, 100)
    raw_bans = record.get("bans")
    bans = [ban for ban in raw_bans if isinstance(ban, dict)] if isinstance(raw_bans, list) else []
    cf = [ban for ban in bans if ban.get("source") != "crowdsec"]
    cs = [ban for ban in bans if ban.get("source") == "crowdsec"]
    return JSONResponse({
        "date": date,
        "docker": {
            "issues": _report_issues(record.get("docker_issues")),
            "analysis": text(record.get("docker_analysis")),
        },
        "loki": {
            "issues": _report_issues(record.get("loki_issues")),
            "analysis": text(record.get("loki_analysis")),
        },
        "bans": {
            "cf": [ban_view(ban) for ban in cf],
            "cs": [ban_view(ban) for ban in cs[offset:offset + limit]],
            "cs_total": len(cs),
            "has_more": offset + limit < len(cs),
        },
    }, headers=cache_headers(3600))


def _current_results(query: str, href: str) -> list[dict]:
    record = load_redacted(TODAY_FILE if href == "/" else ROLLING_FILE)
    if not isinstance(record, dict):
        return []
    result_date = record_date(record)
    results = []
    for article in search_current_articles(record.get("newspaper") or [], query):
        if not isinstance(article, dict):
            continue
        results.append({
            "date": result_date,
            "headline": str(article.get("headline") or ""),
            "blurb": str(article.get("blurb") or ""),
            "section": str(article.get("section") or ""),
            "href": href,
        })
    return results


@router.get("/search")
def search(q: str = "", limit: int = 25):
    """Search live and archived articles."""
    limit = clamp(limit, 1, SEARCH_LIMIT_MAX)
    query = q.strip()
    if not query:
        return JSONResponse({"query": q, "results": []}, headers=cache_headers(None))
    results = _current_results(query, "/")
    results += _current_results(query, "/current")
    ensure_index(SEARCH_INDEX_FILE, ARCHIVE_DIR, ARCHIVE_INDEX)
    for row in search_archive(SEARCH_INDEX_FILE, query, limit=limit):
        results.append({
            "date": row.get("date") or "",
            "headline": row.get("headline") or "",
            "blurb": row.get("blurb") or "",
            "section": row.get("section") or "",
            "href": f"/archive/{row.get('date') or ''}",
        })
    return JSONResponse(
        {"query": q, "results": results[:limit]},
        headers=cache_headers(None),
    )
