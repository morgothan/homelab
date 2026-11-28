"""Web server — reads /data/*.json and serves HTML. No LLM dependency."""

import asyncio
import logging
import os
from collections import Counter
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote

from html import escape as _h

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from config import (
    ARCHIVE_DIR, ARCHIVE_INDEX, EVENT_LEDGER_FILE, HOMELAB_INTEL_FILE, IP_INTEL_FILE,
    INVESTIGATIONS_ARCHIVE_FILE, LIBRARY_SCAN_FILE, LOG_HOURS, MEDIA_EVENTS_FILE, PERIODIC_FILE,
    RECENT_MEDIA_FILE, REFRESH_INTERVAL, ROLLING_FILE, ROLLING_HOURS,
    SEARCH_INDEX_FILE, SITE_NAME, TODAY_FILE, TREND_INTELLIGENCE_FILE,
    UPDATE_INTERVAL, UPDATES_FILE,
)
from search import ensure_index, search_archive, search_current_articles
from storage import load_json, save_json
from privacy import redact_data
from webhooks import authenticated_payload

from investigations import group_related_investigations

from templates import (
    _FAVICON_SVG, _CSS,
    page_wrap, nav_bar, masthead_today, masthead_rolling, masthead_archive, masthead_wire,
    render_articles_html, render_blotter_html, render_blotter_skeleton,
    render_asn_suggestions_html, render_asn_blocklist_html, render_library_scan_html, render_recent_media_html,
    _render_ban_row,
    log_card, containers_card, updates_card, update_howto, alerts_card,
)
from security import (
    enrich_ips, _suggest_asn_blocks, check_asn_blocks,
)
from containers import get_container_status, get_container_status_async
from runtime import configure_logging
from blotter import get_blotter
from reader_api import router as reader_api_router
from reader_on_demand import router as reader_on_demand_router
from reader_ops import router as reader_ops_router

