#!/usr/bin/env python3
import argparse
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_json(path: str, fallback):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return fallback


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def boot_info() -> dict:
    uptime = 0.0
    raw = read_text("/proc/uptime").split()
    if raw:
        try:
            uptime = float(raw[0])
        except ValueError:
            uptime = 0.0
    boot_id = read_text("/proc/sys/kernel/random/boot_id")
    started = datetime.fromtimestamp(
        time.time() - uptime,
        tz=timezone.utc,
    ).isoformat()
    return {
        "bootId": boot_id or None,
        "bootAt": started,
        "uptimeSeconds": round(uptime, 1),
    }


def record_boot(directory: str, boot: dict) -> bool:
    path = os.path.join(directory, "boots.jsonl")
    last = None
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    last = json.loads(line)
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    if last and last.get("bootId") == boot.get("bootId"):
        return False
    os.makedirs(directory, exist_ok=True)
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        **boot,
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return True


def source_failures(raw_sources: object) -> list[dict]:
    failures = []
    if not isinstance(raw_sources, list):
        return failures
    for source in raw_sources:
        if not isinstance(source, dict):
            continue
        if source.get("enabled") is False:
            continue
        states = {
            str(source.get("windowState") or ""),
            str(source.get("offAirState") or ""),
        }
        if states & {"off-hours", "off-air", "quiet"}:
            continue
        label = str(source.get("id") or "?")
        error = str(source.get("last_error") or "").strip()
        if error:
            failures.append({"id": label, "reason": error})
            continue
        if source.get("capture_running") is not True:
            failures.append({"id": label, "reason": "capture stopped"})
    return failures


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
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--url", default="http://127.0.0.1:8090/health")
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--webhook", default=os.getenv("RADIO_ALERT_WEBHOOK", ""))
    args = parser.parse_args()
    runtime = os.path.join(args.root, "runtime")
    directory = os.path.join(runtime, "health")
    os.makedirs(directory, exist_ok=True)
    boot = boot_info()
    record_boot(directory, boot)
    latest_path = os.path.join(directory, "latest.json")
    previous = read_json(latest_path, {})
    started = time.monotonic()
    status = 0
    body = {}
    probe_error = None
    try:
        with urllib.request.urlopen(args.url, timeout=args.timeout) as response:
            status = response.status
            body = json.loads(response.read().decode("utf-8"))
        service_ok = 200 <= status < 300
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as failure:
        probe_error = str(failure)
        service_ok = False
    latency = round((time.monotonic() - started) * 1000)
    raw_sources = body.get("sources") if isinstance(body, dict) else []
    failures = source_failures(raw_sources)
    ok = service_ok and not failures
    if probe_error:
        error = probe_error
    elif failures:
        error = "source down: " + ", ".join(
            str(item["id"]) for item in failures
        )
    else:
        error = None
    sources = []
    for source in raw_sources or []:
        if not isinstance(source, dict):
            continue
        sources.append({
            "id": source.get("id"),
            "captureRunning": source.get("capture_running"),
            "windowState": source.get("windowState"),
            "offAirState": source.get("offAirState"),
            "captureFailures": source.get("capture_failures"),
            "lastError": source.get("last_error"),
            "lastSegmentAt": source.get("last_segment_at"),
        })
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "ok": ok,
        "serviceOk": service_ok,
        "status": status,
        "latencyMs": latency,
        "error": error,
        "sourceErrors": failures,
        "bootId": boot["bootId"],
        "seq": body.get("incident_seq") if isinstance(body, dict) else None,
        "sources": sources,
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
            text = "radio health recovered"
        elif service_ok:
            text = "radio health degraded"
        else:
            text = "radio health failed"
        alert = notify(args.webhook, {
            "text": text,
            **row,
        })
    print(json.dumps({**row, "stateChanged": changed, "alert": alert},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
