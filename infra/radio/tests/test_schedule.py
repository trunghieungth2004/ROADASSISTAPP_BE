import unittest
from dataclasses import replace
from datetime import datetime

from app.config import load_settings
from app.schedule import (
    active_now,
    off_air_state,
    parse_windows,
    window_state,
)


class FakeSource:
    def __init__(
        self,
        windows: str = "",
        off_air: str = "",
        quiet: str = "",
    ):
        self.windows = windows
        self.off_air = off_air
        self.quiet = quiet


class ScheduleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = replace(load_settings(), active_windows="05:00-23:00")

    def test_parse_windows(self) -> None:
        self.assertEqual(
            parse_windows("05:00-23:00, 00:00-02:00"),
            [(300, 1380), (0, 120)],
        )
        self.assertEqual(parse_windows(""), [])

    def test_global_window(self) -> None:
        self.assertTrue(
            active_now(self.settings, moment=datetime(2026, 12, 5, 6, 0))
        )
        self.assertFalse(
            active_now(self.settings, moment=datetime(2026, 12, 5, 23, 30))
        )
        self.assertFalse(
            active_now(self.settings, moment=datetime(2026, 12, 5, 0, 30))
        )

    def test_per_source_window_overrides_global(self) -> None:
        source = FakeSource(windows="06:00-23:00")
        self.assertFalse(
            active_now(
                self.settings,
                source,
                moment=datetime(2026, 12, 5, 5, 30),
            )
        )
        self.assertTrue(
            active_now(
                self.settings,
                source,
                moment=datetime(2026, 12, 5, 6, 30),
            )
        )

    def test_wraparound_window(self) -> None:
        self.settings = replace(
            self.settings,
            active_windows="23:00-02:00",
        )
        self.assertTrue(
            active_now(self.settings, moment=datetime(2026, 12, 5, 23, 30))
        )
        self.assertTrue(
            active_now(self.settings, moment=datetime(2026, 12, 5, 1, 0))
        )
        self.assertFalse(
            active_now(self.settings, moment=datetime(2026, 12, 5, 12, 0))
        )

    def test_window_state(self) -> None:
        self.assertEqual(
            window_state(
                self.settings,
                moment=datetime(2026, 12, 5, 3, 0),
            ),
            "off-hours",
        )

    def test_off_air_and_quiet(self) -> None:
        off_air = FakeSource(off_air="23:00-05:00")
        quiet = FakeSource(quiet="02:00-06:00")
        self.assertEqual(
            off_air_state(
                self.settings,
                off_air,
                moment=datetime(2026, 12, 5, 0, 30),
            ),
            "off-air",
        )
        self.assertEqual(
            off_air_state(
                self.settings,
                quiet,
                moment=datetime(2026, 12, 5, 3, 0),
            ),
            "quiet",
        )
        self.assertEqual(
            off_air_state(
                self.settings,
                quiet,
                moment=datetime(2026, 12, 5, 7, 0),
            ),
            "live",
        )


if __name__ == "__main__":
    unittest.main()
