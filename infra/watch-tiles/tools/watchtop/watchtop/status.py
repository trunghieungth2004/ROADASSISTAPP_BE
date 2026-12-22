#!/usr/bin/env python3
import argparse
import base64
import glob
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOT = "/home/archlinux/roadassist-watch-tiles"
DEFAULT_STALE_SECONDS = 8 * 24 * 3600
ALLOWED_THEMES = ("light", "dark")


def parse_iso(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def read_token_file(path):
    if not path:
        return ""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.startswith("WATCH_TILES_AUTH_TOKEN="):
            return line.split("=", 1)[1].strip()
    return os.getenv("WATCH_TILES_AUTH_TOKEN", "").strip()


def curl_json_response(url, token="", timeout=5):
    started = time.monotonic()
    if not url:
        return None, "not configured", None, 0.0
    command = ["curl", "-4", "-sS", "--max-time", str(timeout), "-w", "\n%{http_code}"]
    if token:
        command.extend(["-H", f"Authorization: Bearer {token}"])
    command.append(url)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout + 2)
    except (OSError, subprocess.SubprocessError) as error:
        latency = round((time.monotonic() - started) * 1000.0, 1)
        return None, str(error), None, latency
    latency = round((time.monotonic() - started) * 1000.0, 1)
    body = result.stdout
    code = ""
    if "\n" in body:
        body, code = body.rsplit("\n", 1)
    code_int = int(code) if code.isdigit() else None
    if result.returncode != 0 or code != "200":
        detail = result.stderr.strip() or f"HTTP {code or result.returncode}".strip()
        return None, detail, code_int, latency
    try:
        return json.loads(body), None, code_int, latency
    except json.JSONDecodeError as error:
        return None, f"invalid JSON: {error}", code_int, latency


def curl_json(url, token="", timeout=5):
    payload, error, _code, _latency = curl_json_response(url, token=token, timeout=timeout)
    return payload, error


def run_command(command, timeout=10):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def _read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _cpu_snapshot():
    raw = _read_text("/proc/stat")
    if not raw:
        return None
    parts = raw.splitlines()[0].split()
    if len(parts) < 5:
        return None
    try:
        values = [int(value) for value in parts[1:]]
    except ValueError:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def _cpu_percent():
    first = _cpu_snapshot()
    if first is None:
        return None
    time.sleep(0.1)
    second = _cpu_snapshot()
    if second is None:
        return None
    total = second[0] - first[0]
    idle = second[1] - first[1]
    if total <= 0:
        return None
    return round(max(0.0, min(100.0, (1.0 - idle / total) * 100.0)), 1)


def _load_average():
    try:
        values = os.getloadavg()
    except (OSError, AttributeError):
        raw = _read_text("/proc/loadavg")
        if not raw:
            return {}
        try:
            values = tuple(float(part) for part in raw.split()[:3])
        except (ValueError, TypeError):
            return {}
    return {
        "one": round(float(values[0]), 2),
        "five": round(float(values[1]), 2),
        "fifteen": round(float(values[2]), 2),
    }


def _memory_metrics():
    values = {}
    for line in (_read_text("/proc/meminfo") or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            values[parts[0].rstrip(":")] = int(parts[1]) * 1024
        except ValueError:
            continue
    total = values.get("MemTotal", 0)
    if not total:
        return {}
    available = values.get(
        "MemAvailable",
        values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0),
    )
    used = max(0, total - available)
    return {
        "totalBytes": total,
        "usedBytes": used,
        "availableBytes": available,
        "usedPercent": round(used / total * 100.0, 1),
    }


def _disk_metrics(root):
    target = Path(root) if Path(root).exists() else Path("/")
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return {}
    return {
        "totalBytes": usage.total,
        "usedBytes": usage.used,
        "freeBytes": usage.free,
        "usedPercent": round(usage.used / usage.total * 100.0, 1) if usage.total else None,
    }


def _temperature_c():
    for path in (
        "/sys/class/thermal/thermal_zone0/temp",
        "/sys/devices/virtual/thermal/thermal_zone0/temp",
    ):
        raw = _read_text(path)
        if not raw:
            continue
        try:
            return round(int(raw) / 1000.0, 1)
        except ValueError:
            continue
    return None


