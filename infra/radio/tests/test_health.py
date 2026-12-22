import unittest
from datetime import datetime, timezone

from app.main import _legacy_coral_alias, _summary_from_health, _today_health


class FakeIncidents:
    def __init__(self, records: list[dict]):
        self.records = records

    def since(self, _after: int, view: str = "raw") -> dict:
        return {"incidents": self.records}


class TodayHealthTest(unittest.TestCase):
    def test_counts_location_precision(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        records = [
            {
                "ts": now,
                "type": "CONGESTION",
                "candidateState": "watch",
                "locationPrecision": "segment",
            },
            {
                "ts": now,
                "type": "ACCIDENT",
                "candidateState": "confirmed",
                "locationPrecision": "intersection",
            },
            {
                "ts": now,
                "type": "CONGESTION",
                "candidateState": "watch",
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertEqual(result["incidents"], 3)
        self.assertEqual(result["precision"], {
            "segment": 1,
            "intersection": 1,
            "none": 1,
        })

    def test_ignores_records_before_local_midnight(self) -> None:
        records = [
            {
                "ts": "2020-01-01T00:00:00+00:00",
                "type": "CONGESTION",
                "candidateState": "watch",
                "locationPrecision": "segment",
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertEqual(result["incidents"], 0)
        self.assertEqual(result["precision"], {})

    def test_counts_fallback_rate_and_reasons(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        records = [
            {
                "ts": now,
                "type": "FLOOD",
                "candidateState": "confirmed",
                "engine": "cloudflare",
                "fallback": True,
                "fallbackReason": "provider_error",
            },
            {
                "ts": now,
                "type": "FLOOD",
                "candidateState": "confirmed",
                "engine": "gemini",
                "fallback": False,
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertEqual(result["fallback"], 1)
        self.assertEqual(result["fallbackRate"], 0.5)
        self.assertEqual(result["fallbackReasons"], {"provider_error": 1})
        self.assertEqual(result["recentIncidents"], 2)
        self.assertEqual(result["recentFallback"], 1)
        self.assertEqual(result["recentFallbackRate"], 0.5)



    def test_counts_extraction_and_resolver_latency_percentiles(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        records = [
            {
                "ts": now,
                "type": "FLOOD",
                "candidateState": "confirmed",
                "extractionLatencyMs": 100.0,
                "resolverLatencyMs": 10.0,
            },
            {
                "ts": now,
                "type": "FLOOD",
                "candidateState": "confirmed",
                "extractionLatencyMs": 300.0,
                "resolverLatencyMs": 30.0,
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertIsNotNone(result["extractionLatencyMsP50"])
        self.assertIsNotNone(result["extractionLatencyMsP95"])
        self.assertIsNotNone(result["resolverLatencyMsP50"])
        self.assertIsNotNone(result["resolverLatencyMsP95"])


    def test_summary_keeps_compact_sources_and_publish_fields(self) -> None:
        summary = _summary_from_health({
            "status": "ok",
            "queue": {"pending": 0},
            "publishQueue": {"pending": 0},
            "publish": {"queueSent": 2, "expired": 1},
            "sources": [{
                "id": "voh3",
                "name": "VOH3",
                "enabled": True,
                "windowState": "live",
                "capture_running": True,
                "extractor": {"large": "dropped"},
                "metrics": {"processingLagSeconds": 1.2},
                "cadence": {"alert": None},
            }],
        })
        self.assertEqual(summary["publish"]["expired"], 1)
        self.assertEqual(summary["publishQueue"]["pending"], 0)
        self.assertNotIn("extractor", summary["sources"][0])
        self.assertEqual(
            summary["sources"][0]["metrics"]["processingLagSeconds"],
            1.2,
        )
        summary = _summary_from_health({
            "status": "ok",
            "settings": {"audioRetentionGb": 2.5},
            "retention": {"bytes": 1024, "limitBytes": 2048},
        })
        self.assertEqual(summary["settings"], {"audioRetentionGb": 2.5})
        self.assertEqual(
            summary["retention"],
            {"bytes": 1024, "limitBytes": 2048},
        )

    def test_legacy_coral_alias_uses_coral_backed_music_payload(self) -> None:
        music = {
            "status": "online",
            "backend": "coral",
            "device": {"present": True},
            "runs": 5,
        }
        self.assertIs(_legacy_coral_alias(None, music), music)
        explicit = {"status": "online", "source": "coral-monitor"}
        self.assertIs(_legacy_coral_alias(explicit, music), explicit)
        self.assertIsNone(_legacy_coral_alias(None, {
            "status": "online",
            "backend": "cpu",
            "device": {"present": False},
        }))

if __name__ == "__main__":
    unittest.main()
