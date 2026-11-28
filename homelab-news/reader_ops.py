"""Operational reader API.

Wire desk, Police Blotter, entertainment, trends, service ledger and investigation
desk endpoints for the reader SPA. Everything here is read-only and redacted at
load time; the classic HTML pages in ``web`` keep their own rendering.

This module deliberately does not import ``web``: web includes this router, so
importing it back would be circular.
"""

import asyncio
import os
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from config import (
    EVENT_LEDGER_FILE, HOMELAB_INTEL_FILE, IP_INTEL_FILE, INVESTIGATIONS_ARCHIVE_FILE,
    LIBRARY_SCAN_FILE, PERIODIC_FILE, RECENT_MEDIA_FILE, REFRESH_INTERVAL, ROLLING_FILE,
    TREND_INTELLIGENCE_FILE, UPDATES_FILE,
)
import article_snapshots
from investigations import group_related_investigations
import media
from privacy import redact_data
from reader import project_edition
from security import check_asn_blocks, enrich_ips, _suggest_asn_blocks
from storage import load_json
from templates import update_howto
from blotter import get_blotter

router = APIRouter(prefix="/api/reader")

# Edition dates follow the newsroom calendar (Eastern time), not UTC, so an
# evening edition built after midnight UTC keeps its local publication date.
_ET = ZoneInfo("America/New_York")

SERVICE_LIMIT_MAX = 500
GROUP_LIMIT_MAX = 100
CS_PAGE_MAX = 100
INVESTIGATION_LIMIT_MAX = 50
_BAN_FIELDS = ("ip", "banned_since", "expires_at", "blocked_for", "expires_in",
               "hit_count", "paths", "category")
_PROBE_FIELDS = ("ip", "hit_count", "paths", "category")
_SUMMARY_FIELDS = ("id", "headline", "investigated_at", "confidence", "status")
_EVENT_FIELDS = ("event_id", "service", "event_type", "observed_at", "severity",
                 "source", "attributes")

# The ~20 MB investigation archive is parsed and grouped once per archive mtime;
# list, group and detail all read from this cache.
_grouped_cache: tuple[str, int | None, list[dict], list[dict]] | None = None


def _load_redacted(path):
    """Load JSON from PATH with credential redaction applied."""
    return redact_data(load_json(path))


def _grouped_archive() -> tuple[list[dict], list[dict]]:
    """Return ``(reports, groups)``, reparsing only when the archive mtime changes."""
    global _grouped_cache
    try:
        stamp = os.stat(INVESTIGATIONS_ARCHIVE_FILE).st_mtime_ns
    except OSError:
        stamp = None
    if (_grouped_cache is not None
            and _grouped_cache[0] == INVESTIGATIONS_ARCHIVE_FILE
            and _grouped_cache[1] == stamp):
        return _grouped_cache[2], _grouped_cache[3]
    loaded = _load_redacted(INVESTIGATIONS_ARCHIVE_FILE)
    reports = [report for report in loaded if isinstance(report, dict)] if isinstance(loaded, list) else []
    groups = group_related_investigations(reports)
    _grouped_cache = (INVESTIGATIONS_ARCHIVE_FILE, stamp, reports, groups)
    return reports, groups


def _group_leader_id(group: dict) -> str:
    """Return the leader (newest) report id that identifies a group."""
    reports = group.get("reports") or []
    return _text(reports[0].get("id")) if reports else ""


def find_investigation_report(report_id: str) -> dict | None:
    """Return the cached archived report whose id is REPORT_ID, or None.

    Reads the mtime-cached grouped archive so polling and start requests do not
    reparse the multi-megabyte investigation archive on every call.
    """
    if not report_id:
        return None
    reports, _ = _grouped_archive()
    for report in reports:
        if _text(report.get("id")) == report_id:
            return report
    return None


def find_investigation_by_incident_key(key: str) -> dict | None:
    """Return the newest cached archived report for incident KEY, or None."""
    if not key:
        return None
    reports, _ = _grouped_archive()
    matches = [report for report in reports
               if _text(report.get("incident_key")) == key]
    if not matches:
        return None
    return max(matches, key=lambda report: _text(report.get("investigated_at")))


