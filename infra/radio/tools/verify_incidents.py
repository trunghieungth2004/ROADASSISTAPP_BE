import argparse
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def load_reports(path: str) -> list[dict]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT ts, source, type, candidate_state, data
        FROM reports
        """
    ).fetchall()
    connection.close()
    result = []
    for row in rows:
        try:
            data = json.loads(row["data"])
        except (TypeError, ValueError):
            data = {}
        moment = parse_time(
            str(data.get("segmentStart") or row["ts"] or "")
        )
        if moment is None:
            continue
        labels = data.get("labels")
        if not isinstance(labels, list):
            labels = []
        label = data.get("matchedLabel")
        if label and label not in labels:
            labels.append(label)
        result.append(
            {
                "time": moment,
                "source": row["source"],
                "type": row["type"],
                "state": row["candidate_state"],
                "labels": sorted({str(value) for value in labels if value}),
                "segment": data.get("segment"),
            }
        )
    return result


def nearest(
    item: dict,
    candidates: list[dict],
    tolerance: float,
) -> dict | None:
    best = None
    best_delta = tolerance
    for candidate in candidates:
        if candidate["source"] != item["source"]:
            continue
        delta = abs((candidate["time"] - item["time"]).total_seconds())
        if delta <= best_delta:
            best = candidate
            best_delta = delta
    return best


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pi", required=True)
    parser.add_argument("--local", required=True)
    parser.add_argument("--tolerance", type=float, default=10)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    pi_reports = load_reports(args.pi)
    local_reports = load_reports(args.local)
    by_source: dict[str, list[dict]] = {}
    for report in local_reports:
        by_source.setdefault(str(report["source"]), []).append(report)

    pairs = []
    for report in pi_reports:
        match = nearest(
            report,
            by_source.get(str(report["source"]), []),
            args.tolerance,
        )
        if match is None:
            continue
        pairs.append(
            {
                "source": report["source"],
                "pi_type": report["type"],
                "local_type": match["type"],
                "pi_state": report["state"],
                "local_state": match["state"],
                "same_type": report["type"] == match["type"],
                "same_state": report["state"] == match["state"],
                "label_overlap": sorted(
                    set(report["labels"]) & set(match["labels"])
                ),
                "pi_labels": report["labels"],
                "local_labels": match["labels"],
            }
        )

    summary = {
        "pi_reports": len(pi_reports),
        "local_reports": len(local_reports),
        "pairs": len(pairs),
        "pi_by_source": dict(Counter(str(r["source"]) for r in pi_reports)),
        "local_by_source": dict(Counter(str(r["source"]) for r in local_reports)),
        "same_type": sum(1 for pair in pairs if pair["same_type"]),
        "same_state": sum(1 for pair in pairs if pair["same_state"]),
        "label_match": sum(1 for pair in pairs if pair["label_overlap"]),
    }
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(
                {"summary": summary, "pairs": pairs},
                handle,
                ensure_ascii=False,
                indent=2,
            )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
