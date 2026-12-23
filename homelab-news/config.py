"""Application configuration derived from environment variables.

This module is intentionally free of network and filesystem side effects.  Values
are evaluated once at process startup, matching the application's historical
configuration behavior.
"""

import os

from homelab_news.configuration import APP_SETTINGS


def _integer(name: str, default: int) -> int:
    """Return integer environment variable NAME, using DEFAULT when it is unset."""
    return int(os.getenv(name, str(default)))


def _list(name: str, default: str = "") -> list[str]:
    """Return comma-separated environment variable NAME as trimmed non-empty entries."""
    return [part.strip() for part in os.getenv(name, default).split(",") if part.strip()]


LOCAL = os.getenv("LOCAL", "")
LOKI_URL = os.getenv("LOKI_URL", "http://loki:3100")
# Regex patterns (comma-separated) matched against raw syslog lines in check_loki() to
# suppress known-benign noise before issue building. Empty by default = no suppression.
# An optional LOG_SUPPRESS_FILE (below) is also read; patterns from both are combined.
LOG_SUPPRESS_PATTERNS = _list("LOG_SUPPRESS_PATTERNS")
# Path to an optional file of additional suppression regexes (one per line; blank lines
# and lines starting with '#') that are combined with LOG_SUPPRESS_PATTERNS. Keeping the
# suppression list in a file (rather than env/compose) lets deployments decide what logs
# they ignore without advertising it in version control. Empty default = no file.
LOG_SUPPRESS_FILE = os.getenv("LOG_SUPPRESS_FILE", "").strip()
REFRESH_INTERVAL = _integer("REFRESH_INTERVAL", 900)
UPDATE_INTERVAL = _integer("UPDATE_INTERVAL", 3600)
LOG_HOURS = _integer("LOG_HOURS", 1)
ROLLING_HOURS = _integer("ROLLING_HOURS", 1)
SITE_NAME = os.getenv("SITE_NAME", "The Sketchy As Fuckistan Times")
VLLM_URL = os.getenv("VLLM_URL", "")
VLLM_MODEL = os.getenv("VLLM_MODEL", "")
OLLAMA_TIMEOUT = _integer("OLLAMA_TIMEOUT", 3600)

DOCKER_AUTH = os.getenv("DOCKER_AUTH_FILE", "/root/.docker/config.json")
SKOPEO_TIMEOUT = _integer("SKOPEO_TIMEOUT", 20)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
SSH_KEY = os.getenv("SSH_KEY", "/root/.ssh/id_ed25519")
SSH_KNOWN_HOSTS = os.getenv("SSH_KNOWN_HOSTS", "/home/appuser/.ssh/known_hosts")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
NODE_EXPORTER_INSTANCE = os.getenv("NODE_EXPORTER_INSTANCE", "")
KOPIA_URL = os.getenv("KOPIA_URL", "https://kopia-webui:5151")
KOPIA_USER = os.getenv("KOPIA_USER", "admin")
KOPIA_PASS = os.getenv("KOPIA_PASS", "")
# Sources dropped on purpose; skipped until they age past check_kopia's 30-day active window.
KOPIA_RETIRED_SOURCES = set(filter(None, os.getenv("KOPIA_RETIRED_SOURCES", "root@TRAEFIK:/root/docker").split(",")))
BESZEL_URL = os.getenv("BESZEL_URL", "")
BESZEL_EMAIL = os.getenv("BESZEL_EMAIL", "")
BESZEL_PASS = os.getenv("BESZEL_PASS", "")
RADARR_URL = os.getenv("RADARR_URL", "").rstrip("/")
RADARR_API_KEY = os.getenv("RADARR_API_KEY", "")
SONARR_URL = os.getenv("SONARR_URL", "").rstrip("/")
SONARR_API_KEY = os.getenv("SONARR_API_KEY", "")
SEERR_SETTINGS_FILE = os.getenv("SEERR_SETTINGS_FILE", "")
TAUTULLI_URL = os.getenv("TAUTULLI_URL", "http://tautulli:8181").rstrip("/")
TAUTULLI_KEY = os.getenv("TAUTULLI_KEY", "")
# Plex Web origin used to build media detail links for resolved library additions.
PLEX_WEB_URL = os.getenv("PLEX_WEB_URL", "").rstrip("/")

HINDSIGHT_URL = os.getenv("HINDSIGHT_URL", "")
HINDSIGHT_BANK = os.getenv("HINDSIGHT_BANK", "homelab_news")
HINDSIGHT_TIMEOUT = _integer("HINDSIGHT_TIMEOUT", 90)
TREND_REFRESH_INTERVAL = _integer("TREND_REFRESH_INTERVAL", 21600)

