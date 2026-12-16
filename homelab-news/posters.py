"""Attach the lead addition's Plex poster to the library card.

Posters are fetched from Tautulli's ``pms_image_proxy`` and cached under
``IMAGE_DIR/posters`` keyed by Plex rating key, so later cycles reuse a
downloaded image without contacting Tautulli.  An unresolved episode lead may
use its series' poster from a resolved sibling addition in the same series;
a different series' or movie's poster is never reused.  The producer never
raises: an unresolved lead addition or an unreachable server leaves the card
text-only instead of showing an older title's poster.
"""

import hashlib
import logging
import os

import httpx

from config import IMAGE_DIR, MEDIA_LINKS_FILE
from homelab_news import tautulli
from storage import load_json, save_bytes

log = logging.getLogger(__name__)

LIBRARY_SOURCE = "seerr-library-additions"
POSTER_WIDTH = 512
POSTER_HEIGHT = 768


def _media_type(event: dict, cached: dict | None) -> str:
    """Return EVENT's media type, falling back to the cached entry's."""
    media_type = str((event.get("media") or {}).get("mediaType") or "").strip().lower()
    if not media_type and isinstance(cached, dict):
        media_type = str(cached.get("media_type") or "").strip().lower()
    return media_type


def _poster_target(event: dict, cache: dict) -> str:
    """Return the Plex rating key whose poster represents EVENT, or "".

    The event's own keys win; otherwise the link cache supplies them.  An
    episode uses its series' key so the poster shows the series, not a frame.
    """
    if event.get("rating_key"):
        key = str(event.get("rating_key")).strip()
        if _media_type(event, None) == "episode":
            key = str(event.get("series_rating_key") or "").strip()
        return key

    cached = cache.get(str(event.get("subject") or "").strip().casefold())
    if not isinstance(cached, dict) or cached.get("source") != "plex":
        return ""
    if _media_type(event, cached) == "episode":
        return str(cached.get("series_rating_key") or "").strip()
    return str(cached.get("rating_key") or "").strip()


def _is_addition(event: dict) -> bool:
    """Return True when EVENT reports media becoming available or imported."""
    event_type = " ".join((
        str(event.get("notification_type", "")),
        str(event.get("event", "")),
    )).lower()
    return "available" in event_type or "imported" in event_type


def _lead_event(media_events: list[dict]) -> dict | None:
    """Return the addition that heads the library card, or None."""
    for event in media_events:
        if not _is_addition(event):
            continue
        if str(event.get("subject") or "").strip():
            return event
    return None


def _series_poster_target(event: dict, media_events: list[dict],
                          cache: dict) -> str:
    """Return a same-series sibling's poster key for an unresolved episode lead.

    Only resolved addition siblings of the same series (matching casefolded
    ``lookup_title``) qualify; a different series' or movie's poster is never
    reused.  Return "" when none match.
    """
    if _media_type(event, None) != "episode":
        return ""
    title = str(event.get("lookup_title") or "").strip().casefold()
    if not title:
        return ""
    for other in media_events:
        if other is event or not _is_addition(other):
            continue
        if _media_type(other, None) != "episode":
            continue
        if str(other.get("lookup_title") or "").strip().casefold() != title:
            continue
        rating_key = _poster_target(other, cache)
        if rating_key:
            return rating_key
    return ""


def _poster_alt(event: dict) -> str:
    """Return the card's alt text: an episode names its series, else the subject."""
    media_type = str((event.get("media") or {}).get("mediaType") or "").lower()
    if media_type == "episode":
        title = str(event.get("lookup_title") or event.get("subject") or "").strip()
    else:
        title = str(event.get("subject") or "").strip()
    return f"Poster: {title}"


def _poster_name(rating_key: str) -> str:
    """Return the cache filename for RATING_KEY."""
    digest = hashlib.sha256(("plex:" + rating_key).encode("utf-8")).hexdigest()[:20]
    return digest + ".jpg"


async def _fetch_poster(client: httpx.AsyncClient, rating_key: str) -> bytes | None:
    """Download RATING_KEY's poster as JPEG, or None if there is none."""
    return await tautulli.image(client, rating_key, POSTER_WIDTH, POSTER_HEIGHT)


async def attach_poster(articles: list[dict], media_events: list[dict]) -> None:
    """Attach one cached-or-fetched Plex poster to the library card.

    An unresolved episode lead may fall back to the same series' poster from a
    resolved sibling addition; a different series' or movie's poster is never
    reused.  Never raises: failures are logged and leave the card unchanged.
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

    event = _lead_event(media_events)
    if event is None:
        return
    cache = load_json(MEDIA_LINKS_FILE) or {}
    if not isinstance(cache, dict):
        cache = {}
    rating_key = _poster_target(event, cache)
    if not rating_key:
        rating_key = _series_poster_target(event, media_events, cache)
    if not rating_key:
        # No poster for the lead addition: an older title's poster would
        # misrepresent the card, so leave it text-only.
        return

    poster_dir = os.path.join(IMAGE_DIR, "posters")
    name = _poster_name(rating_key)
    path = os.path.join(poster_dir, name)
    if not os.path.isfile(path):
        if not tautulli.configured():
            return
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                image = await _fetch_poster(client, rating_key)
            except httpx.TransportError as error:
                log.warning("Tautulli unreachable; leaving the library card text-only: %s", error)
                return
        if image is None:
            return
        if not save_bytes(path, image):
            log.warning("Could not save poster %s; leaving the library card text-only", name)
            return
    card["image"] = f"/images/posters/{name}"
    card["image_alt"] = _poster_alt(event)
