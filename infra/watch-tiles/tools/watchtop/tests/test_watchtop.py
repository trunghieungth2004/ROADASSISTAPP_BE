import importlib.util
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from watchtop.status import (
    attach_fan_status,
    collect_status,
    fetch_logs,
    read_tile,
    read_tiles,
    read_token_file,
    remote_status,
    verify_payload,
)

HAS_TEXTUAL = (
    importlib.util.find_spec("textual") is not None
    and importlib.util.find_spec("rich") is not None
)
HAS_PIL = importlib.util.find_spec("PIL") is not None
HAS_UI = HAS_TEXTUAL and HAS_PIL


class WatchTopStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state_root = self.root / "runtime" / "watch-tiles"
        self.versions = self.state_root / "versions" / "v2"
        (self.versions / "light" / "16" / "1").mkdir(parents=True)
        (self.versions / "dark" / "16" / "1").mkdir(parents=True)
        (self.versions / "light" / "16" / "1" / "1.webp").write_bytes(b"light")
        (self.versions / "dark" / "16" / "1" / "1.webp").write_bytes(b"dark")
        os.symlink("versions/v2", self.state_root / "current")
        (self.state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v2",
            "at": "2026-12-18T10:00:00+00:00",
            "manifestUrl": "https://example.test/manifest.json",
        }))

    def test_ok_status_and_tile_counts(self):
        payload = collect_status(root=self.root, stale_seconds=10 ** 9)
        self.assertEqual(payload["badge"], "OK")
        self.assertEqual(payload["current"], "v2")
        self.assertEqual(payload["tileCounts"], {"light": 1, "dark": 1})
        self.assertEqual(payload["totalTiles"], 2)
        self.assertEqual(payload["versionsKept"], 1)

    def test_missing_tiles_is_error(self):
        (self.versions / "light" / "16" / "1" / "1.webp").unlink()
        (self.versions / "dark" / "16" / "1" / "1.webp").unlink()
        payload = collect_status(root=self.root)
        self.assertEqual(payload["badge"], "ERROR")

    def test_old_state_is_stale(self):
        (self.state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v2",
            "at": "2020-01-01T00:00:00+00:00",
        }))
        payload = collect_status(root=self.root, stale_seconds=3600)
        self.assertEqual(payload["badge"], "STALE")

    def test_fresh_heartbeat_keeps_old_update_healthy(self):
        now = datetime.now(timezone.utc).isoformat()
        (self.state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v2",
            "at": "2020-01-01T00:00:00+00:00",
            "lastCheckAt": now,
            "lastCheckStatus": "up_to_date",
            "lastCheckedVersion": "v2",
        }))
        payload = collect_status(root=self.root, stale_seconds=3600)
        self.assertEqual(payload["badge"], "OK")
        self.assertGreater(payload["ageSeconds"], 100000)
        self.assertIsNotNone(payload["heartbeatAgeSeconds"])
        self.assertLess(payload["heartbeatAgeSeconds"], 60)
        self.assertEqual(payload["lastCheckStatus"], "up_to_date")
        self.assertEqual(payload["lastCheckedVersion"], "v2")

    def test_failed_last_check_is_warn_with_error(self):
        now = datetime.now(timezone.utc).isoformat()
        (self.state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v2",
            "at": now,
            "lastCheckAt": now,
            "lastCheckStatus": "failed",
            "lastError": "checksum mismatch",
        }))
        payload = collect_status(root=self.root, stale_seconds=3600)
        self.assertEqual(payload["badge"], "WARN")
        self.assertEqual(payload["lastCheckStatus"], "failed")
        self.assertEqual(payload["lastError"], "checksum mismatch")

    def test_health_audit_file_and_history_are_exposed(self):
        now = datetime.now(timezone.utc)
        health_dir = self.state_root / "health"
        health_dir.mkdir(parents=True, exist_ok=True)
        (health_dir / "latest.json").write_text(json.dumps({
            "ts": now.isoformat(),
            "ok": False,
            "problems": ["gateway_tile: HTTP 404"],
            "error": "gateway_tile: HTTP 404",
            "checks": {
                "gateway_tile": {"ok": False, "detail": "HTTP 404"},
                "state": {"ok": True, "detail": "updated"},
            },
            "heartbeatAgeSeconds": 30.0,
            "totalTiles": 2,
        }))
        (health_dir / "health.jsonl").write_text(
            json.dumps({"ts": now.isoformat(), "ok": False}) + "\n"
            + json.dumps({"ts": "2026-01-01T00:00:00+00:00", "ok": False}) + "\n"
        )
        state = json.loads((self.state_root / "state.json").read_text())
        state.update({
            "lastCheckAt": now.isoformat(),
            "lastCheckStatus": "up_to_date",
        })
        (self.state_root / "state.json").write_text(json.dumps(state))
        payload = collect_status(root=self.root, stale_seconds=3600)
        self.assertEqual(payload["badge"], "WARN")
        audit = payload["audit"]
        self.assertTrue(audit["available"])
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["problems"], ["gateway_tile: HTTP 404"])
        self.assertEqual(audit["failures24h"], 1)
        self.assertEqual(audit["heartbeatAgeSeconds"], 30.0)

    def test_verify_reports_failed_check_heartbeat_and_audit(self):
        payload = {
            "state": {
                "status": "updated",
                "version": "v2",
                "at": "2026-12-18T10:00:00+00:00",
                "lastCheckStatus": "failed",
                "lastError": "checksum mismatch",
            },
            "current": "v2",
            "version": "v2",
            "totalTiles": 2,
            "lastCheckStatus": "failed",
            "lastError": "checksum mismatch",
            "heartbeatAgeSeconds": 999.0,
            "staleSeconds": 60.0,
            "audit": {
                "available": True,
                "ok": False,
                "problems": ["gateway_tile: HTTP 404"],
            },
        }
        report = verify_payload(payload)
        self.assertFalse(report["ok"])
        self.assertIn("last check", report["failed"])
        self.assertIn("heartbeat", report["failed"])
        self.assertIn("health audit", report["failed"])

    def test_token_file_reads_only_auth_key(self):
        path = self.root / ".env"
        path.write_text("ROUTING_AUTH_TOKEN=r\nWATCH_TILES_AUTH_TOKEN=w\n")
        self.assertEqual(read_token_file(str(path)), "w")

    def test_missing_root_reports_error_without_crashing(self):
        payload = collect_status(root=self.root / "missing")
        self.assertEqual(payload["badge"], "ERROR")
        self.assertEqual(payload["totalTiles"], 0)

    def test_gateway_and_manifest_probe(self):
        import http.server
        import threading

        payload_bytes = json.dumps({"version": "v2", "format": "watch-tiles-v1"}).encode()
        seen_auth = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen_auth.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)

            def log_message(self, *args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/watch-tiles/current"
            payload = collect_status(
                root=self.root,
                gateway_url=url,
                gateway_token="secret-token",
                manifest_url=f"{url}/manifest.json",
                stale_seconds=10 ** 9,
            )
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(payload["gateway"]["ok"])
        self.assertEqual(payload["gateway"]["version"], "v2")
        self.assertTrue(payload["manifest"]["matches"])
        self.assertEqual(seen_auth, [None, "Bearer secret-token"])
        self.assertNotIn("secret-token", json.dumps(payload))


class WatchTopEnrichedStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state_root = self.root / "runtime" / "watch-tiles"
        self.versions = self.state_root / "versions" / "v2"
        (self.versions / "light" / "16" / "1").mkdir(parents=True)
        (self.versions / "dark" / "16" / "1").mkdir(parents=True)
        (self.versions / "light" / "16" / "1" / "1.webp").write_bytes(b"light")
        (self.versions / "dark" / "16" / "1" / "1.webp").write_bytes(b"dark")
        os.symlink("versions/v2", self.state_root / "current")
        self.digest = "a" * 64
        (self.state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v2",
            "previous": "v1",
            "at": "2026-12-18T10:00:00+00:00",
            "manifestUrl": "https://example.test/manifest.json",
            "url": "https://storage.example.test/watch-tiles-20261218T145059Z.tar.gz",
            "sha256": self.digest,
            "bytes": 123456,
            "tiles": 2,
            "themes": ["light", "dark"],
        }))

    def _manifest_server(self, manifest):
        import http.server

        payload_bytes = json.dumps(manifest).encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)

            def log_message(self, *args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/watch-tiles/current"

    def test_latest_pull_manifest_checks_and_verify(self):
        manifest = {
            "version": "v2",
            "generatedAt": "2026-12-18T09:50:00+00:00",
            "format": "watch-tiles-v1",
            "tileSize": 256,
            "zoom": {"min": 14, "max": 17},
            "themes": ["light", "dark"],
            "tileCount": {"light": 1, "dark": 1},
            "totalTiles": 2,
            "bytes": 123456,
            "sha256": self.digest,
            "url": "https://storage.example.test/watch-tiles-20261218T145059Z.tar.gz",
            "baseUrl": "https://storage.example.test/watch-tiles/current",
            "bounds": {
                "minLat": 8.628,
                "maxLat": 11.501,
                "minLng": 106.326,
                "maxLng": 107.572,
            },
            "attribution": "© OpenStreetMap contributors",
        }
        url = self._manifest_server(manifest)
        payload = collect_status(
            root=self.root,
            gateway_url=url,
            gateway_token="secret-token",
            manifest_url=f"{url}/manifest.json",
            stale_seconds=10 ** 9,
        )
        self.assertEqual(payload["badge"], "OK")
        self.assertEqual(payload["lastPull"]["previous"], "v1")
        self.assertEqual(payload["lastPull"]["bytes"], 123456)
        self.assertEqual(payload["bundle"]["name"], "watch-tiles-20261218T145059Z.tar.gz")
        self.assertEqual(payload["bundle"]["sha256"], self.digest)
        self.assertEqual(payload["previousVersion"], "v1")
        self.assertTrue(payload["manifest"]["fetched"])
        self.assertEqual(payload["manifest"]["generatedAt"], "2026-12-18T09:50:00+00:00")
        self.assertEqual(payload["manifest"]["tileCount"], {"light": 1, "dark": 1})
        self.assertEqual(payload["manifest"]["bounds"]["minLat"], 8.628)
        self.assertEqual(payload["tileCountsExpected"], {"light": 1, "dark": 1})
        self.assertEqual(payload["expectedTotalTiles"], 2)
        self.assertEqual(
            payload["manifestChecks"],
            {
                "version": True,
                "sha256": True,
                "bytes": True,
                "tileCounts": True,
                "totalTiles": True,
            },
        )
        self.assertTrue(payload["gateway"]["ok"])
        self.assertEqual(payload["gateway"]["httpStatus"], 200)
        self.assertIsInstance(payload["gateway"]["latencyMs"], float)
        self.assertIsInstance(payload["timerInfo"], dict)
        self.assertIn(payload["timer"], ("active", "inactive", "unknown"))
        self.assertNotIn("secret-token", json.dumps(payload))

        report = verify_payload(payload)
        self.assertTrue(report["ok"])
        names = {item["name"] for item in report["checks"]}
        self.assertIn("bundle sha256", names)
        self.assertIn("bundle bytes", names)
        self.assertIn("tile counts", names)
        self.assertIn("gateway", names)

        bad = dict(payload)
        bad["manifest"] = dict(payload["manifest"])
        bad["manifest"]["version"] = "v3"
        bad["manifest"]["matches"] = False
        bad["manifestChecks"] = dict(payload["manifestChecks"])
        bad["manifestChecks"]["version"] = False
        bad["manifestChecks"]["sha256"] = False
        failed = verify_payload(bad)
        self.assertFalse(failed["ok"])
        self.assertIn("manifest version", failed["failed"])
        self.assertIn("bundle sha256", failed["failed"])

    def test_remote_status_pipes_host_script_and_arguments(self):
        args = SimpleNamespace(
            ssh_host="pi@example",
            ssh_key="~/.ssh/roadassist_pi",
            root="/home/archlinux/roadassist-watch-tiles",
            gateway_url="http://127.0.0.1:8080/watch-tiles/current",
            token_file="/home/archlinux/roadassist-pi-gateway/.env",
            manifest_url="https://example.test/manifest.json",
            stale_hours=48.0,
            remote_root="/home/archlinux/roadassist-watch-tiles",
            fan_url="http://127.0.0.1:8095",
        )
        completed = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"badge": "OK", "current": "v2"}),
            stderr="",
        )
        with patch("watchtop.status.subprocess.run", return_value=completed) as run:
            payload = remote_status(args)
        self.assertEqual(payload["badge"], "OK")
        command = run.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        self.assertEqual(command[command.index("pi@example") + 1:command.index("pi@example") + 3], ["python3", "-"])
        self.assertIn("--gateway-url", command)
        self.assertIn("--token-file", command)
        self.assertIn("--fan-url", command)
        self.assertIn("--json", command)
        self.assertEqual(run.call_args.kwargs["input"], Path(remote_status.__code__.co_filename).with_name("status.py").read_text(encoding="utf-8"))
        self.assertTrue(run.call_args.kwargs["text"])

    def test_read_tile_local_and_validation(self):
        data, error = read_tile(self.root, "light", 16, 1, 1)
        self.assertEqual(data, b"light")
        self.assertIsNone(error)
        data, error = read_tile(self.root, "dark", 16, 1, 1)
        self.assertEqual(data, b"dark")
        _data, error = read_tile(self.root, "neon", 16, 1, 1)
        self.assertIn("invalid theme", error)
        _data, error = read_tile(self.root, "light", 16, 2, 1)
        self.assertIn("not present", error)
        _data, error = read_tile(self.root, "light", 3, 99, 1)
        self.assertIn("out of range", error)


    def test_host_metrics_payload_is_additive_and_optional(self):
        fixture = {
            "resources": {
                "platform": "pi",
                "cpuPercent": 12.5,
                "load": {"one": 0.2, "five": 0.3, "fifteen": 0.4},
                "memory": {
                    "totalBytes": 8 * 1024 ** 3,
                    "usedBytes": 1024 ** 3,
                    "usedPercent": 12.5,
                },
                "dataDisk": {"usedPercent": 25.0},
                "temperatureC": 42.0,
                "fan": {"rpm": 8023, "pwm": 224},
                "throttled": "0x0",
                "uptimeSeconds": 3600.0,
                "model": "Raspberry Pi 5 Model B Rev 1.1",
            },
            "fan": {
                "ok": True,
                "controlMode": "curve",
                "fanDutyPercent": 40.0,
                "rpm": 5800.0,
                "tempC": 42.0,
            },
            "fanError": None,
            "collectedAt": "2026-12-19T00:00:00+00:00",
        }
        with patch("watchtop.status.collect_host_metrics", return_value=fixture) as collect:
            payload = collect_status(
                root=self.root,
                stale_seconds=10 ** 9,
                fan_url="http://127.0.0.1:8095",
            )
        self.assertEqual(payload["host"], fixture)
        self.assertEqual(collect.call_args.kwargs["fan_url"], "http://127.0.0.1:8095")
        payload = collect_status(root=self.root, stale_seconds=10 ** 9, include_host=False)
        self.assertEqual(payload["host"], {})

    def test_attach_fan_status_merges_host_endpoint(self):
        payload = {
            "badge": "OK",
            "host": {"resources": {"platform": "pi"}, "fan": None, "fanError": "old"},
        }
        with patch(
            "watchtop.status._fetch_fan_status",
            return_value=({"ok": True, "controlMode": "curve"}, None),
        ) as fetch:
            attached = attach_fan_status(payload, "http://127.0.0.1:18097")
        fetch.assert_called_once_with("http://127.0.0.1:18097", timeout=2.0)
        self.assertEqual(attached["host"]["fan"], {"ok": True, "controlMode": "curve"})
        self.assertIsNone(attached["host"]["fanError"])
        self.assertEqual(attached["host"]["resources"], {"platform": "pi"})
        self.assertEqual(payload["host"]["resources"], {"platform": "pi"})
        self.assertIsNone(payload["host"]["fan"])
        self.assertEqual(payload["host"]["fanError"], "old")

    def test_read_tiles_local_and_remote_batch(self):
        requests = [
            ("light", 16, 1, 1),
            ("dark", 16, 1, 1),
            ("light", 16, 2, 1),
            ("light", 3, 99, 1),
        ]
        results = read_tiles(requests, root=self.root)
        self.assertEqual(results[("light", 16, 1, 1)], (b"light", None))
        self.assertEqual(results[("dark", 16, 1, 1)], (b"dark", None))
        self.assertIsNone(results[("light", 16, 2, 1)][0])
        self.assertIn("not present", results[("light", 16, 2, 1)][1])
        self.assertIn("out of range", results[("light", 3, 99, 1)][1])

        import base64

        base = "/root"
        path_a = f"{base}/runtime/watch-tiles/current/light/16/1/1.webp"
        path_b = f"{base}/runtime/watch-tiles/current/dark/16/1/1.webp"
        completed = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                path_a: {"data": base64.b64encode(b"tile-a").decode("ascii")},
                path_b: {"error": "No such file or directory"},
            }),
            stderr="",
        )
        with patch("watchtop.status.subprocess.run", return_value=completed) as run:
            remote = read_tiles(
                [("light", 16, 1, 1), ("dark", 16, 1, 1)],
                root=base,
                ssh_host="pi@example",
                ssh_key="~/.ssh/roadassist_pi",
                remote_root=base,
            )
        self.assertEqual(remote[("light", 16, 1, 1)], (b"tile-a", None))
        self.assertIsNone(remote[("dark", 16, 1, 1)][0])
        self.assertIn("not present", remote[("dark", 16, 1, 1)][1])
        command = run.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        self.assertIn("python3", command[-1])
        self.assertIn(path_a, command[-1])
        self.assertIn(path_b, command[-1])


