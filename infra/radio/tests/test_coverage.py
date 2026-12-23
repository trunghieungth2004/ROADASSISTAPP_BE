import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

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

    def _queue_db(self, root: str) -> str:
        runtime = os.path.join(root, "runtime")
        os.makedirs(runtime, exist_ok=True)
        path = os.path.join(runtime, "queue.db")
        connection = sqlite3.connect(path)
        connection.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                source_id TEXT NOT NULL
            )
            """
        )
        connection.commit()
        connection.close()
        return path

    def _insert_job(self, path: str, job_path: str, status: str, source: str) -> None:
        connection = sqlite3.connect(path)
        connection.execute(
            "INSERT INTO jobs (path, status, source_id) VALUES (?, ?, ?)",
            (job_path, status, source),
        )
        connection.commit()
        connection.close()

    def test_queue_segments_include_skipped_and_failed(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = self._queue_db(root)
            self._insert_job(path, "/data/segments/segment-20260101-010000.mp3", "DONE", "voh3")
            self._insert_job(path, "/data/segments/segment-20260101-010030.mp3", "SKIPPED", "voh3")
            self._insert_job(path, "/data/segments/segment-20260101-010100.mp3", "FAILED", "voh3")
            self._insert_job(path, "/data/segments/segment-20260101-010130.mp3", "PENDING", "voh3")
            self._insert_job(path, "/data/segments/segment-20260101-010200.mp3", "RUNNING", "voh3")
            self._insert_job(path, "/data/sources/vov91/segments/segment-20260101-010230.mp3", "DONE", "vov91")
            self._insert_job(path, "/archive/segment-20260101-010030.mp3", "DONE", "voh3")
            self._insert_job(path, "/data/segments/not-a-segment.mp3", "DONE", "voh3")
            loaded = coverage.load_queue_segments(os.path.join(root, "runtime"), "voh3")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded, [
                datetime(2026, 1, 1, 1, 0, tzinfo=timezone.utc),
                datetime(2026, 1, 1, 1, 0, 30, tzinfo=timezone.utc),
                datetime(2026, 1, 1, 1, 1, tzinfo=timezone.utc),
            ])
            other = coverage.load_queue_segments(os.path.join(root, "runtime"), "vov91")
            self.assertEqual(other, [
                datetime(2026, 1, 1, 1, 2, 30, tzinfo=timezone.utc),
            ])

    def test_queue_segments_missing_database_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(
                coverage.load_queue_segments(os.path.join(root, "runtime"), "voh3")
            )

    def test_build_uses_queue_segments_and_transcript_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            config = os.path.join(root, "config")
            transcripts = os.path.join(root, "runtime", "transcripts", "voh3")
            os.makedirs(config, exist_ok=True)
            os.makedirs(transcripts, exist_ok=True)
            with open(os.path.join(config, "sources.json"), "w", encoding="utf-8") as handle:
                json.dump({"sources": [{
                    "id": "voh3",
                    "name": "VOH3",
                    "windows": "00:00-23:59",
                }]}, handle)
            stamp = (
                datetime.now(timezone.utc) - timedelta(minutes=2)
            ).replace(second=0, microsecond=0)
            with open(os.path.join(transcripts, "segments.jsonl"), "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "segment": "segment-a",
                    "segmentStart": stamp.isoformat(),
                }) + "\n")
            first = coverage.build(root, 1, "UTC", 5)
            self.assertEqual(first["sources"][0]["segments"], 1)
            path = self._queue_db(root)
            base = stamp.strftime("%Y%m%d-%H%M%S")
            next_base = (stamp + timedelta(seconds=30)).strftime("%Y%m%d-%H%M%S")
            self._insert_job(path, f"/data/segments/segment-{base}.mp3", "DONE", "voh3")
            self._insert_job(path, f"/data/segments/segment-{next_base}.mp3", "SKIPPED", "voh3")
            second = coverage.build(root, 1, "UTC", 5)
            self.assertEqual(second["sources"][0]["segments"], 2)


if __name__ == "__main__":
    unittest.main()
