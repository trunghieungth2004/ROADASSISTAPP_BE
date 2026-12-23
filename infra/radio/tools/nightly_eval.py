#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tools"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import coverage
import eval_accuracy


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}-",
        text=True,
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            output.write(text)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def _hardlink_or_copy(source: Path, target: Path) -> bool:
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
        return True
    except OSError:
        pass
    try:
        shutil.copy2(source, target)
        return True
    except OSError:
        return False


def _sqlite_snapshot(source: Path, target: Path) -> bool:
    if not source.is_file():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(str(source), timeout=30)
    target_connection = sqlite3.connect(str(target), timeout=30)
    try:
        source_connection.backup(target_connection)
        return True
    except sqlite3.Error:
        return False
    finally:
        target_connection.close()
        source_connection.close()


def create_snapshot(
    root: Path,
    snapshot: Path,
    runtime: Path | None = None,
) -> dict:
    runtime = runtime or (root / "runtime")
    result = {
        "databases": [],
        "files": [],
        "transcripts": 0,
        "gazetteer": None,
    }
    for name in ("radio.db", "queue.db"):
        if _sqlite_snapshot(runtime / name, snapshot / name):
            result["databases"].append(name)
    for name in ("incidents.jsonl", "location-overrides.json"):
        if _hardlink_or_copy(runtime / name, snapshot / name):
            result["files"].append(name)
    state_source = runtime / "gazetteer" / "state.json"
    if state_source.is_file():
        _hardlink_or_copy(state_source, snapshot / "gazetteer" / "state.json")
    db_candidates = (
        runtime / "gazetteer" / "current" / "hcmc_gazetteer.sqlite",
        root / "data" / "hcmc_gazetteer.sqlite",
    )
    for candidate in db_candidates:
        if not candidate.exists():
            continue
        resolved = candidate.resolve()
        target = snapshot / "gazetteer" / "current" / "hcmc_gazetteer.sqlite"
        if _hardlink_or_copy(resolved, target):
            result["gazetteer"] = str(target)
            break
    transcript_root = runtime / "transcripts"
    if transcript_root.is_dir():
        for source_dir in transcript_root.iterdir():
            if not source_dir.is_dir():
                continue
            for source_file in source_dir.glob("*.jsonl"):
                target = (
                    snapshot / "transcripts" / source_dir.name / source_file.name
                )
                if _hardlink_or_copy(source_file, target):
                    result["transcripts"] += 1
    return result


def _integrity_check(path: Path) -> dict:
    if not path.is_file():
        return {"path": str(path), "status": "skip", "detail": "missing"}
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            row = connection.execute("PRAGMA quick_check").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as error:
        return {"path": str(path), "status": "fail", "detail": str(error)}
    detail = str(row[0]) if row and row[0] is not None else "unknown"
    status = "ok" if detail.lower() == "ok" else "fail"
    return {"path": str(path), "status": status, "detail": detail}


def _load_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return default
    return payload


def _load_ledger(path: Path) -> list[dict]:
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(
        len(ordered) - 1,
        max(0, int(round((len(ordered) - 1) * fraction))),
    )
    return round(float(ordered[index]), 1)


def _snapshot_coverage(
    root: Path,
    snapshot: Path,
    days: int,
    timezone_name: str,
    gap_minutes: int = 5,
) -> list[dict]:
    zone = coverage.local_zone(timezone_name)
    now = datetime.now(zone)
    boot = coverage.boot_info()
    boots = coverage.boot_intervals(boot["bootAt"], now)
    sources = []
    for source in coverage.load_sources(str(root)):
        source_id = str(source.get("id") or "")
        if not source_id:
            continue
        segments = coverage.load_queue_segments(str(snapshot), source_id)
        if segments is None:
            segments = coverage.load_segments(str(snapshot), source_id)
        report = coverage.source_report(
            source,
            segments,
            coverage.parse_windows(str(source.get("windows") or "")),
            days,
            zone,
            now,
            boots,
            max(1, gap_minutes) * 60,
        )
        sources.append(report)
    return sources


