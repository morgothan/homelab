import asyncio
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import charts

POINTS = [(0.0, 44.0), (600.0, 67.0), (1200.0, 45.0)]
SVG = "{http://www.w3.org/2000/svg}"
REAL_CLIENT = httpx.AsyncClient


def _story(headline, section="City Hall", **extra):
    return {"headline": headline, "blurb": "", "section": section, **extra}


class LineChartTests(unittest.TestCase):
    def test_svg_has_size_title_and_extremes(self):
        svg = charts.line_chart(POINTS, title="Load <%>")
        root = ET.fromstring(svg)
        self.assertEqual((root.get("width"), root.get("height")), ("640", "240"))
        self.assertEqual(len(root.find(f".//{SVG}polyline").get("points").split()), 3)
        text = " ".join(node.text or "" for node in root.iter(f"{SVG}text"))
        for expected in ("Load <%>", "67", "44"):
            self.assertIn(expected, text)

    def test_higher_values_are_drawn_higher(self):
        root = ET.fromstring(charts.line_chart(POINTS, title="x"))
        coords = [tuple(map(float, pair.split(",")))
                  for pair in root.find(f".//{SVG}polyline").get("points").split()]
        xs, ys = zip(*coords)
        self.assertEqual(list(xs), sorted(xs))
        self.assertLess(ys[1], ys[2])  # SVG y grows downward: 67 is above 45 is above 44
        self.assertLess(ys[2], ys[0])
        labels = {node.text: float(node.get("y")) for node in root.iter(f"{SVG}text")}
        self.assertLess(labels["67"], labels["44"])

    def test_flat_series_labels_one_value(self):
        svg = charts.line_chart([(0.0, 45.0), (600.0, 45.0)], title="Flat")
        self.assertEqual(svg.count(">45<"), 1)

    def test_flat_series_renders(self):
        for value in (0.0, 45.0):
            svg = charts.line_chart([(0.0, value), (600.0, value)], title="Flat")
            self.assertNotIn("nan", svg.lower())
            ET.fromstring(svg)

    def test_too_few_points(self):
        self.assertIsNone(charts.line_chart([], title="x"))
        self.assertIsNone(charts.line_chart(POINTS[:1], title="x"))


class FetchRangeTests(unittest.TestCase):
    def _fetch(self, response):
        client = lambda **kw: REAL_CLIENT(
            transport=httpx.MockTransport(lambda request: response), **kw)
        with patch.object(charts.httpx, "AsyncClient", client):
            return asyncio.run(charts.fetch_range("up"))

    def test_requests_the_query_over_the_last_24_hours(self):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(200, json={"data": {"result": []}})
        client = lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handle), **kw)
        with patch.object(charts.httpx, "AsyncClient", client), \
                patch.object(charts.time, "time", return_value=1_000_000.0):
            asyncio.run(charts.fetch_range("nut_load * 100"))
        self.assertEqual(requests[0].url.path, "/api/v1/query_range")
        self.assertEqual(dict(requests[0].url.params), {
            "query": "nut_load * 100", "start": "913600", "end": "1000000", "step": "600"})

    def test_parses_values_and_drops_non_finite(self):
        body = {"data": {"result": [{"values": [[1, "2"], [2, "NaN"], [3, "+Inf"], [4, "5"]]}]}}
        self.assertEqual(self._fetch(httpx.Response(200, json=body)), [(1.0, 2.0), (4.0, 5.0)])

    def test_all_non_finite_values_warn_and_return_none(self):
        body = {"data": {"result": [{"values": [[1, "NaN"], [2, "+Inf"]]}]}}
        with self.assertLogs(charts.log, level="WARNING"):
            self.assertIsNone(self._fetch(httpx.Response(200, json=body)))

    def test_bad_responses_return_none(self):
        for response in (httpx.Response(500), httpx.Response(200, text="nope"),
                         httpx.Response(200, json={"data": {"result": []}})):
            self.assertIsNone(self._fetch(response))


class AttachChartsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def _attach(self, articles, **fetch):
        mock = AsyncMock(**(fetch or {"return_value": POINTS}))
        with patch.object(charts, "IMAGE_DIR", self.dir), patch.object(charts, "fetch_range", mock):
            asyncio.run(charts.attach_charts(articles, "2026-12-09"))
        return mock

    def test_each_chart_goes_to_the_story_about_it(self):
        articles = [_story("GeoBlock API Times Out on Traefik", "Public Works"),
                    _story("Wi-Fi Auth Deferrals Hit Three APs", "Weather"),
                    _story("UPS Steady at 100% Battery", "Weather"),
                    _story("Proxmox and DNS Hosts Report Logout Errors"),
                    _story("AdGuard Exporters Fail Query Stats Pulls on Both DNS Hosts"),
                    _story("AdGuard Tops 84.8M Queries", "Public Works"),
                    _story("Authelia Logs 58 Request Timeouts", "Public Safety"),
                    _story("Port Scanner Update Pending"),
                    _story("Scanner Blocked After 23 Probes", "Public Safety"),
                    _story("Second Scanner Blocked", "Public Safety"),
                    _story("PyTorch Image Pending on Both TP2 Lanes"),
                    _story("Cloudflare Tunnel Drops Two Requests", "Public Works")]
        fetch = self._attach(articles)
        self.assertEqual([a.get("image") for a in articles], [
            "/images/charts/2026-12-09-traefik-requests.svg", None,
            "/images/charts/2026-12-09-ups-load.svg",
            None, None, "/images/charts/2026-12-09-dns-queries.svg", None, None,
            "/images/charts/2026-12-09-blocked-requests.svg", None,
            "/images/charts/2026-12-09-tensorfold-tokens.svg", None])
        self.assertEqual(articles[2]["image_alt"], "UPS load (%), last 24 hours")
        self.assertEqual(len(os.listdir(os.path.join(self.dir, "charts"))), 5)
        # Each file plots its own metric, in table order.
        for call, metric in zip(fetch.await_args_list, (
                "nut_load", "adguard_queries", 'code="403"', "tensorfold:generation_tokens_total",
                "sum(rate(traefik_entrypoint_requests_total[10m]))"), strict=True):
            self.assertIn(metric, call.args[0])

    def test_matches_whole_words_only(self):
        articles = [_story("Groups Reorganized; Backups Current"), _story("dnsmasq Restarted")]
        self.assertEqual(self._attach(articles).await_count, 0)

    def test_every_cycle_redraws(self):
        self._attach([_story("UPS Steady")])
        self.assertEqual(self._attach([_story("UPS Steady")]).await_count, 1)

    def test_keeps_an_existing_image(self):
        articles = [_story("UPS Steady", image="/images/x.png")]
        self._attach(articles)
        self.assertEqual(articles[0]["image"], "/images/x.png")

    def test_failures_leave_stories_alone(self):
        for fetch in ({"return_value": None}, {"side_effect": RuntimeError("boom")}):
            articles = [_story("UPS Steady")]
            self._attach(articles, **fetch)
            self.assertNotIn("image", articles[0])

    def test_one_failed_chart_does_not_stop_the_others(self):
        articles = [_story("UPS Steady"), _story("Traefik Restarted")]
        self._attach(articles, side_effect=[RuntimeError("boom"), POINTS])
        self.assertNotIn("image", articles[0])
        self.assertIn("image", articles[1])

    def test_failed_save_leaves_the_story_alone(self):
        articles = [_story("UPS Steady")]
        with patch.object(charts, "save_bytes", return_value=False):
            self._attach(articles)
        self.assertNotIn("image", articles[0])


if __name__ == "__main__":
    unittest.main()
