"""Reader feed projections and index builders.

The reader feed is a lightweight projection of the daily archive: article copy and
investigation summaries only, with operational fields (logs, bans, analyses) dropped.
"""

import logging
import os
from datetime import datetime, timezone

from articles import SECTION_ORDER
from investigations import article_fingerprint, significant_tokens
from storage import load_json, save_json

log = logging.getLogger(__name__)

MEDIA_SOURCE = "seerr-library-additions"
FALLBACK_SECTION = "City Hall"
INVESTIGATION_FIELDS = ("id", "headline", "investigated_at", "confidence", "status")

INVESTIGATION_MATCH_THRESHOLD = 0.35
INVESTIGATION_MIN_SHARED = 3
# A match must beat the runner-up report by this much; near-ties stay unlinked.
INVESTIGATION_MATCH_MARGIN = 0.10


def _normalized_section(value: object) -> str:
    """Return VALUE as a known section, falling back to City Hall."""
    section = str(value or "")
    return section if section in SECTION_ORDER else FALLBACK_SECTION


def _project_article(article: dict) -> dict:
    """Keep reader-facing article fields, including optional source, media
    additions and story images."""
    projected = {
        "article_id": article_fingerprint(article),
        "headline": str(article.get("headline") or ""),
        "blurb": str(article.get("blurb") or ""),
        "section": _normalized_section(article.get("section")),
    }
    for field in ("source", "media_additions", "image", "image_alt"):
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


def _match_investigation_id(article: dict, reports: list[dict]) -> str | None:
    """Return the id of the report that best matches ARTICLE, or None.

    Tokens come from the article's headline and blurb and from a report's
    headline and finding. The score is the overlap coefficient over the smaller
    token set, so a short headline that is fully contained in a long report still
    scores high. A link needs the score threshold, the minimum shared-token count,
    and a unique winner: the best report must clearly beat the runner-up.
    """
    if article.get("source") == MEDIA_SOURCE:
        return None
    # significant_tokens reads ``finding``, not ``blurb``; route the deck through it.
    article_tokens = significant_tokens({
        "headline": article.get("headline") or "",
        "finding": article.get("blurb") or "",
    })
    if not article_tokens:
        return None
    scores = []
    for report in reports:
        report_id = str(report.get("id") or "")
        if not report_id:
            continue
        report_tokens = significant_tokens({
            "headline": report.get("headline") or "",
            "finding": report.get("finding") or "",
        })
        if not report_tokens:
            continue
        shared = article_tokens & report_tokens
        # Prefer the higher score; on a tie prefer the report sharing more tokens.
        scores.append((len(shared) / min(len(article_tokens), len(report_tokens)), len(shared), report_id))
    if not scores:
        return None
    scores.sort(reverse=True)
    best_score, best_shared, best_id = scores[0]
    runner_up = scores[1][0] if len(scores) > 1 else 0.0
    if best_score < INVESTIGATION_MATCH_THRESHOLD:
        return None
    if best_shared < INVESTIGATION_MIN_SHARED:
        return None
    if best_score - runner_up < INVESTIGATION_MATCH_MARGIN:
        return None
    return best_id


def _attach_investigation_ids(articles: list[dict], reports: list[dict]) -> None:
    """Add ``investigation_id`` to each projected article with a matching report."""
    if not reports:
        return
    for article in articles:
        if article is None:
            continue
        investigation_id = _match_investigation_id(article, reports)
        if investigation_id:
            article["investigation_id"] = investigation_id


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
    reports = [report for report in (record.get("investigations") or []) if isinstance(report, dict)]
    projected = ([lead] if lead else []) + [article for section in sections for article in section["articles"]]
    _attach_investigation_ids(projected, reports)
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