def _cache_headers(max_age: int | None) -> dict[str, str]:
    if max_age is None:
        return {"Cache-Control": "no-store"}
    return {"Cache-Control": f"max-age={max_age}"}


def _clamp(value: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = minimum
    return max(minimum, min(number, maximum))


def _offset(value: int) -> int:
    """Return VALUE as a non-negative page offset."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _text(value) -> str:
    return "" if value is None else str(value)


def _eastern_date(built_at: str) -> str:
    """Return the Eastern calendar date of an ISO build timestamp, or ``""``."""
    try:
        moment = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(_ET).strftime("%Y-%m-%d")


def _record_date(record: dict) -> str:
    """Return the edition date from a live document, falling back to its build time."""
    candidate = _text(record.get("date"))
    if len(candidate) == 10 and candidate[4] == "-" and candidate[7] == "-":
        return candidate
    converted = _eastern_date(_text(record.get("built_at")))
    if len(converted) == 10:
        return converted
    return datetime.now(_ET).strftime("%Y-%m-%d")


def _enrich_async(ips: list[str], abuse_only_ips: set[str]) -> None:
    """Schedule abuse/geo enrichment without blocking the response."""
    asyncio.create_task(enrich_ips(ips, abuse_only_ips=abuse_only_ips))


def _ban_view(ban: dict) -> dict:
    """Whitelist one ban row to its reader-facing structured fields."""
    view = {field: ban.get(field) for field in _BAN_FIELDS}
    if ban.get("offense_count") is not None:
        view["offense_count"] = ban.get("offense_count")
    for field in ("source", "cs_origin"):
        if ban.get(field):
            view[field] = ban[field]
    return view


def _probe_view(probe: dict) -> dict:
    return {field: probe.get(field) for field in _PROBE_FIELDS}


def _summary(report: dict) -> dict:
    return {field: report.get(field) for field in _SUMMARY_FIELDS}


def _event_view(event: dict) -> dict:
    """Whitelist one ledger event; attributes always render as an object."""
    view = {field: event.get(field) for field in _EVENT_FIELDS}
    view["attributes"] = event.get("attributes") or {}
    return view


@router.get("/current")
def current_edition():
    """Return the Current Events report (rolling) plus its refresh cadence."""
    record = _load_redacted(ROLLING_FILE)
    edition = None
    built_at = ""
    if isinstance(record, dict):
        built_at = _text(record.get("built_at"))
        newspaper = record.get("newspaper")
        if isinstance(newspaper, list) and newspaper:
            edition = project_edition(record)
            edition["date"] = _record_date(record)
            edition["live"] = True
            article_snapshots.remember([edition])
    return JSONResponse(
        {"edition": edition, "built_at": built_at, "refresh_interval": REFRESH_INTERVAL},
        headers=_cache_headers(None),
    )


@router.get("/wire")
def wire():
    """Return the wire bulletin with structured source and image-update data."""
    intel = _load_redacted(HOMELAB_INTEL_FILE)
    updates = _load_redacted(UPDATES_FILE)
    intel = intel if isinstance(intel, dict) else {}
    updates = updates if isinstance(updates, dict) else {}

    checked_at = _text(intel.get("checked_at") or updates.get("checked_at"))
    articles = intel.get("articles")
    articles = [item for item in articles if isinstance(item, dict)] if isinstance(articles, list) else []

    sources = []
    raw_sources = intel.get("sources")
    if isinstance(raw_sources, dict):
        for key, source in raw_sources.items():
            if not isinstance(source, dict):
                continue
            raw_updates = source.get("updates")
            rows = []
            if isinstance(raw_updates, list):
                for entry in raw_updates[:5]:
                    if not isinstance(entry, dict):
                        continue
                    rows.append({
                        "package": _text(entry.get("package") or entry.get("app")),
                        "new_version": _text(entry.get("new_version")),
                    })
            sources.append({
                "label": _text(source.get("label") or key),
                "status": _text(source.get("status") or "unknown"),
                "ts": _text(source.get("ts")),
                "updates": rows,
                "error": _text(source.get("error")),
            })

    docker_updates = []
    hosts = updates.get("hosts")
    if isinstance(hosts, dict):
        for label, host in hosts.items():
            if not isinstance(host, dict):
                continue
            results = host.get("results")
            if not isinstance(results, list):
                continue
            available = [
                row for row in results
                if isinstance(row, dict) and row.get("status") == "update_available"
            ]
            for row in available[:5]:
                container = _text(row.get("container"))
                docker_updates.append({
                    "host": _text(label),
                    "container": container,
                    "image": _text(row.get("image")),
                    "new_version": _text(row.get("new_version")),
                    "howto": update_howto(container=container, host=_text(label)),
                })

    raw_alerts = updates.get("alerts")
    alerts = []
    if isinstance(raw_alerts, list):
        for item in raw_alerts:
            if isinstance(item, str):
                alerts.append(item)
            elif isinstance(item, dict):
                # updates.py emits {"label", "detail"} for check failures and down LXCs.
                alerts.append(f"{_text(item.get('label'))}: {_text(item.get('detail'))}")

    return JSONResponse(
        {
            "checked_at": checked_at,
            "articles": articles,
            "sources": sources,
            "docker_updates": docker_updates,
            "alerts": alerts,
        },
        headers=_cache_headers(None),
    )


@router.get("/blotter")
async def blotter(offset: int = 0, limit: int = 50):
    """Return the Police Blotter as structured data, sharing the classic 60 s cache."""
    bans, probes = await get_blotter()
    offset = _offset(offset)
    limit = _clamp(limit, 1, CS_PAGE_MAX)

    ip_cache = _load_redacted(IP_INTEL_FILE)
    ip_cache = ip_cache if isinstance(ip_cache, dict) else {}

    cf_bans = [ban for ban in bans if ban.get("source") != "crowdsec"]
    cs_bans = [ban for ban in bans if ban.get("source") == "crowdsec"]
    cs_page = cs_bans[offset:offset + limit]

    intel_ips = {ban["ip"] for ban in cf_bans + cs_page if ban.get("ip")}
    intel_ips |= {probe["ip"] for probe in probes if probe.get("ip")}
    intel = {
        ip: (ip_cache.get(ip) if isinstance(ip_cache.get(ip), dict) else {})
        for ip in intel_ips
    }

    # Match the classic endpoint: enrich every ban, but only touch AbuseIPDB for
    # IPs that actually connected (CF-fail2ban bans), never preemptive CrowdSec rows.
    _enrich_async(
        [ban["ip"] for ban in bans if ban.get("ip")],
        {ban["ip"] for ban in cf_bans if ban.get("ip")},
    )

    return JSONResponse(
        {
            "cf": [_ban_view(ban) for ban in cf_bans],
            "cs": [_ban_view(ban) for ban in cs_page],
            "cs_total": len(cs_bans),
            "probes": [_probe_view(probe) for probe in probes],
            "intel": intel,
            "asn_blocks": check_asn_blocks(),
            "asn_suggestions": _suggest_asn_blocks(bans),
        },
        headers=_cache_headers(None),
    )


@router.get("/entertainment")
def entertainment():
    """Return recent media additions and the library scan snapshot."""
    recent = _load_redacted(RECENT_MEDIA_FILE)
    recent = recent if isinstance(recent, dict) else {}
    events = recent.get("media_events")
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    links = recent.get("media_links")
    links = links if isinstance(links, dict) else {}

    additions = [
        {"title": title, "href": links.get(title) or None}
        for title in media.library_addition_titles(events)
    ]

    scan = _load_redacted(LIBRARY_SCAN_FILE)
    library_scan = None
    if isinstance(scan, dict):
        dupes = scan.get("confirmed_dupes")
        flags = scan.get("lang_flags")
        library_scan = {
            "generated_at": _text(scan.get("generated_at")),
            "confirmed_dupes": dupes if isinstance(dupes, list) else [],
            "lang_flags": flags if isinstance(flags, list) else [],
        }

    return JSONResponse(
        {
            "refreshed_at": _text(recent.get("refreshed_at")),
            "additions": additions,
            "library_scan": library_scan,
        },
        headers=_cache_headers(300),
    )


@router.get("/trends")
def trends():
    """Return the trend intelligence snapshot and periodic reports."""
    intelligence = _load_redacted(TREND_INTELLIGENCE_FILE)
    periodic = _load_redacted(PERIODIC_FILE)
    periodic = periodic if isinstance(periodic, dict) else {}

    def reports(key: str) -> list:
        value = periodic.get(key)
        return value if isinstance(value, list) else []

    return JSONResponse(
        {
            "intelligence": intelligence if isinstance(intelligence, dict) else None,
            "periodic": {
                "yearly": reports("yearly"),
                "monthly": reports("monthly"),
                "weekly": reports("weekly"),
            },
        },
        headers=_cache_headers(300),
    )


@router.get("/services")
def services():
    """Return known services ordered by event count descending."""
    events = _load_redacted(EVENT_LEDGER_FILE)
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    counts = Counter(_text(event.get("service")) for event in events if event.get("service"))
    return JSONResponse(
        {"services": [
            {"name": name, "count": count} for name, count in counts.most_common()
        ]},
        headers=_cache_headers(300),
    )


@router.get("/service/{name}")
def service_timeline(name: str, offset: int = 0, limit: int = 100):
    """Return a page of one service's events, newest first, or 404 when it has none."""
    events = _load_redacted(EVENT_LEDGER_FILE)
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    matches = [event for event in events if _text(event.get("service")) == name]
    if not matches:
        raise HTTPException(status_code=404, detail="service not found")
    matches.sort(key=lambda event: _text(event.get("observed_at")), reverse=True)
    offset = _offset(offset)
    limit = _clamp(limit, 1, SERVICE_LIMIT_MAX)
    page = matches[offset:offset + limit]
    return JSONResponse(
        {
            "name": name,
            "total": len(matches),
            "events": [_event_view(event) for event in page],
            "has_more": offset + limit < len(matches),
        },
        headers=_cache_headers(300),
    )


@router.get("/investigations")
def investigations(offset: int = 0, limit: int = 20):
    """Return investigation groups, paginated and bounded to leader summaries."""
    _, groups = _grouped_archive()
    offset = _offset(offset)
    limit = _clamp(limit, 1, INVESTIGATION_LIMIT_MAX)
    page = groups[offset:offset + limit]
    return JSONResponse(
        {
            "total": len(groups),
            "groups": [
                {
                    "group_id": _group_leader_id(group),
                    "count": group["count"],
                    "latest": _summary(group["reports"][0]),
                }
                for group in page
            ],
        },
        headers=_cache_headers(300),
    )


@router.get("/investigations/group/{group_id}")
def investigation_group(group_id: str, offset: int = 0, limit: int = 50):
    """Return one page of a group's full reports, newest-first."""
    _, groups = _grouped_archive()
    for group in groups:
        if _group_leader_id(group) == group_id:
            offset = _offset(offset)
            limit = _clamp(limit, 1, GROUP_LIMIT_MAX)
            reports = group["reports"]
            page = reports[offset:offset + limit]
            return JSONResponse(
                {
                    "group_id": group_id,
                    "count": group["count"],
                    "reports": page,
                    "has_more": offset + limit < len(reports),
                },
                headers=_cache_headers(300),
            )
    raise HTTPException(status_code=404, detail="investigation group not found")


@router.get("/investigations/{report_id}")
def investigation_detail(report_id: str):
    """Return one archived investigation report from the cached grouped archive."""
    reports, _ = _grouped_archive()
    for report in reports:
        if _text(report.get("id")) == report_id:
            return JSONResponse({"report": report}, headers=_cache_headers(300))
    raise HTTPException(status_code=404, detail="investigation not found")
