"""Hourly worker: checks image digests + homelab software updates; generates wire report."""

import asyncio
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional

import httpx
from ssh_transport import ssh_run

from config import (
    ADGUARD_PASSWORD, ADGUARD_URLS, ADGUARD_USERNAME, BESZEL_SSH_HOST, HERMES_SSH_HOST,
    CONTAINER_STATE_FILE, HOMEASSISTANT_TOKEN, HOMEASSISTANT_URL,
    HOMELAB_INTEL_FILE,
    PVE_SSH_HOST, REMOTE_HOSTS, SPARK_SSH_HOST,
    SPARK2_SSH_HOST,
    SSH_KEY, TRUENAS_SSH_HOST, UPDATE_INTERVAL, UPDATES_FILE,
)
from config import APP_SETTINGS
from runtime import run_loop, configure_logging
from storage import load_json, save_json

from containers import (
    remote_digest, parse_image_ref, latest_semver_tag, _semver_sort_key,
    _semver_tag_pattern,
    get_containers_local, get_containers_tcp, get_containers_ssh, get_containers_pct,
)
from llm import llm_update_analyses, generate_homelab_intel
from lib import fetch_github_release_notes
import update_intel

configure_logging("updates")
log = logging.getLogger("updates")

_digest_cache: dict = {}
_source_cache: dict = {}
_version_cache: dict = {}
ANALYSIS_BATCH_SIZE = 8

# Detects semver-pinned image tags so we can check :latest for update availability.
# Matches: v3.7.1, 3.7.1, 4.39.20, 2026.5.2, 8.8.0-alpine, etc.
# Does NOT match: latest, master, develop, alpine, main — those use the tag as-is.
_SEMVER_TAG_RE = re.compile(r"^v?\d+\.\d+")


def _latest_ref(image_ref: str) -> Optional[str]:
    """For a semver-pinned image, return the :latest ref to check for updates.
    Returns None for rolling tags (:latest, :master, etc.) so the caller uses image_ref as-is."""
    if ":" not in image_ref.split("/")[-1]:
        return None
    name, tag = image_ref.rsplit(":", 1)
    return f"{name}:latest" if _SEMVER_TAG_RE.match(tag) else None


# Known GitHub repos for common apps (used to fetch changelogs for non-Docker updates)
_GITHUB_URLS: dict[str, Optional[str]] = {
    "adguard-home":   "https://github.com/AdguardTeam/AdGuardHome",
    "sonarr":         "https://github.com/Sonarr/Sonarr",
    "radarr":         "https://github.com/Radarr/Radarr",
    "lidarr":         "https://github.com/Lidarr/Lidarr",
    "prowlarr":       "https://github.com/Prowlarr/Prowlarr",
    "bazarr":         "https://github.com/morpheus65535/bazarr",
    "nextcloud":      "https://github.com/nextcloud/server",
    "vaultwarden":    "https://github.com/dani-garcia/vaultwarden",
    "home-assistant": "https://github.com/home-assistant/core",
    "homeassistant":  "https://github.com/home-assistant/core",
    "beszel":         "https://github.com/henrygd/beszel",
    "ollama":         "https://github.com/ollama/ollama",
    "vllm":           "https://github.com/vllm-project/vllm",
    "truenas":        None,
    # Traefik plugins (keyed by moduleName path)
    "madebymode/traefik-modsecurity-plugin":       "https://github.com/madebymode/traefik-modsecurity-plugin",
    "paxxs/traefik-get-real-ip":                   "https://github.com/Paxxs/traefik-get-real-ip",
    "solution-libre/traefik-plugin-robots-txt":    "https://github.com/solution-libre/traefik-plugin-robots-txt",
    "pascalminder/geoblock":                       "https://github.com/PascalMinder/geoblock",
    "tommoulard/fail2ban":                         "https://github.com/tomMoulard/fail2ban",
}


def _known_github_url(name: str) -> Optional[str]:
    return _GITHUB_URLS.get(name.lower())


async def _cached_digest(image_ref: str, sem: asyncio.Semaphore):
    if image_ref in _digest_cache:
        return _digest_cache[image_ref], _source_cache.get(image_ref), _version_cache.get(image_ref)
    async with sem:
        if image_ref in _digest_cache:
            return _digest_cache[image_ref], _source_cache.get(image_ref), _version_cache.get(image_ref)
        digest, source, version = await remote_digest(image_ref)
    _digest_cache[image_ref] = digest
    _source_cache[image_ref] = source
    _version_cache[image_ref] = version
    return digest, source, version


async def _check_host(label: str, url: str, sem: asyncio.Semaphore) -> dict:
    loop = asyncio.get_running_loop()
    try:
        if url == "local":
            containers = await loop.run_in_executor(None, get_containers_local)
        elif url.startswith("ssh://"):
            containers = await get_containers_ssh(url)
        elif url.startswith("pct://"):
            pve_host, ctid = url[len("pct://"):].split("/", 1)
            containers = await get_containers_pct(pve_host, ctid)
        else:
            containers = await loop.run_in_executor(None, get_containers_tcp, url)
    except Exception as e:
        log.error("Failed to list containers for %s: %s", label, e)
        return {"status": "done", "ts": datetime.now(timezone.utc).isoformat(), "results": [
            {"container": "—", "image": str(e), "status": "check_failed"}
        ]}

    async def _check_one(c: dict) -> dict:
        def observed(result: dict) -> dict:
            result["_local_digests"] = sorted(str(item) for item in c.get("local_digests", []) if item)
            return result

        image_ref = c["image"]
        if _latest_ref(image_ref):
            # Semver-pinned tag (e.g. traefik:v3.7.1) — check whether a newer tag has
            # actually been published, instead of comparing against :latest's digest
            # (see latest_semver_tag docstring for why that's unreliable).
            name, current_tag = image_ref.rsplit(":", 1)
            new_tag = await latest_semver_tag(name, current_tag)
            digest, source, _ = await _cached_digest(image_ref, sem)
            if digest is None:
                status = "check_failed"
            else:
                status = "update_available" if new_tag else "current"
            r = {"container": c["name"], "image": image_ref, "status": status}
            if status == "update_available":
                r["new_version"] = new_tag
                if source:
                    r["_source"] = source
            return observed(r)

        digest, source, _ = await _cached_digest(image_ref, sem)
        if digest is None:
            return observed({"container": c["name"], "image": image_ref, "status": "check_failed"})
        if not c["local_digests"]:
            return observed({"container": c["name"], "image": image_ref, "status": "unknown"})
        status = "update_available" if digest not in c["local_digests"] else "current"
        r = {"container": c["name"], "image": image_ref, "status": status}
        if status == "update_available" and source:
            r["_source"] = source
        return observed(r)

    results = await asyncio.gather(*(_check_one(c) for c in containers), return_exceptions=True)
    results = sorted(
        [r for r in results if isinstance(r, dict)],
        key=lambda r: (r["status"] != "update_available", r["container"]),
    )
    log.info("Update check done for %s: %d containers", label, len(results))
    return {"status": "done", "ts": datetime.now(timezone.utc).isoformat(), "results": results}