FAILURE_CATEGORIES = (
    "asr_shape",
    "audio_decode",
    "rate_limit",
    "validation_4xx",
    "provider_timeout",
    "provider_5xx",
    "other",
)


def failure_category(error) -> str:
    text = str(error or "").lower()
    if "invalid input shape" in text:
        return "asr_shape"
    if "invalid frame size" in text or "could not seek" in text:
        return "audio_decode"
    if "rate limit" in text or "too many requests" in text or re.search(r"\b429\b", text):
        return "rate_limit"
    if re.search(r"\b4\d\d\b", text) and (
        "returned" in text or "statuscode" in text or "error" in text
    ):
        return "validation_4xx"
    if re.search(r"\b5\d\d\b", text) or "request failed" in text:
        return "provider_5xx"
    if "timed out" in text or "timeout" in text:
        return "provider_timeout"
    return "other"


def _queue_metrics(
    snapshot: Path,
    since: datetime,
    previous_generated_at: str | None = None,
) -> dict:
    path = snapshot / "queue.db"
    result = {
        "counts": {},
        "recentFailed": 0,
        "recentFailedByCategory": {},
        "recentFailedExamples": [],
        "newFailedByTimestamp": 0,
        "newFailedByCategory": {},
        "newFailedExamples": [],
        "oldestPending": None,
    }
    if not path.is_file():
        return result
    previous = (
        coverage.moment(previous_generated_at)
        if previous_generated_at else None
    )
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            for row in connection.execute(
                "SELECT status, COUNT(*) AS total FROM jobs GROUP BY status"
            ):
                result["counts"][str(row["status"])] = int(row["total"])
            for row in connection.execute(
                """
                SELECT path, error, created_at, finished_at
                FROM jobs
                WHERE status = 'FAILED'
                ORDER BY id DESC
                """
            ):
                error = str(row["error"] or "")
                category = failure_category(error)
                created = coverage.moment(row["created_at"])
                if created is not None and created >= since:
                    result["recentFailed"] += 1
                    categories = result["recentFailedByCategory"]
                    categories[category] = categories.get(category, 0) + 1
                    if len(result["recentFailedExamples"]) < 5:
                        result["recentFailedExamples"].append({
                            "path": row["path"],
                            "error": error[:300],
                            "category": category,
                            "createdAt": row["created_at"],
                            "finishedAt": row["finished_at"],
                        })
                finished = coverage.moment(row["finished_at"])
                if previous is not None and finished is not None and finished >= previous:
                    result["newFailedByTimestamp"] += 1
                    new_categories = result["newFailedByCategory"]
                    new_categories[category] = new_categories.get(category, 0) + 1
                    if len(result["newFailedExamples"]) < 5:
                        result["newFailedExamples"].append({
                            "path": row["path"],
                            "error": error[:300],
                            "category": category,
                            "createdAt": row["created_at"],
                            "finishedAt": row["finished_at"],
                        })
            pending = connection.execute(
                """
                SELECT created_at
                FROM jobs
                WHERE status = 'PENDING'
                ORDER BY id
                LIMIT 1
                """
            ).fetchone()
            if pending is not None:
                result["oldestPending"] = pending["created_at"]
        finally:
            connection.close()
    except sqlite3.Error as error:
        result["error"] = str(error)
    return result

def _incident_metrics(snapshot: Path, since: datetime) -> dict:
    records = _load_ledger(snapshot / "incidents.jsonl")
    states = {}
    engines = {}
    fallback = 0
    total = 0
    resolver_latencies = []
    resolver_errors = 0
    for record in records:
        stamp = coverage.moment(record.get("ts") or record.get("segmentStart"))
        if stamp is None or stamp < since:
            continue
        total += 1
        state = str(record.get("candidateState") or "unknown")
        states[state] = states.get(state, 0) + 1
        engine = str(record.get("engine") or record.get("provider") or "unknown")
        engines[engine] = engines.get(engine, 0) + 1
        if record.get("fallback") or engine == "cloudflare":
            fallback += 1
        latency = record.get("resolverLatencyMs")
        if isinstance(latency, (int, float)):
            resolver_latencies.append(float(latency))
        if record.get("resolverError"):
            resolver_errors += 1
    return {
        "records": total,
        "states": states,
        "engines": engines,
        "fallback": fallback,
        "fallbackRate": round(fallback / total, 4) if total else 0.0,
        "confirmed": states.get("confirmed", 0),
        "watch": states.get("watch", 0),
        "duplicate": states.get("duplicate", 0),
        "rejected": states.get("rejected", 0),
        "resolverLatencyP95": _percentile(resolver_latencies, 0.95),
        "resolverErrors": resolver_errors,
    }


