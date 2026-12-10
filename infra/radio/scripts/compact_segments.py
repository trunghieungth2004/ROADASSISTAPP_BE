#!/usr/bin/env python3
import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--min-intersections", type=int, default=0)
    args = parser.parse_args()

    data = json.loads(Path(args.source).read_text(encoding="utf-8"))
    roads = data.get("roads") or {}
    intersections = data.get("intersections") or []

    node_index: dict[str, int] = {}
    kept: list[dict] = []
    for item in intersections:
        point = (float(item["lat"]), float(item["lng"]))
        keys = [key for key in item.get("roads") or [] if key in roads]
        if not keys:
            continue
        node_index[item["id"]] = len(kept)
        kept.append({
            "lat": round(point[0], 5),
            "lng": round(point[1], 5),
            "name": item.get("name"),
            "roads": keys,
        })

    road_keys = sorted(roads)
    road_index = {key: index for index, key in enumerate(road_keys)}
    names: list[str] = []
    name_index: dict[str, int] = {}

    def name_id(value: str | None) -> int:
        if not value:
            return -1
        if value not in name_index:
            name_index[value] = len(names)
            names.append(value)
        return name_index[value]

    compact_intersections = []
    for item in kept:
        compact_intersections.append([
            item["lat"],
            item["lng"],
            name_id(item["name"]),
            sorted({road_index[key] for key in item["roads"]}),
        ])

    segment_lists: list[list[list[float | int]]] = []
    total_segments = 0
    for key in road_keys:
        entries = []
        for segment in roads[key].get("segments") or []:
            source_id = segment.get("from")
            target_id = segment.get("to")
            source = node_index.get(f"n{source_id}", -1)
            target = node_index.get(f"n{target_id}", -1)
            entries.append([
                source,
                target,
                round(float(segment["lat"]), 5),
                round(float(segment["lng"]), 5),
                round(float(segment["length"]), 1),
            ])
        total_segments += len(entries)
        segment_lists.append(entries)

    payload = {
        "version": 1,
        "generated": data.get("generated"),
        "roads": road_keys,
        "roadNames": [
            roads[key].get("name") or key for key in road_keys
        ],
        "names": names,
        "intersections": compact_intersections,
        "segments": segment_lists,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    print(json.dumps({
        "roads": len(road_keys),
        "intersections": len(compact_intersections),
        "segments": total_segments,
        "bytes": output.stat().st_size,
    }, indent=2))


if __name__ == "__main__":
    main()
