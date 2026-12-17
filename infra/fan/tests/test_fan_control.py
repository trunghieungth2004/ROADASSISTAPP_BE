import json
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

FAN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, FAN_ROOT)

from fan_control.control import (
    FanController,
    _parse_config,
    apply_overrides,
    desired_duty,
    effective_config,
    gpio_duty_percent,
    interpolate_curve,
    load_config,
    next_duty,
    reset_overrides,
    rpm_from_pulses,
    strict_json_loads,
)
from fan_control.hardware import (
    FakePwm,
    FakeTach,
    FanHardwareError,
    LgpioTach,
    PiFanTelemetry,
    StaticSensor,
    SysfsPwm,
    ThermalSensor,
)
from fan_control.main import FanService


def config_data():
    return json.loads(
        Path(FAN_ROOT, "config", "fan-control.json").read_text(encoding="utf-8")
    )


def config_from_data(directory: str, data: dict):
    path = Path(directory) / "fan-control.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return load_config(path), path


class FakePiFan:
    def __init__(self, rpm=8023, pwm=224):
        self.payload = {"rpm": rpm, "pwm": pwm}

    def read(self):
        return dict(self.payload)


class FanControlTests(unittest.TestCase):
    def test_loads_shipped_config(self):
        config = load_config(Path(FAN_ROOT, "config", "fan-control.json"))
        self.assertEqual(config.pwm.pin, 18)
        self.assertEqual(config.pwm.channel, 2)
        self.assertEqual(config.pwm.frequency_hz, 25000.0)
        self.assertEqual(config.tach.pin, 23)
        self.assertEqual(config.tach.pulses_per_revolution, 2)
        self.assertTrue(config.pwm.inverted)
        self.assertEqual(config.curve[0].temp_c, 25.0)
        self.assertEqual(config.curve[0].duty_percent, 30.0)
        self.assertEqual(config.curve[1].temp_c, 40.0)
        self.assertEqual(config.curve[1].duty_percent, 40.0)
        self.assertEqual(config.off_below_c, 25.0)
        self.assertEqual(config.interpolation, "step")
        self.assertEqual(config.min_running_duty_percent, 30.0)
        self.assertEqual(config.hysteresis_c, 0.0)
        self.assertEqual(config.mode, "curve")
        self.assertEqual(config.fixed_duty_percent, 40.0)

    def test_invalid_curve_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            data = config_data()
            data["curve"] = [{"temp_c": 50, "duty_percent": 50}]
            with self.assertRaises(ValueError):
                config_from_data(directory, data)
            data = config_data()
            data["curve"] = [
                {"temp_c": 50, "duty_percent": 50},
                {"temp_c": 50, "duty_percent": 60},
            ]
            with self.assertRaises(ValueError):
                config_from_data(directory, data)
            data = config_data()
            data["curve"] = [
                {"temp_c": 50, "duty_percent": 101},
                {"temp_c": 60, "duty_percent": 100},
            ]
            with self.assertRaises(ValueError):
                config_from_data(directory, data)

    def test_curve_interpolation_and_minimum_duty(self):
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        self.assertEqual(interpolate_curve(24.9, config.curve, "step"), 0.0)
        self.assertEqual(interpolate_curve(25.0, config.curve, "step"), 30.0)
        self.assertEqual(interpolate_curve(39.9, config.curve, "step"), 30.0)
        self.assertEqual(interpolate_curve(40.0, config.curve, "step"), 40.0)
        self.assertEqual(interpolate_curve(45.0, config.curve, "step"), 60.0)
        self.assertEqual(interpolate_curve(90.0, config.curve, "step"), 100.0)
        self.assertEqual(desired_duty(24.9, 30.0, config), 0.0)
        self.assertEqual(desired_duty(25.0, 0.0, config), 30.0)
        self.assertEqual(desired_duty(39.9, 30.0, config), 30.0)
        self.assertEqual(desired_duty(39.9, 40.0, config), 30.0)
        self.assertEqual(desired_duty(40.0, 30.0, config), 40.0)
        self.assertEqual(desired_duty(45.0, 0.0, config), 60.0)
        duty, target = next_duty(39.9, 40.0, config)
        self.assertEqual(duty, 35.0)
        self.assertEqual(target, 30.0)
        duty, target = next_duty(24.0, 30.0, config)
        self.assertEqual(duty, 0.0)
        self.assertEqual(target, 0.0)

    def test_hysteresis_and_ramp(self):
        with tempfile.TemporaryDirectory() as directory:
            data = config_data()
            data["hysteresis_c"] = 5.0
            config, _path = config_from_data(directory, data)
        self.assertEqual(desired_duty(35.0, 40.0, config), 40.0)
        self.assertEqual(desired_duty(30.0, 40.0, config), 30.0)
        duty, target = next_duty(70.0, 20.0, config)
        self.assertEqual(duty, 25.0)
        self.assertEqual(target, 100.0)
        duty, target = next_duty(79.0, 30.0, config)
        self.assertEqual(duty, 100.0)
        self.assertEqual(target, 100.0)

    def test_fixed_mode_and_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "fan-control.json"
            settings_path = Path(directory) / "settings.json"
            config_path.write_text(json.dumps(config_data()), encoding="utf-8")
            config, settings = apply_overrides(
                config_path,
                settings_path,
                {"mode": "fixed", "fixed_duty_percent": 55},
            )
            self.assertEqual(config.mode, "fixed")
            self.assertEqual(settings["fixed_duty_percent"], 55.0)
            self.assertEqual(desired_duty(20.0, 0.0, config), 55.0)
            self.assertEqual(desired_duty(79.0, 55.0, config), 100.0)
            duty, target = next_duty(20.0, 0.0, config)
            self.assertEqual(duty, 55.0)
            self.assertEqual(target, 55.0)
            reloaded, _ = effective_config(config_path, settings_path)
            self.assertEqual(reloaded.mode, "fixed")
            self.assertEqual(reloaded.fixed_duty_percent, 55.0)
            reset_overrides(settings_path)
            restored, _ = effective_config(config_path, settings_path)
            self.assertEqual(restored.mode, "curve")
            self.assertEqual(restored.fixed_duty_percent, 40.0)
            with self.assertRaises(ValueError):
                apply_overrides(
                    config_path,
                    settings_path,
                    {"fixed_duty_percent": 120},
                )
            self.assertFalse(settings_path.exists())

    def test_gpio_inversion_and_rpm(self):
        self.assertEqual(gpio_duty_percent(100.0, True), 0.0)
        self.assertEqual(gpio_duty_percent(0.0, True), 100.0)
        self.assertEqual(gpio_duty_percent(25.0, False), 25.0)
        self.assertEqual(rpm_from_pulses(600, 1.0, 2), 18000.0)
        self.assertEqual(rpm_from_pulses(0, 1.0, 2), 0.0)
        self.assertEqual(rpm_from_pulses(100, 0.0, 2), 0.0)

    def test_controller_startup_and_curve(self):
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        controller = FanController(config)
        controller.begin(0.0)
        state = controller.tick(45.0, 0, 0.0)
        self.assertTrue(state.startup)
        self.assertIsNone(state.error)
        self.assertEqual(state.fan_duty_percent, 100.0)
        state = controller.tick(45.0, 600, 3.2)
        self.assertFalse(state.startup)
        self.assertFalse(state.tach_fault)
        self.assertEqual(state.fan_duty_percent, 60.0)
        self.assertEqual(state.target_duty_percent, 60.0)
        self.assertEqual(state.rpm, 5625.0)

    def test_controller_tach_faults_and_temperature_fault(self):
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        controller = FanController(config)
        controller.begin(0.0)
        state = controller.tick(45.0, 0, 3.2)
        self.assertTrue(state.tach_fault)
        self.assertEqual(state.fan_duty_percent, 100.0)
        self.assertIn("tachometer", state.error)
        controller = FanController(config)
        controller.begin(0.0)
        controller.tick(45.0, 600, 1.0)
        controller.tick(45.0, 1200, 2.0)
        controller.tick(45.0, 1800, 3.5)
        for now in (4.5, 5.5, 6.5, 7.5):
            state = controller.tick(45.0, 1800, now)
            self.assertFalse(state.tach_fault)
        state = controller.tick(45.0, 1800, 8.5)
        self.assertTrue(state.tach_fault)
        self.assertEqual(state.fan_duty_percent, 100.0)
        controller = FanController(config)
        controller.begin(0.0)
        state = controller.tick(None, 600, 3.2)
        self.assertTrue(state.temp_fault)
        self.assertEqual(state.fan_duty_percent, 100.0)
        state = controller.tick(80.0, 600, 4.2)
        self.assertTrue(state.critical)
        self.assertEqual(state.fan_duty_percent, 100.0)

    def test_sysfs_pwm_writes_export_period_and_inverted_duty(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pwm"
            chip = root / "pwmchip2"
            (chip / "pwm2").mkdir(parents=True)
            device = Path(directory) / "devices" / "platform" / "1f00098000.pwm"
            device.mkdir(parents=True)
            os.symlink(device, chip / "device")
            data = config_data()
            config, _path = config_from_data(directory, data)
            pwm = SysfsPwm(config, root)
            pwm.open()
            channel = chip / "pwm2"
            self.assertEqual((channel / "period").read_text(), "40000")
            self.assertEqual((channel / "duty_cycle").read_text(), "0")
            pwm.set_fan_duty_percent(25.0)
            self.assertEqual((channel / "duty_cycle").read_text(), "30000")
            pwm.fail_safe_full_speed()
            self.assertEqual((channel / "duty_cycle").read_text(), "0")
            pwm.close()

    def test_sysfs_pwm_discovery_and_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "pwm"
            chip = root / "pwmchip7"
            chip.mkdir(parents=True)
            device = Path(directory) / "1f00098000.pwm"
            device.mkdir()
            os.symlink(device, chip / "device")
            data = config_data()
            config, _path = config_from_data(directory, data)
            pwm = SysfsPwm(config, root)
            with self.assertRaises(Exception):
                pwm.open()
            exported = []
            raw_write = SysfsPwm._write

            def fake_write(path, value):
                exported.append((path.name, str(value)))
                if path.name == "export":
                    target = chip / f"pwm{value}"
                    target.mkdir()
                raw_write(path, value)

            pwm._write = fake_write
            pwm.open()
            self.assertIn(("export", "2"), exported)
            self.assertEqual((chip / "pwm2" / "period").read_text(), "40000")

    def test_thermal_sensor_reads_millidegrees(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "temp"
            path.write_text("42500\n", encoding="utf-8")
            data = config_data()
            data["temp_file"] = str(path)
            data["temp_offset_c"] = -0.5
            config, _path = config_from_data(directory, data)
            sensor = ThermalSensor(config)
            self.assertEqual(sensor.read(), 42.0)

    def test_lgpio_tach_claims_alert_and_counts_edges(self):
        fake = types.SimpleNamespace()
        fake.RISING_EDGE = 1
        fake.gpiochip_open = lambda chip: 7
        claimed = []
        fake.gpio_claim_alert = lambda handle, pin, edge, flags: claimed.append(
            (handle, pin, edge, flags)
        )
        callback_holder = {}

        def callback(handle, pin, edge, func):
            callback_holder["func"] = func
            return types.SimpleNamespace(cancel=lambda: callback_holder.setdefault("cancelled", True))

        fake.callback = callback
        fake.gpio_free = lambda handle, pin: None
        fake.gpiochip_close = lambda handle: None
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        with patch.dict(sys.modules, {"lgpio": fake}):
            tach = LgpioTach(config)
            tach.open()
            self.assertEqual(claimed, [(7, 23, 1, 0)])
            callback_holder["func"](0, 23, 1, 0)
            callback_holder["func"](0, 23, 1, 1)
            self.assertEqual(tach.read_count(), 2)
            tach.close()
            self.assertTrue(callback_holder["cancelled"])

    def test_service_writes_status_and_fails_safe_on_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            data = config_data()
            data["startup_test_seconds"] = 0.0
            data["poll_seconds"] = 0.1
            config, _path = config_from_data(directory, data)
            pwm = FakePwm()
            tach = FakeTach(auto_pulses_per_second=1200.0)
            status_path = Path(directory) / "runtime" / "fan" / "status.json"
            service = FanService(
                config,
                pwm,
                tach,
                StaticSensor(45.0),
                status_path,
                "fake",
                pi_fan=FakePiFan(),
            )
            service.run(threading.Event(), iterations=2)
            payload = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["mode"], "fake")
            self.assertEqual(payload["tempC"], 45.0)
            self.assertEqual(payload["fanDutyPercent"], 60.0)
            self.assertEqual(payload["piFan"], {"rpm": 8023, "pwm": 224})
            self.assertIsNotNone(payload["rpm"])
            self.assertEqual(pwm.fan_duty_percent, 100.0)
            self.assertTrue(pwm.closed)

    def test_startup_pulses_use_open_baseline_and_elapsed_window(self):
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        controller = FanController(config)
        controller.begin(0.0)
        state = controller.tick(45.0, 6000, 3.2)
        self.assertFalse(state.tach_fault)
        self.assertFalse(state.startup)
        self.assertEqual(state.rpm, 56250.0)
        controller = FanController(config)
        controller.begin(0.0, initial_pulses=6000)
        state = controller.tick(45.0, 6000, 3.2)
        self.assertTrue(state.tach_fault)
        self.assertEqual(state.fan_duty_percent, 100.0)
        controller = FanController(config)
        controller.begin(0.0, initial_pulses=100)
        state = controller.tick(45.0, 700, 3.2)
        self.assertFalse(state.tach_fault)

    def test_tach_fault_recovers_after_steady_pulses(self):
        with tempfile.TemporaryDirectory() as directory:
            config, _path = config_from_data(directory, config_data())
        controller = FanController(config)
        controller.begin(0.0)
        state = controller.tick(45.0, 0, 3.5)
        self.assertTrue(state.tach_fault)
        self.assertEqual(state.error, "tachometer pulses missing during startup test")
        pulses = 0
        for index in range(1, 5):
            pulses += 600
            state = controller.tick(45.0, pulses, 3.5 + index)
            self.assertTrue(state.tach_fault)
            self.assertEqual(state.fan_duty_percent, 100.0)
        pulses += 600
        state = controller.tick(45.0, pulses, 8.5)
        self.assertFalse(state.tach_fault)
        self.assertIsNone(state.error)
        self.assertEqual(state.target_duty_percent, 60.0)
        self.assertEqual(state.fan_duty_percent, 95.0)
        self.assertEqual(state.rpm, 18000.0)

    def test_fixed_mode_honors_requested_duty(self):
        with tempfile.TemporaryDirectory() as directory:
            data = config_data()
            data["mode"] = "fixed"
            data["fixed_duty_percent"] = 5.0
            config, _path = config_from_data(directory, data)
        self.assertEqual(desired_duty(20.0, 0.0, config), 5.0)
        self.assertEqual(desired_duty(45.0, 5.0, config), 5.0)
        self.assertEqual(desired_duty(80.0, 5.0, config), 100.0)
        self.assertEqual(next_duty(45.0, 0.0, config), (5.0, 5.0))
        self.assertEqual(next_duty(45.0, 3.0, config), (5.0, 5.0))
        with tempfile.TemporaryDirectory() as directory:
            data = config_data()
            data["mode"] = "fixed"
            data["fixed_duty_percent"] = 0.0
            config, _path = config_from_data(directory, data)
        self.assertEqual(desired_duty(45.0, 20.0, config), 0.0)
        self.assertEqual(next_duty(45.0, 20.0, config), (0.0, 0.0))

    def test_rejects_non_finite_and_out_of_range_values(self):
        base = config_data()
        invalid_overrides = [
            {"mode": "fixed", "fixed_duty_percent": float("nan")},
            {"mode": "fixed", "fixed_duty_percent": float("inf")},
            {"critical_temp_c": float("nan")},
            {"hysteresis_c": float("inf")},
            {"off_below_c": 151.0},
            {
                "curve": [
                    {"temp_c": -51.0, "duty_percent": 30.0},
                    {"temp_c": 40.0, "duty_percent": 40.0},
                ],
            },
            {
                "curve": [
                    {"temp_c": float("nan"), "duty_percent": 30.0},
                    {"temp_c": 40.0, "duty_percent": 40.0},
                ],
            },
        ]
        for overrides in invalid_overrides:
            with self.assertRaises(ValueError):
                _parse_config({**base, **overrides})
        with self.assertRaises(ValueError):
            strict_json_loads('{"fixed_duty_percent": NaN}')

    def test_thermal_sensor_rejects_non_finite_readings(self):
        with tempfile.TemporaryDirectory() as directory:
            for raw in ("nan", "inf", "-inf", "1e400"):
                path = Path(directory) / "temp"
                path.write_text(raw, encoding="utf-8")
                data = config_data()
                data["temp_file"] = str(path)
                config, _path = config_from_data(directory, data)
                with self.assertRaises(FanHardwareError):
                    ThermalSensor(config).read()

    def test_pi_fan_telemetry_reads_pwmfan_hwmon(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            other = root / "hwmon1"
            other.mkdir()
            (other / "name").write_text("cpu_thermal\n", encoding="utf-8")
            (other / "pwm1").write_text("1\n", encoding="utf-8")
            (other / "fan1_input").write_text("999\n", encoding="utf-8")
            pwmfan = root / "hwmon2"
            pwmfan.mkdir()
            (pwmfan / "name").write_text("pwmfan\n", encoding="utf-8")
            (pwmfan / "pwm1").write_text("224\n", encoding="utf-8")
            (pwmfan / "fan1_input").write_text("8023\n", encoding="utf-8")
            self.assertEqual(
                PiFanTelemetry(root).read(),
                {"rpm": 8023, "pwm": 224},
            )
            self.assertEqual(
                PiFanTelemetry(root / "missing").read(),
                {"rpm": None, "pwm": None},
            )


if __name__ == "__main__":
    unittest.main()