def _status_rank(status: str) -> int:
    return {"skip": 0, "pass": 1, "warn": 2, "fail": 3}.get(status, 0)


def _make_check(
    check_id: str,
    area: str,
    label: str,
    value,
    baseline,
    threshold: str,
    status: str,
    detail: str,
    unit: str = "",
) -> dict:
    delta = None
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isinstance(baseline, (int, float))
        and not isinstance(baseline, bool)
    ):
        delta = round(float(value) - float(baseline), 4)
    return {
        "id": check_id,
        "area": area,
        "label": label,
        "value": value,
        "unit": unit,
        "baseline": baseline,
        "delta": delta,
        "threshold": threshold,
        "status": status,
        "detail": detail,
    }


def load_history(path: Path, limit: int = 60) -> list[dict]:
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows[-limit:]


def _fallback_thresholds() -> tuple[float, float]:
    try:
        warn = float(os.getenv("RADIO_FALLBACK_RATE_MAX", "0.35"))
    except ValueError:
        warn = 0.35
    try:
        fail = float(os.getenv("RADIO_FALLBACK_RATE_FAIL", str(max(0.6, warn + 0.25))))
    except ValueError:
        fail = max(0.6, warn + 0.25)
    return max(0.0, warn), max(warn, fail)


def evaluate_snapshot(
    root: Path,
    snapshot: Path,
    snapshot_info: dict,
    days: int,
    timezone_name: str,
    fuzzy_samples: int,
    archive_limit: int,
    baseline: dict,
    previous_generated_at: str | None = None,
) -> dict:
    zone = coverage.local_zone(timezone_name)
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=max(1, days))
    db_path = snapshot_info.get("gazetteer") or ""
    overrides = eval_accuracy.evaluate_overrides(str(snapshot))
    if db_path:
        archive = eval_accuracy.evaluate_archive(
            str(snapshot),
            db_path,
            archive_limit,
        )
        fuzzy = eval_accuracy.evaluate_fuzzy(
            db_path,
            fuzzy_samples,
        )
    else:
        archive = {
            "totals": {
                "records": 0,
                "accepted": 0,
                "rejected": 0,
                "errors": 0,
                "acceptRate": 0.0,
            },
            "error": "gazetteer database not found",
        }
        fuzzy = {
            "samples": 0,
            "top1Recall": 0.0,
            "top5Recall": 0.0,
            "error": "gazetteer database not found",
        }
    coverage_sources = _snapshot_coverage(root, snapshot, days, timezone_name)
    queue = _queue_metrics(snapshot, since, previous_generated_at)
    incidents = _incident_metrics(snapshot, since)
    integrity = {
        "radio.db": _integrity_check(snapshot / "radio.db"),
        "queue.db": _integrity_check(snapshot / "queue.db"),
        "gazetteer": _integrity_check(Path(db_path)) if db_path else {
            "path": "",
            "status": "fail",
            "detail": "missing",
        },
    }
    coverage_map = {
        str(source.get("id")): source for source in coverage_sources
    }
    coverage_values = [
        float(source.get("coverage") or 0.0)
        for source in coverage_sources
    ]
    coverage_min = min(coverage_values) if coverage_values else 0.0
    archive_totals = archive.get("totals") or {}
    archive_accept_rate = float(archive_totals.get("acceptRate") or 0.0)
    archive_records = int(archive_totals.get("records") or 0)
    archive_errors = int(archive_totals.get("errors") or 0)
    fuzzy_samples_count = int(fuzzy.get("samples") or 0)
    fuzzy_top1 = float(fuzzy.get("top1Recall") or 0.0)
    fuzzy_top5 = float(fuzzy.get("top5Recall") or 0.0)
    fallback_warn, fallback_fail = _fallback_thresholds()
    failed_total = int(queue["counts"].get("FAILED", 0))
    baseline_failed = baseline.get("queueFailed")
    baseline_failed_known = (
        isinstance(baseline_failed, (int, float))
        and not isinstance(baseline_failed, bool)
    )
    timestamped_new = int(queue.get("newFailedByTimestamp") or 0)
    queue_baseline_supported = (
        baseline_failed_known or previous_generated_at is not None
    )
    total_delta = (
        max(0, failed_total - int(baseline_failed))
        if baseline_failed_known else 0
    )
    if queue_baseline_supported:
        new_failed = max(total_delta, timestamped_new)
    else:
        new_failed = 0
    metrics = {
        "overridePassRate": float(overrides.get("passRate") or 0.0),
        "overrideFailed": int(overrides.get("failed") or 0),
        "archiveRecords": archive_records,
        "archiveAcceptRate": archive_accept_rate,
        "archiveErrors": archive_errors,
        "fuzzySamples": fuzzy_samples_count,
        "fuzzyTop1Recall": fuzzy_top1,
        "fuzzyTop5Recall": fuzzy_top5,
        "coverageMin": round(coverage_min, 4),
        "queueFailed": failed_total,
        "queueNewFailed": int(new_failed),
        "queuePending": int(queue["counts"].get("PENDING", 0)),
        "queueDone": int(queue["counts"].get("DONE", 0)),
        "queueSkipped": int(queue["counts"].get("SKIPPED", 0)),
        "queueRecentFailed": int(queue.get("recentFailed") or 0),
        "incidentsRecords": int(incidents["records"]),
        "confirmed": int(incidents["confirmed"]),
        "watch": int(incidents["watch"]),
        "duplicate": int(incidents["duplicate"]),
        "rejected": int(incidents["rejected"]),
        "fallbackCount": int(incidents["fallback"]),
        "fallbackRate": float(incidents["fallbackRate"]),
        "resolverLatencyP95": incidents["resolverLatencyP95"],
        "resolverErrors": int(incidents["resolverErrors"]),
        "integrityOk": 0 if any(
            item.get("status") == "fail" for item in integrity.values()
        ) else 1,
        "gazetteerPresent": 1 if db_path else 0,
    }
    for source_id, source in coverage_map.items():
        metrics[f"coverage_{source_id}"] = float(source.get("coverage") or 0.0)
    checks = []
    integrity_failed = [
        name for name, item in integrity.items()
        if item.get("status") == "fail"
    ]
    integrity_present = [
        name for name, item in integrity.items()
        if item.get("status") != "skip"
    ]
    if integrity_failed:
        integrity_status = "fail"
    elif not integrity_present:
        integrity_status = "skip"
    else:
        integrity_status = "pass"
    checks.append(_make_check(
        "integrity.databases",
        "integrity",
        "SQLite and gazetteer integrity",
        0 if integrity_failed else 1,
        baseline.get("integrityOk"),
        "quick_check ok",
        integrity_status,
        (
            "failed: " + ", ".join(integrity_failed)
            if integrity_failed else
            ", ".join(
                f"{name}={item.get('status')}"
                for name, item in integrity.items()
            )
        ),
    ))
    checks.append(_make_check(
        "integrity.gazetteer",
        "gazetteer",
        "Gazetteer artifact present",
        1 if db_path else 0,
        baseline.get("gazetteerPresent"),
        "present",
        "pass" if db_path else "fail",
        (
            f"state={_load_json(snapshot / 'gazetteer' / 'state.json', {}).get('version') or '-'}"
            if db_path else "no gazetteer database found"
        ),
    ))
    overrides_total = int(overrides.get("overrides") or 0)
    if overrides_total == 0:
        overrides_status = "skip"
    elif int(overrides.get("failed") or 0) > 0:
        overrides_status = "fail"
    else:
        overrides_status = "pass"
    checks.append(_make_check(
        "overrides.alignment",
        "overrides",
        "Override alignment",
        metrics["overridePassRate"],
        baseline.get("overridePassRate"),
        "failed=0",
        overrides_status,
        (
            f"{overrides.get('passed', 0)}/{overrides_total} passed, "
            f"failed {overrides.get('failed', 0)}"
        ),
        "ratio",
    ))
    archive_baseline = baseline.get("archiveAcceptRate")
    if archive_records == 0:
        archive_status = "skip"
    elif archive_errors > 0:
        archive_status = "fail"
    elif isinstance(archive_baseline, (int, float)):
        delta = archive_accept_rate - float(archive_baseline)
        archive_status = "fail" if delta <= -0.08 else (
            "warn" if delta <= -0.03 else "pass"
        )
    else:
        archive_status = "pass"
    checks.append(_make_check(
        "archive.acceptance",
        "resolver",
        "Archive replay acceptance",
        metrics["archiveAcceptRate"],
        archive_baseline,
        "Δ >= -3% warn, >= -8% fail",
        archive_status,
        (
            f"{archive_totals.get('accepted', 0)}/"
            f"{archive_records} accepted, "
            f"rejected {archive_totals.get('rejected', 0)}, "
            f"errors {archive_errors}, "
            f"drift {archive.get('drift') or {}}"
        ),
        "ratio",
    ))
    fuzzy_baseline = baseline.get("fuzzyTop1Recall")
    if fuzzy_samples_count == 0:
        fuzzy_status = "skip"
    elif isinstance(fuzzy_baseline, (int, float)):
        delta = fuzzy_top1 - float(fuzzy_baseline)
        fuzzy_status = "fail" if delta <= -0.05 else (
            "warn" if delta <= -0.02 else "pass"
        )
    else:
        fuzzy_status = "pass"
    checks.append(_make_check(
        "fuzzy.retrieval",
        "resolver",
        "Fuzzy retrieval top-1",
        metrics["fuzzyTop1Recall"],
        fuzzy_baseline,
        "Δ >= -2% warn, >= -5% fail",
        fuzzy_status,
        (
            f"{fuzzy_samples_count} samples, "
            f"top5 {fuzzy_top5:.4f}, "
            f"latency {fuzzy.get('latencyMsPerQuery', 0)} ms/query"
        ),
        "ratio",
    ))
    if coverage_min < 0.90:
        coverage_status = "fail"
    elif coverage_min < 0.97:
        coverage_status = "warn"
    else:
        coverage_status = "pass"
    coverage_detail = ", ".join(
        f"{source.get('id')} {float(source.get('coverage') or 0):.3f} "
        f"(maxgap {source.get('maxGapSeconds', 0)}s, "
        f"segments {source.get('segments', 0)})"
        for source in coverage_sources
    ) or "no sources"
    checks.append(_make_check(
        "coverage.capture",
        "pipeline",
        "Capture coverage",
        round(coverage_min, 4),
        baseline.get("coverageMin"),
        ">=97% pass, <90% fail",
        coverage_status,
        coverage_detail,
        "ratio",
    ))
    if incidents["records"] == 0:
        fallback_status = "skip"
    elif float(incidents["fallbackRate"]) > fallback_fail:
        fallback_status = "fail"
    elif float(incidents["fallbackRate"]) > fallback_warn:
        fallback_status = "warn"
    else:
        fallback_status = "pass"
    resolver_p95 = metrics["resolverLatencyP95"]
    if not isinstance(resolver_p95, (int, float)) or isinstance(resolver_p95, bool):
        resolver_status = "skip"
    elif resolver_p95 > 10000:
        resolver_status = "fail"
    elif resolver_p95 > 5000:
        resolver_status = "warn"
    else:
        resolver_status = "pass"
    checks.append(_make_check(
        "resolver.latency",
        "resolver",
        "Resolver p95 latency",
        resolver_p95,
        baseline.get("resolverLatencyP95"),
        "<=5000ms pass, >10000ms fail",
        resolver_status,
        f"errors {metrics['resolverErrors']}, records {metrics['incidentsRecords']}",
        "ms",
    ))
    checks.append(_make_check(
        "provider.fallback",
        "pipeline",
        "Cloudflare fallback rate",
        metrics["fallbackRate"],
        baseline.get("fallbackRate"),
        f">{fallback_warn:.2f} warn, >{fallback_fail:.2f} fail",
        fallback_status,
        (
            f"{metrics['fallbackCount']}/{metrics['incidentsRecords']} "
            f"fallback, states {incidents['states']}, "
            f"engines {incidents['engines']}"
        ),
        "ratio",
    ))
    recent_failed = int(queue.get("recentFailed") or 0)
    recent_breakdown = ", ".join(
        f"{name}={count}"
        for name, count in sorted(
            (queue.get("recentFailedByCategory") or {}).items()
        )
    )
    if not queue_baseline_supported:
        queue_status = "skip"
        queue_threshold = "baseline run"
        queue_baseline = None
        queue_detail = (
            f"baseline established; new {new_failed} "
            f"(total failed {failed_total}, recent 2d {recent_failed}"
            + (f": {recent_breakdown}" if recent_breakdown else "")
            + f"), pending {metrics['queuePending']}, "
            f"done {metrics['queueDone']}, skipped {metrics['queueSkipped']}"
        )
    else:
        if new_failed >= 5:
            queue_status = "fail"
        elif new_failed >= 1:
            queue_status = "warn"
        else:
            queue_status = "pass"
        queue_threshold = ">=1 warn, >=5 fail"
        baseline_new = baseline.get("queueNewFailed")
        queue_baseline = (
            int(baseline_new)
            if isinstance(baseline_new, (int, float))
            and not isinstance(baseline_new, bool)
            else 0
        )
        queue_detail = (
            f"new {new_failed} (total failed {failed_total}); "
            f"recent 2d {recent_failed}"
            + (f": {recent_breakdown}" if recent_breakdown else "")
            + f"; pending {metrics['queuePending']}, "
            f"done {metrics['queueDone']}, skipped {metrics['queueSkipped']}"
            + (
                f", oldest pending {queue.get('oldestPending')}"
                if queue.get("oldestPending") else ""
            )
        )
    checks.append(_make_check(
        "queue.failures",
        "pipeline",
        "New queue failures",
        new_failed,
        queue_baseline,
        queue_threshold,
        queue_status,
        queue_detail,
        "count",
    ))

    passed = sum(1 for check in checks if check["status"] == "pass")
    warned = sum(1 for check in checks if check["status"] == "warn")
    failed = sum(1 for check in checks if check["status"] == "fail")
    skipped = sum(1 for check in checks if check["status"] == "skip")
    verdict = "fail" if failed else ("warn" if warned else "pass")
    return {
        "generatedAt": now.isoformat(),
        "window": {
            "days": max(1, days),
            "from": since.isoformat(),
            "to": now.isoformat(),
            "timezone": timezone_name,
        },
        "verdict": verdict,
        "summary": {
            "checks": len(checks),
            "passed": passed,
            "warned": warned,
            "failed": failed,
            "skipped": skipped,
        },
        "metrics": metrics,
        "checks": checks,
        "details": {
            "snapshot": snapshot_info,
            "overrides": overrides,
            "archive": archive,
            "fuzzy": fuzzy,
            "coverage": coverage_sources,
            "queue": queue,
            "incidents": incidents,
            "integrity": integrity,
        },
    }


