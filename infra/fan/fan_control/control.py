import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class CurvePoint:
    temp_c: float
    duty_percent: float


@dataclass(frozen=True)
class PwmConfig:
    pin: int = 18
    channel: int = 2
    frequency_hz: float = 25000.0
    device_name: str = "1f00098000.pwm"
    pwmchip: str = "auto"
    inverted: bool = True


@dataclass(frozen=True)
class TachConfig:
    pin: int = 23
    gpiochip: int = 0
    pulses_per_revolution: int = 2
    required: bool = True


@dataclass(frozen=True)
class FanConfig:
    poll_seconds: float
    temp_file: str
    temp_divisor: float
    temp_offset_c: float
    pwm: PwmConfig
    tach: TachConfig
    curve: tuple[CurvePoint, ...]
    hysteresis_c: float
    off_below_c: float | None
    interpolation: str
    mode: str
    fixed_duty_percent: float
    min_running_duty_percent: float
    ramp_step_percent: float
    critical_temp_c: float
    startup_test_seconds: float
    stall_grace_seconds: float
    fail_safe_duty_percent: float


@dataclass(frozen=True)
class ControlState:
    fan_duty_percent: float
    target_duty_percent: float
    gpio_duty_percent: float
    temp_c: float | None
    rpm: float | None
    tach_fault: bool
    temp_fault: bool
    critical: bool
    startup: bool
    error: str | None


CONFIG_OVERRIDE_KEYS = {
    "mode",
    "fixed_duty_percent",
    "curve",
    "hysteresis_c",
    "off_below_c",
    "interpolation",
    "min_running_duty_percent",
    "ramp_step_percent",
    "critical_temp_c",
}


def _reject_json_constant(value: str):
    raise ValueError(f"invalid numeric value: {value}")


def strict_json_loads(text: str):
    return json.loads(text, parse_constant=_reject_json_constant)


