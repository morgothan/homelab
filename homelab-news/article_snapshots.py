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
_FIELDS = ("headline", "blurb", "section")
# Optional story-image fields; absent snapshots stay valid.
_OPTIONAL_FIELDS = ("image", "image_alt")

_lock = threading.Lock()
# Known article ids per snapshot file, so repeat page loads skip the file read.
_known_ids: dict[str, set[str]] = {}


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
    """Return the stored article entries, ignoring malformed documents."""
    data = storage.load_json(ARTICLE_SNAPSHOTS_FILE)
    entries = data.get("articles") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def remember(editions: list[dict]) -> None:
    """Record story text for live editions' article ids not already stored."""
    captured_at = datetime.now(timezone.utc).isoformat()
    candidates: dict[str, tuple[str, dict]] = {}
    for edition in editions or []:
        if not isinstance(edition, dict) or edition.get("live") is not True:
            continue
        date = str(edition.get("date") or "")
        if not date:
            continue
        for article in _edition_articles(edition):
            article_id = article.get("article_id")
            if isinstance(article_id, str) and article_id:
                candidates.setdefault(article_id, (date, article))
    with _lock:
        path = ARTICLE_SNAPSHOTS_FILE
        known = _known_ids.get(path)
        if known is not None and all(article_id in known for article_id in candidates):
            return
        entries = _load()
        known = _known_ids[path] = known if known is not None else set(entries)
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
        if changed:
            # Dict order is insertion order, so the oldest snapshots drop first.
            # ponytail: evicted ids stay in _known_ids; they are old and will not reappear live.
            while len(entries) > MAX_SNAPSHOTS:
                entries.pop(next(iter(entries)))
            if not storage.save_json(path, {"articles": entries}):
                return  # leave ids unknown so the next call retries
        known.update(stored)


def find(article_id: str, date: str) -> dict | None:
    """Return a story's reader-facing fields for ARTICLE_ID on DATE, else None."""
    entry = _load().get(article_id)
    if not isinstance(entry, dict) or entry.get("date") != date:
        return None
    found = {field: entry.get(field) for field in _FIELDS}
    for field in _OPTIONAL_FIELDS:
        value = entry.get(field)
        if isinstance(value, str) and value:
            found[field] = value
    return found
