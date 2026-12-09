# Homelab News

A self-hosted operations digest that presents homelab activity as a newspaper. It gathers container state, logs, metrics, backup status, security events, media activity, and software updates, then uses an OpenAI-compatible local LLM endpoint to generate concise articles and trend reports.

The web front end is a Solid 2.0 client-only reader served by FastAPI at `/`. The JSON reader APIs live under `/api/reader`. The workers and their schedules are unchanged.

## Feature configuration

The application keeps its historical environment-variable connection settings,
while optional feature policy is loaded from `/data/config.toml`. Start from
`config.example.toml`. Every feature also has an environment override, for
example `NEWS_FEATURE_MEDIA=false` or `NEWS_FEATURE_BACKUPS=false`.

Disabled collectors are not called, their prompt sections receive no synthetic
"healthy" data, and their state is recorded in each current-edition snapshot
under `capabilities`. The `configuration` snapshot contains only feature policy
and the configuration path; it never includes connection details or secrets.

Host-monitoring policy lives under `[beszel]` in the same file. The
`expected_high_memory_hosts` allowlist should be supplied at runtime from OpenBao
as `BESZEL_EXPECTED_HIGH_MEMORY_HOSTS` (comma-separated), so real host names never
enter git. `BESZEL_MEMORY_WARN_PCT` overrides `memory_warn_pct`. Disabling
`host_monitoring` disables both the Beszel and OOM checks.

The portable core is organized under `homelab_news/`: collectors return events
with completeness metadata, newsroom policy deterministically selects and covers
important events, and top-level worker modules remain stable compatibility entry
points during the refactor.

## Pages

The Solid reader owns the root routes; each page is a client route that fetches its data from `/api/reader`.

| Page | Route | What it shows | Default refresh |
|------|-------|---------------|-----------------|
| **Front Page** | `/` | Current-day edition built from midnight to now | Generated hourly |
| **Current Events** | `/current` | Rolling operational report and detailed source cards | Generated every 15 minutes |
| **Wire Reports** | `/wire` | Container-image and application update intelligence with LLM summaries | Generated hourly |
| **Police Blotter** | `/blotter` | Active edge and CrowdSec decisions with optional geo, ASN, and abuse intelligence | Live API-backed view |
| **Arts & Entertainment** | `/entertainment` | One consolidated **New Library Additions** story from Seerr availability events, plus optional media-library scan results | Hourly snapshot |
| **Archive** | `/archive` | One snapshot per day, grouped by month | Daily |
| **Archive edition** | `/archive/{date}` | A single archived edition reconstructed from the feed index | Daily |
| **Archive report** | `/archive/{date}/report` | That day's operational report: Docker/Loki issues with AI analysis, and the day's bans with CrowdSec rows paged | Daily |
| **Trends** | `/trends` | Hindsight-reflected operational intelligence plus weekly, monthly, and yearly reports | Reflected every 6 hours; reports scheduled |
| **Services** | `/services` | Every service in the 90-day event ledger with its event count; links into per-service timelines | Live from the event ledger |
| **Service timeline** | `/service/{name}` | One service's chronological events from the 90-day ledger | Live from the event ledger |
| **Search** | `/search` | Full-text search over article headlines/blurbs across today, Current Events, and the archive | Live query |
| **Investigations** | `/investigations` | Durable Investigation Desk reports, grouped by recurring condition | Persisted per investigation |
| **Investigation report** | `/investigations/{id}` | One Investigation Desk report, including a copy-paste prompt for a deeper manual investigation | Persisted per investigation |
| **Story investigation** | `/investigate/{article_id}?date=…` | Starts or joins a reader-requested, read-only investigation for one story; polls status and renders the report | On demand; cached per article |

Any other top-level path returns the client shell; `/api/*` and `/assets/*` are reserved for their own handlers, and `/reader/*` and `/classic/*` redirect to root paths.

### Retired paths

