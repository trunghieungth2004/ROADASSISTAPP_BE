import unittest

from radiotop.app import (
    PipelineScreen,
    ProviderScreen,
    gazetteer_status,
    resolver_status,
)


class PipelineStatusTests(unittest.TestCase):
    def test_spatialite_pipeline_is_green(self):
        health = {
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
                "path": "/data/gazetteer/current/hcmc_gazetteer.sqlite",
                "schemaVersion": 1,
                "spatialiteVersion": "5.0.1",
                "entries": 40940,
                "counts": {"roads": 32736},
            },
            "extractor": {
                "resolver": {
                    "engine": "spatialite",
                    "lastSuccessAt": "2026-12-18T10:00:00+00:00",
                    "lastError": None,
                },
            },
        }
        self.assertEqual(
            gazetteer_status(health),
            ("SPATIALITE", "bold green"),
        )
        self.assertEqual(
            resolver_status(health),
            ("SPATIALITE", "bold green"),
        )
        body = PipelineScreen(health)._body()
        self.assertIn("SPATIALITE", body)
        self.assertIn("5.0.1", body)
        self.assertIn("40940", body)

    def test_schema3_counts_and_resolver_latency_are_shown(self):
        health = {
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
                "path": "/data/gazetteer/current/hcmc_gazetteer.sqlite",
                "schemaVersion": 3,
                "spatialiteVersion": "5.0.1",
                "entries": 39677,
                "counts": {
                    "roads": 29922,
                    "roadComponents": 41577,
                    "intersections": 52983,
                    "derivedIntersections": 0,
                    "anchors": 9710,
                    "poiAnchors": 9710,
                    "aliases": 125701,
                },
            },
            "extractor": {
                "resolver": {
                    "engine": "spatialite",
                    "latencyMsP50": 12.0,
                    "latencyMsP95": 44.0,
                    "lastLatencyMs": 20.0,
                    "lastError": None,
                },
            },
        }
        body = PipelineScreen(health)._body()
        self.assertIn("schema       3", body)
        self.assertIn("roads        29922", body)
        self.assertIn("components   41577", body)
        self.assertIn("derived 0", body)
        self.assertIn("anchors      9710  poi 9710", body)
        self.assertIn("aliases      125701", body)
        self.assertIn("p50 12.0ms  p95 44.0ms  last 20.0ms", body)

    def test_json_config_is_flagged_as_legacy_error(self):
        health = {
            "gazetteer": {
                "path": "/data/gazetteer/current/hcmc_gazetteer.json",
                "format": "json",
            },
        }
        self.assertEqual(
            gazetteer_status(health),
            ("LEGACY-CONFIG", "bold red"),
        )
        self.assertEqual(
            resolver_status(health),
            ("UNKNOWN", "dim"),
        )

    def test_json_path_wins_over_stale_pipeline_label(self):
        health = {
            "gazetteer": {
                "pipeline": "spatialite",
                "path": "/data/gazetteer/current/hcmc_gazetteer.json",
            },
        }
        self.assertEqual(
            gazetteer_status(health),
            ("LEGACY-CONFIG", "bold red"),
        )

    def test_resolver_error_is_red(self):
        health = {
            "extractor": {
                "resolver": {
                    "engine": "spatialite",
                    "lastError": "HTTP 503",
                },
            },
        }
        self.assertEqual(
            resolver_status(health),
            ("ERROR", "bold red"),
        )

    def test_pipeline_screen_shows_ingest_worker_and_retention(self):
        health = {
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
            },
            "extractor": {
                "resolver": {"engine": "spatialite", "lastError": None},
            },
            "workerMusic": {
                "enabled": True,
                "checked": 12,
                "skipped": 3,
                "errors": 4,
                "errorsLastHour": 1,
                "consecutiveErrors": 0,
                "lastSuccessAt": "2026-12-22T15:00:00+00:00",
                "lastError": "HTTP 502",
                "lastErrorAt": "2026-12-22T14:00:00+00:00",
            },
            "sources": [{
                "id": "voh3",
                "capture_running": True,
                "capture_failures": 2,
                "capture_exits_last_hour": 1,
                "capture_stalls_last_hour": 0,
                "last_capture_exit_at": "2026-12-22T14:30:00+00:00",
                "last_capture_exit_reason": "capture exited with code 1: HTTP 502",
                "last_segment_at": "2026-12-22T15:00:00+00:00",
                "cadence": {
                    "alert": None,
                    "lastGapSeconds": 60,
                    "emptyStreak": 0,
                    "gapsLastHour": 0,
                },
            }],
            "retention": {
                "bytes": 512 * 1024 ** 2,
                "limitBytes": 2 * 1024 ** 3,
                "count": 4,
                "oldestAgeSeconds": 3600,
                "newestAgeSeconds": 600,
                "path": "/data/retained-audio",
            },
        }
        body = PipelineScreen(health, tz_offset=7)._body()
        self.assertIn("WORKER MUSIC", body)
        self.assertIn("last hour 1", body)
        self.assertIn("consecutive 0", body)
        self.assertIn("HTTP 502", body)
        self.assertIn("INGEST", body)
        self.assertIn("[voh3] capturing", body)
        self.assertIn("exits/h        1", body)
        self.assertIn("capture exited with code 1: HTTP 502", body)
        self.assertIn("512.0 MB / 2.0 GB  25%", body)
        self.assertIn("4 files", body)

    def test_provider_screen_shows_gemini_circuit(self):
        health = {
            "providers": {},
            "extractor": {
                "geminiCircuit": {
                    "state": "open",
                    "failures": 3,
                    "threshold": 3,
                    "cooldownSeconds": 900,
                    "lastStatus": 429,
                    "lastOpenedAt": "2026-12-23T10:00:00+00:00",
                },
                "lastGeminiAttempts": 2,
                "lastGeminiRetries": 1,
            },
        }
        body = ProviderScreen(health, tz_offset=7)._body()
        self.assertIn("GEMINI RESILIENCE", body)
        self.assertIn("circuit     open", body)
        self.assertIn("failures    3/3  cooldown 900s", body)
        self.assertIn("attempts 2  retries 1", body)

    def test_missing_health_fields_do_not_crash(self):
        self.assertEqual(
            gazetteer_status({}),
            ("UNKNOWN", "bold yellow"),
        )
        self.assertEqual(
            resolver_status({}),
            ("UNKNOWN", "dim"),
        )


if __name__ == "__main__":
    unittest.main()


class OnceOutputTests(unittest.TestCase):
    def test_once_prints_health_with_pipeline_and_resolver(self):
        import io
        import json
        import sys
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from radiotop.__main__ import main

        health = {
            "gazetteer": {
                "pipeline": "spatialite",
                "format": "spatialite",
                "path": "/data/gazetteer/current/hcmc_gazetteer.sqlite",
                "entries": 40940,
            },
            "extractor": {
                "resolver": {
                    "engine": "spatialite",
                    "lastSuccessAt": "2026-12-18T10:00:00+00:00",
                    "lastError": None,
                },
            },
        }

        class FakeClient:
            def __init__(self, url, secret):
                self.url = url
                self.secret = secret

            def health(self):
                return health

            def close(self):
                return None

        output = io.StringIO()
        with patch.object(sys, "argv", ["radiotop", "--once"]):
            with patch("radiotop.__main__.load_secret", return_value="secret"):
                with patch("radiotop.__main__.RadioClient", FakeClient):
                    with redirect_stdout(output):
                        main()
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["gazetteer"]["pipeline"], "spatialite")
        self.assertEqual(payload["extractor"]["resolver"]["engine"], "spatialite")
