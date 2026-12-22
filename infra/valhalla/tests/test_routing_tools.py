import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import routing_audit
import routing_coverage
import routing_health


class RoutingToolsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = self.directory.name
        directory = os.path.join(self.root, "runtime", "routing-health")
        os.makedirs(directory)
        rows = [
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "ok": True,
                "statusCode": 200,
                "latencyMs": 100,
                "smokeStatusCode": 200,
                "smokeTripStatus": 0,
                "smokeLatencyMs": 200,
                "version": "3.9.3",
            },
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "ok": False,
                "statusCode": 200,
                "latencyMs": 300,
                "smokeStatusCode": 500,
                "smokeTripStatus": None,
                "smokeLatencyMs": 400,
                "version": "3.9.3",
            },
        ]
        with open(os.path.join(directory, "health.jsonl"), "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")

    def test_audit_counts_and_percentiles(self):
        report = routing_audit.build(self.root, 1)
        self.assertEqual(report["summary"]["probes"], 2)
        self.assertEqual(report["summary"]["ok"], 1)
        self.assertEqual(report["summary"]["degraded"], 1)
        self.assertEqual(report["summary"]["smokeSuccess"], 0.5)
        self.assertEqual(report["summary"]["smokeP50Ms"], 200)

    def test_coverage_groups_hours(self):
        report = routing_coverage.build(self.root, 1)
        self.assertEqual(report["summary"]["probes"], 2)
        self.assertEqual(report["summary"]["smokeOk"], 1)
        self.assertEqual(len(report["hours"]), 1)

    def test_tiles_stale_reason_checks_age(self):
        now = datetime.now(timezone.utc)
        fresh = (now - __import__("datetime").timedelta(days=2)).isoformat()
        stale = (now - __import__("datetime").timedelta(days=10)).isoformat()
        self.assertIsNone(
            routing_health.tiles_stale_reason(fresh, 9, now=now)
        )
        reason = routing_health.tiles_stale_reason(stale, 9, now=now)
        self.assertIsNotNone(reason)
        self.assertIn("stale", reason)

    def test_trim_history_removes_old_rows(self):
        path = os.path.join(self.root, "runtime", "routing-health", "history.jsonl")
        old = {
            "ts": "2020-01-01T00:00:00+00:00",
            "ok": True,
        }
        recent = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "ok": True,
        }
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(old) + "\n")
            handle.write(json.dumps(recent) + "\n")
        removed = routing_health.trim_history(path, 30)
        self.assertEqual(removed, 1)
        with open(path, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"])


if __name__ == "__main__":
    unittest.main()