# Configured at import time (not under __main__) because `web:app` is launched
# via uvicorn, not as a script; preserves the module's non-standard format.
configure_logging(fmt="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(reader_api_router)
app.include_router(reader_ops_router)
app.include_router(reader_on_demand_router)

# The Solid reader client is built into /reader-static (outside /app, so a
# source-mounted test run does not hide the build) and served from the root.
# Server-rendered pages live under /classic.
READER_STATIC_DIR = os.getenv("READER_STATIC_DIR", "/reader-static")
_READER_INDEX = os.path.join(READER_STATIC_DIR, "index.html")


class ImmutableStaticFiles(StaticFiles):
    """StaticFiles that marks hashed build assets as permanently cacheable."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _reader_shell() -> Response:
    """The client shell, uncached so deployments swap build assets atomically."""
    if not os.path.isfile(_READER_INDEX):
        return Response(content="Reader build unavailable.", status_code=404,
                        media_type="text/plain")
    return FileResponse(_READER_INDEX, headers={"Cache-Control": "no-cache"})


_reader_assets = os.path.join(READER_STATIC_DIR, "assets")
if os.path.isdir(_reader_assets):
    app.mount("/assets", ImmutableStaticFiles(directory=_reader_assets), name="reader-assets")


def _reader_query(request: Request) -> str:
    return f"?{request.url.query}" if request.url.query else ""


@app.get("/reader", include_in_schema=False)
async def reader_legacy_root(request: Request):
    """Redirect the bare /reader mount to the site root."""
    return RedirectResponse(url=f"/{_reader_query(request)}", status_code=308)


@app.get("/reader/{path:path}", include_in_schema=False)
async def reader_legacy_path(request: Request, path: str):
    """Redirect old /reader/ links to root paths, never off-site."""
    # Strip any leading slashes/backslashes so the emitted Location starts with
    # exactly one "/": "//host" or "/\\host" would otherwise be protocol-relative.
    safe = path.lstrip("/\\")
    target = f"/{safe}" if safe else "/"
    return RedirectResponse(url=target + _reader_query(request), status_code=308)


def load_redacted(path):
    """Also protect archived snapshots written before credential redaction."""
    return redact_data(load_json(path))

_MEDIA_EVENT_LIMIT = 500


def _investigations_html(reports: list[dict]) -> str:
    """Render completed read-only investigations beneath an edition."""
    if not reports:
        return ""
    cards = []
    for report in reports:
        confidence = _h(str(report.get("confidence") or "low").title())
        evidence = report.get("evidence") if isinstance(report.get("evidence"), list) else []
        alternatives = report.get("alternatives") if isinstance(report.get("alternatives"), list) else []
        next_checks = report.get("next_checks") if isinstance(report.get("next_checks"), list) else []

        def items(values: list) -> str:
            return "<ul>" + "".join(f"<li>{_h(str(value))}</li>" for value in values) + "</ul>" if values else ""

        cards.append(
            '<details class="card"><summary>'
            f'<span class="card-title">{_h(str(report.get("headline") or "Investigation"))}</span>'
            f'<span class="card-meta">{confidence} confidence</span></summary>'
            f'<p>{_h(str(report.get("finding") or "No finding returned."))}</p>'
            + (f'<p><strong>Impact:</strong> {_h(str(report.get("impact")))}</p>' if report.get("impact") else "")
            + (f'<p><strong>Why investigated:</strong> {_h(str(report.get("triage_reason")))}</p>' if report.get("triage_reason") else "")
            + ("<strong>Evidence</strong>" + items(evidence) if evidence else "")
            + ("<strong>Alternatives</strong>" + items(alternatives) if alternatives else "")
            + ("<strong>Read-only next checks</strong>" + items(next_checks) if next_checks else "")
            + (f'<p><strong>Limitations:</strong> {_h(str(report.get("limitations")))}</p>' if report.get("limitations") else "")
            + "</details>"
        )
    return (
        '<details class="np-section" open><summary class="np-dispatch-head">Investigation Desk</summary>'
        '<div class="grid" style="margin-top:16px">' + "".join(cards) + "</div></details>"
    )


def _fmt_investigated_at(report: dict) -> str:
    raw = report.get("investigated_at") or ""
    try:
        return datetime.fromisoformat(raw).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, TypeError):
        return _h(str(raw))


def _investigation_analysis_html(report: dict) -> str:
    """Render one report's full analysis (finding/impact/evidence/alternatives/next_checks/limitations), escaped."""
    finding = _h(str(report.get("finding") or "No finding returned."))
    impact = _h(str(report.get("impact") or ""))
    limitations = _h(str(report.get("limitations") or ""))

    def items(values) -> str:
        if not values:
            return ""
        return "<ul>" + "".join(f"<li>{_h(str(v))}</li>" for v in values) + "</ul>"

    evidence = report.get("evidence") if isinstance(report.get("evidence"), list) else []
    alternatives = report.get("alternatives") if isinstance(report.get("alternatives"), list) else []
    next_checks = report.get("next_checks") if isinstance(report.get("next_checks"), list) else []
    parts = [f"<p>{finding}</p>"]
    if impact:
        parts.append(f"<p><strong>Impact:</strong> {impact}</p>")
    if evidence:
        parts.append("<strong>Evidence</strong>" + items(evidence))
    if alternatives:
        parts.append("<strong>Alternatives</strong>" + items(alternatives))
    if next_checks:
        parts.append("<strong>Read-only next checks</strong>" + items(next_checks))
    if limitations:
        parts.append(f"<p><strong>Limitations:</strong> {limitations}</p>")
    return "".join(parts)


def _investigations_archive_html(reports: list[dict]) -> str:
    """Render the persisted investigation archive page (newest first, grouped)."""
    if not reports:
        return (
            '<div class="arch-empty">'
            "No investigations recorded yet &mdash; reports appear here after an "
            "edition&#39;s investigation desk runs its checks."
            "</div>"
        )

    cards = []
    for group in group_related_investigations(reports):
        members = group["reports"]  # newest-first
        count = group["count"]
        newest = members[0]
        oldest = members[-1]
        confidence = _h(str(newest.get("confidence") or "low").title())
        headline = _h(str(newest.get("headline") or "Untitled investigation"))

        summary = [
            '<details class="card inv-details"><summary>',
            '<span class="card-title">Investigation</span>',
            f'<span class="inv-headline">{headline}</span>',
        ]
        if count > 1:
            summary.append(f'<span class="inv-count">{count} occurrences</span>')
        summary.append(
            f'<span class="card-meta">{confidence} confidence &middot; {_fmt_investigated_at(newest)}</span>'
            "</summary>"
        )

        body = [
            '<div class="card-body">',
            f'<p class="inv-meta">{count} analyses &middot; first {_fmt_investigated_at(oldest)}'
            f' &middot; last {_fmt_investigated_at(newest)}'
            f' &middot; confidence {confidence}</p>',
            f'<div class="inv-analysis-hd">Latest analysis &middot; {_fmt_investigated_at(newest)}</div>',
            _investigation_analysis_html(newest),
        ]
        if count > 1:
            n_prev = count - 1
            label = f"{n_prev} earlier analysis" if n_prev == 1 else f"{n_prev} earlier analyses"
            body.append(f'<details class="inv-earlier"><summary>{label}</summary>')
            for earlier in members[1:]:  # newest-first
                conf = _h(str(earlier.get("confidence") or "low").title())
                hd = _h(str(earlier.get("headline") or "Untitled investigation"))
                body.append(
                    '<details class="inv-occ"><summary>'
                    f'<span class="inv-occ-hd">{hd}</span>'
                    f'<span class="card-meta">{conf} confidence &middot; {_fmt_investigated_at(earlier)}</span>'
                    "</summary>"
                    f'<div class="inv-occ-body">{_investigation_analysis_html(earlier)}</div>'
                    "</details>"
                )
            body.append("</details>")
        body.append("</div>")

        cards.append("".join(summary) + "".join(body) + "</details>")
    return '<div class="arch-index">' + "".join(cards) + "</div>"


def _init_page() -> str:
    body = (
        '<header class="mast"><hr class="rule-dbl">'
        f'<div class="mast-name">{SITE_NAME}</div>'
        '<div class="mast-sub">Homelab Intelligence Dispatch &mdash; Est. 2026</div>'
        '</header>'
        '<div style="text-align:center;margin-top:60px;font-family:\'Courier New\',monospace">'
        '<p style="color:var(--gold);font-size:1rem">Initializing&#x2026;</p>'
        '<p style="color:var(--muted);font-size:12px;margin-top:8px">'
        'First edition ready in a few minutes</p>'
        '</div>'
    )
    return page_wrap(body, refresh=30)


def _status_bar(
    n_running: int,
    unhealthy: list,
    update_hosts: dict,
    n_issues: int,
    issues_label: str,
    alerts: Optional[list] = None,
) -> str:
    hosts = {k: v for k, v in update_hosts.items() if k != "_checked_at"}
    pending: list[str] = []
    for host, hdata in hosts.items():
        for r in hdata.get("results", []):
            if r["status"] != "update_available":
                continue
            ver = f" → {r['new_version']}" if r.get("new_version") else ""
            line = f"{host}/{r['container']}{ver}"
            cl = r.get("changelog_analysis")
            if cl:
                line += f"\n  {cl[:120]}"
            pending.append(line)
    n_updates = len(pending)
    n_unhealthy = len(unhealthy)

    def _dot(cls: str, text: str) -> str:
        return f'<span class="{cls}">{text}</span>'

    parts: list[str] = []
    if alerts:
        tip = _h("\n".join(f"{a['label']}: {a['detail']}" for a in alerts))
        parts.append(f'<span class="c-err has-tip" data-tip="{tip}">&#x26a0; {len(alerts)} service(s) down</span>')
    parts.append(_dot("c-ok" if not n_unhealthy else "c-err",
                  f"{'✓' if not n_unhealthy else '✗'} {n_running} containers"))
    if n_unhealthy:
        parts.append(_dot("c-err", f"⚠ {n_unhealthy} unhealthy"))
    if n_updates:
        tip = _h("\n".join(pending))
        parts.append(f'<span class="c-warn has-tip" data-tip="{tip}">{n_updates} image updates available</span>')
    else:
        parts.append(_dot("c-ok", "all images current"))
    if n_issues:
        parts.append(f"<span>{n_issues} {issues_label}</span>")
    else:
        parts.append(_dot("c-ok", f"no {issues_label}"))
    return '<div class="np-status">' + "".join(parts) + '</div>'


def _built_at_text(record: dict) -> str:
    built_at = record.get("built_at", "")
    if built_at:
        return built_at[0:16].replace("T", " ") + " UTC"
    return "unknown time"


@app.post("/api/events/seerr")
async def receive_seerr_event(request: Request):
    """Receive Seerr's generic webhook and retain a bounded event history."""
    payload = await authenticated_payload(request)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "JSON object required"}, status_code=400)

    event = str(payload.get("event") or payload.get("notification_type") or "").strip()
    subject = str(payload.get("subject") or "").strip()
    message = str(payload.get("message") or "").strip()
    if not any((event, subject, message)):
        return JSONResponse({"error": "event, subject, or message required"}, status_code=400)

    record = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "notification_type": str(payload.get("notification_type") or "")[:120],
        "event": event[:120],
        "subject": subject[:300],
        "message": message[:2000],
    }
    media = payload.get("media")
    if isinstance(media, dict):
        record["media"] = {
            key: media[key] for key in ("mediaType", "tmdbId", "tvdbId")
            if key in media and isinstance(media[key], (str, int))
        }
    events = load_redacted(MEDIA_EVENTS_FILE) or []
    if not isinstance(events, list):
        events = []
    events.append(record)
    save_json(MEDIA_EVENTS_FILE, events[-_MEDIA_EVENT_LIMIT:])
    return JSONResponse({"accepted": True}, status_code=202)


