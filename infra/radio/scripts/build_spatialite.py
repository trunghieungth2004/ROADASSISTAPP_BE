#!/usr/bin/env python3
from __future__ import annotations
import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import osmium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import haversine_meters, load_hcmc_boundary, normalise
from app.geodb import (
    KIND_PRIORITY,
    component_entity_id,
    create_schema,
    create_spatial_index,
    create_spatial_indexes,
    finalize_database,
    geometry_bbox,
    insert_anchor,
    insert_intersection,
    insert_road,
    point_in_geometry,
    polygon_geometry_wkt,
    stable_entity_id,
    connect as connect_db,
)
from app.geocode import base_name
from app.validation import (
    NON_LOCATION_LABELS,
    ROAD_LIKE_KINDS,
    is_non_location_label,
)
from app.searchtext import search_variants

DEFAULT_BOUNDS = (8.62, 106.32, 11.51, 107.58)
DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
DEFAULT_ADMIN = ROOT / "data" / "hcmc_admin_areas.json"
DEFAULT_OVERRIDES = ROOT / "data" / "gazetteer_overrides.json"
AMBIGUOUS_SPAN_METERS = 2000.0
MAX_STORED_OSM_IDS = 8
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
    "clinic",
    "college",
    "community_centre",
    "courthouse",
    "doctors",
    "ferry_terminal",
    "fuel",
    "hospital",
    "library",
    "marketplace",
    "pharmacy",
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
NON_TRAFFIC_HIGHWAY_CLASSES = {
    "footway",
    "pedestrian",
    "path",
    "cycleway",
    "steps",
    "bridleway",
    "corridor",
    "platform",
    "via_ferrata",
}
NO_ACCESS_VALUES = {"no", "private", "agricultural", "forestry"}
POI_HIGHWAY_VALUES = {"services", "rest_area"}
POI_RAILWAY_VALUES = {"station", "halt"}
POI_LEISURE_VALUES = {"park", "stadium"}
CROSSING_CELL = 0.0002
CROSSING_MERGE_METERS = 15.0


def traffic_eligible(tags: dict[str, str]) -> bool:
    highway = str(tags.get("highway") or "").strip().lower()
    if highway in NON_TRAFFIC_HIGHWAY_CLASSES:
        return False
    for key in ("motor_vehicle", "motorcar", "vehicle", "access"):
        value = str(tags.get(key) or "").strip().lower()
        if value in NO_ACCESS_VALUES:
            return False
    route = str(tags.get("route") or "").strip().lower()
    if route in {"foot", "hiking", "bicycle"} and highway not in ROAD_CLASSES:
        return False
    return True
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


def tags_of(item: object) -> dict[str, str]:
    return {tag.k: tag.v for tag in item.tags}


def split_values(value: str) -> list[str]:
    return [
        part.strip()
        for part in re.split(r"[;]", value or "")
        if part.strip()
    ]


def poi_class(tags: dict[str, str], kind: str | None = None) -> str:
    amenity = str(tags.get("amenity") or "").strip().lower()
    if amenity == "marketplace":
        return "market"
    if amenity in {"hospital", "clinic", "doctors"}:
        return "hospital"
    if amenity in {"school", "college", "university"}:
        return "education"
    if amenity == "bus_station":
        return "bus_station"
    if amenity == "fuel":
        return "fuel"
    if amenity == "police":
        return "police"
    if amenity == "townhall":
        return "townhall"
    if str(tags.get("shop") or "").strip().lower() == "mall":
        return "mall"
    if str(tags.get("leisure") or "").strip().lower() in POI_LEISURE_VALUES:
        return str(tags.get("leisure")).strip().lower()
    railway = str(tags.get("railway") or "").strip().lower()
    if railway in POI_RAILWAY_VALUES or str(tags.get("public_transport") or "").strip().lower() == "station":
        return "station"
    if str(tags.get("aeroway") or "").strip().lower() == "aerodrome":
        return "aerodrome"
    highway = str(tags.get("highway") or "").strip().lower()
    if highway in POI_HIGHWAY_VALUES:
        return highway
    if str(tags.get("barrier") or "").strip().lower() == "toll_booth" or amenity == "toll_booth":
        return "toll"
    if str(tags.get("landuse") or "").strip().lower() == "industrial":
        return "industrial"
    if str(tags.get("tourism") or "").strip():
        return "tourism"
    if str(tags.get("historic") or "").strip():
        return "historic"
    return kind or "landmark"


def road_attributes(tags: dict[str, str]) -> dict[str, object]:
    layer_value = str(tags.get("layer") or "").strip()
    try:
        layer = int(float(layer_value)) if layer_value else 0
    except ValueError:
        layer = 0
    bridge = (
        str(tags.get("bridge") or "").strip().lower() not in {"", "no", "false", "0"}
        or str(tags.get("man_made") or "").strip().lower() == "bridge"
    )
    tunnel = (
        str(tags.get("tunnel") or "").strip().lower() not in {"", "no", "false", "0"}
    )
    oneway = str(tags.get("oneway") or "").strip().lower() in {
        "yes",
        "true",
        "1",
        "-1",
        "reversible",
        "alternating",
    }
    return {
        "bridge": bool(bridge),
        "tunnel": bool(tunnel),
        "layer": layer,
        "oneway": bool(oneway),
    }


def classify(tags: dict[str, str], name: str | None = None) -> str | None:
    source_name = name or display_name(tags)
    norm_name = normalise(source_name)
    highway = tags.get("highway") or ""
    if not traffic_eligible(tags):
        return None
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
    if highway:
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
    if tags.get("leisure") in POI_LEISURE_VALUES:
        return "landmark"
    if tags.get("highway") in POI_HIGHWAY_VALUES:
        return "landmark"
    if tags.get("barrier") == "toll_booth" or tags.get("amenity") == "toll_booth":
        return "landmark"
    if tags.get("landuse") == "industrial":
        return "landmark"
    return None


