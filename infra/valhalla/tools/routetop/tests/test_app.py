import os
import sys
import unittest
from unittest.mock import patch

TOOLS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

from routetop.app import RoutetopApp, RouteScreen, HelpScreen
import routing_common


class RoutetopAppTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_mounts_with_routes_and_telemetry(self):
        status = {
            "statusCode": 200,
            "latencyMs": 20,
            "body": {
                "version": "3.9.3",
                "tileset_last_modified": 1797165256,
            },
            "error": None,
        }
        host = {
            "statusCode": 200,
            "body": {
                "host": {
                    "resources": {
                        "cpuPercent": 10.0,
                        "load": {"one": 0.2, "five": 0.2, "fifteen": 0.2},
                        "memory": {
                            "usedBytes": 1024**3,
                            "totalBytes": 8 * 1024**3,
                            "usedPercent": 12.5,
                        },
                        "dataDisk": {"usedPercent": 25.0},
                        "temperatureC": 42.0,
                        "platform": "pi",
                    },
                },
            },
            "error": None,
        }
        routes = {
            "statusCode": 200,
            "routes": [{
                "id": "r1",
                "lastSeenAt": "2026-12-15T15:00:00+00:00",
                "origin": {"lat": 10.7, "lng": 106.6},
                "destination": {"lat": 10.8, "lng": 106.7},
                "cached": False,
                "routeCount": 2,
                "primary": {
                    "distanceMeters": 1000,
                    "durationSeconds": 60,
                    "source": "valhalla",
                    "steps": [],
                },
            }],
            "error": None,
        }
        remote = {
            "data": {
                "containers": {
                    "valhalla": {
                        "status": "running",
                        "health": "healthy",
                        "memoryUsage": "112MiB / 3GiB",
                        "restartCount": 0,
                    },
                    "caddy": {"status": "running", "restartCount": 0},
                },
                "tiles": {
                    "version": "v1",
                    "syncedAt": "2026-12-15T15:00:00+00:00",
                    "current": "../versions/v1",
                    "manifestPresent": True,
                    "versions": [],
                },
                "health": {"probes24h": 1, "ok24h": 1, "latest": {}},
            },
            "error": None,
        }
        with (
            patch.object(routing_common, "status", return_value=status),
            patch.object(routing_common, "host_health", return_value=host),
            patch.object(routing_common, "recent_routes", return_value=routes),
            patch.object(routing_common, "remote_probe", return_value=remote),
            patch.object(routing_common, "container_logs", return_value={"text": "ok"}),
        ):
            app = RoutetopApp(
                url="https://valhalla.example",
                refresh_seconds=999,
                host_url="http://host/health",
                ssh_host="pi@example",
                api_url="https://api.example",
                api_secret="secret",
            )
            async with app.run_test() as pilot:
                await pilot.pause(0.5)
                self.assertEqual(len(app.visible_routes), 1)
                overview = str(app.query_one("#overview").render())
                self.assertIn("3.9.3", overview)
                resources = str(app.query_one("#route-resources").render())
                self.assertIn("valhalla", resources)
                self.assertIn("v1", resources)
                app.push_screen(RouteScreen(app.visible_routes[0], 7))
                await pilot.pause()
                self.assertIsInstance(app.screen, RouteScreen)
                app.pop_screen()
                await pilot.pause()
                app.push_screen(HelpScreen("routetop", "r refresh\n"))
                await pilot.pause()
                self.assertIsInstance(app.screen, HelpScreen)

    async def test_focus_detail_logs_and_help(self):
        status = {"statusCode": 200, "latencyMs": 10, "body": {}, "error": None}
        host = {"statusCode": 200, "body": {}, "error": None}
        routes = {
            "statusCode": 200,
            "routes": [{
                "id": "r1",
                "lastSeenAt": "2026-12-19T00:00:00+00:00",
                "createdAt": "2026-12-19T00:00:00+00:00",
                "origin": {"lat": 10.7, "lng": 106.6},
                "destination": {"lat": 10.8, "lng": 106.7},
                "cached": False,
                "routeCount": 1,
                "primary": {
                    "distanceMeters": 1000,
                    "durationSeconds": 60,
                    "source": "valhalla",
                    "steps": [],
                },
            }],
            "error": None,
        }
        remote = {"data": {}, "error": None}
        with (
            patch.object(routing_common, "status", return_value=status),
            patch.object(routing_common, "host_health", return_value=host),
            patch.object(routing_common, "recent_routes", return_value=routes),
            patch.object(routing_common, "remote_probe", return_value=remote),
            patch.object(routing_common, "container_logs", return_value={"text": "log line"}),
        ):
            app = RoutetopApp(
                url="https://valhalla.example",
                refresh_seconds=999,
                host_url="http://host/health",
                ssh_host="pi@example",
                api_url="https://api.example",
                api_secret="secret",
            )
            async with app.run_test(size=(140, 50)) as pilot:
                await pilot.pause(0.7)
                self.assertEqual(app.screen.focused.id, "routes-table")
                await pilot.press("enter")
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, RouteScreen)
                await pilot.press("escape")
                await pilot.pause(0.3)
                self.assertEqual(app.screen.focused.id, "routes-table")
                await pilot.press("l")
                await pilot.pause(0.4)
                self.assertEqual(app.screen.focused.id, "logs-log")
                await pilot.press("1")
                await pilot.pause(0.3)
                self.assertEqual(app.screen.focused.id, "routes-table")
                await pilot.press("question_mark")
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, HelpScreen)
                await pilot.press("escape")
                await pilot.pause(0.3)
                self.assertEqual(app.screen.focused.id, "routes-table")

    async def test_tiles_stale_and_probe_error_are_surfaced(self):
        status = {
            "statusCode": 200,
            "latencyMs": 12,
            "body": {
                "version": "3.9.3",
                "tileset_last_modified": 1790000000,
            },
            "error": None,
        }
        remote = {
            "data": {
                "containers": {},
                "tiles": {"version": "v1", "manifestPresent": True, "versions": []},
                "health": {
                    "probes24h": 4,
                    "ok24h": 3,
                    "latest": {
                        "ok": False,
                        "tilesStale": True,
                        "error": "routing tiles stale for 10.2d (limit 9d)",
                    },
                },
            },
            "error": None,
        }
        with (
            patch.object(routing_common, "status", return_value=status),
            patch.object(routing_common, "host_health", return_value={"statusCode": 200, "body": {}}),
            patch.object(routing_common, "recent_routes", return_value={"routes": []}),
            patch.object(routing_common, "remote_probe", return_value=remote),
            patch.object(routing_common, "container_logs", return_value={"text": ""}),
        ):
            app = RoutetopApp(
                url="https://valhalla.example",
                refresh_seconds=999,
                ssh_host="pi@example",
                api_url="https://api.example",
                api_secret="secret",
            )
            async with app.run_test(size=(140, 50)) as pilot:
                await pilot.pause(0.6)
                overview = str(app.query_one("#overview").render())
                resources = str(app.query_one("#route-resources").render())
                self.assertIn("tiles stale", overview.lower())
                self.assertIn("routing tiles stale", resources)
                self.assertIn("STALE", resources)
                self.assertIn("FAILED", resources)
                self.assertIn("last error", resources)
                self.assertEqual(app.pane._pane_badge, "WARN")

    async def test_resource_layout_stacks_on_narrow_terminal(self):
        with patch.object(routing_common, "status", return_value={}):
            app = RoutetopApp(
                url="https://valhalla.example",
                refresh_seconds=999,
            )
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause(0.3)
                self.assertFalse(app.query_one("#resources").has_class("stacked"))
            app = RoutetopApp(
                url="https://valhalla.example",
                refresh_seconds=999,
            )
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.pause(0.3)
                self.assertTrue(app.query_one("#resources").has_class("stacked"))


if __name__ == "__main__":
    unittest.main()