def _pi_fan_metrics():
    result = {"rpm": None, "pwm": None}
    candidate_dirs = []
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/fan1_input")):
        candidate_dirs.append(Path(path).parent)
    for path in sorted(glob.glob("/sys/devices/platform/cooling_fan/hwmon/hwmon*")):
        candidate_dirs.append(Path(path))
    for directory in candidate_dirs:
        name = _read_text(directory / "name")
        if name and name != "pwmfan":
            continue
        for key, filename in (("rpm", "fan1_input"), ("pwm", "pwm1")):
            raw = _read_text(directory / filename)
            if raw is None:
                continue
            try:
                result[key] = int(raw)
            except ValueError:
                continue
        if result["rpm"] is not None or result["pwm"] is not None:
            break
    return result


def _throttled_state():
    if not shutil.which("vcgencmd"):
        return None
    raw = run_command(["vcgencmd", "get_throttled"], timeout=1)
    if raw.startswith("throttled="):
        return raw.split("=", 1)[1].strip() or None
    return None


def _uptime_seconds():
    raw = _read_text("/proc/uptime")
    if not raw:
        return None
    try:
        return round(float(raw.split()[0]), 1)
    except (ValueError, IndexError):
        return None


def _host_identity():
    model = _read_text("/proc/device-tree/model") or _read_text("/sys/firmware/devicetree/base/model")
    configured = os.getenv("WATCHTOP_HOST_PLATFORM", "").strip().lower()
    if model:
        model = model.replace("\x00", "").strip()
    platform = configured or ("pi" if model and "Raspberry Pi" in model else "local")
    return platform, model or ""


def _fetch_fan_status(fan_url, timeout=2.0):
    if not fan_url:
        return None, None
    target = str(fan_url).rstrip("/")
    if not target.endswith("/status"):
        target += "/status"
    try:
        request = urllib.request.Request(target, method="GET")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as error:
        return None, str(error)[:160]
    if not isinstance(payload, dict):
        return None, "invalid fan status payload"
    return payload, None


def attach_fan_status(payload, fan_url, timeout=2.0):
    if not isinstance(payload, dict):
        return payload
    host = payload.get("host") if isinstance(payload.get("host"), dict) else {}
    updated_host = dict(host)
    if fan_url:
        fan_status, fan_error = _fetch_fan_status(fan_url, timeout=timeout)
        updated_host["fan"] = fan_status
        updated_host["fanError"] = fan_error
    updated = dict(payload)
    updated["host"] = updated_host
    return updated


def collect_host_metrics(root=DEFAULT_ROOT, fan_url="", timeout=2.0):
    platform, model = _host_identity()
    resources = {
        "cpuPercent": _cpu_percent(),
        "load": _load_average(),
        "memory": _memory_metrics(),
        "dataDisk": _disk_metrics(root),
        "temperatureC": _temperature_c(),
        "fan": _pi_fan_metrics(),
        "throttled": _throttled_state(),
        "uptimeSeconds": _uptime_seconds(),
        "platform": platform,
        "model": model,
    }
    fan_status = None
    fan_error = None
    if fan_url:
        fan_status, fan_error = _fetch_fan_status(fan_url, timeout=timeout)
    return {
        "resources": resources,
        "fan": fan_status,
        "fanError": fan_error,
        "collectedAt": datetime.now(timezone.utc).isoformat(),
    }


def read_state(state_path):
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def tile_stats(current_dir):
    counts = {}
    total_bytes = 0
    for theme in ALLOWED_THEMES:
        theme_dir = current_dir / theme
        tiles = list(theme_dir.rglob("*.webp")) if theme_dir.exists() else []
        counts[theme] = len(tiles)
        for tile in tiles:
            try:
                total_bytes += tile.stat().st_size
            except OSError:
                pass
    return counts, total_bytes


def _timer_properties(scope_args, timer_name="watch-tiles-sync.timer"):
    output = run_command(
        [
            "systemctl",
            *scope_args,
            "show",
            timer_name,
            "--property=NextElapseUSecRealtime",
            "--property=LastTriggerUSec",
            "--no-pager",
        ],
        timeout=3,
    )
    values = {}
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        value = value.strip()
        if value and value not in ("n/a", "0"):
            values[key.strip()] = value
    return values.get("NextElapseUSecRealtime"), values.get("LastTriggerUSec")


