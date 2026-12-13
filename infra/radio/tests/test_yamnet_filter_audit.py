import os
import sys
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import yamnet_filter_audit


class YamnetFilterAuditTests(unittest.TestCase):
    def test_report_separates_skips_from_race_misses(self) -> None:
        scores = [
            {
                "path": "/data/segments/music-skipped.mp3",
                "music_only": 1,
                "skipped": 1,
                "scored_at": "2026-12-12T05:53:37+00:00",
                "error": None,
                "features": "{\"siren\": 0.15, \"horn\": 0.0}",
                "top_classes": "[[\"Music\", 60]]",
            },
            {
                "path": "/data/segments/music-raced.mp3",
                "music_only": 1,
                "skipped": 0,
                "scored_at": "2026-12-12T05:53:37+00:00",
                "error": None,
                "features": "{\"siren\": 0.2}",
                "top_classes": "[[\"Music\", 60]]",
            },
            {
                "path": "/data/segments/speech.mp3",
                "music_only": 0,
                "skipped": 0,
                "scored_at": "2026-12-12T05:53:37+00:00",
                "error": None,
                "features": "{}",
                "top_classes": "[[\"Speech\", 60]]",
            },
        ]
        jobs = {
            "/data/segments/music-skipped.mp3": {
                "status": "SKIPPED",
                "source": "vov91",
            },
            "/data/segments/music-raced.mp3": {
                "status": "DONE",
                "source": "vov91",
            },
            "/data/segments/speech.mp3": {
                "status": "DONE",
                "source": "vov91",
            },
        }
        transcripts = [
            {
                "source": "vov91",
                "segment": "music-raced.mp3",
                "ts": "2026-12-12T05:53:42+00:00",
            },
            {
                "source": "vov91",
                "segment": "speech.mp3",
                "ts": "2026-12-12T05:53:42+00:00",
            },
            {"source": "vov91", "segment": "old.mp3"},
        ]
        report = yamnet_filter_audit.build_report(
            scores,
            jobs,
            transcripts,
        )
        self.assertEqual(report["musicOnly"], 2)
        self.assertEqual(report["skipped"], 1)
        self.assertEqual(report["missed"], 1)
        self.assertEqual(report["skipRate"], 0.5)
        self.assertEqual(report["queueStatus"], {"SKIPPED": 1, "DONE": 1})
        self.assertEqual(report["transcriptsMissingScores"], 1)
        self.assertEqual(report["transcriptsMusicOnly"], 1)
        self.assertEqual(report["transcriptsMusicAfterScore"], 1)
        self.assertEqual(report["transcriptsMusicBeforeScore"], 0)
        self.assertEqual(report["transcriptsSkipped"], 0)
        self.assertEqual(
            report["skippedFeatureHitsAtLeastPointOne"]["siren"],
            1,
        )
        self.assertEqual(
            report["skippedTopClasses"][0],
            ["Music", 60],
        )

    def test_decode_ignores_invalid_payloads(self) -> None:
        self.assertEqual(yamnet_filter_audit.decode("not-json"), {})
        self.assertEqual(yamnet_filter_audit.decode("[]"), {})
        self.assertEqual(yamnet_filter_audit.decode_pairs("{}"), [])
        self.assertEqual(
            yamnet_filter_audit.decode("{\"siren\": 0.5}"),
            {"siren": 0.5},
        )


if __name__ == "__main__":
    unittest.main()
