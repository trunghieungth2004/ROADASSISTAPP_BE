import json
import os
import sys
import tempfile
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import two_source_monitor


class TwoSourceMonitorTests(unittest.TestCase):
    def test_sample_extracts_health_fields(self) -> None:
        row = two_source_monitor.sample({
            "queue": {"pending": 2, "running": 1},
            "publishQueue": {"pending": 0},
            "publish": {"queueSent": 3, "expired": 0},
            "coral": {"status": "online", "device": {"present": True}},
            "music": {"status": "online", "scored": 10},
            "workerMusic": {"enabled": True, "errors": 0},
            "today": {"incidents": 4, "fallback": 1, "fallbackRate": 0.25},
            "host": {
                "resources": {
                    "cpuPercent": 12.5,
                    "temperatureC": 48.2,
                    "throttled": None,
                    "diskWriteBytesPerSecond": 1234.0,
                    "process": {"rssBytes": 1000},
                },
            },
            "sources": [
                {
                    "id": "voh3",
                    "capture_running": True,
                    "last_segment_at": "2026-12-13T08:00:00Z",
                    "cadence": {"alert": "gap", "gapsLastHour": 3},
                },
                {
                    "id": "vov91",
                    "capture_running": False,
                    "last_segment_at": "2026-12-13T07:59:00Z",
                    "cadence": {"alert": None, "gapsLastHour": 1},
                },
            ],
        })
        self.assertEqual(row["queue"], {"pending": 2, "running": 1})
        self.assertEqual(row["publish"], {"pending": 0})
        self.assertEqual(row["coral"]["status"], "online")
        self.assertEqual(row["cpu"], 12.5)
        self.assertEqual(row["temp"], 48.2)
        self.assertIsNone(row["throttled"])
        self.assertEqual(row["sources"]["voh3"], {
            "run": True,
            "last": "2026-12-13T08:00:00Z",
            "alert": "gap",
            "gaps": 3,
            "exits": None,
            "stalls": None,
            "lastExit": None,
            "queueWait": None,
            "asrLatency": None,
            "extractLatency": None,
            "publishLatency": None,
            "lag": None,
        })
        self.assertEqual(row["publishStats"], {"queueSent": 3, "expired": 0})
        self.assertEqual(row["music"]["scored"], 10)
        self.assertEqual(row["fallback"]["rate"], 0.25)
        self.assertEqual(row["diskWriteBytesPerSecond"], 1234.0)
        self.assertEqual(row["process"], {"rssBytes": 1000})
        self.assertFalse(row["sources"]["vov91"]["run"])
        self.assertIn("ts", row)

    def test_append_sample_creates_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "audit", "monitor.jsonl")
            two_source_monitor.append_sample(path, {"ts": "one", "queue": {}})
            two_source_monitor.append_sample(path, {"ts": "two", "queue": {}})
            with open(path, encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle]
        self.assertEqual([row["ts"] for row in rows], ["one", "two"])

    def test_error_sample_has_utc_timestamp_and_message(self) -> None:
        row = two_source_monitor.error_sample(RuntimeError("health down"))
        self.assertEqual(row["error"], "health down")
        self.assertTrue(row["ts"].endswith("+00:00"))

    def test_run_once_writes_one_sample(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "monitor.jsonl")
            original = two_source_monitor.read_health
            two_source_monitor.read_health = lambda _url, _timeout: {
                "queue": {"pending": 0},
            }
            try:
                two_source_monitor.run(
                    "http://127.0.0.1:8090/health",
                    path,
                    300,
                    10,
                    True,
                )
            finally:
                two_source_monitor.read_health = original
            with open(path, encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["queue"], {"pending": 0})


if __name__ == "__main__":
    unittest.main()