def display_name(tags: dict[str, str]) -> str:
    for key in ("name", "name:vi", "official_name", "ref"):
        value = (tags.get(key) or "").strip()
        if value:
            return value
    return ""


def generic_name(name: str) -> bool:
    value = normalise(name)
    if value in GENERIC_NAMES or value in NON_LOCATION_LABELS:
        return True
    return any(re.match(pattern, value) for pattern in GENERIC_PATTERNS)


def aliases_for(
    tags: dict[str, str],
    name: str,
    excluded_names: set[str] | None = None,
) -> set[str]:
    excluded = excluded_names or set()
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
                if stripped not in excluded:
                    aliases.add(stripped)
    expanded = set()
    for alias in aliases:
        for variant in search_variants(alias):
            if len(variant) >= 4 and (" " in variant or len(variant) >= 6):
                expanded.add(variant)
    return expanded


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sample_points(points, limit: int = 24):
    if len(points) <= limit:
        return list(points)
    if limit <= 1:
        return [points[0]]
    step = (len(points) - 1) / (limit - 1)
    return [points[round(index * step)] for index in range(limit)]


def component_span_estimate(components) -> float:
    if len(components) < 2:
        return 0.0
    samples = [sample_points(component, 20) for component in components]
    span = 0.0
    for index, component in enumerate(samples):
        for other in samples[index + 1:]:
            distance = min(
                haversine_meters(point[0], point[1], candidate[0], candidate[1])
                for point in component
                for candidate in other
            )
            if distance > span:
                span = distance
    return span


def line_length_meters(points) -> float:
    total = 0.0
    for index in range(1, len(points)):
        total += haversine_meters(
            points[index - 1][0],
            points[index - 1][1],
            points[index][0],
            points[index][1],
        )
    return total


class AdminLocator:
    def __init__(self, admin_data: dict, boundary):
        self.boundary = boundary
        self.areas = []
        for area in admin_data.get("areas") or []:
            geometry = area.get("geometry") or {}
            bbox = geometry_bbox(geometry)
            if bbox is None:
                continue
            self.areas.append({
                "code": str(area["code"]),
                "level": int(area["level"]),
                "name": str(area["name"]),
                "aliases": list(area.get("aliases") or []),
                "current": bool(area.get("current")),
                "historical": bool(area.get("historical")),
                "geometry": geometry,
                "bbox": bbox,
            })
        self.current_wards = [
            area for area in self.areas
            if area["level"] == 2 and area["current"]
        ]
        self.current_merged = [
            area for area in self.areas
            if area["level"] == 1 and area["current"]
        ]
        self.historical = [
            area for area in self.areas
            if area["historical"]
        ]
        self.merged_code = (
            self.current_merged[0]["code"] if self.current_merged else "VNM.032"
        )
        self.excluded_names: set[str] = set()
        for area in self.areas:
            for value in [area["name"], area.get("aliases") or []]:
                for item in ([value] if isinstance(value, str) else value):
                    key = normalise(str(item))
                    if key:
                        self.excluded_names.add(key)

    def _find(self, lat: float, lng: float, areas):
        for area in areas:
            min_lat, min_lng, max_lat, max_lng = area["bbox"]
            if not (
                min_lat <= lat <= max_lat and min_lng <= lng <= max_lng
            ):
                continue
            if point_in_geometry(lat, lng, area["geometry"]):
                return area
        return None

    def current_code(self, lat: float, lng: float) -> str | None:
        ward = self._find(lat, lng, self.current_wards)
        if ward is not None:
            return ward["code"]
        merged = self._find(lat, lng, self.current_merged)
        return merged["code"] if merged is not None else None

    def historical_code(self, lat: float, lng: float) -> str:
        area = self._find(lat, lng, self.historical)
        if area is not None:
            return area["code"]
        return self.merged_code

    def historical_code_or_none(self, lat: float, lng: float) -> str | None:
        area = self._find(lat, lng, self.historical)
        return area["code"] if area is not None else None


class Piece:
    __slots__ = (
        "refs",
        "coords",
        "name",
        "kind",
        "aliases",
        "osm_type",
        "osm_id",
        "highway_class",
        "bridge",
        "tunnel",
        "layer",
        "oneway",
    )

    def __init__(
        self,
        refs,
        coords,
        name,
        kind,
        aliases,
        osm_type,
        osm_id,
        highway_class=None,
        bridge=False,
        tunnel=False,
        layer=0,
        oneway=False,
    ):
        self.refs = refs
        self.coords = coords
        self.name = name
        self.kind = kind
        self.aliases = aliases
        self.osm_type = osm_type
        self.osm_id = osm_id
        self.highway_class = highway_class
        self.bridge = bool(bridge)
        self.tunnel = bool(tunnel)
        self.layer = int(layer or 0)
        self.oneway = bool(oneway)


