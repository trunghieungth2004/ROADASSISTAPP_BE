import json
import os
import tempfile
import unittest

from tools.eval_accuracy import evaluate_overrides


class EvaluationOverrideTests(unittest.TestCase):
    def test_reports_override_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(
                os.path.join(directory, "location-overrides.json"),
                "w",
                encoding="utf-8",
            ) as handle:
                json.dump({
                    "1": {"action": "reject"},
                    "2": {
                        "action": "relocate",
                        "lat": 10.2,
                        "lng": 106.2,
                    },
                    "3": {"action": "keep"},
                }, handle)
            rows = [
                {
                    "seq": 1,
                    "candidateState": "rejected",
                    "overrideReject": True,
                },
                {
                    "seq": 2,
                    "candidateState": "confirmed",
                    "lat": 10.2,
                    "lng": 106.2,
                    "entityId": "road:x",
                    "componentId": "road:x:c0",
                },
                {
                    "seq": 3,
                    "candidateState": "confirmed",
                    "lat": 10.3,
                    "lng": 106.3,
                },
            ]
            with open(
                os.path.join(directory, "incidents.jsonl"),
                "w",
                encoding="utf-8",
            ) as handle:
                for row in rows:
                    handle.write(json.dumps(row) + "\n")
            report = evaluate_overrides(directory)
        self.assertEqual(report["overrides"], 3)
        self.assertEqual(report["passed"], 3)
        self.assertEqual(report["failed"], 0)
        self.assertEqual(report["byAction"]["reject"]["passed"], 1)
        self.assertEqual(report["byAction"]["relocate"]["passed"], 1)
        self.assertEqual(report["byAction"]["keep"]["passed"], 1)


if __name__ == "__main__":
    unittest.main()
