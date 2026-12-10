#!/usr/bin/env python3
import argparse
import json
import os
from collections import Counter
from datetime import datetime, timedelta, timezone

import routing_common


def parse_moment(value: str):
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def load_rows(root: str, days: int) -> list[dict]:
    path = os.path.join(root, "runtime", "routing-health", "health.jsonl")
    since = datetime.now(timezone.utc) - timedelta(days=max(1, days))
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                moment = parse_moment(str(row.get("ts") or ""))
                if moment is None or moment < since:
                    continue
                rows.append(row)
    except OSError:
        pass
    return rows


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((len(ordered) - 1) * share)))
    return ordered[index]


def build(root: str, days: int, include_cloud: bool = False) -> dict:
    rows = load_rows(root, days)
    status_latency = [
        float(row["latencyMs"]) for row in rows
        if isinstance(row.get("latencyMs"), (int, float))
    ]
    smoke_latency = [
        float(row["smokeLatencyMs"]) for row in rows
        if isinstance(row.get("smokeLatencyMs"), (int, float))
        and row.get("smokeStatusCode") == 200
    ]
    timestamps = [
        moment for row in rows
        if (moment := parse_moment(str(row.get("ts") or ""))) is not None
    ]
    timestamps.sort()
    gaps = [
        int((current - previous).total_seconds())
        for previous, current in zip(timestamps, timestamps[1:])
    ]
    ok = [row for row in rows if row.get("ok") is True]
    degraded = [
        row for row in rows
        if row.get("statusCode") == 200 and row.get("ok") is not True
    ]
    failed = [row for row in rows if row.get("statusCode") != 200]
    smoke_ok = [
        row for row in rows
        if row.get("smokeStatusCode") == 200 and row.get("smokeTripStatus") == 0
    ]
    report = {
        "generatedAt": routing_common.now_iso(),
        "window": {
            "days": days,
            "from": (
                datetime.now(timezone.utc) - timedelta(days=max(1, days))
            ).isoformat(),
            "to": routing_common.now_iso(),
        },
        "summary": {
            "probes": len(rows),
            "ok": len(ok),
            "degraded": len(degraded),
            "failed": len(failed),
            "smokeOk": len(smoke_ok),
            "availability": round(len(ok) / len(rows), 3) if rows else 0,
            "smokeSuccess": round(len(smoke_ok) / len(rows), 3) if rows else 0,
            "maxGapSeconds": max(gaps) if gaps else 0,
            "statusP50Ms": percentile(status_latency, 0.50),
            "statusP95Ms": percentile(status_latency, 0.95),
            "smokeP50Ms": percentile(smoke_latency, 0.50),
            "smokeP95Ms": percentile(smoke_latency, 0.95),
            "smokeP99Ms": percentile(smoke_latency, 0.99),
        },
        "versions": dict(Counter(
            str(row.get("version") or "?") for row in rows
        )),
        "statusCodes": dict(Counter(
            str(row.get("statusCode") or 0) for row in rows
        )),
        "last": rows[-1] if rows else None,
        "gaps": [
            {"seconds": gap}
            for gap in gaps
            if gap > 600
        ][:20],
    }
    if include_cloud:
        report["cloudRun"] = routing_common.cloud_run()
    return report


def render(report: dict) -> str:
    summary = report["summary"]
    lines = [
        (
            f"routing audit {report['window']['days']}d  "
            f"probes {summary['probes']}  ok {summary['ok']}  "
            f"degraded {summary['degraded']}  failed {summary['failed']}  "
            f"availability {summary['availability']:.0%}"
        ),
        (
            f"smoke {summary['smokeSuccess']:.0%}  "
            f"p50 {summary['smokeP50Ms']}ms  "
            f"p95 {summary['smokeP95Ms']}ms  "
            f"p99 {summary['smokeP99Ms']}ms  "
            f"max gap {summary['maxGapSeconds']}s"
        ),
    ]
    if report.get("versions"):
        lines.append("versions")
        for version, count in report["versions"].items():
            lines.append(f"  {version}  {count}")
    if report.get("gaps"):
        lines.append("gaps")
        for gap in report["gaps"][:10]:
            lines.append(f"  {gap['seconds']}s")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=routing_common.ROOT)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument(
        "--output",
        default="runtime/routing-audit/latest.json",
    )
    parser.add_argument("--cloud", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = build(args.root, max(1, args.days), args.cloud)
    if args.output:
        path = args.output
        if not os.path.isabs(path):
            path = os.path.join(args.root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
        if args.output:
            print(f"\nreport {path}")


if __name__ == "__main__":
    main()