def _number(
    value,
    name: str,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    try:
        result = float(value)
    except (OverflowError, ValueError) as error:
        raise ValueError(f"{name} must be a finite number") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return result


def _temperature(value, name: str) -> float:
    return _number(value, name, -50.0, 150.0)


def _parse_config(raw: dict) -> FanConfig:
    if not isinstance(raw, dict):
        raise ValueError("config must be a JSON object")
    curve_raw = raw.get("curve")
    if not isinstance(curve_raw, list) or len(curve_raw) < 2:
        raise ValueError("curve must contain at least two points")
    points = []
    for index, item in enumerate(curve_raw):
        if not isinstance(item, dict):
            raise ValueError(f"curve[{index}] must be an object")
        points.append(CurvePoint(
            temp_c=_temperature(item.get("temp_c"), f"curve[{index}].temp_c"),
            duty_percent=_number(
                item.get("duty_percent"),
                f"curve[{index}].duty_percent",
                0.0,
                100.0,
            ),
        ))
    points.sort(key=lambda point: point.temp_c)
    for previous, current in zip(points, points[1:]):
        if current.temp_c <= previous.temp_c:
            raise ValueError("curve temperatures must be unique")
    interpolation = str(raw.get("interpolation", "linear")).strip().lower()
    if interpolation not in ("linear", "step"):
        raise ValueError("interpolation must be linear or step")
    mode = str(raw.get("mode", "curve")).strip().lower()
    if mode not in ("curve", "fixed"):
        raise ValueError("mode must be curve or fixed")
    off_below_raw = raw.get("off_below_c")
    off_below_c = (
        None
        if off_below_raw is None
        else _temperature(off_below_raw, "off_below_c")
    )
    pwm_raw = raw.get("pwm") if isinstance(raw.get("pwm"), dict) else {}
    tach_raw = raw.get("tach") if isinstance(raw.get("tach"), dict) else {}
    pwm = PwmConfig(
        pin=int(_number(pwm_raw.get("pin", 18), "pwm.pin", 0)),
        channel=int(_number(pwm_raw.get("channel", 2), "pwm.channel", 0)),
        frequency_hz=_number(
            pwm_raw.get("frequency_hz", 25000),
            "pwm.frequency_hz",
            100.0,
            5000000.0,
        ),
        device_name=str(pwm_raw.get("device_name", "1f00098000.pwm")),
        pwmchip=str(pwm_raw.get("pwmchip", "auto")),
        inverted=bool(pwm_raw.get("inverted", True)),
    )
    tach = TachConfig(
        pin=int(_number(tach_raw.get("pin", 23), "tach.pin", 0)),
        gpiochip=int(_number(tach_raw.get("gpiochip", 0), "tach.gpiochip", 0)),
        pulses_per_revolution=int(_number(
            tach_raw.get("pulses_per_revolution", 2),
            "tach.pulses_per_revolution",
            1,
        )),
        required=bool(tach_raw.get("required", True)),
    )
    return FanConfig(
        poll_seconds=_number(raw.get("poll_seconds", 1.0), "poll_seconds", 0.1),
        temp_file=str(raw.get("temp_file", "/sys/class/thermal/thermal_zone0/temp")),
        temp_divisor=_number(raw.get("temp_divisor", 1000.0), "temp_divisor", 0.001),
        temp_offset_c=_number(raw.get("temp_offset_c", 0.0), "temp_offset_c"),
        pwm=pwm,
        tach=tach,
        curve=tuple(points),
        hysteresis_c=_number(raw.get("hysteresis_c", 0.0), "hysteresis_c", 0.0, 100.0),
        off_below_c=off_below_c,
        interpolation=interpolation,
        mode=mode,
        fixed_duty_percent=_number(
            raw.get("fixed_duty_percent", 40.0),
            "fixed_duty_percent",
            0.0,
            100.0,
        ),
        min_running_duty_percent=_number(
            raw.get("min_running_duty_percent", 20.0),
            "min_running_duty_percent",
            0.0,
            100.0,
        ),
        ramp_step_percent=_number(
            raw.get("ramp_step_percent", 5.0),
            "ramp_step_percent",
            0.1,
            100.0,
        ),
        critical_temp_c=_temperature(
            raw.get("critical_temp_c", 78.0),
            "critical_temp_c",
        ),
        startup_test_seconds=_number(
            raw.get("startup_test_seconds", 3.0),
            "startup_test_seconds",
            0.0,
        ),
        stall_grace_seconds=_number(
            raw.get("stall_grace_seconds", 5.0),
            "stall_grace_seconds",
            0.1,
        ),
        fail_safe_duty_percent=_number(
            raw.get("fail_safe_duty_percent", 100.0),
            "fail_safe_duty_percent",
            0.0,
            100.0,
        ),
    )


def load_config(path: str | Path) -> FanConfig:
    raw = strict_json_loads(Path(path).read_text(encoding="utf-8"))
    return _parse_config(raw)


def load_overrides(path: str | Path | None) -> dict:
    if not path:
        return {}
    target = Path(path)
    if not target.exists():
        return {}
    raw = strict_json_loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("settings must be a JSON object")
    return {
        key: value
        for key, value in raw.items()
        if key in CONFIG_OVERRIDE_KEYS
    }


def save_overrides(path: str | Path, updates: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(updates, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    os.replace(temporary, target)


def effective_config(
    path: str | Path,
    overrides_path: str | Path | None = None,
) -> tuple[FanConfig, dict]:
    base = strict_json_loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(base, dict):
        raise ValueError("config must be a JSON object")
    overrides = load_overrides(overrides_path)
    merged = dict(base)
    merged.update(overrides)
    return _parse_config(merged), overrides


def apply_overrides(
    path: str | Path,
    overrides_path: str | Path,
    updates: dict,
) -> tuple[FanConfig, dict]:
    if not isinstance(updates, dict):
        raise ValueError("updates must be a JSON object")
    unknown = set(updates) - CONFIG_OVERRIDE_KEYS
    if unknown:
        raise ValueError(f"unsupported settings: {', '.join(sorted(unknown))}")
    existing = load_overrides(overrides_path)
    merged = dict(existing)
    merged.update(updates)
    base = strict_json_loads(Path(path).read_text(encoding="utf-8"))
    config = _parse_config({**base, **merged})
    save_overrides(overrides_path, merged)
    return config, merged


def reset_overrides(overrides_path: str | Path) -> None:
    try:
        Path(overrides_path).unlink()
    except FileNotFoundError:
        pass


def config_to_dict(config: FanConfig) -> dict:
    return {
        "poll_seconds": config.poll_seconds,
        "temp_file": config.temp_file,
        "temp_divisor": config.temp_divisor,
        "temp_offset_c": config.temp_offset_c,
        "pwm": asdict(config.pwm),
        "tach": asdict(config.tach),
        "curve": [asdict(point) for point in config.curve],
        "hysteresis_c": config.hysteresis_c,
        "off_below_c": config.off_below_c,
        "interpolation": config.interpolation,
        "mode": config.mode,
        "fixed_duty_percent": config.fixed_duty_percent,
        "min_running_duty_percent": config.min_running_duty_percent,
        "ramp_step_percent": config.ramp_step_percent,
        "critical_temp_c": config.critical_temp_c,
        "startup_test_seconds": config.startup_test_seconds,
        "stall_grace_seconds": config.stall_grace_seconds,
        "fail_safe_duty_percent": config.fail_safe_duty_percent,
    }


def clamp(value: float, minimum: float = 0.0, maximum: float = 100.0) -> float:
    return max(minimum, min(maximum, value))


def interpolate_curve(
    temp_c: float,
    curve: tuple[CurvePoint, ...],
    interpolation: str = "linear",
) -> float:
    if interpolation == "step":
        if temp_c < curve[0].temp_c:
            return 0.0
        value = curve[0].duty_percent
        for point in curve:
            if temp_c >= point.temp_c:
                value = point.duty_percent
            else:
                break
        return value
    if temp_c <= curve[0].temp_c:
        return curve[0].duty_percent
    if temp_c >= curve[-1].temp_c:
        return curve[-1].duty_percent
    for left, right in zip(curve, curve[1:]):
        if left.temp_c <= temp_c <= right.temp_c:
            span = right.temp_c - left.temp_c
            ratio = (temp_c - left.temp_c) / span if span else 0.0
            return left.duty_percent + ratio * (
                right.duty_percent - left.duty_percent
            )
    return curve[-1].duty_percent


def desired_duty(temp_c: float, last_duty: float, config: FanConfig) -> float:
    if temp_c >= config.critical_temp_c:
        return 100.0
    if config.mode == "fixed":
        return clamp(config.fixed_duty_percent)
    if config.off_below_c is not None and temp_c < config.off_below_c:
        return 0.0
    rising = interpolate_curve(temp_c, config.curve, config.interpolation)
    falling = interpolate_curve(
        temp_c + config.hysteresis_c,
        config.curve,
        config.interpolation,
    )
    if rising > last_duty + 1e-9:
        desired = rising
    elif falling < last_duty - 1e-9:
        desired = falling
    else:
        desired = last_duty
    desired = clamp(desired)
    if 0.0 < desired < config.min_running_duty_percent:
        desired = config.min_running_duty_percent
    return clamp(desired)


def next_duty(temp_c: float, last_duty: float, config: FanConfig) -> tuple[float, float]:
    if temp_c >= config.critical_temp_c:
        return 100.0, 100.0
    desired = desired_duty(temp_c, last_duty, config)
    if desired <= 0.0:
        return 0.0, desired
    if last_duty <= 0.0:
        return desired, desired
    difference = desired - last_duty
    if abs(difference) <= config.ramp_step_percent:
        return desired, desired
    step = config.ramp_step_percent if difference > 0 else -config.ramp_step_percent
    return clamp(last_duty + step), desired


def gpio_duty_percent(fan_duty_percent: float, inverted: bool) -> float:
    if inverted:
        return 100.0 - clamp(fan_duty_percent)
    return clamp(fan_duty_percent)


def rpm_from_pulses(
    pulses: int,
    elapsed_seconds: float,
    pulses_per_revolution: int,
) -> float:
    if elapsed_seconds <= 0 or pulses_per_revolution <= 0 or pulses <= 0:
        return 0.0
    return round(pulses / elapsed_seconds * 60.0 / pulses_per_revolution, 1)


class FanController:
    def __init__(self, config: FanConfig):
        self.config = config
        self._fan_duty = 100.0
        self._target_duty = 100.0
        self._temp_c: float | None = None
        self._rpm: float | None = None
        self._tach_fault = False
        self._temp_fault = False
        self._critical = False
        self._startup_until = 0.0
        self._startup_checked = True
        self._startup_active = False
        self._startup_pulses = 0
        self._last_time: float | None = None
        self._last_pulses: int | None = None
        self._stall_elapsed = 0.0
        self._tach_recovery_elapsed = 0.0
        self._error: str | None = None

    def set_config(self, config: FanConfig) -> None:
        self.config = config

    def begin(self, now: float, initial_pulses: int = 0) -> None:
        self._fan_duty = (
            self.config.fail_safe_duty_percent
            if self.config.startup_test_seconds > 0
            else 0.0
        )
        self._target_duty = self._fan_duty
        self._startup_until = now + self.config.startup_test_seconds
        self._startup_checked = self.config.startup_test_seconds <= 0
        self._startup_active = not self._startup_checked
        self._startup_pulses = 0
        self._last_time = now
        self._last_pulses = int(initial_pulses)
        self._stall_elapsed = 0.0
        self._tach_recovery_elapsed = 0.0
        self._error = None

    def mark_tach_fault(self, message: str = "tachometer unavailable") -> None:
        self._tach_fault = True
        self._fan_duty = 100.0
        self._target_duty = 100.0
        self._tach_recovery_elapsed = 0.0
        self._error = message

    def _set_full_speed(self, error: str | None = None) -> None:
        self._fan_duty = 100.0
        self._target_duty = 100.0
        if error:
            self._error = error

    def tick(self, temp_c: float | None, pulses_total: int, now: float) -> ControlState:
        dt = 0.0 if self._last_time is None else max(0.0, now - self._last_time)
        if self._last_pulses is None:
            pulses_delta = max(0, int(pulses_total))
        else:
            pulses_delta = max(0, int(pulses_total) - self._last_pulses)
        self._last_pulses = int(pulses_total)
        self._last_time = now
        if dt > 0:
            self._rpm = rpm_from_pulses(
                pulses_delta,
                dt,
                self.config.tach.pulses_per_revolution,
            )
        self._temp_c = temp_c
        self._temp_fault = temp_c is None
        self._critical = temp_c is not None and temp_c >= self.config.critical_temp_c
        if not self._startup_checked:
            self._startup_pulses += pulses_delta
            if now < self._startup_until:
                self._startup_active = True
                self._set_full_speed()
                return self.state()
            self._startup_active = False
            self._startup_checked = True
            self._fan_duty = 0.0
            self._target_duty = 0.0
            self._stall_elapsed = 0.0
            if (
                self.config.tach.required
                and self.config.startup_test_seconds > 0
                and self._startup_pulses <= 0
            ):
                self.mark_tach_fault("tachometer pulses missing during startup test")
        else:
            self._startup_active = False
        if self._temp_fault:
            self._set_full_speed("temperature unavailable")
            return self.state()
        if self._tach_fault:
            if pulses_delta > 0 and dt > 0:
                self._tach_recovery_elapsed += dt
            elif dt > 0:
                self._tach_recovery_elapsed = 0.0
            if (
                self._tach_recovery_elapsed >= self.config.stall_grace_seconds
            ):
                self._tach_fault = False
                self._tach_recovery_elapsed = 0.0
                self._stall_elapsed = 0.0
                self._error = None
            else:
                self._set_full_speed()
                return self.state()
        if self._critical:
            self._set_full_speed("critical temperature")
            return self.state()
        self._error = None
        duty, target = next_duty(temp_c, self._fan_duty, self.config)
        self._fan_duty = duty
        self._target_duty = target
        if self.config.tach.required and duty > 0.0:
            if pulses_delta <= 0 and dt > 0:
                self._stall_elapsed += dt
            elif pulses_delta > 0:
                self._stall_elapsed = 0.0
            if self._stall_elapsed >= self.config.stall_grace_seconds:
                self.mark_tach_fault("tachometer pulses stopped")
                self._set_full_speed()
        else:
            self._stall_elapsed = 0.0
        if self._fan_duty <= 0.0:
            self._stall_elapsed = 0.0
        return self.state()

    def state(self) -> ControlState:
        error = self._error
        if error is None and self._temp_fault:
            error = "temperature unavailable"
        if error is None and self._tach_fault:
            error = "tachometer fault"
        return ControlState(
            fan_duty_percent=clamp(self._fan_duty),
            target_duty_percent=clamp(self._target_duty),
            gpio_duty_percent=gpio_duty_percent(
                self._fan_duty,
                self.config.pwm.inverted,
            ),
            temp_c=self._temp_c,
            rpm=self._rpm,
            tach_fault=self._tach_fault,
            temp_fault=self._temp_fault,
            critical=self._critical,
            startup=self._startup_active,
            error=error,
        )
