#!/usr/bin/env python3
import argparse
import json
import math
import os
import shutil
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOT = "/home/archlinux/roadassist-watch-tiles"
DEFAULT_GATEWAY = "http://127.0.0.1:8080/watch-tiles/current"
DEFAULT_TOKEN_FILE = "/home/archlinux/roadassist-pi-gateway/.env"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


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


def age_seconds(value):
    moment = parse_iso(value)
    if moment is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - moment).total_seconds())


def read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else fallback
    except (OSError, json.JSONDecodeError):
        return fallback


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def read_token(path):
    value = os.getenv("WATCH_TILES_AUTH_TOKEN", "").strip()
    if value:
        return value
    if not path:
        return ""
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.startswith("WATCH_TILES_AUTH_TOKEN="):
                return line.split("=", 1)[1].strip()
    except OSError:
        return ""
    return ""


def request(url, token="", timeout=5.0, binary=False):
    headers = {"User-Agent": "RoadAssistWatchTiles/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            return {
                "ok": 200 <= response.status < 300,
                "status": response.status,
                "contentType": response.headers.get("Content-Type", ""),
                "body": body if binary else body.decode("utf-8", "replace"),
                "error": None,
            }
    except urllib.error.HTTPError as error:
        return {
            "ok": False,
            "status": error.code,
            "contentType": "",
            "body": b"" if binary else "",
            "error": f"HTTP {error.code}",
        }
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {
            "ok": False,
            "status": None,
            "contentType": "",
            "body": b"" if binary else "",
            "error": str(error)[:300],
        }


def tile_xy(lat, lng, z):
    n = 2 ** z
    x = int((lng + 180.0) / 360.0 * n)
    rad = math.radians(lat)
    y = int(
        (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi)
        / 2.0
        * n
    )
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


def notify(url, payload):
    if not url:
        return None
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return f"http:{response.status}"
    except (urllib.error.URLError, OSError) as error:
        return f"error:{error}"


def trim_history(path, retain_days):
    if retain_days <= 0 or not path.exists():
        return
    cutoff = datetime.now(timezone.utc).timestamp() - retain_days * 86400
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    kept = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        moment = parse_iso(row.get("ts"))
        if moment is not None and moment.timestamp() >= cutoff:
            kept.append(line)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    os.replace(temporary, path)