@unittest.skipUnless(HAS_UI, "textual and Pillow are required")
class WatchTilePreviewTests(unittest.TestCase):
    def test_coordinates_render_and_size_format(self):
        from PIL import Image
        from io import BytesIO
        from watchtop.preview import (
            decode_tile,
            lat_lng_to_tile,
            lat_lng_to_tile_float,
            render_image_text,
            render_viewport_image,
            size_text,
            tile_float_to_lat_lng,
            tile_to_lat_lng,
            viewport_geometry,
        )

        lat, lng = tile_to_lat_lng(52124, 30688, 16)
        self.assertEqual(lat_lng_to_tile(lat, lng, 16), (52124, 30688))
        image = Image.new("RGB", (32, 32), (200, 50, 20))
        text, error = render_image_text(image, 16)
        self.assertIsNone(error)
        self.assertEqual(len(text.plain.splitlines()), 8)
        self.assertTrue(all(len(line) == 16 for line in text.plain.splitlines()))
        self.assertIn("▀", text.plain)
        self.assertTrue(text.spans)
        _image, error = decode_tile(b"not an image")
        self.assertIn("invalid image", error)
        self.assertEqual(size_text(268087373), "255.7 MiB")
        self.assertEqual(size_text(40 * 1024 ** 3), "40.0 GiB")

        center_x, center_y = lat_lng_to_tile_float(10.7769, 106.7009, 16)
        geometry = viewport_geometry(center_x, center_y, 16, 120, 40)
        self.assertGreater(len(geometry["valid"]), 4)
        self.assertEqual(geometry["output_size"], (120, 80))
        self.assertEqual(
            geometry["canvas_size"],
            (
                (geometry["max_tx"] - geometry["min_tx"] + 1) * 256,
                (geometry["max_ty"] - geometry["min_ty"] + 1) * 256,
            ),
        )
        tiles = {}
        for index, key in enumerate(geometry["valid"]):
            buffer = BytesIO()
            color = (40 + (index * 17) % 180, 100, 180)
            Image.new("RGB", (32, 32), color).save(buffer, "WEBP")
            tiles[key] = buffer.getvalue()
        text, error = render_viewport_image(geometry, tiles, theme="light")
        self.assertIsNone(error)
        lines = text.plain.splitlines()
        self.assertEqual(len(lines), 40)
        self.assertTrue(all(len(line) == 120 for line in lines))
        self.assertIn("▀", text.plain)
        lat_check, lng_check = tile_float_to_lat_lng(center_x, center_y, 16)
        zx, zy = lat_lng_to_tile_float(lat_check, lng_check, 17)
        self.assertAlmostEqual(zx, center_x * 2, places=6)
        self.assertAlmostEqual(zy, center_y * 2, places=6)