def collect_timer_info(timer_name="watch-tiles-sync.timer"):
    info = {"state": "unknown", "next": None, "last": None, "scope": None}
    if not shutil.which("systemctl"):
        return info
    for scope_args, scope_name in (([], "system"), (["--user"], "user")):
        state = run_command(
            ["systemctl", *scope_args, "is-active", timer_name],
            timeout=3,
        )
        if not state:
            continue
        info["state"] = state
        info["scope"] = scope_name
        next_at, last_at = _timer_properties(scope_args, timer_name)
        info["next"] = next_at
        info["last"] = last_at
        if state == "active":
            break
    return info


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _read_health_audit(state_root, now=None):
    health_dir = state_root / "health"
    latest_path = health_dir / "latest.json"
    latest = read_state(latest_path)
    latest = latest if isinstance(latest, dict) else {}
    current = now or datetime.now(timezone.utc)
    failures_24h = 0
    last_failure_at = None
    history_path = health_dir / "health.jsonl"
    if history_path.exists():
        try:
            lines = history_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or row.get("ok") is not False:
                continue
            moment = parse_iso(row.get("ts"))
            if moment is None:
                continue
            if (current - moment).total_seconds() <= 86400:
                failures_24h += 1
                if last_failure_at is None or str(row.get("ts")) > str(last_failure_at):
                    last_failure_at = row.get("ts")
    ts = latest.get("ts")
    checked = parse_iso(ts)
    age_seconds = (
        max(0.0, (current - checked).total_seconds())
        if checked is not None
        else None
    )
    problems = latest.get("problems")
    checks = latest.get("checks")
    available = bool(latest) or failures_24h > 0
    return {
        "available": available,
        "ok": latest.get("ok") if isinstance(latest.get("ok"), bool) else None,
        "ts": ts,
        "ageSeconds": age_seconds,
        "problems": [str(item) for item in problems] if isinstance(problems, list) else [],
        "error": latest.get("error"),
        "checks": checks if isinstance(checks, dict) else {},
        "heartbeatAgeSeconds": _number(latest.get("heartbeatAgeSeconds")),
        "totalTiles": _number(latest.get("totalTiles")),
        "manifestVersion": latest.get("manifestVersion"),
        "freeBytes": _number(latest.get("freeBytes")),
        "failures24h": failures_24h,
        "lastFailureAt": last_failure_at,
        "path": str(latest_path),
    }


def _manifest_checks(manifest, state, counts, total_tiles):
    version_ok = None
    if manifest.get("version"):
        version_ok = bool(manifest.get("matches"))
    elif manifest.get("url") and manifest.get("error"):
        version_ok = False
    state_sha = str(state.get("sha256") or "").strip().lower()
    manifest_sha = str(manifest.get("sha256") or "").strip().lower()
    sha_ok = None
    if state_sha and manifest_sha:
        sha_ok = state_sha == manifest_sha
    state_bytes = _number(state.get("bytes"))
    manifest_bytes = _number(manifest.get("bytes"))
    bytes_ok = None
    if state_bytes is not None and manifest_bytes is not None:
        bytes_ok = int(state_bytes) == int(manifest_bytes)
    expected_counts = manifest.get("tileCount") if isinstance(manifest.get("tileCount"), dict) else {}
    tile_counts_ok = None
    if expected_counts:
        tile_counts_ok = all(
            counts.get(theme, 0) == expected
            for theme, expected in expected_counts.items()
            if isinstance(expected, (int, float)) and not isinstance(expected, bool)
        )
        if not any(
            isinstance(expected, (int, float)) and not isinstance(expected, bool)
            for expected in expected_counts.values()
        ):
            tile_counts_ok = None
    expected_total = _number(manifest.get("totalTiles"))
    total_ok = None
    if expected_total is not None:
        total_ok = int(expected_total) == int(total_tiles)
    return {
        "version": version_ok,
        "sha256": sha_ok,
        "bytes": bytes_ok,
        "tileCounts": tile_counts_ok,
        "totalTiles": total_ok,
    }


