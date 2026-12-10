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


def proposal(entry: dict, lat: float, lng: float) -> dict | None:
    components = [
        component for component in (entry.get("components") or [])
        if component
    ]
    if not components:
        return None
    candidates = []
    for index, component in enumerate(components):
        point = nearest_point(component, lat, lng)
        if point is None:
            continue
        candidates.append((point[0], index, point[1], point[2]))
    if not candidates:
        return None
    distance, index, point_lat, point_lng = min(candidates)
    if distance <= 1000:
        return None
    if len(components) == 1 and distance <= 5000:
        return {
            "action": "snap",
            "lat": point_lat,
            "lng": point_lng,
            "distance": round(distance),
            "component": index,
            "reason": "single-component",
        }
    if len(components) > 1 and distance <= 2000:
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
    by_name = {}
    by_key = {}
    for entry in gazetteer:
        by_name.setdefault(entry["name"], entry)
        by_key.setdefault(normalise(entry["name"]), entry)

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
        entry = by_name.get(label) or by_key.get(normalise(label))
        if entry is None:
            proposals.append({
                "seq": record.get("seq"),
                "label": label,
                "action": "review",
                "reason": "no-gazetteer-entry",
            })
            continue
        result = proposal(entry, float(lat), float(lng))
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
    review = [item for item in proposals if item["action"] == "review"]
    report = {
        "generated": datetime.now(timezone.utc).isoformat(),
        "total": len(rows),
        "candidates": len(proposals),
        "snap": len(snap),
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
        "review": report["review"],
        "report": output,
    }, indent=2))

    if not args.apply:
        return
    if not snap:
        print("nothing to apply")
        return
    backup = incidents_path + (
        ".bak-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    )
    shutil.copy2(incidents_path, backup)
    by_seq = {int(item["seq"]): item for item in snap}
    for record in rows:
        item = by_seq.get(int(record.get("seq", 0)))
        if item is None:
            continue
        record["lat"] = item["lat"]
        record["lng"] = item["lng"]
        record["locationPrecision"] = "regeocoded"
        record["regeocodeReason"] = item["reason"]
    with open(incidents_path, "w", encoding="utf-8") as handle:
        for record in rows:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"applied {len(snap)} updates, backup {backup}")


if __name__ == "__main__":
    main()
