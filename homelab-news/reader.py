"""Reader feed projections and index builders.

The reader feed is a lightweight projection of the daily archive: article copy and
investigation summaries only, with operational fields (logs, bans, analyses) dropped.
"""

import logging
import os
from datetime import datetime, timezone

from articles import SECTION_ORDER
from storage import load_json, save_json

log = logging.getLogger(__name__)

MEDIA_SOURCE = "seerr-library-additions"
FALLBACK_SECTION = "City Hall"
INVESTIGATION_FIELDS = ("id", "headline", "investigated_at", "confidence", "status")


def _normalized_section(value: object) -> str:
    """Return VALUE as a known section, falling back to City Hall."""
    section = str(value or "")
    return section if section in SECTION_ORDER else FALLBACK_SECTION


def _project_article(article: dict) -> dict:
    """Keep reader-facing article fields, adding optional source/media additions."""
    projected = {
        "headline": str(article.get("headline") or ""),
        "blurb": str(article.get("blurb") or ""),
        "section": _normalized_section(article.get("section")),
    }
    for field in ("source", "media_additions"):
        if article.get(field) is not None:
            projected[field] = article[field]
    return projected


def _summarize_investigations(investigations: object) -> list[dict]:
    """Return investigation summaries with only their reader-facing fields."""
    summaries = []
    for report in investigations or []:
        if isinstance(report, dict):
            summaries.append({field: report.get(field) for field in INVESTIGATION_FIELDS})
    return summaries


def project_edition(record: dict) -> dict:
    """Project one archive day into the reader feed shape.

    The lead is the first article that is not a Seerr library-addition card; when
    every article is one, the edition has no lead. Remaining articles are grouped
    into an ordered list of ``{"name", "articles"}`` section blocks in SECTION_ORDER,
    omitting empty sections.
    """
    articles = [item for item in (record.get("newspaper") or []) if isinstance(item, dict)]
    lead = None
    remaining = []
    for article in articles:
        if lead is None and article.get("source") != MEDIA_SOURCE:
            lead = _project_article(article)
        else:
            remaining.append(_project_article(article))
    sections = []
    for name in SECTION_ORDER:
        grouped = [article for article in remaining if article["section"] == name]
        if grouped:
            sections.append({"name": name, "articles": grouped})
    return {
        "date": str(record.get("date") or ""),
        "built_at": record.get("built_at"),
        "generation_status": record.get("generation_status") or ("ok" if articles else "empty"),
        "lead": lead,
        "sections": sections,
        "investigations": _summarize_investigations(record.get("investigations")),
    }


def _index_entry(record: dict, date: str) -> dict:
    """Build an archive-index entry from a day record's operational fields."""
    articles = [item for item in (record.get("newspaper") or []) if isinstance(item, dict)]
    return {
        "date": date,
        "headline": str(articles[0].get("headline") or "") if articles else "",
        "n_issues": len(record.get("docker_issues") or []) + len(record.get("loki_issues") or []),
    }


def _scan_archive(archive_dir: str, include_index: bool = True) -> tuple[list[dict], list[dict]]:
    """Scan ARCHIVE_DIR once, returning index entries and feed editions newest-first.

    Malformed day records (bad JSON, or JSON with wrong field types) are logged and
    skipped individually so one damaged day cannot drop the valid editions around it.
    ``include_index=False`` skips operational-field parsing for the feed-only path.
    """
    try:
        names = sorted(
            (name for name in os.listdir(archive_dir) if name.endswith(".json") and name != "index.json"),
            reverse=True,
        )
    except OSError as error:
        log.warning("Cannot scan archive directory %s: %s", archive_dir, error)
        return [], []
    entries = []
    editions = []
    for name in names:
        path = os.path.join(archive_dir, name)
        record = load_json(path)
        if not isinstance(record, dict):
            log.warning("Skipping unreadable archive day %s", path)
            continue
        date = name[:-5]  # strip .json
        if not record.get("date"):
            record = {**record, "date": date}
        try:
            edition = project_edition(record)
            entry = _index_entry(record, date) if include_index else None
        except (TypeError, AttributeError) as error:
            log.warning("Skipping malformed archive day %s: %s", path, error)
            continue
        if entry is not None:
            entries.append(entry)
        editions.append(edition)
    return entries, editions


def _write_feed(feed_path: str, editions: list[dict]) -> None:
    """Write the feed index with a fresh generation timestamp."""
    save_json(feed_path, {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "editions": editions,
    })


def rebuild_reader_feed(archive_dir: str, out_path: str) -> int:
    """Rebuild only the reader feed from ARCHIVE_DIR, returning the edition count."""
    _, editions = _scan_archive(archive_dir, include_index=False)
    _write_feed(out_path, editions)
    return len(editions)


def rebuild_archive_and_feed(archive_dir: str, archive_index_path: str, feed_path: str) -> int:
    """Rebuild the archive index and reader feed from a single archive scan."""
    entries, editions = _scan_archive(archive_dir)
    save_json(archive_index_path, entries)
    _write_feed(feed_path, editions)
    return len(editions)