def collect_status(
    root=DEFAULT_ROOT,
    gateway_url="",
    gateway_token="",
    token_file="",
    manifest_url="",
    stale_seconds=DEFAULT_STALE_SECONDS,
    timeout=5,
    fan_url="",
    include_host=True,
):
    root_path = Path(root).expanduser().resolve()
    state_root = root_path / "runtime" / "watch-tiles"
    state_path = state_root / "state.json"
    current = state_root / "current"
    versions_dir = state_root / "versions"
    state = read_state(state_path) or {}
    audit = _read_health_audit(state_root)
    current_version = None
    if current.is_symlink():
        try:
            current_version = Path(os.readlink(current)).name
        except OSError:
            current_version = None
    counts, total_bytes = (tile_stats(current) if current.exists() else ({"light": 0, "dark": 0}, 0))
    versions = []
    if versions_dir.exists():
        versions = sorted(
            entry.name
            for entry in versions_dir.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        )
    state_at = parse_iso(state.get("at"))
    age_seconds = None
    if state_at is not None:
        age_seconds = max(0.0, (datetime.now(timezone.utc) - state_at).total_seconds())
    heartbeat_at = state.get("lastCheckAt") or state.get("at")
    heartbeat_moment = parse_iso(heartbeat_at)
    heartbeat_age_seconds = None
    if heartbeat_moment is not None:
        heartbeat_age_seconds = max(
            0.0,
            (datetime.now(timezone.utc) - heartbeat_moment).total_seconds(),
        )
    last_check_status = state.get("lastCheckStatus")
    last_checked_version = state.get("lastCheckedVersion")
    last_check_error = state.get("lastError")
    disk_free = None
    try:
        disk_usage = shutil.disk_usage(state_root if state_root.exists() else root_path)
        disk_free = disk_usage.free
    except OSError:
        disk_free = None
    total_tiles = sum(counts.values())
    if not state or not current_version or total_tiles == 0:
        badge = "ERROR"
    elif heartbeat_age_seconds is not None and heartbeat_age_seconds > stale_seconds:
        badge = "STALE"
    elif last_check_status == "failed":
        badge = "WARN"
    else:
        badge = "OK"
    if badge == "OK" and audit.get("available") and audit.get("ok") is False:
        badge = "WARN"
    token = gateway_token or read_token_file(token_file)
    if not manifest_url:
        manifest_url = str(state.get("manifestUrl") or "")
    remote_manifest = None
    manifest_error = None
    manifest_http = None
    manifest_latency = None
    if manifest_url:
        remote_manifest, manifest_error, manifest_http, manifest_latency = curl_json_response(
            manifest_url,
            timeout=timeout,
        )
    manifest_data = remote_manifest if isinstance(remote_manifest, dict) else {}
    manifest_version = manifest_data.get("version")
    manifest_bytes = _number(manifest_data.get("bytes"))
    manifest_sha = str(manifest_data.get("sha256") or "").strip()
    manifest_zoom = manifest_data.get("zoom") if isinstance(manifest_data.get("zoom"), dict) else {}
    manifest_bounds = manifest_data.get("bounds") if isinstance(manifest_data.get("bounds"), dict) else {}
    manifest_tile_counts = manifest_data.get("tileCount") if isinstance(manifest_data.get("tileCount"), dict) else {}
    manifest_themes = manifest_data.get("themes") if isinstance(manifest_data.get("themes"), list) else []
    manifest = {
        "url": manifest_url,
        "version": manifest_version,
        "matches": bool(manifest_version and current_version and manifest_version == current_version),
        "error": manifest_error,
        "fetched": remote_manifest is not None,
        "httpStatus": manifest_http,
        "latencyMs": manifest_latency,
        "format": manifest_data.get("format"),
        "generatedAt": manifest_data.get("generatedAt"),
        "tileSize": manifest_data.get("tileSize"),
        "zoom": manifest_zoom,
        "themes": manifest_themes,
        "tileCount": manifest_tile_counts,
        "totalTiles": manifest_data.get("totalTiles"),
        "bytes": manifest_bytes,
        "sha256": manifest_sha,
        "bundleUrl": manifest_data.get("url"),
        "baseUrl": manifest_data.get("baseUrl"),
        "bounds": manifest_bounds,
        "attribution": manifest_data.get("attribution"),
    }
    checks = _manifest_checks(manifest, state, counts, total_tiles)
    if badge == "OK" and manifest.get("fetched") and checks.get("version") is False:
        badge = "WARN"
    gateway = None
    gateway_error = None
    if gateway_url:
        gateway_url_clean = gateway_url.rstrip("/")
        url = (
            gateway_url_clean
            if gateway_url_clean.endswith("/manifest.json")
            else f"{gateway_url_clean}/manifest.json"
        )
        response, gateway_error, gateway_http, gateway_latency = curl_json_response(
            url,
            token=token,
            timeout=timeout,
        )
        if response is not None:
            gateway = {
                "ok": True,
                "version": response.get("version"),
                "url": url,
                "httpStatus": gateway_http,
                "latencyMs": gateway_latency,
            }
        else:
            gateway = {
                "ok": False,
                "url": url,
                "httpStatus": gateway_http,
                "latencyMs": gateway_latency,
                "error": gateway_error,
            }
    timer_info = collect_timer_info()
    health_timer_info = collect_timer_info("watch-tiles-health.timer")
    state_url = str(state.get("url") or "")
    bundle_url = state_url or str(manifest_data.get("url") or "")
    bundle_name = Path(bundle_url.split("?", 1)[0]).name if bundle_url else ""
    bundle_bytes = _number(state.get("bytes"))
    if bundle_bytes is None:
        bundle_bytes = manifest_bytes
    bundle_sha = str(state.get("sha256") or "").strip() or manifest_sha
    host = {}
    if include_host:
        try:
            host = collect_host_metrics(root_path, fan_url=fan_url, timeout=min(3.0, float(timeout)))
        except Exception as error:
            host = {
                "resources": {},
                "fan": None,
                "fanError": str(error)[:160],
                "collectedAt": datetime.now(timezone.utc).isoformat(),
            }
    last_pull = {
        "at": state.get("at"),
        "status": state.get("status"),
        "version": state.get("version") or current_version,
        "previous": state.get("previous"),
        "bytes": _number(state.get("bytes")),
        "sha256": str(state.get("sha256") or "").strip() or None,
        "url": state_url or None,
        "manifestUrl": state.get("manifestUrl") or manifest_url or None,
        "tiles": state.get("tiles"),
        "themes": state.get("themes") if isinstance(state.get("themes"), list) else [],
    }
    return {
        "root": str(root_path),
        "badge": badge,
        "version": state.get("version") or current_version,
        "current": current_version,
        "previousVersion": state.get("previous"),
        "state": state,
        "stateStatus": state.get("status"),
        "pulledAt": state.get("at"),
        "lastPull": last_pull,
        "ageSeconds": age_seconds,
        "updatedAgeSeconds": age_seconds,
        "lastCheckAt": state.get("lastCheckAt"),
        "lastCheckStatus": last_check_status,
        "lastCheckedVersion": last_checked_version,
        "lastError": last_check_error,
        "heartbeatAt": heartbeat_at,
        "heartbeatAgeSeconds": heartbeat_age_seconds,
        "staleSeconds": stale_seconds,
        "audit": audit,
        "tileCounts": counts,
        "tileCountsExpected": manifest_tile_counts,
        "expectedTotalTiles": manifest_data.get("totalTiles"),
        "totalTiles": total_tiles,
        "tileBytes": total_bytes,
        "versions": versions,
        "versionsKept": len(versions),
        "diskFreeBytes": disk_free,
        "bundle": {
            "url": bundle_url or None,
            "name": bundle_name or None,
            "bytes": bundle_bytes,
            "sha256": bundle_sha or None,
        },
        "manifest": manifest,
        "manifestChecks": checks,
        "gateway": gateway,
        "gatewayError": gateway_error,
        "timer": timer_info.get("state"),
        "timerInfo": timer_info,
        "healthTimer": health_timer_info.get("state"),
        "healthTimerInfo": health_timer_info,
        "host": host,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }


def verify_payload(payload):
    payload = payload if isinstance(payload, dict) else {}
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    checks = payload.get("manifestChecks") if isinstance(payload.get("manifestChecks"), dict) else {}
    current = payload.get("current")
    version = payload.get("version")
    counts = payload.get("tileCounts") if isinstance(payload.get("tileCounts"), dict) else {}
    total_tiles = payload.get("totalTiles")
    results = []

    def add(name, ok, detail):
        results.append({"name": name, "ok": ok, "detail": detail})

    add(
        "state",
        bool(state) and state.get("status") == "updated",
        f"status {state.get('status') or '-'} at {state.get('at') or '-'}",
    )
    add(
        "current",
        bool(current) and bool(version) and current == version,
        f"current {current or '-'} state {version or '-'}",
    )
    add(
        "tiles",
        isinstance(total_tiles, (int, float)) and total_tiles > 0,
        f"total {total_tiles or 0} light {counts.get('light', 0)} dark {counts.get('dark', 0)}",
    )
    last_check_status = payload.get("lastCheckStatus") or state.get("lastCheckStatus")
    if last_check_status:
        last_error = payload.get("lastError") or state.get("lastError")
        add(
            "last check",
            last_check_status != "failed",
            f"status {last_check_status}" + (f": {last_error}" if last_error else ""),
        )
    heartbeat_age = _number(payload.get("heartbeatAgeSeconds"))
    stale_seconds = _number(payload.get("staleSeconds"))
    if heartbeat_age is not None and stale_seconds is not None:
        add(
            "heartbeat",
            heartbeat_age <= stale_seconds,
            f"age {heartbeat_age:.0f}s limit {stale_seconds:.0f}s",
        )
    audit = payload.get("audit") if isinstance(payload.get("audit"), dict) else {}
    if audit.get("available"):
        problems = audit.get("problems") or []
        detail = "; ".join(str(item) for item in problems[:3]) or str(audit.get("error") or "audit failed")
        add(
            "health audit",
            audit.get("ok") is True,
            f"ok {audit.get('ok')} {detail}".strip(),
        )
    manifest_configured = bool(manifest.get("url"))
    if manifest_configured:
        fetched = bool(manifest.get("fetched")) and not manifest.get("error")
        if fetched:
            add("manifest", True, f"version {manifest.get('version') or '-'}")
            add(
                "manifest version",
                bool(manifest.get("matches")),
                f"current {current or '-'} latest {manifest.get('version') or '-'}",
            )
            for key, label in (
                ("sha256", "bundle sha256"),
                ("bytes", "bundle bytes"),
                ("tileCounts", "tile counts"),
                ("totalTiles", "total tiles"),
            ):
                value = checks.get(key)
                if value is None:
                    add(label, None, "not available in state or manifest")
                else:
                    detail = "matches manifest"
                    if key == "sha256":
                        detail = f"expected {str(manifest.get('sha256') or '-')[:12]} local {str(state.get('sha256') or '-')[:12]}"
                    elif key == "bytes":
                        detail = f"expected {manifest.get('bytes')} local {state.get('bytes')}"
                    elif key == "tileCounts":
                        detail = f"disk {counts} expected {manifest.get('tileCount') or {}}"
                    elif key == "totalTiles":
                        detail = f"disk {total_tiles} expected {manifest.get('totalTiles')}"
                    add(label, bool(value), detail)
        else:
            add("manifest", False, f"fetch failed: {manifest.get('error') or 'no manifest data'}")
    else:
        add("manifest", None, "no manifest URL configured")
    gateway = payload.get("gateway")
    if gateway is None:
        add("gateway", None, "not configured")
    else:
        gateway_ok = bool(gateway.get("ok")) and (
            not gateway.get("version") or gateway.get("version") == current
        )
        add(
            "gateway",
            gateway_ok,
            f"version {gateway.get('version') or '-'} HTTP {gateway.get('httpStatus') or '-'}",
        )
    failed = [item["name"] for item in results if item["ok"] is False]
    return {
        "ok": not failed,
        "checks": results,
        "failed": failed,
        "checkedAt": datetime.now(timezone.utc).isoformat(),
    }