def evaluate(args, token):
    root = Path(args.root).expanduser().resolve()
    state_root = root / "runtime" / "watch-tiles"
    state_path = state_root / "state.json"
    state = read_json(state_path, {})
    current = state_root / "current"
    current_version = None
    if current.is_symlink():
        try:
            current_version = Path(os.readlink(current)).name
        except OSError:
            current_version = None
    current_manifest = read_json(current / "manifest.json", {})
    manifest_url = args.manifest_url or str(state.get("manifestUrl") or "")
    checks = {}
    problems = []

    def check(name, ok, detail):
        checks[name] = {"ok": ok, "detail": detail}
        if ok is False:
            problems.append(f"{name}: {detail}")

    check(
        "state",
        bool(state) and state.get("status") == "updated",
        f"status {state.get('status') or '-'}",
    )
    check(
        "current",
        bool(current_version) and state.get("version") == current_version,
        f"current {current_version or '-'} state {state.get('version') or '-'}",
    )
    check(
        "manifest",
        bool(current_manifest)
        and current_manifest.get("format") == "watch-tiles-v1"
        and current_manifest.get("version") == current_version,
        f"version {current_manifest.get('version') or '-'}",
    )
    if state.get("lastCheckStatus") == "failed":
        check(
            "last_sync",
            False,
            str(state.get("lastError") or "last sync failed"),
        )
    else:
        check(
            "last_sync",
            True,
            str(state.get("lastCheckStatus") or "updated"),
        )
    heartbeat_age = age_seconds(state.get("lastCheckAt") or state.get("at"))
    stale_seconds = max(1.0, args.stale_hours * 3600.0)
    check(
        "heartbeat",
        heartbeat_age is not None and heartbeat_age <= stale_seconds,
        f"age {heartbeat_age or 0:.0f}s limit {stale_seconds:.0f}s",
    )
    state_tiles = state.get("tiles")
    manifest_tiles = current_manifest.get("totalTiles")
    check(
        "tiles",
        isinstance(state_tiles, int)
        and isinstance(manifest_tiles, int)
        and state_tiles == manifest_tiles
        and state_tiles > 0,
        f"state {state_tiles} manifest {manifest_tiles}",
    )
    themes = current_manifest.get("themes") or ["light", "dark"]
    x, y = tile_xy(args.sample_lat, args.sample_lng, args.sample_zoom)
    sample_path = f"{args.sample_zoom}/{x}/{y}.webp"
    for theme in themes:
        tile_path = current / str(theme) / sample_path
        try:
            tile_size = tile_path.stat().st_size
        except OSError:
            tile_size = 0
        check(
            f"disk_tile_{theme}",
            tile_size > 0,
            f"{tile_path} bytes {tile_size}",
        )
    remote_manifest = None
    manifest_generated_age = None
    if manifest_url:
        response = request(manifest_url, timeout=args.timeout)
        if response["ok"]:
            try:
                remote_manifest = json.loads(response["body"])
                if not isinstance(remote_manifest, dict):
                    remote_manifest = None
            except json.JSONDecodeError:
                remote_manifest = None
        check(
            "remote_manifest",
            isinstance(remote_manifest, dict)
            and remote_manifest.get("format") == "watch-tiles-v1",
            (
                f"version {remote_manifest.get('version') or '-'}"
                if isinstance(remote_manifest, dict)
                else str(response["error"] or "invalid manifest")
            ),
        )
        if isinstance(remote_manifest, dict):
            manifest_generated_age = age_seconds(remote_manifest.get("generatedAt"))
            check(
                "freshness",
                manifest_generated_age is not None
                and manifest_generated_age <= stale_seconds,
                f"generated age {manifest_generated_age or 0:.0f}s",
            )
            remote_version = remote_manifest.get("version")
            if remote_version and remote_version != current_version:
                grace_seconds = max(0.0, args.manifest_grace_hours * 3600.0)
                gated = (
                    manifest_generated_age is not None
                    and manifest_generated_age > grace_seconds
                )
                check(
                    "sync_lag",
                    not gated,
                    f"current {current_version or '-'} remote {remote_version}",
                )
            else:
                check("sync_lag", True, "matches remote manifest")
    else:
        check("remote_manifest", False, "manifest URL missing")
    manifest_response = request(
        f"{args.gateway_url.rstrip('/')}/manifest.json",
        token=token,
        timeout=args.timeout,
    )
    gateway_manifest = None
    if manifest_response["ok"]:
        try:
            value = json.loads(manifest_response["body"])
            gateway_manifest = value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            gateway_manifest = None
    check(
        "gateway_manifest",
        isinstance(gateway_manifest, dict)
        and gateway_manifest.get("version") == current_version,
        (
            f"HTTP {manifest_response['status']} version "
            f"{(gateway_manifest or {}).get('version') or '-'}"
        ),
    )
    tile_response = request(
        f"{args.gateway_url.rstrip('/')}/light/{sample_path}",
        token=token,
        timeout=args.timeout,
        binary=True,
    )
    check(
        "gateway_tile",
        tile_response["ok"]
        and len(tile_response["body"]) > 0
        and "image/" in str(tile_response["contentType"]),
        (
            f"HTTP {tile_response['status']} bytes "
            f"{len(tile_response['body'])} type {tile_response['contentType']}"
        ),
    )
    try:
        free_bytes = shutil.disk_usage(root).free
    except OSError:
        free_bytes = 0
    check(
        "disk_free",
        free_bytes >= int(args.min_free_gb * 1024 ** 3),
        f"free {free_bytes / 1024 ** 3:.2f}GiB",
    )
    ok = not problems
    row = {
        "ts": now_iso(),
        "ok": ok,
        "current": current_version,
        "version": state.get("version") or current_version,
        "manifestVersion": (
            remote_manifest.get("version")
            if isinstance(remote_manifest, dict)
            else None
        ),
        "manifestGeneratedAt": (
            remote_manifest.get("generatedAt")
            if isinstance(remote_manifest, dict)
            else None
        ),
        "heartbeatAgeSeconds": heartbeat_age,
        "totalTiles": state_tiles,
        "freeBytes": free_bytes,
        "checks": checks,
        "problems": problems,
        "error": "; ".join(problems) if problems else None,
    }
    return state_root, row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=os.getenv("WATCH_TILES_ROOT", DEFAULT_ROOT))
    parser.add_argument(
        "--manifest-url",
        default=os.getenv("WATCH_TILES_MANIFEST_URL", ""),
    )
    parser.add_argument(
        "--gateway-url",
        default=os.getenv("WATCH_TILES_GATEWAY_URL", DEFAULT_GATEWAY),
    )
    parser.add_argument(
        "--token-file",
        default=os.getenv("WATCH_TILES_TOKEN_FILE", DEFAULT_TOKEN_FILE),
    )
    parser.add_argument("--stale-hours", type=float, default=192.0)
    parser.add_argument("--manifest-grace-hours", type=float, default=2.0)
    parser.add_argument("--retain-days", type=float, default=30.0)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--min-free-gb", type=float, default=2.0)
    parser.add_argument("--sample-zoom", type=int, default=14)
    parser.add_argument("--sample-lat", type=float, default=10.7626)
    parser.add_argument("--sample-lng", type=float, default=106.6602)
    parser.add_argument(
        "--webhook",
        default=(
            os.getenv("WATCH_TILES_ALERT_WEBHOOK")
            or os.getenv("ROUTING_ALERT_WEBHOOK")
            or os.getenv("RADIO_ALERT_WEBHOOK")
            or ""
        ),
    )
    args = parser.parse_args()
    token = read_token(args.token_file)
    state_root, row = evaluate(args, token)
    directory = state_root / "health"
    latest_path = directory / "latest.json"
    previous = read_json(latest_path, {})
    history_path = directory / "health.jsonl"
    directory.mkdir(parents=True, exist_ok=True)
    with open(history_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    trim_history(history_path, args.retain_days)
    atomic_json(latest_path, row)
    changed = previous.get("ok") is not None and previous.get("ok") != row["ok"]
    alert = None
    if changed or (not row["ok"] and not previous):
        text = (
            "watch tiles health recovered"
            if row["ok"]
            else "watch tiles health failed"
        )
        alert = notify(args.webhook, {"text": text, **row})
    print(json.dumps({**row, "stateChanged": changed, "alert": alert},
                     ensure_ascii=False))
    return 0 if row["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
