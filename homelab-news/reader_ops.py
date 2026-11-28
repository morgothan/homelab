"""Operational reader API.

Wire desk, Police Blotter, entertainment, trends, service ledger and investigation
desk endpoints for the reader SPA. Everything here is read-only and redacted at
load time.

This module deliberately does not import ``web``: web includes this router, so
importing it back would be circular.
"""

import asyncio
from collections import Counter

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from config import (
    LOCAL, EVENT_LEDGER_FILE, HOMELAB_INTEL_FILE, IP_INTEL_FILE,
    LIBRARY_SCAN_FILE, PERIODIC_FILE, RECENT_MEDIA_FILE, REFRESH_INTERVAL, ROLLING_FILE,
    TREND_INTELLIGENCE_FILE, UPDATES_FILE,
)
import article_snapshots
from investigations import grouped_archive
import media
from reader_common import cache_headers, clamp, load_redacted, offset as _offset_value, record_date, text
from reader import project_edition
from security import check_asn_blocks, schedule_enrichment, _suggest_asn_blocks
from blotter import get_blotter

router = APIRouter(prefix="/api/reader")


# Per-host mapping for Docker-based updates: label (as reported by _check_host) -> FQDN
# running this repo's dc.sh wrapper. Hosts not listed here aren't managed by this repo.
_DC_SH_HOSTS = {
    "local": f"traefik.{LOCAL}",
    "spark": f"spark.{LOCAL}",
}

# Non-Docker update sources (see updates.py check_* functions) -> how to actually apply them.
_SOURCE_HOWTO = {
    "Proxmox VE":      "SSH to the Proxmox host: apt update && apt upgrade -y "
                        "(hypervisor — do this in a maintenance window)",
    "Primary DNS":     "AdGuard Home UI → Settings → General → Check for updates (self-updates in place)",
    "Secondary DNS":   "Proxmox LXC 110: pct exec 110 -- /opt/AdGuardHome/AdGuardHome -s update",
    "Kids DNS":        "AdGuard Home UI → Settings → General → Check for updates (self-updates in place)",
    "Jellyfin":        "Jellyfin Dashboard → General → Check for updates (not managed by this repo)",
    "TrueNAS Apps":    'TrueNAS UI → Apps → Update, or over SSH: midclt call app.upgrade \'["<app>"]\'',
    "TrueNAS Scale":   "TrueNAS UI → System → Update (reboots the NAS), or: midclt call update.update",
    "Home Assistant":  "HA UI → Settings → System → Updates → Update",
    "Beszel":          "SSH to the Beszel host: docker compose pull beszel && docker compose up -d beszel",
    "TensorFold TP2":  f"TensorFold TP2 is built from source on the spark cluster "
                        f"(systemd: tensorfold-tp2 on spark1, engine from bertholomus/TensorFold, "
                        f"kit from the recipe repo, model deepseek-v4.1-flash). Engine update: in "
                        f"~tf1017/engine, fetch and check out the newer branch commit, re-apply "
                        f"patches/000{{1-3}}.patch (git am), rebuild with prep-build.sh, rsync "
                        f"engine-bin to spark2, then sudo systemctl restart tensorfold-tp2. Kit update: "
                        f"bump --branch in prep-assemble.sh, re-run prep-assemble.sh, and verify with "
                        f"tools/verify_kit.sh on both nodes. Rollback to vLLM: "
                        f"sudo systemctl disable --now tensorfold-tp2 && "
                        f"sudo systemctl enable --now sparkrun-deepseek.",
    "vLLM":            f"Distributed vLLM is the spark cluster's rollback path "
                        f"(systemd: sparkrun-deepseek on spark1, recipe @spark-arena/c236b076..., "
                        f"model deepseek-v4-flash-0731). Update the sparkrun CLI: SSH to spark.{LOCAL} "
                        f"(and the docker host): sparkrun setup update. Swap the vLLM build / model: "
                        f"pick a newer recipe (sparkrun search / sparkrun show @spark-arena/<id>), then "
                        f"sparkrun export systemd <recipe> --cluster <spark-cluster> --port 8000 "
                        f"--served-model-name <name> --service-name sparkrun-deepseek --install, and "
                        f"sudo systemctl restart sparkrun-deepseek. Return to TensorFold: "
                        f"sudo systemctl disable --now sparkrun-deepseek && "
                        f"sudo systemctl enable --now tensorfold-tp2.",
    "DGX Spark":       f"SSH to spark.{LOCAL}: sudo apt update && sudo apt upgrade "
                        "(NVIDIA driver/CUDA packages — review before rebooting)",
    "Traefik Plugins": "Bump the version: field for the plugin in traefik/traefik.yml, "
                        "then: ./dc.sh restart traefik",
}