The server-rendered `/classic/*` pages are retired: every `/classic/{path}` redirects (308) to `/{path}` with its query string, `/classic` goes to `/`, and `/detailed` and `/classic/detailed` go to `/current` (301). The old `/reader/*` mount redirects to the matching root path (308).

### Reader APIs

| Endpoint | Returns | Notes |
|----------|---------|-------|
| `GET /api/reader/meta` | Publication name and ordered section list | Cached 5 minutes |
| `GET /api/reader/feed?before=YYYY-MM-DD&limit=N` | Published editions, newest first, with a `next_before` cursor | Default 8, max 30; reads the feed index plus `today.json` for the live edition |
| `GET /api/reader/archive` | Editions grouped by month with headlines and article counts | Reads only the feed index; cached 5 minutes |
| `GET /api/reader/archive/{date}` | One projected edition | Reads only the feed index; cached 1 hour; 404 when unknown |
| `GET /api/reader/archive/{date}/report?offset=0&limit=50` | Docker and Loki issues with analysis, and the day's bans split into `cf` and `cs` | Only CrowdSec rows are paged (limit 1–100); 400 for a bad date, 404 for a missing day; cached 1 hour (`Cache-Control: max-age=3600`) |
| `GET /api/reader/search?q=…&limit=N` | Matches from today, Current Events, and the archive | Default 25, max 50 |
| `GET /api/reader/current` | Current Events edition plus refresh cadence | Serves the rolling edition |
| `GET /api/reader/wire` | Wire bulletin with source and image-update rows | Reads the redacted intel/update snapshots |
| `GET /api/reader/blotter?offset=0&limit=N` | Edge bans, paged CrowdSec bans, probes, IP intel, and ASN suggestions | Shares a 60-second blotter cache; limit max 100 |
| `GET /api/reader/entertainment` | Seven-day media additions and the library scan snapshot | Cached 5 minutes |
| `GET /api/reader/trends` | Trend intelligence and periodic reports | Cached 5 minutes |
| `GET /api/reader/services` | Known services ordered by event count | Cached 5 minutes |
| `GET /api/reader/service/{name}?offset=0&limit=N` | Paged events for one service | Default 100, max 500; 404 when unknown |
| `GET /api/reader/investigations?offset=0&limit=N` | Investigation groups with bounded leader summaries | Default 20, max 50; cached 5 minutes |
| `GET /api/reader/investigations/group/{id}?offset=0&limit=N` | Paged full reports for one group | Default 50, max 100 |
| `GET /api/reader/investigations/{report_id}` | One archived report with its copy-paste handoff prompt | Cached 5 minutes |
| `POST /api/reader/investigations/start` | Start or join a story investigation (`{article_id, date}`) | 202 queued/running, 200 complete/ineligible, 404 stale when the id is gone from both the current editions and the snapshot store, 429 busy; one active investigation at a time |
| `GET /api/reader/investigations/status/{article_id}?date=…` | Poll a story investigation | Registry, then cached archive, then missing |

Archive endpoints read only the feed index, and feed endpoints never read the raw per-day archive files: the daily worker projects each archived edition into `reader_feed.json`, so browsing history costs one small index read rather than parsing a 20 MB investigation archive. The feed additionally projects the live `today.json` edition, replacing any archived copy of that date.

Operational editions also run an automatic Investigation Desk. A low-cost LLM
triage pass asks whether each substantive incident has a realistically established
cause and whether further analysis would be useful. At most two unresolved incidents
per edition receive a deeper, read-only analysis of the collected log observations,
event history, and timing correlations. Results are cached for 24 hours; a recurring
log condition already investigated within `INCIDENT_REINVESTIGATE_HOURS` (default
168 hours) reuses that analysis, so a differently worded headline for the same
condition does not pay for another investigation. The investigator cannot execute
commands or make infrastructure changes.

