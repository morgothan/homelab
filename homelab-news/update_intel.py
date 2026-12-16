"""Changelog evidence collection and per-update intelligence cache."""

import hashlib
import html
import logging
import re
import shlex
from typing import Optional

import httpx

from config import UPDATE_ANALYSIS_CACHE_FILE
from ssh_transport import ssh_run
from storage import load_json, save_json

log = logging.getLogger(__name__)

CACHE_VERSION = 2
CHANGELOG_TEXT_MAX_CHARS = 4000
POSTGRES_HTML_MAX_CHARS = 300000
POSTGRES_NOTES_MAX_CHARS = 4000
APT_SSH_TIMEOUT = 60
HTTP_TIMEOUT = 15.0

_DEBIAN_CHANGELOG_HEADER_RE = re.compile(r"^(\S+) \(([^)]+)\)", re.MULTILINE)

_APT_INFO_AWK = (
    r'''awk '/^Package:/{pkg=$2; source=$2; desc=""} /^Source:/{source=$2} '''
    r'''/^Description(-en)?:/ && desc=="" {line=$0; sub(/^Description(-en)?:[ ]*/, "", line); desc=line} '''
    r'''/^$/ {if (pkg!="") {print pkg "\t" source "\t" desc}; pkg=""; source=""; desc=""} '''
    r'''END {if (pkg!="") {print pkg "\t" source "\t" desc}}' '''
)


def parse_apt_changelog_uris(output: str) -> dict[str, str]:
    """Map binary package names to changelog URLs from ``apt-get --print-uris`` output."""
    urls: dict[str, str] = {}
    for line in (output or "").splitlines():
        match = re.match(r"^\s*'([^']+)'\s+(\S+)\.changelog\s*$", line)
        if match:
            urls[match.group(2)] = match.group(1)
    return urls


