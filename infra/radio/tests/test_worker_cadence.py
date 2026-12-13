import unittest
from collections import deque
from datetime import datetime, timezone

from app.worker import RadioWorker


class FakeEvents:
    def __init__(self):
        self.events = []

    def emit(self, source, kind, message, severity, **fields):
        self.events.append({
            "source": source,
            "kind": kind,
            "message": message,
            "severity": severity,
            **fields,
        })


class FakeSettings:
    gap_warn_seconds = 45
    empty_streak_warn = 3


class WorkerCadenceTests(unittest.TestCase):
    def setUp(self):
        self.events = FakeEvents()
        self.worker = RadioWorker.__new__(RadioWorker)
        self.worker.settings = FakeSettings()
        self.worker.events = self.events
        self.worker._gap_events = {"vov91": deque(maxlen=10)}
        self.worker._empty_streak = {"vov91": 0}
        self.worker._last_segment_start = {"vov91": None}
        self.worker._cadence = {"vov91": {}}

    def test_gap_emits_warning_and_cadence(self):
        self.worker._note_cadence(
            "vov91",
            {
                "segmentStart": "2026-11-29T04:50:00+00:00",
                "segmentEnd": "2026-11-29T04:50:30+00:00",
                "processedAt": "2026-11-29T04:50:40+00:00",
                "durationSeconds": 30.0,
                "gapBeforeSeconds": 78.0,
                "file": "segment-20261129-045000.mp3",
            },
            "tin giao thong",
            {"gate": "keyword_candidate", "decision": {"reason": "ok"}},
        )
        self.assertEqual(self.events.events[0]["kind"], "gap")
        self.assertEqual(
            self.worker._cadence["vov91"]["lastGapSeconds"],
            78.0,
        )

    def test_sixty_second_cadence_does_not_alert(self):
        self.worker.settings.segment_seconds = 60
        self.worker._note_cadence(
            "vov91",
            {
                "segmentStart": "2026-11-29T04:50:00+00:00",
                "segmentEnd": "2026-11-29T04:51:00+00:00",
                "processedAt": "2026-11-29T04:51:10+00:00",
                "durationSeconds": 60.0,
                "gapBeforeSeconds": 61.0,
                "file": "segment-20261129-045000.mp3",
            },
            "tin giao thong",
            {"gate": "keyword_candidate", "decision": {"reason": "ok"}},
        )
        self.assertEqual(self.events.events, [])

    def test_empty_streak_emits_warning(self):
        for index in range(3):
            self.worker._note_cadence(
                "vov91",
                {
                    "segmentStart": (
                        f"2026-11-29T04:5{index}:00+00:00"
                    ),
                    "segmentEnd": (
                        f"2026-11-29T04:5{index}:30+00:00"
                    ),
                    "processedAt": "2026-11-29T04:55:00+00:00",
                    "durationSeconds": 30.0,
                    "gapBeforeSeconds": 30.0,
                },
                "",
                {"gate": "empty", "decision": {"reason": "Empty transcript"}},
            )
        kinds = [event["kind"] for event in self.events.events]
        self.assertIn("empty_streak", kinds)
        self.assertEqual(self.worker._empty_streak["vov91"], 3)
        status = self.worker._cadence_status("vov91")
        self.assertEqual(status["alert"], "empty")

    def test_empty_like_accepts_too_short_gate(self):
        self.assertTrue(self.worker._empty_like(
            "",
            {"gate": "empty"},
        ))
        self.assertTrue(self.worker._empty_like(
            "abc",
            {"gate": "too_short"},
        ))
        self.assertFalse(self.worker._empty_like(
            "tin giao thong",
            {"gate": "keyword_candidate"},
        ))

    def test_previous_start_uses_last_known(self):
        self.worker.sources = {}
        self.worker._last_segment_start["vov91"] = datetime(
            2026,
            11,
            29,
            4,
            49,
            21,
            tzinfo=timezone.utc,
        )
        previous = self.worker._previous_start(
            "vov91",
            datetime(2026, 11, 29, 4, 50, 21, tzinfo=timezone.utc),
        )
        self.assertEqual(
            previous,
            datetime(2026, 11, 29, 4, 49, 21, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
