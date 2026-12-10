#!/usr/bin/env python3
import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import coverage
import hotspots
from app.projection import build_events


def local_zone(name: str):
    return coverage.local_zone(name)


def moment(value):
    return coverage.moment(value)


def build(root: str, days: int, timezone_name: str) -> dict:
    zone = local_zone(timezone_name)
    now = datetime.now(zone)
    since = (now - timedelta(days=max(1, days) - 1)).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    runtime = os.path.join(root, "runtime")
    records = hotspots.load_projected_incidents(runtime)
    by_seq = {int(record.get("seq") or 0): record for record in records}
    events = build_events(records)
    recent = [
        record for record in records
        if (moment(record.get("ts")) or since) >= since
    ]
    recent_events = [
        event for event in events
        if (moment(event.get("lastTs")) or since) >= since
    ]
    states = Counter(
        str(record.get("candidateState") or "?") for record in recent
    )
    multi_location = [
        {
            "eventId": event.get("eventId"),
            "rootSeq": event.get("rootSeq"),
            "label": event.get("label"),
            "labels": event.get("labels") or [],
            "type": event.get("type"),
            "confirmed": event.get("confirmed"),
            "members": event.get("members"),
            "lastTs": event.get("lastTs"),
        }
        for event in recent_events
        if len(event.get("labels") or []) > 1 and int(event.get("confirmed") or 0) > 0
    ]
    collapses = []
    for record in recent:
        duplicate_of = record.get("duplicateOf")
        if duplicate_of is None:
            continue
        parent = by_seq.get(int(duplicate_of))
        if parent is None:
            continue
        batch = record.get("batchId") or record.get("segment")
        parent_batch = parent.get("batchId") or parent.get("segment")
        if not batch or batch != parent_batch:
            continue
        if hotspots.normalise(str(record.get("matchedLabel") or "")) != (
            hotspots.normalise(str(parent.get("matchedLabel") or ""))
        ):
            continue
        collapses.append({
            "seq": record.get("seq"),
            "rootSeq": duplicate_of,
            "label": record.get("matchedLabel"),
            "batchId": batch,
            "ts": record.get("ts"),
        })
    fallback = [
        {
            "seq": record.get("seq"),
            "ts": record.get("ts"),
            "engine": record.get("engine"),
            "label": record.get("matchedLabel"),
            "confidence": record.get("confidence"),
            "providerConfidence": record.get("providerConfidence"),
            "fallbackReason": record.get("fallbackReason"),
            "state": record.get("candidateState"),
        }
        for record in recent
        if record.get("fallback")
    ]
    precision_none = [
        {
            "seq": record.get("seq"),
            "ts": record.get("ts"),
            "label": record.get("matchedLabel"),
            "state": record.get("candidateState"),
        }
        for record in recent
        if not record.get("locationPrecision")
        and record.get("candidateState") in {"confirmed", "watch"}
    ]
    coverage_report = coverage.build(root, days, timezone_name, 5)
    host_down = [
        gap for gap in coverage_report.get("gaps") or []
        if gap.get("kind") == "host_down"
    ]
    capture_gaps = [
        gap for gap in coverage_report.get("gaps") or []
        if gap.get("kind") == "capture_gap"
    ]
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "window": {
            "days": days,
            "from": since.isoformat(),
            "to": now.isoformat(),
            "timezone": timezone_name,
        },
        "summary": {
            "records": len(recent),
            "confirmed": states.get("confirmed", 0),
            "watch": states.get("watch", 0),
            "duplicate": states.get("duplicate", 0),
            "rejected": states.get("rejected", 0),
            "outOfScope": states.get("out_of_scope", 0),
            "fallback": len(fallback),
            "precisionNone": len(precision_none),
            "multiLocationEvents": len(multi_location),
            "sameResponseCollapses": len(collapses),
            "hostDownGaps": len(host_down),
            "captureGaps": len(capture_gaps),
        },
        "multiLocation": multi_location,
        "sameResponseCollapses": collapses,
        "fallback": fallback,
        "precisionNone": precision_none,
        "coverage": {
            "host": coverage_report.get("host"),
            "sources": [
                {
                    "id": source.get("id"),
                    "coverage": source.get("coverage"),
                    "segments": source.get("segments"),
                    "maxGapSeconds": source.get("maxGapSeconds"),
                    "gaps": source.get("gaps") or [],
                }
                for source in coverage_report.get("sources") or []
            ],
            "gaps": coverage_report.get("gaps") or [],
        },
    }


def render(report: dict) -> str:
    summary = report["summary"]
    lines = [
        (
            f"audit {report['window']['days']}d  records {summary['records']}  "
            f"confirmed {summary['confirmed']}  watch {summary['watch']}  "
            f"duplicate {summary['duplicate']}  fallback {summary['fallback']}"
        ),
        (
            f"precision none {summary['precisionNone']}  "
            f"multi-location {summary['multiLocationEvents']}  "
            f"same-response collapses {summary['sameResponseCollapses']}  "
            f"host gaps {summary['hostDownGaps']}  "
            f"capture gaps {summary['captureGaps']}"
        ),
    ]
    if report["multiLocation"]:
        lines.append("")
        lines.append("multi-location")
        for event in report["multiLocation"][:20]:
            lines.append(
                f"  #{event['rootSeq']} {event['label']}  "
                f"{' + '.join(event['labels'])}  "
                f"confirmed {event['confirmed']}/{event['members']}"
            )
    if report["fallback"]:
        lines.append("")
        lines.append("fallback")
        for item in report["fallback"][:10]:
            lines.append(
                f"  #{item['seq']} {item['engine']} {item['label']} "
                f"{item['confidence']} raw {item['providerConfidence']} "
                f"{item.get('fallbackReason') or ''}"
            )
    if report["precisionNone"]:
        lines.append("")
        lines.append("precision none")
        for item in report["precisionNone"][:10]:
            lines.append(f"  #{item['seq']} {item['label']} {item['state']}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    parser.add_argument("--output", default="runtime/audit/latest.json")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = build(args.root, max(1, args.days), args.timezone)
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
            print(f"\nreport {args.output}")


if __name__ == "__main__":
    main()
