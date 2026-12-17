import unittest

from radiotop.app import (
    HeaderBar,
    HotspotScreen,
    ProviderBar,
    RadiotopApp,
)


class RichClient:
    def health(self):
        return {
            "sources": [],
            "providers": {},
            "today": {
                "incidents": 4,
                "accident": 1,
                "fallback": 2,
                "fallbackRate": 0.5,
                "fallbackReasons": {"provider_error": 2},
            },
            "extractor": {},
            "queue": {"pending": 0, "failed": 0},
            "publish": {"published": 1, "apiErrors": 0},
            "publishQueue": {"pending": 0, "failed": 0},
            "dry_run": False,
            "publish_enabled": True,
            "publish_paused": False,
            "worker_running": True,
            "event_seq": 0,
            "incident_seq": 0,
            "host": {
                "uptimeSeconds": 3600,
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
                    "fan": {"rpm": 8023, "pwm": 224},
                    "platform": "pi",
                    "process": {"rssBytes": 600 * 1024**2, "threads": 24},
                },
            },
            "coral": {
                "status": "online",
                "healthy": True,
                "stale": False,
                "backend": "coral",
                "model": "yamnet_edgetpu.tflite",
                "device": {"present": True, "speed": "5000", "bus": "4"},
                "latencyMs": 2.1,
                "p95LatencyMs": 3.0,
                "runs": 10,
                "scored": 11,
                "missed": 0,
                "lastScoredAt": "2026-12-15T15:00:00+00:00",
            },
            "music": {
                "mode": "skip",
                "scored": 11,
                "musicOnly": 4,
                "skipped": 4,
                "missed": 0,
                "stale": False,
            },
        }

    def events(self, after):
        return {"seq": 0, "events": []}

    def incidents(self, after, view="grouped"):
        return {"seq": 0, "incidents": [], "summary": {}}

    def audit(self):
        return {"available": True, "report": {"missed": 0, "unlabeledSkips": 0, "errors": 0}}

    def hotspots(self, days=7):
        return {"totals": {"roads": 0}, "roads": []}