async def check_proxmox_apt() -> dict:
    """Check Proxmox VE for available apt upgrades."""
    label = "Proxmox VE"
    ts = datetime.now(timezone.utc).isoformat()
    # grep -v returns exit code 1 when nothing passes the filter (all packages current).
    # Use || true so the pipeline always exits 0.
    ok, out = await ssh_run(
        PVE_SSH_HOST,
        "sudo -n apt-get update -qq 2>/dev/null; apt list --upgradable 2>/dev/null | grep -v 'Listing...' || true",
        timeout=90,
    )
    if not ok:
        return {"label": label, "status": "error", "ts": ts, "error": out, "updates": []}

    # apt list line: pve-manager/bullseye 7.4-3 amd64 [upgradable from: 7.4-1]
    pattern = re.compile(r'^(.+?)/.+?\s+(\S+)\s+\S+\s+\[upgradable from:\s+(\S+)\]')
    updates = []
    for line in out.splitlines():
        m = pattern.match(line.strip())
        if not m:
            continue
        updates.append({
            "package":         m.group(1),
            "new_version":     m.group(2),
            "current_version": m.group(3),
        })
    log.info("Proxmox: %d package updates available", len(updates))
    return {"label": label, "status": "done", "ts": ts, "updates": updates}


async def check_pve_lxc_status() -> dict:
    """Flag any Proxmox LXC configured to auto-start (onboot=1) that isn't running.

    Catches the class of failure where a host reboot (e.g. a kernel update) leaves a
    container's onboot start silently failed — Proxmox doesn't retry or alert on this.
    """
    label = "Proxmox LXCs"
    ts = datetime.now(timezone.utc).isoformat()
    if not PVE_SSH_HOST:
        return {"label": label, "status": "skipped", "ts": ts, "down": []}
    ok, out = await ssh_run(
        PVE_SSH_HOST,
        "for id in $(sudo -n pct list | tail -n +2 | awk '{print $1}'); do "
        "cfg=$(sudo -n pct config $id); "
        "onboot=$(grep -oP 'onboot: \\K\\d+' <<<\"$cfg\"); "
        "name=$(grep -oP 'hostname: \\K\\S+' <<<\"$cfg\"); "
        "status=$(sudo -n pct status $id | awk '{print $2}'); "
        "echo \"$id|$name|${onboot:-0}|$status\"; "
        "done",
        timeout=60,
    )
    if not ok:
        return {"label": label, "status": "error", "ts": ts, "error": out, "down": []}

    down = []
    for line in out.strip().splitlines():
        parts = line.strip().split("|")
        if len(parts) != 4:
            continue
        ctid, name, onboot, status = parts
        if onboot == "1" and status != "running":
            down.append({"ctid": ctid, "name": name, "status": status})
    log.info("Proxmox LXCs: %d onboot container(s) not running", len(down))
    return {"label": label, "status": "done", "ts": ts, "down": down}


async def check_adguard_update(url: str, label: str) -> dict:
    """Check an AdGuard Home instance for available updates.

    Gets current version from the local API, then compares against the latest
    GitHub release. Avoids the /control/update/check endpoint which fails because
    AdGuard itself is the resolver (can't reach static.adtidy.org).
    """
    ts = datetime.now(timezone.utc).isoformat()
    try:
        auth = None
        if ADGUARD_USERNAME and ADGUARD_PASSWORD:
            auth = httpx.BasicAuth(ADGUARD_USERNAME, ADGUARD_PASSWORD)
        async with httpx.AsyncClient(timeout=10) as client:
            status_r = await client.get(f"{url}/control/status", auth=auth)
            status_r.raise_for_status()
            current_version = status_r.json().get("version", "?")
    except Exception as e:
        log.warning("AdGuard status check failed for %s: %s", label, e)
        return {"label": label, "status": "error", "ts": ts, "error": str(e)[:100], "updates": []}

    # Fetch latest release from GitHub (bypasses the DNS chicken-and-egg problem)
    release = await fetch_github_release_notes("https://github.com/AdguardTeam/AdGuardHome")
    latest_tag = release[0] if release else None
    new_version = latest_tag or current_version

    updates = []
    if new_version and new_version.lstrip("v") != current_version.lstrip("v"):
        updates.append({
            "app":             "adguard-home",
            "current_version": current_version,
            "new_version":     new_version,
        })
    return {
        "label":           label,
        "status":          "done",
        "ts":              ts,
        "current_version": current_version,
        "updates":         updates,
    }


