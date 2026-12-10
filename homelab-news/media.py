"""Media-domain operations and the hourly recent-media snapshot worker.

The first half of this module is the portable media domain: Seerr event loading,
Radarr/Sonarr/Tautulli recent-media discovery, library-addition article assembly,
and Plex link resolution. The second half is the supervisord ``media`` worker
that refreshes the Entertainment page's recent-media snapshot once per hour.
"""

import asyncio
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from config import (
    MEDIA_EVENTS_FILE, MEDIA_LINKS_FILE, PLEX_WEB_URL, RADARR_API_KEY, RADARR_URL,
    RECENT_MEDIA_FILE, SEERR_SETTINGS_FILE, SONARR_API_KEY, SONARR_URL,
)
from homelab_news import tautulli
from storage import load_json, save_json
from runtime import configure_logging

log = logging.getLogger(__name__)

_YEAR_SUFFIX = re.compile(r"^(?P<title>.+?)\s*\((?P<year>\d{4})\)\s*$")


def _split_year(title: str) -> tuple[str, Optional[int]]:
    """Split a trailing four-digit year from a series or movie title.

    Sonarr includes the year in a series title ("Scrubs (2026)") while the
    library names the series itself ("Scrubs").  A parenthesised non-year
    qualifier such as "Euphoria (US)" is part of the name and stays intact.
    """
    match = _YEAR_SUFFIX.fullmatch(title.strip())
    if not match:
        return title.strip(), None
    return match.group("title").strip(), int(match.group("year"))


