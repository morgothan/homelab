"""Attach SVG metric charts to the stories they are about.

Each chart covers the last 24 hours of one Prometheus metric and is written as a
single self-contained SVG under ``IMAGE_DIR/charts`` named after the edition and
the metric slug.  Files are redrawn every cycle (a chart must cover the 24 hours
ending when its story was written).  The producer never raises: a failed query
or write only leaves that story without an image.
"""

import logging
import math
import os
import re
import time
from xml.sax.saxutils import escape

import httpx

from config import IMAGE_DIR, PROMETHEUS_URL
from storage import save_bytes

log = logging.getLogger(__name__)

RANGE_SECONDS = 24 * 60 * 60
RANGE_STEP = 600

# (slug, title, section or None for any, headline regex, PromQL).  Processed in this
# order; each chart attaches to at most one story.  The DNS and blocked-request rules
# are narrow because exporter failures, logout errors and Authelia timeouts share
# their keywords or section.
CHARTS = (
    ("ups-load", "UPS load (%), last 24 hours",
     None, r"\bups\b", "nut_load * 100"),
    ("dns-queries", "DNS queries per second, last 24 hours",
     None, r"\badguard\b.*\d.*\bqueries\b",
     "sum(max_over_time(clamp_min(deriv(adguard_queries[5m]), 0)[15m:1m]))"),
    ("blocked-requests", "Blocked requests (403) per hour, last 24 hours",
     "Public Safety", r"\b(scanners?|bots?|prob(e|es|ed|ing))\b",
     'sum(increase(traefik_entrypoint_requests_total{code="403"}[1h]))'),
    ("tensorfold-tokens", "TensorFold tokens generated per second, last 24 hours",
     None, r"\b(tensorfold|tp2|deepseek|vllm)\b",
     "sum(rate(tensorfold:generation_tokens_total[10m]))"),
    ("traefik-requests", "Traefik requests per second, last 24 hours",
     None, r"\b(traefik|cloudflared|cloudflare tunnel)\b",
     "sum(rate(traefik_entrypoint_requests_total[10m]))"),
)

WIDTH = 640
HEIGHT = 240
LEFT = 56
RIGHT = 16
TOP = 34
BOTTOM = 28

INK = "#121212"
MUTED = "#666666"
RULE = "#e2e2e2"
LINE = "#326891"


def _label(value: float) -> str:
    """Return VALUE rounded to one decimal, without a trailing zero."""
    return f"{round(value, 1):g}"


def line_chart(points: list[tuple[float, float]], *, title: str) -> str | None:
    """Render POINTS as a 640x240 SVG line chart titled TITLE, or None below two."""
    if len(points) < 2:
        return None
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    x_min, x_max = min(xs), max(xs)
    if x_max == x_min:
        x_coords = list(range(len(points)))
        x_min, x_max = 0.0, len(points) - 1
    else:
        x_coords = xs
    y_min, y_max = min(ys), max(ys)
    pad = (y_max - y_min) * 0.05 if y_max != y_min else 1.0
    y_low, y_high = y_min - pad, y_max + pad

    plot_left, plot_right = LEFT, WIDTH - RIGHT
    plot_top, plot_bottom = TOP, HEIGHT - BOTTOM
    x_scale = (plot_right - plot_left) / (x_max - x_min)
    y_scale = (plot_bottom - plot_top) / (y_high - y_low)

    def px(x: float) -> float:
        return plot_left + (x - x_min) * x_scale

    def py(y: float) -> float:
        return plot_top + (y_high - y) * y_scale

    coords = " ".join(f"{px(x):.1f},{py(y):.1f}" for x, y in zip(x_coords, ys))
    rules = (
        f'<line x1="{plot_left}" y1="{plot_top}" x2="{plot_right}" y2="{plot_top}"/>'
        f'<line x1="{plot_left}" y1="{(plot_top + plot_bottom) / 2:.1f}" '
        f'x2="{plot_right}" y2="{(plot_top + plot_bottom) / 2:.1f}"/>'
        f'<line x1="{plot_left}" y1="{plot_bottom}" x2="{plot_right}" y2="{plot_bottom}"/>'
    )
    labels = (
        f'<text x="{LEFT - 8}" y="{py(y_max) + 4:.1f}" text-anchor="end" '
        f'fill="{MUTED}" font-size="12">{_label(y_max)}</text>'
    )
    if _label(y_min) != _label(y_max):
        labels += (
            f'<text x="{LEFT - 8}" y="{py(y_min) + 4:.1f}" text-anchor="end" '
            f'fill="{MUTED}" font-size="12">{_label(y_min)}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}">'
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#ffffff"/>'
        f'<text x="{LEFT}" y="20" fill="{INK}" font-size="13">{escape(title)}</text>'
        f'<g stroke="{RULE}" stroke-width="1">{rules}</g>'
        f'<polyline fill="none" stroke="{LINE}" stroke-width="2" stroke-linejoin="round" '
        f'points="{coords}"/>'
        f'{labels}'
        f'</svg>'
    )


async def fetch_range(query: str) -> list[tuple[float, float]] | None:
    """Fetch the last 24 hours of QUERY from Prometheus as (timestamp, value) pairs."""
    now = time.time()
    params = {
        "query": query,
        "start": f"{now - RANGE_SECONDS:.0f}",
        "end": f"{now:.0f}",
        "step": str(RANGE_STEP),
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{PROMETHEUS_URL}/api/v1/query_range", params=params)
        if response.status_code != 200:
            log.warning("Prometheus range query failed: HTTP %s", response.status_code)
            return None
        payload = response.json()
        series = payload["data"]["result"]
        if not series:
            log.warning("Prometheus range query returned no series")
            return None
        raw = series[0]["values"]
        points = []
        for timestamp, value in raw:
            point = (float(timestamp), float(value))
            if math.isfinite(point[1]):
                points.append(point)
        if raw and len(points) < 2:
            log.warning("Prometheus range query left fewer than two finite points")
            return None
        return points
    except Exception as error:
        log.warning("Prometheus range query failed: %s", error)
        return None


def _matches(article: dict, section: str | None, rule: str) -> bool:
    """Return True when ARTICLE is in SECTION (if given) and its headline matches RULE."""
    if section and str(article.get("section") or "").casefold() != section.casefold():
        return False
    return re.search(rule, str(article.get("headline") or ""), re.IGNORECASE) is not None


async def attach_charts(articles: list[dict], edition: str) -> None:
    """Attach each chart to the first matching story that has no image yet."""
    for slug, title, section, rule, query in CHARTS:
        try:
            article = next(
                (a for a in articles
                 if not a.get("image") and _matches(a, section, rule)),
                None)
            if article is None:
                continue
            points = await fetch_range(query)
            if points is None:
                continue
            svg = line_chart(points, title=title)
            if svg is None:
                continue
            name = f"{edition}-{slug}.svg"
            path = os.path.join(IMAGE_DIR, "charts", name)
            if not save_bytes(path, svg.encode("utf-8")):
                continue
            article["image"] = f"/images/charts/{name}"
            article["image_alt"] = title
        except Exception as error:
            log.warning("Chart %s failed: %s", slug, error)
