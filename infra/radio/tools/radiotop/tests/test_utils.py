import unittest
from datetime import datetime, timedelta, timezone

from radiotop.app import (
    IncidentScreen,
    format_timestamp,
    human_bytes,
    segment_age,
    sparkline,
)


class UtilsTests(unittest.TestCase):
    def test_sparkline_scales_values(self):
        line = sparkline([1, 2, 4], width=3)
        self.assertEqual(len(line), 3)
        self.assertLess(line[0], line[-1])

    def test_human_bytes(self):
        self.assertEqual(human_bytes(512), "512.0 B")
        self.assertEqual(human_bytes(2048), "2.0 KB")

    def test_timestamp_defaults_to_utc(self):
        self.assertEqual(
            format_timestamp("2026-11-29T00:00:00+00:00", 0),
            "2026-11-29 00:00:00 UTC",
        )

    def test_timestamp_applies_offset(self):
        self.assertEqual(
            format_timestamp("2026-11-29T00:00:00+00:00", 7),
            "2026-11-29 07:00:00 UTC+7",
        )

    def test_segment_age(self):
        value = (
            datetime.now(timezone.utc) - timedelta(seconds=90)
        ).isoformat()
        self.assertEqual(segment_age(value), "1m")


class DetailTests(unittest.TestCase):
    def test_rejected_detail_shows_override_reason(self):
        screen = IncidentScreen({
            "candidateState": "rejected",
            "overrideAction": "reject",
            "overrideReason": "quote is out of scope",
            "matchedLabel": "Nguyễn Thị Định",
            "type": "CONGESTION",
        })
        text = str(screen._summary())
        self.assertIn("reject", text)
        self.assertIn("quote is out of scope", text)


if __name__ == "__main__":
    unittest.main()
