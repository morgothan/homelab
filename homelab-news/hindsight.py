"""Hindsight memory-bank integration.

Best-effort recall and retain calls used to give LLM prompts relevant past
homelab-news context. Every function degrades gracefully to a no-op when
Hindsight is unconfigured or unreachable.
"""

import asyncio
import hashlib
import logging
import re
import time
from datetime import datetime

import httpx
from privacy import redact_data, redact_text

from config import HINDSIGHT_BANK, HINDSIGHT_TIMEOUT, HINDSIGHT_URL
from llm import _sanitize_for_llm, _truncate_to_token_limit

log = logging.getLogger(__name__)

# Hindsight's /recall endpoint rejects queries over HINDSIGHT_API_RECALL_MAX_QUERY_TOKENS
# cl100k tokens (server default 500) with a 400. Stay comfortably under that rather
# than relying on a character count, which is only a rough proxy for token count.
HINDSIGHT_RECALL_MAX_QUERY_TOKENS = 480


async def hindsight_recall(query: str, max_tokens: int = 600) -> str:
    """Recall relevant past homelab-news memories for use as LLM context.

    Best-effort — returns "" if Hindsight is unconfigured or unreachable so
    callers can always fall back to no recall.
    """
    if not HINDSIGHT_URL or not query:
        return ""
    try:
        async with httpx.AsyncClient(timeout=HINDSIGHT_TIMEOUT) as client:
            resp = await client.post(
                f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories/recall",
                json={
                    "query": _truncate_to_token_limit(
                        _sanitize_for_llm(query, max_len=6000), HINDSIGHT_RECALL_MAX_QUERY_TOKENS
                    ),
                    "budget": "low",
                    "max_tokens": max_tokens,
                },
            )
            if resp.status_code == 400:
                log.warning("Hindsight rejected recall request (HTTP 400)")
            resp.raise_for_status()
            results = resp.json().get("results", [])
            return redact_text("\n".join(f"- {r['text']}" for r in results if r.get("text")))
    except Exception as e:
        log.warning("Hindsight recall failed: %s: %r", type(e).__name__, e)
        return ""


_TARGETED_RECALL_CACHE: dict[str, tuple[float, str]] = {}


async def hindsight_targeted_recall(queries: list[str]) -> str:
    """Recall focused service history with a six-hour in-process query cache."""
    selected = list(dict.fromkeys(query for query in queries if query))[:2]
    if not selected:
        return ""

    async def _one(query: str) -> str:
        cached = _TARGETED_RECALL_CACHE.get(query)
        if cached and time.time() - cached[0] < 6 * 3600:
            return cached[1]
        result = await hindsight_recall(query, max_tokens=500)
        if result:
            _TARGETED_RECALL_CACHE[query] = (time.time(), result)
        return result

    results = await asyncio.gather(*(_one(query) for query in selected))
    return "\n".join(result for result in results if result)


async def hindsight_retain_newspaper(date_str: str, articles: list[dict]) -> None:
    """Fire-and-forget: store a day's newspaper articles as memories for future recall."""
    if not HINDSIGHT_URL or not articles:
        return
    items = [
        {
            "content":     f"Homelab News on {date_str}: {a['headline']}. {a['blurb']}",
            "context":     f"{a.get('section', 'City Hall')} | archived edition {date_str}",
            "document_id": f"newspaper_{date_str}_{i}",
            "timestamp":   f"{date_str}T12:00:00Z",
        }
        for i, a in enumerate(articles)
    ]
    try:
        async with httpx.AsyncClient(timeout=HINDSIGHT_TIMEOUT) as client:
            resp = await client.post(
                f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories",
                json={"items": redact_data(items), "async": True},
            )
            resp.raise_for_status()
    except Exception as e:
        log.warning("Hindsight retain failed for %s: %s", date_str, e)


# Stable fallback when a report carries no usable investigated_at.
_INVESTIGATION_TIMESTAMP_FALLBACK = "1970-01-01T00:00:00Z"


def _investigation_timestamp(report: dict) -> str:
    """Return report['investigated_at'] if present and parseable, else a stable fallback."""
    raw = report.get("investigated_at")
    if not raw:
        return _INVESTIGATION_TIMESTAMP_FALLBACK
    try:
        datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return _INVESTIGATION_TIMESTAMP_FALLBACK
    return str(raw)


def investigation_document_id(report: dict) -> str:
    """One Hindsight document per story per month.

    Report ids hash headline + blurb, and blurbs carry live counts, so every
    re-investigation of a recurring story got a new id and Hindsight kept every copy
    (one story had 116). Hindsight upserts on document_id, so keying on the headline's
    word set (bare numbers/percentages dropped, order ignored) plus the month makes a
    re-run replace that month's copy while earlier months stay as history.
    """
    words = sorted({w for w in re.findall(r"[a-z0-9%]+", str(report.get("headline", "")).lower())
                    if not re.fullmatch(r"[\d%]+", w)})
    digest = hashlib.sha256(" ".join(words).encode()).hexdigest()[:16]
    return f"investigation_{_investigation_timestamp(report)[:7]}_{digest}"


async def hindsight_retain_investigations(reports: list[dict]) -> None:
    """Fire-and-forget: store investigation reports as memories for future recall."""
    if not HINDSIGHT_URL or not reports:
        return
    by_doc = {  # last report wins when one batch holds two runs of the same story
        investigation_document_id(r): {
            "content": f"Investigation ({r.get('confidence', 'low')}): {r['headline']}. "
                       f"{r.get('finding', '')} — impact: {r.get('impact', '')}",
            "context": f"Investigation Desk | {r['headline']}",
            "document_id": investigation_document_id(r),
            "timestamp": _investigation_timestamp(r),
        }
        for r in reports
    }
    items = list(by_doc.values())
    try:
        async with httpx.AsyncClient(timeout=HINDSIGHT_TIMEOUT) as client:
            resp = await client.post(
                f"{HINDSIGHT_URL}/v1/default/banks/{HINDSIGHT_BANK}/memories",
                json={"items": redact_data(items), "async": True},
            )
            resp.raise_for_status()
    except Exception as e:
        log.warning("Hindsight retain investigations failed: %s: %r", type(e).__name__, e)