Each full report also serves a `handoff_prompt`: a copy-paste brief built from the
report's summary, evidence excerpts, suggested read-only checks, alternatives, and
limitations. It instructs a separate agent that it may SSH and run diagnostics but
must not change configuration, restart services, or edit files until the reader
approves a proposed fix. The news app never executes this prompt; the reader copies
it into an agent manually. Group report pages omit it to keep paged payloads
bounded, and the list view fetches it from the report's detail endpoint when the
reader opens the prompt.

A reader can also request an investigation for a story without one by opening its
story investigation page. The desk runs one at a time behind a cross-process
newsroom lock (`/data/llm.lock`), so reader requests cannot overlap the automatic
edition or backfill LLM calls. Eligible substantive stories may be analyzed from
story text alone when an older archive has no retained observations; routine
updates, scanners, and media additions are refused without an LLM call. The report
is persisted to the `investigations` table of `newsroom.db` under the article fingerprint, so a
later click returns the cached result without another investigation.

Generated articles use newspaper-style sections such as **City Hall**, **Public Safety**, **Weather**, **City Archives**, **Arts & Entertainment**, and **Public Works**. The most important item can be promoted to a lead story.

### Appearance

The reader follows an NYT-inspired broadsheet layout: a blackletter **Chomsky** masthead (SIL Open Font License, bundled at `reader/src/assets/fonts/Chomsky.otf`), **Playfair Display** headlines from the `@fontsource/playfair-display` package (also OFL), and Georgia for body copy. The Solid client's masthead and document title are the literal `The Sketchy As Fuckistan Times` in `reader/src/config.ts`, and `/api/reader/meta` reports `SITE_NAME`.

## Architecture

A single container runs a FastAPI web server and background workers under Supervisor:

| Program | Role | Schedule |
|---------|------|----------|
| `web` | Serves the reader shell, `/assets`, `/api/reader`, health, webhooks, and the `/classic` redirects | Continuous |
| `today` | Builds the current-day front page | `UPDATE_INTERVAL` |
| `rolling` | Builds the rolling Current Events report | `REFRESH_INTERVAL` |
| `daily` | Copies the last successful edition into the archive | Daily at 00:01 local time |
| `updates` | Checks container images and supported applications and summarizes release information | `UPDATE_INTERVAL` |
| `periodic` | Builds weekly, monthly, and yearly reports and recovers missed schedules after downtime | Scheduled at 00:01 local time |
| `trends` | Reflects over Hindsight memories, verifies archive evidence, and caches trend intelligence | `TREND_REFRESH_INTERVAL` |

The news workers collect and persist raw observations before calling the LLM. During generation, the existing articles and successful-generation timestamp remain in place. A successful response replaces the edition; a failed response preserves it with `generation_status: stale`. The daily worker rebuilds `archive/index.json` and `reader_feed.json` from one archive scan, and startup backfills the feed when it is missing or older than the archive.

### Reader client

The Dockerfile is multi-stage. A `node:24-alpine` stage installs `homelab-news/reader`, runs the Vite/Solid build, and copies the client output (`dist/client`) to `/reader-static` in the final Python image. `READER_BASE` is baked into asset URLs at build time: the Dockerfile defaults to `/` for the live root mount, while `/reader/` previewed the app behind the retired mount. The final image contains no Node runtime. FastAPI serves the shell at `/` with `no-cache`, mounts `/assets` as year-long immutable files, and returns the shell for client routes while leaving API 404s intact. The retired `/reader/*` mount redirects to root paths, so an unknown `/reader/` target ends at the shell after the redirect.

The frontend needs Node 24: `solid-js` 2.0 requires a newer engine than the host's Node 20.19. See `DEVELOPMENT.md` for the container-based test and build commands. Generated `reader/dist` and `reader/node_modules` are both gitignored and dockerignored.

### Source organization

The application uses focused foundation modules beneath stable worker entry
points:

