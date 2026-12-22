import unittest

from radiotop.app import RadiotopApp, SourcePanel


class FakeClient:
    def __init__(self, window_state: str, alert: str | None = None):
        self.window_state = window_state
        self.alert = alert

    def health(self):
        return {
            "sources": [{
                "id": "voh3",
                "name": "VOH3",
                "frequency": "FM 95.6",
                "enabled": True,
                "capture_running": self.window_state == "live",
                "capture_failures": 0,
                "last_segment_at": None,
                "last_error": None,
                "windowState": self.window_state,
                "offAirState": "live",
                "queue": {},
                "storage": {},
                "extractor": {},
                "cadence": {
                    "alert": self.alert,
                    "emptyStreak": 4 if self.alert == "empty" else 0,
                },
            }],
            "providers": {},
            "today": {},
            "extractor": {"gate": {}, "dedupe": {}, "transcripts": {}},
            "queue": {},
            "dry_run": True,
            "publish_enabled": False,
            "publish_paused": False,
            "worker_running": True,
            "event_seq": 0,
            "incident_seq": 0,
        }

    def events(self, after):
        return {"seq": 0, "events": []}

    def incidents(self, after, view="grouped"):
        return {"seq": 0, "incidents": [], "summary": {}}

    def audit(self):
        return {"available": False, "report": {}}

    def hotspots(self, days=7):
        return {"totals": {}, "hotspots": []}


class EventIncidentClient(FakeClient):
    def incidents(self, after, view="grouped"):
        records = [
            {
                "seq": 1,
                "ts": "2026-12-10T02:00:00+00:00",
                "source": "voh3",
                "engine": "gemini",
                "type": "CONGESTION",
                "candidateState": "confirmed",
                "matchedLabel": "Trường Chinh",
                "confidence": 0.9,
                "eventRootSeq": 1,
                "alsoLabels": ["Phạm Văn Bạch"],
            },
            {
                "seq": 2,
                "ts": "2026-12-10T02:00:00+00:00",
                "source": "voh3",
                "engine": "gemini",
                "type": "CONGESTION",
                "candidateState": "confirmed",
                "matchedLabel": "Phạm Văn Bạch",
                "confidence": 0.9,
                "eventRootSeq": 1,
                "alsoLabels": ["Trường Chinh"],
            },
        ]
        return {"seq": 2, "incidents": records, "summary": {}}


class ExitReasonClient(FakeClient):
    def health(self):
        payload = super().health()
        payload["sources"][0].update({
            "capture_exits_last_hour": 1,
            "capture_stalls_last_hour": 0,
            "last_capture_exit_at": "2026-12-22T14:30:00+00:00",
            "last_capture_exit_reason": "capture exited with code 1: HTTP 502",
        })
        self.window_state = "live"
        return payload


class TwoSourceClient(FakeClient):
    def health(self):
        payload = super().health()
        voh3 = payload["sources"][0]
        voh3.update({
            "capture_exits_last_hour": 4,
            "last_capture_exit_at": "2026-12-22T14:30:00+00:00",
            "last_capture_exit_reason": "capture exited with code 1: HTTP 502",
        })
        vov91 = dict(voh3)
        vov91.update({
            "id": "vov91",
            "name": "VOV91",
            "frequency": "FM 91.0",
            "capture_exits_last_hour": 0,
            "last_capture_exit_at": None,
            "last_capture_exit_reason": None,
        })
        payload["sources"].append(vov91)
        return payload


class SourceStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_off_hours_state(self):
        app = RadiotopApp(
            FakeClient("off-hours"),
            refresh_seconds=999,
        )
        async with app.run_test() as pilot:
            await pilot.pause(0.5)
            panel = app.query_one(SourcePanel)
            self.assertIn("OFF-HOURS", str(panel.render()))

    async def test_degraded_state(self):
        app = RadiotopApp(
            FakeClient("live", "empty"),
            refresh_seconds=999,
        )
        async with app.run_test() as pilot:
            await pilot.pause(0.5)
            panel = app.query_one(SourcePanel)
            text = str(panel.render())
            self.assertIn("DEGRADED", text)
            self.assertIn("empty", text)

    async def test_source_card_and_header_show_capture_exit_reason(self):
        app = RadiotopApp(
            ExitReasonClient("live"),
            refresh_seconds=999,
        )
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.5)
            panel = app.query_one(SourcePanel)
            text = str(panel.render())
            self.assertIn("exits 1/h", text)
            self.assertIn("HTTP 502", text)
            header = str(app.query_one("#header").render())
            self.assertIn("voh3 exit x1", header)
            self.assertEqual(app.pane._pane_badge, "WARN")

    async def test_both_source_cards_show_equal_height_exit_rows(self):
        for width in (100, 120, 140):
            self.window_state = "live"
            app = RadiotopApp(
                TwoSourceClient("live"),
                refresh_seconds=999,
            )
            async with app.run_test(size=(width, 50)) as pilot:
                await pilot.pause(0.5)
                voh3 = app.panels["voh3"]
                vov91 = app.panels["vov91"]
                voh3_text = str(voh3.render())
                vov91_text = str(vov91.render())
                self.assertIn("exits 4/h", voh3_text)
                self.assertIn("HTTP 502", voh3_text)
                self.assertIn("exits 0/h", vov91_text)
                self.assertIn("no capture exits", vov91_text)
                self.assertEqual(
                    voh3.region.height,
                    vov91.region.height,
                    f"source card heights differ at width {width}",
                )

    async def test_grouped_view_collapses_event_siblings(self):
        app = RadiotopApp(
            EventIncidentClient("live"),
            refresh_seconds=999,
        )
        async with app.run_test() as pilot:
            await pilot.pause(0.5)
            self.assertEqual(len(app.visible_incidents), 1)
            app.incident_view = "raw"
            app.rebuild_incident_table()
            self.assertEqual(len(app.visible_incidents), 2)


if __name__ == "__main__":
    unittest.main()
