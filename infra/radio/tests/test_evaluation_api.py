import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RADIO_ROOT)

from app.main import _evaluation_payload, _summary_from_health


class EvaluationApiTests(unittest.TestCase):
    def test_missing_evaluation_is_unavailable_and_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = _evaluation_payload(directory)
        self.assertFalse(payload["available"])
        self.assertTrue(payload["summary"]["stale"])
        self.assertEqual(payload["history"], [])

    def test_latest_report_and_history_are_returned(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = os.path.join(directory, "audit")
            os.makedirs(audit)
            generated = datetime.now(timezone.utc).isoformat()
            with open(
                os.path.join(audit, "eval-daily.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump({
                    "generatedAt": generated,
                    "verdict": "warn",
                    "summary": {
                        "checks": 8,
                        "passed": 7,
                        "warned": 1,
                        "failed": 0,
                        "skipped": 0,
                    },
                    "metrics": {"coverageMin": 0.98},
                    "checks": [],
                }, handle)
            with open(
                os.path.join(audit, "eval-history.jsonl"),
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write(json.dumps({
                    "generatedAt": generated,
                    "verdict": "warn",
                    "metrics": {"coverageMin": 0.98},
                }) + "\n")
            payload = _evaluation_payload(directory)
        self.assertTrue(payload["available"])
        self.assertFalse(payload["summary"]["stale"])
        self.assertEqual(payload["summary"]["verdict"], "warn")
        self.assertEqual(payload["summary"]["warned"], 1)
        self.assertEqual(payload["history"][0]["verdict"], "warn")

    def test_stale_after_26_hours_and_summary_preserves_evaluation(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = os.path.join(directory, "audit")
            os.makedirs(audit)
            old = (datetime.now(timezone.utc) - timedelta(hours=27)).isoformat()
            with open(
                os.path.join(audit, "eval-daily.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump({
                    "generatedAt": old,
                    "verdict": "pass",
                    "summary": {"failed": 0, "warned": 0},
                }, handle)
            payload = _evaluation_payload(directory)
        self.assertTrue(payload["summary"]["stale"])
        summary = _summary_from_health({
            "status": "ok",
            "evaluation": payload["summary"],
        })
        self.assertEqual(summary["evaluation"]["verdict"], "pass")


if __name__ == "__main__":
    unittest.main()
