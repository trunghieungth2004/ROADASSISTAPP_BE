import os
import sys
import unittest
from datetime import datetime, timezone

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import coverage


class CoverageTests(unittest.TestCase):
    def test_parse_windows(self) -> None:
        self.assertEqual(
            coverage.parse_windows("05:00-23:00, 06:00-09:30"),
            [(300, 1380), (360, 570)],
        )

    def test_intervals_clip_to_now(self) -> None:
        zone = timezone.utc
        until = datetime(2026, 1, 1, 10, 0, tzinfo=zone)
        spans = coverage.intervals([(300, 1380)], 1, zone, until)
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0][0], datetime(2026, 1, 1, 5, 0, tzinfo=zone))
        self.assertEqual(spans[0][1], until)

    def test_gap_classification_uses_boot_intervals(self) -> None:
        zone = timezone.utc
        until = datetime(2026, 1, 1, 12, 0, tzinfo=zone)
        segments = [
            datetime(2026, 1, 1, 2, 0, tzinfo=zone),
            datetime(2026, 1, 1, 2, 30, tzinfo=zone),
            datetime(2026, 1, 1, 8, 0, tzinfo=zone),
            datetime(2026, 1, 1, 8, 30, tzinfo=zone),
        ]
        report = coverage.source_report(
            {"id": "voh3", "windows": "00:00-12:00"},
            segments,
            [(0, 720)],
            1,
            zone,
            until,
            [(datetime(2026, 1, 1, 6, 0, tzinfo=zone), until)],
            300,
        )
        kinds = {
            (gap["from"], gap["to"]): gap["kind"]
            for gap in report["gaps"]
        }
        self.assertEqual(
            kinds[(
                "2026-01-01T02:30:00+00:00",
                "2026-01-01T08:00:00+00:00",
            )],
            "host_down",
        )
        self.assertEqual(
            kinds[(
                "2026-01-01T08:30:00+00:00",
                "2026-01-01T12:00:00+00:00",
            )],
            "capture_gap",
        )
        self.assertEqual(report["segments"], 4)


if __name__ == "__main__":
    unittest.main()
