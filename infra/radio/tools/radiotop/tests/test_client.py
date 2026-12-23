import json
import tempfile
import unittest
from pathlib import Path

import httpx

from radiotop.client import RadioClient, load_secret


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            if request.url.path == "/health":
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/events":
                return httpx.Response(200, json={"seq": 0, "events": []})
            if request.url.path == "/incidents":
                return httpx.Response(200, json={"seq": 0, "incidents": []})
            if request.url.path.startswith("/sources/"):
                return httpx.Response(200, json={"source": {"id": "voh3"}})
            return httpx.Response(200, json={"ok": True})

        self.client = RadioClient("http://radio.test", "secret")
        self.client._client = httpx.Client(
            base_url="http://radio.test",
            transport=httpx.MockTransport(handler),
        )

    def tearDown(self):
        self.client.close()

    def test_health_does_not_send_control_secret(self):
        self.assertEqual(self.client.health()["status"], "ok")
        self.assertNotIn("X-Radio-Control", self.calls[0].headers)

    def test_events_sends_control_secret(self):
        self.client.events(4)
        self.assertEqual(self.calls[0].headers["X-Radio-Control"], "secret")
        self.assertEqual(self.calls[0].url.params["after"], "4")

    def test_incidents_sends_control_secret(self):
        self.client.incidents(2, "vov91")
        self.assertEqual(self.calls[0].headers["X-Radio-Control"], "secret")
        self.assertEqual(self.calls[0].url.params["after"], "2")
        self.assertEqual(self.calls[0].url.params["source"], "vov91")

    def test_set_source_uses_patch(self):
        self.client.set_source("voh3", True)
        self.assertEqual(self.calls[0].method, "PATCH")
        self.assertEqual(json.loads(self.calls[0].content), {"enabled": True})

    def test_update_settings_uses_patch_and_control_secret(self):
        self.client.update_settings({"audioRetentionGb": 2.5})
        self.assertEqual(self.calls[0].method, "PATCH")
        self.assertEqual(self.calls[0].url.path, "/settings")
        self.assertEqual(self.calls[0].headers["X-Radio-Control"], "secret")
        self.assertEqual(
            json.loads(self.calls[0].content),
            {"audioRetentionGb": 2.5},
        )

    def test_settings_uses_control_secret(self):
        self.client.settings()
        self.assertEqual(self.calls[0].url.path, "/settings")
        self.assertEqual(self.calls[0].headers["X-Radio-Control"], "secret")

    def test_evaluation_uses_control_secret(self):
        self.client.evaluation()
        self.assertEqual(self.calls[0].url.path, "/audit/evaluation")
        self.assertEqual(self.calls[0].headers["X-Radio-Control"], "secret")

    def test_load_secret_from_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("RADIO_CONTROL_SECRET=abc\n", encoding="utf-8")
            self.assertEqual(load_secret(str(path)), "abc")

    def test_health_uses_etag_and_returns_cached_payload_on_304(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.headers.get("if-none-match") == '"etag-1"':
                return httpx.Response(304)
            return httpx.Response(
                200,
                headers={"ETag": '"etag-1"'},
                json={"status": "ok", "value": 1},
            )

        client = RadioClient("http://radio.test", "secret")
        client._client = httpx.Client(
            base_url="http://radio.test",
            transport=httpx.MockTransport(handler),
        )
        try:
            first = client.health()
            second = client.health()
        finally:
            client.close()
        self.assertEqual(first["status"], "ok")
        self.assertEqual(second["value"], 1)
        self.assertEqual(calls[1].headers["if-none-match"], '"etag-1"')


if __name__ == "__main__":
    unittest.main()
