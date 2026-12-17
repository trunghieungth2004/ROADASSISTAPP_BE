import unittest
from datetime import datetime, timezone

from routetop.app import (
    age_text,
    coord_pair,
    overview_text,
    resources_text,
    route_detail_text,
    route_list_cells,
    route_steps_text,
    routing_resources_text,
    tiles_age,
)


class FormatTests(unittest.TestCase):
    def test_tiles_age(self):
        value = datetime.now().timestamp() - 90
        self.assertEqual(tiles_age(value), "1m")

    def test_age_text(self):
        self.assertEqual(
            age_text(datetime.now(timezone.utc).isoformat()),
            "0s",
        )
        self.assertEqual(age_text(None), "-")
        self.assertEqual(age_text("not-a-date"), "-")

    def test_coord_pair(self):
        self.assertEqual(
            coord_pair({"lat": 10.7626, "lng": 106.6602}),
            "10.7626,106.6602",
        )
        self.assertEqual(coord_pair({}), "?")

    def test_resources_include_pi_hardware(self):
        text = str(resources_text({
            "body": {
                "host": {
                    "resources": {
                        "cpuPercent": 12.5,
                        "load": {"one": 0.5, "five": 0.4, "fifteen": 0.3},
                        "memory": {
                            "usedBytes": 3 * 1024**3,
                            "totalBytes": 8 * 1024**3,
                            "usedPercent": 37.5,
                        },
                        "dataDisk": {"usedPercent": 25.0},
                        "temperatureC": 48.5,
                        "fan": {"rpm": 8023, "pwm": 224},
                        "throttled": "0x0",
                        "uptimeSeconds": 7200,
                        "platform": "pi",
                        "model": "Raspberry Pi 5 Model B Rev 1.1",
                    },
                },
            },
        }, {
            "ok": True,
            "fanDutyPercent": 40.0,
            "rpm": 5800.0,
            "controlMode": "curve",
        }))
        self.assertIn("PI RESOURCES", text)
        self.assertIn("12.5%", text)
        self.assertIn("48.5C", text)
        self.assertIn("throttle ok", text)
        self.assertIn("12v fan", text)
        self.assertIn("40%", text)
        self.assertIn("5.8k rpm", text)
        self.assertIn("curve", text)
        self.assertIn("pi fan", text)
        self.assertIn("pwm 224 (88%)", text)
        self.assertIn("8.0k rpm", text)
        self.assertIn("3.0/8.0 GB (38%)", text)
        self.assertLess(text.index("cpu"), text.index("temp"))
        self.assertLess(text.index("temp"), text.index("12v fan"))
        self.assertLess(text.index("12v fan"), text.index("pi fan"))
        self.assertLess(text.index("pi fan"), text.index("uptime"))
        self.assertNotIn("rss", text)
        self.assertIn("2.0h", text)
        self.assertIn("Pi 5 Model B Rev 1.1", text)
        self.assertNotIn("Raspberry Pi 5", text)

    def test_resources_wait_for_host_metrics(self):
        text = str(resources_text({}))
        self.assertIn("waiting for host metrics", text)

    def test_route_list_cells_render_primary_summary(self):
        cells = route_list_cells({
            "lastSeenAt": datetime.now(timezone.utc).isoformat(),
            "origin": {"lat": 10.7626, "lng": 106.6602},
            "destination": {"lat": 10.7758, "lng": 106.7019},
            "cached": True,
            "hits": 3,
            "routeCount": 5,
            "primary": {
                "distanceMeters": 6177,
                "durationSeconds": 548,
                "source": "cache",
            },
        })
        self.assertEqual(cells[0], "0s")
        self.assertEqual(cells[1], "10.7626,106.6602 -> 10.7758,106.7019")
        self.assertEqual(cells[2], "6.18")
        self.assertEqual(cells[3], "9m08")
        self.assertEqual(cells[4], "cache")
        self.assertEqual(cells[5], "-")
        self.assertEqual(cells[6], "yes x3")
        self.assertEqual(cells[7], "5")

    def test_route_list_cells_render_flags(self):
        cells = route_list_cells({
            "origin": {"lat": 10.7, "lng": 106.6},
            "destination": {"lat": 10.8, "lng": 106.7},
            "stops": [{"lat": 10.75, "lng": 106.65}],
            "cached": False,
            "routeCount": 2,
            "primary": {
                "distanceMeters": 1000,
                "durationSeconds": 60,
                "source": "valhalla",
                "hazards": 1,
                "warnings": 2,
            },
        })
        self.assertEqual(cells[5], "H1 W2 S1")

    def test_route_detail_renders_route_and_steps(self):
        route = {
            "createdAt": "2026-12-13T14:00:00Z",
            "lastSeenAt": datetime.now(timezone.utc).isoformat(),
            "hits": 2,
            "origin": {"lat": 10.7626, "lng": 106.6602},
            "destination": {"lat": 10.7758, "lng": 106.7019},
            "stops": [],
            "width": 0.9,
            "costing": "motor_scooter",
            "cached": False,
            "routeCount": 3,
            "primary": {
                "distanceMeters": 6177,
                "durationSeconds": 548,
                "source": "valhalla",
                "hazards": 0,
                "warnings": 1,
                "steps": [{
                    "kind": "turn-right",
                    "street": "Le Loi",
                    "distMeters": 1200,
                    "durationSec": 300,
                }],
            },
        }
        detail = str(route_detail_text(route))
        steps = str(route_steps_text(route))
        self.assertIn("6.18 km", detail)
        self.assertIn("9m 08s", detail)
        self.assertIn("motor_scooter", detail)
        self.assertIn("turn-right", steps)
        self.assertIn("Le Loi", steps)
        self.assertIn("1200m", steps)

    def test_route_detail_lists_stops(self):
        detail = str(route_detail_text({
            "stops": [{"lat": 10.75, "lng": 106.65}],
            "primary": {"steps": []},
        }))
        self.assertIn("stop 1", detail)
        self.assertIn("10.7500,106.6500", detail)

    def test_routing_resources_render_container_and_tiles(self):
        text = str(routing_resources_text({
            "data": {
                "containers": {
                    "valhalla": {
                        "status": "running",
                        "health": "healthy",
                        "memoryUsage": "112.8MiB / 3GiB",
                        "memoryLimitBytes": 3 * 1024**3,
                        "cpuPercent": "0.03%",
                        "restartCount": 0,
                    },
                    "caddy": {
                        "status": "running",
                        "health": "healthy",
                        "memoryUsage": "12.2MiB / 256MiB",
                        "restartCount": 0,
                    },
                },
                "tiles": {
                    "version": "20261213T122816Z",
                    "syncedAt": datetime.now(timezone.utc).isoformat(),
                    "current": "../versions/20261213T122816Z",
                    "manifestPresent": True,
                    "versions": [{"bytes": 1024**3}],
                },
                "health": {
                    "probes24h": 288,
                    "ok24h": 288,
                    "p95SmokeLatencyMs": 120,
                    "maxGapSeconds": 0,
                    "latest": {"ts": datetime.now(timezone.utc).isoformat()},
                },
            },
            "error": None,
        }))
        self.assertIn("valhalla", text)
        self.assertIn("healthy", text)
        self.assertIn("112.8MiB / 3GiB", text)
        self.assertEqual(text.count("3GiB"), 1)
        self.assertIn("restart 0", text)
        self.assertIn("20261213T122816Z", text)
        self.assertIn("manifest ok", text)
        self.assertIn("288/288", text)
        self.assertIn("100%", text)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith(" ROUTING SERVICE"))
        self.assertTrue(lines[1].startswith(" valhalla "))
        self.assertTrue(lines[2].startswith(" caddy "))
        self.assertTrue(lines[3].startswith(" tiles "))
        self.assertTrue(lines[4].startswith("         current "))
        self.assertTrue(lines[5].startswith(" health "))

    def test_route_steps_empty_state(self):
        self.assertIn("no steps recorded", str(route_steps_text({})))

    def test_overview_contains_status_and_smoke(self):
        text = str(overview_text({
            "url": "https://valhalla.example",
            "status": {
                "statusCode": 200,
                "latencyMs": 12,
                "body": {
                    "version": "3.9.3",
                    "tileset_last_modified": datetime.now().timestamp(),
                },
            },
            "smoke": {
                "statusCode": 200,
                "latencyMs": 40,
                "body": {
                    "trip": {
                        "status": 0,
                        "summary": {"length": 1000, "time": 120},
                    },
                },
            },
        }))
        self.assertIn("https://valhalla.example", text)
        self.assertIn("3.9.3", text)
        self.assertIn("1000", text)


if __name__ == "__main__":
    unittest.main()