async def check_truenas_apps() -> dict:
    """Check TrueNAS catalog apps for available upgrades via midclt."""
    label = "TrueNAS Apps"
    ts = datetime.now(timezone.utc).isoformat()

    cmd = """midclt call app.query '[["upgrade_available","=",true]]' 2>/dev/null"""
    ok, out = await ssh_run(TRUENAS_SSH_HOST, cmd, timeout=60)
    if not ok:
        ok, out = await ssh_run(TRUENAS_SSH_HOST, "sudo " + cmd, timeout=60)
    if not ok:
        return {"label": label, "status": "error", "ts": ts, "error": out[:100], "updates": []}

    try:
        apps = json.loads(out)
    except Exception as e:
        log.warning("TrueNAS: failed to parse midclt output: %s", e)
        return {"label": label, "status": "error", "ts": ts,
                "error": f"parse error: {e}", "updates": []}

    updates = [
        {
            "app":             a.get("name", "?"),
            "current_version": a.get("human_version", "?"),
            "new_version":     a.get("human_latest_version", "?"),
        }
        for a in apps
    ]
    log.info("TrueNAS: %d app updates available", len(updates))
    return {"label": label, "status": "done", "ts": ts, "updates": updates}


async def check_homeassistant_update() -> dict:
    """Check Home Assistant version via its REST API against latest GitHub release."""
    label = "Home Assistant"
    ts = datetime.now(timezone.utc).isoformat()
    if not HOMEASSISTANT_TOKEN:
        return {"label": label, "status": "error", "ts": ts,
                "error": "HOMEASSISTANT_TOKEN not set", "updates": []}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{HOMEASSISTANT_URL}/api/config",
                headers={"Authorization": f"Bearer {HOMEASSISTANT_TOKEN}",
                         "Content-Type": "application/json"},
            )
            r.raise_for_status()
            current_version = r.json().get("version", "")
    except Exception as e:
        log.warning("Home Assistant version check failed: %s", e)
        return {"label": label, "status": "error", "ts": ts, "error": str(e)[:100], "updates": []}

    release = await fetch_github_release_notes("https://github.com/home-assistant/core")
    latest_tag = release[0] if release else None
    new_version = (latest_tag or "").lstrip("v")

    updates = []
    if new_version and new_version != current_version.lstrip("v"):
        updates.append({
            "app":             "home-assistant",
            "current_version": current_version,
            "new_version":     new_version,
        })
    log.info("Home Assistant: current=%s latest=%s updates=%d",
             current_version, new_version, len(updates))
    return {"label": label, "status": "done", "ts": ts,
            "current_version": current_version, "updates": updates}


async def check_truenas_update() -> dict:
    """Check TrueNAS Scale OS itself for a pending system update via midclt."""
    label = "TrueNAS Scale"
    ts = datetime.now(timezone.utc).isoformat()

    ok, ver_out = await ssh_run(TRUENAS_SSH_HOST, "midclt call system.version 2>/dev/null", timeout=30)
    current_version = ver_out.strip() if ok else "?"

    ok, out = await ssh_run(TRUENAS_SSH_HOST, "midclt call update.available_versions 2>/dev/null", timeout=60)
    if not ok or not out.strip():
        return {"label": label, "status": "error", "ts": ts,
                "error": out[:100] if not ok else "empty response", "updates": []}
    try:
        versions = json.loads(out)
    except Exception as e:
        return {"label": label, "status": "error", "ts": ts,
                "error": f"parse error: {e}", "updates": []}

    updates = []
    for entry in versions:
        new_version = entry.get("version", {}).get("version", "")
        if new_version:
            updates.append({
                "app":             "truenas",
                "current_version": current_version,
                "new_version":     new_version,
            })
    log.info("TrueNAS system: current=%s available_updates=%d", current_version, len(updates))
    return {"label": label, "status": "done", "ts": ts, "updates": updates}


async def check_beszel_update() -> dict:
    """Check Beszel hub version via container image label against latest GitHub release."""
    label = "Beszel"
    ts = datetime.now(timezone.utc).isoformat()
    ok, out = await ssh_run(
        BESZEL_SSH_HOST,
        "docker inspect beszel --format '{{index .Config.Labels \"org.opencontainers.image.version\"}}' 2>/dev/null",
        timeout=15,
    )
    if not ok or not out.strip():
        return {"label": label, "status": "error", "ts": ts,
                "error": "could not read Beszel version label", "updates": []}
    current_version = out.strip()

    release = await fetch_github_release_notes("https://github.com/henrygd/beszel")
    latest_tag = release[0] if release else None
    new_version = (latest_tag or "").lstrip("v")

    updates = []
    if new_version and new_version != current_version.lstrip("v"):
        updates.append({
            "app":             "beszel",
            "current_version": current_version,
            "new_version":     new_version,
        })
    log.info("Beszel: current=%s latest=%s updates=%d", current_version, new_version, len(updates))
    return {"label": label, "status": "done", "ts": ts,
            "current_version": current_version, "updates": updates}