def build_report(
    root: str | Path,
    days: int = 1,
    timezone_name: str = "Asia/Ho_Chi_Minh",
    fuzzy_samples: int = 60,
    archive_limit: int = 0,
    history_path: str | Path | None = None,
    runtime_dir: str | Path | None = None,
) -> dict:
    root_path = Path(root).resolve()
    runtime = (
        Path(runtime_dir).resolve()
        if runtime_dir else root_path / "runtime"
    )
    audit_dir = runtime / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    history = Path(history_path) if history_path else (
        audit_dir / "eval-history.jsonl"
    )
    previous = load_history(history)
    previous_entry = previous[-1] if previous else {}
    baseline = (
        previous_entry.get("metrics") or {}
        if isinstance(previous_entry, dict) else {}
    )
    previous_generated_at = (
        previous_entry.get("generatedAt")
        if isinstance(previous_entry, dict) else None
    )
    started = time.monotonic()
    snapshot_path = Path(tempfile.mkdtemp(
        prefix=".eval-snapshot-",
        dir=str(audit_dir),
    ))
    try:
        snapshot_info = create_snapshot(
            root_path,
            snapshot_path,
            runtime,
        )
        snapshot_info["transcriptFiles"] = snapshot_info.pop("transcripts", 0)
        snapshot_info["runtimeDir"] = str(snapshot_path)
        report = evaluate_snapshot(
            root_path,
            snapshot_path,
            snapshot_info,
            max(1, days),
            timezone_name,
            max(1, fuzzy_samples),
            max(0, archive_limit),
            baseline,
            previous_generated_at,
        )
    finally:
        shutil.rmtree(snapshot_path, ignore_errors=True)
    report["durationSeconds"] = round(time.monotonic() - started, 2)
    report["historyRuns"] = len(previous) + 1
    report["baselineAvailable"] = bool(baseline)
    return report