| Module | Responsibility |
|--------|----------------|
| `config.py` | Environment parsing, schedules, integration settings, and data paths |
| `storage.py` | UTF-8 JSON loading and atomic persistence |
| `articles.py` | Typed article contract and validation of untrusted LLM output |
| `runtime.py` | Failure-isolated, interval-aligned worker scheduling |
| `lib.py` | Compatibility facade for collectors, inference, security, and rendering |

The facade keeps existing imports and Supervisor commands compatible while
allowing cohesive areas to evolve independently. Development conventions and
the container-based validation workflow are documented in `DEVELOPMENT.md`.

## Requirements

- Docker Engine and Docker Compose
- An OpenAI-compatible local inference endpoint served by vLLM or TensorFold
- Loki for aggregated logs
- Optional Prometheus metrics and the integrations described below
- A deliberately scoped way to inspect local and remote container state

The supplied image includes `skopeo` and an SSH client. The service expects its persistent data directory to be writable by user ID `1001`.

> **Security:** Access to the Docker API is equivalent to sensitive host access unless an authorization proxy restricts it. Prefer a least-privilege socket proxy or Docker over SSH. Do not publish an unauthenticated Docker API endpoint. Mount only a dedicated SSH key, not an entire personal SSH directory.

## Persistent data

The application stores state below `DATA_DIR`, which defaults to `/data`:

```text
data/
  today.json              # current-day edition and collection results
  rolling.json            # rolling edition and collection results
  updates.json            # image update state
  homelab_intel.json      # generated update intelligence
  periodic.json           # weekly, monthly, and yearly reports
  trend_intelligence.json # cached Hindsight reflection and deterministic window measurements
  container_state.json    # last observed image identities for real deployment transitions
  context.md              # optional operator-supplied LLM context
  media_events.json       # retained Seerr request and availability events
  recent_media.json       # hourly seven-day media list and resolved Jellyfin links
  search_index.db         # SQLite FTS5 index of archived article text, rebuilt when stale
  newsroom.db             # SQLite (WAL) store: ip_intel, investigations, events tables (see below)
  newsroom.db.init.lock   # empty lock file serializing first-start schema setup across workers
  newsroom.backup.db      # consistent copy of newsroom.db written once per daily run, for backups
  investigations.json    # cached automatic read-only incident investigations
  archive/
    index.json            # lightweight archive index
    YYYY-MM-DD.json       # one archived edition per day
  reader_feed.json        # projected reader feed index (~1.3 MB for 286 editions; article/investigation ids), rebuilt with archive/index.json
  article_snapshots.json  # bounded live story snapshots (cap 500) so retired article links can still open the Investigation Desk
  images/
    posters/              # cached Jellyfin posters for the library card, keyed by Jellyfin item id
    charts/               # SVG metric charts for matching stories, rewritten each cycle
```

Story images are served at `/images` from `DATA_DIR/images`; an absent file is a
plain 404 and a failed producer just leaves its story without an image.

The daily and rolling workers normalize log errors, security bans, and pending
container-image updates into the shared event ledger. The update worker separately
tracks actual running-image changes, so pending updates are never described as
deployments. Events for the same service within a ten-minute window are supplied to
the editor as timing correlations; the prompt explicitly treats these as context,
not proof that one event caused another.
Hindsight recall is also scoped to the highest-signal services in the current cycle
(for example, Traefik changes and earlier Traefik incidents) and cached for six hours.

`archive.json` is a legacy format. The daily worker migrates it to per-day files at startup and renames the old file with a `.migrated` suffix.

`newsroom.db` (path set by `NEWSROOM_DB`) holds the three stores that used to be
large, frequently rewritten JSON files. Every value is credential-redacted before
it is written:

- `ip_intel`: cached IP intelligence for the Police Blotter, one row per IP.
- `investigations`: the Investigation Desk report log, idempotent by report id and
  pruned to `INVESTIGATION_RETENTION_DAYS` (Hindsight keeps retained copies).
