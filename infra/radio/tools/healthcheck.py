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


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def parse_moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def age_seconds(value: object) -> float | None:
    moment = parse_moment(value)
    if moment is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - moment).total_seconds())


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


def has_live_source(body: object) -> bool:
    if not isinstance(body, dict):
        return False
    sources = body.get("sources")
    if not isinstance(sources, list):
        return False
    for source in sources:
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
        if str(source.get("windowState") or "") == "live":
            return True
    return False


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
            continue
        segment_age = age_seconds(source.get("last_segment_at"))
        gap_limit = max(
            1.0,
            env_float("RADIO_CAPTURE_GAP_ALERT_SECONDS", 180.0),
        )
        if segment_age is not None and segment_age > gap_limit:
            failures.append({
                "id": label,
                "reason": f"no new segment for {segment_age:.0f}s",
            })
    return failures


def capture_failure(
    body: object,
    previous: object = None,
    threshold: int | None = None,
) -> list[dict]:
    if not isinstance(body, dict):
        return []
    limit = max(
        1,
        int(
            threshold if threshold is not None else
            env_float("RADIO_CAPTURE_EXITS_ALERT_PER_HOUR", 2)
        ),
    )
    previous_exits: dict[str, object] = {}
    if isinstance(previous, dict):
        raw_previous = previous.get("sources")
        if isinstance(raw_previous, list):
            for source in raw_previous:
                if isinstance(source, dict) and source.get("id"):
                    previous_exits[str(source["id"])] = source.get(
                        "lastCaptureExitAt"
                    )
    failures = []
    for source in body.get("sources") or []:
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
        last_exit = source.get("last_capture_exit_at")
        reason = str(source.get("last_capture_exit_reason") or "")
        exits = int(source.get("capture_exits_last_hour") or 0)
        stalls = int(source.get("capture_stalls_last_hour") or 0)
        exit_age = age_seconds(last_exit)
        if (
            last_exit
            and last_exit != previous_exits.get(label)
            and exit_age is not None
            and exit_age <= 3600
        ):
            failures.append({
                "id": label,
                "reason": reason or f"capture exited at {last_exit}",
                "captureExitAt": last_exit,
            })
            continue
        if exits >= limit:
            failures.append({
                "id": label,
                "reason": f"capture exited {exits} times in last hour",
            })
            continue
        if stalls > 0:
            failures.append({
                "id": label,
                "reason": f"capture stalled {stalls} times in last hour",
            })
    return failures


def coral_failure(body: object) -> dict | None:
    if not isinstance(body, dict):
        return None
    coral = body.get("coral")
    if not isinstance(coral, dict):
        return None
    status = str(coral.get("status") or "")
    if status == "online":
        return None
    if not has_live_source(body):
        return None
    error = coral.get("lastError") or coral.get("error") or "coral not online"
    return {
        "status": status or "unknown",
        "error": str(error)[:300],
    }