def chain_pieces(pieces: list[Piece]) -> list[list[tuple[float, float]]]:
    if not pieces:
        return []
    results = []
    point_pieces = []
    line_pieces = []
    for index, piece in enumerate(pieces):
        if len(piece.coords) == 1 or len(piece.refs) < 2:
            point_pieces.append(piece)
        else:
            line_pieces.append(piece)
    for piece in point_pieces:
        results.append([piece.coords[0]])
    if not line_pieces:
        return results
    unused = set(range(len(line_pieces)))
    endpoint_map = defaultdict(list)
    for index, piece in enumerate(line_pieces):
        start = piece.refs[0]
        end = piece.refs[-1]
        endpoint_map[start].append(index)
        if end != start:
            endpoint_map[end].append(index)
    while unused:
        first_index = min(unused)
        unused.remove(first_index)
        first = line_pieces[first_index]
        refs = list(first.refs)
        coords = list(first.coords)
        while refs:
            end_ref = refs[-1]
            found = None
            for candidate_index in endpoint_map.get(end_ref, ()):
                if candidate_index not in unused:
                    continue
                candidate = line_pieces[candidate_index]
                if candidate.refs[0] == end_ref:
                    found = (
                        candidate_index,
                        candidate.refs[1:],
                        candidate.coords[1:],
                    )
                    break
                if candidate.refs[-1] == end_ref:
                    found = (
                        candidate_index,
                        list(reversed(candidate.refs))[1:],
                        list(reversed(candidate.coords))[1:],
                    )
                    break
            if found is None:
                break
            candidate_index, extension_refs, extension_coords = found
            unused.remove(candidate_index)
            refs.extend(extension_refs)
            coords.extend(extension_coords)
        while refs:
            start_ref = refs[0]
            found = None
            for candidate_index in endpoint_map.get(start_ref, ()):
                if candidate_index not in unused:
                    continue
                candidate = line_pieces[candidate_index]
                if candidate.refs[-1] == start_ref:
                    found = (
                        candidate_index,
                        candidate.refs[:-1],
                        candidate.coords[:-1],
                    )
                    break
                if candidate.refs[0] == start_ref:
                    reverse_refs = list(reversed(candidate.refs))[:-1]
                    reverse_coords = list(reversed(candidate.coords))[:-1]
                    found = (
                        candidate_index,
                        reverse_refs,
                        reverse_coords,
                    )
                    break
            if found is None:
                break
            candidate_index, extension_refs, extension_coords = found
            unused.remove(candidate_index)
            refs = extension_refs + refs
            coords = extension_coords + coords
        cleaned = []
        for point in coords:
            if not cleaned or cleaned[-1] != point:
                cleaned.append(point)
        if cleaned:
            results.append(cleaned)
    return results