- `events`: the normalized 90-day operational event ledger used for correlation,
  capped at 20,000 events.

On first use, each store imports its legacy file (`ip_intel.json`,
`investigations_archive.json`, `events.json`) once and renames it with a
`.migrated` suffix. A file that cannot be parsed is logged, left in place and not
imported. The daily worker writes `newsroom.backup.db` after each archive run with
`VACUUM INTO`; back up that copy rather than the live database, whose WAL files
may be mid-write.

To import a legacy file again (for example after fixing a malformed one), stop the
service and delete its marker row first:
`sqlite3 newsroom.db "DELETE FROM meta WHERE key = 'migrated:<store>'"`, where
`<store>` is `ip_intel`, `investigations` or `events`. A store that already holds
rows keeps them; the re-import adds only ids it lacks. To roll back to a release
that used the JSON files, stop the service and rename each `*.migrated` file back
to its original name. Anything written to `newsroom.db` after the deploy is not in
those files and is lost on rollback.

## Configuration

All configuration is supplied through environment variables. Values containing credentials should come from a secret manager or Docker secrets and must not be committed.

### Runtime and LLM

| Variable | Description | Default |
|----------|-------------|---------|
| `SITE_NAME` | Publication name reported by `/api/reader/meta`; the Solid client masthead is a literal in `reader/src/config.ts` | `The Sketchy As Fuckistan Times` |
| `DATA_DIR` | Persistent state directory | `/data` |
| `NEWSROOM_DB` | SQLite store for IP intel, investigation reports and the event ledger | `$DATA_DIR/newsroom.db` |
| `READER_STATIC_DIR` | Directory holding the built Solid reader (shell and hashed assets) | `/reader-static` |
| `VLLM_URL` | Base URL of the OpenAI-compatible inference endpoint (served by vLLM or TensorFold) | Empty |
| `VLLM_MODEL` | Model identifier sent to the inference endpoint | Empty |
| `OLLAMA_TIMEOUT` | LLM request timeout in seconds; retained as a legacy variable name | `3600` |
| `INCIDENT_REINVESTIGATE_HOURS` | Window in which an already-analyzed recurring log condition is reused instead of investigated again | `168` |
| `INVESTIGATION_RETENTION_DAYS` | Investigation archive reports older than this many days are pruned on the next persist; Hindsight keeps retained copies. An `INCIDENT_REINVESTIGATE_HOURS` window longer than this is effectively capped by pruning | `60` |
| `REFRESH_INTERVAL` | Rolling-report interval in seconds | `900` |
| `UPDATE_INTERVAL` | Front-page and update-check interval in seconds | `3600` |
| `ROLLING_HOURS` | Lookback window for Current Events | `1` |
| `LOG_HOURS` | Labelled log window used by the UI | `1` |
| `HINDSIGHT_URL` | Optional Hindsight-compatible memory service | Empty |
| `HINDSIGHT_BANK` | Memory bank name | `homelab_news` |
| `HINDSIGHT_TIMEOUT` | Memory request timeout in seconds | `90` |
| `TREND_REFRESH_INTERVAL` | Hindsight trend-reflection interval in seconds | `21600` |

### Docker and update discovery

| Variable | Description | Default |
|----------|-------------|---------|
| `REMOTE_DOCKER_HOSTS` | Comma-separated remote targets. Each entry may use `label=url`; supported URL schemes include `ssh://`, `tcp://`, and `pct://` | Empty |
| `SSH_KEY` | Dedicated private key used for remote checks | `/home/appuser/.ssh/id_ed25519` |
| `SSH_KNOWN_HOSTS` | Verified SSH host keys; unknown or changed keys are rejected | `/home/appuser/.ssh/known_hosts` |
| `DOCKER_AUTH_FILE` | Registry authentication file used by `skopeo` | `/home/appuser/.docker/config.json` |
| `SKOPEO_TIMEOUT` | Remote image-inspection timeout in seconds | `20` |
| `GITHUB_TOKEN` | Optional token that raises the release-information API rate limit | Empty |

