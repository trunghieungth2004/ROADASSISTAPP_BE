#!/usr/bin/env python3
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import osmium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import haversine_meters, normalise, split_components

DEFAULT_BOUNDS = (10.3, 106.3, 11.2, 107.2)
ROAD_CLASSES = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "road",
    "track",
}
PLACE_CLASSES = {
    "suburb",
    "quarter",
    "neighbourhood",
    "village",
    "hamlet",
}
LANDMARK_AMENITIES = {
    "bus_station",
    "college",
    "fuel",
    "hospital",
    "marketplace",
    "police",
    "school",
    "townhall",
    "university",
}
LANDMARK_TOURISM = {
    "attraction",
    "museum",
    "viewpoint",
    "zoo",
    "theme_park",
    "gallery",
}
EXCLUDED_NAMES = {
    "ho chi minh",
    "sai gon",
    "thanh pho ho chi minh",
    "tp hcm",
    "tphcm",
}
GENERIC_NAMES = {
    "cau",
    "duong",
    "hem",
    "kiet",
    "nga ba",
    "nga tu",
    "nut giao",
    "pho",
    "quoc lo",
    "xa lo",
    "cao toc",
}
STRIP_PREFIXES = (
    "duong",
    "pho",
    "hem",
    "kiet",
    "nga ba",
    "nga tu",
    "nut giao",
    "quoc lo",
    "xa lo",
    "cao toc",
    "tinh lo",
    "huyen lo",
    "dai lo",
)
KIND_PRIORITY = {
    "bridge": 100,
    "tunnel": 90,
    "junction": 80,
    "road": 70,
    "city": 65,
    "district": 64,
    "ward": 60,
    "landmark": 50,
    "place": 40,
}


def in_bounds(lat: float, lng: float, bounds: tuple[float, float, float, float]) -> bool:
    south, west, north, east = bounds
    return south <= lat <= north and west <= lng <= east


def tags_of(item: object) -> dict[str, str]:
    return {tag.k: tag.v for tag in item.tags}


def split_values(value: str) -> list[str]:
    return [
        part.strip()
        for chunk in re.split(r"[;]", value or "")
        for part in re.split(r"\s*/\s*", chunk)
        if part.strip()
    ]


def classify(tags: dict[str, str]) -> str | None:
    if tags.get("bridge") in {"yes", "viaduct", "boardwalk"} or tags.get("man_made") == "bridge":
        return "bridge"
    if tags.get("tunnel") == "yes":
        return "tunnel"
    if tags.get("highway") == "motorway_junction":
        return "junction"
    if tags.get("highway") in ROAD_CLASSES:
        return "road"
    if tags.get("boundary") == "administrative":
        admin_level = str(tags.get("admin_level", ""))
        if admin_level in {"9", "10"}:
            return "ward"
    if tags.get("place") in PLACE_CLASSES:
        return "ward"
    if tags.get("tourism") in LANDMARK_TOURISM or tags.get("historic"):
        return "landmark"
    if tags.get("amenity") in LANDMARK_AMENITIES:
        return "landmark"
    if tags.get("railway") in {"station", "halt"} or tags.get("public_transport") == "station":
        return "landmark"
    if tags.get("shop") == "mall" or tags.get("aeroway") == "aerodrome":
        return "landmark"
    if tags.get("leisure") in {"park", "stadium"}:
        return "landmark"
    return None


def display_name(tags: dict[str, str]) -> str:
    for key in ("name", "name:vi", "official_name", "ref"):
        value = (tags.get(key) or "").strip()
        if value:
            return value
    return ""


def sample_points(
    coords: list[tuple[float, float]],
    limit: int = 100,
) -> list[list[float]]:
    unique = sorted(
        {
            (round(lat, 6), round(lng, 6))
            for lat, lng in coords
        }
    )
    if len(unique) > limit:
        step = (len(unique) - 1) / (limit - 1)
        unique = [unique[round(index * step)] for index in range(limit)]
    return [[lat, lng] for lat, lng in unique]