# The spark head node serves :8000 from exactly one inference engine at a time:
# TensorFold TP2 (live since 2026-10-22) or the sparkrun-orchestrated vLLM
# rollback path. One SSH probe answers liveness (the endpoint's /v1/models),
# engine identity (systemd units, containers, and the served models' owned_by),
# versions (engine binary, git head, kit tag, sparkrun, vLLM build), and the
# upstream heads used by the update checks. It ends with `true` so the probe's
# exit status reflects the SSH transport, not the last optional command.
_INFERENCE_PROBE_COMMAND = r"""
echo "==UNIT_TF"; s=$(systemctl is-active dsv41-mia 2>/dev/null); [ "$s" = active ] || s=$(systemctl is-active tensorfold-tp2 2>/dev/null); echo "$s"
echo "==UNIT_VLLM"; systemctl is-active sparkrun-deepseek 2>/dev/null || true
echo "==UNIT_VLLM_USER"; systemctl --user is-active vllm 2>/dev/null || true
echo "==CTR_TF"; docker ps --format '{{.Names}}' 2>/dev/null | grep -xE 'dsv41-1017-exl3-tf|tp2-lane' || true
echo "==CTR_VLLM"; docker ps --format '{{.Names}}' 2>/dev/null | grep -E '^node_[0-9]+' || true
echo "==MODELS"; curl -s -m 8 http://127.0.0.1:8000/v1/models 2>/dev/null || true; echo
# Live since 2026-12-15: Mia's recipe checkout (dsv41-mia unit's WorkingDirectory, ~/mia1214). It pins the engine
# (ashhart/TensorFold @ TF_REF + its patches), so the recipe repo's main is the one thing to track.
R=$(systemctl show -p WorkingDirectory --value dsv41-mia 2>/dev/null); R=${R:-$HOME/mia1214}
echo "==TF_VER"; bash -c 'cd "$1" && . scripts/config.sh >/dev/null 2>&1 && echo "TensorFold ${TF_REF:0:8}"' _ "$R" 2>/dev/null || true
echo "==TF_HEAD"; git -C "$R" rev-parse --short=8 HEAD 2>/dev/null || true
echo "==KIT_TAG"
echo "==VLLM_BUILD"; node=$(docker ps -q -f name=node_0 2>/dev/null | head -1); [ -n "$node" ] && docker exec "$node" /opt/env/bin/python -c 'import vllm; print(vllm.__version__)' 2>/dev/null || true
echo "==SPARKRUN"; "$HOME/.local/bin/sparkrun" --version 2>/dev/null | head -1 || true
echo "==TF_UPSTREAM"; upstream=$(git ls-remote https://github.com/MiaAI-Lab/DeepSeek-V4.1-Flash-1214-2x-DGX-Sparks refs/heads/main 2>/dev/null | cut -f1); echo "$upstream"
echo "==TF_UPSTREAM_LOCAL"; if [ -n "$upstream" ] && git -C "$R" merge-base --is-ancestor "$upstream" HEAD 2>/dev/null; then echo yes; fi
echo "==KIT_TAGS"
echo "==END"
true
"""

_INFERENCE_LABELS = {"tensorfold": "TensorFold TP2", "vllm": "vLLM"}
_ACTIVE_UNIT_STATES = {"active", "activating", "reloading"}
_TENSORFOLD_BRANCH = "main"  # MiaAI-Lab/DeepSeek-V4.1-Flash-1214-2x-DGX-Sparks


_PROBE_SECTION_RE = re.compile(r"==([A-Z][A-Z0-9_]*)")


def _probe_sections(output: str) -> dict[str, str]:
    """Split ``==KEY``-delimited probe output into ``{KEY: text}``.

    Markers are matched even when glued to the previous value: ``curl`` and
    ``git`` may omit a trailing newline, so ``==TF_VER`` can follow the JSON
    model list on the same line.
    """
    sections: dict[str, str] = {}
    current: Optional[str] = None
    position = 0
    for match in _PROBE_SECTION_RE.finditer(output):
        if current is not None:
            sections[current] = output[position:match.start()].strip()
        current = match.group(1)
        position = match.end()
    if current is not None:
        sections[current] = output[position:].strip()
    return sections


def _model_entries(raw: str) -> list[dict]:
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return []
    entries = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def _detect_inference_engine(probe: dict[str, str]) -> dict:
    """Resolve which engine is live on the spark head node.

    The serving endpoint is authoritative: ``/v1/models`` answers as soon as the
    engine accepts requests, and each engine names itself in ``owned_by``
    ("tensorfold" for TensorFold, "vllm" for vLLM). Systemd units and containers
    are the fallback for an engine that is starting or wedged before it answers.
    """
    models = _model_entries(probe.get("MODELS", ""))
    owners = {str(entry.get("owned_by", "")).lower() for entry in models}
    tensorfold_present = (
        probe.get("UNIT_TF", "").strip() in _ACTIVE_UNIT_STATES
        or bool(probe.get("CTR_TF", "").strip())
    )
    vllm_present = (
        any(probe.get(name, "").strip() in _ACTIVE_UNIT_STATES
            for name in ("UNIT_VLLM", "UNIT_VLLM_USER"))
        or bool(probe.get("CTR_VLLM", "").strip())
    )

    if any("tensorfold" in owner for owner in owners):
        engine = "tensorfold"
    elif any("vllm" in owner for owner in owners):
        engine = "vllm"
    elif tensorfold_present:
        engine = "tensorfold"
    elif vllm_present:
        engine = "vllm"
    else:
        engine = ""
    return {"engine": engine, "serving": bool(models)}


def _tensorfold_current_version(probe: dict[str, str]) -> str:
    parts = [probe.get("TF_VER", "").strip(), probe.get("TF_HEAD", "").strip()]
    kit = probe.get("KIT_TAG", "").strip()
    if kit:
        parts.append(f"kit {kit}")
    if parts[1]:
        parts[1] = f"engine {parts[1]}"
    return ", ".join(part for part in parts if part)


