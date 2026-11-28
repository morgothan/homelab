"""Reader-requested investigations: schedule, run, and poll one story analysis.

The router is read/write rather than read-only: a reader may ask the
Investigation Desk to analyze one eligible edition story. Work is bounded by a
single-flight semaphore and a small active-job cap so reader requests cannot
crowd the newsroom's own generation cycles.

Article lookup tries the live daily and rolling documents first, then the
requested edition's archive file, matching on the stable article fingerprint.
Archive lookups reuse the mtime-cached grouped archive, so polling never reparses
a multi-megabyte day file.
"""

import asyncio
import logging
import os
import re
from datetime import date as calendar_date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from config import (
    ARCHIVE_DIR, EVENT_LEDGER_FILE, OLLAMA_TIMEOUT, ROLLING_FILE, TODAY_FILE,
    VLLM_MODEL, VLLM_URL,
)
import article_snapshots
from investigations import article_fingerprint, incident_key, investigate_story, story_eligibility
from privacy import redact_data
from reader_ops import find_investigation_by_incident_key, find_investigation_report
from storage import load_json

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/reader")

MAX_ACTIVE = 4
MAX_EVENTS = 1000
MAX_JOBS = 64
FAILED_REASON = "The investigation desk could not produce a report."
STALE_REASON = ("This story is no longer in the current edition. "
                "Reload the front page and try again.")

# Edition dates follow the newsroom calendar (Eastern time), not UTC, so an
# evening edition built after midnight UTC keeps its local publication date.
_ET = ZoneInfo("America/New_York")
_ARTICLE_ID = re.compile(r"^[0-9a-f]{20}$")

# Keyed ``"{date}:{article_id}"``; jobs retain their report/reason for polling.
_jobs: dict[str, dict] = {}
_semaphore: asyncio.Semaphore | None = None
_semaphore_loop: asyncio.AbstractEventLoop | None = None


def _text(value) -> str:
    return "" if value is None else str(value)


def _clean(value, limit: int) -> str:
    """Return bounded single-line reader-facing text."""
    return " ".join(_text(value).split())[:limit]


def _valid_date(value: str) -> bool:
    """Return True when VALUE is a strict ``YYYY-MM-DD`` calendar date."""
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        return False
    try:
        calendar_date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _load_redacted(path):
    """Load JSON from PATH with credential redaction applied."""
    return redact_data(load_json(path))


def _story(article: dict) -> dict[str, str]:
    """Whitelist the reader-facing story fields shared by start and status."""
    return {
        "headline": _clean(article.get("headline"), 200),
        "blurb": _clean(article.get("blurb"), 600),
        "section": _clean(article.get("section"), 50),
    }


def _record_issues(record: dict) -> list[dict]:
    """Combine the record's docker and Loki evidence, dropping malformed rows."""
    issues = []
    for field in ("docker_issues", "loki_issues"):
        rows = record.get(field) or []
        if isinstance(rows, list):
            issues.extend(row for row in rows if isinstance(row, dict))
    return issues


def find_article(article_id: str, date: str) -> tuple[dict, dict] | tuple[None, None]:
    """Return ``(article, record)`` for ARTICLE_ID in DATE's edition, else ``(None, None)``.

    Live documents come first because they may be newer than the archived copy of
    the same date; the archive file covers older editions. A retired live id falls
    back to its snapshot with an empty record: story-only evidence, no edition copy.
    """
    paths = (TODAY_FILE, ROLLING_FILE, os.path.join(ARCHIVE_DIR, f"{date}.json"))
    for path in paths:
        record = _load_redacted(path)
        if not isinstance(record, dict):
            continue
        articles = record.get("newspaper") or []
        if not isinstance(articles, list):
            continue
        for article in articles:
            if isinstance(article, dict) and article_fingerprint(article) == article_id:
                return article, record
    snapshot = article_snapshots.find(article_id, date)
    if snapshot is not None:
        return snapshot, {}
    return None, None


def _events_for(date: str) -> list[dict]:
    """Return the newest ledger events observed on DATE's Eastern calendar day."""
    # The ledger is newest-first, so the first MAX_EVENTS entries are the newest.
    ledger = _load_redacted(EVENT_LEDGER_FILE)
    if not isinstance(ledger, list):
        return []
    events = []
    for event in ledger:
        if not isinstance(event, dict):
            continue
        observed = _text(event.get("observed_at"))
        if len(observed) == 10:
            # A date-only observation names a calendar day, not an instant.
            if observed == date:
                events.append(event)
            continue
        try:
            moment = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        if moment.astimezone(_ET).strftime("%Y-%m-%d") == date:
            events.append(event)
    return events[:MAX_EVENTS]


def _cached_report(article_id: str, incident: str | None) -> dict | None:
    """Return a completed archived report for this story or its incident."""
    report = find_investigation_report(article_id)
    if report is None and incident:
        report = find_investigation_by_incident_key(incident)
    return report


def _active_jobs() -> int:
    return sum(1 for job in _jobs.values() if job.get("status") in ("queued", "running"))


