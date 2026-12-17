import io
import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import routing_common


class FakeResponse:
    status = 200

    def __init__(self, payload: dict):
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class RoutingCommonTests(unittest.TestCase):
    def test_token_only_sent_when_auth_requested(self):
        captured = []

        def fake_urlopen(request, timeout=0):
            captured.append(request)
            return FakeResponse({"ok": True})

        with patch.dict(os.environ, {"VALHALLA_AUTH_TOKEN": "secret"}, clear=False):
            with patch.object(routing_common.urllib.request, "urlopen", fake_urlopen):
                routing_common.request("https://api.example/routes", body={})
                routing_common.request("https://valhalla.example/status", auth=True)
        self.assertNotIn("Authorization", captured[0].headers)
        self.assertEqual(captured[1].headers["Authorization"], "Bearer secret")

    def test_remote_probe_requires_host(self):
        result = routing_common.remote_probe("")
        self.assertEqual(result["data"], {})
        self.assertIn("not configured", result["error"])

    def test_remote_probe_parses_remote_json(self):
        class Completed:
            returncode = 0
            stdout = '{"containers": {}, "tiles": {}}\n'
            stderr = ""

        with patch.object(routing_common.subprocess, "run", return_value=Completed()):
            result = routing_common.remote_probe("pi@example", "~/.ssh/key")
        self.assertIsNone(result["error"])
        self.assertIn("containers", result["data"])

    def test_status_uses_auth(self):
        captured = []

        def fake_request(url, **kwargs):
            captured.append((url, kwargs))
            return {"statusCode": 200, "body": {}, "latencyMs": 1}

        with patch.object(routing_common, "request", fake_request):
            routing_common.status("https://valhalla.example", 5)
            routing_common.smoke("https://valhalla.example", 5)
        self.assertTrue(captured[0][1]["auth"])
        self.assertTrue(captured[1][1]["auth"])


if __name__ == "__main__":
    unittest.main()
