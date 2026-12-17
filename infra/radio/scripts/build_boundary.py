#!/usr/bin/env python3
import argparse
import json
import math
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_URL = (
    "https://data.humdata.org/dataset/"
    "3cb544a9-9d04-4f54-94e2-93230efd8ceb/resource/"
    "cbba8fa0-277c-483e-a0eb-41f01519318d/download/"
    "vnm_admin_boundaries.geojson.zip"
)
DEFAULT_PCODE = "VNM.032"
DEFAULT_SIMPLIFY = 0.0003


def perpendicular_distance(point, start, end):
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    if dx == 0.0 and dy == 0.0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    t = (
        (point[0] - start[0]) * dx + (point[1] - start[1]) * dy
    ) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(
        point[0] - (start[0] + t * dx),
        point[1] - (start[1] + t * dy),
    )


def simplify_line(points, tolerance):
    if len(points) <= 2:
        return points
    start = points[0]
    end = points[-1]
    max_distance = 0.0
    index = 0
    for position in range(1, len(points) - 1):
        distance = perpendicular_distance(points[position], start, end)
        if distance > max_distance:
            max_distance = distance
            index = position
    if max_distance <= tolerance:
        return [start, end]
    left = simplify_line(points[: index + 1], tolerance)
    right = simplify_line(points[index:], tolerance)
    return left[:-1] + right


def simplify_ring(ring, tolerance):
    points = list(ring)
    if points[0] != points[-1]:
        points.append(points[0])
    open_ring = points[:-1]
    if len(open_ring) <= 4:
        return points
    anchor = min(open_ring, key=lambda item: (item[0], item[1]))
    anchor_index = open_ring.index(anchor)
    rotated = open_ring[anchor_index:] + open_ring[:anchor_index]
    opposite = max(
        rotated,
        key=lambda item: (item[0] - anchor[0]) ** 2
        + (item[1] - anchor[1]) ** 2,
    )
    opposite_index = rotated.index(opposite)
    first = simplify_line(rotated[: opposite_index + 1], tolerance)
    second = simplify_line(
        rotated[opposite_index:] + [rotated[0]],
        tolerance,
    )
    simplified = first[:-1] + second
    if simplified[0] != simplified[-1]:
        simplified.append(simplified[0])
    return simplified


def load_feature(args):
    temporary = None
    if args.input:
        source_path = Path(args.input)
    else:
        handle = tempfile.NamedTemporaryFile(
            suffix=".zip",
            delete=False,
        )
        temporary = Path(handle.name)
        handle.close()
        urllib.request.urlretrieve(args.url, temporary)
        source_path = temporary
    try:
        if source_path.suffix.lower() == ".zip":
            with tempfile.TemporaryDirectory() as directory:
                with zipfile.ZipFile(source_path) as archive:
                    member = next(
                        name for name in archive.namelist()
                        if name.endswith("admin1.geojson")
                    )
                    extracted = Path(directory) / "admin1.geojson"
                    extracted.write_bytes(archive.read(member))
                    raw = json.loads(extracted.read_text(encoding="utf-8"))
        else:
            raw = json.loads(source_path.read_text(encoding="utf-8"))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    for feature in raw.get("features", []):
        properties = feature.get("properties") or {}
        if str(properties.get("adm1_pcode") or "") == args.pcode:
            return feature
    raise SystemExit(f"boundary feature {args.pcode} not found")


def geometry_rings(geometry):
    geometry_type = geometry.get("type")
    if geometry_type == "Polygon":
        polygons = [geometry.get("coordinates") or []]
    elif geometry_type == "MultiPolygon":
        polygons = geometry.get("coordinates") or []
    else:
        raise SystemExit(f"unsupported geometry type: {geometry_type}")
    rings = []
    for polygon in polygons:
        if not isinstance(polygon, list) or not polygon:
            continue
        if len(polygon) > 1:
            raise SystemExit("boundary polygon contains unsupported holes")
        outer = polygon[0]
        if not isinstance(outer, list) or len(outer) < 4:
            continue
        ring = []
        for point in outer:
            if not isinstance(point, list) or len(point) < 2:
                continue
            lng = float(point[0])
            lat = float(point[1])
            if not math.isfinite(lat) or not math.isfinite(lng):
                continue
            ring.append([lng, lat])
        if len(ring) >= 4:
            rings.append(ring)
    if not rings:
        raise SystemExit("boundary geometry has no polygons")
    return rings


def build(args):
    feature = load_feature(args)
    properties = feature.get("properties") or {}
    geometry = feature.get("geometry") or {}
    rings = geometry_rings(geometry)
    simplified = []
    for ring in rings:
        reduced = simplify_ring(ring, args.simplify)
        simplified.append([[round(lat, 7), round(lng, 7)] for lng, lat in reduced])
    artifact = {
        "name": str(properties.get("adm1_name") or ""),
        "pcode": str(properties.get("adm1_pcode") or ""),
        "source": "OCHA HDX COD-AB Viet Nam vnm_admin1.geojson",
        "source_url": args.url,
        "source_date": args.source_date,
        "effective_date": str(properties.get("valid_from") or ""),
        "license": "CC BY-IGO",
        "version": args.version,
        "area_sqkm": properties.get("area_sqkm"),
        "simplify_degrees": args.simplify,
        "polygons": simplified,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(artifact, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(output),
        "rings": len(simplified),
        "points": sum(len(ring) for ring in simplified),
        "source_date": args.source_date,
        "effective_date": artifact["effective_date"],
    }), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="")
    parser.add_argument("--output", required=True)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--pcode", default=DEFAULT_PCODE)
    parser.add_argument("--simplify", type=float, default=DEFAULT_SIMPLIFY)
    parser.add_argument("--source-date", default="2026-12-08")
    parser.add_argument("--version", default="hdx-cod-ab-2026-12-08")
    args = parser.parse_args()
    build(args)


if __name__ == "__main__":
    main()
