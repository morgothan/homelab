"""Bounded story snapshots for live article ids.

Live editions are regenerated often, so a reader page loaded before a rebuild can
link to an article fingerprint the current edition no longer carries. Keeping a
small copy of the reader-facing story text per id lets the investigation desk
answer for a retired id instead of failing the link outright.

The store is a single JSON document holding at most ``MAX_SNAPSHOTS`` newest
entries. Only page/data responses record snapshots; the polling endpoint never
writes here.
"""

import threading
from datetime import datetime, timezone

import storage
from config import ARTICLE_SNAPSHOTS_FILE

MAX_SNAPSHOTS = 500
MAX_ISSUE_DATES = 30
MAX_ISSUES_PER_DATE = 60
_FIELDS = ("headline", "blurb", "section")
# Optional story-image fields; absent snapshots stay valid.
_OPTIONAL_FIELDS = ("image", "image_alt")
_ISSUE_FIELDS = ("source", "level", "count", "message", "first_seen", "last_seen")
_ISSUE_TEXT_LIMITS = {
    "source": 80, "level": 20, "message": 300, "first_seen": 50, "last_seen": 50,
}

_lock = threading.Lock()
# Known article ids and issue dates per snapshot file, so repeat page loads skip
# the file read.
_known_ids: dict[str, set[str]] = {}
_known_issue_dates: dict[str, set[str]] = {}


def _edition_articles(edition: dict):
    """Yield projected articles from EDITION's lead and section blocks."""
    lead = edition.get("lead")
    if isinstance(lead, dict):
        yield lead
    for section in edition.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for article in section.get("articles") or []:
            if isinstance(article, dict):
                yield article


def _load() -> dict:
    """Return the stored document's articles and per-date issue rows."""
    data = storage.load_json(ARTICLE_SNAPSHOTS_FILE)
    document = data if isinstance(data, dict) else {}
    articles = document.get("articles")
    issues = document.get("issues")
    return {
        "articles": articles if isinstance(articles, dict) else {},
        "issues": issues if isinstance(issues, dict) else {},
    }


def _issue_rows(record: dict) -> list[dict]:
    """Return bounded whitelisted issue rows from RECORD's Docker and Loki evidence."""
    rows: list[dict] = []
    for field in ("docker_issues", "loki_issues"):
        value = record.get(field)
        if not isinstance(value, list):
            continue
        for row in value:
            if not isinstance(row, dict):
                continue
            issue: dict = {}
            for name in _ISSUE_FIELDS:
                cell = row.get(name)
                if name == "count":
                    try:
                        issue[name] = max(1, int(cell or 1))
                    except (TypeError, ValueError):
                        issue[name] = 1
                elif cell not in (None, ""):
                    issue[name] = str(cell)[:_ISSUE_TEXT_LIMITS[name]]
            rows.append(issue)
    rows.sort(key=lambda item: (item.get("level") != "error", -item.get("count", 1)))
    return rows[:MAX_ISSUES_PER_DATE]


def remember(editions: list[dict],
             records_by_date: dict[str, dict] | None = None) -> None:
    """Record story text and day issue rows for live editions not already stored.

    ``records_by_date`` maps a live edition's date to its source record; the
    record's Docker and Loki issue rows are captured for snapshot-backed
    investigations. The first non-empty capture for a date stays authoritative.
    """
    captured_at = datetime.now(timezone.utc).isoformat()
    candidates: dict[str, tuple[str, dict]] = {}
    live_dates: set[str] = set()
    for edition in editions or []:
        if not isinstance(edition, dict) or edition.get("live") is not True:
            continue
        date = str(edition.get("date") or "")
        if not date:
            continue
        live_dates.add(date)
        for article in _edition_articles(edition):
            article_id = article.get("article_id")
            if isinstance(article_id, str) and article_id:
                candidates.setdefault(article_id, (date, article))
    issue_candidates: dict[str, list[dict]] = {}
    for date, record in (records_by_date or {}).items():
        if date in live_dates and isinstance(record, dict):
            rows = _issue_rows(record)
            if rows:
                issue_candidates[date] = rows
    with _lock:
        path = ARTICLE_SNAPSHOTS_FILE
        known = _known_ids.get(path)
        known_dates = _known_issue_dates.get(path)
        articles_known = known is not None and all(
            article_id in known for article_id in candidates)
        issues_known = known_dates is not None and all(
            date in known_dates for date in issue_candidates)
        if articles_known and issues_known:
            return
        document = _load()
        entries = document["articles"]
        issues = document["issues"]
        known = _known_ids[path] = known if known is not None else set(entries)
        known_dates = _known_issue_dates[path] = (
            known_dates if known_dates is not None else set(issues))
        changed = False
        stored: set[str] = set()
        for article_id, (date, article) in candidates.items():
            # An id's text cannot change without its fingerprint changing,
            # so the first snapshot of an id stays authoritative.
            if article_id in entries:
                stored.add(article_id)
                continue
            entries[article_id] = {
                "date": date,
                "headline": str(article.get("headline") or ""),
                "blurb": str(article.get("blurb") or ""),
                "section": str(article.get("section") or ""),
                "captured_at": captured_at,
            }
            for field in _OPTIONAL_FIELDS:
                value = article.get(field)
                if isinstance(value, str) and value:
                    entries[article_id][field] = value[:300]
            stored.add(article_id)
            changed = True
        stored_dates: set[str] = set()
        for date, rows in issue_candidates.items():
            # The snapshot captures the evidence the reader's edition carried:
            # the first non-empty capture for a date stays authoritative.
            if date in issues:
                stored_dates.add(date)
                continue
            issues[date] = rows
            stored_dates.add(date)
            changed = True
        if changed:
            # Dict order is insertion order, so the oldest entries drop first.
            # ponytail: evicted ids stay in _known_ids; they are old and will not reappear live.
            while len(entries) > MAX_SNAPSHOTS:
                entries.pop(next(iter(entries)))
            while len(issues) > MAX_ISSUE_DATES:
                issues.pop(next(iter(issues)))
            payload: dict = {"articles": entries}
            if issues:
                payload["issues"] = issues
            if not storage.save_json(path, payload):
                return  # leave ids unknown so the next call retries
        known.update(stored)
        known_dates.update(stored_dates)


def find(article_id: str, date: str) -> dict | None:
    """Return a story's reader-facing fields for ARTICLE_ID on DATE, else None."""
    entry = _load()["articles"].get(article_id)
    if not isinstance(entry, dict) or entry.get("date") != date:
        return None
    found = {field: entry.get(field) for field in _FIELDS}
    for field in _OPTIONAL_FIELDS:
        value = entry.get(field)
        if isinstance(value, str) and value:
            found[field] = value
    return found


def find_issues(article_id: str, date: str) -> list[dict]:
    """Return remembered day issue rows for ARTICLE_ID on DATE, else an empty list."""
    document = _load()
    entry = document["articles"].get(article_id)
    if not isinstance(entry, dict) or entry.get("date") != date:
        return []
    rows = document["issues"].get(date)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
