#!/usr/bin/env python3
import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import routing_common


def trim_history(path: str, retain_days: float) -> int:
    if retain_days <= 0:
        return 0
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=retain_days)
    kept = []
    removed = 0
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            removed += 1
            continue
        moment = None
        try:
            moment = datetime.fromisoformat(str(row.get("ts") or "").replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
        except ValueError:
            moment = None
        if moment is None or moment < cutoff:
            removed += 1
            continue
        kept.append(line)
    if removed == 0:
        return 0
    temporary = f"{path}.{os.getpid()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.writelines(kept)
    os.replace(temporary, path)
    return removed


def read_json(path: str, fallback: dict) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fallback


def tiles_stale_reason(
    tiles_at: str | None,
    max_age_days: float,
    now: datetime | None = None,
) -> str | None:
    if not tiles_at or max_age_days <= 0:
        return None
    try:
        moment = datetime.fromisoformat(tiles_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    age_seconds = max(0.0, (current - moment).total_seconds())
    if age_seconds <= max_age_days * 86400:
        return None
    return (
        f"routing tiles stale for {age_seconds / 86400:.1f}d "
        f"(limit {max_age_days:g}d)"
    )


def notify(url: str, payload: dict) -> str | None:
    if not url:
        return None
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return f"http:{response.status}"
    except (urllib.error.URLError, OSError) as error:
        return f"error:{error}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=routing_common.ROOT)
    parser.add_argument("--url", default=routing_common.valhalla_url())
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--skip-smoke", action="store_true")
    parser.add_argument("--min-distance-meters", type=float, default=1000.0)
    parser.add_argument("--max-distance-meters", type=float, default=50000.0)
    parser.add_argument("--min-duration-seconds", type=float, default=60.0)
    parser.add_argument("--max-duration-seconds", type=float, default=7200.0)
    parser.add_argument("--retain-days", type=float, default=30.0)
    parser.add_argument(
        "--max-tiles-age-days",
        type=float,
        default=float(os.getenv("ROUTING_TILES_STALE_DAYS", "9")),
    )
    parser.add_argument(
        "--webhook",
        default=os.getenv(
            "ROUTING_ALERT_WEBHOOK",
            os.getenv("RADIO_ALERT_WEBHOOK", ""),
        ),
    )
    args = parser.parse_args()

    directory = os.path.join(args.root, "runtime", "routing-health")
    os.makedirs(directory, exist_ok=True)
    latest_path = os.path.join(directory, "latest.json")
    previous = read_json(latest_path, {})

    status = routing_common.status(args.url, args.timeout)
    smoke = (
        {"statusCode": 0, "latencyMs": 0, "body": {}, "error": "skipped"}
        if args.skip_smoke
        else routing_common.smoke(args.url, args.timeout + 5)
    )
    status_body = status.get("body") if isinstance(status.get("body"), dict) else {}
    smoke_body = smoke.get("body") if isinstance(smoke.get("body"), dict) else {}
    trip = smoke_body.get("trip") if isinstance(smoke_body, dict) else {}
    summary = trip.get("summary") if isinstance(trip, dict) else {}
    distance = summary.get("length") if isinstance(summary, dict) else None
    duration = summary.get("time") if isinstance(summary, dict) else None
    distance_meters = (
        float(distance) * 1000
        if isinstance(distance, (int, float)) else None
    )
    distance_ok = (
        distance_meters is not None
        and args.min_distance_meters <= distance_meters <= args.max_distance_meters
    )
    duration_ok = (
        isinstance(duration, (int, float))
        and args.min_duration_seconds <= float(duration) <= args.max_duration_seconds
    )
    status_ok = status.get("statusCode") == 200
    smoke_http_ok = smoke.get("statusCode") == 200
    smoke_trip_ok = trip.get("status") == 0
    smoke_ok = args.skip_smoke or (
        smoke_http_ok and smoke_trip_ok and distance_ok and duration_ok
    )
    ok = status_ok and smoke_ok
    error = status.get("error") or smoke.get("error")
    if status_ok and not smoke_ok:
        if not smoke_http_ok:
            error = error or f"smoke failed: HTTP {smoke.get('statusCode')}"
        elif not smoke_trip_ok:
            error = error or f"smoke trip status {trip.get('status')}"
        else:
            error = error or (
                f"smoke route out of bounds: distanceKm={distance} "
                f"durationSeconds={duration}"
            )
    tiles = status_body.get("tileset_last_modified")
    tiles_at = None
    if isinstance(tiles, (int, float)):
        tiles_at = datetime.fromtimestamp(tiles, tz=timezone.utc).isoformat()
    tiles_stale = tiles_stale_reason(
        tiles_at,
        args.max_tiles_age_days,
    )
    if tiles_stale:
        ok = False
        error = error or tiles_stale
    row = {
        "ts": routing_common.now_iso(),
        "ok": ok,
        "url": args.url,
        "statusCode": status.get("statusCode"),
        "latencyMs": status.get("latencyMs"),
        "version": status_body.get("version"),
        "tilesLastModified": tiles,
        "tilesAt": tiles_at,
        "tilesStale": bool(tiles_stale),
        "smokeStatusCode": smoke.get("statusCode"),
        "smokeLatencyMs": smoke.get("latencyMs"),
        "smokeTripStatus": trip.get("status"),
        "distanceMeters": summary.get("length") if isinstance(summary, dict) else None,
        "durationSeconds": summary.get("time") if isinstance(summary, dict) else None,
        "error": None if ok else error,
    }
    history_path = os.path.join(directory, "health.jsonl")
    with open(history_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    trim_history(history_path, args.retain_days)
    with open(latest_path, "w", encoding="utf-8") as handle:
        json.dump(row, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    changed = previous.get("ok") is not None and previous.get("ok") != ok
    alert = None
    if changed or (not ok and not previous):
        if ok:
            text = "routing health recovered"
        elif status_ok:
            text = "routing health degraded"
        else:
            text = "routing health failed"
        alert = notify(args.webhook, {"text": text, **row})
    print(json.dumps({**row, "stateChanged": changed, "alert": alert},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
