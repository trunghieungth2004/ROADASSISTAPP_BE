import os
import tempfile
import unittest
from datetime import datetime, timezone

from app.capture import (
    _capture_command,
    _capture_log_reason,
    _is_hls,
    _reconnect_flags,
    segment_start,
    segment_timing,
)
from app.sources import SourceConfig


class FakeSettings:
    stream_url = "https://stream.example/live.m3u8"
    stream_user_agent = "RoadAssistRadio/1.0"
    segment_seconds = 30
    segments_dir = "/data/segments"


SOURCE = SourceConfig(
    id="voh3",
    name="VOH3",
    frequency="FM 95.6 MHz",
    url="https://stream.example/live.m3u8",
    enabled=True,
    priority=10,
    gate_config_path="/config/gate.json",
    segments_dir="/data/segments",
    failed_dir="/data/failed",
    outbox_dir="/data/outbox",
    capture_log="/data/capture.log",
    transcripts_dir="/data/transcripts/voh3",
)


class CaptureFlagsTests(unittest.TestCase):
    def test_hls_url(self):
        self.assertTrue(
            _is_hls("https://stream.example/live.m3u8?token=abc")
        )
        self.assertTrue(
            _is_hls("https://stream.example/LIVE.M3U8")
        )

    def test_non_hls_url(self):
        self.assertFalse(
            _is_hls("https://stream.example/live.mp3")
        )

    def test_hls_omits_reconnect_at_eof(self):
        flags = _reconnect_flags("https://stream.example/live.m3u8")
        self.assertNotIn("-reconnect_at_eof", flags)
        self.assertIn("-reconnect", flags)
        self.assertIn("-reconnect_streamed", flags)

    def test_non_hls_keeps_reconnect_at_eof(self):
        flags = _reconnect_flags("https://stream.example/live.mp3")
        self.assertIn("-reconnect_at_eof", flags)

    def test_hls_command_has_strftime_and_no_at_eof(self):
        command = _capture_command(FakeSettings(), SOURCE)
        self.assertEqual(command[command.index("-strftime") + 1], "1")
        self.assertNotIn("-reconnect_at_eof", command)

    def test_capture_command_accepts_alternate_url(self):
        command = _capture_command(
            FakeSettings(),
            SOURCE,
            "https://backup.example/live.m3u8",
        )
        self.assertIn("https://backup.example/live.m3u8", command)
        self.assertNotIn("https://stream.example/live.m3u8", command)

    def test_capture_log_reason_reports_http_status(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "capture.log")
            with open(path, "wb") as handle:
                handle.write(b"old\n")
            offset = os.path.getsize(path)
            with open(path, "ab") as handle:
                handle.write(b"[https @ 0x1] HTTP error 502 Bad Gateway\n")
            reason = _capture_log_reason(path, offset, 1)
            self.assertEqual(reason, "capture exited with code 1: HTTP 502")

    def test_segmenter_refreshes_urls_from_config(self):
        import json
        from app.capture import Segmenter

        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "sources.json")
            with open(config_path, "w", encoding="utf-8") as handle:
                json.dump({"sources": [{
                    "id": "voh3",
                    "url": "https://stream.example/new.m3u8",
                    "fallback_url": "https://fallback.example/live.m3u8",
                }]}, handle)
            settings = FakeSettings()
            settings.sources_config_path = config_path
            source = SourceConfig(
                id="voh3",
                name="VOH3",
                frequency="FM 95.6 MHz",
                url="https://stream.example/live.m3u8",
                enabled=True,
                priority=10,
                gate_config_path="/config/gate.json",
                segments_dir=directory,
                failed_dir=os.path.join(directory, "failed"),
                outbox_dir=os.path.join(directory, "outbox"),
                capture_log=os.path.join(directory, "capture.log"),
                transcripts_dir=os.path.join(directory, "transcripts"),
            )
            segmenter = Segmenter(settings, source)
            segmenter._refresh_source_urls()
            self.assertEqual(segmenter.urls(), (
                "https://stream.example/new.m3u8",
                "https://fallback.example/live.m3u8",
            ))
            self.assertEqual(segmenter.exits_last_hour(), 0)


class SegmentTimingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def test_segment_start_from_filename(self):
        start = segment_start("segment-20261129-044921.mp3")
        self.assertEqual(
            start,
            datetime(2026, 11, 29, 4, 49, 21, tzinfo=timezone.utc),
        )

    def test_segment_start_ignores_other_names(self):
        self.assertIsNone(segment_start("recording.mp3"))

    def test_segment_timing_uses_start_and_mtime(self):
        path = os.path.join(
            self.directory.name,
            "segment-20261129-044921.mp3",
        )
        with open(path, "wb") as handle:
            handle.write(b"audio")
        moment = datetime(
            2026,
            11,
            29,
            4,
            49,
            51,
            tzinfo=timezone.utc,
        ).timestamp()
        os.utime(path, (moment, moment))
        timing = segment_timing(path, 30)
        self.assertEqual(
            timing["segmentStart"],
            "2026-11-29T04:49:21+00:00",
        )
        self.assertEqual(
            timing["segmentEnd"],
            "2026-11-29T04:49:51+00:00",
        )
        self.assertEqual(timing["durationSeconds"], 30.0)

    def test_segment_timing_falls_back_without_segment_name(self):
        path = os.path.join(self.directory.name, "upload.mp3")
        with open(path, "wb") as handle:
            handle.write(b"audio")
        timing = segment_timing(path, 30)
        self.assertEqual(timing["durationSeconds"], 30.0)
        self.assertIn("segmentStart", timing)


if __name__ == "__main__":
    unittest.main()