def update_howto(*, container: str = "", host: str = "", source_label: str = "") -> str:
    """Tooltip text explaining how to actually apply a given update."""
    if source_label:
        return _SOURCE_HOWTO.get(
            source_label,
            f"Update via {source_label}'s own admin UI/CLI — not orchestrated by this repo.",
        )
    fqdn = _DC_SH_HOSTS.get(host)
    if fqdn:
        return f"On {fqdn}: ./dc.sh pull {container} && ./dc.sh up -d {container}"
    return f"SSH to {host} and update via its own docker workflow — not part of this repo's compose stack."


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

def _group_leader_id(group: dict) -> str:
    """Return the leader (newest) report id that identifies a group."""
    reports = group.get("reports") or []
    return text(reports[0].get("id")) if reports else ""


def ban_view(ban: dict) -> dict:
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
    record = load_redacted(ROLLING_FILE)
    edition = None
    built_at = ""
    if isinstance(record, dict):
        built_at = text(record.get("built_at"))
        newspaper = record.get("newspaper")
        if isinstance(newspaper, list) and newspaper:
            edition = project_edition(record)
            edition["date"] = record_date(record)
            edition["live"] = True
            article_snapshots.remember([edition])
    return JSONResponse(
        {"edition": edition, "built_at": built_at, "refresh_interval": REFRESH_INTERVAL},
        headers=cache_headers(None),
    )


