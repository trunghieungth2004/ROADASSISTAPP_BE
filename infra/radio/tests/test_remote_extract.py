import json
import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from app.config import load_settings
from app.geocode import GazetteerEntry, GazetteerMatch
from app.remote_extract import RemoteExtractor


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class EmptyGazetteer:
    def match(self, text: str, limit: int = 8):
        return []


class PointGazetteer:
    def __init__(self):
        self.entry = GazetteerEntry(
            name="Trường Chinh",
            aliases=("truong chinh",),
            lat=10.82,
            lng=106.63,
            kind="road",
            points=((10.81, 106.63), (10.82, 106.63)),
            ambiguous=True,
            generic=False,
            in_hcmc=True,
            manual=False,
        )

    def match(self, text: str, limit: int = 8):
        return [GazetteerMatch(self.entry, "truong chinh", 20.0)]


class RemoteExtractorTests(unittest.TestCase):
    def setUp(self):
        self.transcripts = tempfile.TemporaryDirectory()
        self.addCleanup(self.transcripts.cleanup)
        self.settings = replace(
            load_settings(),
            radio_extract_url="https://example.test/radio/extract",
            radio_extract_secret="secret",
            transcript_dir=self.transcripts.name,
            gate_config_path="",
            gate_mode="log_only",
        )

    @patch("app.remote_extract.httpx.post")
    def test_calls_gemini_without_candidates(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Không có địa điểm",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "Không phải giao thông",
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        result = extractor.extract("Không có địa điểm")
        self.assertTrue(post.called)
        self.assertEqual(post.call_args.kwargs["json"]["candidates"], [])
        self.assertEqual(result["incidents"], [])
        self.assertFalse(result["decision"]["isTrafficIncident"])

    @patch("app.remote_extract.httpx.post")
    def test_rate_limit_starts_cooldown(self, post):
        post.return_value = FakeResponse({}, status_code=429)
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        first = extractor.extract("Ngập nặng ở Cầu Sài Gòn")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            first["decision"]["reason"],
            "Gemini rate limited",
        )
        second = extractor.extract("Ngập nặng ở Cầu Sài Gòn")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(
            second["decision"]["reason"],
            "rate limit cooldown",
        )

    @patch("app.remote_extract.httpx.post")
    def test_empty_transcript_skips_backend(self, post):
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        result = extractor.extract("   ")
        self.assertFalse(post.called)
        self.assertEqual(result["incidents"], [])
        self.assertFalse(result["decision"]["isTrafficIncident"])

    @patch("app.remote_extract.httpx.post")
    def test_records_gemini_called_and_gate_mode(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Ngập nặng ở Cầu Sài Gòn",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "not traffic",
                    },
                    "fallbackReason": "incomplete",
                }
            }
        )
        extractor = RemoteExtractor(self.settings, PointGazetteer())
        result = extractor.extract(
            "Ngập nặng ở Cầu Sài Gòn",
            source={"segment": "one.mp3"},
            timing={
                "segmentStart": "2026-11-29T04:49:21+00:00",
                "segmentEnd": "2026-11-29T04:49:51+00:00",
                "processedAt": "2026-11-29T04:50:03+00:00",
                "durationSeconds": 30.0,
                "gapBeforeSeconds": 30.0,
            },
        )
        directory = os.path.join(
            self.settings.transcript_dir,
            "voh3",
        )
        name = sorted(os.listdir(directory))[-1]
        with open(
            os.path.join(directory, name),
            encoding="utf-8",
        ) as handle:
            record = json.loads(handle.readline())
        self.assertTrue(record["gemini"]["called"])
        self.assertEqual(record["gemini"]["fallbackReason"], "incomplete")
        self.assertEqual(result["fallbackReason"], "incomplete")
        self.assertEqual(record["gate"]["mode"], "log_only")
        self.assertEqual(
            record["segmentStart"],
            "2026-11-29T04:49:21+00:00",
        )
        self.assertEqual(record["gapBeforeSeconds"], 30.0)

    @patch("app.remote_extract.httpx.post")
    def test_duplicate_transcript_skips_gemini(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Ngập nặng ở Cầu Sài Gòn",
                    "incidents": [{
                        "type": "FLOOD",
                        "lat": 10.7997,
                        "lng": 106.7218,
                        "confidence": 0.94,
                        "cleared": False,
                        "quote": "Ngập nặng ở Cầu Sài Gòn",
                    }],
                    "decision": {
                        "isTrafficIncident": True,
                        "reason": "flood",
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, PointGazetteer())
        first = extractor.extract(
            "Ngập nặng ở Cầu Sài Gòn",
            source={"segment": "one.mp3"},
        )
        second = extractor.extract(
            "Ngập nặng ở Cầu Sài Gòn",
            source={"segment": "two.mp3"},
        )
        self.assertEqual(post.call_count, 1)
        self.assertTrue(first["incidents"])
        self.assertEqual(second["incidents"], [])
        self.assertEqual(second["gate"], "duplicate_transcript")

    @patch("app.remote_extract.httpx.post")
    def test_clear_transcript_bypasses_dedupe_and_gate(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Ngập đã hết ở Cầu Sài Gòn",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "cleared",
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, PointGazetteer())
        extractor.extract(
            "Ngập nặng ở Cầu Sài Gòn",
            source={"segment": "one.mp3"},
        )
        extractor.extract(
            "Ngập đã hết ở Cầu Sài Gòn",
            source={"segment": "two.mp3"},
        )
        self.assertEqual(post.call_count, 2)

    @patch("app.remote_extract.httpx.post")
    def test_network_error_skips_instead_of_failing(self, post):
        post.side_effect = httpx.ConnectError("name resolution")
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        result = extractor.extract("Va chạm ở Trường Chinh")
        self.assertEqual(result["incidents"], [])
        self.assertFalse(result["decision"]["isTrafficIncident"])
        self.assertIn("unreachable", result["decision"]["reason"])

    @patch("app.remote_extract.httpx.post")
    def test_sends_candidate_points(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Va chạm ở Trường Chinh",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "test",
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, PointGazetteer())
        extractor.extract("Va chạm ở Trường Chinh")
        candidate = post.call_args.kwargs["json"]["candidates"][0]
        self.assertEqual(
            candidate["points"],
            [[10.81, 106.63], [10.82, 106.63]],
        )
        self.assertEqual(
            candidate["components"],
            [[[10.81, 106.63], [10.82, 106.63]]],
        )
        self.assertTrue(candidate["ambiguous"])
        self.assertFalse(candidate["generic"])
        self.assertTrue(candidate["inHcmc"])
        self.assertFalse(candidate["manual"])
        self.assertEqual(candidate["componentCount"], 1)
        self.assertEqual(candidate["componentSpanMeters"], 0.0)


    @patch("app.remote_extract.httpx.post")
    def test_timeout_is_not_retried_by_default(self, post):
        post.side_effect = httpx.ReadTimeout("read operation timed out")
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        result = extractor.extract("Va chạm ở Trường Chinh")
        self.assertEqual(post.call_count, 1)
        self.assertIn("unreachable", result["decision"]["reason"])

    @patch("app.remote_extract.httpx.post")
    def test_provider_fallback_counters_are_accurate(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Va chạm ở Trường Chinh",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "fallback",
                    },
                    "provider": "cloudflare",
                    "fallbackReason": "provider_error",
                }
            }
        )
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        extractor.extract("Va chạm ở Trường Chinh")
        health = extractor.health()
        self.assertEqual(health["providers"]["gemini"]["failures"], 1)
        self.assertEqual(health["providers"]["cloudflare"]["success"], 1)
        self.assertEqual(health["fallback"]["total"], 1)
        self.assertEqual(
            health["fallback"]["byReason"],
            {"provider_error": 1},
        )

    @patch("app.remote_extract.httpx.post")
    def test_connect_error_retries_only_when_configured(self, post):
        import os

        post.side_effect = httpx.ConnectError("dns")
        previous = os.environ.get("RADIO_EXTRACT_RETRY_ATTEMPTS")
        os.environ["RADIO_EXTRACT_RETRY_ATTEMPTS"] = "2"
        try:
            extractor = RemoteExtractor(self.settings, EmptyGazetteer())
            extractor.extract("Va chạm ở Trường Chinh")
        finally:
            if previous is None:
                os.environ.pop("RADIO_EXTRACT_RETRY_ATTEMPTS", None)
            else:
                os.environ["RADIO_EXTRACT_RETRY_ATTEMPTS"] = previous
        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
