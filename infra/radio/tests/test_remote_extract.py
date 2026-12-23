import json
import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from app.config import load_settings
from app.geocode import GazetteerEntry, GazetteerMatch
from app.remote_extract import ExtractionError, RemoteExtractor


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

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


class SpanGazetteer:
    def __init__(self, span):
        self.entry = GazetteerEntry(
            name="Võ Thị Sáu",
            aliases=("vo thi sau",),
            lat=10.78,
            lng=106.69,
            kind="road",
            points=((10.77, 106.69), (10.79, 106.69)),
            ambiguous=True,
            generic=False,
            in_hcmc=True,
            manual=False,
            span_meters=span,
        )

    def match(self, text: str, limit: int = 8):
        return [GazetteerMatch(self.entry, "vo thi sau", 20.0)]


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
    def test_rate_limit_is_retryable_and_does_not_block_later_calls(self, post):
        post.return_value = FakeResponse({}, status_code=429)
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        with self.assertRaises(ExtractionError) as raised:
            extractor.extract("Ngập nặng ở Cầu Sài Gòn")
        self.assertTrue(raised.exception.retryable)
        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(post.call_count, 1)
        with self.assertRaises(ExtractionError):
            extractor.extract("Ngập nặng ở Cầu Sài Gòn")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(
            extractor.health()["providers"]["gemini"]["rateLimited"],
            2,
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
    def test_network_error_is_retryable(self, post):
        post.side_effect = httpx.ConnectError("name resolution")
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        with self.assertRaises(ExtractionError) as raised:
            extractor.extract("Va chạm ở Trường Chinh")
        self.assertTrue(raised.exception.retryable)
        self.assertIn("unreachable", str(raised.exception))

    @patch("app.remote_extract.httpx.post")
    def test_http_4xx_is_not_retryable_and_5xx_is_retryable(self, post):
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        post.return_value = FakeResponse({}, status_code=400)
        with self.assertRaises(ExtractionError) as raised:
            extractor.extract("Va chạm ở Trường Chinh")
        self.assertFalse(raised.exception.retryable)
        post.return_value = FakeResponse({}, status_code=502)
        with self.assertRaises(ExtractionError) as raised:
            extractor.extract("Va chạm ở Trường Chinh", force=True)
        self.assertTrue(raised.exception.retryable)

    @patch("app.remote_extract.httpx.post")
    def test_candidate_component_limits_match_api_contract(self, post):
        post.return_value = FakeResponse({
            "data": {
                "source": {},
                "transcript": "Kẹt xe trên đường Lê Lợi",
                "incidents": [],
                "decision": {"isTrafficIncident": False, "reason": "test"},
            }
        })
        entry = GazetteerEntry(
            name="Lê Lợi",
            aliases=("le loi",),
            lat=10.77,
            lng=106.70,
            kind="road",
            points=((10.77, 106.70), (10.78, 106.70)),
            components=(
                ((10.76, 106.69), (10.77, 106.70)),
                ((10.78, 106.70), (10.79, 106.70)),
            ),
            component_ids=tuple(f"road:x:c{i}" for i in range(180)),
            entity_ids=("road:x",),
            component_scopes=(
                ("VNM.032.001",) + tuple(f"VNM.032.{i}" for i in range(15)),
                ("VNM.032.002",),
            ),
        )
        class LargeGazetteer:
            def match(self, text, limit=8):
                return [GazetteerMatch(entry, "le loi", 20.0)]
        extractor = RemoteExtractor(self.settings, LargeGazetteer())
        extractor.extract("Kẹt xe trên đường Lê Lợi")
        candidate = post.call_args.kwargs["json"]["candidates"][0]
        self.assertEqual(len(candidate["componentIds"]), 120)
        self.assertEqual(len(candidate["componentScopes"]), 2)
        self.assertEqual(len(candidate["componentScopes"][0]), 10)
        self.assertEqual(len(candidate["components"]), 2)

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
    def test_merged_hcmc_span_is_preserved_and_clamped(self, post):
        post.return_value = FakeResponse(
            {
                "data": {
                    "source": {},
                    "transcript": "Kẹt xe trên đường Võ Thị Sáu",
                    "incidents": [],
                    "decision": {
                        "isTrafficIncident": False,
                        "reason": "test",
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, SpanGazetteer(222521.17))
        extractor.extract("Kẹt xe trên đường Võ Thị Sáu")
        candidate = post.call_args.kwargs["json"]["candidates"][0]
        self.assertEqual(candidate["componentSpanMeters"], 222521.2)
        extractor = RemoteExtractor(self.settings, SpanGazetteer(900000.0))
        extractor.extract("Kẹt xe trên đường Võ Thị Sáu", force=True)
        candidate = post.call_args.kwargs["json"]["candidates"][0]
        self.assertEqual(candidate["componentSpanMeters"], 500000.0)

    @patch("app.remote_extract.httpx.post")
    def test_provider_and_resolver_latency_telemetry_is_persisted(self, post):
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
                    "resolverEngine": "spatialite",
                    "resolverLatencyMs": 12.5,
                    "telemetry": {
                        "resolver": {
                            "calls": 1,
                            "totalLatencyMs": 12.5,
                            "rejections": 0,
                            "rejectionReasons": {},
                        },
                    },
                }
            }
        )
        extractor = RemoteExtractor(self.settings, PointGazetteer())
        result = extractor.extract(
            "Va chạm ở Trường Chinh",
            source={"segment": "one.mp3"},
        )
        self.assertIsInstance(result["latencyMs"], float)
        self.assertEqual(result["resolverLatencyMs"], 12.5)
        health = extractor.health()
        self.assertIsNotNone(health["providers"]["gemini"]["latencyMsP50"])
        self.assertEqual(health["resolver"]["lastLatencyMs"], 12.5)
        self.assertEqual(health["resolver"]["latencyMsP50"], 12.5)
        directory = os.path.join(self.settings.transcript_dir, "voh3")
        name = sorted(os.listdir(directory))[-1]
        with open(os.path.join(directory, name), encoding="utf-8") as handle:
            record = json.loads(handle.readline())
        self.assertIsNotNone(record["gemini"]["latencyMs"])
        self.assertEqual(record["gemini"]["resolverLatencyMs"], 12.5)
        self.assertIn("telemetry", record["gemini"])

    @patch("app.remote_extract.httpx.post")
    def test_timeout_failure_category_is_recorded(self, post):
        post.side_effect = httpx.ReadTimeout("read operation timed out")
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        with self.assertRaises(ExtractionError):
            extractor.extract("Va chạm ở Trường Chinh")
        health = extractor.health()
        self.assertEqual(health["providers"]["gemini"]["timeouts"], 1)
        self.assertEqual(
            health["providers"]["gemini"]["errorsByType"]["timeout"],
            1,
        )

    @patch("app.remote_extract.httpx.post")
    def test_validation_error_does_not_blame_resolver(self, post):
        post.return_value = FakeResponse(
            {
                "statusCode": 400,
                "status": "ERROR",
                "message": "Validation failed",
            },
            status_code=400,
        )
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        with self.assertRaises(RuntimeError):
            extractor.extract("Va chạm ở Trường Chinh")
        health = extractor.health()["resolver"]
        self.assertIsNone(health["lastError"])

    @patch("app.remote_extract.httpx.post")
    def test_timeout_is_not_retried_by_default(self, post):
        post.side_effect = httpx.ReadTimeout("read operation timed out")
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        with self.assertRaises(ExtractionError):
            extractor.extract("Va chạm ở Trường Chinh")
        self.assertEqual(post.call_count, 1)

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
    def test_gemini_circuit_and_retry_telemetry_are_exposed(self, post):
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
                    "geminiCircuit": {
                        "state": "open",
                        "failures": 3,
                        "threshold": 3,
                        "cooldownSeconds": 900,
                    },
                    "geminiAttempts": 2,
                    "geminiRetries": 1,
                }
            }
        )
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        extractor.extract("Va chạm ở Trường Chinh")
        health = extractor.health()
        self.assertEqual(health["geminiCircuit"]["state"], "open")
        self.assertEqual(health["geminiCircuit"]["cooldownSeconds"], 900)
        self.assertEqual(health["lastGeminiAttempts"], 2)
        self.assertEqual(health["lastGeminiRetries"], 1)

    @patch("app.remote_extract.httpx.post")
    def test_resolver_health_tracks_success_and_error(self, post):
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
                    "resolverEngine": "spatialite",
                }
            }
        )
        extractor = RemoteExtractor(self.settings, EmptyGazetteer())
        extractor.extract("Va chạm ở Trường Chinh")
        health = extractor.health()["resolver"]
        self.assertEqual(health["engine"], "spatialite")
        self.assertIsNotNone(health["lastSuccessAt"])
        self.assertIsNone(health["lastError"])
        post.return_value = FakeResponse({}, status_code=503)
        with self.assertRaises(RuntimeError):
            extractor.extract("Ngập nặng ở Cầu Sài Gòn")
        health = extractor.health()["resolver"]
        self.assertEqual(health["lastError"], "HTTP 503")

    @patch("app.remote_extract.httpx.post")
    def test_connect_error_retries_only_when_configured(self, post):
        import os

        post.side_effect = httpx.ConnectError("dns")
        previous = os.environ.get("RADIO_EXTRACT_RETRY_ATTEMPTS")
        os.environ["RADIO_EXTRACT_RETRY_ATTEMPTS"] = "2"
        try:
            extractor = RemoteExtractor(self.settings, EmptyGazetteer())
            with self.assertRaises(ExtractionError):
                extractor.extract("Va chạm ở Trường Chinh")
        finally:
            if previous is None:
                os.environ.pop("RADIO_EXTRACT_RETRY_ATTEMPTS", None)
            else:
                os.environ["RADIO_EXTRACT_RETRY_ATTEMPTS"] = previous
        self.assertEqual(post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