def _tensorfold_update_entries(probe: dict[str, str]) -> list[dict]:
    """Compare the live Mia recipe checkout (and, on the old kit lanes, the kit tag) with upstream.

    The lane builds the engine from a branch carrying local patches, so the
    local head need not exist upstream. A remote head is an update only when it
    differs from the local head and is not already contained in local history
    (``==TF_UPSTREAM_LOCAL`` = yes means the remote commit is an ancestor).
    """
    entries: list[dict] = []
    head = probe.get("TF_HEAD", "").strip()
    upstream = probe.get("TF_UPSTREAM", "").strip()
    contained = probe.get("TF_UPSTREAM_LOCAL", "").strip() == "yes"
    if head and upstream and not upstream.lower().startswith(head.lower()) and not contained:
        entries.append({
            "app":             "Mia 1214 recipe",
            # The recipe pins the engine (TF_REF), so show the pin too: an engine bump arrives as a recipe commit.
            "current_version": ", ".join(p for p in (f"recipe {head}", probe.get("TF_VER", "").strip()) if p),
            "new_version":     upstream[:8],
            "changelog_analysis": (
                f"Mia's 1214 recipe {_TENSORFOLD_BRANCH} moved to {upstream[:8]}. Review on spark1 with "
                f"`git -C ~/mia1214 fetch && git -C ~/mia1214 log --oneline {head}..origin/{_TENSORFOLD_BRANCH}` "
                f"(and CHANGELOG.md) before pulling; see tensorfold-tp2/mia1214/README.md."
            ),
        })

    kit = probe.get("KIT_TAG", "").strip()
    tags = [tag.strip() for tag in probe.get("KIT_TAGS", "").splitlines() if tag.strip()]
    if kit and tags:
        pattern = _semver_tag_pattern(kit)
        candidates = [tag for tag in tags if pattern and pattern.match(tag)]
        if candidates:
            latest = max(candidates, key=_semver_sort_key)
            if _semver_sort_key(latest) > _semver_sort_key(kit):
                entries.append({
                    "app":             "TensorFold kit",
                    "current_version": kit,
                    "new_version":     latest,
                    "changelog_analysis": (
                        f"Kit release {latest} is newer than {kit}. Read its README/RUNNING.md, then "
                        "follow tensorfold-tp2/v073/README.md's upgrade steps (new kit, maybe weights)."
                    ),
                })
    return entries


def _sparkrun_version(raw: str) -> str:
    match = re.search(r"\d+\.\d+\.\d+", raw or "")
    return match.group(0) if match else ""


async def _pypi_version(package: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"https://pypi.org/pypi/{package}/json")
            response.raise_for_status()
            return (response.json().get("info", {}).get("version") or "").strip()
    except Exception as error:  # noqa: BLE001
        log.warning("inference: PyPI %s lookup failed: %s", package, error)
        return ""


async def _vllm_current_version_and_updates(probe: dict[str, str]) -> tuple[str, list[dict]]:
    """vLLM rollback path: its container image is a digest-pinned fork with no
    upstream "latest", so the meaningful currency signal is the sparkrun CLI."""
    sparkrun_version = _sparkrun_version(probe.get("SPARKRUN", ""))
    vllm_build = probe.get("VLLM_BUILD", "").strip()
    current_version = sparkrun_version
    if vllm_build:
        current_version = f"{current_version} vLLM {vllm_build} in container".strip()
    if not sparkrun_version:
        log.warning("inference: vLLM is serving but its sparkrun version could not be read")
        return current_version, []

    latest = await _pypi_version("sparkrun")
    updates = []
    if latest and latest != sparkrun_version:
        updates.append({
            "app":             "sparkrun",
            "current_version": sparkrun_version,
            "new_version":     latest,
        })
    return current_version, updates


async def check_inference_update() -> dict:
    """Detect and version-check the engine serving spark's inference endpoint.

    Replaces the vLLM-only check: liveness is the endpoint's ``/v1/models``
    answer, not a container name. A down report requires neither engine to be
    running; an engine that runs without answering is reported against that
    engine, never against the idle one.
    """
    ts = datetime.now(timezone.utc).isoformat()
    label = "Inference"
    if not SPARK_SSH_HOST:
        return {"label": label, "status": "skipped", "ts": ts, "updates": []}

    ok, output = await ssh_run(SPARK_SSH_HOST, _INFERENCE_PROBE_COMMAND, timeout=40)
    if not ok:
        return {"label": label, "status": "error", "ts": ts, "outage": False,
                "error": "could not run the inference probe on spark", "updates": []}
    probe = _probe_sections(output)
    if not probe:
        return {"label": label, "status": "error", "ts": ts, "outage": False,
                "error": "empty inference probe response from spark", "updates": []}

    detection = _detect_inference_engine(probe)
    engine = detection["engine"]
    if engine:
        label = _INFERENCE_LABELS[engine]

    if not detection["serving"]:
        if engine:
            details = []
            unit = probe.get("UNIT_TF" if engine == "tensorfold" else "UNIT_VLLM", "").strip()
            if not unit and engine == "vllm":
                unit = probe.get("UNIT_VLLM_USER", "").strip()
            if unit:
                details.append(f"unit {unit}")
            container = probe.get("CTR_TF" if engine == "tensorfold" else "CTR_VLLM", "").strip()
            if container:
                details.append(f"container {container.splitlines()[0]}")
            suffix = f" ({', '.join(details)})" if details else ""
            error = f"{label} is running but its API endpoint is not answering{suffix}"
        else:
            error = "neither TensorFold nor vLLM is running on spark"
        return {"label": label, "status": "error", "ts": ts, "engine": engine,
                "outage": True, "error": error, "updates": []}

    if engine == "tensorfold":
        current_version = _tensorfold_current_version(probe)
        updates = _tensorfold_update_entries(probe)
    elif engine == "vllm":
        current_version, updates = await _vllm_current_version_and_updates(probe)
    else:
        current_version, updates = "", []

    log.info("Inference: engine=%s current=%s updates=%d",
             engine or "unknown", current_version or "?", len(updates))
    return {"label": label, "status": "done", "ts": ts, "engine": engine,
            "current_version": current_version, "updates": updates}


async def check_spark_apt(host: str, label: str) -> dict:
    """Check DGX Spark for available apt upgrades (NVIDIA drivers, CUDA, system packages)."""
    ts = datetime.now(timezone.utc).isoformat()
    if not host:
        return {"label": label, "status": "skipped", "ts": ts, "updates": []}
    ok, out = await ssh_run(
        host,
        "apt-get update -qq 2>/dev/null; apt list --upgradable 2>/dev/null | grep -v 'Listing...' || true",
        timeout=120,
    )
    if not ok:
        return {"label": label, "status": "error", "ts": ts, "error": out, "updates": []}
    updates = []
    for line in out.splitlines():
        m = re.match(r'^([\w.+\-]+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from: (\S+)\]', line)
        if m:
            updates.append({
                "package": m.group(1),
                "current_version": m.group(3),
                "new_version": m.group(2),
            })
    log.info("%s apt: %d upgradable packages", label, len(updates))
    return {"label": label, "status": "done", "ts": ts, "updates": updates}


