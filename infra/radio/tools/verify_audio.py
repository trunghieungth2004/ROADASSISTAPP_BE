import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone


def segment_time(path: str) -> datetime | None:
    match = re.search(r"segment-(\d{8})-(\d{6})", path)
    if not match:
        return None
    try:
        value = datetime.strptime(
            f"{match.group(1)}{match.group(2)}",
            "%Y%m%d%H%M%S",
        )
    except ValueError:
        return None
    return value.replace(tzinfo=timezone.utc)


def load_features(path: str) -> list[dict]:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT path, source_id, scored_at, features, top_classes
        FROM features
        """
    ).fetchall()
    connection.close()
    result = []
    for row in rows:
        moment = segment_time(str(row["path"]))
        if moment is None:
            continue
        result.append(
            {
                "path": row["path"],
                "source_id": row["source_id"],
                "time": moment,
                "features": json.loads(row["features"]),
                "top_classes": json.loads(row["top_classes"]),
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
        if candidate["source_id"] != item["source_id"]:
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

    pi_rows = load_features(args.pi)
    local_rows = load_features(args.local)
    by_source: dict[str, list[dict]] = {}
    for row in local_rows:
        by_source.setdefault(str(row["source_id"]), []).append(row)

    keys = sorted(
        {
            key
            for row in pi_rows + local_rows
            for key in row["features"]
        }
    )
    deltas: dict[str, list[float]] = {key: [] for key in keys}
    pairs = []
    for row in pi_rows:
        match = nearest(row, by_source.get(str(row["source_id"]), []), args.tolerance)
        if match is None:
            continue
        pair = {
            "source_id": row["source_id"],
            "pi_path": row["path"],
            "local_path": match["path"],
            "seconds": round(
                abs((match["time"] - row["time"]).total_seconds()),
                1,
            ),
            "pi_top": row["top_classes"][:3],
            "local_top": match["top_classes"][:3],
        }
        for key in keys:
            left = float(row["features"].get(key, 0.0))
            right = float(match["features"].get(key, 0.0))
            pair[key] = [round(left, 4), round(right, 4)]
            deltas[key].append(abs(left - right))
        pairs.append(pair)

    summary = {
        "pi_rows": len(pi_rows),
        "local_rows": len(local_rows),
        "pairs": len(pairs),
        "sources": sorted(by_source),
        "mae": {
            key: round(sum(values) / len(values), 4)
            for key, values in deltas.items()
            if values
        },
    }
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump({"summary": summary, "pairs": pairs}, handle, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
