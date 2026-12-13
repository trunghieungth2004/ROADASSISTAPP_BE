import unittest
from datetime import datetime, timedelta, timezone

from tools.compare_nodes import (
    cluster_reports,
    compare_events,
    compare_reports,
    parse_since,
    percentile,
)


def report(
    side,
    source,
    when,
    label,
    quote,
    lat=10.0,
    lng=106.0,
    publishable=True,
    incident_type="CONGESTION",
):
    return {
        "side": side,
        "source": source,
        "type": incident_type,
        "label": label,
        "quote": quote,
        "lat": lat,
        "lng": lng,
        "publishable": publishable,
        "fallback": False,
        "_time": when,
    }


def event(when, labels, state="confirmed", incident_type="CONGESTION"):
    return {
        "_time": when,
        "_labels": set(labels),
        "type": incident_type,
        "state": state,
    }


class CompareNodesTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

    def test_parse_since_relative(self):
        self.assertEqual(
            parse_since("12h", self.now),
            self.now - timedelta(hours=12),
        )
        self.assertEqual(
            parse_since("30m", self.now),
            self.now - timedelta(minutes=30),
        )
        self.assertEqual(
            parse_since("today", self.now),
            datetime(2026, 12, 12, tzinfo=timezone.utc),
        )

    def test_percentile(self):
        self.assertEqual(percentile([0, 10], 50), 5)
        self.assertEqual(percentile([0, 10], 90), 9)
        self.assertIsNone(percentile([], 50))

    def test_cluster_reports_groups_same_quote(self):
        when = self.now
        reports = [
            report("pi", "vov91", when, "A", "nguyen van linh dong xe"),
            report(
                "local",
                "vov91",
                when + timedelta(seconds=5),
                "A",
                "nguyen van linh dong xe",
            ),
            report(
                "pi",
                "vov91",
                when + timedelta(seconds=10),
                "B",
                "nguyen van linh dong xe",
            ),
            report(
                "local",
                "vov91",
                when + timedelta(seconds=12),
                "B",
                "nguyen van linh dong xe",
            ),
        ]
        clusters = cluster_reports(reports, 75, 0.72)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(len(clusters[0]), 4)

    def test_compare_reports_metrics(self):
        when = self.now
        pi = [
            report("pi", "vov91", when, "A", "alpha beta gamma delta"),
            report(
                "pi",
                "vov91",
                when + timedelta(seconds=100),
                "A",
                "one two three four five",
            ),
            report(
                "pi",
                "voh3",
                when + timedelta(seconds=200),
                "C",
                "red green blue yellow orange",
            ),
        ]
        local = [
            report("local", "vov91", when, "A", "alpha beta gamma delta"),
            report(
                "local",
                "vov91",
                when + timedelta(seconds=105),
                "B",
                "one two three four five",
            ),
            report(
                "local",
                "voh3",
                when + timedelta(seconds=205),
                "D",
                "black white purple brown",
            ),
        ]
        result = compare_reports(pi, local, when, when + timedelta(hours=1))
        self.assertEqual(result["coverage"]["both"], 2)
        self.assertEqual(result["coverage"]["piOnly"], 1)
        self.assertEqual(result["coverage"]["localOnly"], 1)
        self.assertEqual(result["labels"]["exact"], 1)
        self.assertEqual(result["labels"]["disjoint"], 1)
        self.assertEqual(result["labels"]["microF1"], 0.5)
        self.assertEqual(result["labels"]["publishableMismatch"], 1)
        self.assertEqual(result["coordinates"]["pairs"], 1)
        self.assertEqual(result["coordinates"]["max"], 0.0)

    def test_compare_events_state_and_unmatched(self):
        when = self.now
        pi = [
            event(when, ["A"], "confirmed"),
            event(when + timedelta(minutes=1), ["B"], "confirmed"),
        ]
        local = [
            event(when + timedelta(seconds=10), ["A"], "watch"),
            event(when + timedelta(minutes=2), ["C"], "confirmed"),
        ]
        result = compare_events(pi, local, when, when + timedelta(hours=1))
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["exact"], 1)
        self.assertEqual(result["stateDifference"], 1)
        self.assertEqual(result["unmatchedPi"], 1)
        self.assertEqual(result["unmatchedLocal"], 1)
        self.assertEqual(result["confirmedUnmatchedPi"], 1)
        self.assertEqual(result["confirmedUnmatchedLocal"], 1)


if __name__ == "__main__":
    unittest.main()
