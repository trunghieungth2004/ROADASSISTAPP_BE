#!/usr/bin/env python3
import argparse
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import osmium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import load_hcmc_boundary

DEFAULT_BOUNDS = (8.62, 106.32, 11.51, 107.58)
DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
ROAD_CLASSES = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "road",
}
MIN_SEGMENT_METERS = 8.0
MAX_SEGMENT_POINTS = 10
STRIP_PREFIXES = (
    "duong",
    "pho",
    "dai lo",
    "tinh lo",
    "huyen lo",
    "hem",
    "kiet",
    "nga ba",
    "nga tu",
    "nut giao",
    "quoc lo",
    "xa lo",
    "cao toc",
)


def normalise(value: str) -> str:
    text = (value or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def base_name(value: str) -> str:
    text = normalise(value)
    for prefix in STRIP_PREFIXES:
        if text.startswith(f"{prefix} "):
            candidate = text[len(prefix) + 1:]
            if len(candidate) >= 4:
                return candidate
    return text


def haversine_meters(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def in_bounds(
    lat: float,
    lng: float,
    bounds: tuple[float, float, float, float],
) -> bool:
    south, west, north, east = bounds
    return south <= lat <= north and west <= lng <= east


def tags_of(item: object) -> dict[str, str]:
    return {tag.k: tag.v for tag in item.tags}


def display_name(tags: dict[str, str]) -> str:
    for key in ("name", "name:vi", "official_name", "ref"):
        value = (tags.get(key) or "").strip()
        if value:
            return value
    return ""


def split_values(value: str) -> list[str]:
    return [
        part.strip()
        for chunk in re.split(r"[;]", value or "")
        for part in re.split(r"\s*/\s*", chunk)
        if part.strip()
    ]


def aliases_for(tags: dict[str, str], name: str) -> set[str]:
    values = {name}
    for key in (
        "name",
        "name:vi",
        "name:en",
        "official_name",
        "alt_name",
        "old_name",
        "loc_name",
        "short_name",
        "ref",
    ):
        for value in split_values(tags.get(key, "")):
            values.add(value)
    aliases = {base_name(value) for value in values if value}
    return {alias for alias in aliases if len(alias) >= 4}


def sample_points(
    points: list[tuple[float, float]],
    limit: int = MAX_SEGMENT_POINTS,
) -> list[list[float]]:
    if len(points) <= limit:
        chosen = points
    else:
        step = (len(points) - 1) / (limit - 1)
        chosen = [points[round(index * step)] for index in range(limit)]
    return [[round(lat, 6), round(lng, 6)] for lat, lng in chosen]


def segment_id(
    road_key: str,
    first: int | None,
    last: int | None,
    midpoint: tuple[float, float],
) -> str:
    seed = (
        f"{road_key}:{first}:{last}:"
        f"{round(midpoint[0], 5)}:{round(midpoint[1], 5)}"
    )
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
    return f"{road_key.replace(' ', '-')}-{digest}"


class IntersectionFinder(osmium.SimpleHandler):
    def __init__(
        self,
        bounds: tuple[float, float, float, float],
        boundary=None,
    ):
        super().__init__()
        self.bounds = bounds
        self.boundary = boundary
        self.node_road: dict[int, int] = {}
        self.node_coords: dict[int, tuple[float, float]] = {}
        self.intersections: dict[int, set[int]] = defaultdict(set)
        self.named: dict[int, str] = {}
        self.road_keys: dict[int, str] = {}
        self.road_names: dict[int, str] = {}
        self.road_aliases: dict[int, set[str]] = defaultdict(set)

    def inside(self, lat: float, lng: float) -> bool:
        if not in_bounds(lat, lng, self.bounds):
            return False
        return self.boundary is None or self.boundary.contains(lat, lng)

    def node(self, node: osmium.osm.Node) -> None:
        if not node.location.valid():
            return
        lat = float(node.location.lat)
        lng = float(node.location.lon)
        if not self.inside(lat, lng):
            return
        tags = tags_of(node)
        name = display_name(tags)
        if not name:
            return
        if tags.get("highway") == "motorway_junction" or \
                tags.get("junction") in {"yes", "roundabout"}:
            self.named[node.id] = name

    def way(self, way: osmium.osm.Way) -> None:
        tags = tags_of(way)
        if tags.get("highway") not in ROAD_CLASSES:
            return
        name = display_name(tags)
        if not name:
            return
        key = base_name(name)
        if len(key) < 4:
            return
        road_id = hash(key)
        self.road_keys[road_id] = key
        if ord(name[0]) > 127 or road_id not in self.road_names:
            self.road_names[road_id] = name
        self.road_aliases[road_id].update(aliases_for(tags, name))
        for node in way.nodes:
            location = node.location
            if not location.valid():
                continue
            lat = float(location.lat)
            lng = float(location.lon)
            if not self.inside(lat, lng):
                continue
            previous = self.node_road.get(node.ref)
            if previous is None:
                self.node_road[node.ref] = road_id
                continue
            if previous != road_id:
                self.intersections[node.ref].update(
                    {previous, road_id}
                )
                self.node_coords[node.ref] = (lat, lng)


class SegmentBuilder(osmium.SimpleHandler):
    def __init__(
        self,
        bounds: tuple[float, float, float, float],
        intersection_ids: set[int],
        finder: IntersectionFinder,
    ):
        super().__init__()
        self.bounds = bounds
        self.intersection_ids = intersection_ids
        self.finder = finder
        self.roads: dict[str, dict] = {}

    def way(self, way: osmium.osm.Way) -> None:
        tags = tags_of(way)
        if tags.get("highway") not in ROAD_CLASSES:
            return
        name = display_name(tags)
        if not name:
            return
        key = base_name(name)
        if len(key) < 4:
            return
        coords: list[tuple[float, float]] = []
        refs: list[int] = []
        for node in way.nodes:
            location = node.location
            if not location.valid():
                continue
            lat = float(location.lat)
            lng = float(location.lon)
            if not self.finder.inside(lat, lng):
                continue
            coords.append((lat, lng))
            refs.append(node.ref)
        if len(coords) < 2:
            return
        road = self.roads.get(key)
        if road is None:
            road_id = hash(key)
            road = {
                "name": self.finder.road_names.get(road_id, name),
                "aliases": sorted(self.finder.road_aliases.get(road_id, set())),
                "segments": [],
            }
            self.roads[key] = road
        self._split(road, key, refs, coords)

    def _split(
        self,
        road: dict,
        key: str,
        refs: list[int],
        coords: list[tuple[float, float]],
    ) -> None:
        start = 0
        anchor = refs[0] if refs[0] in self.intersection_ids else None
        for index in range(1, len(coords)):
            if refs[index] in self.intersection_ids:
                self._emit(
                    road, key,
                    refs[start:index + 1],
                    coords[start:index + 1],
                    anchor,
                    refs[index],
                )
                start = index
                anchor = refs[index]
        if start < len(coords) - 1:
            self._emit(
                road, key,
                refs[start:],
                coords[start:],
                anchor,
                None,
            )

    def _emit(
        self,
        road: dict,
        key: str,
        refs: list[int],
        coords: list[tuple[float, float]],
        first: int | None,
        last: int | None,
    ) -> None:
        length = 0.0
        for index in range(1, len(coords)):
            length += haversine_meters(
                coords[index - 1][0], coords[index - 1][1],
                coords[index][0], coords[index][1],
            )
        if length < MIN_SEGMENT_METERS:
            return
        middle = coords[len(coords) // 2]
        road["segments"].append({
            "id": segment_id(key, first, last, middle),
            "from": first,
            "to": last,
            "lat": round(middle[0], 6),
            "lng": round(middle[1], 6),
            "length": round(length, 1),
            "points": sample_points(coords),
        })


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--south", type=float, default=DEFAULT_BOUNDS[0])
    parser.add_argument("--west", type=float, default=DEFAULT_BOUNDS[1])
    parser.add_argument("--north", type=float, default=DEFAULT_BOUNDS[2])
    parser.add_argument("--east", type=float, default=DEFAULT_BOUNDS[3])
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    args = parser.parse_args()
    bounds = (args.south, args.west, args.north, args.east)
    boundary = load_hcmc_boundary(args.boundary)
    if boundary is None:
        raise SystemExit(f"cannot load HCMC boundary: {args.boundary}")

    finder = IntersectionFinder(bounds, boundary)
    print("pass 1/2: finding intersections", file=sys.stderr)
    finder.apply_file(args.pbf, locations=True)
    intersection_ids = set(finder.intersections)

    builder = SegmentBuilder(bounds, intersection_ids, finder)
    print("pass 2/2: building segments", file=sys.stderr)
    builder.apply_file(args.pbf, locations=True)

    intersections = []
    for node_id, road_ids in finder.intersections.items():
        point = finder.node_coords.get(node_id)
        if point is None:
            continue
        keys = sorted({
            finder.road_keys[road_id]
            for road_id in road_ids
            if road_id in finder.road_keys
        })
        intersections.append({
            "id": f"n{node_id}",
            "lat": round(point[0], 6),
            "lng": round(point[1], 6),
            "name": finder.named.get(node_id),
            "roads": keys,
        })
    for node_id, name in finder.named.items():
        if node_id in finder.intersections:
            continue
        point = finder.node_coords.get(node_id)
        if point is None:
            continue
        intersections.append({
            "id": f"n{node_id}",
            "lat": round(point[0], 6),
            "lng": round(point[1], 6),
            "name": name,
            "roads": [],
        })

    payload = {
        "version": 1,
        "generated": datetime.now(timezone.utc).isoformat(),
        "bounds": list(bounds),
        "intersections": intersections,
        "roads": builder.roads,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    segments = sum(
        len(road["segments"]) for road in builder.roads.values()
    )
    print(json.dumps({
        "intersections": len(intersections),
        "named_junctions": len(finder.named),
        "roads": len(builder.roads),
        "segments": segments,
        "bytes": output.stat().st_size,
    }, indent=2))


if __name__ == "__main__":
    main()
