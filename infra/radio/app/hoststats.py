import glob
import os
import shutil
import subprocess
import threading
import time

_LOCK = threading.Lock()
_LAST_CPU: tuple[int, int] | None = None
_LAST_SAMPLE: tuple[float, dict] | None = None
_CACHE_SECONDS = 2.0


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return None


def _cpu_sample() -> tuple[int, int] | None:
    line = _read("/proc/stat")
    if not line:
        return None
    parts = line.splitlines()[0].split()
    if len(parts) < 5:
        return None
    values = [int(value) for value in parts[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def _cpu_percent() -> float | None:
    global _LAST_CPU
    sample = _cpu_sample()
    if sample is None:
        return None
    with _LOCK:
        previous = _LAST_CPU
        _LAST_CPU = sample
    if previous is None:
        return None
    total = sample[0] - previous[0]
    idle = sample[1] - previous[1]
    if total <= 0:
        return None
    return round(max(0.0, min(100.0, (1.0 - idle / total) * 100.0)), 1)


def _memory() -> dict:
    values: dict[str, int] = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                values[parts[0].rstrip(":")] = int(parts[1]) * 1024
            except ValueError:
                continue
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", values.get("MemFree", 0))
    used = max(0, total - available)
    return {
        "totalBytes": total,
        "usedBytes": used,
        "availableBytes": available,
        "usedPercent": round(used / total * 100, 1) if total else None,
    }


def _disk(path: str) -> dict | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return {
        "path": path,
        "totalBytes": usage.total,
        "usedBytes": usage.used,
        "freeBytes": usage.free,
        "usedPercent": round(usage.used / usage.total * 100, 1) if usage.total else None,
    }


def _temperature() -> float | None:
    raw = _read("/sys/class/thermal/thermal_zone0/temp")
    if raw:
        try:
            return round(int(raw) / 1000.0, 1)
        except ValueError:
            pass
    return None


def _fan() -> dict:
    result: dict[str, int | None] = {"rpm": None, "pwm": None}
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/fan1_input")):
        value = _read(path)
        if value:
            try:
                result["rpm"] = int(value)
                break
            except ValueError:
                continue
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/pwm1")):
        value = _read(path)
        if value:
            try:
                result["pwm"] = int(value)
                break
            except ValueError:
                continue
    return result


def _throttled() -> str | None:
    try:
        completed = subprocess.run(
            ["vcgencmd", "get_throttled"],
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = completed.stdout.strip()
    if not value.startswith("throttled="):
        return None
    return value.split("=", 1)[1]


def _uptime() -> float:
    raw = _read("/proc/uptime")
    if not raw:
        return 0.0
    try:
        return float(raw.split()[0])
    except ValueError:
        return 0.0


def _platform() -> dict:
    configured = os.getenv("RADIO_HOST_PLATFORM", "").strip().lower()
    model = _read("/proc/device-tree/model")
    platform = configured or ("pi" if model and "Raspberry Pi" in model else "local")
    return {"platform": platform, "model": model}


def sample(data_dir: str, models_dir: str = "/models") -> dict:
    global _LAST_SAMPLE
    now = time.time()
    with _LOCK:
        cached = _LAST_SAMPLE
    if cached is not None and now - cached[0] < _CACHE_SECONDS:
        return dict(cached[1])
    load = [round(value, 2) for value in os.getloadavg()]
    platform = _platform()
    result = {
        "cpuPercent": _cpu_percent(),
        "load": {
            "one": load[0],
            "five": load[1],
            "fifteen": load[2],
        },
        "memory": _memory(),
        "dataDisk": _disk(data_dir),
        "modelsDisk": _disk(models_dir) if os.path.exists(models_dir) else None,
        "temperatureC": _temperature(),
        "fan": _fan(),
        "throttled": _throttled(),
        "uptimeSeconds": round(_uptime(), 1),
        "platform": platform["platform"],
        "model": platform["model"],
    }
    with _LOCK:
        _LAST_SAMPLE = (now, result)
    return dict(result)
