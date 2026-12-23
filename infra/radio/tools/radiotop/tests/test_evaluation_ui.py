import unittest

from radiotop.client import RadioError
from radiotop.app import (
    EvaluationScreen,
    RadiotopApp,
    evaluation_cards_text,
    evaluation_check_body,
    evaluation_header_text,
    evaluation_history_body,
)


REPORT = {
    "generatedAt": "2026-12-24T02:30:05+00:00",
    "verdict": "warn",
    "durationSeconds": 2.4,
    "summary": {
        "checks": 8,
        "passed": 7,
        "warned": 1,
        "failed": 0,
        "skipped": 0,
    },
    "metrics": {
        "overridePassRate": 1.0,
        "overrideFailed": 0,
        "archiveAcceptRate": 0.9,
        "archiveRecords": 10,
        "fuzzyTop1Recall": 0.8,
        "fuzzySamples": 60,
        "coverageMin": 0.99,
        "resolverLatencyP95": 1200.0,
        "fallbackRate": 0.4,
        "queueRecentFailed": 14,
        "queueNewFailed": 2,
        "queueFailed": 229,
        "queuePending": 0,
        "queueDone": 20000,
        "queueSkipped": 3000,
    },
    "checks": [
        {
            "id": "overrides.alignment",
            "area": "overrides",
            "label": "Override alignment",
            "value": 1.0,
            "unit": "ratio",
            "baseline": 1.0,
            "delta": 0.0,
            "threshold": "failed=0",
            "status": "pass",
            "detail": "3/3 passed, failed 0",
        },
        {
            "id": "provider.fallback",
            "area": "pipeline",
            "label": "Cloudflare fallback rate",
            "value": 0.4,
            "unit": "ratio",
            "baseline": 0.3,
            "delta": 0.1,
            "threshold": ">0.35 warn, >0.60 fail",
            "status": "warn",
            "detail": "4/10 fallback",
        },
        {
            "id": "queue.failures",
            "area": "pipeline",
            "label": "New queue failures",
            "value": 2,
            "unit": "count",
            "baseline": 0,
            "delta": 2,
            "threshold": ">=1 warn, >=5 fail",
            "status": "warn",
            "detail": "new 2; total failed 229; recent 2d 14",
        },
    ],
    "details": {
        "overrides": {"failures": []},
        "archive": {
            "rejectedExamples": [{
                "label": "Cộng Hòa",
                "reasons": ["ambiguous_components"],
            }],
        },
        "fuzzy": {"failures": []},
        "queue": {
            "recentFailedExamples": [{
                "path": "/data/segments/old.mp3",
                "error": "radio extract API rate limited",
                "category": "rate_limit",
            }],
            "newFailedExamples": [{
                "path": "/data/segments/new.mp3",
                "error": "Invalid input shape: {1,80}",
                "category": "asr_shape",
            }],
        },
    },
}

HISTORY = [
    {
        "generatedAt": "2026-12-23T02:30:00+00:00",
        "verdict": "pass",
        "durationSeconds": 2.1,
        "summary": {
            "checks": 8,
            "passed": 8,
            "warned": 0,
            "failed": 0,
            "skipped": 0,
        },
        "metrics": {
            "overridePassRate": 1.0,
            "archiveAcceptRate": 0.91,
            "fuzzyTop1Recall": 0.82,
            "coverageMin": 0.99,
            "fallbackRate": 0.3,
            "queueRecentFailed": 0,
        },
    },
    {
        "generatedAt": "2026-12-24T02:30:05+00:00",
        "verdict": "warn",
        "durationSeconds": 2.4,
        "summary": REPORT["summary"],
        "metrics": REPORT["metrics"],
    },
]


