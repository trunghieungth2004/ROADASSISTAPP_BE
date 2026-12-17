import argparse
import json
import logging
import os
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .api import FanApiServer
from .control import (
    FanConfig,
    FanController,
    apply_overrides,
    config_to_dict,
    effective_config,
    reset_overrides,
)
from .hardware import (
    FakePwm,
    FakeTach,
    LgpioTach,
    PiFanTelemetry,
    StaticSensor,
    SysfsPwm,
    ThermalSensor,
)

LOGGER = logging.getLogger("fan_control")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="/config/fan-control.json")
    parser.add_argument("--settings-file", default="/data/fan/settings.json")
    parser.add_argument("--status-file", default="/data/fan/status.json")
    parser.add_argument("--http-host", default=os.getenv("FAN_HTTP_HOST", "0.0.0.0"))
    parser.add_argument(
        "--http-port",
        type=int,
        default=int(os.getenv("FAN_HTTP_PORT", "8095")),
    )
    parser.add_argument(
        "--mode",
        choices=("hardware", "fake"),
        default=os.getenv("FAN_MODE", "hardware"),
    )
    parser.add_argument("--iterations", type=int, default=0)
    parser.add_argument("--fake-temp-c", type=float, default=45.0)
    parser.add_argument("--fake-pulses-per-second", type=float, default=1200.0)
    return parser


