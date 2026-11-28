"""Helpers shared by the reader API modules.

Kept free of ``web`` imports so the routers can use it without a cycle.
"""

from datetime import date as calendar_date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import storage
from privacy import redact_data

# Edition dates follow the newsroom calendar (Eastern time), not UTC, so an
# evening edition built after midnight UTC keeps its local publication date.
ET = ZoneInfo("America/New_York")


def load_redacted(path: str) -> Any:
    """Load JSON from PATH with credential redaction applied."""
    return redact_data(storage.load_json(path))


def valid_date(value: object) -> bool:
    """Return True when VALUE is a strict ``YYYY-MM-DD`` calendar date."""
    if not isinstance(value, str):
        return False
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        return False
    try:
        calendar_date.fromisoformat(value)
    except ValueError:
        return False
    return True


def eastern_date(built_at: str) -> str:
    """Return the Eastern calendar date of an ISO build timestamp, or ``""``."""
    try:
        moment = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ET).strftime("%Y-%m-%d")


def record_date(record: dict) -> str:
    """Return the edition date from a record: its date, else its build time in ET, else today."""
    candidate = text(record.get("date"))
    if valid_date(candidate):
        return candidate
    converted = eastern_date(text(record.get("built_at")))
    if valid_date(converted):
        return converted
    return datetime.now(ET).strftime("%Y-%m-%d")


def cache_headers(max_age: int | None) -> dict[str, str]:
    if max_age is None:
        return {"Cache-Control": "no-store"}
    return {"Cache-Control": f"max-age={max_age}"}


def clamp(value: object, minimum: int, maximum: int) -> int:
    """Return VALUE as an int within [MINIMUM, MAXIMUM]; non-int input gives MINIMUM."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = minimum
    return max(minimum, min(number, maximum))


def offset(value: object) -> int:
    """Return VALUE as a non-negative page offset."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def text(value) -> str:
    return "" if value is None else str(value)


def clean(value, limit: int) -> str:
    """Return bounded single-line reader-facing text.

    None, False and empty containers become ""; numeric 0 stays "0".
    """
    if value is False or (not value and not isinstance(value, (int, float))):
        return ""
    return " ".join(text(value).split())[:limit]