def _prune_jobs() -> None:
    """Drop the oldest settled jobs so the registry stays bounded."""
    if len(_jobs) <= MAX_JOBS:
        return
    for key, job in list(_jobs.items()):
        if len(_jobs) <= MAX_JOBS:
            return
        if job.get("status") in ("complete", "error"):
            del _jobs[key]


def _job_payload(job: dict, with_story: bool) -> dict:
    """Project a job registry entry onto its public response fields."""
    payload = {"status": job.get("status", "queued")}
    if with_story:
        payload["story"] = job["story"]
    if job.get("report") is not None:
        payload["report"] = job["report"]
    if job.get("reason"):
        payload["reason"] = job["reason"]
    return payload


def _job_status_code(job: dict) -> int:
    return 202 if job.get("status") in ("queued", "running") else 200


def _semaphore_for_loop() -> asyncio.Semaphore:
    """Return the single-flight semaphore, rebinding it when the loop changes."""
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(1)
        _semaphore_loop = loop
    return _semaphore


async def _run_job(key: str) -> None:
    """Run one queued investigation, serialized by the single-flight semaphore."""
    async with _semaphore_for_loop():
        job = _jobs.get(key)
        if job is None:
            return
        job["status"] = "running"
        report = None
        try:
            report = await investigate_story(
                article=job["article"], issues=job["issues"], events=job["events"],
                correlations=job["correlations"],
                llm_url=VLLM_URL, llm_model=VLLM_MODEL, llm_timeout=OLLAMA_TIMEOUT,
            )
        except Exception:
            log.exception("On-demand investigation failed for %s", key)
        else:
            if not isinstance(report, dict):
                report = None
        job["report"] = report
        job["status"] = "complete" if report else "error"
        job["reason"] = None if report else FAILED_REASON


def _schedule(key: str, article: dict, record: dict,
              events: list[dict]) -> dict:
    """Create and schedule one queued job for the story."""
    issues = _record_issues(record)
    correlations = record.get("correlations") or []
    if not isinstance(correlations, list):
        correlations = []
    _prune_jobs()
    job = {
        "status": "queued",
        "story": _story(article),
        "article": article,
        "issues": issues,
        "events": events,
        "correlations": [item for item in correlations if isinstance(item, dict)],
    }
    _jobs[key] = job
    job["task"] = asyncio.create_task(_run_job(key))
    return job


def _invalid(reason: str) -> JSONResponse:
    return JSONResponse({"status": "error", "reason": reason}, status_code=400)


async def _request_payload(request: Request) -> dict | None:
    """Read a JSON object body, returning None for malformed input."""
    try:
        payload = await request.json()
    except (ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


@router.post("/investigations/start")
async def start_investigation(request: Request):
    """Start (or join) a bounded investigation for one edition article."""
    payload = await _request_payload(request)
    if payload is None:
        return _invalid("Expected a JSON object body.")
    article_id = payload.get("article_id")
    date = payload.get("date")
    if not isinstance(article_id, str) or not _ARTICLE_ID.fullmatch(article_id):
        return _invalid("Invalid article id.")
    if not isinstance(date, str) or not _valid_date(date):
        return _invalid("Invalid edition date.")

    article, record = await asyncio.to_thread(find_article, article_id, date)
    if article is None:
        return JSONResponse({"status": "stale", "reason": STALE_REASON},
                            status_code=404)

    story = _story(article)
    issues = _record_issues(record)
    # Archived days often carry no issue rows but thousands of ledger events;
    # read events first so eligibility and the investigation agree on evidence.
    events = await asyncio.to_thread(_events_for, date)
    reason = story_eligibility(article, issues, events)
    if reason:
        return JSONResponse({"status": "ineligible", "story": story, "reason": reason})

    incident = incident_key({"headline": story["headline"]}, issues)
    cached = await asyncio.to_thread(_cached_report, article_id, incident)
    if cached is not None:
        return JSONResponse({"status": "complete", "story": story, "report": cached})

    key = f"{date}:{article_id}"
    # The registry checks below through registration run without an await, so
    # concurrent starts cannot both pass the cap.
    job = _jobs.get(key)
    if job is not None and job.get("status") != "error":
        return JSONResponse(_job_payload(job, True), status_code=_job_status_code(job))

    if _active_jobs() >= MAX_ACTIVE:
        return JSONResponse({"status": "busy", "story": story,
                             "reason": "The Investigation Desk is busy. Try again shortly."},
                            status_code=429)

    job = _schedule(key, article, record, events)
    return JSONResponse(_job_payload(job, True), status_code=202)


@router.get("/investigations/status/{article_id}")
async def investigation_status(article_id: str, date: str = ""):
    """Poll the registry first; fall back to the cached archive, then missing."""
    if not _ARTICLE_ID.fullmatch(article_id):
        return _invalid("Invalid article id.")
    if not _valid_date(date):
        return _invalid("Invalid edition date.")

    job = _jobs.get(f"{date}:{article_id}")
    if job is not None:
        return JSONResponse(_job_payload(job, False))

    report = await asyncio.to_thread(find_investigation_report, article_id)
    if report is not None:
        return JSONResponse({"status": "complete", "report": report})
    return JSONResponse({"status": "missing"})