class EvaluationClient:
    def __init__(self, evaluation=True, eval_failed=False):
        self.evaluation_enabled = evaluation
        self.eval_failed = eval_failed

    def health(self):
        evaluation = None
        if self.evaluation_enabled:
            evaluation = {
                "available": True,
                "verdict": "fail" if self.eval_failed else "warn",
                "generatedAt": REPORT["generatedAt"],
                "ageSeconds": 120,
                "stale": False,
                "checks": REPORT["summary"],
                "failed": 1 if self.eval_failed else 0,
                "warned": 0 if self.eval_failed else 1,
            }
        return {
            "sources": [],
            "providers": {},
            "today": {},
            "extractor": {"gate": {}, "resolver": {"engine": "spatialite"}},
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
            },
            "queue": {},
            "host": {"resources": {}},
            "worker_running": True,
            "dry_run": False,
            "publish_enabled": True,
            "publish_paused": False,
            "evaluation": evaluation,
        }

    def events(self, after):
        return {"seq": 0, "events": []}

    def incidents(self, after, view="grouped"):
        return {"seq": 0, "incidents": [], "summary": {}}

    def audit(self):
        return {"available": False, "report": {}}

    def evaluation(self):
        if not self.evaluation_enabled:
            raise RadioError("evaluation unavailable")
        report = dict(REPORT)
        if self.eval_failed:
            report = dict(report)
            report["verdict"] = "fail"
        return {
            "available": True,
            "report": report,
            "history": HISTORY,
            "summary": {
                "available": True,
                "verdict": report["verdict"],
                "generatedAt": report["generatedAt"],
                "ageSeconds": 120,
                "stale": False,
                "checks": report["summary"],
                "failed": report["summary"].get("failed", 0),
                "warned": report["summary"].get("warned", 0),
            },
        }

    def hotspots(self, days=7):
        return {"totals": {}, "roads": []}


class EvaluationUiTests(unittest.IsolatedAsyncioTestCase):
    def test_header_cards_check_and_history_helpers(self):
        text, style = evaluation_header_text({
            "available": True,
            "summary": {
                "available": True,
                "verdict": "warn",
                "ageSeconds": 120,
                "stale": False,
                "checks": REPORT["summary"],
                "failed": 0,
                "warned": 1,
            },
        })
        self.assertIn("WARN", text)
        self.assertIn("passed 7/8", text)
        self.assertEqual(style, "bold yellow")
        cards = evaluation_cards_text(REPORT, HISTORY)
        self.assertIn("override 100.0%", cards)
        self.assertIn("fallback 40.0%", cards)
        self.assertIn("failures 2 ▲2", cards)
        self.assertIn("coverage", cards)
        check_body = evaluation_check_body(
            REPORT["checks"][1],
            REPORT,
            HISTORY,
        )
        self.assertIn("CHECK provider.fallback", check_body)
        self.assertIn("delta", check_body)
        self.assertIn("HISTORY", check_body)
        self.assertIn("TREND" if False else "trend", check_body.lower())
        queue_body = evaluation_check_body(
            REPORT["checks"][2],
            REPORT,
            HISTORY,
        )
        self.assertIn("CHECK queue.failures", queue_body)
        self.assertIn("/data/segments/new.mp3", queue_body)
        self.assertNotIn("/data/segments/old.mp3", queue_body)
        history_body = evaluation_history_body(HISTORY[1])
        self.assertIn("verdict", history_body)
        self.assertIn("overridePassRate", history_body)
        self.assertIn("queueNewFailed", history_body)

    async def test_evaluation_tab_focus_detail_and_history(self):
        app = RadiotopApp(EvaluationClient(), refresh_seconds=999)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.7)
            await pilot.press("E")
            await pilot.pause(0.3)
            header = str(app.query_one("#evaluation-header").render())
            cards = str(app.query_one("#evaluation-cards").render())
            self.assertIn("WARN", header)
            self.assertIn("passed 7/8", header)
            self.assertIn("override 100.0%", cards)
            self.assertEqual(app.screen.focused.id, "evaluation-table")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, EvaluationScreen)
            self.assertIn("CHECK overrides.alignment", app.screen.body)
            await pilot.press("escape")
            await pilot.pause(0.2)
            await pilot.press("h")
            await pilot.pause(0.3)
            self.assertEqual(app.pane.evaluation_view, "history")
            table = app.query_one("#evaluation-table")
            self.assertEqual(table.row_count, 2)
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, EvaluationScreen)
            self.assertIn("RUN 2026-12-24T02:30:05", app.screen.body)

    async def test_evaluation_failure_marks_radio_badge_warn(self):
        app = RadiotopApp(EvaluationClient(eval_failed=True), refresh_seconds=999)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.7)
            self.assertEqual(app.pane._pane_badge, "WARN")
            header = str(app.query_one("#header").render())
            self.assertIn("FAIL", header)

    async def test_missing_evaluation_endpoint_shows_empty_state(self):
        app = RadiotopApp(EvaluationClient(evaluation=False), refresh_seconds=999)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.7)
            await pilot.press("E")
            await pilot.pause(0.3)
            header = str(app.query_one("#evaluation-header").render())
            self.assertIn("no evaluation yet", header)
            self.assertIn("No evaluation report yet", str(
                app.query_one("#evaluation-cards").render()
            ))


if __name__ == "__main__":
    unittest.main()