@app.get("/classic")
async def index():
    today = load_redacted(TODAY_FILE)
    updates_raw = load_redacted(UPDATES_FILE) or {}
    unhealthy, _, n_running = await get_container_status_async()
    update_hosts = updates_raw.get("hosts", {})
    if updates_raw.get("checked_at"):
        update_hosts["_checked_at"] = updates_raw["checked_at"][11:16] + " UTC"

    if today is None:
        return Response(content=_init_page(), media_type="text/html; charset=utf-8")

    newspaper = today.get("newspaper")
    stale = today.get("generation_status") == "stale" and bool(newspaper)
    docker_issues = today.get("docker_issues") or []
    loki_issues   = today.get("loki_issues") or []

    if newspaper:
        articles_html = render_articles_html(newspaper)
        page_refresh  = REFRESH_INTERVAL
    elif newspaper == []:
        articles_html = (
            '<div class="np-pending">'
            f'Edition unavailable — next update in {UPDATE_INTERVAL // 60} min<br>'
            '<small style="font-size:0.75rem">'
            '<a href="/classic/current" style="color:var(--gold2)">View rolling report</a>'
            '</small></div>'
        )
        page_refresh = UPDATE_INTERVAL
    else:
        articles_html = (
            '<div class="np-pending">'
            "The newsroom is preparing today's edition&#x2026;<br>"
            '<small style="font-size:0.75rem">Check back in a few minutes</small>'
            '</div>'
        )
        page_refresh = 30

    n_issues = len(docker_issues) + len(loki_issues)
    status = _status_bar(n_running, unhealthy, update_hosts, n_issues, "log issues today",
                          alerts=updates_raw.get("alerts"))
    body = (
        masthead_today(_built_at_text(today), stale=stale)
        + nav_bar("front")
        + articles_html
        + _investigations_html(today.get("investigations") or [])
        + status
    )
    return Response(content=page_wrap(body, refresh=page_refresh),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/current")
async def current_events():
    rolling = load_redacted(ROLLING_FILE)
    updates_raw = load_redacted(UPDATES_FILE) or {}
    unhealthy, starting, n_running = await get_container_status_async()
    update_hosts = updates_raw.get("hosts", {})
    if updates_raw.get("checked_at"):
        update_hosts["_checked_at"] = updates_raw["checked_at"][11:16] + " UTC"

    if rolling is None:
        return Response(content=_init_page(), media_type="text/html; charset=utf-8")

    newspaper     = rolling.get("newspaper")
    docker_issues = rolling.get("docker_issues") or []
    loki_issues   = rolling.get("loki_issues") or []
    docker_analysis = rolling.get("docker_analysis")
    loki_analysis   = rolling.get("loki_analysis")
    now_str = _built_at_text(rolling)
    stale = rolling.get("generation_status") == "stale" and bool(newspaper)

    if newspaper:
        articles_html = render_articles_html(newspaper)
        page_refresh  = REFRESH_INTERVAL
    elif newspaper == []:
        articles_html = f'<div class="np-pending">Report unavailable — refreshing in {REFRESH_INTERVAL // 60} min</div>'
        page_refresh  = REFRESH_INTERVAL
    else:
        articles_html = (
            '<div class="np-pending">Preparing live report&#x2026;<br>'
            '<small style="font-size:0.75rem">Check back in a few minutes</small></div>'
        )
        page_refresh = 30

    body = (
        masthead_rolling(now_str, stale=stale)
        + nav_bar("current")
        + articles_html
        + _investigations_html(rolling.get("investigations") or [])
        + '<details class="np-section" open>'
        + '<summary class="np-dispatch-head">Field Dispatches</summary>'
        + '<div class="grid" style="margin-top:16px">'
        + alerts_card(updates_raw.get("alerts") or [])
        + containers_card(unhealthy, starting, n_running)
        + updates_card(update_hosts)
        + log_card("Docker Container Logs", f"Last {ROLLING_HOURS}h", docker_issues, docker_analysis)
        + log_card("Network &amp; Syslog", f"Last {ROLLING_HOURS}h &nbsp;&middot;&nbsp; via Loki", loki_issues, loki_analysis)
        + '</div></details>'
    )
    return Response(content=page_wrap(body, refresh=page_refresh),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/wire")
async def wire_reports():
    intel = load_redacted(HOMELAB_INTEL_FILE)
    updates_raw = load_redacted(UPDATES_FILE) or {}
    update_hosts = updates_raw.get("hosts", {})

    if intel is None and not update_hosts:
        return Response(content=_init_page(), media_type="text/html; charset=utf-8")

    checked_at = ""
    if intel and intel.get("checked_at"):
        raw = intel["checked_at"]
        checked_at = raw[0:16].replace("T", " ") + " UTC"
    elif updates_raw.get("checked_at"):
        raw = updates_raw["checked_at"]
        checked_at = raw[0:16].replace("T", " ") + " UTC"

    articles = (intel or {}).get("articles") or []
    sources  = (intel or {}).get("sources", {})

    if articles:
        articles_html = render_articles_html(articles)
    elif intel is not None:
        articles_html = (
            '<div class="np-pending">'
            f'Wire desk is compiling the next bulletin&#x2026;<br>'
            '<small style="font-size:0.75rem">Check back in a few minutes</small>'
            '</div>'
        )
    else:
        articles_html = (
            '<div class="np-pending">Initializing wire reports&#x2026;<br>'
            '<small style="font-size:0.75rem">First check runs at startup</small></div>'
        )

    # Source status grid
    source_rows: list[str] = []
    for key, src in sources.items():
        raw_label = src.get("label", key)
        lbl    = _h(raw_label)
        status = src.get("status", "unknown")
        updates = src.get("updates", [])
        ts_str  = src.get("ts", "")
        ts_disp = _h(ts_str[11:16]) if ts_str else ""

        if status == "error":
            err = _h(src.get("error", "unknown")[:60])
            row_body = f'<span class="c-warn">&#x26a0; check failed: {err}</span>'
        elif updates:
            items = []
            for u in updates[:5]:
                pkg = _h(u.get("package") or u.get("app", "?"))
                new = _h(u.get("new_version", "?"))
                items.append(f'<span class="c-warn">{pkg} &#x2192; {new}</span>')
            row_body = " &nbsp; ".join(items)
        else:
            row_body = '<span class="c-ok">&#x2713; current</span>'

        lbl_cls = "c-gold has-tip" if updates else "c-gold"
        tip_attr = f' data-tip="{_h(update_howto(source_label=raw_label))}"' if updates else ""
        source_rows.append(
            '<div class="upd">'
            f'<span class="{lbl_cls}"{tip_attr}>{lbl}'
            + (f'<span class="c-dim" style="font-size:11px"> &mdash; {ts_disp}</span>' if ts_disp else '')
            + f'</span>{row_body}</div>'
        )

    # Docker image updates summary
    docker_rows: list[str] = []
    for label, host in update_hosts.items():
        available = [r for r in host.get("results", []) if r["status"] == "update_available"]
        if not available:
            continue
        for r in available[:5]:
            ver = f" &#x2192; {_h(r['new_version'])}" if r.get("new_version") else ""
            tip = _h(update_howto(container=r["container"], host=label))
            docker_rows.append(
                '<div class="upd">'
                f'<span class="c-blue has-tip" data-tip="{tip}">{_h(label)}/{_h(r["container"])}</span>'
                f'<span class="c-dim">{_h(r["image"])}{ver}</span>'
                '</div>'
            )

    dispatches = ""
    if source_rows or docker_rows:
        all_rows = source_rows + (
            ['<hr class="rule-sng" style="margin:8px 0">'] + docker_rows if docker_rows else []
        )
        dispatches = (
            '<details class="np-section" open>'
            '<summary class="np-dispatch-head">Sources &amp; Status</summary>'
            '<div style="margin-top:12px">'
            + "<br>".join(all_rows)
            + '</div></details>'
        )

    body = masthead_wire(checked_at or "pending") + nav_bar("wire") + articles_html + dispatches
    return Response(content=page_wrap(body, refresh=UPDATE_INTERVAL),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/blotter")
async def blotter():
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = masthead_rolling(now_str) + nav_bar("blotter") + render_blotter_skeleton()
    return Response(content=page_wrap(body), media_type="text/html; charset=utf-8")


_CS_PAGE = 50  # rows per page for CrowdSec infinite scroll


@app.get("/api/bans")
async def api_bans():
    bans, probes = await get_blotter()
    ip_cache = load_redacted(IP_INTEL_FILE) or {}
    intel = {b["ip"]: ip_cache.get(b["ip"], {}) for b in bans}
    cf_bans = [b for b in bans if b.get("source") != "crowdsec"]
    cs_bans = [b for b in bans if b.get("source") == "crowdsec"]
    # Only query AbuseIPDB for IPs that actually connected (cf-fail2ban + probes);
    # CrowdSec preemptive blocks never touched the server so skip them there.
    cf_ban_ips = {b["ip"] for b in cf_bans}
    asyncio.create_task(enrich_ips([b["ip"] for b in bans], abuse_only_ips=cf_ban_ips))
    asn_suggestions = _suggest_asn_blocks(bans)
    asn_blocks      = check_asn_blocks()
    # Return only the first page of CS rows; JS fetches more via /api/cs-bans
    first_cs = cs_bans[:_CS_PAGE]
    return JSONResponse({
        "cf":                   [_render_ban_row(b, intel) for b in cf_bans],
        "cs":                   [_render_ban_row(b, intel) for b in first_cs],
        "cs_total":             len(cs_bans),
        "asn_blocks_html":      render_asn_blocklist_html(asn_blocks),
        "asn_suggestions_html": render_asn_suggestions_html(asn_suggestions),
    })


@app.get("/api/cs-bans")
async def api_cs_bans(offset: int = 0):
    bans, probes = await get_blotter()
    cs_bans = [b for b in bans if b.get("source") == "crowdsec"]
    page = cs_bans[offset:offset + _CS_PAGE]
    ip_cache = load_redacted(IP_INTEL_FILE) or {}
    intel = {b["ip"]: ip_cache.get(b["ip"], {}) for b in page}
    return JSONResponse({
        "rows":     [_render_ban_row(b, intel) for b in page],
        "total":    len(cs_bans),
        "has_more": offset + _CS_PAGE < len(cs_bans),
    })


@app.get("/classic/entertainment")
async def entertainment():
    data = load_redacted(LIBRARY_SCAN_FILE)
    recent_media = load_redacted(RECENT_MEDIA_FILE) or {}
    media_events = recent_media.get("media_events") or []
    media_links = recent_media.get("media_links") or {}
    refreshed_at = str(recent_media.get("refreshed_at") or "")
    now_str = (
        refreshed_at[0:16].replace("T", " ") + " UTC"
        if refreshed_at else "awaiting first hourly refresh"
    )
    body = (
        masthead_rolling(now_str)
        + nav_bar("entertainment")
        + render_recent_media_html(media_events, media_links)
        + render_library_scan_html(data)
    )
    return Response(content=page_wrap(body), media_type="text/html; charset=utf-8")


@app.get("/classic/detailed")
async def classic_detailed():
    return RedirectResponse(url="/classic/current", status_code=301)


@app.get("/detailed")
async def detailed():
    """Old detailed-report link, now a classic alias."""
    return RedirectResponse(url="/classic/current", status_code=301)


@app.get("/classic/archive")
async def archive_index():
    from itertools import groupby
    index = load_redacted(ARCHIVE_INDEX) or []
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if not index:
        content = '<div class="arch-empty">No archives yet &mdash; the first edition will appear tomorrow morning.</div>'
    else:
        # Group by YYYY-MM, preserving newest-first order from the index
        def _ym(entry): return entry["date"][:7]
        def _year(ym): return ym[:4]

        sections = []
        prev_year = None
        for ym, group in groupby(index, key=_ym):
            year = _year(ym)
            entries = list(group)
            month_label = datetime.strptime(ym, "%Y-%m").strftime("%B %Y")
            is_first = not sections  # open the most recent month

            if year != prev_year:
                sections.append(f'<div class="arch-section-head">{_h(year)}</div>')
                prev_year = year

            top = entries[0]
            lead_headline = _h(top["headline"]) if top.get("headline") else ""
            day_count = len(entries)

            rows = []
            for entry in entries:
                d = entry["date"]
                headline = _h(entry["headline"]) if entry.get("headline") else '<span class="c-dim">No articles</span>'
                n_issues = entry.get("n_issues", 0)
                rows.append(
                    f'<a class="arch-day" href="/classic/archive/{_h(d)}">'
                    f'<span class="arch-date">{_h(d)}</span>'
                    f'<span class="arch-headline">{headline}</span>'
                    f'<span class="arch-meta">{n_issues} issues</span></a>'
                )

            open_attr = " open" if is_first else ""
            sections.append(
                f'<details class="arch-period"{open_attr}>'
                f'<summary>'
                f'<div class="arch-period-hd">'
                f'<span class="arch-date">{_h(month_label)}</span>'
                f'<span class="arch-meta">{day_count} edition{"s" if day_count != 1 else ""}</span>'
                f'</div>'
                f'<div class="arch-period-lead">{lead_headline}</div>'
                f'</summary>'
                f'<div class="arch-period-body arch-index">{"".join(rows)}</div>'
                f'</details>'
            )

        content = '<div class="arch-index">' + "".join(sections) + '</div>'

    body = masthead_rolling(now_str) + nav_bar("archive") + content
    return Response(content=page_wrap(body, refresh=3600),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/investigations")
async def investigations_archive():
    reports = load_redacted(INVESTIGATIONS_ARCHIVE_FILE) or []
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    content = _investigations_archive_html(reports)
    body = masthead_rolling(now_str) + nav_bar("investigations") + content
    return Response(content=page_wrap(body, refresh=3600),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/archive/{date_str}")
async def archive_day(date_str: str):
    import os as _os
    from datetime import datetime as _dt
    try:
        _dt.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return Response(content="Invalid date. Use YYYY-MM-DD.", status_code=400,
                        media_type="text/plain")
    rec = load_redacted(_os.path.join(ARCHIVE_DIR, f"{date_str}.json"))
    if rec is None:
        return Response(content=f"No archive found for {date_str}.", status_code=404,
                        media_type="text/plain")

    bans = rec.get("bans") or []
    articles_html = render_articles_html(rec.get("newspaper") or [])
    body = (
        masthead_archive(date_str)
        + nav_bar("archive-day")
        + articles_html
        + _investigations_html(rec.get("investigations") or [])
        + render_blotter_html(bans, collapsed=True)
        + '<div class="grid" style="margin-top:24px">'
        + log_card("Docker Container Logs", f"Full day &mdash; {_h(date_str)}",
                   rec.get("docker_issues") or [], rec.get("docker_analysis"))
        + log_card("Network &amp; Syslog", f"Full day &mdash; {_h(date_str)} &nbsp;&middot;&nbsp; via Loki",
                   rec.get("loki_issues") or [], rec.get("loki_analysis"))
        + '</div>'
    )
    return Response(content=page_wrap(body, refresh=None),
                    media_type="text/html; charset=utf-8")


def _section(title: str, items: list[dict], label_key: str, empty_msg: str) -> str:
    html = f'<div class="arch-section-head">{_h(title)}</div>'
    if not items:
        return html + f'<div class="np-pending">{_h(empty_msg)}</div>'
    parts = []
    for idx, item in enumerate(items):
        label    = item.get(label_key, "")
        articles = item.get("articles") or []
        lead     = articles[0]["headline"] if articles else ""
        count    = len(articles)
        open_attr = " open" if idx == 0 else ""
        parts.append(
            f'<details class="arch-period"{open_attr}>'
            f'<summary>'
            f'<div class="arch-period-hd">'
            f'<span class="arch-date">{_h(label)}</span>'
            f'<span class="arch-meta">{count} article{"s" if count != 1 else ""}</span>'
            f'</div>'
            + (f'<div class="arch-period-lead">{_h(lead)}</div>' if lead else '')
            + f'</summary>'
            f'<div class="arch-period-body">{render_articles_html(articles)}</div>'
            f'</details>'
        )
    return html + "".join(parts)


def render_trend_intelligence(snapshot: dict) -> str:
    """Render a validated cached trend snapshot with links to supporting editions."""
    if not snapshot:
        return (
            '<div class="arch-section-head">Newsroom Analysis</div>'
            '<div class="np-pending">The newsroom is preparing its first long-range analysis.</div>'
        )

    overview = _h(str(snapshot.get("overview") or ""))
    generated = str(snapshot.get("generated_at") or "")
    generated_label = generated[:16].replace("T", " ") + " UTC" if generated else "unknown time"
    archive_range = snapshot.get("archive_range") or {}
    edition_count = int(archive_range.get("editions") or 0)

    measurement_parts: list[str] = []
    for window in ("7d", "30d", "90d"):
        measurement = (snapshot.get("measurements") or {}).get(window) or {}
        top_sections = measurement.get("top_sections") or []
        top_section = ""
        if top_sections and isinstance(top_sections[0], dict):
            section = _h(str(top_sections[0].get("section") or ""))
            count = int(top_sections[0].get("articles") or 0)
            top_section = f'<div class="arch-meta">Most reported: {section} ({count})</div>'

        top_services = measurement.get("top_services") or []
        operational = ""
        if top_services and isinstance(top_services[0], dict):
            service = _h(str(top_services[0].get("service") or ""))
            events = int(top_services[0].get("events") or 0)
            operational = (
                f'<div class="arch-meta">{int(measurement.get("operational_events") or 0)} operational events '
                f'&middot; most active: {service} ({events})</div>'
            )

        measurement_parts.append(
            '<div class="card"><div class="card-head">'
            f'<span>{_h(window)} measured</span></div>'
            f'<div class="card-body"><strong>{int(measurement.get("editions") or 0)}</strong> editions, '
            f'<strong>{int(measurement.get("articles") or 0)}</strong> articles{top_section}{operational}</div></div>'
        )

    finding_parts: list[str] = []
    for finding in snapshot.get("findings") or []:
        dates = [str(value) for value in finding.get("evidence_dates") or []]
        evidence = ""
        if dates:
            links = " · ".join(
                f'<a href="/classic/archive/{_h(value)}">{_h(value)}</a>' for value in dates
            )
            evidence = f'<div class="arch-meta">Supporting editions: {links}</div>'
        finding_parts.append(
            '<details class="arch-period">'
            '<summary><div class="arch-period-hd">'
            f'<span class="arch-date">{_h(str(finding.get("window") or ""))} · '
            f'{_h(str(finding.get("direction") or ""))}</span>'
            f'<span class="arch-meta">{_h(str(finding.get("confidence") or ""))} confidence · inferred</span>'
            '</div>'
            f'<div class="arch-period-lead">{_h(str(finding.get("title") or ""))}</div>'
            '</summary><div class="arch-period-body">'
            f'<div class="article"><p>{_h(str(finding.get("summary") or ""))}</p>{evidence}</div>'
            '</div></details>'
        )

    watchlist = snapshot.get("watchlist") or []
    watchlist_html = ""
    if watchlist:
        items = "".join(f"<li>{_h(str(item))}</li>" for item in watchlist)
        watchlist_html = (
            '<details class="arch-period"><summary><div class="arch-period-hd">'
            '<span class="arch-date">What to watch next</span>'
            '<span class="arch-meta">signals, not predictions</span></div></summary>'
            f'<div class="arch-period-body"><ul>{items}</ul></div></details>'
        )

    return (
        '<div class="arch-section-head">Newsroom Analysis</div>'
        '<div class="card full"><div class="card-head">'
        f'<span>Hindsight reflection across {edition_count} archived editions</span>'
        f'<span class="arch-meta">Generated {_h(generated_label)}</span></div>'
        f'<div class="card-body"><p>{overview}</p></div></div>'
        f'<div class="grid">{"".join(measurement_parts)}</div>'
        + "".join(finding_parts)
        + watchlist_html
    )


def _service_href(name: str) -> str:
    return f'/classic/service/{quote(name, safe="")}'


_SEVERITY_LABEL = {"error": ("c-err", "ERR"), "warn": ("c-warn", "WRN"), "info": ("c-dim", "INFO")}


def _severity_badge(severity: str) -> str:
    cls, label = _SEVERITY_LABEL.get(severity, ("c-dim", severity.upper()[:4] or "?"))
    return f'<span class="{cls}">{label}</span>'


def _service_event_row(event: dict) -> str:
    observed = str(event.get("observed_at") or "")[:16].replace("T", " ")
    attrs = event.get("attributes") or {}
    detail = ", ".join(f"{k}={v}" for k, v in attrs.items() if v not in (None, ""))
    return (
        '<div class="issue">'
        + _severity_badge(str(event.get("severity") or ""))
        + f'<span class="c-dim">{_h(observed)} UTC</span>'
        + f'<span class="c-gold">{_h(str(event.get("event_type") or ""))}</span>'
        + f'<span>{_h(detail[:220])}</span>'
        + '</div>'
    )


def _search_result_row(headline: str, blurb: str, section: str, meta_label: str, href: str) -> str:
    return (
        f'<a class="arch-day" href="{href}">'
        f'<span class="arch-headline">{_h(headline)}</span>'
        f'<span class="arch-meta">{_h(section)} &middot; {_h(meta_label)}</span></a>'
        f'<div class="arch-period-lead" style="margin:-4px 0 12px 0">{_h(blurb)}</div>'
    )


@app.get("/classic/search")
async def search_page(q: str = ""):
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    query = q.strip()
    rows = ""

    if query:
        today = load_redacted(TODAY_FILE) or {}
        rolling = load_redacted(ROLLING_FILE) or {}
        current_hits = [
            (article, "/classic", "today's front page")
            for article in search_current_articles(today.get("newspaper") or [], query)
        ] + [
            (article, "/classic/current", "current events")
            for article in search_current_articles(rolling.get("newspaper") or [], query)
        ]
        rows += "".join(
            _search_result_row(a.get("headline", ""), a.get("blurb", ""), a.get("section", ""), label, href)
            for a, href, label in current_hits
        )

        ensure_index(SEARCH_INDEX_FILE, ARCHIVE_DIR, ARCHIVE_INDEX)
        rows += "".join(
            _search_result_row(r["headline"], r["blurb"], r["section"], r["date"], f'/classic/archive/{r["date"]}')
            for r in search_archive(SEARCH_INDEX_FILE, query)
        )

        content = f'<div class="arch-index">{rows}</div>' if rows else (
            f'<div class="arch-empty">No articles match &ldquo;{_h(query)}&rdquo;.</div>'
        )
    else:
        content = '<div class="arch-empty">Search headlines and article text across every edition.</div>'

    form = (
        f'<form method="get" action="/classic/search" class="np-status" style="margin:16px 0">'
        f'<input type="text" name="q" value="{_h(query)}" placeholder="Search articles&hellip;" '
        'style="font-family:inherit;padding:6px 10px;width:280px;max-width:70vw">'
        '<button type="submit" style="font-family:inherit;padding:6px 14px;margin-left:8px">Search</button>'
        '</form>'
    )

    body = masthead_rolling(now_str) + nav_bar("search") + form + content
    return Response(content=page_wrap(body, refresh=None),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/services")
async def services_index():
    events = load_redacted(EVENT_LEDGER_FILE) or []
    counts = Counter(str(e["service"]) for e in events if e.get("service"))
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if not counts:
        content = '<div class="arch-empty">No operational events recorded yet.</div>'
    else:
        rows = "".join(
            f'<a class="arch-day" href="{_service_href(name)}">'
            f'<span class="arch-date">{_h(name)}</span>'
            f'<span class="arch-meta">{count} event{"s" if count != 1 else ""}</span></a>'
            for name, count in counts.most_common()
        )
        content = f'<div class="arch-index">{rows}</div>'

    body = (
        masthead_rolling(now_str) + nav_bar("services")
        + '<div class="arch-section-head">Services</div>' + content
    )
    return Response(content=page_wrap(body, refresh=3600),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/service/{name}")
async def service_timeline(name: str):
    events = load_redacted(EVENT_LEDGER_FILE) or []
    matches = [e for e in events if str(e.get("service")) == name]
    if not matches:
        return Response(content=f"No events recorded for service '{_h(name)}'.",
                        status_code=404, media_type="text/plain")
    matches.sort(key=lambda e: str(e.get("observed_at") or ""), reverse=True)

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = (
        masthead_rolling(now_str) + nav_bar("service-detail")
        + f'<div class="arch-section-head">{_h(name)}</div>'
        + f'<div class="arch-meta">{len(matches)} event{"s" if len(matches) != 1 else ""} in the last 90 days</div>'
        + "".join(_service_event_row(e) for e in matches)
    )
    return Response(content=page_wrap(body, refresh=3600),
                    media_type="text/html; charset=utf-8")


@app.get("/classic/trends")
async def trends():
    periodic = load_redacted(PERIODIC_FILE) or {}
    intelligence = load_redacted(TREND_INTELLIGENCE_FILE) or {}
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    sections: list[str] = [render_trend_intelligence(intelligence)]

    sections.append(_section(
        "Annual Reports", periodic.get("yearly", []), "year",
        "No annual reports yet — first one on January 1st.",
    ))
    sections.append(_section(
        "Monthly Reviews", periodic.get("monthly", []), "period",
        "No monthly reviews yet — first one on the 1st of next month.",
    ))
    sections.append(_section(
        "Weekly Digests", periodic.get("weekly", []), "period",
        "No weekly digests yet — first one this Sunday at midnight UTC.",
    ))

    body = masthead_rolling(now_str) + nav_bar("trends") + "".join(sections)
    return Response(content=page_wrap(body, refresh=3600),
                    media_type="text/html; charset=utf-8")


@app.get("/favicon.svg")
async def favicon_svg():
    return Response(content=_FAVICON_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico")
async def favicon_ico():
    return Response(content=_FAVICON_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/health")
async def health():
    return JSONResponse({"status": "ok", "ts": datetime.now(timezone.utc).isoformat()})


# --- Root SPA mount -------------------------------------------------------
# Registered last so every API, classic page, asset mount, favicon and health
# route above wins; the catch-all only serves browser routes of the client.

_SPA_RESERVED_TOP_LEVEL = {"api", "classic", "assets", "reader"}


@app.get("/", include_in_schema=False)
async def reader_index():
    """Serve the Solid client shell at the site root."""
    return _reader_shell()


@app.get("/{path:path}", include_in_schema=False)
async def reader_client_route(path: str):
    """Serve the shell for client routes, but never mask API/classic 404s."""
    if path.split("/", 1)[0] in _SPA_RESERVED_TOP_LEVEL:
        return Response(content="Not Found", status_code=404, media_type="text/plain")
    return _reader_shell()