DATA_DIR = os.getenv("DATA_DIR", "/data")
TODAY_FILE = os.path.join(DATA_DIR, "today.json")
ROLLING_FILE = os.path.join(DATA_DIR, "rolling.json")
ARCHIVE_FILE = os.path.join(DATA_DIR, "archive.json")
UPDATES_FILE = os.path.join(DATA_DIR, "updates.json")
PERIODIC_FILE = os.path.join(DATA_DIR, "periodic.json")
TREND_INTELLIGENCE_FILE = os.path.join(DATA_DIR, "trend_intelligence.json")
EVENT_LEDGER_FILE = os.path.join(DATA_DIR, "events.json")
CONTAINER_STATE_FILE = os.path.join(DATA_DIR, "container_state.json")
UPDATE_DETECTION_STATE_FILE = os.path.join(DATA_DIR, "update_detection_state.json")
UPDATE_ANALYSIS_CACHE_FILE = os.path.join(DATA_DIR, "update_analysis_cache.json")
OOM_STATE_FILE = os.path.join(DATA_DIR, "oom_state.json")
HOMELAB_INTEL_FILE = os.path.join(DATA_DIR, "homelab_intel.json")
LIBRARY_SCAN_FILE = os.getenv("LIBRARY_SCAN_FILE", "/traefik/monitor/library-dupe-scan.json")
MEDIA_EVENTS_FILE = os.path.join(DATA_DIR, "media_events.json")
MEDIA_LINKS_FILE = os.path.join(DATA_DIR, "media_links.json")
RECENT_MEDIA_FILE = os.path.join(DATA_DIR, "recent_media.json")
CONTEXT_FILE = os.path.join(DATA_DIR, "context.md")
IP_INTEL_FILE = os.path.join(DATA_DIR, "ip_intel.json")
IMAGE_DIR = os.path.join(DATA_DIR, "images")
ARCHIVE_DIR = os.path.join(DATA_DIR, "archive")
ARCHIVE_INDEX = os.path.join(ARCHIVE_DIR, "index.json")
READER_FEED_FILE = os.path.join(DATA_DIR, "reader_feed.json")
# Bounded copy of story text for live article ids that later regenerations drop,
# so stale reader links can still reach the investigation desk.
ARTICLE_SNAPSHOTS_FILE = os.path.join(DATA_DIR, "article_snapshots.json")
SEARCH_INDEX_FILE = os.path.join(DATA_DIR, "search_index.db")
# SQLite store for IP intel, investigation reports and the event ledger. The
# IP_INTEL_FILE, INVESTIGATIONS_ARCHIVE_FILE and EVENT_LEDGER_FILE paths are
# kept only as one-time migration sources (see newsroom_db).
NEWSROOM_DB = os.getenv("NEWSROOM_DB", os.path.join(DATA_DIR, "newsroom.db"))
INVESTIGATIONS_FILE = os.path.join(DATA_DIR, "investigations.json")
INVESTIGATIONS_ARCHIVE_FILE = os.path.join(DATA_DIR, "investigations_archive.json")
# Recurring log conditions already investigated within this window are reused
# instead of spending another analysis on a differently-worded headline.
INCIDENT_REINVESTIGATE_HOURS = _integer("INCIDENT_REINVESTIGATE_HOURS", 168)
INVESTIGATION_RETENTION_DAYS = _integer("INVESTIGATION_RETENTION_DAYS", 60)

PVE_SSH_HOST = os.getenv("PVE_SSH_HOST", "")
TRUENAS_SSH_HOST = os.getenv("TRUENAS_SSH_HOST", "")
ADGUARD_URLS: list[tuple[str, str]] = [
    (os.getenv("ADGUARD_PRIMARY_URL", ""), "Primary DNS"),
    (os.getenv("ADGUARD_SECONDARY_URL", ""), "Secondary DNS"),
    (os.getenv("ADGUARD_KIDS_URL", ""), "Kids DNS"),
    (os.getenv("ADGUARD_KIDS_SECONDARY_URL", ""), "Kids Secondary DNS"),
]
ADGUARD_USERNAME = os.getenv("ADGUARD_USERNAME", "")
ADGUARD_PASSWORD = os.getenv("ADGUARD_PASSWORD", "")
HOMEASSISTANT_URL = os.getenv("HOMEASSISTANT_URL", "")
HOMEASSISTANT_TOKEN = os.getenv("HOMEASSISTANT_TOKEN", "")
BESZEL_SSH_HOST = os.getenv("BESZEL_SSH_HOST", "")
SPARK_SSH_HOST = os.getenv("SPARK_SSH_HOST", "")
SPARK2_SSH_HOST = os.getenv("SPARK2_SSH_HOST", "")
HERMES_SSH_HOST = os.getenv("HERMES_SSH_HOST", "")

MAX_WEEKLY = _integer("MAX_WEEKLY", 16)
MAX_MONTHLY = _integer("MAX_MONTHLY", 24)
IP_INTEL_TTL = 7 * 86400
ABUSEIPDB_KEY = os.getenv("ABUSEIPDB_KEY", "")
CROWDSEC_KEY = os.getenv("CROWDSEC_KEY", "")
CROWDSEC_LAPI_URL = os.getenv("CROWDSEC_LAPI_URL", "http://crowdsec:8080")
CROWDSEC_LAPI_KEY = os.getenv("CROWDSEC_LAPI_KEY", "")
TRAEFIK_ACCESS_LOG = os.getenv("TRAEFIK_ACCESS_LOG", "/traefik/access.log")
CF_FAIL2BAN_STATE = os.getenv("CF_FAIL2BAN_STATE", "/traefik/monitor/fail2ban-state.json")

def parse_remote_hosts(raw: str | None = None) -> list[tuple[str, str]]:
    """Parse configured Docker endpoints into stable display labels and URLs."""
    value = os.getenv("REMOTE_DOCKER_HOSTS", "") if raw is None else raw
    hosts: list[tuple[str, str]] = []
    for unparsed_entry in value.split(","):
        entry = unparsed_entry.strip()
        if not entry:
            continue
        if "=" in entry:
            explicit_label, entry = entry.split("=", 1)
            explicit_label = explicit_label.strip()
            entry = entry.strip()
        else:
            explicit_label = ""
        url = entry if "://" in entry else f"tcp://{entry}"
        host_part = url.split("://", 1)[1].split("@")[-1]
        inferred_label = host_part.split(":")[0].split(".")[0]
        hosts.append((explicit_label or inferred_label, url))
    return hosts


REMOTE_HOSTS = parse_remote_hosts()
