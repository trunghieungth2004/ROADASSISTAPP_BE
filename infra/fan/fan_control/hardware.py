import errno
import math
import os
import threading
import time
from pathlib import Path

from .control import FanConfig


class FanHardwareError(RuntimeError):
    pass


class SysfsPwm:
    def __init__(
        self,
        config: FanConfig,
        root: str | os.PathLike[str] = "/sys/class/pwm",
    ):
        self.config = config
        self.pwm = config.pwm
        self.root = Path(root)
        self.period_ns = int(round(1_000_000_000.0 / self.pwm.frequency_hz))
        self.chip_dir: Path | None = None
        self.channel_dir: Path | None = None

    def _resolve_chip(self) -> Path:
        if self.pwm.pwmchip != "auto":
            return self.root / self.pwm.pwmchip
        candidates = sorted(self.root.glob("pwmchip*"))
        for candidate in candidates:
            try:
                target = os.path.realpath(candidate / "device")
            except OSError:
                continue
            if self.pwm.device_name and self.pwm.device_name in target:
                return candidate
        if len(candidates) == 1:
            return candidates[0]
        raise FanHardwareError(
            f"PWM chip for {self.pwm.device_name} not found under {self.root}"
        )

    @staticmethod
    def _write(path: Path, value: object) -> None:
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(str(value))
        except OSError as error:
            raise FanHardwareError(f"write {path} failed: {error}") from error

    def open(self) -> "SysfsPwm":
        chip = self._resolve_chip()
        channel = int(self.pwm.channel)
        channel_dir = chip / f"pwm{channel}"
        if not channel_dir.exists():
            try:
                self._write(chip / "export", channel)
            except FanHardwareError:
                if not channel_dir.exists():
                    raise
        if not channel_dir.exists():
            raise FanHardwareError(f"PWM channel missing: {channel_dir}")
        self.chip_dir = chip
        self.channel_dir = channel_dir
        self._write(channel_dir / "enable", 0)
        try:
            self._write(channel_dir / "duty_cycle", 0)
        except FanHardwareError:
            pass
        self._write(channel_dir / "period", self.period_ns)
        self._write(channel_dir / "duty_cycle", 0)
        self._write(channel_dir / "enable", 1)
        self.set_fan_duty_percent(100.0)
        return self

    def set_fan_duty_percent(self, percent: float) -> None:
        if self.channel_dir is None:
            raise FanHardwareError("PWM channel is not open")
        value = max(0.0, min(100.0, float(percent)))
        gpio_percent = 100.0 - value if self.pwm.inverted else value
        duty_ns = int(round(self.period_ns * gpio_percent / 100.0))
        self._write(self.channel_dir / "duty_cycle", max(0, min(self.period_ns, duty_ns)))

    def fail_safe_full_speed(self) -> None:
        if self.channel_dir is None:
            return
        self.set_fan_duty_percent(100.0)

    def close(self) -> None:
        if self.channel_dir is None:
            return
        try:
            self.fail_safe_full_speed()
        except FanHardwareError:
            pass


class ThermalSensor:
    def __init__(self, config: FanConfig):
        self.config = config
        self.path = Path(config.temp_file)

    def read(self) -> float:
        try:
            raw = float(self.path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError) as error:
            raise FanHardwareError(f"temperature read failed: {error}") from error
        value = raw / self.config.temp_divisor + self.config.temp_offset_c
        if not math.isfinite(value):
            raise FanHardwareError("temperature reading is not finite")
        return round(value, 2)


class PiFanTelemetry:
    def __init__(
        self,
        root: str | os.PathLike[str] = "/sys/devices/platform/cooling_fan/hwmon",
    ):
        self.root = Path(root)

    def read(self) -> dict:
        result: dict[str, int | None] = {"rpm": None, "pwm": None}
        try:
            candidates = sorted(self.root.glob("hwmon*"))
        except OSError:
            return result
        for candidate in candidates:
            try:
                name = (candidate / "name").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if name != "pwmfan":
                continue
            for key, filename in (("rpm", "fan1_input"), ("pwm", "pwm1")):
                try:
                    value = (candidate / filename).read_text(encoding="utf-8").strip()
                    result[key] = int(value)
                except (OSError, ValueError):
                    continue
            break
        return result


class LgpioTach:
    def __init__(self, config: FanConfig):
        self.config = config
        self.tach = config.tach
        self._lgpio = None
        self._handle = None
        self._callback = None
        self._count = 0
        self._lock = threading.Lock()

    def _on_edge(self, *_args) -> None:
        with self._lock:
            self._count += 1

    def open(self) -> "LgpioTach":
        try:
            import lgpio
        except ImportError as error:
            raise FanHardwareError("lgpio is not installed") from error
        self._lgpio = lgpio
        try:
            self._handle = lgpio.gpiochip_open(int(self.tach.gpiochip))
            lgpio.gpio_claim_alert(
                self._handle,
                int(self.tach.pin),
                lgpio.RISING_EDGE,
                0,
            )
            self._callback = lgpio.callback(
                self._handle,
                int(self.tach.pin),
                lgpio.RISING_EDGE,
                self._on_edge,
            )
        except FanHardwareError:
            self.close()
            raise
        except Exception as error:
            self.close()
            raise FanHardwareError(f"gpio tach setup failed: {error}") from error
        return self

    def read_count(self) -> int:
        with self._lock:
            return self._count

    def close(self) -> None:
        if self._lgpio is not None and self._handle is not None:
            try:
                if self._callback is not None:
                    if hasattr(self._callback, "cancel"):
                        self._callback.cancel()
                    elif hasattr(self._lgpio, "callback_cancel"):
                        self._lgpio.callback_cancel(self._callback)
                try:
                    self._lgpio.gpio_free(self._handle, int(self.tach.pin))
                except Exception:
                    pass
                self._lgpio.gpiochip_close(self._handle)
            except Exception:
                pass
        self._callback = None
        self._handle = None
        self._lgpio = None


class FakePwm:
    def __init__(self):
        self.fan_duty_percent: float | None = None
        self.gpio_duty_values: list[float] = []
        self.closed = False

    def open(self) -> "FakePwm":
        self.fan_duty_percent = 100.0
        return self

    def set_fan_duty_percent(self, percent: float) -> None:
        self.fan_duty_percent = max(0.0, min(100.0, float(percent)))
        self.gpio_duty_values.append(100.0 - self.fan_duty_percent)

    def fail_safe_full_speed(self) -> None:
        self.set_fan_duty_percent(100.0)

    def close(self) -> None:
        self.closed = True


class FakeTach:
    def __init__(self, auto_pulses_per_second: float = 0.0):
        self.auto_pulses_per_second = max(0.0, float(auto_pulses_per_second))
        self._start = time.monotonic()
        self._count = 0

    def open(self) -> "FakeTach":
        self._start = time.monotonic()
        return self

    def add_pulses(self, count: int) -> None:
        self._count += max(0, int(count))

    def read_count(self) -> int:
        auto = int((time.monotonic() - self._start) * self.auto_pulses_per_second)
        return self._count + auto

    def close(self) -> None:
        return None


class StaticSensor:
    def __init__(self, temp_c: float):
        self.temp_c = float(temp_c)

    def read(self) -> float:
        return round(self.temp_c, 2)
