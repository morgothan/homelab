"""Thin Tautulli API client used by the Plex media adapter."""

import logging

import httpx

from config import TAUTULLI_KEY, TAUTULLI_URL

log = logging.getLogger(__name__)


class TautulliError(RuntimeError):
    """Raised when Tautulli answers with an API error."""


def configured() -> bool:
    """Return True when both the API URL and key are set."""
    return bool(TAUTULLI_URL and TAUTULLI_KEY)


def _headers() -> dict[str, str]:
    """Return auth headers; the key travels only here so URLs stay log-safe."""
    return {"X-Api-Key": TAUTULLI_KEY}


async def command(client: httpx.AsyncClient, name: str, **params) -> dict:
    """Call Tautulli command NAME and return its response.data."""
    response = await client.get(
        f"{TAUTULLI_URL}/api/v2",
        params={"cmd": name, **params},
        headers=_headers(),
    )
    response.raise_for_status()
    payload = response.json().get("response") or {}
    if payload.get("result") != "success":
        raise TautulliError(payload.get("message") or f"Tautulli command {name} failed")
    return payload.get("data") or {}


async def image(client: httpx.AsyncClient, rating_key: str, width: int, height: int) -> bytes | None:
    """Download a JPEG poster via pms_image_proxy, or None if there is none."""
    response = await client.get(
        f"{TAUTULLI_URL}/api/v2",
        params={
            "cmd": "pms_image_proxy",
            "rating_key": rating_key,
            "width": width,
            "height": height,
            "img_format": "jpg",
        },
        headers=_headers(),
    )
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if response.status_code != 200 or content_type != "image/jpeg":
        log.warning(
            "No poster for rating key %s: HTTP %s, content type %s",
            rating_key, response.status_code, content_type or "(missing)")
        return None
    if not response.content:
        log.warning(
            "No poster for rating key %s: HTTP %s, content type %s (empty body)",
            rating_key, response.status_code, content_type or "(missing)")
        return None
    return response.content
