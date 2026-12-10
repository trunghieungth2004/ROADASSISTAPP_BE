#!/usr/bin/env python3
import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

import routing_common


def read_json(path: str, fallback: dict) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fallback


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
    status_ok = status.get("statusCode") == 200
    smoke_ok = args.skip_smoke or (
        smoke.get("statusCode") == 200 and trip.get("status") == 0
    )
    ok = status_ok and smoke_ok
    error = status.get("error") or smoke.get("error")
    if status_ok and not smoke_ok:
        error = error or f"smoke failed: HTTP {smoke.get('statusCode')}"
    tiles = status_body.get("tileset_last_modified")
    tiles_at = None
    if isinstance(tiles, (int, float)):
        tiles_at = datetime.fromtimestamp(tiles, tz=timezone.utc).isoformat()
    row = {
        "ts": routing_common.now_iso(),
        "ok": ok,
        "url": args.url,
        "statusCode": status.get("statusCode"),
        "latencyMs": status.get("latencyMs"),
        "version": status_body.get("version"),
        "tilesLastModified": tiles,
        "tilesAt": tiles_at,
        "smokeStatusCode": smoke.get("statusCode"),
        "smokeLatencyMs": smoke.get("latencyMs"),
        "smokeTripStatus": trip.get("status"),
        "distanceMeters": summary.get("length") if isinstance(summary, dict) else None,
        "durationSeconds": summary.get("time") if isinstance(summary, dict) else None,
        "error": None if ok else error,
    }
    with open(os.path.join(directory, "health.jsonl"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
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
