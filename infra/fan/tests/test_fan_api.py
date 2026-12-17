import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

FAN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, FAN_ROOT)
sys.path.insert(0, os.path.join(FAN_ROOT, "fantop"))

from fan_control.api import FanApiServer
from fan_control.control import effective_config
from fan_control.hardware import FakePwm, FakeTach, StaticSensor
from fan_control.main import FanService
from fantop.client import FanClient, FanError


class FanApiTests(unittest.TestCase):
    def test_api_status_config_mode_curve_and_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            base_path = Path(directory) / "fan-control.json"
            settings_path = Path(directory) / "settings.json"
            status_path = Path(directory) / "status.json"
            base_path.write_text(
                Path(FAN_ROOT, "config", "fan-control.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            config, _settings = effective_config(base_path, settings_path)
            service = FanService(
                config,
                FakePwm(),
                None,
                StaticSensor(41.0),
                status_path,
                "fake",
                config_path=base_path,
                settings_path=settings_path,
            )
            service.write_status({
                "ok": True,
                "controlMode": "curve",
                "fanDutyPercent": 40.0,
                "rpm": 5800.0,
                "tempC": 41.0,
            })
            api = FanApiServer(service, host="127.0.0.1", port=0)
            api.start()
            try:
                client = FanClient(f"http://127.0.0.1:{api.port}")
                status = client.status()
                self.assertTrue(status["ok"])
                self.assertEqual(status["fanDutyPercent"], 40.0)
                config_doc = client.config()
                self.assertEqual(config_doc["mode"], "curve")
                self.assertEqual(config_doc["curve"][0]["temp_c"], 25.0)
                self.assertEqual(config_doc["curve"][1]["duty_percent"], 40.0)
                fixed = client.set_mode("fixed", 55.0)
                self.assertEqual(fixed["config"]["mode"], "fixed")
                self.assertEqual(fixed["config"]["fixed_duty_percent"], 55.0)
                self.assertEqual(service.config.mode, "fixed")
                updated = client.update_config({
                    "hysteresisC": 1.0,
                    "curve": [
                        {"temp_c": 25.0, "duty_percent": 30.0},
                        {"temp_c": 40.0, "duty_percent": 45.0},
                    ],
                })
                self.assertEqual(updated["config"]["hysteresis_c"], 1.0)
                self.assertEqual(updated["config"]["curve"][1]["duty_percent"], 45.0)
                before = settings_path.read_text(encoding="utf-8")
                with self.assertRaises(FanError) as context:
                    client.update_config({
                        "curve": [
                            {"temp_c": 25.0, "duty_percent": 30.0},
                            {"temp_c": 40.0, "duty_percent": 101.0},
                        ],
                    })
                self.assertIn("400", str(context.exception))
                self.assertEqual(settings_path.read_text(encoding="utf-8"), before)
                reset = client.reset()
                self.assertEqual(reset["config"]["mode"], "curve")
                self.assertEqual(reset["config"]["curve"][1]["duty_percent"], 40.0)
                self.assertFalse(settings_path.exists())
            finally:
                api.stop()

    def test_api_token_protects_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            base_path = Path(directory) / "fan-control.json"
            settings_path = Path(directory) / "settings.json"
            base_path.write_text(
                Path(FAN_ROOT, "config", "fan-control.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            config, _settings = effective_config(base_path, settings_path)
            service = FanService(
                config,
                FakePwm(),
                None,
                StaticSensor(41.0),
                Path(directory) / "status.json",
                "fake",
                config_path=base_path,
                settings_path=settings_path,
            )
            api = FanApiServer(service, host="127.0.0.1", port=0, token="secret")
            api.start()
            try:
                no_token = FanClient(f"http://127.0.0.1:{api.port}")
                with self.assertRaises(FanError) as context:
                    no_token.set_mode("fixed", 50.0)
                self.assertIn("403", str(context.exception))
                with_token = FanClient(f"http://127.0.0.1:{api.port}", token="secret")
                result = with_token.set_mode("fixed", 50.0)
                self.assertEqual(result["config"]["mode"], "fixed")
            finally:
                api.stop()

    def test_api_rejects_non_finite_json_without_persisting(self):
        with tempfile.TemporaryDirectory() as directory:
            base_path = Path(directory) / "fan-control.json"
            settings_path = Path(directory) / "settings.json"
            base_path.write_text(
                Path(FAN_ROOT, "config", "fan-control.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            config, _settings = effective_config(base_path, settings_path)
            service = FanService(
                config,
                FakePwm(),
                None,
                StaticSensor(41.0),
                Path(directory) / "status.json",
                "fake",
                config_path=base_path,
                settings_path=settings_path,
            )
            service.write_status({"ok": True})
            api = FanApiServer(service, host="127.0.0.1", port=0)
            api.start()
            try:
                base = f"http://127.0.0.1:{api.port}"
                requests = [
                    ("POST", "/mode", b'{"mode":"fixed","fixed_duty_percent": NaN}'),
                    (
                        "PUT",
                        "/curve",
                        b'{"curve":[{"temp_c":25,"duty_percent":30},{"temp_c":40,"duty_percent":Infinity}]}',
                    ),
                    ("POST", "/mode", b'{"hysteresisC": Infinity}'),
                ]
                for method, path, body in requests:
                    request = urllib.request.Request(
                        base + path,
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method=method,
                    )
                    with self.assertRaises(urllib.error.HTTPError) as context:
                        urllib.request.urlopen(request, timeout=3)
                    self.assertEqual(context.exception.code, 400)
                    context.exception.close()
                self.assertEqual(service.config.mode, "curve")
                self.assertFalse(settings_path.exists())
            finally:
                api.stop()


if __name__ == "__main__":
    unittest.main()
