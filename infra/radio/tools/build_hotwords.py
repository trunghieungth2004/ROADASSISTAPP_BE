#!/usr/bin/env python3
import argparse
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.geocode import normalise


def _alias_rows(db_path: str) -> list[dict]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = []
        queries = (
            """
            SELECT a.alias, a.normalized_alias, a.document_frequency,
                   a.collision_count, a.idf_weight, a.quality, r.name, r.kind,
                   r.priority, r.generic, r.traffic_relevant, r.manual
            FROM aliases a
            JOIN roads r ON r.id = a.entity_id
            WHERE a.entity_type = 'road' AND a.quality = 'canonical'
            """,
            """
            SELECT a.alias, a.normalized_alias, a.document_frequency,
                   a.collision_count, a.idf_weight, a.quality, r.name, r.kind,
                   r.priority, r.generic, r.traffic_relevant, r.manual
            FROM aliases a
            JOIN anchors r ON r.id = a.entity_id
            WHERE a.entity_type = 'anchor' AND a.quality = 'canonical'
            """,
            """
            SELECT a.alias, a.normalized_alias, a.document_frequency,
                   a.collision_count, a.idf_weight, a.quality, r.name, r.kind,
                   80 AS priority, 0 AS generic, 1 AS traffic_relevant,
                   0 AS manual
            FROM aliases a
            JOIN intersections r ON r.id = a.entity_id
            WHERE a.entity_type = 'intersection' AND a.quality = 'canonical'
              AND r.name IS NOT NULL
            """,
        )
        for query in queries:
            for row in connection.execute(query):
                rows.append(dict(row))
        return rows
    finally:
        connection.close()


def _clean_phrase(value: str) -> str:
    text = "".join(
        char if (char.isalnum() or char.isspace()) else " "
        for char in value
    )
    return " ".join(text.split()).upper()


def build_hotwords(
    db_path: str,
    limit: int = 1200,
    min_length: int = 6,
    max_df: int = 20,
    max_length: int = 60,
) -> list[str]:
    best: dict[str, dict] = {}
    for row in _alias_rows(db_path):
        alias = str(row.get("name") or row.get("alias") or "").strip()
        normalized = str(row.get("normalized_alias") or "").strip()
        if not alias or not normalized:
            continue
        if normalise(alias) != normalized:
            alias = str(row.get("alias") or "").strip()
        if len(normalized) < min_length or len(alias) > max_length:
            continue
        if not row.get("traffic_relevant"):
            continue
        if row.get("generic"):
            continue
        if int(row.get("document_frequency") or 1) > max_df:
            continue
        priority = float(row.get("priority") or 50)
        length = min(len(normalized), 32)
        idf = float(row.get("idf_weight") or 1.0)
        collisions = int(row.get("collision_count") or 0)
        score = priority + length * 0.2 + idf * 1.5 - collisions * 0.4
        if row.get("kind") in {"bridge", "tunnel", "junction"}:
            score += 8.0
        if row.get("manual"):
            score += 4.0
        if normalise(str(row.get("name") or "")) == normalized:
            score += 1.5
        cleaned = _clean_phrase(alias)
        if not cleaned or len(cleaned) < min_length:
            continue
        current = best.get(cleaned)
        if current is None or score > current["score"]:
            best[cleaned] = {
                "alias": cleaned,
                "score": score,
                "kind": row.get("kind"),
            }
    ranked = sorted(
        best.values(),
        key=lambda item: (-item["score"], item["alias"]),
    )
    return [item["alias"] for item in ranked[: max(1, int(limit))]]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit", type=int, default=1200)
    parser.add_argument("--min-length", type=int, default=6)
    parser.add_argument("--max-df", type=int, default=20)
    parser.add_argument("--max-length", type=int, default=60)
    args = parser.parse_args()
    words = build_hotwords(
        args.db,
        args.limit,
        args.min_length,
        args.max_df,
        args.max_length,
    )
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as handle:
        for word in words:
            handle.write(word + "\n")
    print(json.dumps({
        "output": args.output,
        "count": len(words),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
