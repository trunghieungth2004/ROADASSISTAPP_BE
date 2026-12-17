#!/usr/bin/env python3
from __future__ import annotations
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

try:
    import osmium
    _HANDLER_BASE = osmium.SimpleHandler
except ModuleNotFoundError:
    osmium = None
    _HANDLER_BASE = object

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import (
    haversine_meters,
    load_hcmc_boundary,
    normalise,
    split_components,
)
from app.validation import (
    NON_LOCATION_LABELS,
    ROAD_LIKE_KINDS,
    is_non_location_label,
)

DEFAULT_BOUNDS = (8.62, 106.32, 11.51, 107.58)
DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
MAX_COMPONENT_POINTS = 100
MAX_ENTRY_POINTS = 300
AMBIGUOUS_SPAN_METERS = 2000
GENERIC_PATTERNS = (
    r"^(duong|pho|hem|kiet|ngach|ngo) (so )?\d+[a-z]?$",
    r"^(duong|pho|hem|kiet|ngach|ngo) so \d+",
    r"^(quoc lo|tinh lo|huyen lo|dai lo|xa lo|cao toc) \d+[a-z]?$",
    r"^(cau|ham) so \d+",
)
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
        for part in re.split(r"[;]", value or "")
        if part.strip()
    ]


def classify(
    tags: dict[str, str],
    name: str | None = None,
) -> str | None:
    source_name = name or display_name(tags)
    norm_name = normalise(source_name)
    highway = tags.get("highway") or ""
    if highway == "motorway_junction":
        return "junction"
    if highway.endswith("_link"):
        if norm_name.startswith("cau "):
            return "bridge"
        if norm_name.startswith(("ham ", "duong ham ")):
            return "tunnel"
        return None
    bridge_tag = (
        tags.get("bridge") in {"yes", "viaduct", "boardwalk"}
        or tags.get("man_made") == "bridge"
    )
    tunnel_tag = tags.get("tunnel") == "yes"
    if highway in ROAD_CLASSES:
        if norm_name.startswith("cau "):
            return "bridge"
        if norm_name.startswith(("ham ", "duong ham ")):
            return "tunnel"
        return "road"
    if bridge_tag:
        return "bridge"
    if tunnel_tag:
        return "tunnel"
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


def sample_way_points(
    coords: list[tuple[float, float]],
    limit: int = 8,
) -> list[tuple[float, float]]:
    if len(coords) <= limit:
        return coords
    step = (len(coords) - 1) / (limit - 1)
    return [coords[round(index * step)] for index in range(limit)]


def generic_name(name: str) -> bool:
    value = normalise(name)
    if value in GENERIC_NAMES or value in NON_LOCATION_LABELS:
        return True
    return any(re.match(pattern, value) for pattern in GENERIC_PATTERNS)


def component_span_meters(
    components: tuple[tuple[tuple[float, float], ...], ...],
) -> float:
    span = 0.0
    for index, component in enumerate(components):
        for other in components[index + 1:]:
            distance = min(
                haversine_meters(point[0], point[1], candidate[0], candidate[1])
                for point in component
                for candidate in other
            )
            if distance > span:
                span = distance
    return span


def sample_component(
    component: tuple[tuple[float, float], ...],
    limit: int = MAX_COMPONENT_POINTS,
) -> tuple[tuple[float, float], ...]:
    if len(component) <= limit:
        return component
    if limit <= 1:
        return (component[0],)
    step = (len(component) - 1) / (limit - 1)
    return tuple(component[round(index * step)] for index in range(limit))


def sample_components(
    components: tuple[tuple[tuple[float, float], ...], ...],
) -> tuple[tuple[tuple[float, float], ...], ...]:
    total = sum(len(component) for component in components)
    if total <= MAX_ENTRY_POINTS:
        return tuple(
            sample_component(component)
            for component in components
        )
    budget = max(MAX_ENTRY_POINTS, len(components) * 2)
    sampled = []
    for component in components:
        allowance = max(
            2,
            round(budget * len(component) / total),
        )
        allowance = min(allowance, MAX_COMPONENT_POINTS)
        sampled.append(sample_component(component, allowance))
    return tuple(sampled)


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


