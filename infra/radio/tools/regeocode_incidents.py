#!/usr/bin/env python3
import argparse
import json
import os
import shutil
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def haversine_meters(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    import math

    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2)
        * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def normalise(value: str) -> str:
    import re
    import unicodedata

    text = (value or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def load_incidents(path: str) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def nearest_point(component: list, lat: float, lng: float):
    best = None
    for point in component:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        distance = haversine_meters(lat, lng, float(point[0]), float(point[1]))
        if best is None or distance < best[0]:
            best = (distance, float(point[0]), float(point[1]))
    return best


def label_keys(value: str) -> set[str]:
    text = normalise(value)
    keys = {text} if text else set()
    if text.startswith("duong ") and len(text) > 9:
        keys.add(text[6:])
    return keys


def entry_index(entries: list[dict]) -> dict[str, list[dict]]:
    index: dict[str, list[dict]] = {}
    for entry in entries:
        keys = label_keys(str(entry.get("name") or ""))
        for alias in entry.get("aliases") or []:
            keys.update(label_keys(str(alias)))
        for key in keys:
            if len(key) < 3:
                continue
            bucket = index.setdefault(key, [])
            if entry not in bucket:
                bucket.append(entry)
    return index


def matching_entries(
    index: dict[str, list[dict]],
    label: str,
) -> list[dict]:
    matches: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for key in sorted(label_keys(label), key=len, reverse=True):
        for entry in index.get(key) or []:
            identity = (
                str(entry.get("name") or ""),
                str(entry.get("kind") or ""),
            )
            if identity in seen:
                continue
            seen.add(identity)
            matches.append(entry)
    return matches


def proposal(entries: list[dict], lat: float, lng: float) -> dict | None:
    candidates = []
    for entry in entries:
        components = [
            component for component in (entry.get("components") or [])
            if component
        ]
        if not components and entry.get("points"):
            components = [entry.get("points") or []]
        for index, component in enumerate(components):
            point = nearest_point(component, lat, lng)
            if point is None:
                continue
            candidates.append((
                point[0],
                index,
                point[1],
                point[2],
                len(components),
            ))
    if not candidates:
        return None
    distance, index, point_lat, point_lng, component_count = min(candidates)
    if distance <= 1000:
        return {
            "action": "backfill",
            "lat": lat,
            "lng": lng,
            "distance": round(distance),
            "component": index,
            "precision": "component",
            "reason": "near-component",
        }
    if component_count == 1 and distance <= 5000:
        return {
            "action": "snap",
            "lat": point_lat,
            "lng": point_lng,
            "distance": round(distance),
            "component": index,
            "reason": "single-component",
        }
    if component_count > 1 and distance <= 2000:
        return {
            "action": "snap",
            "lat": point_lat,
            "lng": point_lng,
            "distance": round(distance),
            "component": index,
            "reason": "nearest-component",
        }
    return {
        "action": "review",
        "distance": round(distance),
        "component": index,
        "reason": "far-from-all-components",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    root = args.root
    import sys

    tools = os.path.join(ROOT, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    from hotspots import resolve_runtime

    runtime = resolve_runtime(root)
    incidents_path = os.path.join(runtime, "incidents.jsonl")
    gazetteer_path = os.path.join(root, "data", "hcmc_gazetteer.json")
    rows = load_incidents(incidents_path)
    overrides_path = os.path.join(runtime, "location-overrides.json")
    try:
        overrides = json.load(open(overrides_path, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        overrides = {}
    override_seqs = set()
    if isinstance(overrides, dict):
        for key in overrides:
            try:
                override_seqs.add(int(key))
            except (TypeError, ValueError):
                continue
    gazetteer = json.load(open(gazetteer_path, encoding="utf-8"))
    index = entry_index(gazetteer)

    proposals = []
    for record in rows:
        if int(record.get("seq") or 0) in override_seqs:
            continue
        if record.get("locationPrecision") not in (None, "", "none"):
            continue
        label = str(record.get("matchedLabel") or "")
        lat = record.get("lat")
        lng = record.get("lng")
        if not label or not isinstance(lat, (int, float)) or not isinstance(
            lng, (int, float)
        ):
            continue
        entries = matching_entries(index, label)
        if not entries:
            proposals.append({
                "seq": record.get("seq"),
                "label": label,
                "action": "review",
                "reason": "no-gazetteer-entry",
            })
            continue
        result = proposal(entries, float(lat), float(lng))
        if result is None:
            continue
        result.update({
            "seq": record.get("seq"),
            "label": label,
            "oldLat": lat,
            "oldLng": lng,
        })
        proposals.append(result)

    snap = [item for item in proposals if item["action"] == "snap"]
    backfill = [
        item for item in proposals if item["action"] == "backfill"
    ]
    review = [item for item in proposals if item["action"] == "review"]
    report = {
        "generated": datetime.now(timezone.utc).isoformat(),
        "total": len(rows),
        "candidates": len(proposals),
        "snap": len(snap),
        "backfill": len(backfill),
        "review": len(review),
        "proposals": proposals,
    }
    output = args.output or os.path.join(
        runtime,
        "audit",
        f"regeocode-{datetime.now(timezone.utc).date().isoformat()}.json",
    )
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({
        "total": report["total"],
        "candidates": report["candidates"],
        "snap": report["snap"],
        "backfill": report["backfill"],
        "review": report["review"],
        "report": output,
    }, indent=2))

    if not args.apply:
        return
    updates = snap + backfill
    if not updates:
        print("nothing to apply")
        return
    backup = incidents_path + (
        ".bak-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    )
    shutil.copy2(incidents_path, backup)
    by_seq = {int(item["seq"]): item for item in updates}
    for record in rows:
        item = by_seq.get(int(record.get("seq", 0)))
        if item is None:
            continue
        if item["action"] == "snap":
            record["lat"] = item["lat"]
            record["lng"] = item["lng"]
            record["locationPrecision"] = "regeocoded"
        else:
            record["locationPrecision"] = item.get(
                "precision",
                "component",
            )
        record["regeocodeReason"] = item["reason"]
    with open(incidents_path, "w", encoding="utf-8") as handle:
        for record in rows:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(
        f"applied {len(snap)} snaps and {len(backfill)} precision "
        f"backfills, backup {backup}"
    )


if __name__ == "__main__":
    main()
