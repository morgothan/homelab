# Development guide

Homelab News follows modern Python conventions while adopting the transferable
parts of the GNU Coding Standards: conventional interfaces, descriptive names,
explicit error handling, documented contracts, and modules organized around one
purpose.

## Source boundaries

- `homelab_news/` is the portable application package. New reusable code belongs
  here, organized behind collector, newsroom, configuration, and capability
  contracts. Top-level modules are worker entry points or compatibility facades.
- `homelab_news/configuration.py` owns typed feature policy loaded from TOML and
  environment overrides. Connection secrets remain environment-only.
- `homelab_news/collectors/` owns collector contracts and source-specific raw
  retrieval. Collectors return events plus explicit completeness metadata.
- `homelab_news/newsroom/` owns deterministic selection and mandatory coverage.
- `config.py` owns environment parsing and derived paths. Import configuration
  from here rather than reading the environment throughout the application.
- `storage.py` owns durable JSON reads and atomic writes.
- `newsroom_db.py` owns the SQLite store for IP intel, investigations, and the
  event ledger. It imports only `config`, `privacy` and the standard library.
- `articles.py` is the trust boundary for untrusted LLM article output.
- `runtime.py` owns scheduling behavior shared by long-running workers.
- `correlations.py` owns the operational event ledger: normalization, retention,
  and same-service correlation (persisted through `newsroom_db`).
- `search.py` owns the archived-article full-text index (SQLite FTS5).
- `reader.py` owns reader feed projections and the archive/feed index builders.
  The daily worker and startup backfill call it; the web process reads
  `reader_feed.json` for history and projects the live today/rolling documents
  for the feed and Current Events endpoints.
- `reader_api.py` owns the JSON endpoints that serve the feed index (meta, feed,
  archive day, search). `reader_ops.py` owns the live operational endpoints
  (current, wire, blotter, entertainment, trends, services, investigations).
  Both mount under `/api/reader`. `reader_common.py` holds the helpers they share
  (redacted JSON loads, paging clamps, cache headers).
- `posters.py` attaches a cached Plex poster to the library-additions card's
  lead (newest) addition. An unresolved episode lead may use the series poster
  from another resolved addition of the same series on the card, while a
  different series' or movie's poster is never reused; an unresolved lead or
  failed lookup/download otherwise leaves the card text-only rather than
  showing an older title's poster. Posters are fetched from Tautulli and reused
  across cycles by Plex rating key.
- `charts.py` attaches a self-contained SVG chart of the last 24 hours of a
  metric to the story about it. Charts are redrawn every cycle and a failed
  query or write only leaves that story image-less.
- `reader/` is the solid-js client. It is built separately by Vite, never imported
  by Python, and its generated `dist` and `node_modules` stay out of git and the
  Python image.
- `lib.py` remains a compatibility facade for integrations, inference, and
  security while those areas are extracted incrementally. New foundational
  code must not be added to it.
- Worker files contain orchestration, not reusable implementation.

Imports should flow from workers and the web application toward focused modules.
Foundational modules must not import workers or `lib.py`.

## Coding conventions

- Use descriptive `snake_case` names and reserve uppercase names for constants.
- Give each module a short statement of purpose.
- Document public functions in terms of behavior, inputs, results, and important
  failure behavior. Do not restate obvious syntax.
- Catch the narrowest practical exception. Include the failing resource and the
  underlying error in operational logs.
- Express deliberate limits as named policy values and test their boundaries.
- Preserve persisted JSON compatibility unless a migration is included.
- Keep worker entry points and `--help` behavior stable for operators.

## Validation

Run syntax and whitespace checks on the host:

```sh
python3 -m py_compile homelab-news/*.py homelab-news/tests/*.py
git diff --check
```

Run the complete Python suite in the application image. The entry point expects
production secrets, so override it with `--entrypoint python`, and mount the
source tree over `/app` so the tests see the current code. `/reader-static` is
copied into the image outside `/app`, so this mount does not hide the built
reader:

```sh
docker build --build-arg READER_BASE=/ -t homelab-news-test homelab-news
docker run --rm \
  --entrypoint python \
  -v "$PWD/homelab-news:/app:ro" \
  homelab-news-test \
  -m unittest discover -s /app/tests -p 'test_*.py' -v
```

Run the frontend suite and type check in Node 24. Host Node 20.19 is below
`solid-js` 2.0's engine floor, and the mount must stay writable for `dist`:

```sh
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/homelab-news/reader:/app" -w /app node:24-alpine \
  npm ci --no-audit --no-fund
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/homelab-news/reader:/app" -w /app node:24-alpine \
  sh -c 'npm test -- --run && npx tsc --noEmit'
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD/homelab-news/reader:/app" -w /app node:24-alpine \
  npm run build
```

Generated `homelab-news/reader/dist` and `homelab-news/reader/node_modules` are
gitignored and dockerignored; the image's Node stage builds them from
`package-lock.json` every time.

Before deployment, build the final image and check the served shell and routes:

```sh
docker build --build-arg READER_BASE=/ -t homelab-news-test homelab-news
docker run --rm --name lab-monitor-test -p 8080:8080 \
  -v "$PWD/homelab-news:/app:ro" \
  -v /path/to/data:/data \
  --entrypoint uvicorn homelab-news-test web:app --host 0.0.0.0 --port 8080
```

Check `/` returns the shell, `/assets/{hashed asset}` is cacheable, `/api/reader/meta`
and `/api/reader/feed?limit=2` respond, and `/api/nope` still returns 404 rather
than the shell. Also validate the Compose
model with `./dc.sh config --quiet`.
