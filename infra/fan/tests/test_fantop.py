import os
import sys
import unittest

FAN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, FAN_ROOT)
sys.path.insert(0, os.path.join(FAN_ROOT, "fantop"))

from fantop.app import (
    FantopApp,
    HelpScreen,
    PointForm,
    curve_points,
    settings_text,
    status_summary_text,
    validate_fixed,
    validate_point,
    validate_settings,
)
from fantop.client import FanError


class FakeClient:
    def __init__(self):
        self.mode = "curve"
        self.updated = None
        self.config_doc = {
            "mode": "curve",
            "fixed_duty_percent": 40.0,
            "interpolation": "step",
            "hysteresis_c": 0.0,
            "off_below_c": 25.0,
            "min_running_duty_percent": 30.0,
            "ramp_step_percent": 5.0,
            "critical_temp_c": 78.0,
            "curve": [
                {"temp_c": 25.0, "duty_percent": 30.0},
                {"temp_c": 40.0, "duty_percent": 40.0},
            ],
        }
        self.status_doc = {
            "ok": True,
            "controlMode": "curve",
            "fanDutyPercent": 40.0,
            "targetDutyPercent": 40.0,
            "gpioDutyPercent": 60.0,
            "tempC": 40.2,
            "rpm": 5800.0,
            "piFan": {"rpm": 8023, "pwm": 224},
        }

    def status(self):
        return dict(self.status_doc)

    def config(self):
        return dict(self.config_doc)

    def set_mode(self, mode, fixed_duty_percent=None):
        self.mode = mode
        self.config_doc["mode"] = mode
        if fixed_duty_percent is not None:
            self.config_doc["fixed_duty_percent"] = fixed_duty_percent
        return {"ok": True, "config": self.config_doc}

    def update_config(self, updates):
        self.updated = updates
        return {"ok": True, "config": self.config_doc}

    def update_curve(self, updates):
        return self.update_config(updates)

    def reset(self):
        return {"ok": True, "config": self.config_doc}


class FantopTests(unittest.IsolatedAsyncioTestCase):
    def test_validators(self):
        self.assertEqual(
            validate_point({"temp_c": "40", "duty_percent": "45"}),
            {"temp_c": 40.0, "duty_percent": 45.0},
        )
        with self.assertRaises(ValueError):
            validate_point({"temp_c": "40", "duty_percent": "101"})
        with self.assertRaises(ValueError):
            validate_point({"temp_c": "151", "duty_percent": "40"})
        self.assertEqual(validate_fixed({"duty_percent": "50"}), {"fixed_duty_percent": 50.0})
        result = validate_settings({
            "hysteresis_c": "1.5",
            "off_below_c": "",
            "min_running_duty_percent": "30",
            "ramp_step_percent": "5",
            "critical_temp_c": "78",
        })
        self.assertIsNone(result["off_below_c"])
        self.assertEqual(result["hysteresis_c"], 1.5)
        with self.assertRaises(ValueError):
            validate_settings({
                "hysteresis_c": "101",
                "off_below_c": "",
                "min_running_duty_percent": "30",
                "ramp_step_percent": "5",
                "critical_temp_c": "78",
            })
        with self.assertRaises(ValueError):
            validate_settings({
                "hysteresis_c": "1",
                "off_below_c": "-51",
                "min_running_duty_percent": "30",
                "ramp_step_percent": "5",
                "critical_temp_c": "78",
            })

    def test_formatters(self):
        config = {
            "interpolation": "step",
            "hysteresis_c": 0.0,
            "off_below_c": 25.0,
            "min_running_duty_percent": 30.0,
            "ramp_step_percent": 5.0,
            "critical_temp_c": 78.0,
        }
        text = str(settings_text(config))
        self.assertIn("offBelow 25.0C", text)
        summary = str(status_summary_text({
            "ok": True,
            "controlMode": "curve",
            "fanDutyPercent": 40.0,
            "targetDutyPercent": 40.0,
            "gpioDutyPercent": 60.0,
            "tempC": 40.2,
            "rpm": 5800.0,
            "piFan": {"rpm": 8023, "pwm": 224},
        }, config))
        self.assertIn("curve", summary)
        self.assertIn("40.0%", summary)
        self.assertIn("5.8k", summary)
        self.assertIn("pi fan", summary)
        self.assertIn("pwm 224 (88%)", summary)
        self.assertIn("8.0k rpm", summary)
        self.assertIn("firmware", summary)
        self.assertLess(summary.index("12v fan"), summary.index("pi fan"))
        self.assertLess(summary.index("pi fan"), summary.index("temp"))
        self.assertEqual(len(curve_points({"curve": [
            {"temp_c": 40, "duty_percent": 40},
            {"temp_c": 25, "duty_percent": 30},
        ]})), 2)

    async def test_app_mounts_and_toggles_mode(self):
        client = FakeClient()
        app = FantopApp(client, refresh_seconds=999)
        async with app.run_test() as pilot:
            await pilot.pause(0.4)
            table = app.query_one("#curve-table")
            self.assertEqual(table.row_count, 2)
            self.assertIn("curve", str(app.query_one("#status").render()))
            app.action_toggle_mode()
            await pilot.pause(0.3)
            self.assertEqual(client.mode, "fixed")


    async def test_table_focus_cursor_enter_edit_and_help(self):
        client = FakeClient()
        app = FantopApp(client, refresh_seconds=999)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause(0.5)
            table = app.query_one("#curve-table")
            self.assertEqual(app.screen.focused.id, "curve-table")
            await pilot.press("down")
            await pilot.pause(0.2)
            self.assertEqual(table.cursor_row, 1)
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, PointForm)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "curve-table")
            await pilot.press("question_mark")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, HelpScreen)
            await pilot.press("escape")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "curve-table")

    async def test_telemetry_error_has_retry_hint(self):
        class ErrorClient(FakeClient):
            def status(self):
                raise FanError("fan controller offline")

            def config(self):
                raise FanError("fan controller offline")

        app = FantopApp(ErrorClient(), refresh_seconds=999)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause(0.6)
            status = str(app.query_one("#status").render())
            self.assertIn("telemetry unavailable", status)
            self.assertIn("fan controller offline", status)
            self.assertIn("press r to retry", status)

if __name__ == "__main__":
    unittest.main()
