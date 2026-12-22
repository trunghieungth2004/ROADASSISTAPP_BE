import os
import sys
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import healthcheck


class HealthcheckTests(unittest.TestCase):
    def test_source_failure_for_live_capture(self) -> None:
        failures = healthcheck.source_failures([{
            "id": "voh3",
            "enabled": True,
            "windowState": "live",
            "capture_running": False,
            "last_error": "capture exited; retrying in 60s",
        }])
        self.assertEqual(failures, [{
            "id": "voh3",
            "reason": "capture exited; retrying in 60s",
        }])

    def test_capture_stopped_without_error(self) -> None:
        failures = healthcheck.source_failures([{
            "id": "vov91",
            "enabled": True,
            "windowState": "live",
            "capture_running": False,
        }])
        self.assertEqual(failures, [{
            "id": "vov91",
            "reason": "capture stopped",
        }])

    def test_off_hours_is_not_a_failure(self) -> None:
        self.assertEqual(healthcheck.source_failures([{
            "id": "voh3",
            "enabled": True,
            "windowState": "off-hours",
            "capture_running": False,
        }]), [])
        self.assertEqual(healthcheck.source_failures([{
            "id": "vov91",
            "enabled": True,
            "windowState": "live",
            "offAirState": "quiet",
            "capture_running": False,
        }]), [])

    def test_live_source_with_stale_last_segment_is_a_failure(self) -> None:
        failures = healthcheck.source_failures([{
            "id": "voh3",
            "enabled": True,
            "windowState": "live",
            "capture_running": True,
            "last_segment_at": "2020-01-01T00:00:00+00:00",
        }])
        self.assertEqual(len(failures), 1)
        self.assertIn("no new segment", failures[0]["reason"])

    def test_disabled_source_is_not_a_failure(self) -> None:
        self.assertEqual(healthcheck.source_failures([{
            "id": "voh3",
            "enabled": False,
            "windowState": "live",
            "capture_running": False,
        }]), [])

    def test_healthy_sources(self) -> None:
        self.assertEqual(healthcheck.source_failures([{
            "id": "voh3",
            "enabled": True,
            "windowState": "live",
            "capture_running": True,
        }]), [])


    def test_coral_error_alerts_when_sources_are_live(self) -> None:
        self.assertEqual(healthcheck.coral_failure({
            "coral": {"status": "error", "lastError": "delegate"},
            "sources": [{"enabled": True, "windowState": "live"}],
        }), {"status": "error", "error": "delegate"})

    def test_coral_error_is_ignored_off_hours(self) -> None:
        self.assertIsNone(healthcheck.coral_failure({
            "coral": {"status": "error", "lastError": "delegate"},
            "sources": [{"enabled": True, "windowState": "off-hours"}],
        }))

    def test_coral_online_and_missing_are_fine(self) -> None:
        self.assertIsNone(healthcheck.coral_failure({
            "coral": {"status": "online"},
            "sources": [{"enabled": True, "windowState": "live"}],
        }))
        self.assertIsNone(healthcheck.coral_failure({"sources": []}))

    def test_music_failure_detects_stale_gate_in_live_window(self) -> None:
        body = {
            "workerMusic": {"enabled": True, "errors": 0},
            "music": {
                "status": "online",
                "healthy": True,
                "backend": "coral",
                "device": {"present": True},
                "lastScoredAt": "2020-01-01T00:00:00+00:00",
                "staleSeconds": 900,
                "pendingAgeSeconds": 0,
            },
            "sources": [{"enabled": True, "windowState": "live"}],
        }
        problem = healthcheck.music_failure(body)
        self.assertIsNotNone(problem)
        self.assertEqual(problem["status"], "stale")

    def test_music_failure_ignores_off_hours_and_disabled(self) -> None:
        body = {
            "workerMusic": {"enabled": True, "errors": 0},
            "music": {"status": "online", "staleSeconds": 9999},
            "sources": [{"enabled": True, "windowState": "off-hours"}],
        }
        self.assertIsNone(healthcheck.music_failure(body))
        body["workerMusic"]["enabled"] = False
        body["sources"][0]["windowState"] = "live"
        self.assertIsNone(healthcheck.music_failure(body))

    def test_music_failure_detects_missing_device_and_worker_errors(self) -> None:
        base = {
            "workerMusic": {"enabled": True, "errors": 0},
            "music": {
                "status": "online",
                "healthy": True,
                "backend": "coral",
                "device": {"present": False},
                "lastScoredAt": "2026-12-15T00:00:00+00:00",
                "staleSeconds": 0,
            },
            "sources": [{"enabled": True, "windowState": "live"}],
        }
        self.assertEqual(
            healthcheck.music_failure(base)["status"],
            "device",
        )
        base["music"]["device"] = {"present": True}
        base["workerMusic"]["errors"] = 2
        base["workerMusic"]["consecutiveErrors"] = 2
        self.assertEqual(
            healthcheck.music_failure(base)["status"],
            "worker_error",
        )
        base["workerMusic"]["consecutiveErrors"] = 0
        self.assertIsNone(healthcheck.music_failure(base))

    def test_publish_failure_detects_old_queue_and_drops(self) -> None:
        old = "2020-01-01T00:00:00+00:00"
        body = {
            "publishQueue": {"pending": 1, "oldestPending": old},
            "publish": {
                "staleDropped": 2,
                "expired": 1,
                "queueFailed": 0,
            },
        }
        problem = healthcheck.publish_failure(body)
        self.assertEqual(problem["kind"], "age")
        body["publishQueue"] = {"pending": 0}
        previous = {"staleDropped": 1, "expired": 1, "queueFailed": 0}
        problem = healthcheck.publish_failure(body, previous)
        self.assertEqual(problem["kind"], "staleDropped")

    def test_worker_failure_detects_pending_and_processing_lag(self) -> None:
        problem = healthcheck.worker_failure({
            "queue": {"oldestPending": "2020-01-01T00:00:00+00:00"},
        })
        self.assertEqual(problem["kind"], "worker_lag")
        problem = healthcheck.worker_failure({
            "sources": [{
                "id": "voh3",
                "metrics": {"processingLagSeconds": 500},
            }],
        })
        self.assertEqual(problem["kind"], "processing_lag")

    def test_fallback_failure_checks_rate_and_volume(self) -> None:
        body = {"today": {
            "incidents": 20,
            "fallback": 10,
            "fallbackRate": 0.5,
        }}
        self.assertEqual(
            healthcheck.fallback_failure(body, max_rate=0.35)["kind"],
            "fallback_rate",
        )
        body["today"]["incidents"] = 4
        self.assertIsNone(healthcheck.fallback_failure(body, max_rate=0.35))
        body["today"]["incidents"] = 20
        self.assertIsNone(healthcheck.fallback_failure(body, max_rate=0.6))
        recent = {"today": {
            "incidents": 400,
            "fallback": 200,
            "fallbackRate": 0.5,
            "recentIncidents": 20,
            "recentFallback": 2,
            "recentFallbackRate": 0.1,
            "fallbackReasons": {},
        }}
        self.assertIsNone(healthcheck.fallback_failure(
            recent,
            max_rate=0.35,
        ))

    def test_resource_failure_checks_throttle_and_sd_writes(self) -> None:
        body = {"host": {"resources": {
            "temperatureC": 50,
            "throttled": "0x50005",
            "diskWriteBytesPerSecond": 2_000_000,
            "memory": {"usedPercent": 50},
            "dataDisk": {"usedPercent": 30},
            "process": {"rssBytes": 1000},
        }}}
        problem = healthcheck.resource_failure(body)
        self.assertIn("throttled", problem["error"])
        self.assertIn("sd write", problem["error"])
        body["host"]["resources"]["throttled"] = "0x0"
        body["host"]["resources"]["diskWriteBytesPerSecond"] = 0
        body["host"]["resources"]["process"] = {
            "rssBytes": 2 * 1024 * 1024 * 1024,
        }
        problem = healthcheck.resource_failure(body)
        self.assertIn("rss", problem["error"])

    def test_capture_failure_detects_new_exit_and_repeat(self) -> None:
        from datetime import datetime, timezone

        exit_at = datetime.now(timezone.utc).isoformat()
        body = {"sources": [{
            "id": "voh3",
            "enabled": True,
            "windowState": "live",
            "capture_running": True,
            "last_capture_exit_at": exit_at,
            "last_capture_exit_reason": "capture exited with code 1",
            "capture_exits_last_hour": 1,
        }]}
        failures = healthcheck.capture_failure(body, previous={})
        self.assertEqual(len(failures), 1)
        self.assertIn("capture exited", failures[0]["reason"])
        repeated = healthcheck.capture_failure(
            {**body, "sources": [{
                **body["sources"][0],
                "last_capture_exit_at": None,
                "capture_exits_last_hour": 3,
            }]},
            previous={},
            threshold=2,
        )
        self.assertEqual(len(repeated), 1)
        self.assertIn("3 times", repeated[0]["reason"])


if __name__ == "__main__":
    unittest.main()
