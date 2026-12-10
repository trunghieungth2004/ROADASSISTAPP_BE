#!/usr/bin/env python3
import argparse
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import routing_audit
import routing_common


def build(root: str, days: int) -> dict:
    rows = routing_audit.load_rows(root, days)
    hours = defaultdict(lambda: {"probes": 0, "ok": 0, "smokeOk": 0})
    for row in rows:
        moment = routing_audit.parse_moment(str(row.get("ts") or ""))
        if moment is None:
            continue
        key = moment.strftime("%Y-%m-%dT%H")
        hours[key]["probes"] += 1
        if row.get("ok") is True:
            hours[key]["ok"] += 1
        if (
            row.get("smokeStatusCode") == 200 and
            row.get("smokeTripStatus") == 0
        ):
            hours[key]["smokeOk"] += 1
    return {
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
            "hours": len(hours),
            "ok": sum(1 for row in rows if row.get("ok") is True),
            "smokeOk": sum(
                1 for row in rows
                if row.get("smokeStatusCode") == 200 and
                row.get("smokeTripStatus") == 0
            ),
        },
        "hours": dict(sorted(hours.items())),
        "versions": dict(Counter(str(row.get("version") or "?") for row in rows)),
    }


def render(report: dict) -> str:
    lines = [
        (
            f"routing coverage {report['window']['days']}d  "
            f"probes {report['summary']['probes']}  "
            f"hours {report['summary']['hours']}  "
            f"ok {report['summary']['ok']}  "
            f"smoke {report['summary']['smokeOk']}"
        ),
        f"{'hour':18} {'probes':>7} {'ok':>7} {'smoke':>7}",
    ]
    for hour, values in report["hours"].items():
        lines.append(
            f"{hour:18} {values['probes']:>7} "
            f"{values['ok']:>7} {values['smokeOk']:>7}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=routing_common.ROOT)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument(
        "--output",
        default="runtime/routing-coverage/latest.json",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = build(args.root, max(1, args.days))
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
