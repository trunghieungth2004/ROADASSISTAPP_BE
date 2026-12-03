import unittest
from dataclasses import replace

from app.config import load_settings
from app.dedupe import TranscriptDeduper

TEXT = "Ngập nặng tại Cầu Sài Gòn, xe di chuyển rất chậm."
CANDIDATES = [{"name": "Cầu Sài Gòn"}]
INCIDENTS = [{"type": "FLOOD", "matchedLabel": "Cầu Sài Gòn"}]


class DedupeTests(unittest.TestCase):
    def setUp(self):
        self.settings = replace(
            load_settings(),
            dedupe_window_seconds=180,
            dedupe_similarity=0.9,
            reminder_seconds=1800,
            dedupe_history=20,
        )
        self.deduper = TranscriptDeduper(self.settings)

    def test_short_window_is_a_duplicate(self):
        self.deduper.remember(
            TEXT,
            "segment-1.mp3",
            CANDIDATES,
            INCIDENTS,
            now=1000.0,
        )
        result = self.deduper.check(TEXT, CANDIDATES, now=1010.0)
        self.assertEqual(result.action, "duplicate")
        self.assertEqual(result.duplicate_of, "segment-1.mp3")
        self.assertEqual(result.incidents, [])

    def test_later_reminder_reuses_cached_incidents(self):
        self.deduper.remember(
            TEXT,
            "segment-1.mp3",
            CANDIDATES,
            INCIDENTS,
            now=1000.0,
        )
        result = self.deduper.check(TEXT, CANDIDATES, now=1300.0)
        self.assertEqual(result.action, "repeat")
        self.assertEqual(result.incidents[0]["type"], "FLOOD")

    def test_clear_bypasses_dedupe(self):
        self.deduper.remember(
            TEXT,
            "segment-1.mp3",
            CANDIDATES,
            INCIDENTS,
            now=1000.0,
        )
        result = self.deduper.check(
            "Ngập đã hết tại Cầu Sài Gòn.",
            CANDIDATES,
            now=1010.0,
        )
        self.assertEqual(result.action, "update")

    def test_new_location_bypasses_dedupe(self):
        self.deduper.remember(
            TEXT,
            "segment-1.mp3",
            CANDIDATES,
            INCIDENTS,
            now=1000.0,
        )
        result = self.deduper.check(
            TEXT,
            [{"name": "Cầu Bình Lợi"}],
            now=1010.0,
        )
        self.assertEqual(result.action, "update")

    def test_expired_reminder_is_unique(self):
        self.deduper.remember(
            TEXT,
            "segment-1.mp3",
            CANDIDATES,
            INCIDENTS,
            now=1000.0,
        )
        result = self.deduper.check(TEXT, CANDIDATES, now=4000.0)
        self.assertEqual(result.action, "none")


if __name__ == "__main__":
    unittest.main()