def _int_or_none(value: object) -> Optional[int]:
    """Convert a Tautulli number string to int, treating junk as unknown."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def load_media_events(since: datetime) -> list[dict]:
    """Return Seerr webhook events received within the requested news window."""
    events = load_json(MEDIA_EVENTS_FILE) or []
    since_utc = since.astimezone(timezone.utc)
    recent: list[dict] = []
    for event in events:
        try:
            received = datetime.fromisoformat(event["received_at"].replace("Z", "+00:00"))
            if received.tzinfo is None:
                received = received.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        if received >= since_utc:
            recent.append(event)
    return recent


async def _fetch_recent_tautulli_media(since: datetime) -> list[dict]:
    """Query Plex through Tautulli as the fallback media source.

    Seerr availability notifications do not cover new episodes, direct imports,
    or items Seerr already considered available. Plex's added_at is the
    authoritative timestamp for when an item entered the library.
    """
    if not tautulli.configured():
        return load_media_events(since)

    since_ts = int(since.astimezone(timezone.utc).timestamp())
    now_ts = int(datetime.now(timezone.utc).timestamp())

    def wanted(row: dict) -> bool:
        added = _int_or_none(row.get("added_at"))
        return added is not None and since_ts <= added <= now_ts

    events: dict[str, dict] = {}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            status = await tautulli.command(client, "server_status")
            if status.get("connected") is not True:
                log.warning("Tautulli cannot reach Plex; using Seerr events")
                return load_media_events(since)

            async def episodes_for(season_key: str) -> list[dict]:
                data = await tautulli.command(
                    client, "get_children_metadata",
                    rating_key=season_key, media_type="season",
                )
                return data.get("children_list") or []

            info = await tautulli.command(client, "get_server_info")
            machine_id = str(info.get("pms_identifier") or "")
            movies = (await tautulli.command(
                client, "get_recently_added", media_type="movie", count=500,
            )).get("recently_added") or []
            shows = (await tautulli.command(
                client, "get_recently_added", media_type="show", count=50,
            )).get("recently_added") or []

            for row in movies:
                if not wanted(row):
                    continue
                rating_key = str(row.get("rating_key") or "")
                if not rating_key or rating_key in events:
                    continue
                title = str(row.get("title") or "Untitled").strip()
                year = _int_or_none(row.get("year"))
                events[rating_key] = {
                    "received_at": datetime.fromtimestamp(
                        int(row["added_at"]), timezone.utc).isoformat(),
                    "notification_type": "MEDIA_AVAILABLE",
                    "event": "Plex Library Item Added",
                    "subject": f"{title} ({year})" if year is not None else title,
                    "lookup_title": title,
                    "rating_key": rating_key,
                    "series_rating_key": "",
                    "machine_id": machine_id,
                    "media": {"mediaType": "movie"},
                }

            def add_episode(episode: dict) -> None:
                if not wanted(episode):
                    return
                episode_key = str(episode.get("rating_key") or "")
                if not episode_key or episode_key in events:
                    return
                series = str(
                    episode.get("grandparent_title") or "Unknown series"
                ).strip()
                title = str(episode.get("title") or "Untitled").strip()
                season_no = _int_or_none(episode.get("parent_media_index"))
                episode_no = _int_or_none(episode.get("media_index"))
                code = ""
                if season_no is not None and episode_no is not None:
                    code = f" S{season_no:02d}E{episode_no:02d}"
                events[episode_key] = {
                    "received_at": datetime.fromtimestamp(
                        int(episode["added_at"]), timezone.utc).isoformat(),
                    "notification_type": "MEDIA_AVAILABLE",
                    "event": "Plex Library Item Added",
                    "subject": f"{series}{code} — {title}",
                    "lookup_title": series,
                    "rating_key": episode_key,
                    "series_rating_key": str(
                        episode.get("grandparent_rating_key") or ""),
                    "machine_id": machine_id,
                    "media": {"mediaType": "episode"},
                }

            for row in shows:
                if not wanted(row):
                    continue
                row_key = str(row.get("rating_key") or "")
                if not row_key:
                    continue
                media_type = str(row.get("media_type") or "").lower()
                if media_type == "episode":
                    add_episode(row)
                    continue
                if media_type == "season":
                    season_keys = [row_key]
                else:
                    seasons = (await tautulli.command(
                        client, "get_children_metadata",
                        rating_key=row_key, media_type="show",
                    )).get("children_list") or []
                    season_keys = [
                        str(season.get("rating_key") or "")
                        for season in seasons if season.get("rating_key")
                    ]
                # A season row without a rating_key is Plex's "All episodes"
                # container; its children cannot be fetched, so it is skipped.
                for season_key in season_keys:
                    for episode in await episodes_for(season_key):
                        add_episode(episode)
    except Exception as e:
        log.warning("Recent Tautulli media query failed; using Seerr events: %s", e)
        return load_media_events(since)

    return sorted(
        events.values(),
        key=lambda event: str(event.get("received_at") or ""),
        reverse=True,
    )


async def _fetch_arr_history(
    base_url: str, api_key: str, since: datetime, kind: str,
) -> list[dict]:
    """Return non-upgrade import records from one Radarr/Sonarr history."""
    since_utc = since.astimezone(timezone.utc)
    records: list[dict] = []
    page = 1
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params = {
                "page": page,
                "pageSize": 500,
                "sortKey": "date",
                "sortDirection": "descending",
            }
            if kind == "movie":
                params["includeMovie"] = "true"
            else:
                params["includeSeries"] = "true"
                params["includeEpisode"] = "true"
            response = await client.get(
                f"{base_url}/api/v3/history",
                headers={"X-Api-Key": api_key},
                params=params,
            )
            response.raise_for_status()
            batch = response.json().get("records", [])
            if not batch:
                break
            reached_window_start = False
            for record in batch:
                try:
                    event_date = datetime.fromisoformat(
                        str(record["date"]).replace("Z", "+00:00")
                    )
                    if event_date.tzinfo is None:
                        event_date = event_date.replace(tzinfo=timezone.utc)
                except (KeyError, TypeError, ValueError):
                    continue
                if event_date < since_utc:
                    reached_window_start = True
                    continue
                records.append(record)
            if reached_window_start or len(batch) < 500:
                break
            page += 1

    id_key = "movieId" if kind == "movie" else "episodeId"
    delete_type = "movieFileDeleted" if kind == "movie" else "episodeFileDeleted"
    upgrades = {
        (record.get(id_key), record.get("date"))
        for record in records
        if record.get("eventType") == delete_type
        and str((record.get("data") or {}).get("reason", "")).lower() == "upgrade"
    }

    # History is newest first. Replacing a value as we iterate leaves the first
    # genuine import in the window when duplicate/redownload events exist.
    additions: dict[object, dict] = {}
    for record in records:
        if record.get("eventType") != "downloadFolderImported":
            continue
        identity = record.get(id_key)
        if not identity or (identity, record.get("date")) in upgrades:
            continue
        if kind == "movie":
            movie = record.get("movie") or {}
            title = str(movie.get("title") or record.get("sourceTitle") or "Untitled").strip()
            year = movie.get("year")
            subject = f"{title} ({year})" if isinstance(year, int) else title
            lookup_title = title
        else:
            series = record.get("series") or {}
            episode = record.get("episode") or {}
            series_title = str(series.get("title") or "Unknown series").strip()
            episode_title = str(episode.get("title") or record.get("sourceTitle") or "Untitled").strip()
            season = episode.get("seasonNumber")
            number = episode.get("episodeNumber")
            code = f" S{season:02d}E{number:02d}" if isinstance(season, int) and isinstance(number, int) else ""
            subject = f"{series_title}{code} — {episode_title}"
            lookup_title = series_title
        additions[identity] = {
            "received_at": record.get("date"),
            "notification_type": "MEDIA_AVAILABLE",
            "event": f"{kind.title()} Download Imported",
            "subject": subject,
            "lookup_title": lookup_title,
            "media": {"mediaType": kind},
        }
    return list(additions.values())


async def fetch_recent_media(since: datetime) -> list[dict]:
    """Return genuinely new Radarr/Sonarr imports, with safe fallbacks."""
    radarr_url, radarr_key = RADARR_URL, RADARR_API_KEY
    sonarr_url, sonarr_key = SONARR_URL, SONARR_API_KEY
    if SEERR_SETTINGS_FILE and (not radarr_key or not sonarr_key):
        settings = load_json(SEERR_SETTINGS_FILE) or {}
        for kind in ("radarr", "sonarr"):
            entries = settings.get(kind) or []
            if not entries or not isinstance(entries[0], dict):
                continue
            config = entries[0]
            scheme = "https" if config.get("useSsl") else "http"
            base = str(config.get("baseUrl") or "").strip("/")
            url = f'{scheme}://{config.get("hostname")}:{config.get("port")}'
            if base:
                url += f"/{base}"
            if kind == "radarr" and not radarr_key:
                radarr_url, radarr_key = url, str(config.get("apiKey") or "")
            elif kind == "sonarr" and not sonarr_key:
                sonarr_url, sonarr_key = url, str(config.get("apiKey") or "")
    sources = []
    if radarr_url and radarr_key:
        sources.append(_fetch_arr_history(radarr_url, radarr_key, since, "movie"))
    if sonarr_url and sonarr_key:
        sources.append(_fetch_arr_history(sonarr_url, sonarr_key, since, "episode"))
    if not sources:
        return await _fetch_recent_tautulli_media(since)

    results = await asyncio.gather(*sources, return_exceptions=True)
    events: list[dict] = []
    for result in results:
        if isinstance(result, Exception):
            log.warning("Radarr/Sonarr history query failed: %s", result)
        else:
            events.extend(result)
    if not events and all(isinstance(result, Exception) for result in results):
        return await _fetch_recent_tautulli_media(since)
    return sorted(events, key=lambda event: str(event.get("received_at") or ""), reverse=True)


def build_library_additions_article(media_events: list[dict]) -> Optional[dict]:
    """Build one deterministic Arts & Entertainment story from availability events."""
    titles = library_addition_titles(media_events)
    if not titles:
        return None

    count = len(titles)
    summaries = library_addition_summaries(media_events)
    return {
        "headline": f"{count} New Library Addition{'s' if count != 1 else ''}",
        "blurb": "Now available: " + "; ".join(summaries) + ".",
        "media_additions": summaries,
        "section": "Arts & Entertainment",
        "source": "seerr-library-additions",
    }


def library_addition_titles(media_events: list[dict]) -> list[str]:
    """Return unique titles from Seerr availability events, in arrival order."""
    titles: list[str] = []
    seen: set[str] = set()
    for event in media_events:
        event_type = " ".join((
            str(event.get("notification_type", "")),
            str(event.get("event", "")),
        )).lower()
        if "available" not in event_type and "imported" not in event_type:
            continue
        title = str(event.get("subject", "")).strip()
        if not title or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        titles.append(title)
    return titles


def library_addition_summaries(media_events: list[dict]) -> list[str]:
    """Compact multiple episode additions from one series for bulletin cards."""
    entries: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for event in media_events:
        event_type = " ".join((
            str(event.get("notification_type", "")),
            str(event.get("event", "")),
        )).lower()
        if "available" not in event_type and "imported" not in event_type:
            continue
        title = str(event.get("subject") or "").strip()
        if not title or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        media_type = str((event.get("media") or {}).get("mediaType") or "").lower()
        series = str(event.get("lookup_title") or "").strip()
        entries.append((title, series, media_type == "episode" and bool(series)))

    episode_counts: dict[str, int] = defaultdict(int)
    for _, series, is_episode in entries:
        if is_episode:
            key = series.casefold()
            episode_counts[key] += 1

    summaries: list[str] = []
    emitted_series: set[str] = set()
    for title, series, is_episode in entries:
        if not is_episode:
            summaries.append(title)
            continue
        key = series.casefold()
        if key in emitted_series:
            continue
        emitted_series.add(key)
        count = episode_counts[key]
        summaries.append(
            f"{count} new episodes of {series}" if count > 1 else title
        )
    return summaries


def _plex_cache_entry(
    rating_key: str, series_rating_key: str, machine_id: str, media_type: str,
) -> dict:
    """Build one cached Plex link entry for a resolved media item."""
    return {
        "source": "plex",
        "rating_key": rating_key,
        "series_rating_key": series_rating_key,
        "machine_id": machine_id,
        "media_type": media_type,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
    }


def _plex_metadata_url(machine_id: str, rating_key: str) -> str:
    """Return the Plex Web details URL for one metadata rating_key."""
    return (
        f"{PLEX_WEB_URL}/index.html#!/server/{machine_id}/details"
        f"?key=%2Flibrary%2Fmetadata%2F{rating_key}"
    )


def _plex_cache_matches(entry: object) -> bool:
    """Return True when a cached entry is a usable Plex link."""
    return (
        isinstance(entry, dict)
        and entry.get("source") == "plex"
        and bool(entry.get("rating_key"))
        and bool(entry.get("machine_id"))
    )


def _pick_plex_show(
    rows: list[dict], source_title: str, stripped: str, year: Optional[int],
) -> Optional[dict]:
    """Pick exactly one show row, exact title first then stripped title + year."""
    exact = [
        row for row in rows
        if row.get("rating_key")
        and str(row.get("title") or "").strip().casefold()
        == source_title.casefold()
    ]
    if exact:
        return exact[0] if len(exact) == 1 else None
    matches: list[dict] = []
    for row in rows:
        if not row.get("rating_key"):
            continue
        row_title, row_year = _split_year(str(row.get("title") or ""))
        if row_title.casefold() != stripped.casefold():
            continue
        if year is None:
            if row_year is not None:
                continue
        elif _int_or_none(row.get("year")) != year:
            continue
        matches.append(row)
    return matches[0] if len(matches) == 1 else None


def _pick_plex_movie(
    rows: list[dict], title: str, year: Optional[int],
) -> Optional[dict]:
    """Pick exactly one movie row matching title and (when known) year."""
    matches: list[dict] = []
    for row in rows:
        if not row.get("rating_key"):
            continue
        row_title, _ = _split_year(str(row.get("title") or ""))
        if row_title.casefold() != title.casefold():
            continue
        if year is not None and _int_or_none(row.get("year")) != year:
            continue
        matches.append(row)
    return matches[0] if len(matches) == 1 else None


async def resolve_plex_links(media_events: list[dict]) -> dict[str, str]:
    """Resolve availability-event titles to cached Plex Web detail URLs."""
    titles = library_addition_titles(media_events)
    if not titles:
        return {}
    if not PLEX_WEB_URL:
        log.warning("PLEX_WEB_URL is unset; media links left unresolved")
        return {}

    cache = load_json(MEDIA_LINKS_FILE) or {}
    if not isinstance(cache, dict):
        cache = {}
    links: dict[str, str] = {}
    dirty = False
    unresolved: list[str] = []
    events_by_title = {
        str(event.get("subject") or "").strip(): event for event in media_events
    }
    for title in titles:
        event = events_by_title.get(title, {})
        if event.get("rating_key") and event.get("machine_id"):
            rating_key = str(event["rating_key"])
            machine_id = str(event["machine_id"])
            media_type = str(
                (event.get("media") or {}).get("mediaType") or "")
            cache[title.casefold()] = _plex_cache_entry(
                rating_key,
                str(event.get("series_rating_key") or ""),
                machine_id,
                media_type,
            )
            links[title] = _plex_metadata_url(machine_id, rating_key)
            dirty = True
            continue
        cached = cache.get(title.casefold())
        if _plex_cache_matches(cached):
            links[title] = _plex_metadata_url(
                str(cached["machine_id"]), str(cached["rating_key"]))
        else:
            unresolved.append(title)

    if unresolved:
        if not tautulli.configured():
            log.warning("Tautulli not configured; %d media titles unresolved",
                        len(unresolved))
        else:
            machine_id = ""
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    info = await tautulli.command(client, "get_server_info")
                    machine_id = str(info.get("pms_identifier") or "")
                    if not machine_id:
                        log.warning("Tautulli server info has no pms_identifier")

                    searches: dict[str, dict] = {}
                    seasons_by_show: dict[str, list[dict]] = {}
                    episodes_by_season: dict[str, list[dict]] = {}

                    async def search(query: str) -> dict:
                        key = query.casefold()
                        if key not in searches:
                            data = await tautulli.command(
                                client, "search", query=query, limit=25)
                            searches[key] = data.get("results_list") or {}
                        return searches[key]

                    async def seasons_for(show_key: str) -> list[dict]:
                        if show_key not in seasons_by_show:
                            data = await tautulli.command(
                                client, "get_children_metadata",
                                rating_key=show_key, media_type="show")
                            seasons_by_show[show_key] = (
                                data.get("children_list") or [])
                        return seasons_by_show[show_key]

                    async def episodes_for(season_key: str) -> list[dict]:
                        if season_key not in episodes_by_season:
                            data = await tautulli.command(
                                client, "get_children_metadata",
                                rating_key=season_key, media_type="season")
                            episodes_by_season[season_key] = (
                                data.get("children_list") or [])
                        return episodes_by_season[season_key]

                    for subject in unresolved:
                        if not machine_id:
                            continue
                        try:
                            event = events_by_title.get(subject, {})
                            lookup_title = str(
                                event.get("lookup_title") or subject).strip()
                            episode_match = re.fullmatch(
                                r"(.+?)\s+S(\d+)E(\d+)\s+[—-]\s+(.+)",
                                subject, flags=re.IGNORECASE)
                            if episode_match:
                                source_title = episode_match.group(1).strip()
                                series_title, series_year = _split_year(
                                    source_title)
                                if series_year is None:
                                    _, series_year = _split_year(lookup_title)
                                expected_season = int(episode_match.group(2))
                                expected_episode = int(episode_match.group(3))
                                rows = await search(series_title)
                                show = _pick_plex_show(
                                    rows.get("show") or [],
                                    source_title, series_title, series_year)
                                if show is None:
                                    log.info(
                                        "Plex show unresolved or ambiguous for %r",
                                        subject)
                                    continue
                                show_key = str(show["rating_key"])
                                season = next((
                                    row for row in await seasons_for(show_key)
                                    if row.get("rating_key")
                                    and _int_or_none(row.get("media_index"))
                                    == expected_season
                                ), None)
                                if season is None:
                                    log.info(
                                        "Plex season S%d missing for %r",
                                        expected_season, subject)
                                    continue
                                season_key = str(season["rating_key"])
                                episode = next((
                                    row for row in await episodes_for(season_key)
                                    if row.get("rating_key")
                                    and _int_or_none(row.get("media_index"))
                                    == expected_episode
                                ), None)
                                if episode is None:
                                    log.info(
                                        "Plex episode E%d missing for %r",
                                        expected_episode, subject)
                                    continue
                                rating_key = str(episode["rating_key"])
                                series_rating_key = show_key
                                media_type = "episode"
                            else:
                                source_title, source_year = _split_year(
                                    lookup_title)
                                if source_year is None:
                                    _, source_year = _split_year(subject)
                                rows = await search(source_title)
                                media = event.get("media") or {}
                                declared = str(
                                    media.get("mediaType") or "").strip().lower()
                                if declared == "movie":
                                    kind = "movie"
                                elif declared in ("tv", "show", "series"):
                                    kind = "show"
                                else:
                                    event_name = str(
                                        event.get("event") or "").strip().lower()
                                    if event_name.startswith("movie "):
                                        kind = "movie"
                                    elif event_name.startswith("series "):
                                        kind = "show"
                                    else:
                                        kind = "unknown"

                                if kind == "movie":
                                    movie = _pick_plex_movie(
                                        rows.get("movie") or [],
                                        source_title, source_year)
                                    if movie is None:
                                        log.info(
                                            "Plex movie unresolved or ambiguous for %r",
                                            subject)
                                        continue
                                    rating_key = str(movie["rating_key"])
                                    series_rating_key = ""
                                    media_type = "movie"
                                elif kind == "show":
                                    show = _pick_plex_show(
                                        rows.get("show") or [],
                                        lookup_title, source_title,
                                        source_year)
                                    if show is None:
                                        log.info(
                                            "Plex show unresolved or ambiguous for %r",
                                            subject)
                                        continue
                                    rating_key = str(show["rating_key"])
                                    series_rating_key = ""
                                    media_type = "show"
                                else:
                                    movie = _pick_plex_movie(
                                        rows.get("movie") or [],
                                        source_title, source_year)
                                    show = _pick_plex_show(
                                        rows.get("show") or [],
                                        lookup_title, source_title,
                                        source_year)
                                    if movie is not None and show is not None:
                                        log.warning(
                                            "Plex link ambiguous for %r: both movie and show matched",
                                            subject)
                                        continue
                                    if show is not None:
                                        rating_key = str(show["rating_key"])
                                        series_rating_key = ""
                                        media_type = "show"
                                    elif movie is not None:
                                        rating_key = str(movie["rating_key"])
                                        series_rating_key = ""
                                        media_type = "movie"
                                    else:
                                        log.info(
                                            "Plex link unresolved for %r", subject)
                                        continue

                            cache[subject.casefold()] = _plex_cache_entry(
                                rating_key, series_rating_key, machine_id,
                                media_type)
                            links[subject] = _plex_metadata_url(
                                machine_id, rating_key)
                            dirty = True
                        except httpx.TransportError as e:
                            log.warning(
                                "Plex link resolution stopped for %r: %s",
                                subject, e)
                            break
                        except Exception as e:
                            log.warning(
                                "Plex link resolution failed for %r: %s",
                                subject, e)
                            continue
            except Exception as e:
                log.warning("Plex link resolution failed: %s", e)

    if dirty:
        save_json(MEDIA_LINKS_FILE, cache)
    return links


def merge_library_additions(articles: list[dict], media_events: list[dict]) -> list[dict]:
    """Replace the prior additions card and put the current one first in Arts."""
    merged = [a for a in articles if a.get("source") != "seerr-library-additions"]
    addition = build_library_additions_article(media_events)
    if addition:
        insert_at = next(
            (i for i, article in enumerate(merged)
             if article.get("section", "").strip() == "Arts & Entertainment"),
            len(merged),
        )
        merged.insert(insert_at, addition)
    return merged


# ── Hourly recent-media snapshot worker (supervisord: media) ──────────────────


async def refresh_recent_media() -> None:
    """Fetch the rolling seven-day list and atomically publish its snapshot."""
    started = datetime.now(timezone.utc)
    events = await fetch_recent_media(started - timedelta(days=7))
    links = await resolve_plex_links(events)
    save_json(RECENT_MEDIA_FILE, {
        "refreshed_at": datetime.now(timezone.utc).isoformat(),
        "media_events": events,
        "media_links": links,
    })
    log.info("Recent-media snapshot refreshed (%d items, %d links)",
             len(events), len(links))


def seconds_until_next_hour(now: datetime | None = None) -> float:
    """Return seconds until the next UTC hour boundary."""
    current = now or datetime.now(timezone.utc)
    next_hour = current.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return (next_hour - current).total_seconds()


async def main() -> None:
    from homelab_news.configuration import APP_SETTINGS

    if not APP_SETTINGS.features.media:
        log.info("Media feature disabled by configuration")
        await asyncio.Event().wait()
        return
    try:
        await refresh_recent_media()
    except Exception:
        log.exception("Initial recent-media refresh failed")

    while True:
        await asyncio.sleep(seconds_until_next_hour())
        try:
            await refresh_recent_media()
        except Exception:
            # Keep the last good snapshot available and try again next hour.
            log.exception("Recent-media refresh failed; retaining previous snapshot")


if __name__ == "__main__":
    configure_logging(__name__)
    asyncio.run(main())