def append_history(path: Path, report: dict) -> None:
    entry = {
        "generatedAt": report["generatedAt"],
        "verdict": report["verdict"],
        "durationSeconds": report.get("durationSeconds"),
        "summary": report.get("summary"),
        "metrics": report.get("metrics"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def render(report: dict) -> str:
    lines = [
        (
            f"evaluation {str(report.get('verdict') or '-').upper()}  "
            f"checks {report.get('summary', {}).get('passed', 0)}/"
            f"{report.get('summary', {}).get('checks', 0)} passed  "
            f"warn {report.get('summary', {}).get('warned', 0)}  "
            f"fail {report.get('summary', {}).get('failed', 0)}  "
            f"skip {report.get('summary', {}).get('skipped', 0)}"
        ),
        (
            f"generated {report.get('generatedAt')}  "
            f"duration {report.get('durationSeconds', 0)}s"
        ),
        "",
    ]
    for check in report.get("checks") or []:
        value = check.get("value")
        delta = check.get("delta")
        value_text = (
            f"{value:.4f}" if isinstance(value, float) else str(value)
        )
        delta_text = (
            f" ({delta:+.4f})"
            if isinstance(delta, (int, float)) and not isinstance(delta, bool)
            else ""
        )
        lines.append(
            f"{str(check.get('status') or '').upper():5} "
            f"{str(check.get('area') or '-'):10} "
            f"{str(check.get('label') or '-'):30} "
            f"{value_text}{delta_text}  {check.get('detail') or ''}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    parser.add_argument("--fuzzy-samples", type=int, default=60)
    parser.add_argument("--archive-limit", type=int, default=0)
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--history", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    runtime = (
        Path(args.runtime_dir).resolve()
        if args.runtime_dir else root / "runtime"
    )
    output = (
        Path(args.output)
        if args.output else runtime / "audit" / "eval-daily.json"
    )
    if not output.is_absolute():
        output = root / output
    history = (
        Path(args.history)
        if args.history else runtime / "audit" / "eval-history.jsonl"
    )
    if not history.is_absolute():
        history = root / history
    report = build_report(
        root,
        max(1, args.days),
        args.timezone,
        args.fuzzy_samples,
        args.archive_limit,
        history_path=history,
        runtime_dir=runtime,
    )
    _atomic_write(
        output,
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
    )
    append_history(history, report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
        print(f"\nreport {output}")
        print(f"history {history}")


if __name__ == "__main__":
    main()
