import asyncio
import os
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from homelab_news import tautulli

JPEG = b"\xff\xd8\xff\xe0poster"


class TautulliTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.handler = lambda request: httpx.Response(
            200, json={"response": {"result": "success", "data": {"ok": 1}}})
        for name, value in {"TAUTULLI_URL": "http://tautulli.test",
                            "TAUTULLI_KEY": "secret-key"}.items():
            patcher = patch.object(tautulli, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _client(self):
        def handle(request):
            self.requests.append(request)
            return self.handler(request)
        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    def _run(self, coro):
        return asyncio.run(coro)

    def test_command_sends_cmd_and_params_with_key_header(self):
        client = self._client()
        data = self._run(tautulli.command(client, "get_libraries", fresh="1"))
        self.assertEqual(data, {"ok": 1})
        self.assertEqual(self.requests[0].url.path, "/api/v2")
        params = self.requests[0].url.params
        self.assertEqual(params["cmd"], "get_libraries")
        self.assertEqual(params["fresh"], "1")
        self.assertEqual(self.requests[0].headers["X-Api-Key"], "secret-key")

    def test_command_does_not_put_key_in_url(self):
        self._run(tautulli.command(self._client(), "get_libraries"))
        self.assertNotIn("secret-key", str(self.requests[0].url))

    def test_image_does_not_put_key_in_url(self):
        self.handler = lambda request: httpx.Response(
            200, content=JPEG, headers={"content-type": "image/jpeg"})
        self._run(tautulli.image(self._client(), "1234", 300, 450))
        self.assertNotIn("secret-key", str(self.requests[0].url))
        self.assertEqual(self.requests[0].headers["X-Api-Key"], "secret-key")

    def test_command_api_error_raises_with_message(self):
        self.handler = lambda request: httpx.Response(200, json={
            "response": {"result": "error", "message": "Unknown command"}})
        with self.assertRaises(tautulli.TautulliError) as caught:
            self._run(tautulli.command(self._client(), "nope"))
        self.assertIn("Unknown command", str(caught.exception))

    def test_command_empty_data_returns_empty_dict(self):
        self.handler = lambda request: httpx.Response(
            200, json={"response": {"result": "success"}})
        self.assertEqual(self._run(tautulli.command(self._client(), "x")), {})

    def test_image_requests_jpeg_without_fallback(self):
        self.handler = lambda request: httpx.Response(
            200, content=JPEG, headers={"content-type": "image/jpeg"})
        body = self._run(tautulli.image(self._client(), "1234", 300, 450))
        self.assertEqual(body, JPEG)
        params = self.requests[0].url.params
        self.assertEqual(params["cmd"], "pms_image_proxy")
        self.assertEqual(params["rating_key"], "1234")
        self.assertEqual(params["width"], "300")
        self.assertEqual(params["height"], "450")
        self.assertEqual(params["img_format"], "jpg")
        self.assertNotIn("fallback", params)

    def test_image_none_for_http_400(self):
        self.handler = lambda request: httpx.Response(400, json={"error": "bad"})
        self.assertIsNone(self._run(tautulli.image(self._client(), "1234", 300, 450)))

    def test_image_none_for_other_content_type(self):
        self.handler = lambda request: httpx.Response(
            200, content=b"<html>not an image</html>", headers={"content-type": "text/html"})
        self.assertIsNone(self._run(tautulli.image(self._client(), "1234", 300, 450)))

    def test_image_logs_status_and_content_type_for_http_error(self):
        self.handler = lambda request: httpx.Response(
            400, json={"error": "bad"})
        with self.assertLogs(tautulli.log, level="WARNING") as captured:
            self.assertIsNone(
                self._run(tautulli.image(self._client(), "1234", 300, 450)))
        self.assertEqual(len(captured.records), 1)
        message = captured.output[0]
        self.assertIn("1234", message)
        self.assertIn("400", message)
        self.assertIn("application/json", message)
        self.assertNotIn("secret-key", message)

    def test_image_logs_status_and_content_type_for_wrong_type(self):
        self.handler = lambda request: httpx.Response(
            200, content=b"<html>not an image</html>",
            headers={"content-type": "text/html"})
        with self.assertLogs(tautulli.log, level="WARNING") as captured:
            self.assertIsNone(
                self._run(tautulli.image(self._client(), "1234", 300, 450)))
        self.assertEqual(len(captured.records), 1)
        message = captured.output[0]
        self.assertIn("1234", message)
        self.assertIn("200", message)
        self.assertIn("text/html", message)
        self.assertNotIn("secret-key", message)

    def test_image_none_for_empty_body(self):
        self.handler = lambda request: httpx.Response(
            200, content=b"", headers={"content-type": "image/jpeg"})
        self.assertIsNone(self._run(tautulli.image(self._client(), "1234", 300, 450)))

    def test_image_propagates_transport_error(self):
        def handle(request):
            self.requests.append(request)
            raise httpx.ConnectError("down")
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with self.assertRaises(httpx.TransportError):
            self._run(tautulli.image(client, "1234", 300, 450))

    def test_configured_false_when_url_or_key_empty(self):
        self.assertTrue(tautulli.configured())
        for name in ("TAUTULLI_URL", "TAUTULLI_KEY"):
            with patch.object(tautulli, name, ""):
                self.assertFalse(tautulli.configured())


if __name__ == "__main__":
    unittest.main()