class FanService:
    def __init__(
        self,
        config: FanConfig,
        pwm,
        tach,
        sensor,
        status_path: str | os.PathLike[str],
        mode: str,
        config_path: str | os.PathLike[str] | None = None,
        settings_path: str | os.PathLike[str] | None = None,
        clock=time.monotonic,
        wall_clock=time.time,
        pi_fan=None,
    ):
        self.config = config
        self.pwm = pwm
        self.tach = tach
        self.sensor = sensor
        self.status_path = Path(status_path)
        self.mode = mode
        self.config_path = Path(config_path) if config_path else None
        self.settings_path = Path(settings_path) if settings_path else None
        self.clock = clock
        self.wall_clock = wall_clock
        self.pi_fan = pi_fan
        self._last_pulses = 0
        self._last_status: dict | None = None
        self._controller: FanController | None = None
        self._config_lock = threading.RLock()

    def write_status(self, payload: dict) -> None:
        with self._config_lock:
            self._last_status = dict(payload)
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.status_path.with_name(
            f".{self.status_path.name}.{os.getpid()}.tmp"
        )
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, self.status_path)

    def get_status(self) -> dict | None:
        with self._config_lock:
            return dict(self._last_status) if self._last_status is not None else None

    def get_config(self) -> dict:
        with self._config_lock:
            return config_to_dict(self.config)

    def update_settings(self, updates: dict) -> dict:
        if self.config_path is None or self.settings_path is None:
            raise RuntimeError("config and settings paths are not configured")
        with self._config_lock:
            config, _settings = apply_overrides(
                self.config_path,
                self.settings_path,
                updates,
            )
            self.config = config
            if self._controller is not None:
                self._controller.set_config(config)
            return config_to_dict(config)

    def reset_settings(self) -> dict:
        if self.config_path is None or self.settings_path is None:
            raise RuntimeError("config and settings paths are not configured")
        with self._config_lock:
            reset_overrides(self.settings_path)
            config, _settings = effective_config(
                self.config_path,
                self.settings_path,
            )
            self.config = config
            if self._controller is not None:
                self._controller.set_config(config)
            return config_to_dict(config)

    def run(self, stop_event: threading.Event, iterations: int = 0) -> None:
        controller = FanController(self.config)
        with self._config_lock:
            self._controller = controller
        last_log = 0.0
        last_duty = None
        last_error = None
        count = 0
        try:
            self.pwm.open()
            self.pwm.set_fan_duty_percent(100.0)
            if self.tach is not None:
                self.tach.open()
            initial_pulses = 0
            if self.tach is not None:
                try:
                    initial_pulses = int(self.tach.read_count())
                    self._last_pulses = initial_pulses
                except Exception:
                    initial_pulses = 0
            started = self.clock()
            controller.begin(started, initial_pulses)
            while not stop_event.is_set():
                now = self.clock()
                temp_error = None
                tach_error = None
                pwm_error = None
                try:
                    temp_c = self.sensor.read()
                except Exception as error:
                    temp_c = None
                    temp_error = str(error)
                pulses = self._last_pulses
                if self.tach is not None:
                    try:
                        pulses = int(self.tach.read_count())
                        self._last_pulses = pulses
                    except Exception as error:
                        tach_error = str(error)
                        if controller.config.tach.required:
                            controller.mark_tach_fault("tachometer read failed")
                state = controller.tick(temp_c, pulses, now)
                try:
                    self.pwm.set_fan_duty_percent(state.fan_duty_percent)
                except Exception as error:
                    pwm_error = str(error)
                    try:
                        self.pwm.fail_safe_full_speed()
                    except Exception as fail_error:
                        pwm_error = f"{pwm_error}; fail-safe: {fail_error}"
                error_text = (
                    temp_error
                    or tach_error
                    or pwm_error
                    or state.error
                )
                pi_fan_status = {"rpm": None, "pwm": None}
                if self.pi_fan is not None:
                    try:
                        pi_fan_status = self.pi_fan.read()
                    except Exception:
                        pi_fan_status = {"rpm": None, "pwm": None}
                active_config = controller.config
                payload = {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "epoch": self.wall_clock(),
                    "ok": (
                        not state.temp_fault
                        and not state.tach_fault
                        and temp_error is None
                        and tach_error is None
                        and pwm_error is None
                    ),
                    "mode": self.mode,
                    "controlMode": active_config.mode,
                    "fixedDutyPercent": round(active_config.fixed_duty_percent, 1),
                    "tempC": state.temp_c,
                    "fanDutyPercent": round(state.fan_duty_percent, 1),
                    "targetDutyPercent": round(state.target_duty_percent, 1),
                    "gpioDutyPercent": round(state.gpio_duty_percent, 1),
                    "rpm": state.rpm,
                    "tachFault": state.tach_fault,
                    "tempFault": state.temp_fault,
                    "critical": state.critical,
                    "startup": state.startup,
                    "piFan": pi_fan_status,
                    "error": error_text,
                }
                self.write_status(payload)
                if (
                    count == 0
                    or payload["fanDutyPercent"] != last_duty
                    or error_text != last_error
                    or now - last_log >= 60.0
                ):
                    LOGGER.info(json.dumps(payload, ensure_ascii=False))
                    last_log = now
                    last_duty = payload["fanDutyPercent"]
                    last_error = error_text
                count += 1
                if iterations and count >= iterations:
                    break
                stop_event.wait(self.config.poll_seconds)
        finally:
            try:
                self.pwm.fail_safe_full_speed()
            except Exception as error:
                LOGGER.error("fail-safe full speed failed: %s", error)
            if self.tach is not None:
                try:
                    self.tach.close()
                except Exception:
                    pass
            try:
                self.pwm.close()
            except Exception:
                pass
            with self._config_lock:
                self._controller = None


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config, _settings = effective_config(args.config, args.settings_file)
    if args.mode == "fake":
        pwm = FakePwm()
        tach = FakeTach(auto_pulses_per_second=args.fake_pulses_per_second)
        sensor = StaticSensor(args.fake_temp_c)
    else:
        pwm = SysfsPwm(config)
        tach = LgpioTach(config) if config.tach.pin else None
        sensor = ThermalSensor(config)
    stop_event = threading.Event()

    def handle_signal(_signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    service = FanService(
        config,
        pwm,
        tach,
        sensor,
        args.status_file,
        args.mode,
        config_path=args.config,
        settings_path=args.settings_file,
        pi_fan=PiFanTelemetry(
            os.getenv(
                "FAN_PI_FAN_HWMON_DIR",
                "/sys/devices/platform/cooling_fan/hwmon",
            )
        ),
    )
    api = None
    if args.http_port > 0:
        api = FanApiServer(
            service,
            host=args.http_host,
            port=args.http_port,
            token=os.getenv("FAN_CONTROL_TOKEN", ""),
        )
        api.start()
        LOGGER.info("fan HTTP API listening on %s:%s", args.http_host, api.port)
    LOGGER.info("fan control starting mode=%s", args.mode)
    try:
        service.run(stop_event, iterations=max(0, args.iterations))
    finally:
        if api is not None:
            api.stop()


if __name__ == "__main__":
    main()