_TRAEFIK_YML_PATH = "/traefik/traefik.yml"


async def check_traefik_plugins() -> dict:
    """Check Traefik plugin versions against latest GitHub releases.

    Reads active plugin definitions from the mounted traefik.yml so the check
    stays in sync automatically when plugin versions are bumped there.
    """
    label = "Traefik Plugins"
    ts = datetime.now(timezone.utc).isoformat()

    raw_plugins: dict = {}
    try:
        with open(_TRAEFIK_YML_PATH) as f:
            text = f.read()
        in_plugins = False
        cur_name: Optional[str] = None
        cur: dict = {}
        for line in text.splitlines():
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            if re.match(r"^\s*plugins\s*:", line):
                in_plugins = True
                continue
            if not in_plugins:
                continue
            if re.match(r"^\S", line):
                break
            m = re.match(r"^    ([\w][\w-]*):\s*$", line)
            if m:
                if cur_name and cur:
                    raw_plugins[cur_name] = cur
                cur_name = m.group(1)
                cur = {}
                continue
            m2 = re.match(r"^\s+moduleName:\s*[\"']?(.+?)[\"']?\s*$", line)
            if m2 and cur_name is not None:
                cur["moduleName"] = m2.group(1).strip()
                continue
            m3 = re.match(r"^\s+version:\s*[\"']?(.+?)[\"']?\s*$", line)
            if m3 and cur_name is not None:
                cur["version"] = m3.group(1).strip()
        if cur_name and cur:
            raw_plugins[cur_name] = cur
    except Exception as e:
        return {"label": label, "status": "error", "ts": ts,
                "error": f"could not read {_TRAEFIK_YML_PATH}: {e}", "updates": []}

    updates = []
    for plugin_name, meta in raw_plugins.items():
        module = meta.get("moduleName", "")
        current = meta.get("version", "")
        if not module or not current:
            continue
        # Build lookup key: lowercase the org/repo portion of the module path
        # e.g. "github.com/PascalMinder/geoblock" → "pascalminder/geoblock"
        key = "/".join(module.split("/")[-2:]).lower()
        github_url = _GITHUB_URLS.get(key)
        if not github_url:
            log.debug("No GitHub URL for traefik plugin %s (%s)", plugin_name, module)
            continue
        release = await fetch_github_release_notes(github_url)
        latest_tag = release[0] if release else None
        latest = (latest_tag or "").lstrip("v")
        if not latest:
            continue
        if latest != current.lstrip("v"):
            u = {
                "app":             plugin_name,
                "module":          module,
                "current_version": current,
                "new_version":     latest_tag or latest,
            }
            # Stash for changelog LLM lookup
            u["_github_url"] = github_url
            updates.append(u)

    log.info("Traefik plugins: %d updates available out of %d checked",
             len(updates), len(raw_plugins))
    return {"label": label, "status": "done", "ts": ts, "updates": updates}


async def run_homelab_checks() -> dict:
    """Run all non-Docker homelab update checks concurrently."""
    adguard_coros = [check_adguard_update(url, label) for url, label in ADGUARD_URLS]
    all_results = await asyncio.gather(
        check_proxmox_apt(),
        check_pve_lxc_status(),
        *adguard_coros,
        check_truenas_apps(),
        check_homeassistant_update(),
        check_truenas_update(),
        check_beszel_update(),
        check_inference_update(),
        check_spark_apt(SPARK_SSH_HOST, "DGX Spark"),
        check_spark_apt(SPARK2_SSH_HOST, "DGX Spark 2"),
        check_traefik_plugins(),
        return_exceptions=True,
    )
    def _key(label: str) -> str:
        return re.sub(r'\W+', '_', label.lower()).strip('_')

    keys = (
        ["proxmox", "proxmox_lxc"]
        + [_key(label) for _, label in ADGUARD_URLS]
        + ["truenas", "home_assistant", "truenas_system", "beszel",
           "inference", "dgx_spark", "dgx_spark_2", "traefik_plugins"]
    )
    sources: dict = {}
    for key, result in zip(keys, all_results):
        if isinstance(result, dict):
            sources[key] = result
        else:
            log.error("homelab check %s raised: %s", key, result)
            sources[key] = {
                "label": key,
                "status": "error",
                "ts": datetime.now(timezone.utc).isoformat(),
                "error": str(result)[:100] or type(result).__name__,
                "updates": [],
            }
    return sources


def _apt_hosts() -> dict[str, str]:
    return {
        "proxmox": PVE_SSH_HOST,
        "dgx_spark": SPARK_SSH_HOST,
        "dgx_spark_2": SPARK2_SSH_HOST,
    }