class GazetteerBuilder(_HANDLER_BASE):
    def __init__(
        self,
        bounds: tuple[float, float, float, float],
        overrides: dict,
        boundary: object | None = None,
    ):
        super().__init__()
        self.bounds = bounds
        self.overrides = overrides
        self.boundary = boundary
        self.nodes: dict[int, tuple[float, float]] = {}
        self.way_centers: dict[int, tuple[float, float]] = {}
        self.features: dict[str, dict] = {}

    def inside(self, lat: float, lng: float) -> bool:
        if not in_bounds(lat, lng, self.bounds):
            return False
        return self.boundary is None or self.boundary.contains(lat, lng)

    def add_feature(
        self,
        tags: dict[str, str],
        lat: float,
        lng: float,
        osm_type: str,
        osm_id: int,
        points: list[tuple[float, float]] | None = None,
    ) -> None:
        name = display_name(tags)
        if not name:
            return
        kind = classify(tags, name)
        if kind is None:
            return
        if (
            kind in ROAD_LIKE_KINDS
            and is_non_location_label(name, kind)
        ):
            return
        key = normalise(name)
        if len(key) < 4 or key in EXCLUDED_NAMES:
            return
        if points is None:
            if not self.inside(lat, lng):
                return
            points = [(lat, lng)]
        else:
            points = [point for point in points if self.inside(*point)]
            if not points:
                return
            lat = sum(point[0] for point in points) / len(points)
            lng = sum(point[1] for point in points) / len(points)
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
                "manual": False,
            }
            self.features[key] = record
        elif KIND_PRIORITY[kind] > record["priority"]:
            record["kind"] = kind
            record["priority"] = KIND_PRIORITY[kind]
            if any(ord(char) > 127 for char in name):
                record["name"] = name
        record["kinds"][kind] = record["kinds"].get(kind, 0) + 1
        record["aliases"].update(aliases)
        record["coords"].extend(points)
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
        inside = [point for point in coords if self.inside(*point)]
        if not inside:
            return
        self.add_feature(
            tags_of(way),
            lat,
            lng,
            "way",
            way.id,
            sample_way_points(inside),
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
        coords = [point for point in coords if self.inside(*point)]
        if not coords:
            return
        lat = sum(item[0] for item in coords) / len(coords)
        lng = sum(item[1] for item in coords) / len(coords)
        self.add_feature(tags, lat, lng, "relation", relation.id, coords)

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
                "kinds": {kind: 1},
                "kind": kind,
                "priority": KIND_PRIORITY.get(kind, 40),
                "osmIds": [str(item.get("osmId", "manual"))],
                "manual": True,
            }
            record["aliases"].add(key)
            self.features[key] = record
        entries = []
        alias_overrides = self.overrides.get("aliases", {})
        for item in self.features.values():
            if not item["coords"]:
                continue
            raw_components = split_components(item["coords"])
            if not raw_components:
                continue
            components = sample_components(raw_components)
            points = tuple(
                point
                for component in components
                for point in component
            )
            largest = max(components, key=len)
            lat = sum(point[0] for point in largest) / len(largest)
            lng = sum(point[1] for point in largest) / len(largest)
            aliases = set(item["aliases"])
            aliases.update(normalise(alias) for alias in alias_overrides.get(item["name"], []))
            aliases.update(normalise(alias) for alias in alias_overrides.get(normalise(item["name"]), []))
            aliases = {alias for alias in aliases if len(alias) >= 4}
            if not aliases:
                continue
            kind = item["kind"]
            kinds = item.get("kinds", {})
            key = normalise(item["name"])
            if kinds.get("road", 0) and not key.startswith(("cau ", "ham ")):
                kind = "road"
            priority = KIND_PRIORITY.get(kind, item["priority"])
            generic = generic_name(item["name"])
            span = component_span_meters(raw_components)
            ambiguous = generic or (
                len(raw_components) > 1
                and span > AMBIGUOUS_SPAN_METERS
            )
            in_hcmc = all(
                self.inside(point[0], point[1])
                for component in components
                for point in component
            )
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
                    "ambiguous": bool(ambiguous and not item.get("manual")),
                    "generic": generic,
                    "inHcmc": in_hcmc,
                    "manual": bool(item.get("manual")),
                    "componentCount": len(components),
                    "componentSpanMeters": round(span, 1) if span else 0.0,
                }
            )
        entries.sort(key=lambda entry: (entry["priority"] * -1, entry["name"]))
        return entries


def main() -> None:
    if osmium is None:
        raise SystemExit("pyosmium is required: pip install osmium")
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--overrides", default=str(ROOT / "data" / "gazetteer_overrides.json"))
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    parser.add_argument("--south", type=float, default=DEFAULT_BOUNDS[0])
    parser.add_argument("--west", type=float, default=DEFAULT_BOUNDS[1])
    parser.add_argument("--north", type=float, default=DEFAULT_BOUNDS[2])
    parser.add_argument("--east", type=float, default=DEFAULT_BOUNDS[3])
    args = parser.parse_args()
    boundary = load_hcmc_boundary(args.boundary)
    if boundary is None:
        raise SystemExit(f"cannot load HCMC boundary: {args.boundary}")
    overrides_path = Path(args.overrides)
    overrides = json.loads(overrides_path.read_text()) if overrides_path.exists() else {}
    bounds = (args.south, args.west, args.north, args.east)
    builder = GazetteerBuilder(bounds, overrides, boundary)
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
    print(json.dumps({
        "entries": len(entries),
        "kinds": dict(sorted(kinds.items())),
        "ambiguous": sum(1 for entry in entries if entry["ambiguous"]),
        "generic": sum(1 for entry in entries if entry["generic"]),
        "outside": sum(1 for entry in entries if not entry["inHcmc"]),
        "multiComponent": sum(
            1 for entry in entries if len(entry["components"]) > 1
        ),
    }, indent=2))


if __name__ == "__main__":
    main()