def _sample_payload(ok=True):
    digest = "a" * 64
    manifest = {
        "url": "https://example.test/manifest.json",
        "version": "20261218T145059Z" if ok else "20261219T000000Z",
        "matches": ok,
        "fetched": True,
        "error": None,
        "generatedAt": "2026-12-18T14:50:59+00:00",
        "tileSize": 256,
        "zoom": {"min": 14, "max": 17},
        "themes": ["light", "dark"],
        "tileCount": {"light": 103618, "dark": 103618},
        "totalTiles": 207236,
        "bytes": 268087373,
        "sha256": digest,
        "bundleUrl": "https://storage.example.test/bundle.tar.gz",
        "baseUrl": "https://storage.example.test/current",
        "bounds": {
            "minLat": 8.628,
            "maxLat": 11.501,
            "minLng": 106.326,
            "maxLng": 107.572,
        },
        "attribution": "© OpenStreetMap contributors",
    }
    checks = {
        "version": ok,
        "sha256": ok,
        "bytes": ok,
        "tileCounts": ok,
        "totalTiles": ok,
    }
    return {
        "badge": "OK" if ok else "WARN",
        "version": "20261218T145059Z",
        "current": "20261218T145059Z",
        "ageSeconds": 5040.0,
        "updatedAgeSeconds": 5040.0,
        "lastCheckAt": "2026-12-18T15:24:00+00:00",
        "lastCheckStatus": "up_to_date",
        "lastCheckedVersion": "20261218T145059Z",
        "lastError": None,
        "heartbeatAt": "2026-12-18T15:24:00+00:00",
        "heartbeatAgeSeconds": 120.0,
        "staleSeconds": 192 * 3600,
        "audit": {
            "available": True,
            "ok": ok,
            "ts": "2026-12-18T15:25:00+00:00",
            "ageSeconds": 60.0,
            "problems": [] if ok else ["gateway_tile: HTTP 404"],
            "error": None if ok else "gateway_tile: HTTP 404",
            "checks": {
                "state": {"ok": True, "detail": "status updated"},
                "gateway_tile": {
                    "ok": ok,
                    "detail": "HTTP 200" if ok else "HTTP 404",
                },
            },
            "heartbeatAgeSeconds": 120.0,
            "totalTiles": 207236,
            "manifestVersion": "20261218T145059Z",
            "freeBytes": 40 * 1024 ** 3,
            "failures24h": 0 if ok else 1,
            "lastFailureAt": None if ok else "2026-12-18T15:25:00+00:00",
            "path": "/home/archlinux/roadassist-watch-tiles/runtime/watch-tiles/health/latest.json",
        },
        "healthTimer": "active",
        "healthTimerInfo": {
            "state": "active",
            "next": "Sun 2026-12-20 15:40:00 +07",
            "last": "Sun 2026-12-20 15:35:00 +07",
        },
        "stateStatus": "updated",
        "state": {
            "status": "updated",
            "version": "20261218T145059Z",
            "previous": None,
            "at": "2026-12-18T15:00:00+00:00",
            "sha256": digest,
            "bytes": 268087373,
        },
        "lastPull": {
            "version": "20261218T145059Z",
            "previous": None,
            "at": "2026-12-18T15:00:00+00:00",
        },
        "manifest": manifest,
        "manifestChecks": checks,
        "tileCounts": {"light": 103618, "dark": 103618},
        "tileCountsExpected": {"light": 103618, "dark": 103618},
        "expectedTotalTiles": 207236,
        "totalTiles": 207236,
        "tileBytes": 371605584,
        "versions": ["20261218T145059Z"],
        "versionsKept": 1,
        "diskFreeBytes": 40 * 1024 ** 3,
        "bundle": {
            "url": "https://storage.example.test/bundle.tar.gz",
            "name": "watch-tiles-20261218T145059Z.tar.gz",
            "bytes": 268087373,
            "sha256": digest,
        },
        "gateway": {
            "ok": True,
            "version": "20261218T145059Z",
            "url": "http://gateway.test/manifest.json",
            "httpStatus": 200,
            "latencyMs": 12.0,
        },
        "timer": "active",
        "timerInfo": {
            "state": "active",
            "next": "Sun 2026-12-20 05:15:00 +07",
            "last": "Sun 2026-12-14 05:15:00 +07",
        },
        "host": {
            "resources": {
                "platform": "pi",
                "cpuPercent": 12.5,
                "load": {"one": 0.2, "five": 0.3, "fifteen": 0.4},
                "memory": {
                    "totalBytes": 8 * 1024 ** 3,
                    "usedBytes": 1024 ** 3,
                    "usedPercent": 12.5,
                },
                "dataDisk": {"usedPercent": 25.0},
                "temperatureC": 42.0,
                "fan": {"rpm": 8023, "pwm": 224},
                "throttled": "0x0",
                "uptimeSeconds": 3600.0,
                "model": "Raspberry Pi 5 Model B Rev 1.1",
            },
            "fan": {
                "ok": True,
                "controlMode": "curve",
                "fanDutyPercent": 40.0,
                "rpm": 5800.0,
                "tempC": 42.0,
            },
            "fanError": None,
        },
        "root": "/home/archlinux/roadassist-watch-tiles",
    }


