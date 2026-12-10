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