def sample_way_points(
    coords: list[tuple[float, float]],
    limit: int = 8,
) -> list[tuple[float, float]]:
    if len(coords) <= limit:
        return coords
    step = (len(coords) - 1) / (limit - 1)
    return [coords[round(index * step)] for index in range(limit)]


def way_span_meters(coords: list[tuple[float, float]]) -> float:
    lats = [point[0] for point in coords]
    lngs = [point[1] for point in coords]
    return haversine_meters(
        min(lats), min(lngs), max(lats), max(lngs),
    )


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
    aliases = {normalise(value) for value in values if value}
    base = normalise(name)
    junction = any(
        base.startswith(f"{prefix} ")
        for prefix in ("nga ba", "nga tu", "nut giao", "giao lo")
    )
    if not junction:
        for prefix in STRIP_PREFIXES:
            if base.startswith(f"{prefix} "):
                stripped = base[len(prefix) + 1:]
                if stripped not in EXCLUDED_NAMES:
                    aliases.add(stripped)
    return {
        alias for alias in aliases
        if len(alias) >= 4 and (" " in alias or len(alias) >= 6)
    }


class GazetteerBuilder(osmium.SimpleHandler):
    def __init__(self, bounds: tuple[float, float, float, float], overrides: dict):
        super().__init__()
        self.bounds = bounds
        self.overrides = overrides
        self.nodes: dict[int, tuple[float, float]] = {}
        self.way_centers: dict[int, tuple[float, float]] = {}
        self.features: dict[str, dict] = {}

    def add_feature(
        self,
        tags: dict[str, str],
        lat: float,
        lng: float,
        osm_type: str,
        osm_id: int,
        points: list[tuple[float, float]] | None = None,
    ) -> None:
        if not in_bounds(lat, lng, self.bounds):
            return
        kind = classify(tags)
        if kind is None:
            return
        name = display_name(tags)
        if not name:
            return
        key = normalise(name)
        if len(key) < 4 or key in GENERIC_NAMES or key in EXCLUDED_NAMES:
            return
        aliases = aliases_for(tags, name)
        record = self.features.get(key)
        if record is None:
            record = {
                "name": name,
                "aliases": set(),
                "coords": [],
                "kinds": {},
                "kind": kind,
                "priority": KIND_PRIORITY[kind],
                "osmIds": [],
            }
            self.features[key] = record
        elif KIND_PRIORITY[kind] > record["priority"]:
            record["kind"] = kind
            record["priority"] = KIND_PRIORITY[kind]
            if any(ord(char) > 127 for char in name):
                record["name"] = name
        record["kinds"][kind] = record["kinds"].get(kind, 0) + 1
        record["aliases"].update(aliases)
        record["coords"].extend(points or [(lat, lng)])
        record["osmIds"].append(f"{osm_type}/{osm_id}")

    def node(self, node: osmium.osm.Node) -> None:
        if not node.location.valid():
            return
        lat = float(node.location.lat)
        lng = float(node.location.lon)
        if not in_bounds(lat, lng, self.bounds):
            return
        self.nodes[node.id] = (lat, lng)
        self.add_feature(tags_of(node), lat, lng, "node", node.id)

    def way(self, way: osmium.osm.Way) -> None:
        coords = [self.nodes[ref.ref] for ref in way.nodes if ref.ref in self.nodes]
        if not coords:
            return
        lat = sum(item[0] for item in coords) / len(coords)
        lng = sum(item[1] for item in coords) / len(coords)
        self.way_centers[way.id] = (lat, lng)
        points = (
            sample_way_points(coords)
            if way_span_meters(coords) > 500
            else None
        )
        self.add_feature(
            tags_of(way),
            lat,
            lng,
            "way",
            way.id,
            points,
        )

    def relation(self, relation: osmium.osm.Relation) -> None:
        tags = tags_of(relation)
        if tags.get("boundary") != "administrative" and tags.get("place") not in PLACE_CLASSES:
            return
        coords = []
        for member in relation.members:
            if member.type == "n" and member.ref in self.nodes:
                coords.append(self.nodes[member.ref])
            elif member.type == "w" and member.ref in self.way_centers:
                coords.append(self.way_centers[member.ref])
        if not coords:
            return
        lat = sum(item[0] for item in coords) / len(coords)
        lng = sum(item[1] for item in coords) / len(coords)
        self.add_feature(tags, lat, lng, "relation", relation.id)

    def build(self) -> list[dict]:
        manual_entries = self.overrides.get("entries", [])
        for item in manual_entries:
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            key = normalise(name)
            if key in self.features and not item.get("override"):
                continue
            kind = str(item.get("kind", "landmark"))
            record = {
                "name": name,
                "aliases": {normalise(alias) for alias in item.get("aliases", []) if alias},
                "coords": [(float(item["lat"]), float(item["lng"]))],
                "kind": kind,
                "priority": KIND_PRIORITY.get(kind, 40),
                "osmIds": [str(item.get("osmId", "manual"))],
            }
            record["aliases"].add(key)
            self.features[key] = record
        entries = []
        alias_overrides = self.overrides.get("aliases", {})
        for item in self.features.values():
            lat = sum(coord[0] for coord in item["coords"]) / len(item["coords"])
            lng = sum(coord[1] for coord in item["coords"]) / len(item["coords"])
            aliases = set(item["aliases"])
            aliases.update(normalise(alias) for alias in alias_overrides.get(item["name"], []))
            aliases.update(normalise(alias) for alias in alias_overrides.get(normalise(item["name"]), []))
            aliases = {alias for alias in aliases if len(alias) >= 4}
            kind = item["kind"]
            kinds = item.get("kinds", {})
            key = normalise(item["name"])
            if kinds.get("road", 0) and not key.startswith(("cau ", "ham ")):
                kind = "road"
            priority = KIND_PRIORITY.get(kind, item["priority"])
            points = [
                (float(point[0]), float(point[1]))
                for point in sample_points(item["coords"])
            ]
            components = split_components(points)
            if components:
                largest = components[0]
                lat = sum(point[0] for point in largest) / len(largest)
                lng = sum(point[1] for point in largest) / len(largest)
            entries.append(
                {
                    "name": item["name"],
                    "aliases": sorted(aliases),
                    "lat": round(lat, 7),
                    "lng": round(lng, 7),
                    "kind": kind,
                    "priority": priority,
                    "osmIds": item["osmIds"][:8],
                    "points": [
                        [point[0], point[1]] for point in points
                    ],
                    "components": [
                        [[point[0], point[1]] for point in component]
                        for component in components
                    ],
                }
            )
        entries.sort(key=lambda entry: (entry["priority"] * -1, entry["name"]))
        return entries


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--overrides", default=str(ROOT / "data" / "gazetteer_overrides.json"))
    parser.add_argument("--south", type=float, default=DEFAULT_BOUNDS[0])
    parser.add_argument("--west", type=float, default=DEFAULT_BOUNDS[1])
    parser.add_argument("--north", type=float, default=DEFAULT_BOUNDS[2])
    parser.add_argument("--east", type=float, default=DEFAULT_BOUNDS[3])
    args = parser.parse_args()
    overrides_path = Path(args.overrides)
    overrides = json.loads(overrides_path.read_text()) if overrides_path.exists() else {}
    bounds = (args.south, args.west, args.north, args.east)
    builder = GazetteerBuilder(bounds, overrides)
    builder.apply_file(args.pbf, locations=True)
    entries = builder.build()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(entries, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    kinds = defaultdict(int)
    for entry in entries:
        kinds[entry["kind"]] += 1
    print(json.dumps({"entries": len(entries), "kinds": dict(sorted(kinds.items()))}, indent=2))


if __name__ == "__main__":
    main()