class SpatialGazetteerBuilder(osmium.SimpleHandler):
    def __init__(
        self,
        boundary,
        admin_data: dict,
        overrides: dict,
        bounds: tuple[float, float, float, float] = DEFAULT_BOUNDS,
    ):
        super().__init__()
        self.boundary = boundary
        self.bounds = bounds
        self.overrides = overrides
        self.locator = AdminLocator(admin_data, boundary)
        self.alias_overrides = {}
        for key, values in (overrides.get("aliases") or {}).items():
            self.alias_overrides[normalise(key)] = {
                normalise(value) for value in values if value
            }
        self.road_groups: dict[tuple[str, str], list[Piece]] = defaultdict(list)
        self.anchor_records: list[dict] = []
        self.named_junctions: dict[int, dict] = {}
        self.intersection_id_by_node: dict[int, int] = {}
        self.node_first_road: dict[int, str] = {}
        self.intersection_node_keys: dict[int, set[str]] = defaultdict(set)
        self.intersection_coords: dict[int, tuple[float, float]] = {}
        self.road_key_names: dict[str, set[str]] = defaultdict(set)
        self.counter = Counter()
        self._segment_grid: dict[tuple[int, int], list[dict]] = defaultdict(list)
        self._crossing_clusters: list[dict] = []
        self._cluster_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.derived_intersections: list[dict] = []

    def inside(self, lat: float, lng: float) -> bool:
        south, west, north, east = self.bounds
        if not (south <= lat <= north and west <= lng <= east):
            return False
        return self.boundary.contains(lat, lng)

    def _aliases(self, tags: dict[str, str], name: str) -> set[str]:
        values = aliases_for(tags, name, self.locator.excluded_names)
        values.add(normalise(name))
        values.update(self.alias_overrides.get(normalise(name), set()))
        return {value for value in values if len(value) >= 4}

    def _way_runs(self, way):
        refs = []
        coords = []
        runs = []
        for node in way.nodes:
            location = node.location
            if not location.valid():
                if len(refs) >= 2:
                    runs.append((list(refs), list(coords)))
                refs = []
                coords = []
                continue
            lat = float(location.lat)
            lng = float(location.lon)
            if not self.inside(lat, lng):
                if len(refs) >= 2:
                    runs.append((list(refs), list(coords)))
                refs = []
                coords = []
                continue
            refs.append(int(node.ref))
            coords.append((lat, lng))
        if len(refs) >= 2:
            runs.append((list(refs), list(coords)))
        return runs

    def _record_intersections(self, base_key: str, refs, coords) -> None:
        for index, ref in enumerate(refs):
            first = self.node_first_road.get(ref)
            if first is None:
                self.node_first_road[ref] = base_key
                continue
            if first == base_key:
                continue
            keys = self.intersection_node_keys[ref]
            keys.add(first)
            keys.add(base_key)
            if ref not in self.intersection_coords:
                self.intersection_coords[ref] = coords[index]

    def _cell(self, lat: float, lng: float) -> tuple[int, int]:
        return (
            int(math.floor(lat / CROSSING_CELL)),
            int(math.floor(lng / CROSSING_CELL)),
        )

    def _segment_intersection(self, first, second):
        lat1, lng1 = first[0]
        lat2, lng2 = first[1]
        lat3, lng3 = second[0]
        lat4, lng4 = second[1]
        mean_lat = math.radians((lat1 + lat2 + lat3 + lat4) / 4.0)
        scale_x = math.cos(mean_lat)
        ax, ay = lng1 * scale_x, lat1
        bx, by = lng2 * scale_x, lat2
        cx, cy = lng3 * scale_x, lat3
        dx, dy = lng4 * scale_x, lat4
        denom = (ax - bx) * (cy - dy) - (ay - by) * (cx - dx)
        if abs(denom) < 1e-14:
            return None
        t = ((ax - cx) * (cy - dy) - (ay - cy) * (cx - dx)) / denom
        u = -((ax - bx) * (ay - cy) - (ay - by) * (ax - cx)) / denom
        if t < -1e-6 or t > 1.0 + 1e-6 or u < -1e-6 or u > 1.0 + 1e-6:
            return None
        lat = lat1 + t * (lat2 - lat1)
        lng = lng1 + t * (lng2 - lng1)
        return (lat, lng)

    def _add_crossing_point(self, lat: float, lng: float, base_key: str, other_base_key: str) -> None:
        cell = self._cell(lat, lng)
        candidate_ids = []
        for delta_lat in (-1, 0, 1):
            for delta_lng in (-1, 0, 1):
                candidate_ids.extend(
                    self._cluster_grid.get((cell[0] + delta_lat, cell[1] + delta_lng), ())
                )
        for cluster_id in candidate_ids:
            cluster = self._crossing_clusters[cluster_id]
            if haversine_meters(lat, lng, cluster["lat"], cluster["lng"]) <= CROSSING_MERGE_METERS:
                cluster["base_keys"].add(base_key)
                cluster["base_keys"].add(other_base_key)
                return
        cluster_id = len(self._crossing_clusters)
        self._crossing_clusters.append({
            "lat": lat,
            "lng": lng,
            "base_keys": {base_key, other_base_key},
        })
        self._cluster_grid[cell].append(cluster_id)

    def _record_crossing_segment(self, base_key: str, group_key, refs, coords, attrs: dict) -> None:
        if attrs.get("bridge") or attrs.get("tunnel") or int(attrs.get("layer") or 0) != 0:
            return
        for index in range(len(coords) - 1):
            first = coords[index]
            second = coords[index + 1]
            refs_pair = (int(refs[index]), int(refs[index + 1]))
            if first == second:
                continue
            lat_min = min(first[0], second[0])
            lat_max = max(first[0], second[0])
            lng_min = min(first[1], second[1])
            lng_max = max(first[1], second[1])
            cell_lat_min = int(math.floor(lat_min / CROSSING_CELL))
            cell_lat_max = int(math.floor(lat_max / CROSSING_CELL))
            cell_lng_min = int(math.floor(lng_min / CROSSING_CELL))
            cell_lng_max = int(math.floor(lng_max / CROSSING_CELL))
            cells = [
                (cell_lat, cell_lng)
                for cell_lat in range(cell_lat_min, cell_lat_max + 1)
                for cell_lng in range(cell_lng_min, cell_lng_max + 1)
            ]
            segment = {
                "first": first,
                "second": second,
                "refs": set(refs_pair),
                "base_key": base_key,
                "group_key": group_key,
            }
            seen_segments = set()
            for cell in cells:
                for other in self._segment_grid.get(cell, ()):
                    other_id = id(other)
                    if other_id in seen_segments:
                        continue
                    seen_segments.add(other_id)
                    if other["base_key"] == base_key:
                        continue
                    if other["group_key"] == group_key:
                        continue
                    if other["refs"] & segment["refs"]:
                        continue
                    point = self._segment_intersection(
                        (first, second),
                        (other["first"], other["second"]),
                    )
                    if point is None:
                        continue
                    self._add_crossing_point(
                        point[0],
                        point[1],
                        base_key,
                        other["base_key"],
                    )
            for cell in cells:
                self._segment_grid[cell].append(segment)

    def _add_road_way(self, way, tags, name, kind) -> None:
        key = base_name(name)
        if len(key) < 4 or key in self.locator.excluded_names:
            return
        if ord(name[0]) <= 127:
            name = name.strip()
        aliases = self._aliases(tags, name)
        runs = self._way_runs(way)
        if not runs:
            return
        attrs = road_attributes(tags)
        for run_index, (refs, coords) in enumerate(runs):
            middle = coords[len(coords) // 2]
            hist_code = self.locator.historical_code(middle[0], middle[1])
            group_key = (key, hist_code)
            piece = Piece(
                refs=refs,
                coords=coords,
                name=name,
                kind=kind,
                aliases=aliases,
                osm_type="way",
                osm_id=f"{way.id}:{run_index}" if len(runs) > 1 else str(way.id),
                highway_class=str(tags.get("highway") or tags.get("route") or ""),
                bridge=attrs["bridge"],
                tunnel=attrs["tunnel"],
                layer=attrs["layer"],
                oneway=attrs["oneway"],
            )
            self.road_groups[group_key].append(piece)
            self.road_key_names[key].add(name)
            self._record_intersections(key, refs, coords)
            self._record_crossing_segment(key, group_key, refs, coords, attrs)
        self.counter["roadWays"] += 1

    def _add_anchor_way(self, way, tags, name, kind) -> None:
        if tags.get("boundary") == "administrative":
            return
        if kind in ROAD_LIKE_KINDS:
            return
        refs = []
        coords = []
        for node in way.nodes:
            location = node.location
            if not location.valid():
                continue
            lat = float(location.lat)
            lng = float(location.lon)
            if not self.inside(lat, lng):
                continue
            coords.append((lat, lng))
        if not coords:
            return
        lat = sum(point[0] for point in coords) / len(coords)
        lng = sum(point[1] for point in coords) / len(coords)
        if not self.inside(lat, lng):
            lat, lng = coords[0]
        generic = generic_name(name)
        self.anchor_records.append({
            "osm_type": "way",
            "osm_id": str(way.id),
            "name": name,
            "kind": kind,
            "priority": KIND_PRIORITY.get(kind, 50),
            "lat": lat,
            "lng": lng,
            "aliases": self._aliases(tags, name),
            "poi_class": poi_class(tags, kind),
            "generic": generic,
            "manual": False,
            "in_hcmc": True,
        })
        self.counter["anchorWays"] += 1

    def way(self, way) -> None:
        if not way.tags:
            return
        tags = tags_of(way)
        name = display_name(tags)
        if not name:
            return
        kind = classify(tags, name)
        if kind is None:
            return
        if kind in ROAD_LIKE_KINDS:
            if is_non_location_label(name, kind):
                return
            self._add_road_way(way, tags, name, kind)
            return
        self._add_anchor_way(way, tags, name, kind)

    def node(self, node) -> None:
        if not node.tags:
            return
        tags = tags_of(node)
        name = display_name(tags)
        if not name:
            return
        location = node.location
        if not location.valid():
            return
        lat = float(location.lat)
        lng = float(location.lon)
        if not self.inside(lat, lng):
            return
        kind = classify(tags, name)
        if kind is None:
            return
        if kind in ROAD_LIKE_KINDS and tags.get("highway") != "motorway_junction":
            return
        if kind == "junction" or tags.get("highway") == "motorway_junction":
            generic = generic_name(name)
            self.named_junctions[int(node.id)] = {
                "name": name,
                "lat": lat,
                "lng": lng,
                "aliases": self._aliases(tags, name),
                "generic": generic,
            }
            self.counter["namedJunctions"] += 1
            return
        generic = generic_name(name)
        self.anchor_records.append({
            "osm_type": "node",
            "osm_id": str(node.id),
            "name": name,
            "kind": kind,
            "priority": KIND_PRIORITY.get(kind, 50),
            "lat": lat,
            "lng": lng,
            "aliases": self._aliases(tags, name),
            "poi_class": poi_class(tags, kind),
            "generic": generic,
            "manual": False,
            "in_hcmc": True,
        })
        self.counter["anchorNodes"] += 1

    def _manual_aliases(self, item: dict, name: str) -> set[str]:
        values = {normalise(name)}
        for alias in item.get("aliases") or []:
            key = normalise(str(alias))
            if key:
                values.add(key)
        values.update(self.alias_overrides.get(normalise(name), set()))
        return {value for value in values if len(value) >= 4}

    def _apply_manual_overrides(self) -> None:
        for item in self.overrides.get("entries") or []:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            key = normalise(name)
            if len(key) < 4:
                continue
            kind = str(item.get("kind") or "landmark")
            lat = float(item["lat"])
            lng = float(item["lng"])
            inside = self.inside(lat, lng)
            base_key = base_name(name) if kind in ROAD_LIKE_KINDS else key
            override = bool(item.get("override"))
            aliases = self._manual_aliases(item, name)
            if kind in ROAD_LIKE_KINDS:
                matching_keys = [
                    group_key for group_key in self.road_groups
                    if group_key[0] == base_key
                ]
                if matching_keys and not override:
                    continue
                if override:
                    for group_key in matching_keys:
                        del self.road_groups[group_key]
                hist_code = (
                    self.locator.historical_code(lat, lng)
                    if inside
                    else self.locator.merged_code
                )
                piece = Piece(
                    refs=[],
                    coords=[(lat, lng)],
                    name=name,
                    kind=kind,
                    aliases=aliases,
                    osm_type="manual",
                    osm_id=str(item.get("osmId") or "manual"),
                    highway_class="manual",
                )
                self.road_groups[(base_key, hist_code)].append(piece)
                self.road_key_names[base_key].add(name)
                self.counter["manualRoads"] += 1
                continue
            if override:
                self.anchor_records = [
                    anchor for anchor in self.anchor_records
                    if normalise(str(anchor["name"])) != key
                ]
            elif any(
                normalise(str(anchor["name"])) == key
                for anchor in self.anchor_records
            ) or any(
                group_key[0] == key for group_key in self.road_groups
            ):
                continue
            self.anchor_records.append({
                "osm_type": "manual",
                "osm_id": str(item.get("osmId") or "manual"),
                "name": name,
                "kind": kind,
                "priority": KIND_PRIORITY.get(kind, 40),
                "lat": lat,
                "lng": lng,
                "aliases": aliases,
                "poi_class": str(item.get("poiClass") or kind),
                "generic": generic_name(name),
                "manual": True,
                "in_hcmc": inside,
            })
            self.counter["manualAnchors"] += 1

    def write_database(
        self,
        output: Path,
        admin_data: dict,
        metadata: dict | None = None,
    ) -> dict:
        self._apply_manual_overrides()
        temporary = output.with_name(output.name + ".tmp")
        for path in (
            temporary,
            Path(str(temporary) + "-wal"),
            Path(str(temporary) + "-shm"),
            Path(str(temporary) + "-journal"),
        ):
            if path.exists():
                path.unlink()
        output.parent.mkdir(parents=True, exist_ok=True)
        connection = connect_db(temporary, readonly=False)
        try:
            connection.execute("PRAGMA journal_mode = MEMORY")
            connection.execute("PRAGMA synchronous = OFF")
            connection.execute("PRAGMA temp_store = MEMORY")
            create_schema(connection)
            code_to_id = insert_admin_codes(connection, admin_data)
            create_spatial_index(connection, "admin_areas")
            merged_id = code_to_id[self.locator.merged_code]
            name_counts_by_base = defaultdict(Counter)
            for (base_key, _hist_code), pieces in self.road_groups.items():
                for piece in pieces:
                    name_counts_by_base[base_key][piece.name] += 1
            canonical_by_base = {}
            for base_key, names in name_counts_by_base.items():
                canonical_by_base[base_key] = sorted(
                    names,
                    key=lambda value: (
                        -names[value],
                        0 if any(ord(char) > 127 for char in value) else 1,
                        len(value),
                        value,
                    ),
                )[0]
            base_to_road_names = defaultdict(set)
            road_id_by_group = {}
            component_count = 0
            for (base_key, hist_code), pieces in sorted(
                self.road_groups.items()
            ):
                chains = chain_pieces(pieces)
                if not chains:
                    continue
                chains.sort(
                    key=lambda chain: (
                        round(chain[0][0], 6),
                        round(chain[0][1], 6),
                        len(chain),
                    )
                )
                canonical_name = canonical_by_base[base_key]
                normalized_name = normalise(canonical_name)
                base_to_road_names[base_key].add(normalized_name)
                kind = sorted(
                    {piece.kind for piece in pieces},
                    key=lambda value: -KIND_PRIORITY.get(value, 0),
                )[0]
                priority = KIND_PRIORITY.get(kind, 70)
                aliases = {
                    alignment
                    for piece in pieces
                    for alignment in piece.aliases
                }
                aliases.add(normalized_name)
                aliases.update(self.alias_overrides.get(normalized_name, set()))
                if len(base_key) >= 4:
                    aliases.add(base_key)
                generic = any(generic_name(piece.name) for piece in pieces)
                road_entity_id = stable_entity_id(
                    "road",
                    base_key,
                    hist_code,
                )
                components = []
                for component_index, chain in enumerate(chains):
                    if len(chain) == 1:
                        lat, lng = chain[0]
                        inside_point = self.inside(lat, lng)
                        primary_id = code_to_id.get(
                            self.locator.current_code(lat, lng)
                        ) if inside_point else None
                        if inside_point and primary_id is None:
                            primary_id = merged_id
                        components.append({
                            "points": [chain[0]],
                            "point": chain[0],
                            "representative_lat": lat,
                            "representative_lng": lng,
                            "primary_admin_area_id": primary_id,
                            "length_m": 0.0,
                            "point_count": 1,
                            "component_id": component_entity_id(
                                road_entity_id, component_index
                            ),
                        })
                        continue
                    middle = chain[len(chain) // 2]
                    inside_point = self.inside(middle[0], middle[1])
                    primary_id = code_to_id.get(
                        self.locator.current_code(middle[0], middle[1])
                    ) if inside_point else None
                    if inside_point and primary_id is None:
                        primary_id = merged_id
                    components.append({
                        "points": chain,
                        "representative_lat": middle[0],
                        "representative_lng": middle[1],
                        "primary_admin_area_id": primary_id,
                        "length_m": line_length_meters(chain),
                        "point_count": len(chain),
                        "component_id": component_entity_id(
                            road_entity_id, component_index
                        ),
                    })
                component_attrs = {
                    "bridge": any(piece.bridge for piece in pieces),
                    "tunnel": any(piece.tunnel for piece in pieces),
                    "layer": max((piece.layer for piece in pieces), default=0),
                    "oneway": any(piece.oneway for piece in pieces),
                }
                for component in components:
                    component.update(component_attrs)
                span = component_span_estimate(
                    [component["points"] for component in components]
                )
                manual = any(piece.osm_type == "manual" for piece in pieces)
                ambiguous = (not manual) and (
                    generic or (
                        len(components) > 1 and span > AMBIGUOUS_SPAN_METERS
                    )
                )
                in_hcmc = all(
                    self.inside(point[0], point[1])
                    for component in components
                    for point in component["points"]
                )
                osm_ids = []
                osm_type = "way"
                for piece in pieces:
                    if piece.osm_type == "manual":
                        osm_type = "manual"
                    identifier = (
                        piece.osm_id
                        if piece.osm_type == "manual"
                        else f"way/{piece.osm_id.split(':')[0]}"
                    )
                    if identifier not in osm_ids and len(osm_ids) < MAX_STORED_OSM_IDS:
                        osm_ids.append(identifier)
                road = {
                    "entity_id": road_entity_id,
                    "osm_type": osm_type,
                    "osm_id": ";".join(osm_ids),
                    "name": canonical_name,
                    "normalized_name": normalized_name,
                    "base_name": base_key,
                    "kind": kind,
                    "priority": priority,
                    "generic": generic,
                    "ambiguous": ambiguous,
                    "manual": manual,
                    "in_hcmc": in_hcmc,
                    "admin_area_id": code_to_id.get(hist_code, merged_id),
                    "aliases": sorted(aliases),
                    "component_span_meters": span,
                    "traffic_relevant": any(
                        piece.kind in ROAD_LIKE_KINDS
                        for piece in pieces
                    ),
                    "highway_class": ",".join(sorted({
                        str(piece.highway_class)
                        for piece in pieces
                        if piece.highway_class
                    })),
                }
                road_id, component_ids = insert_road(
                    connection,
                    road,
                    components,
                )
                road_id_by_group[(base_key, hist_code)] = road_id
                component_count += len(component_ids)
                self.counter["roads"] += 1
                self.counter["roadComponents"] += len(component_ids)
            connection.commit()
            anchor_count = 0
            for anchor in self.anchor_records:
                lat = float(anchor["lat"])
                lng = float(anchor["lng"])
                inside = bool(anchor["in_hcmc"]) and self.inside(lat, lng)
                anchor["normalized_name"] = normalise(anchor["name"])
                anchor["entity_id"] = str(
                    anchor.get("entity_id")
                    or stable_entity_id(
                        "anchor",
                        anchor["normalized_name"],
                        anchor["kind"],
                        anchor.get("osm_type") or "",
                        anchor.get("osm_id") or "",
                        round(lat, 5),
                        round(lng, 5),
                    )
                )
                primary_id = (
                    code_to_id.get(self.locator.current_code(lat, lng))
                    if inside
                    else None
                )
                if inside and primary_id is None:
                    primary_id = merged_id
                anchor["primary_admin_area_id"] = primary_id
                anchor["historical_admin_area_id"] = (
                    code_to_id.get(self.locator.historical_code(lat, lng))
                    if inside
                    else None
                )
                insert_anchor(connection, anchor)
                anchor_count += 1
            connection.commit()
            intersection_node_ids = sorted(
                set(self.intersection_node_keys) | set(self.named_junctions)
            )
            existing_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
            existing_points = {}
            for node_id in intersection_node_ids:
                named = self.named_junctions.get(node_id)
                coords = self.intersection_coords.get(node_id)
                if named is not None:
                    coords = (named["lat"], named["lng"])
                if coords is None:
                    continue
                existing_points[node_id] = coords
                existing_grid[self._cell(coords[0], coords[1])].append(node_id)
            self.counter["geometricCrossingClusters"] = len(self._crossing_clusters)
            merged_derived = []
            merged_crossings = 0
            for cluster in self._crossing_clusters:
                cell = self._cell(cluster["lat"], cluster["lng"])
                matched_node = None
                for delta_lat in (-1, 0, 1):
                    for delta_lng in (-1, 0, 1):
                        for node_id in existing_grid.get(
                            (cell[0] + delta_lat, cell[1] + delta_lng), ()
                        ):
                            coords = existing_points[node_id]
                            if haversine_meters(
                                cluster["lat"], cluster["lng"], coords[0], coords[1]
                            ) <= CROSSING_MERGE_METERS:
                                matched_node = node_id
                                break
                        if matched_node is not None:
                            break
                    if matched_node is not None:
                        break
                if matched_node is not None:
                    self.intersection_node_keys[matched_node].update(cluster["base_keys"])
                    merged_crossings += 1
                    continue
                merged_derived.append(cluster)
            self.counter["mergedCrossings"] = merged_crossings
            self.derived_intersections = merged_derived
            intersection_count = 0
            for node_id in intersection_node_ids:
                named = self.named_junctions.get(node_id)
                coords = self.intersection_coords.get(node_id)
                if named is not None:
                    lat = named["lat"]
                    lng = named["lng"]
                    name = named["name"]
                    aliases = named["aliases"]
                    generic = named["generic"]
                elif coords is not None:
                    lat, lng = coords
                    name = None
                    aliases = []
                    generic = False
                else:
                    continue
                road_names = set()
                for base_key in self.intersection_node_keys.get(node_id, set()):
                    road_names.update(base_to_road_names.get(base_key, set()))
                intersection = {
                    "entity_id": (
                        stable_entity_id("intersection", "osm", node_id)
                        if node_id is not None
                        else None
                    ),
                    "osm_node_id": node_id,
                    "name": name,
                    "kind": "junction",
                    "lat": lat,
                    "lng": lng,
                    "aliases": sorted(aliases),
                    "generic": generic,
                    "manual": False,
                    "primary_admin_area_id": code_to_id.get(
                        self.locator.current_code(lat, lng)
                    ),
                    "historical_admin_area_id": code_to_id.get(
                        self.locator.historical_code(lat, lng)
                    ),
                }
                intersection_id = insert_intersection(
                    connection,
                    intersection,
                    road_names,
                )
                self.intersection_id_by_node[node_id] = intersection_id
                hist_code = self.locator.historical_code(lat, lng)
                for base_key in self.intersection_node_keys.get(node_id, set()):
                    row = road_id_by_group.get((base_key, hist_code))
                    if row is None:
                        row = next(
                            (
                                value
                                for (key, _scope), value in road_id_by_group.items()
                                if key == base_key
                            ),
                            None,
                        )
                    if row is None:
                        continue
                    for normalized_road_name in base_to_road_names.get(base_key, set()):
                        connection.execute(
                            """
                            UPDATE intersection_roads
                            SET road_id = ?
                            WHERE intersection_id = ? AND road_name = ?
                            """,
                            (row, intersection_id, normalized_road_name),
                        )
                intersection_count += 1
            for derived in self.derived_intersections:
                lat = float(derived["lat"])
                lng = float(derived["lng"])
                road_names = set()
                for base_key in derived["base_keys"]:
                    road_names.update(base_to_road_names.get(base_key, set()))
                if not road_names:
                    continue
                hist_code = self.locator.historical_code(lat, lng)
                intersection = {
                    "entity_id": stable_entity_id(
                        "intersection",
                        "derived",
                        f"{lat:.5f}",
                        f"{lng:.5f}",
                    ),
                    "osm_node_id": None,
                    "name": None,
                    "kind": "junction",
                    "lat": lat,
                    "lng": lng,
                    "aliases": [],
                    "generic": False,
                    "manual": False,
                    "derived": True,
                    "primary_admin_area_id": code_to_id.get(
                        self.locator.current_code(lat, lng)
                    ),
                    "historical_admin_area_id": code_to_id.get(hist_code),
                }
                intersection_id = insert_intersection(
                    connection,
                    intersection,
                    road_names,
                )
                for base_key in derived["base_keys"]:
                    row = road_id_by_group.get((base_key, hist_code))
                    if row is None:
                        row = next(
                            (
                                value
                                for (key, _scope), value in road_id_by_group.items()
                                if key == base_key
                            ),
                            None,
                        )
                    if row is None:
                        continue
                    for normalized_road_name in base_to_road_names.get(base_key, set()):
                        connection.execute(
                            """
                            UPDATE intersection_roads
                            SET road_id = ?
                            WHERE intersection_id = ? AND road_name = ?
                            """,
                            (row, intersection_id, normalized_road_name),
                        )
                intersection_count += 1
                self.counter["derivedIntersections"] += 1
            connection.commit()
            create_spatial_index(connection, "road_components")
            connection.execute(
                """
                INSERT OR IGNORE INTO road_component_admin_areas (
                    component_id, admin_area_id, relation
                )
                SELECT id, primary_admin_area_id, 'primary'
                FROM road_components
                WHERE primary_admin_area_id IS NOT NULL
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO road_component_admin_areas (
                    component_id, admin_area_id, relation
                )
                SELECT c.id, r.admin_area_id, 'historical_scope'
                FROM road_components c
                JOIN roads r ON r.id = c.road_id
                WHERE r.admin_area_id IS NOT NULL
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO road_component_admin_areas (
                    component_id, admin_area_id, relation
                )
                SELECT c.id, a.id,
                       CASE WHEN a.is_historical = 1
                            THEN 'historical'
                            ELSE 'intersects' END
                FROM road_components c
                JOIN admin_areas a ON ST_Intersects(c.geometry, a.geometry)
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO road_component_admin_areas (
                    component_id, admin_area_id, relation
                )
                SELECT c.id, ?, 'scope'
                FROM road_components c
                WHERE NOT EXISTS (
                    SELECT 1 FROM road_component_admin_areas rca
                    WHERE rca.component_id = c.id
                )
                """,
                (merged_id,),
            )
            connection.commit()
            create_spatial_indexes(connection)
            built_at = datetime.now(timezone.utc).isoformat()
            meta = {
                "built_at": built_at,
                "osm_url": (metadata or {}).get("osm_url") or "",
                "osm_md5": (metadata or {}).get("osm_md5") or "",
                "admin_version": str(admin_data.get("version") or ""),
                "admin_sources": json.dumps(
                    admin_data.get("sources") or [],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                "scope": str(admin_data.get("scope") or self.locator.merged_code),
            }
            for key, value in (metadata or {}).items():
                if value is not None:
                    meta[key] = str(value)
            finalize_database(connection, meta)
            connection.commit()
            connection.execute("PRAGMA optimize")
            connection.commit()
        finally:
            connection.close()
        os.replace(temporary, output)
        for suffix in ("-wal", "-shm", "-journal"):
            leftover = Path(str(output) + suffix)
            if leftover.exists():
                leftover.unlink()
        return {
            "output": str(output),
            "bytes": output.stat().st_size,
            "counts": self.counters_with_db(output),
            "generated": datetime.now(timezone.utc).isoformat(),
        }

    def counters_with_db(self, output: Path) -> dict:
        connection = connect_db(output, readonly=True, immutable=True)
        try:
            return {
                "roads": connection.execute(
                    "SELECT COUNT(*) FROM roads"
                ).fetchone()[0],
                "roadComponents": connection.execute(
                    "SELECT COUNT(*) FROM road_components"
                ).fetchone()[0],
                "intersections": connection.execute(
                    "SELECT COUNT(*) FROM intersections"
                ).fetchone()[0],
                "derivedIntersections": connection.execute(
                    "SELECT COUNT(*) FROM intersections WHERE derived = 1"
                ).fetchone()[0],
                "roadTopology": connection.execute(
                    "SELECT COUNT(*) FROM road_topology"
                ).fetchone()[0],
                "anchors": connection.execute(
                    "SELECT COUNT(*) FROM anchors"
                ).fetchone()[0],
                "aliases": connection.execute(
                    "SELECT COUNT(*) FROM aliases"
                ).fetchone()[0],
                "adminAreas": connection.execute(
                    "SELECT COUNT(*) FROM admin_areas"
                ).fetchone()[0],
            }
        finally:
            connection.close()


def insert_admin_codes(connection, admin_data: dict) -> dict[str, int]:
    from app.geodb import insert_admin_areas

    return insert_admin_areas(connection, admin_data)


def build(args) -> dict:
    boundary = load_hcmc_boundary(args.boundary)
    if boundary is None:
        raise SystemExit(f"cannot load HCMC boundary: {args.boundary}")
    admin_path = Path(args.admin)
    admin_data = json.loads(admin_path.read_text(encoding="utf-8"))
    overrides_path = Path(args.overrides)
    overrides = (
        json.loads(overrides_path.read_text(encoding="utf-8"))
        if overrides_path.exists()
        else {}
    )
    bounds = (args.south, args.west, args.north, args.east)
    builder = SpatialGazetteerBuilder(
        boundary,
        admin_data,
        overrides,
        bounds,
    )
    started = time.monotonic()
    builder.apply_file(args.pbf, locations=True)
    scan_seconds = time.monotonic() - started
    metadata = {
        "osm_url": args.osm_url,
        "osm_md5": args.osm_md5 or "",
        "admin_data_sha256": sha256_file(admin_path),
        "admin_version": str(admin_data.get("version") or ""),
        "scope": str(admin_data.get("scope") or "VNM.032"),
    }
    result = builder.write_database(Path(args.output), admin_data, metadata)
    result["scanSeconds"] = round(scan_seconds, 2)
    result["buildSeconds"] = round(time.monotonic() - started, 2)
    result["builder"] = dict(builder.counter)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--admin", default=str(DEFAULT_ADMIN))
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES))
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    parser.add_argument("--osm-url", default="")
    parser.add_argument("--osm-md5", default="")
    parser.add_argument("--south", type=float, default=DEFAULT_BOUNDS[0])
    parser.add_argument("--west", type=float, default=DEFAULT_BOUNDS[1])
    parser.add_argument("--north", type=float, default=DEFAULT_BOUNDS[2])
    parser.add_argument("--east", type=float, default=DEFAULT_BOUNDS[3])
    args = parser.parse_args()
    result = build(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