def music_failure(
    body: object,
    stale_limit: float | None = None,
    pending_limit: float | None = None,
) -> dict | None:
    if not isinstance(body, dict):
        return None
    worker = body.get("workerMusic")
    worker_enabled = (
        bool(worker.get("enabled")) if isinstance(worker, dict) else True
    )
    if not worker_enabled:
        return None
    music = body.get("music")
    if not isinstance(music, dict):
        if has_live_source(body):
            return {
                "status": "missing",
                "error": "music gate health missing",
            }
        return None
    if not has_live_source(body):
        return None
    status = str(music.get("status") or "")
    if status != "online":
        error = music.get("lastError") or music.get("error") or "music gate not online"
        return {"status": status or "unknown", "error": str(error)[:300]}
    backend = str(music.get("backend") or "").lower()
    device = music.get("device")
    if backend == "coral" and (
        not isinstance(device, dict) or device.get("present") is not True
    ):
        return {"status": "device", "error": "Coral device not present"}
    if music.get("healthy") is False:
        return {"status": "unhealthy", "error": "music gate unhealthy"}
    last_error = str(music.get("lastError") or "").strip()
    if last_error:
        return {"status": "error", "error": last_error[:300]}
    limit = (
        float(stale_limit)
        if stale_limit is not None
        else env_float("RADIO_MUSIC_STALE_SECONDS", 600)
    )
    last_scored = music.get("lastScoredAt")
    if last_scored:
        stale_seconds = music.get("staleSeconds")
        if not isinstance(stale_seconds, (int, float)):
            stale_seconds = age_seconds(last_scored)
        if isinstance(stale_seconds, (int, float)) and stale_seconds > limit:
            return {
                "status": "stale",
                "error": f"music gate stale for {stale_seconds:.0f}s",
            }
    pending_age = music.get("pendingAgeSeconds")
    pending_limit_value = (
        float(pending_limit)
        if pending_limit is not None
        else env_float("RADIO_MUSIC_PENDING_MAX_AGE_SECONDS", 300)
    )
    if (
        isinstance(pending_age, (int, float))
        and pending_age > pending_limit_value
    ):
        return {
            "status": "stale_queue",
            "error": f"music queue pending for {pending_age:.0f}s",
        }
    if isinstance(worker, dict):
        if "consecutiveErrors" in worker:
            consecutive = int(worker.get("consecutiveErrors") or 0)
            if consecutive > 0:
                return {
                    "status": "worker_error",
                    "error": (
                        "worker could not reach music gate "
                        f"{consecutive} consecutive times"
                    ),
                }
        elif int(worker.get("errors") or 0) > 0:
            return {
                "status": "worker_error",
                "error": (
                    "worker could not reach music gate "
                    f"{int(worker.get('errors') or 0)} times"
                ),
            }
    return None


def publish_failure(
    body: object,
    previous_drops: object = None,
    max_age: float | None = None,
) -> dict | None:
    if not isinstance(body, dict):
        return None
    queue = body.get("publishQueue")
    limit = (
        float(max_age)
        if max_age is not None
        else env_float("RADIO_PUBLISH_PENDING_MAX_AGE_SECONDS", 300)
    )
    if isinstance(queue, dict):
        pending = int(queue.get("pending") or 0) + int(
            queue.get("running") or 0
        )
        oldest = queue.get("oldestPending")
        oldest_age = age_seconds(oldest)
        if pending > 0 and oldest_age is not None and oldest_age > limit:
            return {
                "kind": "age",
                "error": f"publish queue oldest {oldest_age:.0f}s",
            }
    publish = body.get("publish")
    if not isinstance(publish, dict):
        return None
    current = {
        "staleDropped": int(publish.get("staleDropped") or 0),
        "expired": int(publish.get("expired") or 0),
        "queueFailed": int(publish.get("queueFailed") or 0),
        "apiErrors": int(publish.get("apiErrors") or 0),
    }
    if isinstance(previous_drops, dict):
        for key in ("staleDropped", "expired", "queueFailed"):
            previous_value = int(previous_drops.get(key) or 0)
            if current[key] > previous_value:
                delta = current[key] - previous_value
                return {
                    "kind": key,
                    "error": f"publish queue {key} increased by {delta}",
                }
    return None


def worker_failure(
    body: object,
    max_age: float | None = None,
) -> dict | None:
    if not isinstance(body, dict):
        return None
    limit = (
        float(max_age)
        if max_age is not None
        else env_float("RADIO_WORKER_LAG_SECONDS", 300)
    )
    queue = body.get("queue")
    if isinstance(queue, dict):
        age = age_seconds(queue.get("oldestPending"))
        if age is not None and age > limit:
            return {
                "kind": "worker_lag",
                "error": f"worker pending job age {age:.0f}s",
            }
    for source in body.get("sources") or []:
        if not isinstance(source, dict):
            continue
        metrics = source.get("metrics")
        if not isinstance(metrics, dict):
            continue
        lag = metrics.get("processingLagSeconds")
        if isinstance(lag, (int, float)) and lag > limit:
            return {
                "kind": "processing_lag",
                "error": (
                    f"source {source.get('id')} processing lag "
                    f"{float(lag):.0f}s"
                ),
            }
    return None


