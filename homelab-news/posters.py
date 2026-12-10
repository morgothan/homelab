"""Attach the lead addition's Jellyfin poster to the library card.

Posters are cached under ``IMAGE_DIR/posters`` keyed by the Jellyfin item id, so
later cycles reuse a downloaded image without contacting Jellyfin.  The producer
never raises: an unresolved lead addition or an unreachable server leaves the
card text-only instead of showing an older title's poster.
"""

import hashlib
import logging
import os

import httpx

from config import IMAGE_DIR, JELLYFIN_KEY, JELLYFIN_URL, MEDIA_LINKS_FILE
from homelab_news.jellyfin import authorization_headers as jellyfin_auth_headers
from storage import load_json, save_bytes

log = logging.getLogger(__name__)

LIBRARY_SOURCE = "seerr-library-additions"
POSTER_MAX_WIDTH = 512
POSTER_QUALITY = 90


def _item_id(event: dict, cache: dict) -> str:
    """Return the Jellyfin item id for EVENT, consulting the link cache."""
    item_id = str(event.get("item_id") or "").strip()
    if item_id:
        return item_id
    subject = str(event.get("subject") or "").strip().casefold()
    if not subject:
        return ""
    cached = cache.get(subject)
    if isinstance(cached, dict):
        return str(cached.get("item_id") or "").strip()
    return ""


def _lead_event(media_events: list[dict]) -> dict | None:
    """Return the addition that heads the library card, or None."""
    for event in media_events:
        event_type = " ".join((
            str(event.get("notification_type", "")),
            str(event.get("event", "")),
        )).lower()
        if "available" not in event_type and "imported" not in event_type:
            continue
        if str(event.get("subject") or "").strip():
            return event
    return None


def _poster_alt(event: dict) -> str:
    """Return the card's alt text: an episode names its series, else the subject."""
    media_type = str((event.get("media") or {}).get("mediaType") or "").lower()
    if media_type == "episode":
        title = str(event.get("lookup_title") or event.get("subject") or "").strip()
    else:
        title = str(event.get("subject") or "").strip()
    return f"Poster: {title}"


def _poster_name(item_id: str) -> str:
    """Return the cache filename for ITEM_ID."""
    return hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:20] + ".jpg"


async def _fetch_poster(client: httpx.AsyncClient, item_id: str) -> bytes | None:
    """Download ITEM_ID's poster (an episode uses its series'), or None if unusable.

    Raises httpx.TransportError when Jellyfin cannot be reached.
    """
    headers = jellyfin_auth_headers(JELLYFIN_KEY)
    response = await client.get(
        f"{JELLYFIN_URL}/Items", params={"Ids": item_id}, headers=headers)
    if response.status_code != 200:
        log.warning("Jellyfin item lookup for %s returned HTTP %s", item_id, response.status_code)
        return None
    try:
        payload = response.json()
    except ValueError:
        log.warning("Jellyfin item lookup for %s returned invalid JSON", item_id)
        return None
    items = payload.get("Items") if isinstance(payload, dict) else None
    item = items[0] if isinstance(items, list) and items else None
    if not isinstance(item, dict):
        log.warning("Jellyfin item %s not found; trying the next addition", item_id)
        return None

    target = item_id
    if str(item.get("Type") or "").lower() == "episode":
        target = str(item.get("SeriesId") or "").strip() or item_id
    image = await client.get(
        f"{JELLYFIN_URL}/Items/{target}/Images/Primary",
        params={"maxWidth": POSTER_MAX_WIDTH, "quality": POSTER_QUALITY}, headers=headers)
    content_type = image.headers.get("content-type", "").lower()
    if image.status_code != 200 or not content_type.startswith("image/") or not image.content:
        log.warning("Jellyfin poster for item %s was unusable (HTTP %s, %s)",
                    target, image.status_code, content_type or "no content type")
        return None
    return image.content


async def attach_poster(articles: list[dict], media_events: list[dict]) -> None:
    """Attach one cached-or-fetched Jellyfin poster to the library card.

    Never raises: failures are logged and leave the card unchanged.
    """
    try:
        await _attach_poster(articles, media_events)
    except Exception as error:  # noqa: BLE001 — a producer must not break the cycle
        log.warning("Poster attach failed: %s", error)


async def _attach_poster(articles: list[dict], media_events: list[dict]) -> None:
    card = next((article for article in articles
                 if article.get("source") == LIBRARY_SOURCE), None)
    if card is None or card.get("image"):
        return
    if not JELLYFIN_URL or not JELLYFIN_KEY:
        return

    event = _lead_event(media_events)
    if event is None:
        return
    cache = load_json(MEDIA_LINKS_FILE) or {}
    if not isinstance(cache, dict):
        cache = {}
    item_id = _item_id(event, cache)
    if not item_id:
        # No poster for the lead addition: an older title's poster would
        # misrepresent the card, so leave it text-only.
        return

    poster_dir = os.path.join(IMAGE_DIR, "posters")
    name = _poster_name(item_id)
    path = os.path.join(poster_dir, name)
    if not os.path.isfile(path):
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                image = await _fetch_poster(client, item_id)
            except httpx.TransportError as error:
                log.warning("Jellyfin unreachable; leaving the library card text-only: %s", error)
                return
        if image is None:
            return
        if not save_bytes(path, image):
            log.warning("Could not save poster %s; leaving the library card text-only", name)
            return
    card["image"] = f"/images/posters/{name}"
    card["image_alt"] = _poster_alt(event)
