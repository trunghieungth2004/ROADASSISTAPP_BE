import unittest

from radiotop.app import (
    HeaderBar,
    HotspotScreen,
    ProviderBar,
    ProviderScreen,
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

    async def test_provider_latency_and_error_telemetry(self):
        health = {
            "providers": {
                "gemini": {
                    "calls": 10,
                    "success": 9,
                    "failures": 1,
                    "latencyMsP50": 110.0,
                    "latencyMsP95": 240.0,
                    "lastLatencyMs": 200.0,
                    "timeouts": 1,
                    "rateLimited": 2,
                    "httpErrors": 3,
                    "networkErrors": 4,
                    "errorsByType": {"timeout": 1},
                    "lastSuccessAt": "2026-12-21T00:00:00+00:00",
                    "lastError": "timeout",
                },
                "cloudflare": {
                    "calls": 2,
                    "success": 2,
                    "failures": 0,
                    "latencyMsP50": 50.0,
                    "latencyMsP95": 80.0,
                    "lastLatencyMs": 60.0,
                },
            },
            "extractor": {
                "engine": "gemini",
                "fallback": {
                    "total": 1,
                    "byReason": {"provider_error": 1},
                    "lastReason": "provider_error",
                    "lastAt": "2026-12-21T00:01:00+00:00",
                },
            },
            "today": {
                "localDate": "2026-12-21",
                "incidents": 4,
                "fallback": 1,
                "fallbackRate": 0.25,
                "fallbackReasons": {"provider_error": 1},
                "extractionLatencyMsP50": 100.0,
                "extractionLatencyMsP95": 300.0,
                "resolverLatencyMsP50": 10.0,
                "resolverLatencyMsP95": 30.0,
            },
        }
        bar = ProviderBar()
        bar.update_health(health)
        rendered = str(bar.render())
        self.assertIn("p95", rendered)
        self.assertIn("240.0ms", rendered)
        self.assertIn("80.0ms", rendered)
        self.assertIn("1/0", rendered)
        body = ProviderScreen(health)._body()
        self.assertIn("p50 110.0ms", body)
        self.assertIn("p95 240.0ms", body)
        self.assertIn("last 200.0ms", body)
        self.assertIn("timeout 1", body)
        self.assertIn("rate 2", body)
        self.assertIn("http 3", body)
        self.assertIn("network 4", body)
        self.assertIn("{'timeout': 1}", body)
        self.assertIn("last reason provider_error", body)
        self.assertIn("extraction  p50 100.0ms  p95 300.0ms", body)
        self.assertIn("resolver    p50 10.0ms  p95 30.0ms", body)

    def test_radio_service_text_shows_retained_audio_usage(self):
        from tui_common import radio_service_text
        text = str(radio_service_text({
            "retention": {
                "bytes": 512 * 1024 ** 2,
                "limitBytes": 2 * 1024 ** 3,
                "count": 3,
            },
        }))
        self.assertIn("audio", text)
        self.assertIn("512.0 MB / 2.0 GB", text)
        self.assertIn("25%", text)
        self.assertIn("3 files", text)
        disabled = str(radio_service_text({
            "retention": {"bytes": 0, "limitBytes": 0, "count": 0},
        }))
        self.assertIn("0.0 B / off", disabled)
        warning = str(radio_service_text({
            "retention": {
                "bytes": 900 * 1024 ** 2,
                "limitBytes": 1024 ** 3,
                "count": 2,
            },
        }))
        self.assertIn("88%", warning)

    def test_radio_service_text_shows_worker_music_window_errors(self):
        from tui_common import radio_service_text
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        text = str(radio_service_text({
            "workerMusic": {
                "enabled": True,
                "checked": 10,
                "skipped": 2,
                "errors": 5,
                "errorsLastHour": 2,
                "consecutiveErrors": 1,
                "lastSuccessAt": (now - timedelta(seconds=30)).isoformat(),
                "lastError": "HTTP 502",
                "lastErrorAt": (now - timedelta(seconds=10)).isoformat(),
            },
        }))
        self.assertIn("wmusic", text)
        self.assertIn("2/h", text)
        self.assertIn("consec 1", text)
        self.assertIn("ok 30s", text)
        self.assertIn("err 10s ago", text)
        off = str(radio_service_text({
            "workerMusic": {"enabled": False, "errorsLastHour": 0, "consecutiveErrors": 0},
        }))
        self.assertIn("wmusic", off)
        self.assertIn("off", off)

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
