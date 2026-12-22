import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.worker import RadioWorker, cleanup_temp_wavs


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


class FakeAsr:
    def transcribe(self, path):
        return {"text": "tin giao thong", "chunks": []}


class FakeExtractor:
    def __init__(self, extraction):
        self.extraction = extraction
        self.calls = 0

    def extract(self, text, source=None, timing=None, **kwargs):
        self.calls += 1
        return dict(self.extraction)


class FakeIncidents:
    def record(self, source_id, source, segment, text, extraction, timing=None):
        records = []
        for incident in extraction.get("incidents", []):
            record = {
                "seq": len(records) + 1,
                "type": incident.get("type"),
                "matchedLabel": incident.get("matchedLabel"),
                "publishable": bool(incident.get("testPublishable")),
                "cleared": bool(incident.get("cleared")),
                "outOfScope": bool(incident.get("testOutOfScope")),
                "overrideReject": bool(incident.get("testOverrideReject")),
                "locationQuality": incident.get("testQuality", "specific"),
                "confidence": incident.get("confidence", 0.95),
                "lat": incident.get("lat"),
                "lng": incident.get("lng"),
            }
            records.append(record)
        return records


class FakePublisher:
    def __init__(self):
        self.extractions = []

    def publish(self, extraction, source):
        self.extractions.append((extraction, source))
        return {
            "published": len(extraction.get("incidents", [])),
            "queued": 0,
            "cleared": 0,
        }


class WorkerPublishFilterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = SimpleNamespace(
            segment_seconds=60,
            segment_overlap_seconds=0,
            keep_audio=True,
            min_confidence=0.9,
            active_windows="",
            timezone="UTC",
            recent_audio_dir="",
            data_dir=self.directory.name,
            queue_db=os.path.join(self.directory.name, "queue.db"),
            outbox_dir=self.directory.name,
        )
        self.worker = RadioWorker.__new__(RadioWorker)
        self.worker._metrics = {"voh3": {}}
        self.worker.settings = self.settings
        self.worker.sources = {
            "voh3": SimpleNamespace(
                name="VOH3",
                frequency="FM 95.6",
                windows="",
                off_air="",
                quiet="",
            )
        }
        self.worker._retain_recent = lambda path, source_id: None
        self.worker._overlap_path = lambda path, source_id: path
        self.worker._note_cadence = lambda *args: 0
        self.worker._previous_start = lambda source_id, start: None
        self.worker.events = FakeEvents()

    def test_process_file_archives_audio_when_retention_enabled(self):
        from app.config import RuntimeSettings

        self.worker.runtime_settings = RuntimeSettings(
            self.directory.name,
            1.0,
        )
        path = os.path.join(
            self.directory.name,
            "segment-20261221-120000.mp3",
        )
        with open(path, "wb") as handle:
            handle.write(b"audio-bytes")
        extraction = {
            "text": "tin giao thong",
            "engine": "gemini",
            "incidents": [],
            "decision": {"isTrafficIncident": False, "reason": "none"},
            "gate": "keyword_candidate",
            "shadow": False,
            "repeat": False,
        }
        self.worker.asr = FakeAsr()
        self.worker.extractors = {"voh3": FakeExtractor(extraction)}
        self.worker.incidents = FakeIncidents()
        self.worker.publisher = FakePublisher()
        self.worker.process_file(path, "voh3", keep=True)
        target = os.path.join(
            self.directory.name,
            "retained-audio",
            "voh3",
            "segment-20261221-120000.mp3",
        )
        self.assertTrue(os.path.exists(target))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"audio-bytes")

    def test_move_failed_archives_audio_when_retention_enabled(self):
        from app.config import RuntimeSettings

        self.worker.runtime_settings = RuntimeSettings(
            self.directory.name,
            1.0,
        )
        failed_dir = os.path.join(self.directory.name, "failed")
        self.worker.sources["voh3"].failed_dir = failed_dir
        path = os.path.join(
            self.directory.name,
            "segment-20261221-120100.mp3",
        )
        with open(path, "wb") as handle:
            handle.write(b"failed-audio")
        self.worker._move_failed(path, "voh3")
        self.assertFalse(os.path.exists(path))
        self.assertTrue(
            os.path.exists(os.path.join(failed_dir, os.path.basename(path)))
        )
        archived = os.path.join(
            self.directory.name,
            "retained-audio",
            "voh3",
            os.path.basename(path),
        )
        self.assertTrue(os.path.exists(archived))
        with open(archived, "rb") as handle:
            self.assertEqual(handle.read(), b"failed-audio")

    def test_publishable_record_filters_all_nonpublishable_states(self):
        allowed = [
            {"publishable": True},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.95, "locationQuality": "specific"},
        ]
        blocked = [
            {"publishable": False, "cleared": False, "type": "FLOOD",
             "confidence": 0.95},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.95, "locationQuality": "generic"},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.95, "outOfScope": True},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.95, "overrideReject": True},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.95, "outsideRegionCue": "cau thang long"},
            {"publishable": False, "cleared": True, "type": "FLOOD",
             "confidence": 0.5},
            {"publishable": False, "cleared": True, "type": "UNKNOWN",
             "confidence": 0.95},
        ]
        for record in allowed:
            self.assertTrue(self.worker._publishable_record(record))
        for record in blocked:
            self.assertFalse(self.worker._publishable_record(record))

    def test_process_file_publishes_only_publishable_and_cleared(self):
        path = os.path.join(
            self.directory.name,
            "segment-20261215-120000.mp3",
        )
        with open(path, "wb") as handle:
            handle.write(b"audio")
        incidents = [
            {"type": "CONGESTION", "matchedLabel": "Watch Rd",
             "lat": 10.7, "lng": 106.7, "confidence": 0.85,
             "quote": "a", "testPublishable": False},
            {"type": "FLOOD", "matchedLabel": "Confirmed Rd",
             "lat": 10.8, "lng": 106.7, "confidence": 0.95,
             "quote": "b", "testPublishable": True},
            {"type": "ACCIDENT", "matchedLabel": "Cleared Rd",
             "lat": 10.81, "lng": 106.7, "confidence": 0.95,
             "quote": "c", "cleared": True, "testPublishable": False},
            {"type": "FLOOD", "matchedLabel": "Ward Rd",
             "lat": 10.82, "lng": 106.7, "confidence": 0.95,
             "quote": "d", "testPublishable": False,
             "testQuality": "generic"},
            {"type": "FLOOD", "matchedLabel": "Low Conf Rd",
             "lat": 10.83, "lng": 106.7, "confidence": 0.7,
             "quote": "e", "testPublishable": False},
        ]
        extraction = {
            "text": "tin giao thong",
            "engine": "gemini",
            "incidents": incidents,
            "decision": {"isTrafficIncident": True, "reason": "ok"},
            "gate": "keyword_candidate",
            "shadow": False,
            "repeat": False,
        }
        extractor = FakeExtractor(extraction)
        publisher = FakePublisher()
        self.worker.asr = FakeAsr()
        self.worker.extractors = {"voh3": extractor}
        self.worker.incidents = FakeIncidents()
        self.worker.publisher = publisher
        result = self.worker.process_file(path, "voh3", keep=True)
        self.assertEqual(len(publisher.extractions), 1)
        published, source = publisher.extractions[0]
        labels = [item["matchedLabel"] for item in published["incidents"]]
        self.assertEqual(labels, ["Confirmed Rd", "Cleared Rd"])
        self.assertEqual(source["station"], "VOH3")
        self.assertIn("heardAt", source)
        self.assertEqual(result["metrics"]["asrLatencySeconds"] >= 0, True)
        self.assertIn("processingLagSeconds", result["metrics"])

    def test_process_file_does_not_publish_when_all_filtered(self):
        path = os.path.join(
            self.directory.name,
            "segment-20261215-120100.mp3",
        )
        with open(path, "wb") as handle:
            handle.write(b"audio")
        extraction = {
            "text": "tin",
            "incidents": [{
                "type": "FLOOD",
                "matchedLabel": "Watch Rd",
                "lat": 10.7,
                "lng": 106.7,
                "confidence": 0.95,
                "quote": "a",
                "testPublishable": False,
            }],
            "decision": {"isTrafficIncident": True, "reason": "ok"},
            "shadow": False,
            "repeat": False,
        }
        publisher = FakePublisher()
        self.worker.asr = FakeAsr()
        self.worker.extractors = {"voh3": FakeExtractor(extraction)}
        self.worker.incidents = FakeIncidents()
        self.worker.publisher = publisher
        result = self.worker.process_file(path, "voh3", keep=True)
        self.assertEqual(publisher.extractions, [])
        self.assertEqual(result["publish"]["published"], 0)

    def test_cleanup_temp_wavs_removes_only_wav(self):
        with tempfile.TemporaryDirectory() as directory:
            wav = os.path.join(directory, "leftover.wav")
            keep = os.path.join(directory, "keep.txt")
            open(wav, "w").close()
            open(keep, "w").close()
            self.assertEqual(cleanup_temp_wavs(directory), 1)
            self.assertFalse(os.path.exists(wav))
            self.assertTrue(os.path.exists(keep))

    def test_skip_music_calls_score_and_skips_job(self):
        directory = self.directory.name
        path = os.path.join(directory, "segment-20261215-120000.mp3")
        open(path, "w").close()
        self.worker._music_url = "http://music-gate:8093/score"
        self.worker._music_timeout = 2
        self.worker._music_errors = 0
        self.worker._music_checked = 0
        self.worker._music_skips = 0
        self.worker._previous_start = lambda source_id, start: None
        self.worker._last_segment_start = {"voh3": None}
        self.worker._cadence = {"voh3": {}}
        self.worker._remove = lambda value: os.unlink(value)
        skipped = []
        self.worker.queue = SimpleNamespace(skip=lambda job_id: skipped.append(job_id))
        response = SimpleNamespace(
            status_code=200,
            json=lambda: {"musicOnly": True, "mode": "skip"},
        )
        with patch("app.worker.httpx.post", return_value=response) as post:
            result = self.worker._skip_music(path, "voh3", 7)
        self.assertTrue(result)
        self.assertEqual(skipped, [7])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.worker._music_skips, 1)
        self.assertEqual(post.call_args.kwargs["json"]["path"], path)
        self.assertEqual(self.worker.music_health()["errors"], 0)

    def test_skip_music_fails_open_on_timeout(self):
        import httpx

        directory = self.directory.name
        path = os.path.join(directory, "segment-20261215-120000.mp3")
        open(path, "w").close()
        self.worker._music_url = "http://music-gate:8093/score"
        self.worker._music_timeout = 2
        self.worker._music_errors = 0
        self.worker._music_checked = 0
        self.worker._music_skips = 0
        with patch(
            "app.worker.httpx.post",
            side_effect=httpx.ReadTimeout("timed out"),
        ):
            result = self.worker._skip_music(path, "voh3", 8)
        self.assertFalse(result)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(self.worker.music_health()["errors"], 1)


if __name__ == "__main__":
    unittest.main()
