#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import osmium

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import load_hcmc_boundary, normalise

DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
DEFAULT_ADMIN = ROOT / "data" / "hcmc_admin_areas.json"
DEFAULT_PBF = ROOT.parent / "valhalla" / "region.osm.pbf"
DEFAULT_JSON = ROOT / "data" / "outside_region_lexicon.json"
DEFAULT_TS = (
    ROOT.parents[1]
    / "functions"
    / "service"
    / "radio"
    / "outsideRegionLexicon.ts"
)
ADMIN_PREFIXES = (
    "thanh pho ",
    "tp ",
    "tinh ",
    "quan ",
    "huyen ",
    "thi xa ",
    "thi tran ",
    "phuong ",
    "xa ",
    "khu pho ",
    "ap ",
)
LANDMARK_GENERIC_PREFIXES = (
    "san bay quoc te ",
    "san bay quoc gia ",
    "san bay hang khong ",
    "cang hang khong quoc te ",
    "cang hang khong ",
    "san bay ",
)
EXTERNAL_ADMIN_LEVELS = {"4", "6"}
NON_TRAFFIC_HIGHWAY = {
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
GENERIC_ADMIN_PREFIXES = (
    "quan ",
    "huyen ",
    "phuong ",
    "xa ",
    "thi ",
    "tinh ",
    "thanh pho ",
    "tp ",
)


def clean_name(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def core_admin(value: str) -> str:
    text = normalise(value)
    for prefix in ADMIN_PREFIXES:
        if text.startswith(prefix):
            candidate = text[len(prefix):].strip()
            if len(candidate) >= 4:
                return candidate
    return text


def landmark_aliases(name: str, *, aerodrome: bool, bridge: bool) -> set[str]:
    values: set[str] = set()
    normalized = normalise(name)
    if aerodrome:
        if len(normalized) >= 6:
            values.add(normalized)
        for prefix in LANDMARK_GENERIC_PREFIXES:
            if normalized.startswith(prefix):
                candidate = normalized[len(prefix):].strip()
                if len(candidate) >= 6:
                    values.add(candidate)
                    values.add(f"san bay {candidate}")
                    values.add(f"san bay quoc te {candidate}")
    if bridge and normalized.startswith("cau "):
        rest = normalized[4:].split()
        if (
            len(normalized) >= 10
            and len(rest) >= 2
            and all(len(token) >= 2 and not any(ch.isdigit() for ch in token) for token in rest)
        ):
            values.add(normalized)
    return {value for value in values if len(value) >= 6}


class LexiconHandler(osmium.SimpleHandler):
    def __init__(self, boundary, admin_names: set[str]):
        super().__init__()
        self.boundary = boundary
        self.admin_names = admin_names
        self.inside_names: set[str] = set(admin_names)
        self.admin_terms: dict[str, dict] = {}
        self.landmark_terms: dict[str, dict] = {}
        self.direction_points: dict[str, list[float]] = {}
        self.relation_admin: dict[str, str] = {}

    def inside(self, lat: float, lng: float) -> bool:
        return self.boundary.contains(lat, lng)

    def _add_inside(self, tags: dict[str, str]) -> None:
        for key in ("name", "name:vi", "official_name", "alt_name", "old_name"):
            value = clean_name(tags.get(key) or "")
            if value:
                key_norm = normalise(value)
                if key_norm:
                    self.inside_names.add(key_norm)
                    for prefix in ADMIN_PREFIXES:
                        if key_norm.startswith(prefix):
                            stripped = key_norm[len(prefix):].strip()
                            if len(stripped) >= 4:
                                self.inside_names.add(stripped)

    def _add_admin(self, name: str, source: str) -> None:
        if not name:
            return
        for raw in (name, core_admin(name)):
            term = normalise(raw)
            if len(term) < 6 or term in self.admin_names:
                continue
            if term in self.inside_names:
                continue
            if term.startswith(GENERIC_ADMIN_PREFIXES):
                continue
            if " " not in term and len(term) < 7:
                continue
            self.admin_terms.setdefault(term, {
                "term": term,
                "kind": "admin",
                "label": clean_name(raw),
                "source": source,
            })

    def _add_landmark(self, name: str, *, aerodrome: bool, bridge: bool, source: str) -> None:
        if not name:
            return
        for term in landmark_aliases(name, aerodrome=aerodrome, bridge=bridge):
            if term in self.inside_names or term in self.admin_names:
                continue
            if term in self.landmark_terms:
                continue
            if term in self.admin_terms:
                continue
            self.landmark_terms[term] = {
                "term": term,
                "kind": "landmark",
                "label": clean_name(name),
                "source": source,
            }

    def _add_direction(self, name: str, lat: float, lng: float) -> None:
        if not name:
            return
        for raw in (name, core_admin(name)):
            key = normalise(raw)
            if len(key) >= 4 and key not in self.direction_points:
                self.direction_points[key] = [round(float(lat), 5), round(float(lng), 5)]

    def node(self, node) -> None:
        if not node.tags:
            return
        tags = {tag.k: tag.v for tag in node.tags}
        if not node.location.valid():
            return
        lat = float(node.location.lat)
        lng = float(node.location.lon)
        name = clean_name(tags.get("name") or "")
        if self.inside(lat, lng):
            self._add_inside(tags)
            return
        if tags.get("place") in {
            "city",
            "town",
            "province",
            "state",
            "municipality",
        }:
            self._add_admin(name, "osm-place")
            self._add_direction(name, lat, lng)
        perm = tags.get("aeroway") or ""
        if perm == "aerodrome":
            self._add_landmark(name, aerodrome=True, bridge=False, source="osm-aerodrome")
        bridge_tag = (
            tags.get("bridge") in {"yes", "viaduct", "boardwalk", "aqueduct"}
            or tags.get("man_made") == "bridge"
        )
        highway = str(tags.get("highway") or "").strip().lower()
        if bridge_tag and name and highway and highway not in NON_TRAFFIC_HIGHWAY:
            self._add_landmark(name, aerodrome=False, bridge=True, source="osm-bridge")

    def way(self, way) -> None:
        if not way.tags:
            return
        tags = {tag.k: tag.v for tag in way.tags}
        name = clean_name(tags.get("name") or "")
        if not name:
            return
        coords = []
        inside_any = False
        for node in way.nodes:
            location = node.location
            if not location.valid():
                continue
            lat = float(location.lat)
            lng = float(location.lon)
            if self.inside(lat, lng):
                inside_any = True
                break
            coords.append((lat, lng))
        if inside_any:
            self._add_inside(tags)
            return
        if not coords:
            return
        aeroway = tags.get("aeroway") or ""
        if aeroway == "aerodrome":
            self._add_landmark(name, aerodrome=True, bridge=False, source="osm-aerodrome")
        bridge_tag = (
            tags.get("bridge") in {"yes", "viaduct", "boardwalk", "aqueduct"}
            or tags.get("man_made") == "bridge"
        )
        highway = str(tags.get("highway") or "").strip().lower()
        if bridge_tag and highway and highway not in NON_TRAFFIC_HIGHWAY:
            self._add_landmark(name, aerodrome=False, bridge=True, source="osm-bridge")

    def relation(self, relation) -> None:
        if not relation.tags:
            return
        tags = {tag.k: tag.v for tag in relation.tags}
        name = clean_name(tags.get("name") or "")
        if tags.get("boundary") == "administrative":
            level = str(tags.get("admin_level") or "")
            if level in EXTERNAL_ADMIN_LEVELS and name:
                for raw in (name, core_admin(name)):
                    key = normalise(raw)
                    if len(key) >= 4 and key not in self.admin_names:
                        self.relation_admin.setdefault(key, name)
        if tags.get("aeroway") == "aerodrome":
            self._add_landmark(name, aerodrome=True, bridge=False, source="osm-aerodrome")
        if tags.get("man_made") == "bridge":
            self._add_landmark(name, aerodrome=False, bridge=True, source="osm-bridge")


def build(pbf: Path, boundary_path: Path, admin_path: Path):
    boundary = load_hcmc_boundary(str(boundary_path))
    if boundary is None:
        raise SystemExit(f"cannot load boundary: {boundary_path}")
    admin_data = json.loads(admin_path.read_text(encoding="utf-8"))
    admin_names: set[str] = set()
    for area in admin_data.get("areas") or []:
        for value in [
            area.get("name"),
            *(area.get("aliases") or []),
        ]:
            key = normalise(str(value or ""))
            if key:
                admin_names.add(key)
                stripped = core_admin(key)
                if len(stripped) >= 4:
                    admin_names.add(stripped)
    handler = LexiconHandler(boundary, admin_names)
    handler.apply_file(str(pbf), locations=True)
    for key, name in sorted(handler.relation_admin.items()):
        if key in handler.inside_names or len(key) < 6:
            continue
        if key.startswith(GENERIC_ADMIN_PREFIXES):
            continue
        if " " not in key and len(key) < 7:
            continue
        handler.admin_terms.setdefault(key, {
            "term": key,
            "kind": "admin",
            "label": clean_name(name),
            "source": "osm-admin-boundary",
        })
    landmarks = sorted(handler.landmark_terms.values(), key=lambda item: item["term"])
    admins = sorted(handler.admin_terms.values(), key=lambda item: item["term"])
    return {
        "schemaVersion": 1,
        "generatedFrom": {
            "pbf": pbf.name,
            "boundaryScope": admin_data.get("scope"),
            "adminVersion": admin_data.get("version"),
        },
        "landmarks": landmarks,
        "admins": admins,
        "directionPoints": dict(sorted(handler.direction_points.items())),
        "counts": {
            "landmarks": len(landmarks),
            "admins": len(admins),
            "directionPoints": len(handler.direction_points),
        },
    }


def write_ts(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "export const OUTSIDE_REGION_LEXICON = "
        + json.dumps({
            "landmarks": [item["term"] for item in payload["landmarks"]],
            "admins": [item["term"] for item in payload["admins"]],
            "directionPoints": payload["directionPoints"],
        }, ensure_ascii=False, separators=(",", ":"))
        + " as const;\n"
    )
    path.write_text(content, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", default=str(DEFAULT_PBF))
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    parser.add_argument("--admin", default=str(DEFAULT_ADMIN))
    parser.add_argument("--output-json", default=str(DEFAULT_JSON))
    parser.add_argument("--output-ts", default=str(DEFAULT_TS))
    args = parser.parse_args()
    payload = build(
        Path(args.pbf),
        Path(args.boundary),
        Path(args.admin),
    )
    output_json = Path(args.output_json)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    if args.output_ts:
        write_ts(Path(args.output_ts), payload)
    print(json.dumps({
        "output": str(output_json),
        "counts": payload["counts"],
        "landmarkSample": [
            item["term"] for item in payload["landmarks"][:8]
        ],
        "adminSample": [item["term"] for item in payload["admins"][:8]],
        "directionSample": list(payload["directionPoints"].keys())[:8],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