def fallback_failure(
    body: object,
    max_rate: float | None = None,
    min_count: int = 10,
) -> dict | None:
    if not isinstance(body, dict):
        return None
    today = body.get("today")
    if not isinstance(today, dict):
        return None
    if "recentIncidents" in today:
        count = int(today.get("recentIncidents") or 0)
        if count < min_count:
            return None
        rate = today.get("recentFallbackRate")
        if not isinstance(rate, (int, float)):
            rate = float(today.get("recentFallback") or 0) / max(1, count)
    else:
        count = int(today.get("incidents") or 0)
        if count < min_count:
            return None
        rate = today.get("fallbackRate")
        if not isinstance(rate, (int, float)):
            rate = float(today.get("fallback") or 0) / max(1, count)
    limit = (
        float(max_rate)
        if max_rate is not None
        else env_float("RADIO_FALLBACK_RATE_MAX", 0.35)
    )
    if float(rate) > limit:
        return {
            "kind": "fallback_rate",
            "rate": round(float(rate), 3),
            "error": f"fallback rate {float(rate):.0%} exceeds {limit:.0%}",
        }
    return None


def resource_failure(body: object) -> dict | None:
    if not isinstance(body, dict):
        return None
    host = body.get("host")
    if not isinstance(host, dict):
        return None
    resources = host.get("resources")
    if not isinstance(resources, dict):
        return None
    problems = []
    memory = resources.get("memory")
    if isinstance(memory, dict):
        used = memory.get("usedPercent")
        if isinstance(used, (int, float)) and used > env_float(
            "RADIO_MEMORY_USED_PERCENT_MAX",
            90,
        ):
            problems.append(f"memory {used:.0f}%")
    temperature = resources.get("temperatureC")
    if isinstance(temperature, (int, float)) and temperature > env_float(
        "RADIO_TEMPERATURE_MAX_C",
        80,
    ):
        problems.append(f"temperature {temperature:.1f}C")
    throttled = str(resources.get("throttled") or "")
    if throttled and throttled not in {"0x0", "0"}:
        problems.append(f"throttled {throttled}")
    disk = resources.get("dataDisk")
    if isinstance(disk, dict):
        used = disk.get("usedPercent")
        if isinstance(used, (int, float)) and used > env_float(
            "RADIO_DISK_USED_PERCENT_MAX",
            85,
        ):
            problems.append(f"disk {used:.0f}%")
    disk_rate = resources.get("diskWriteBytesPerSecond")
    if isinstance(disk_rate, (int, float)) and disk_rate > env_float(
        "RADIO_DISK_WRITE_BYTES_PER_SECOND_MAX",
        512 * 1024,
    ):
        problems.append(f"sd write {disk_rate:.0f}B/s")
    process = resources.get("process")
    if isinstance(process, dict):
        rss = process.get("rssBytes")
        if isinstance(rss, (int, float)) and rss > env_float(
            "RADIO_PROCESS_RSS_MAX_BYTES",
            1536 * 1024 * 1024,
        ):
            problems.append(f"rss {rss / 1024 ** 3:.2f}GB")
    if problems:
        return {"kind": "resources", "error": "; ".join(problems)}
    return None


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
    capture_failures = capture_failure(body, previous)
    coral_problem = coral_failure(body)
    music_problem = music_failure(body)
    drops = None
    if isinstance(body, dict) and isinstance(body.get("publish"), dict):
        publish = body["publish"]
        drops = {
            "staleDropped": int(publish.get("staleDropped") or 0),
            "expired": int(publish.get("expired") or 0),
            "queueFailed": int(publish.get("queueFailed") or 0),
            "apiErrors": int(publish.get("apiErrors") or 0),
        }
    previous_drops = (
        previous.get("publishDrops")
        if isinstance(previous, dict) and isinstance(
            previous.get("publishDrops"), dict)
        else None
    )
    publish_problem = publish_failure(body, previous_drops)
    worker_problem = worker_failure(body)
    fallback_problem = fallback_failure(body)
    resource_problem = resource_failure(body)
    problems = []
    if probe_error:
        problems.append({"kind": "probe", "error": probe_error})
    if failures:
        problems.append({
            "kind": "source",
            "error": "source down: " + ", ".join(
                str(item["id"]) for item in failures
            ),
            "details": failures,
        })
    if capture_failures:
        problems.append({
            "kind": "capture",
            "error": "capture restarts: " + ", ".join(
                str(item["id"]) for item in capture_failures
            ),
            "details": capture_failures,
        })
    if coral_problem:
        problems.append({
            "kind": "coral",
            "error": (
                f"coral {coral_problem['status']}: "
                f"{coral_problem['error']}"
            ),
        })
    if music_problem:
        problems.append({
            "kind": "music",
            "error": (
                f"music {music_problem['status']}: "
                f"{music_problem['error']}"
            ),
        })
    for problem in (
        publish_problem,
        worker_problem,
        fallback_problem,
        resource_problem,
    ):
        if problem:
            problems.append({"kind": problem.get("kind"), "error": problem.get("error")})
    ok = service_ok and not problems
    error = "; ".join(str(problem["error"]) for problem in problems) if problems else None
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
            "captureExitsLastHour": source.get("capture_exits_last_hour"),
            "captureStallsLastHour": source.get("capture_stalls_last_hour"),
            "lastCaptureExitAt": source.get("last_capture_exit_at"),
            "lastCaptureExitReason": source.get("last_capture_exit_reason"),
            "lastError": source.get("last_error"),
            "lastSegmentAt": source.get("last_segment_at"),
        })
    raw_coral = body.get("coral") if isinstance(body, dict) else None
    coral_info = None
    if isinstance(raw_coral, dict):
        coral_info = {
            "status": raw_coral.get("status"),
            "device": raw_coral.get("device"),
            "lastError": (
                coral_problem["error"]
                if coral_problem
                else raw_coral.get("lastError") or raw_coral.get("error")
            ),
        }
    raw_music = body.get("music") if isinstance(body, dict) else None
    music_info = None
    if isinstance(raw_music, dict):
        music_info = {
            "status": raw_music.get("status"),
            "healthy": raw_music.get("healthy"),
            "lastScoredAt": raw_music.get("lastScoredAt"),
            "staleSeconds": raw_music.get("staleSeconds"),
            "pendingAgeSeconds": raw_music.get("pendingAgeSeconds"),
            "scoredLastHour": raw_music.get("scoredLastHour"),
            "scored": raw_music.get("scored"),
            "skipped": raw_music.get("skipped"),
            "missed": raw_music.get("missed"),
            "errors": raw_music.get("errors"),
        }
    today = body.get("today") if isinstance(body, dict) else None
    fallback_info = None
    if isinstance(today, dict):
        fallback_info = {
            "incidents": today.get("incidents"),
            "fallback": today.get("fallback"),
            "fallbackRate": today.get("fallbackRate"),
            "fallbackReasons": today.get("fallbackReasons"),
        }
    resources = None
    if isinstance(body, dict) and isinstance(body.get("host"), dict):
        raw_resources = body["host"].get("resources")
        if isinstance(raw_resources, dict):
            resources = {
                "cpuPercent": raw_resources.get("cpuPercent"),
                "memory": raw_resources.get("memory"),
                "dataDisk": raw_resources.get("dataDisk"),
                "temperatureC": raw_resources.get("temperatureC"),
                "throttled": raw_resources.get("throttled"),
                "diskWriteBytesPerSecond": raw_resources.get(
                    "diskWriteBytesPerSecond"
                ),
                "process": raw_resources.get("process"),
            }
    backup = None
    if probe_error is None:
        try:
            from backup_radio import backup_if_due

            interval = env_float("RADIO_BACKUP_INTERVAL_SECONDS", 86400.0)
            if interval > 0:
                backup = backup_if_due(
                    args.root,
                    interval_seconds=interval,
                    keep=int(env_float("RADIO_BACKUP_KEEP", 14)),
                    external_dir=os.getenv("RADIO_BACKUP_EXTERNAL_DIR") or None,
                )
        except Exception as backup_error:
            backup = {"status": "error", "error": str(backup_error)[:300]}
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "ok": ok,
        "serviceOk": service_ok,
        "status": status,
        "latencyMs": latency,
        "error": error,
        "problems": problems,
        "sourceErrors": failures,
        "bootId": boot["bootId"],
        "seq": body.get("incident_seq") if isinstance(body, dict) else None,
        "sources": sources,
        "coral": coral_info,
        "music": music_info,
        "publishDrops": drops,
        "fallback": fallback_info,
        "resources": resources,
        "backup": backup,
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