def remote_status(args):
    target = args.ssh_host
    key = os.path.expanduser(args.ssh_key or "~/.ssh/roadassist_pi")
    command = [
        "ssh",
        "-i",
        key,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        target,
        "python3",
        "-",
        "--root",
        args.root,
    ]
    if args.gateway_url:
        command.extend(["--gateway-url", args.gateway_url])
    if args.token_file:
        command.extend(["--token-file", args.token_file])
    if args.manifest_url:
        command.extend(["--manifest-url", args.manifest_url])
    stale_hours = getattr(args, "stale_hours", None)
    if stale_hours is not None:
        command.extend(["--stale-hours", str(stale_hours)])
    fan_url = getattr(args, "fan_url", "")
    if fan_url:
        command.extend(["--fan-url", str(fan_url)])
    if getattr(args, "no_host", False):
        command.append("--no-host")
    command.append("--json")
    script = Path(__file__).resolve().read_text(encoding="utf-8")
    result = subprocess.run(
        command,
        input=script,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "remote status failed")
    return json.loads(result.stdout)


def _usable_log_text(text):
    value = str(text or "").strip()
    if not value:
        return False
    if "No entries" in value or "No journal files" in value:
        return False
    return True


def fetch_logs(
    root=DEFAULT_ROOT,
    ssh_host="",
    ssh_key="",
    remote_root="",
    lines=80,
    timeout=15,
):
    line_count = max(1, min(500, int(lines)))
    if ssh_host:
        key = os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi")
        remote_base = (remote_root or str(root)).rstrip("/")
        state_file = shlex.quote(f"{remote_base}/runtime/watch-tiles/state.json")
        remote_command = (
            f"out=$(journalctl --user -u watch-tiles-sync.service -n {line_count} --no-pager 2>/dev/null || true); "
            "case \"$out\" in ''|*'No entries'*|*'No journal files'*) "
            f"out=$(journalctl -u watch-tiles-sync.service -n {line_count} --no-pager 2>/dev/null || true);; "
            "esac; "
            "case \"$out\" in ''|*'No entries'*|*'No journal files'*) "
            f"out=$(cat {state_file} 2>/dev/null || true);; "
            "esac; "
            "printf '%s\\n' \"$out\""
        )
        command = [
            "ssh",
            "-i",
            key,
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            ssh_host,
            remote_command,
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as error:
            return "", str(error)
        text = result.stdout.strip()
        if result.returncode != 0 and not text:
            return "", result.stderr.strip() or f"ssh exited {result.returncode}"
        return text or result.stderr.strip() or "no logs", None if result.returncode == 0 or text else "log fetch failed"
    if shutil.which("journalctl"):
        text = run_command(
            ["journalctl", "--user", "-u", "watch-tiles-sync.service", "-n", str(line_count), "--no-pager"],
            timeout=8,
        )
        if _usable_log_text(text):
            return text, None
        text = run_command(
            ["journalctl", "-u", "watch-tiles-sync.service", "-n", str(line_count), "--no-pager"],
            timeout=8,
        )
        if _usable_log_text(text):
            return text, None
    state = read_state(Path(root) / "runtime" / "watch-tiles" / "state.json") or {}
    return json.dumps(state, indent=2, ensure_ascii=False), None


def get_logs(root=DEFAULT_ROOT, ssh_host="", ssh_key="", remote_root="", lines=80):
    text, error = fetch_logs(
        root=root,
        ssh_host=ssh_host,
        ssh_key=ssh_key,
        remote_root=remote_root,
        lines=lines,
    )
    return text or error or "no logs"


def run_sync(root=DEFAULT_ROOT, manifest_url="", ssh_host="", ssh_key="", remote_root=""):
    script = Path(root) / "pi" / "watch_tiles_sync.py"
    arguments = ["--root", str(root)]
    if manifest_url:
        arguments.extend(["--manifest-url", manifest_url])
    arguments.extend(["--keep", "2"])
    if ssh_host:
        remote_command = [
            "ssh",
            "-i",
            os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi"),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            ssh_host,
            "python3",
            f"{remote_root}/pi/watch_tiles_sync.py",
            "--root",
            remote_root,
            "--keep",
            "2",
        ]
        if manifest_url:
            remote_command.extend(["--manifest-url", manifest_url])
        return subprocess.run(
            remote_command,
            capture_output=True,
            text=True,
            timeout=120,
        )
    return subprocess.run([sys.executable, str(script), *arguments], capture_output=True, text=True, timeout=120)


def read_tile(
    root=DEFAULT_ROOT,
    theme="light",
    z=16,
    x=0,
    y=0,
    ssh_host="",
    ssh_key="",
    remote_root="",
    timeout=15,
):
    if theme not in ALLOWED_THEMES:
        return None, f"invalid theme: {theme}"
    try:
        z = int(z)
        x = int(x)
        y = int(y)
    except (TypeError, ValueError):
        return None, "invalid tile coordinate"
    if z < 0 or z > 22:
        return None, "zoom must be 0..22"
    limit = 1 << z
    if not (0 <= x < limit and 0 <= y < limit):
        return None, "tile coordinate out of range"
    if ssh_host:
        key = os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi")
        base = (remote_root or str(root)).rstrip("/")
        remote_path = f"{base}/runtime/watch-tiles/current/{theme}/{z}/{x}/{y}.webp"
        command = [
            "ssh",
            "-i",
            key,
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            ssh_host,
            f"cat {shlex.quote(remote_path)}",
        ]
        try:
            result = subprocess.run(command, capture_output=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as error:
            return None, str(error)
        if result.returncode == 0 and result.stdout:
            return result.stdout, None
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        return None, detail[:160] or "tile not present in current version"
    target = (
        Path(root).expanduser().resolve()
        / "runtime"
        / "watch-tiles"
        / "current"
        / theme
        / str(z)
        / str(x)
        / f"{y}.webp"
    )
    try:
        data = target.read_bytes()
    except OSError:
        return None, "tile not present in current version"
    if not data:
        return None, "tile file is empty"
    return data, None


REMOTE_BATCH_SCRIPT = (
    "import base64,json,sys\n"
    "result={}\n"
    "for path in sys.argv[1:]:\n"
    "    try:\n"
    "        with open(path,'rb') as handle:\n"
    "            result[path]={'data':base64.b64encode(handle.read()).decode('ascii')}\n"
    "    except OSError as error:\n"
    "        result[path]={'error':str(error)[:160]}\n"
    "print(json.dumps(result))\n"
)


def _normalize_tile_request(request):
    try:
        theme, z, x, y = request
    except (TypeError, ValueError):
        return None, "invalid tile request"
    if theme not in ALLOWED_THEMES:
        return None, f"invalid theme: {theme}"
    try:
        z = int(z)
        x = int(x)
        y = int(y)
    except (TypeError, ValueError):
        return None, "invalid tile coordinate"
    if z < 0 or z > 22:
        return None, "zoom must be 0..22"
    limit = 1 << z
    if not (0 <= x < limit and 0 <= y < limit):
        return None, "tile coordinate out of range"
    return (theme, z, x, y), None


def _friendly_tile_error(error):
    text = str(error or "").strip()
    if not text:
        return "tile not present in current version"
    lowered = text.lower()
    if "no such file" in lowered or "not found" in lowered or "cannot open" in lowered:
        return "tile not present in current version"
    return text[:160]


def read_tiles(
    requests,
    root=DEFAULT_ROOT,
    ssh_host="",
    ssh_key="",
    remote_root="",
    timeout=20,
):
    results = {}
    valid = []
    for request in requests:
        key, error = _normalize_tile_request(request)
        raw_key = tuple(request) if isinstance(request, (list, tuple)) else request
        if error is not None:
            results[raw_key] = (None, error)
            continue
        if key in results:
            continue
        results[key] = (None, "tile unavailable")
        valid.append(key)
    if not valid:
        return results
    if not ssh_host:
        for key in valid:
            theme, z, x, y = key
            results[key] = read_tile(
                root=root,
                theme=theme,
                z=z,
                x=x,
                y=y,
            )
        return results
    base = (remote_root or str(root)).rstrip("/")
    path_map = {}
    for key in valid:
        theme, z, x, y = key
        path_map[key] = f"{base}/runtime/watch-tiles/current/{theme}/{z}/{x}/{y}.webp"
    key_path = os.path.expanduser(ssh_key or "~/.ssh/roadassist_pi")
    paths = list(path_map.values())
    remote_command = shlex.join(["python3", "-c", REMOTE_BATCH_SCRIPT, *paths])
    command = [
        "ssh",
        "-i",
        key_path,
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        ssh_host,
        remote_command,
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        message = str(error)[:160]
        for key in valid:
            results[key] = (None, message)
        return results
    if result.returncode != 0:
        message = (result.stderr or result.stdout or f"ssh exited {result.returncode}").strip()[:160]
        for key in valid:
            results[key] = (None, message or "tile fetch failed")
        return results
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        message = f"invalid tile batch response: {error}"[:160]
        for key in valid:
            results[key] = (None, message)
        return results
    if not isinstance(payload, dict):
        for key in valid:
            results[key] = (None, "invalid tile batch response")
        return results
    for key in valid:
        path = path_map[key]
        entry = payload.get(path)
        if isinstance(entry, dict) and entry.get("data") is not None:
            try:
                data = base64.b64decode(entry["data"])
            except Exception as error:
                results[key] = (None, f"invalid tile data: {error}")
                continue
            if data:
                results[key] = (data, None)
            else:
                results[key] = (None, "tile file is empty")
        else:
            error = entry.get("error") if isinstance(entry, dict) else "tile unavailable"
            results[key] = (None, _friendly_tile_error(error))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="watchtop-status")
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--gateway-url", default=os.getenv("WATCH_TILES_GATEWAY_URL", ""))
    parser.add_argument("--gateway-token", default=os.getenv("WATCH_TILES_AUTH_TOKEN", ""))
    parser.add_argument("--token-file", default="")
    parser.add_argument("--manifest-url", default=os.getenv("WATCH_TILES_MANIFEST_URL", ""))
    parser.add_argument("--stale-hours", type=float, default=float(os.getenv("WATCHTOP_STALE_HOURS", "192")))
    parser.add_argument("--fan-url", default=os.getenv("WATCHTOP_FAN_URL", "http://127.0.0.1:8095"))
    parser.add_argument("--no-host", action="store_true")
    parser.add_argument("--ssh-host", default="")
    parser.add_argument("--ssh-key", default=os.getenv("WATCH_TILES_SSH_KEY", "~/.ssh/roadassist_pi"))
    parser.add_argument("--remote-root", default=DEFAULT_ROOT)
    parser.add_argument("--remote-script", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.remote_script:
        args.remote_script = f"{args.remote_root}/tools/watchtop/watchtop/status.py"
    try:
        if args.ssh_host:
            payload = remote_status(args)
        else:
            payload = collect_status(
                root=args.root,
                gateway_url=args.gateway_url,
                gateway_token=args.gateway_token,
                token_file=args.token_file,
                manifest_url=args.manifest_url,
                stale_seconds=args.stale_hours * 3600,
                fan_url=args.fan_url,
                include_host=not args.no_host,
            )
    except Exception as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"TILES {payload.get('badge')}")
        print(f"version={payload.get('version')} current={payload.get('current')} status={payload.get('stateStatus')}")
        print(f"tiles={payload.get('tileCounts')} total={payload.get('totalTiles')} bytes={payload.get('tileBytes')}")
        if payload.get("gateway") is not None:
            print(f"gateway={payload.get('gateway')} error={payload.get('gatewayError')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