@router.get("/wire")
def wire():
    """Return the wire bulletin with structured source and image-update data."""
    intel = load_redacted(HOMELAB_INTEL_FILE)
    updates = load_redacted(UPDATES_FILE)
    intel = intel if isinstance(intel, dict) else {}
    updates = updates if isinstance(updates, dict) else {}

    checked_at = text(intel.get("checked_at") or updates.get("checked_at"))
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
                        "package": text(entry.get("package") or entry.get("app")),
                        "new_version": text(entry.get("new_version")),
                    })
            sources.append({
                "label": text(source.get("label") or key),
                "status": text(source.get("status") or "unknown"),
                "ts": text(source.get("ts")),
                "updates": rows,
                "error": text(source.get("error")),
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
                container = text(row.get("container"))
                docker_updates.append({
                    "host": text(label),
                    "container": container,
                    "image": text(row.get("image")),
                    "new_version": text(row.get("new_version")),
                    "howto": update_howto(container=container, host=text(label)),
                })

    raw_alerts = updates.get("alerts")
    alerts = []
    if isinstance(raw_alerts, list):
        for item in raw_alerts:
            if isinstance(item, str):
                alerts.append(item)
            elif isinstance(item, dict):
                # updates.py emits {"label", "detail"} for check failures and down LXCs.
                alerts.append(f"{text(item.get('label'))}: {text(item.get('detail'))}")

    return JSONResponse(
        {
            "checked_at": checked_at,
            "articles": articles,
            "sources": sources,
            "docker_updates": docker_updates,
            "alerts": alerts,
        },
        headers=cache_headers(None),
    )


@router.get("/blotter")
async def blotter(offset: int = 0, limit: int = 50):
    """Return the Police Blotter as structured data, sharing a 60 s cache."""
    bans, probes = await get_blotter()
    offset = _offset_value(offset)
    limit = clamp(limit, 1, CS_PAGE_MAX)

    ip_cache = await asyncio.to_thread(load_redacted, IP_INTEL_FILE)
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

    # Enrich every ban, but only touch AbuseIPDB for
    # IPs that actually connected (CF-fail2ban bans), never preemptive CrowdSec rows.
    schedule_enrichment(
        [ban["ip"] for ban in bans if ban.get("ip")],
        {ban["ip"] for ban in cf_bans if ban.get("ip")},
    )

    return JSONResponse(
        {
            "cf": [ban_view(ban) for ban in cf_bans],
            "cs": [ban_view(ban) for ban in cs_page],
            "cs_total": len(cs_bans),
            "probes": [_probe_view(probe) for probe in probes],
            "intel": intel,
            "asn_blocks": await asyncio.to_thread(check_asn_blocks),
            "asn_suggestions": _suggest_asn_blocks(bans),
        },
        headers=cache_headers(None),
    )


@router.get("/entertainment")
def entertainment():
    """Return recent media additions and the library scan snapshot."""
    recent = load_redacted(RECENT_MEDIA_FILE)
    recent = recent if isinstance(recent, dict) else {}
    events = recent.get("media_events")
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    links = recent.get("media_links")
    links = links if isinstance(links, dict) else {}

    additions = [
        {"title": title, "href": links.get(title) or None}
        for title in media.library_addition_titles(events)
    ]

    scan = load_redacted(LIBRARY_SCAN_FILE)
    library_scan = None
    if isinstance(scan, dict):
        dupes = scan.get("confirmed_dupes")
        flags = scan.get("lang_flags")
        library_scan = {
            "generated_at": text(scan.get("generated_at")),
            "confirmed_dupes": dupes if isinstance(dupes, list) else [],
            "lang_flags": flags if isinstance(flags, list) else [],
        }

    return JSONResponse(
        {
            "refreshed_at": text(recent.get("refreshed_at")),
            "additions": additions,
            "library_scan": library_scan,
        },
        headers=cache_headers(300),
    )


@router.get("/trends")
def trends():
    """Return the trend intelligence snapshot and periodic reports."""
    intelligence = load_redacted(TREND_INTELLIGENCE_FILE)
    periodic = load_redacted(PERIODIC_FILE)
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
        headers=cache_headers(300),
    )


@router.get("/services")
def services():
    """Return known services ordered by event count descending."""
    events = load_redacted(EVENT_LEDGER_FILE)
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    counts = Counter(text(event.get("service")) for event in events if event.get("service"))
    return JSONResponse(
        {"services": [
            {"name": name, "count": count} for name, count in counts.most_common()
        ]},
        headers=cache_headers(300),
    )


@router.get("/service/{name}")
def service_timeline(name: str, offset: int = 0, limit: int = 100):
    """Return a page of one service's events, newest first, or 404 when it has none."""
    events = load_redacted(EVENT_LEDGER_FILE)
    events = [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []
    matches = [event for event in events if text(event.get("service")) == name]
    if not matches:
        raise HTTPException(status_code=404, detail="service not found")
    matches.sort(key=lambda event: text(event.get("observed_at")), reverse=True)
    offset = _offset_value(offset)
    limit = clamp(limit, 1, SERVICE_LIMIT_MAX)
    page = matches[offset:offset + limit]
    return JSONResponse(
        {
            "name": name,
            "total": len(matches),
            "events": [_event_view(event) for event in page],
            "has_more": offset + limit < len(matches),
        },
        headers=cache_headers(300),
    )


@router.get("/investigations")
def investigations(offset: int = 0, limit: int = 20):
    """Return investigation groups, paginated and bounded to leader summaries."""
    _, groups = grouped_archive()
    offset = _offset_value(offset)
    limit = clamp(limit, 1, INVESTIGATION_LIMIT_MAX)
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
        headers=cache_headers(300),
    )


@router.get("/investigations/group/{group_id}")
def investigation_group(group_id: str, offset: int = 0, limit: int = 50):
    """Return one page of a group's full reports, newest-first."""
    _, groups = grouped_archive()
    for group in groups:
        if _group_leader_id(group) == group_id:
            offset = _offset_value(offset)
            limit = clamp(limit, 1, GROUP_LIMIT_MAX)
            reports = group["reports"]
            page = reports[offset:offset + limit]
            return JSONResponse(
                {
                    "group_id": group_id,
                    "count": group["count"],
                    "reports": page,
                    "has_more": offset + limit < len(reports),
                },
                headers=cache_headers(300),
            )
    raise HTTPException(status_code=404, detail="investigation group not found")


@router.get("/investigations/{report_id}")
def investigation_detail(report_id: str):
    """Return one archived investigation report from the cached grouped archive."""
    reports, _ = grouped_archive()
    for report in reports:
        if text(report.get("id")) == report_id:
            return JSONResponse({"report": report}, headers=cache_headers(300))
    raise HTTPException(status_code=404, detail="investigation not found")
