"""Web server: wiring for the Solid reader, the reader API routers, the Seerr
webhook, favicons and health. No LLM dependency."""

import logging
import os
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from config import IMAGE_DIR, MEDIA_EVENTS_FILE
from storage import save_json
from reader_common import load_redacted
from webhooks import authenticated_payload
from runtime import configure_logging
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


class StoryImageFiles(StaticFiles):
    """Story images: overwritten in place, and absent until the first one is produced."""

    async def check_config(self) -> None:
        """Let a missing directory be an ordinary 404 instead of a RuntimeError."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/images", StoryImageFiles(directory=IMAGE_DIR, check_dir=False), name="story-images")


def _reader_query(request: Request) -> str:
    return f"?{request.url.query}" if request.url.query else ""


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="3" fill="#0f0f0f"/>'
    '<rect x="3" y="4" width="26" height="1.5" fill="#c9a84c"/>'
    '<rect x="3" y="6.5" width="26" height="0.6" fill="#c9a84c"/>'
    '<rect x="3" y="10" width="26" height="5" rx="0.5" fill="#c9a84c"/>'
    '<rect x="15.2" y="17.5" width="0.6" height="11" fill="#2a2a2a"/>'
    '<rect x="3" y="18" width="10" height="1.5" rx="0.3" fill="#3d3d3d"/>'
    '<rect x="3" y="21" width="10" height="1.5" rx="0.3" fill="#383838"/>'
    '<rect x="3" y="24" width="7" height="1.5" rx="0.3" fill="#333"/>'
    '<rect x="17" y="18" width="12" height="1.5" rx="0.3" fill="#3d3d3d"/>'
    '<rect x="17" y="21" width="9" height="1.5" rx="0.3" fill="#383838"/>'
    '<rect x="17" y="24" width="11" height="1.5" rx="0.3" fill="#333"/>'
    '</svg>'
)


@app.get("/reader", include_in_schema=False)
async def reader_legacy_root(request: Request):
    """Redirect the bare /reader mount to the site root."""
    return RedirectResponse(url=f"/{_reader_query(request)}", status_code=308)


def _onsite_redirect(path: str, request: Request, status_code: int = 308) -> RedirectResponse:
    """Redirect to a root path, never off-site."""
    # Strip any leading slashes/backslashes so the emitted Location starts with
    # exactly one "/": "//host" or "/\\host" would otherwise be protocol-relative.
    safe = path.lstrip("/\\")
    target = f"/{safe}" if safe else "/"
    return RedirectResponse(url=target + _reader_query(request), status_code=status_code)


@app.get("/reader/{path:path}", include_in_schema=False)
async def reader_legacy_path(request: Request, path: str):
    """Redirect old /reader/ links to root paths."""
    return _onsite_redirect(path, request)


# The retired /classic pages redirect to their reader equivalents.
@app.get("/classic", include_in_schema=False)
async def classic_root(request: Request):
    return _onsite_redirect("", request)


# Must be registered before the catch-all below.
@app.get("/classic/detailed", include_in_schema=False)
@app.get("/detailed", include_in_schema=False)
async def detailed(request: Request):
    return _onsite_redirect("current", request, 301)


@app.get("/classic/{path:path}", include_in_schema=False)
async def classic_legacy_path(request: Request, path: str):
    """Redirect the retired /classic pages to their reader equivalents."""
    return _onsite_redirect(path, request)


_MEDIA_EVENT_LIMIT = 500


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
# Registered last so every API, asset mount, favicon and health
# route above wins; the catch-all only serves browser routes of the client.


# "classic" is defense-in-depth: the redirect routes above already handle it.
_SPA_RESERVED_TOP_LEVEL = {"api", "classic", "assets", "images", "reader"}


@app.get("/", include_in_schema=False)
async def reader_index():
    """Serve the Solid client shell at the site root."""
    return _reader_shell()


@app.get("/{path:path}", include_in_schema=False)
async def reader_client_route(path: str):
    """Serve the shell for client routes, but never mask unknown API/asset/reader 404s."""
    if path.split("/", 1)[0] in _SPA_RESERVED_TOP_LEVEL:
        return Response(content="Not Found", status_code=404, media_type="text/plain")
    return _reader_shell()
