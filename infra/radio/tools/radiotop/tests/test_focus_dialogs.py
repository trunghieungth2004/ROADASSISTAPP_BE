import unittest

from radiotop.app import (
    IncidentScreen,
    PipelineScreen,
    ProviderScreen,
    RadiotopApp,
    HelpScreen,
    audit_strip,
)


class FocusClient:
    def __init__(self, incidents=None):
        self.incident_records = incidents or []

    def health(self):
        return {
            "sources": [],
            "providers": {},
            "today": {},
            "extractor": {
                "gate": {},
                "resolver": {"engine": "spatialite"},
            },
            "queue": {},
            "host": {"resources": {}},
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
            },
        }

    def events(self, after):
        return {"seq": 0, "events": []}

    def incidents(self, after, view="grouped"):
        return {
            "seq": max(
                (int(item.get("seq", 0)) for item in self.incident_records),
                default=0,
            ),
            "incidents": list(self.incident_records),
            "summary": {"confirmed": len(self.incident_records)},
        }

    def audit(self):
        return {
            "available": True,
            "report": {
                "summary": {
                    "overrideFailed": 0,
                    "ledgerQuarantined": 0,
                    "ledgerCrossScopeOutliers": 0,
                    "ledgerMissingEntityMetadata": 0,
                    "geoOutsideBoundary": 0,
                    "geoScopeConflicts": 0,
                },
            },
        }

    def hotspots(self, days=7):
        return {"totals": {}, "roads": []}


class RadioFocusDialogTests(unittest.IsolatedAsyncioTestCase):
    async def test_table_focus_enter_detail_and_pane_keys(self):
        incident = {
            "seq": 1,
            "source": "voh3",
            "engine": "gemini",
            "type": "ACCIDENT",
            "candidateState": "confirmed",
            "matchedLabel": "Test Road",
            "segmentStart": "2026-12-19T00:00:00+00:00",
            "confidence": 0.9,
        }
        app = RadiotopApp(FocusClient([incident]), refresh_seconds=999, tz_offset_hours=7)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.8)
            self.assertEqual(app.screen.focused.id, "incidents-table")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, IncidentScreen)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "incidents-table")
            await pilot.press("e")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "events-log")
            await pilot.press("i")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "incidents-table")
            await pilot.press("question_mark")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, HelpScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            await pilot.press("P")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, ProviderScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            await pilot.press("I")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, PipelineScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "incidents-table")

    async def test_empty_incident_state_has_guidance(self):
        app = RadiotopApp(FocusClient([]), refresh_seconds=999)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.7)
            header = str(app.query_one("#incidents-header").render())
            self.assertIn("no incidents match filters", header)
            self.assertIn("r refresh", header)


    async def test_incident_detail_shows_provenance_latency_and_backfill(self):
        record = {
            "seq": 2,
            "type": "CONGESTION",
            "matchedLabel": "Cộng Hòa",
            "candidateState": "confirmed",
            "providerConfidence": 0.95,
            "confidence": 0.91,
            "fallback": False,
            "matchMethod": "fuzzy",
            "matchScore": 91.5,
            "matchMargin": 4.2,
            "collisionCount": 1,
            "extractionLatencyMs": 123.4,
            "resolverLatencyMs": 12.5,
            "locationPrecision": "segment",
            "entityId": "road:fixture",
            "componentId": "road:fixture:c0",
            "backfill": {"status": "resolved", "method": "clues"},
            "backfillQuarantineReason": None,
        }
        summary = str(IncidentScreen(record)._summary())
        self.assertIn("fuzzy", summary)
        self.assertIn("score 91.5", summary)
        self.assertIn("margin 4.2", summary)
        self.assertIn("collision 1", summary)
        self.assertIn("extract 123.4ms", summary)
        self.assertIn("resolve 12.5ms", summary)
        self.assertIn("precision segment", summary)
        self.assertIn("entity road:fixture", summary)
        self.assertIn("component road:fixture:c0", summary)
        self.assertIn("resolved / clues", summary)
        self.assertIn("quarantine -", summary)

    def test_audit_strip_uses_current_audit_metrics(self):
        text, bad = audit_strip({
            "summary": {
                "overrideFailed": 1,
                "ledgerQuarantined": 2,
                "ledgerCrossScopeOutliers": 3,
                "ledgerMissingEntityMetadata": 0,
                "geoOutsideBoundary": 4,
                "geoScopeConflicts": 0,
            },
            "ledger": {
                "quarantinedCount": 2,
                "crossScopeOutlierCount": 3,
                "missingEntityMetadataCount": 0,
                "overrideAlignment": {"failed": 1},
            },
            "geo": {
                "outsideBoundaryCount": 4,
                "scopeConflictCount": 0,
            },
        })
        self.assertTrue(bad)
        self.assertIn("override fail 1", text)
        self.assertIn("quarantined 2", text)
        self.assertIn("outliers 3", text)
        self.assertIn("missing 0", text)
        self.assertIn("outside 4", text)
        self.assertIn("scope 0", text)
        legacy_text, legacy_bad = audit_strip({
            "missed": 0,
            "unlabeledSkips": 0,
            "errors": 0,
        })
        self.assertFalse(legacy_bad)
        self.assertIn("override fail -", legacy_text)


if __name__ == "__main__":
    unittest.main()