def parse_apt_package_info(output: str) -> dict[str, dict]:
    """Parse ``package<TAB>source<TAB>description`` lines from the apt metadata probe."""
    info: dict[str, dict] = {}
    for line in (output or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        package = parts[0].strip()
        if not package:
            continue
        source = parts[1].strip() or package
        description = "\t".join(parts[2:]).strip()
        info[package] = {"source": source, "description": description[:300]}
    return info


def apt_source_name(url: str) -> str:
    """Best-effort source-package name from an apt changelog URL."""
    path = (url or "").split("?", 1)[0].rstrip("/")
    parts = [part for part in path.split("/") if part]
    if not parts:
        return ""
    candidate = parts[-2] if parts[-1] == "changelog" and len(parts) >= 2 else parts[-1]
    if not candidate:
        return ""
    return candidate.split("_", 1)[0] if "_" in candidate else candidate


def trim_debian_changelog(text: str, current_version: str) -> str:
    """Trim a Debian changelog to entries newer than ``current_version``.

    Returns the text up to the first matching version header (exclusive),
    stripping trailing whitespace. When the current version is empty or no
    matching header is found, returns the text unchanged.
    """
    current = (current_version or "").strip()
    if not current or not text:
        return text
    for match in _DEBIAN_CHANGELOG_HEADER_RE.finditer(text):
        if match.group(2).strip() == current:
            return text[:match.start()].rstrip()
    return text


def _quoted_packages(packages: list[str]) -> list[str]:
    return sorted({package for package in packages if package})


async def apt_package_info(host: str, packages: list[str]) -> dict[str, dict]:
    """Fetch source-package and description metadata for apt packages on ``host``."""
    unique = _quoted_packages(packages)
    if not host or not unique:
        return {}
    arguments = " ".join(shlex.quote(package) for package in unique)
    ok, output = await ssh_run(
        host,
        f"apt-cache show --no-all-versions {arguments} 2>/dev/null | "
        f"{_APT_INFO_AWK} || true",
        timeout=APT_SSH_TIMEOUT,
    )
    if not ok:
        log.debug("apt package info lookup failed on %s: %s", host, output)
        return {}
    return parse_apt_package_info(output)


async def apt_changelog_urls(
    host: str,
    packages: list[str],
    package_info: Optional[dict[str, dict]] = None,
    versions: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """Resolve changelog URLs for apt binary packages on ``host``.

    ``apt-get changelog`` prints URLs keyed by source package filename, so binary
    packages are mapped through their ``Source:`` metadata. Version-qualified
    selectors pin the lookup to the pending candidate version.
    """
    unique = _quoted_packages(packages)
    if not host or not unique:
        return {}
    info = package_info if isinstance(package_info, dict) else await apt_package_info(host, unique)
    version_map = versions if isinstance(versions, dict) else {}
    selectors = []
    for package in unique:
        version = str(version_map.get(package) or "").strip()
        selectors.append(shlex.quote(f"{package}={version}" if version else package))
    arguments = " ".join(selectors)
    ok, output = await ssh_run(
        host,
        f"apt-get changelog --print-uris {arguments} 2>/dev/null || true",
        timeout=APT_SSH_TIMEOUT,
    )
    if not ok:
        log.debug("apt changelog URI lookup failed on %s: %s", host, output)
        return {}
    source_urls = parse_apt_changelog_uris(output)
    urls: dict[str, str] = {}
    for package in unique:
        metadata = info.get(package) if isinstance(info, dict) else None
        source = metadata.get("source") if isinstance(metadata, dict) else ""
        url = source_urls.get(source or package) or source_urls.get(package)
        if url:
            urls[package] = url
    return urls


def html_to_text(markup: str) -> str:
    """Strip tags/comments and unescape entities from HTML or SGML release notes."""
    text = re.sub(r"<!--.*?-->", " ", markup or "", flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


async def fetch_text(url: str, max_chars: int = CHANGELOG_TEXT_MAX_CHARS) -> str:
    """Fetch changelog text, returning an empty string on failure."""
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.text[:max_chars].strip()
    except (httpx.HTTPError, ValueError) as error:
        log.debug("Changelog fetch failed for %s: %s", url, error)
        return ""


def _postgres_release_urls(new_version: str) -> list[str]:
    match = re.match(r"^v?(\d+)(?:\.(\d+))?", new_version or "")
    if not match:
        return []
    major, minor = match.group(1), match.group(2)
    urls = []
    if minor is not None:
        urls.append(f"https://www.postgresql.org/docs/release/{major}.{minor}/")
    urls.append(f"https://www.postgresql.org/docs/{major}/release-{major}.html")
    return urls


async def postgres_release_notes(new_version: str) -> str:
    """Fetch PostgreSQL release notes for the target version, with major fallback."""
    for url in _postgres_release_urls(new_version):
        raw = await fetch_text(url, max_chars=POSTGRES_HTML_MAX_CHARS)
        if not raw:
            continue
        text = html_to_text(raw)
        marker = text.find("Release date:")
        if marker >= 0:
            text = text[marker:]
        if text:
            return text[:POSTGRES_NOTES_MAX_CHARS]
    return ""


async def image_release_notes(image: str, new_version: str) -> str:
    """Fallback release notes for images without an OCI source label."""
    repo = image.rsplit("/", 1)[-1].split(":", 1)[0].lower()
    if repo == "postgres":
        return await postgres_release_notes(new_version)
    return ""


def analysis_key(
    kind: str,
    identifier: str,
    current_version: str,
    new_version: str,
    notes: str,
) -> str:
    """Stable cache key for an analysis group's kind, identity, versions, and evidence."""
    payload = "\x1f".join(
        [kind, identifier, current_version or "", new_version or "", notes or ""]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_cache(path: Optional[str] = None) -> dict[str, dict]:
    """Load valid cached analyses; malformed files or entries are ignored."""
    raw = load_json(path or UPDATE_ANALYSIS_CACHE_FILE)
    if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
        return {}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return {}
    valid: dict[str, dict] = {}
    for key, value in entries.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        analysis = value.get("changelog_analysis")
        breaking = value.get("breaking")
        if isinstance(analysis, str) and analysis.strip() and isinstance(breaking, bool):
            valid[key] = {"changelog_analysis": analysis, "breaking": breaking}
    return valid


def save_cache(entries: dict[str, dict], path: Optional[str] = None) -> None:
    """Persist the current analysis cache, pruning entries not seen this run."""
    save_json(path or UPDATE_ANALYSIS_CACHE_FILE, {
        "version": CACHE_VERSION,
        "entries": entries,
    })