@unittest.skipUnless(HAS_UI, "textual and Pillow are required")
class WatchTopUiTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_status_sync_verify_and_logs(self):
        from watchtop.app import WatchLogsScreen, WatchTopApp

        gate = threading.Event()
        collect_calls = []

        def slow_collect(**_kwargs):
            collect_calls.append(1)
            gate.wait(2.0)
            return _sample_payload()

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        try:
            with (
                patch("watchtop.app.collect_status", side_effect=slow_collect),
                patch(
                    "watchtop.app.run_sync",
                    return_value=SimpleNamespace(
                        returncode=0,
                        stdout="updated to 20261218T145059Z",
                        stderr="",
                    ),
                ) as run_sync_mock,
                patch(
                    "watchtop.app.fetch_logs",
                    return_value=("line one\nline two", None),
                ) as fetch_logs_mock,
            ):
                app = WatchTopApp(
                    temp.name,
                    gateway_url="",
                    token_file="",
                    manifest_url="https://example.test/manifest.json",
                    ssh_host="",
                    auto_refresh_seconds=999.0,
                )
                async with app.run_test(size=(120, 45)) as pilot:
                    await pilot.pause(0.2)
                    self.assertEqual(app.pane.busy, "refreshing")
                    busy_text = str(app.query_one("#watch-status").render())
                    self.assertIn("refreshing status", busy_text)
                    gate.set()
                    await pilot.pause(0.6)
                    self.assertEqual(app.pane.busy, "")
                    text = str(app.query_one("#watch-status").render())
                    self.assertIn("LAST PULL", text)
                    self.assertIn("HEALTH AUDIT", text)
                    self.assertIn("LATEST MANIFEST / BUNDLE", text)
                    self.assertIn("TILES", text)
                    self.assertIn("SERVICE", text)
                    self.assertIn("255.7 MiB", text)
                    self.assertIn("manifest", text)
                    self.assertIn("last check", text)
                    self.assertIn("health timer", text)
                    self.assertIn("checked", text)
                    self.assertIn("up_to_date", text)
                    resources = str(app.query_one("#watch-resources").render())
                    self.assertIn("PI RESOURCES", resources)
                    self.assertIn("42.0C", resources)
                    self.assertIn("12v fan", resources)
                    self.assertIn("curve", resources)
                    self.assertIn("pi fan", resources)
                    self.assertIn("uptime", resources)

                    await pilot.press("s")
                    await pilot.pause(0.2)
                    self.assertIn("ConfirmScreen", type(app.screen).__name__)
                    await pilot.press("y")
                    await pilot.pause(0.7)
                    self.assertEqual(run_sync_mock.call_count, 1)
                    self.assertTrue(app.pane.last_sync["ok"])
                    self.assertEqual(app.pane.busy, "")

                    await pilot.press("v")
                    await pilot.pause(0.7)
                    self.assertEqual(app.pane.busy, "")
                    self.assertTrue(app.pane.last_verify["ok"])
                    text = str(app.query_one("#watch-status").render())
                    self.assertIn("last verify", text)

                    await pilot.press("l")
                    await pilot.pause(0.5)
                    self.assertIsInstance(app.screen, WatchLogsScreen)
                    self.assertEqual(fetch_logs_mock.call_count, 1)
                    meta = str(app.screen.query_one("#watch-logs-meta").render())
                    self.assertIn("2 lines", meta)
                    log = app.screen.query_one("#watch-logs")
                    self.assertEqual(len(log.lines), 2)
                    await pilot.press("r")
                    await pilot.pause(0.5)
                    self.assertEqual(fetch_logs_mock.call_count, 2)
                    await pilot.press("escape")
                    await pilot.pause(0.3)
                    self.assertNotIsInstance(app.screen, WatchLogsScreen)
        finally:
            gate.set()

    async def test_verify_failure_visible_in_ui(self):
        from watchtop.app import WatchTopApp

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        bad = _sample_payload(ok=False)
        with patch("watchtop.app.collect_status", return_value=bad):
            app = WatchTopApp(
                temp.name,
                gateway_url="",
                token_file="",
                manifest_url="https://example.test/manifest.json",
                ssh_host="",
                auto_refresh_seconds=999.0,
            )
            async with app.run_test(size=(120, 45)) as pilot:
                await pilot.pause(0.5)
                await pilot.press("v")
                await pilot.pause(0.6)
                self.assertFalse(app.pane.last_verify["ok"])
                self.assertIn("manifest version", app.pane.last_verify["failed"])
                self.assertIn("failed", app.pane.error or "")
                text = str(app.query_one("#watch-status").render())
                self.assertIn("last verify", text)
                self.assertIn("failed", text)
                self.assertEqual(app.pane._pane_badge, "WARN")

    async def test_preview_renders_actual_tiles_and_missing_state(self):
        from PIL import Image
        from watchtop.app import WatchTopApp
        from watchtop.preview import TilePreviewScreen, lat_lng_to_tile

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        state_root = root / "runtime" / "watch-tiles"
        version_dir = state_root / "versions" / "v1"
        x, y = lat_lng_to_tile(10.7769, 106.7009, 16)
        for dx in range(-4, 5):
            for dy in range(-4, 5):
                for theme, color in (("light", (200, 40, 40)), ("dark", (30, 30, 200))):
                    tile = version_dir / theme / "16" / str(x + dx) / f"{y + dy}.webp"
                    tile.parent.mkdir(parents=True, exist_ok=True)
                    Image.new("RGB", (16, 16), color).save(tile, "WEBP")
        os.symlink("versions/v1", state_root / "current")
        (state_root / "state.json").write_text(json.dumps({
            "status": "updated",
            "version": "v1",
            "at": "2026-12-19T00:00:00+00:00",
            "manifestUrl": "",
            "url": "",
        }))
        app = WatchTopApp(
            str(root),
            gateway_url="",
            token_file="",
            manifest_url="",
            ssh_host="",
            stale_hours=9999.0,
            auto_refresh_seconds=999.0,
        )
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.8)
            self.assertEqual(app.screen.focused.id, "watch-scroll")
            await pilot.press("enter")
            await pilot.pause(0.8)
            screen = app.screen
            self.assertIsInstance(screen, TilePreviewScreen)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertIn("tiles", meta)
            self.assertIn("fetch OK", meta)
            self.assertIn("light", meta)
            canvas = screen.query_one("#tile-preview-map").render()
            plain = canvas.plain if hasattr(canvas, "plain") else str(canvas)
            self.assertIn("▀", plain)
            self.assertGreaterEqual(len(plain.splitlines()), 20)
            before = meta
            await pilot.press("right")
            await pilot.pause(0.6)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertNotEqual(meta, before)
            await pilot.press("t")
            await pilot.pause(0.6)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertIn(" dark", meta)
            await pilot.press("plus")
            await pilot.pause(0.6)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertIn("missing", meta)
            self.assertIn("tile not present", meta)
            await pilot.press("0")
            await pilot.pause(0.4)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertIn("z16", meta)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertNotIsInstance(app.screen, TilePreviewScreen)

        missing_temp = tempfile.TemporaryDirectory()
        self.addCleanup(missing_temp.cleanup)
        missing_app = WatchTopApp(
            missing_temp.name,
            gateway_url="",
            token_file="",
            manifest_url="",
            ssh_host="",
            auto_refresh_seconds=999.0,
        )
        async with missing_app.run_test(size=(100, 40)) as pilot:
            await pilot.pause(0.6)
            await pilot.press("enter")
            await pilot.pause(0.6)
            screen = missing_app.screen
            self.assertIsInstance(screen, TilePreviewScreen)
            canvas = screen.query_one("#tile-preview-map").render()
            text = canvas.plain if hasattr(canvas, "plain") else str(canvas)
            self.assertIn("No map tiles available", text)
            meta = str(screen.query_one("#tile-preview-meta").render())
            self.assertIn("missing", meta)
            self.assertIn("tile not present", meta)


if __name__ == "__main__":
    unittest.main()