async def enrich_update_intelligence(hosts: dict, sources: dict) -> None:
    """Attach changelog analyses and breaking flags to pending update rows.

    Collects changelog/release-note evidence per unique update (apt changelogs on
    Proxmox/Spark hosts, GitHub releases for apps/plugins, official-image fallback
    notes for images without OCI labels), groups rows sharing evidence, reuses the
    persistent analysis cache, and batches uncached LLM analyses.
    """
    groups: dict[str, dict] = {}

    def group_for(key: str, *, kind: str, name: str, current_version: str,
                  new_version: str, notes: str) -> dict:
        group = groups.get(key)
        if group is None:
            group = {
                "kind": kind,
                "name": name,
                "current_version": current_version,
                "new_version": new_version,
                "notes": notes,
                "applies_to": [],
                "descriptions": [],
                "packages": [],
                "rows": [],
            }
            groups[key] = group
        return group

    def docker_current_tag(image_ref: str) -> str:
        if ":" not in image_ref:
            return "latest"
        tag = image_ref.rsplit(":", 1)[1]
        return tag if tag and "/" not in tag else "latest"

    for label, host in hosts.items():
        for row in host.get("results", []):
            if row.get("status") != "update_available":
                continue
            source = row.pop("_source", None)
            if row.get("changelog_analysis"):
                continue
            image = row.get("image", "")
            kind = "docker" if row.get("new_version") else "docker_rebuild"
            current_version = docker_current_tag(image)
            notes = ""
            if source:
                release = await fetch_github_release_notes(source)
                if release:
                    tag, release_notes = release
                    # A monorepo's releases/latest can be an unrelated component — e.g.
                    # instantlinux/docker-tools ships nut-upsd but its latest release is a
                    # Helm chart tag ("chart-wordpress-0.1.2"). Only trust the tag as a
                    # version when it looks like one; otherwise keep whatever the registry
                    # check gave us and skip the changelog (the notes are for the wrong thing).
                    if _SEMVER_TAG_RE.match(tag or ""):
                        if not row.get("new_version"):
                            row["new_version"] = tag
                        notes = release_notes
            if not notes:
                notes = await update_intel.image_release_notes(
                    row.get("image", ""), row.get("new_version", ""))
            if not notes:
                continue
            new_version = row.get("new_version", "")
            key = update_intel.analysis_key(
                kind, image, current_version, new_version, notes)
            group = group_for(key, kind=kind, name=image, current_version=current_version,
                              new_version=new_version, notes=notes)
            applies = f"{label}/{row.get('container', '')}"
            if applies not in group["applies_to"]:
                group["applies_to"].append(applies)
            group["rows"].append(row)

    apt_hosts = _apt_hosts()
    apt_url_maps: dict[str, dict[str, str]] = {}
    apt_desc_maps: dict[str, dict[str, str]] = {}
    all_urls: set[str] = set()
    for key, host in apt_hosts.items():
        source = sources.get(key)
        if not isinstance(source, dict) or not host:
            continue
        updates = source.get("updates", [])
        if not isinstance(updates, list):
            continue
        packages = [
            row.get("package", "")
            for row in updates
            if isinstance(row, dict) and row.get("package") and not row.get("changelog_analysis")
        ]
        if not packages:
            continue
        package_info = await update_intel.apt_package_info(host, packages)
        versions = {
            row.get("package", ""): row.get("new_version", "")
            for row in updates
            if isinstance(row, dict) and row.get("package")
        }
        url_map = await update_intel.apt_changelog_urls(host, packages, package_info, versions)
        apt_url_maps[key] = url_map
        apt_desc_maps[key] = {
            package: (metadata.get("description") or "")
            for package, metadata in package_info.items()
            if isinstance(metadata, dict)
        }
        all_urls.update(url_map.values())

    url_list = sorted(all_urls)
    fetched = await asyncio.gather(
        *(update_intel.fetch_text(url) for url in url_list), return_exceptions=True)
    url_texts: dict[str, str] = {}
    for url, text in zip(url_list, fetched):
        if isinstance(text, str) and text:
            url_texts[url] = text
        elif isinstance(text, BaseException):
            log.debug("Changelog fetch error for %s: %s", url, text)

    for key, host in apt_hosts.items():
        source = sources.get(key)
        if not isinstance(source, dict) or not host:
            continue
        updates = source.get("updates", [])
        if not isinstance(updates, list):
            continue
        url_map = apt_url_maps.get(key, {})
        desc_map = apt_desc_maps.get(key, {})
        label = str(source.get("label") or key)
        for row in updates:
            if not isinstance(row, dict) or row.get("changelog_analysis"):
                continue
            package = row.get("package", "")
            url = url_map.get(package, "")
            notes = update_intel.trim_debian_changelog(
                url_texts.get(url, ""), row.get("current_version", ""))
            if not notes:
                continue
            identifier = update_intel.apt_source_name(url) or package
            new_version = row.get("new_version", "")
            group_key = update_intel.analysis_key("apt", identifier, "", new_version, notes)
            group = group_for(group_key, kind="apt", name=identifier,
                              current_version=row.get("current_version", ""),
                              new_version=new_version, notes=notes)
            if label not in group["applies_to"]:
                group["applies_to"].append(label)
            package_line = f"{package} {row.get('current_version', '')} → {new_version}"
            if package_line not in group["packages"]:
                group["packages"].append(package_line)
            description = desc_map.get(package, "")
            if description and description not in group["descriptions"]:
                group["descriptions"].append(description)
            group["rows"].append(row)

    for key, source in sources.items():
        if key in apt_hosts or not isinstance(source, dict):
            continue
        updates = source.get("updates", [])
        if not isinstance(updates, list):
            continue
        label = str(source.get("label") or key)
        for row in updates:
            if not isinstance(row, dict):
                continue
            github_url = row.pop("_github_url", None)
            if row.get("changelog_analysis"):
                continue
            name = row.get("app") or row.get("package", "")
            github_url = github_url or _known_github_url(name)
            notes = ""
            if github_url:
                release = await fetch_github_release_notes(github_url)
                if release:
                    _, release_notes = release
                    notes = release_notes
            if not notes:
                continue
            current_version = row.get("current_version", "")
            new_version = row.get("new_version", "")
            group_key = update_intel.analysis_key("app", name, current_version, new_version, notes)
            group = group_for(group_key, kind="app", name=name,
                              current_version=current_version, new_version=new_version, notes=notes)
            if label not in group["applies_to"]:
                group["applies_to"].append(label)
            group["rows"].append(row)

    cache = update_intel.load_cache()
    new_cache: dict[str, dict] = {}
    pending: list[dict] = []
    for key, group in groups.items():
        cached = cache.get(key)
        if cached is not None:
            new_cache[key] = cached
            for row in group["rows"]:
                row["changelog_analysis"] = cached["changelog_analysis"]
                row["breaking"] = cached["breaking"]
            continue
        pending.append({
            "id": key,
            "kind": group["kind"],
            "name": group["name"],
            "current_version": group["current_version"],
            "new_version": group["new_version"],
            "applies_to": list(group["applies_to"]),
            "description": " | ".join(group["descriptions"])[:300],
            "packages": list(group["packages"]),
            "changelog": group["notes"],
            "rows": group["rows"],
        })

    cached_groups = len(groups) - len(pending)
    analysed = 0
    llm_fields = ("id", "kind", "name", "current_version", "new_version",
                  "applies_to", "description", "packages", "changelog")
    for start in range(0, len(pending), ANALYSIS_BATCH_SIZE):
        chunk = pending[start:start + ANALYSIS_BATCH_SIZE]
        results = await llm_update_analyses([
            {field: item[field] for field in llm_fields} for item in chunk
        ])
        if not isinstance(results, dict):
            results = {}
        for item in chunk:
            analysis = results.get(item["id"])
            if not isinstance(analysis, dict):
                for row in item["rows"]:
                    row["analysis_status"] = "analysis_failed"
                continue
            summary = analysis.get("changelog_analysis")
            breaking = analysis.get("breaking")
            if not isinstance(summary, str) or not summary.strip() or not isinstance(breaking, bool):
                for row in item["rows"]:
                    row["analysis_status"] = "analysis_failed"
                continue
            entry = {"changelog_analysis": summary.strip(), "breaking": breaking}
            new_cache[item["id"]] = entry
            analysed += 1
            for row in item["rows"]:
                row["changelog_analysis"] = entry["changelog_analysis"]
                row["breaking"] = entry["breaking"]

    update_intel.save_cache(new_cache)
    log.info("Update intelligence: %d group(s), %d cached, %d analysed, %d failed",
             len(groups), cached_groups, analysed, len(pending) - analysed)