The Compose deployment connects local Docker collectors through an isolated
HAProxy service. It allows only container list/inspect/log and image-inspect
GET requests plus API negotiation; the app has no Docker socket mount or Docker
group membership. The proxy has no published port and uses a private internal
network. Remote Docker endpoints retain their independently configured access
controls.

The inference check on `SPARK_SSH_HOST` detects which engine is actually serving
the endpoint instead of assuming vLLM. One probe reads `GET /v1/models` for
liveness, identifies the engine from each model's `owned_by` field (falling back
to the `tensorfold-tp2` / `sparkrun-deepseek` systemd units and their containers),
and gathers the version facts needed for the update check. The Wire source is
labelled `TensorFold TP2` or `vLLM` accordingly, and an outage is reported only
when neither engine is running. A running engine whose API endpoint does not
answer is reported against that engine, never against the idle one. Updates
follow the live engine: TensorFold checks the upstream `deepseek-v41-zig` branch
head (against the built engine's git head) and the recipe repository's kit
release tags; vLLM checks the `sparkrun` CLI version on PyPI, because its
container image is a digest-pinned fork with no upstream "latest" to compare.

Provision verified keys in the host's SSH `known_hosts` before deployment. The
entry point copies that file and the monitoring key into the unprivileged user's
private SSH directory. Rotate host keys only after verifying the new identity.

The Seerr webhook requires the exact Authorization header configured in Seerr's
webhook agent (`options.authHeader`), read through `SEERR_SETTINGS_FILE`. Configure
a random `Bearer` token in Seerr; missing configuration fails closed with 503,
wrong credentials return 401, and bodies larger than 16 KiB return 413. Tokens
must not be placed in URLs or committed to Git.

Credential redaction runs before operational logs are stored or sent to inference,
and before archived snapshots are rendered. It covers credential assignments,
Authorization values, URL passwords, private-key blocks, and known configured
secrets. It is defense in depth, not a substitute for keeping secrets out of source
logs. Private operational data is still intended for trusted viewers; public
routing must retain authentication.

Example using role-based, non-production names:

```yaml
environment:
  REMOTE_DOCKER_HOSTS: >-
    compute=ssh://monitor@compute.example.invalid,
    media=ssh://monitor@media.example.invalid
  SSH_KEY: /run/secrets/monitoring_ssh_key
```

### Logs, metrics, and backups

| Variable | Description | Default |
|----------|-------------|---------|
| `LOKI_URL` | Loki HTTP API base URL | `http://loki:3100` |
| `LOG_SUPPRESS_PATTERNS` | Comma-separated regex patterns matched against raw Loki syslog lines; matching lines are dropped before issue building (known-benign noise suppression) | Empty |
| `LOG_SUPPRESS_FILE` | Path to a file of additional suppression regexes (one per line, `#` comments/blank lines ignored), merged with `LOG_SUPPRESS_PATTERNS` | Empty |
| `PROMETHEUS_URL` | Prometheus HTTP API base URL | `http://prometheus:9090` |
| `NODE_EXPORTER_INSTANCE` | Prometheus instance label used for host metrics | Empty |
| `KOPIA_URL` | Kopia server URL | `https://kopia-webui:5151` |
| `KOPIA_USER` | Kopia server username | `admin` |
| `KOPIA_PASS` | Kopia server password | Empty |
| `TRAEFIK_ACCESS_LOG` | Reverse-proxy access-log path | `/traefik/access.log` |
| `LIBRARY_SCAN_FILE` | Optional media-library scan result | `/traefik/monitor/library-dupe-scan.json` |

### Host and application checks

| Variable | Description |
|----------|-------------|
| `PVE_SSH_HOST` | SSH target used for virtualization-host update checks |
| `TRUENAS_SSH_HOST` | SSH target used for storage-host update checks |
| `BESZEL_SSH_HOST` | SSH target used for monitoring-host version checks |
| `SPARK_SSH_HOST` | SSH target used for compute-host version checks and live inference-engine detection |
| `SPARK2_SSH_HOST` | SSH target used for the second compute-host version checks |
| `HERMES_SSH_HOST` | SSH target used for agent-host version checks |
| `ADGUARD_PRIMARY_URL` | Primary DNS service URL |
| `ADGUARD_SECONDARY_URL` | Independent secondary DNS service URL |
| `ADGUARD_KIDS_URL` | Kids-policy DNS service URL |
| `ADGUARD_KIDS_SECONDARY_URL` | Kids-policy secondary DNS service URL |
| `ADGUARD_USERNAME` | AdGuard API username used for update checks |
| `ADGUARD_PASSWORD` | AdGuard API password used for update checks |
| `HOMEASSISTANT_URL` | Home Assistant API URL |
| `HOMEASSISTANT_TOKEN` | Home Assistant long-lived access token |
| `BESZEL_URL` | Beszel API URL |
| `BESZEL_EMAIL` | Beszel login identity |
| `BESZEL_PASS` | Beszel login password |
| `BESZEL_EXPECTED_HIGH_MEMORY_HOSTS` | Comma-separated Beszel system names whose memory is intentionally near the ceiling; their memory warnings are suppressed while HOST DOWN and DISK alerts still apply. Supply this from OpenBao, not git. |
| `BESZEL_MEMORY_WARN_PCT` | Optional memory-warning threshold override (default `92`) |
| `JELLYFIN_URL` | Jellyfin API URL |
| `JELLYFIN_KEY` | Jellyfin API key |
| `JELLYFIN_WEB_URL` | Public Jellyfin base URL used for media detail links |
| `RADARR_URL` | Radarr API URL used for net-new movie imports |
| `RADARR_API_KEY` | Radarr API key |
| `SONARR_URL` | Sonarr API URL used for net-new episode imports |
| `SONARR_API_KEY` | Sonarr API key |
| `SEERR_SETTINGS_FILE` | Optional read-only Seerr settings fallback for Arr connection details |
| `JELLYSTAT_URL` | Jellystat API URL |
| `JELLYSTAT_KEY` | Jellystat API key |

Unset optional integrations are skipped or reported as unconfigured.

Kernel OOM-kill events (`node_vmstat_oom_kill`) and earlyoom actions remain
alerts even when a host's memory warning is suppressed. The OOM collector queries
Prometheus and the earlyoom journal on `SPARK_SSH_HOST` and `SPARK2_SSH_HOST`,
de-duplicates events with `/data/oom_state.json`, and seeds baselines on first
run so historical kills are not replayed.

### Security intelligence and media events

| Variable | Description | Default |
|----------|-------------|---------|
| `CF_FAIL2BAN_STATE` | Edge-ban state file | `/traefik/monitor/fail2ban-state.json` |
| `ABUSEIPDB_KEY` | Optional AbuseIPDB API key | Empty |
| `CROWDSEC_KEY` | Optional CrowdSec CTI API key | Empty |
| `CROWDSEC_LAPI_URL` | CrowdSec local API URL | `http://crowdsec:8080` |
| `CROWDSEC_LAPI_KEY` | CrowdSec local API key | Empty |
Recent library additions come from Radarr and Sonarr import history. Imports
paired with an upgrade deletion are excluded, and repeated imports are
deduplicated by movie or episode. Jellyfin is used as a fallback. Seerr events can
also be delivered directly to the newspaper at
`http://lab-monitor:8080/api/events/seerr`. Enable Seerr's Webhook notification
agent for request and availability event types. Events are retained in
`/data/media_events.json` and remain visible in the daily and rolling editions for
seven days as a fallback when Jellyfin is unavailable, independently of those
editions' shorter operational-log windows. Recent movies and episodes are grouped into one
deterministic **New Library Additions** story in Arts & Entertainment; the card
appears first in that section and lists all newly available items instead of
generating a separate story per item. The dedicated `/entertainment` page also
shows the same seven-day list above its media-library scan report.

Public IPs are enriched through a third-party geolocation API and cached for seven days. Consider the privacy and availability implications before enabling this feature.

### Trend retention

| Variable | Description | Default |
|----------|-------------|---------|
| `MAX_WEEKLY` | Maximum retained weekly reports | `16` |
| `MAX_MONTHLY` | Maximum retained monthly reports | `24` |

Yearly reports are retained without a configured cap.

## Homelab context

An optional `context.md` helps the LLM understand normal behavior, service roles, and which events deserve attention. Treat this file as private operational data: it is read at runtime and should not be committed to a public repository.

Sanitized example:

```markdown
The reverse proxy and identity provider are critical services.
The media stack runs on a separate host and brief maintenance restarts are normal.
Backups run nightly; any snapshot older than two days should be highlighted.
Routine internet scanner traffic should not be promoted unless it bypasses controls.
```

Do not include real domain names, internal hostnames, network addresses, account names, tokens, device identifiers, or unique topology details in public examples.

## Prompt and output handling

Log messages, release notes, and other untrusted text pass through `_sanitize_for_llm()` before being embedded in prompts. The sanitizer removes common prompt-injection phrases and applies length limits. Generated articles pass through `_validate_articles()`, which enforces field types, length limits, and a section allowlist before data is stored or rendered.

These controls reduce risk but do not make untrusted LLM input harmless. Keep the LLM endpoint and this application isolated from unnecessary management credentials.

## First run

Create the persistent directory and make it writable by the container application user:

```bash
mkdir -p homelab-news/data
sudo chown -R 1001:1001 homelab-news/data
```

Then build and start the service with your Compose configuration:

```bash
./dc.sh up -d --build lab-monitor
```

## Operations

```bash
# Worker state
docker exec lab-monitor supervisorctl status

# Restart one worker
docker exec lab-monitor supervisorctl restart today
docker exec lab-monitor supervisorctl restart rolling
docker exec lab-monitor supervisorctl restart updates

# Follow service logs
./dc.sh logs -f lab-monitor

# Health endpoint
docker exec lab-monitor python -c \
  'import urllib.request; print(urllib.request.urlopen("http://localhost:8080/health").read().decode())'
```

## Historical backfill

`backfill.py` queries historical Loki data and can generate daily, weekly, and monthly reports. Historical daily records contain Loki-derived data only; container health, current bans, and live metrics cannot be reconstructed.

```bash
# Preview the requested range without LLM calls or writes
docker exec -it lab-monitor python /app/backfill.py \
  --start YYYY-MM-DD --end YYYY-MM-DD --dry-run

# Generate daily reports for a range
docker exec -it lab-monitor python /app/backfill.py \
  --start YYYY-MM-DD --end YYYY-MM-DD

# Build weekly and monthly trends from the legacy archive
docker exec -it lab-monitor python /app/backfill.py --trends-only
```

The current backfill utility writes the legacy `archive.json` format. Restart the daily worker after a successful backfill so it migrates those entries into `archive/` and rebuilds the web index:

```bash
docker exec lab-monitor supervisorctl restart daily
```

Backfill skips dates already present in the legacy file and is safe to resume. Preserve a backup of `DATA_DIR` before a large backfill or migration.

## Public-repository checklist

Before committing documentation or configuration:

- Replace real domains and hostnames with names below `example.invalid`.
- Do not include network addresses, MAC addresses, tunnel IDs, account IDs, email addresses, usernames, or device serial numbers.
- Do not commit `context.md`, generated JSON state, logs, registry authentication, SSH material, database exports, or environment files.
- Use placeholders for all tokens and credentials; a redacted value should never resemble the real value.
- Scan the staged diff and Git history with a secret scanner.
