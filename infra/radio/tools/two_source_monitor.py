#!/usr/bin/env python3
import argparse
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read_health(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def sample(health: dict) -> dict:
    sources = {}
    for item in health.get("sources") or []:
        if not isinstance(item, dict):
            continue
        cadence = item.get("cadence") or {}
        metrics = item.get("metrics") or {}
        sources[item.get("id")] = {
            "run": item.get("capture_running"),
            "last": item.get("last_segment_at"),
            "alert": cadence.get("alert"),
            "gaps": cadence.get("gapsLastHour"),
            "exits": item.get("capture_exits_last_hour"),
            "stalls": item.get("capture_stalls_last_hour"),
            "lastExit": item.get("last_capture_exit_at"),
            "queueWait": metrics.get("queueWaitSeconds"),
            "asrLatency": metrics.get("asrLatencySeconds"),
            "extractLatency": metrics.get("extractionLatencySeconds"),
            "publishLatency": metrics.get("publishLatencySeconds"),
            "lag": metrics.get("processingLagSeconds"),
        }
    host = (health.get("host") or {}).get("resources") or {}
    today = health.get("today") or {}
    return {
        "ts": datetime.now(timezone.utc).isoformat(),
        "queue": health.get("queue"),
        "publish": health.get("publishQueue"),
        "publishStats": health.get("publish"),
        "coral": health.get("coral"),
        "music": health.get("music"),
        "workerMusic": health.get("workerMusic"),
        "fallback": {
            "incidents": today.get("incidents"),
            "count": today.get("fallback"),
            "rate": today.get("fallbackRate"),
        },
        "cpu": host.get("cpuPercent"),
        "temp": host.get("temperatureC"),
        "throttled": host.get("throttled"),
        "diskWriteBytesPerSecond": host.get("diskWriteBytesPerSecond"),
        "process": host.get("process"),
        "sources": sources,
    }


def error_sample(error: Exception) -> dict:
    return {
        "ts": datetime.now(timezone.utc).isoformat(),
        "error": str(error)[:500],
    }


def append_sample(path: str, row: dict) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()


def run(url: str, output: str, interval: float, timeout: float, once: bool) -> None:
    while True:
        try:
            row = sample(read_health(url, timeout))
        except Exception as error:
            row = error_sample(error)
        append_sample(output, row)
        if once:
            return
        time.sleep(max(1.0, interval))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8090/health")
    parser.add_argument(
        "--out",
        default=os.path.join(ROOT, "runtime", "two-source-monitor.jsonl"),
    )
    parser.add_argument("--interval", type=float, default=300)
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    run(args.url, args.out, args.interval, args.timeout, args.once)


if __name__ == "__main__":
    main()
