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


if __name__ == "__main__":
    unittest.main()