class HealthUiTests(unittest.IsolatedAsyncioTestCase):
    async def test_header_resources_and_coral_fields(self):
        app = RadiotopApp(RichClient(), refresh_seconds=999)
        async with app.run_test() as pilot:
            await pilot.pause(0.5)
            header = str(app.query_one(HeaderBar).render())
            providers = str(app.query_one(ProviderBar).render())
            host = str(app.query_one("#host-resources").render())
            radio = str(app.query_one("#radio-resources").render())
            coral = str(app.query_one("#coral-resources").render())
            self.assertIn("RADIOTOP", header)
            self.assertIn("1 ok/0 err", header)
            self.assertIn("50.0%", providers)
            self.assertIn("provider_error:2", providers)
            self.assertIn("PI RESOURCES", host)
            self.assertNotIn("rss", host)
            self.assertNotIn("music", host)
            self.assertNotIn("queue", host)
            self.assertIn("12v fan", host)
            self.assertIn("pi fan", host)
            self.assertIn("pwm 224 (88%)", host)
            self.assertIn("8.0k rpm", host)
            self.assertIn("RADIO SERVICE", radio)
            self.assertIn("rss", radio)
            self.assertIn("music", radio)
            self.assertIn("missed", radio)
            self.assertIn("CORAL TPU", coral)
            self.assertIn("online", coral)
            self.assertNotIn("missed", coral)
            self.assertNotIn("healthy", coral)

    async def test_pi_resources_show_fan_speed_and_mode(self):
        from tui_common import pi_resources_text
        text = str(pi_resources_text(
            {
                "cpuPercent": 10.0,
                "load": {"one": 0.2, "five": 0.2, "fifteen": 0.2},
                "memory": {"usedBytes": 1024**3, "totalBytes": 8 * 1024**3, "usedPercent": 12.5},
                "dataDisk": {"usedPercent": 25.0},
                "temperatureC": 40.5,
                "throttled": "0x0",
                "fan": {"rpm": 8023, "pwm": 224},
                "platform": "pi",
            },
            {
                "ok": True,
                "tempC": 40.5,
                "fanDutyPercent": 40.0,
                "rpm": 5800.0,
                "controlMode": "curve",
            },
            None,
        ))
        self.assertIn("12v fan", text)
        self.assertIn("40%", text)
        self.assertIn("5.8k rpm", text)
        self.assertIn("curve", text)
        self.assertIn("pi fan", text)
        self.assertIn("pwm 224 (88%)", text)
        self.assertIn("8.0k rpm", text)
        self.assertIn("throttle ok", text)
        self.assertLess(text.index("temp"), text.index("12v fan"))
        self.assertLess(text.index("12v fan"), text.index("pi fan"))
        self.assertNotIn("rss", text)

    async def test_pi_resources_order_and_responsive_layout(self):
        from tui_common import pi_resources_text
        res = {
            "cpuPercent": 10.0,
            "load": {"one": 0.2, "five": 0.2, "fifteen": 0.2},
            "memory": {"usedBytes": 1024**3, "totalBytes": 8 * 1024**3, "usedPercent": 12.5},
            "dataDisk": {"usedPercent": 25.0},
            "temperatureC": 40.5,
            "throttled": "0x0",
            "uptimeSeconds": 3600,
            "model": "Raspberry Pi 5 Model B Rev 1.1",
            "platform": "pi",
        }
        text = pi_resources_text(res, None, None).plain
        self.assertIn("pi fan  n/a", text)
        self.assertIn("uptime  1.0h  Pi 5 Model B Rev 1.1", text)
        no_uptime = pi_resources_text(
            {**res, "fan": {"rpm": 8023, "pwm": 224}},
            {"ok": True, "fanDutyPercent": 40.0, "rpm": 5800.0, "controlMode": "curve"},
            None,
            include_uptime=False,
        ).plain
        self.assertNotIn("uptime", no_uptime)
        self.assertIn("model   Pi 5 Model B Rev 1.1", no_uptime)
        self.assertLess(no_uptime.index("12v fan"), no_uptime.index("pi fan"))
        self.assertLess(no_uptime.index("pi fan"), no_uptime.index("model"))
        app = RadiotopApp(RichClient(), refresh_seconds=999)
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.4)
            self.assertFalse(app.query_one("#resources").has_class("stacked"))
        app = RadiotopApp(RichClient(), refresh_seconds=999)
        async with app.run_test(size=(100, 60)) as pilot:
            await pilot.pause(0.4)
            self.assertTrue(app.query_one("#resources").has_class("stacked"))
        app = RadiotopApp(RichClient(), refresh_seconds=999)
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause(0.4)
            self.assertFalse(app.query_one("#resources").has_class("stacked"))

    async def test_main_layout_gives_incidents_room(self):
        app = RadiotopApp(RichClient(), refresh_seconds=999, tz_offset_hours=7)
        async with app.run_test(size=(144, 62)) as pilot:
            await pilot.pause(0.4)
            sources = app.query_one("#sources").region
            resources = app.query_one("#resources").region
            table = app.query_one("#incidents-table").region
            self.assertLessEqual(sources.height, 10)
            self.assertLessEqual(resources.height, 14)
            self.assertGreaterEqual(table.height, 25)
            self.assertFalse(app.query_one("#resources").has_class("stacked"))

    async def test_hotspot_dialog_is_scrollable(self):
        report = {
            "totals": {"incidents": 80},
            "roads": [
                {
                    "road": f"Road {index}",
                    "incidents": index,
                    "peakHour": 7,
                    "peakShare": 0.5,
                }
                for index in range(80)
            ],
        }
        app = RadiotopApp(RichClient(), refresh_seconds=999)
        async with app.run_test() as pilot:
            await pilot.pause(0.3)
            app.push_screen(HotspotScreen(report))
            await pilot.pause()
            screen = app.screen
            self.assertIsInstance(screen, HotspotScreen)
            self.assertEqual(
                screen.query_one("#dialog-body").__class__.__name__,
                "VerticalScroll",
            )


if __name__ == "__main__":
    unittest.main()