async def run() -> None:
    global _digest_cache, _source_cache, _version_cache
    _digest_cache = {}
    _source_cache = {}
    _version_cache = {}

    now_ts = datetime.now(timezone.utc).isoformat()
    log.info("Starting update check (Docker + homelab)")
    sem = asyncio.Semaphore(5)
    host_specs = [("local", "local")] + list(REMOTE_HOSTS)
    if SPARK_SSH_HOST:
        host_specs.append(("spark", f"ssh://{SPARK_SSH_HOST}"))
    if SPARK2_SSH_HOST:
        host_specs.append(("spark2", f"ssh://{SPARK2_SSH_HOST}"))
    if HERMES_SSH_HOST:
        host_specs.append(("hermes", f"ssh://{HERMES_SSH_HOST}"))
    # nntmux LXC (CT 106) was decommissioned 2026-08-21. Keep the container,
    # but do not poll it for Docker image updates while it is offline.
    # if PVE_SSH_HOST:
    #     host_specs.append(("nntmux", f"pct://{PVE_SSH_HOST}/106"))

    # Docker image checks and homelab checks run concurrently
    docker_coros = [_check_host(label, url, sem) for label, url in host_specs]
    all_gathered = await asyncio.gather(*docker_coros, run_homelab_checks(),
                                        return_exceptions=True)

    docker_results = all_gathered[:-1]
    homelab_result = all_gathered[-1]

    hosts: dict = {}
    for (label, _), result in zip(host_specs, docker_results):
        if isinstance(result, dict):
            hosts[label] = result
        else:
            log.error("Host check %s raised: %s", label, result)

    sources: dict = homelab_result if isinstance(homelab_result, dict) else {}

    # A remote registry change only means an update is available. Compare the
    # locally running image identity with the prior scan to record actual image
    # transitions separately, then remove the internal digest observations.
    from correlations import append_events, record_container_transitions

    transition_events = record_container_transitions(hosts, CONTAINER_STATE_FILE, now_ts)
    if transition_events:
        try:
            append_events(transition_events)
            log.info("Recorded %d container image transition(s)", len(transition_events))
        except sqlite3.Error as error:
            log.error("Event ledger append failed; %d container image transition(s) not recorded: %s",
                      len(transition_events), error)

    await enrich_update_intelligence(hosts, sources)

    # Deterministic, code-generated outage list — not LLM-dependent, so a down
    # service is never at the mercy of the article writer's discretion.
    alerts: list[dict] = []
    for label, host in hosts.items():
        for r in host.get("results", []):
            if r["status"] == "check_failed" and r["container"] == "—":
                alerts.append({"label": label, "detail": r["image"]})
    for key, src in sources.items():
        if src.get("status") == "error":
            alerts.append({"label": src.get("label", key), "detail": src.get("error", "check failed")})
        for d in src.get("down", []):
            alerts.append({
                "label": f"{src.get('label', key)}: {d['name']}",
                "detail": f"CT{d['ctid']} {d['status']} (expected running)",
            })
    if alerts:
        log.warning("Outage alerts: %d", len(alerts))

    # Save Docker-only results (for sidebar updates_card on /current)
    save_json(UPDATES_FILE, {"checked_at": now_ts, "hosts": hosts, "alerts": alerts})

    # Generate LLM articles covering all updates
    articles = await generate_homelab_intel(hosts, sources)

    # Save homelab intel for wire page
    save_json(HOMELAB_INTEL_FILE, {
        "checked_at": now_ts,
        "sources":    sources,
        "articles":   articles or [],
    })
    log.info("Update check complete (%d docker hosts, %d homelab sources)",
             len(hosts), len(sources))


async def main() -> None:
    if not APP_SETTINGS.features.updates:
        log.info("Update reporting disabled by configuration")
        await asyncio.Event().wait()
        return
    await run_loop(run, UPDATE_INTERVAL, log)


if __name__ == "__main__":
    asyncio.run(main())
