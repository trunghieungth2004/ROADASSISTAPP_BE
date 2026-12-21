import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import unicodedata
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

try:
    from rapidfuzz import fuzz as _rapid_fuzz
    from rapidfuzz import process as _rapid_process
except Exception:
    _rapid_fuzz = None
    _rapid_process = None

from .geocode import (
    AMBIGUOUS_SPAN_METERS,
    HCMC_BOUNDS,
    GazetteerEntry,
    GazetteerMatch,
    component_span_meters,
    normalise,
)
from .searchtext import fuzzy_similarity, phonetic_key, search_variants, similarity

SCHEMA_VERSION = 3
SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3}
TOPOLOGY_SCHEMA_VERSION = 2
DEFAULT_ADMIN_PATH = Path(__file__).resolve().parents[1] / "data" / "hcmc_admin_areas.json"


def stable_entity_id(entity_type: str, *parts: Any) -> str:
    material = "|".join(
        [str(entity_type)]
        + [str(part) for part in parts if part is not None]
    )
    digest = hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]
    return f"{entity_type}:{digest}"


def component_entity_id(road_entity_id: str, seq: int) -> str:
    prefix = str(road_entity_id or "road:unknown")
    return f"{prefix}:c{int(seq)}"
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
ROAD_ENTITY_KINDS = {"road", "bridge", "tunnel", "junction"}
GENERIC_ADMIN_PREFIXES = (
    "thanh pho",
    "tp",
    "tinh",
    "quan",
    "huyen",
    "thi xa",
    "thi tran",
    "phuong",
    "xa",
    "khu vuc",
    "dia ban",
)


class SpatialiteUnavailable(RuntimeError):
    pass


class SchemaError(RuntimeError):
    pass


def _extension_candidates() -> list[str]:
    candidates = []
    for name in (
        "SPATIALITE_EXTENSION_PATH",
        "SPATIALITE_LIBRARY_PATH",
        "MOD_SPATIALITE_PATH",
    ):
        value = (os.getenv(name) or "").strip()
        if value:
            candidates.append(value)
    candidates.extend([
        "mod_spatialite",
        "/usr/lib/x86_64-linux-gnu/mod_spatialite",
        "/usr/lib/aarch64-linux-gnu/mod_spatialite",
        "/usr/lib/mod_spatialite",
        "/usr/local/lib/mod_spatialite",
    ])
    return candidates


def _loadable_path(candidate: str) -> str:
    if candidate.endswith(".so"):
        return candidate[:-3]
    return candidate


def load_spatialite(connection: sqlite3.Connection) -> str:
    errors = []
    if not hasattr(connection, "enable_load_extension"):
        raise SpatialiteUnavailable("python sqlite3 lacks load_extension support")
    connection.enable_load_extension(True)
    try:
        for candidate in _extension_candidates():
            path = _loadable_path(candidate)
            try:
                connection.load_extension(path)
                version = connection.execute(
                    "SELECT spatialite_version()"
                ).fetchone()[0]
                connection.enable_load_extension(False)
                return str(version)
            except sqlite3.Error as error:
                errors.append(f"{candidate}: {error}")
        raise SpatialiteUnavailable(
            "cannot load mod_spatialite: " + "; ".join(errors[:3])
        )
    finally:
        try:
            connection.enable_load_extension(False)
        except sqlite3.Error:
            pass


def connect(
    path: str | Path,
    readonly: bool = False,
    immutable: bool = False,
    check_same_thread: bool = False,
) -> sqlite3.Connection:
    target = Path(path)
    if readonly:
        if not target.exists():
            raise FileNotFoundError(str(target))
        query = "mode=ro"
        if immutable:
            query += "&immutable=1"
        uri = f"file:{quote(str(target.resolve()))}?{query}"
        connection = sqlite3.connect(
            uri,
            uri=True,
            check_same_thread=check_same_thread,
            timeout=30,
        )
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            str(target),
            check_same_thread=check_same_thread,
            timeout=30,
        )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    load_spatialite(connection)
    if not readonly:
        connection.execute("PRAGMA synchronous = NORMAL")
    return connection


def wkt_number(value: float) -> str:
    return format(float(value), ".8f").rstrip("0").rstrip(".")


def polygon_geometry_wkt(geometry: dict[str, Any]) -> str:
    geometry_type = str(geometry.get("type") or "")
    coordinates = geometry.get("coordinates") or []
    if geometry_type == "Polygon":
        polygons = [coordinates]
    elif geometry_type == "MultiPolygon":
        polygons = coordinates
    else:
        raise ValueError(f"unsupported polygon geometry: {geometry_type}")
    parts = []
    for polygon in polygons:
        rings = []
        for ring in polygon:
            if not ring:
                continue
            points = []
            for point in ring:
                lng = float(point[0])
                lat = float(point[1])
                points.append(f"{wkt_number(lng)} {wkt_number(lat)}")
            if len(points) >= 4:
                rings.append("(" + ",".join(points) + ")")
        if rings:
            parts.append("(" + ",".join(rings) + ")")
    if not parts:
        raise ValueError("polygon geometry has no rings")
    return "MULTIPOLYGON(" + ",".join(parts) + ")"


def point_geometry_wkt(lat: float, lng: float) -> str:
    return f"POINT({wkt_number(lng)} {wkt_number(lat)})"


def line_geometry_wkt(points: Iterable[tuple[float, float]]) -> str:
    values = []
    for lat, lng in points:
        values.append(f"{wkt_number(lng)} {wkt_number(lat)}")
    if len(values) < 2:
        raise ValueError("line geometry needs at least two points")
    return "LINESTRING(" + ",".join(values) + ")"


def multilinestring_geometry_wkt(
    lines: Iterable[Iterable[tuple[float, float]]],
) -> str:
    parts = []
    for line in lines:
        values = []
        for lat, lng in line:
            values.append(f"{wkt_number(lng)} {wkt_number(lat)}")
        if len(values) >= 2:
            parts.append("(" + ",".join(values) + ")")
    if not parts:
        raise ValueError("multilinestring geometry has no lines")
    if len(parts) == 1:
        return "LINESTRING" + parts[0]
    return "MULTILINESTRING(" + ",".join(parts) + ")"


def geojson_to_lines(geometry: dict[str, Any]) -> tuple[list[list[tuple[float, float]]], tuple[float, float] | None]:
    geometry_type = str(geometry.get("type") or "")
    coordinates = geometry.get("coordinates") or []
    if geometry_type == "Point":
        if len(coordinates) >= 2:
            return [], (float(coordinates[1]), float(coordinates[0]))
        return [], None
    if geometry_type == "LineString":
        return [[
            (float(point[1]), float(point[0]))
            for point in coordinates
            if isinstance(point, (list, tuple)) and len(point) >= 2
        ]], None
    if geometry_type == "MultiLineString":
        return [
            [
                (float(point[1]), float(point[0]))
                for point in line
                if isinstance(point, (list, tuple)) and len(point) >= 2
            ]
            for line in coordinates
        ], None
    if geometry_type == "GeometryCollection":
        lines: list[list[tuple[float, float]]] = []
        point = None
        for child in geometry.get("geometries") or []:
            child_lines, child_point = geojson_to_lines(child)
            lines.extend(child_lines)
            if child_point is not None:
                point = child_point
        return lines, point
    return [], None


def schema_statements() -> list[str]:
    return [
        """
        CREATE TABLE schema_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE admin_areas (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            level INTEGER NOT NULL,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            parent_id INTEGER REFERENCES admin_areas(id),
            valid_from TEXT,
            valid_to TEXT,
            is_current INTEGER NOT NULL DEFAULT 1,
            is_historical INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL,
            source_url TEXT,
            license TEXT,
            area_sqkm REAL
        )
        """,
        """
        CREATE TABLE admin_aliases (
            id INTEGER PRIMARY KEY,
            admin_area_id INTEGER NOT NULL REFERENCES admin_areas(id),
            alias TEXT NOT NULL,
            normalized_alias TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'alias',
            UNIQUE(admin_area_id, normalized_alias, kind)
        )
        """,
        """
        CREATE TABLE roads (
            id INTEGER PRIMARY KEY,
            entity_id TEXT NOT NULL DEFAULT '',
            osm_type TEXT,
            osm_id TEXT,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            base_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            priority INTEGER NOT NULL,
            generic INTEGER NOT NULL DEFAULT 0,
            ambiguous INTEGER NOT NULL DEFAULT 0,
            manual INTEGER NOT NULL DEFAULT 0,
            in_hcmc INTEGER NOT NULL DEFAULT 1,
            admin_area_id INTEGER REFERENCES admin_areas(id),
            component_span_meters REAL NOT NULL DEFAULT 0,
            traffic_relevant INTEGER NOT NULL DEFAULT 1,
            highway_class TEXT
        )
        """,
        """
        CREATE TABLE road_components (
            id INTEGER PRIMARY KEY,
            component_id TEXT NOT NULL DEFAULT '',
            road_id INTEGER NOT NULL REFERENCES roads(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            representative_lat REAL NOT NULL,
            representative_lng REAL NOT NULL,
            primary_admin_area_id INTEGER REFERENCES admin_areas(id),
            length_m REAL NOT NULL DEFAULT 0,
            point_count INTEGER NOT NULL DEFAULT 0,
            traffic_relevant INTEGER NOT NULL DEFAULT 1,
            highway_class TEXT,
            bridge INTEGER NOT NULL DEFAULT 0,
            tunnel INTEGER NOT NULL DEFAULT 0,
            layer INTEGER NOT NULL DEFAULT 0,
            oneway INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE road_component_admin_areas (
            component_id INTEGER NOT NULL REFERENCES road_components(id) ON DELETE CASCADE,
            admin_area_id INTEGER NOT NULL REFERENCES admin_areas(id),
            relation TEXT NOT NULL DEFAULT 'intersects',
            PRIMARY KEY (component_id, admin_area_id, relation)
        )
        """,
        """
        CREATE TABLE intersections (
            id INTEGER PRIMARY KEY,
            entity_id TEXT NOT NULL DEFAULT '',
            osm_node_id INTEGER,
            name TEXT,
            normalized_name TEXT,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            kind TEXT NOT NULL DEFAULT 'junction',
            generic INTEGER NOT NULL DEFAULT 0,
            manual INTEGER NOT NULL DEFAULT 0,
            primary_admin_area_id INTEGER REFERENCES admin_areas(id),
            historical_admin_area_id INTEGER REFERENCES admin_areas(id),
            derived INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE intersection_roads (
            intersection_id INTEGER NOT NULL REFERENCES intersections(id) ON DELETE CASCADE,
            road_id INTEGER REFERENCES roads(id) ON DELETE CASCADE,
            road_name TEXT,
            PRIMARY KEY (intersection_id, road_name)
        )
        """,
        """
        CREATE TABLE road_topology (
            id INTEGER PRIMARY KEY,
            road_a_id INTEGER NOT NULL REFERENCES roads(id) ON DELETE CASCADE,
            road_b_id INTEGER NOT NULL REFERENCES roads(id) ON DELETE CASCADE,
            intersection_id INTEGER REFERENCES intersections(id) ON DELETE CASCADE,
            osm_node_id INTEGER,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            UNIQUE(road_a_id, road_b_id, osm_node_id)
        )
        """,
        """
        CREATE TABLE anchors (
            id INTEGER PRIMARY KEY,
            entity_id TEXT NOT NULL DEFAULT '',
            osm_type TEXT,
            osm_id TEXT,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            kind TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 50,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            generic INTEGER NOT NULL DEFAULT 0,
            manual INTEGER NOT NULL DEFAULT 0,
            in_hcmc INTEGER NOT NULL DEFAULT 1,
            primary_admin_area_id INTEGER REFERENCES admin_areas(id),
            historical_admin_area_id INTEGER REFERENCES admin_areas(id),
            traffic_relevant INTEGER NOT NULL DEFAULT 1,
            highway_class TEXT,
            poi_class TEXT
        )
        """,
        """
        CREATE TABLE aliases (
            id INTEGER PRIMARY KEY,
            entity_type TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            alias TEXT NOT NULL,
            normalized_alias TEXT NOT NULL,
            quality TEXT NOT NULL DEFAULT 'alias',
            collision_count INTEGER NOT NULL DEFAULT 0,
            document_frequency INTEGER NOT NULL DEFAULT 1,
            idf_weight REAL NOT NULL DEFAULT 1.0,
            UNIQUE(entity_type, entity_id, normalized_alias)
        )
        """,
        "CREATE INDEX idx_admin_aliases_normalized ON admin_aliases(normalized_alias)",
        "CREATE INDEX idx_admin_areas_level ON admin_areas(level, is_current, is_historical)",
        "CREATE INDEX idx_roads_normalized ON roads(normalized_name, kind)",
        "CREATE INDEX idx_roads_admin ON roads(admin_area_id)",
        "CREATE INDEX idx_road_components_road ON road_components(road_id, seq)",
        "CREATE INDEX idx_road_components_primary_admin ON road_components(primary_admin_area_id)",
        "CREATE INDEX idx_component_admin_area ON road_component_admin_areas(admin_area_id)",
        "CREATE INDEX idx_intersections_normalized ON intersections(normalized_name)",
        "CREATE INDEX idx_intersection_roads_name ON intersection_roads(road_name)",
        "CREATE INDEX idx_intersection_roads_road ON intersection_roads(road_id)",
        "CREATE INDEX idx_anchors_normalized ON anchors(normalized_name, kind)",
        "CREATE INDEX idx_anchors_primary_admin ON anchors(primary_admin_area_id)",
        "CREATE INDEX idx_anchors_historical_admin ON anchors(historical_admin_area_id)",
        "CREATE INDEX idx_anchors_poi_class ON anchors(poi_class)",
        "CREATE INDEX idx_intersections_derived ON intersections(derived)",
        "CREATE INDEX idx_road_components_bridge_tunnel ON road_components(bridge, tunnel, layer)",
        "CREATE INDEX idx_aliases_normalized ON aliases(normalized_alias)",
        "CREATE INDEX idx_aliases_entity ON aliases(entity_type, entity_id)",
        "CREATE UNIQUE INDEX idx_roads_entity_id ON roads(entity_id)",
        "CREATE INDEX idx_road_components_entity_id ON road_components(component_id)",
        "CREATE UNIQUE INDEX idx_anchors_entity_id ON anchors(entity_id)",
        "CREATE UNIQUE INDEX idx_intersections_entity_id ON intersections(entity_id)",
        "CREATE INDEX idx_topology_road_a ON road_topology(road_a_id)",
        "CREATE INDEX idx_topology_road_b ON road_topology(road_b_id)",
        "CREATE INDEX idx_topology_intersection ON road_topology(intersection_id)",
    ]


GEOMETRY_COLUMNS = (
    ("admin_areas", "geometry", "MULTIPOLYGON"),
    ("road_components", "geometry", "GEOMETRY"),
    ("intersections", "geometry", "POINT"),
    ("anchors", "geometry", "POINT"),
)


def create_schema(connection: sqlite3.Connection) -> None:
    connection.execute("SELECT InitSpatialMetadata(1, 'WGS84')")
    for statement in schema_statements():
        connection.execute(statement)
    for table, column, geometry_type in GEOMETRY_COLUMNS:
        connection.execute(
            "SELECT AddGeometryColumn(?, ?, 4326, ?, 'XY')",
            (table, column, geometry_type),
        )
    connection.commit()


def create_spatial_index(
    connection: sqlite3.Connection,
    table: str,
    column: str = "geometry",
) -> None:
    name = f"idx_{table}_{column}"
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ?",
        (name,),
    ).fetchone()
    if exists:
        return
    connection.execute("SELECT CreateSpatialIndex(?, ?)", (table, column))
    connection.commit()


def create_spatial_indexes(
    connection: sqlite3.Connection,
    tables: Iterable[str] | None = None,
) -> None:
    wanted = ("admin_areas", "road_components", "intersections", "anchors")
    if tables is not None:
        wanted = tuple(t for t in wanted if t in set(tables))
    for table in wanted:
        connection.commit()
        create_spatial_index(connection, table)


def point_in_ring(lat: float, lng: float, ring: list[Any]) -> bool:
    inside = False
    previous = ring[-1]
    for current in ring:
        y1, x1 = float(previous[0]), float(previous[1])
        y2, x2 = float(current[0]), float(current[1])
        if ((y1 > lat) != (y2 > lat)) and (
            lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1
        ):
            inside = not inside
        previous = current
    return inside


def point_in_ring_geo(lng: float, lat: float, ring: list[Any]) -> bool:
    inside = False
    previous = ring[-1]
    for current in ring:
        x1, y1 = float(previous[0]), float(previous[1])
        x2, y2 = float(current[0]), float(current[1])
        if ((y1 > lat) != (y2 > lat)) and (
            lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1
        ):
            inside = not inside
        previous = current
    return inside


def point_in_geometry(lat: float, lng: float, geometry: dict[str, Any]) -> bool:
    geometry_type = str(geometry.get("type") or "")
    coordinates = geometry.get("coordinates") or []
    polygons = []
    if geometry_type == "Polygon":
        polygons = [coordinates]
    elif geometry_type == "MultiPolygon":
        polygons = coordinates
    for polygon in polygons:
        if not polygon:
            continue
        outer = polygon[0]
        lngs = [float(point[0]) for point in outer]
        lats = [float(point[1]) for point in outer]
        if not (min(lats) <= lat <= max(lats) and min(lngs) <= lng <= max(lngs)):
            continue
        if not point_in_ring_geo(lng, lat, outer):
            continue
        blocked = False
        for hole in polygon[1:]:
            if point_in_ring_geo(lng, lat, hole):
                blocked = True
                break
        if not blocked:
            return True
    return False


def geometry_bbox(geometry: dict[str, Any]) -> tuple[float, float, float, float] | None:
    geometry_type = str(geometry.get("type") or "")
    coordinates = geometry.get("coordinates") or []
    polygons = []
    if geometry_type == "Polygon":
        polygons = [coordinates]
    elif geometry_type == "MultiPolygon":
        polygons = coordinates
    min_lat = min_lng = float("inf")
    max_lat = max_lng = float("-inf")
    for polygon in polygons:
        for ring in polygon:
            for point in ring:
                lng = float(point[0])
                lat = float(point[1])
                min_lat = min(min_lat, lat)
                max_lat = max(max_lat, lat)
                min_lng = min(min_lng, lng)
                max_lng = max(max_lng, lng)
    if min_lat == float("inf"):
        return None
    return (min_lat, min_lng, max_lat, max_lng)


def load_admin_data(path: str | Path = DEFAULT_ADMIN_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def insert_admin_areas(
    connection: sqlite3.Connection,
    admin_data: dict[str, Any],
) -> dict[str, int]:
    areas = admin_data.get("areas") or []
    code_to_id: dict[str, int] = {}
    pending_parents = []
    for area in areas:
        cursor = connection.execute(
            """
            INSERT INTO admin_areas (
                code, level, name, normalized_name, parent_id,
                valid_from, valid_to, is_current, is_historical,
                source, source_url, license, area_sqkm
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(area["code"]),
                int(area["level"]),
                str(area["name"]),
                normalise(str(area["name"])),
                area.get("validFrom"),
                area.get("validTo"),
                1 if area.get("current") else 0,
                1 if area.get("historical") else 0,
                str(area.get("source") or ""),
                area.get("sourceUrl"),
                area.get("license"),
                area.get("areaSqKm"),
            ),
        )
        area_id = int(cursor.lastrowid)
        code_to_id[str(area["code"])] = area_id
        pending_parents.append((area_id, area.get("parent")))
        geometry = area.get("geometry") or {}
        wkt = polygon_geometry_wkt(geometry)
        connection.execute(
            """
            UPDATE admin_areas
            SET geometry = GeomFromText(?, 4326)
            WHERE id = ?
            """,
            (wkt, area_id),
        )
        aliases = set(area.get("aliases") or [])
        aliases.add(str(area["name"]))
        for alias in aliases:
            alias_text = str(alias).strip()
            normalized = normalise(alias_text)
            if not normalized:
                continue
            kind = "name" if normalized == normalise(str(area["name"])) else "alias"
            connection.execute(
                """
                INSERT OR IGNORE INTO admin_aliases (
                    admin_area_id, alias, normalized_alias, kind
                ) VALUES (?, ?, ?, ?)
                """,
                (area_id, alias_text, normalized, kind),
            )
    for area_id, parent_code in pending_parents:
        if not parent_code:
            continue
        parent_id = code_to_id.get(str(parent_code))
        if parent_id is None:
            continue
        connection.execute(
            "UPDATE admin_areas SET parent_id = ? WHERE id = ?",
            (parent_id, area_id),
        )
    connection.commit()
    return code_to_id


def insert_aliases(
    connection: sqlite3.Connection,
    entity_type: str,
    entity_id: int,
    aliases: Iterable[str],
    canonical: str,
) -> None:
    seen = set()
    canonical_key = normalise(canonical)
    for alias in aliases:
        text = str(alias or "").strip()
        key = normalise(text)
        if not key or key in seen:
            continue
        seen.add(key)
        quality = "canonical" if key == canonical_key else "alias"
        connection.execute(
            """
            INSERT OR IGNORE INTO aliases (
                entity_type, entity_id, alias, normalized_alias, quality
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (entity_type, entity_id, text, key, quality),
        )
    if canonical_key and canonical_key not in seen:
        connection.execute(
            """
            INSERT OR IGNORE INTO aliases (
                entity_type, entity_id, alias, normalized_alias, quality
            ) VALUES (?, ?, ?, ?, 'canonical')
            """,
            (entity_type, entity_id, canonical, canonical_key),
        )


def insert_road(
    connection: sqlite3.Connection,
    road: dict[str, Any],
    components: list[dict[str, Any]],
) -> tuple[int, list[int]]:
    normalized_name = road.get("normalized_name") or normalise(road["name"])
    entity_id = str(road.get("entity_id") or "").strip()
    if not entity_id:
        entity_id = stable_entity_id(
            "road",
            road.get("base_name") or normalized_name,
            road.get("admin_area_id"),
            road.get("kind") or "road",
        )
    cursor = connection.execute(
        """
        INSERT INTO roads (
            entity_id, osm_type, osm_id, name, normalized_name, base_name, kind,
            priority, generic, ambiguous, manual, in_hcmc, admin_area_id,
            component_span_meters, traffic_relevant, highway_class
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_id,
            road.get("osm_type"),
            road.get("osm_id"),
            road["name"],
            normalized_name,
            road.get("base_name") or normalized_name,
            road.get("kind") or "road",
            int(road.get("priority") or KIND_PRIORITY.get(road.get("kind"), 70)),
            1 if road.get("generic") else 0,
            1 if road.get("ambiguous") else 0,
            1 if road.get("manual") else 0,
            1 if road.get("in_hcmc", True) else 0,
            road.get("admin_area_id"),
            float(road.get("component_span_meters") or 0),
            1 if road.get("traffic_relevant", True) else 0,
            road.get("highway_class"),
        ),
    )
    road_id = int(cursor.lastrowid)
    component_ids = []
    for seq, component in enumerate(components):
        component_key = str(component.get("component_id") or component_entity_id(entity_id, seq))
        component_traffic = (
            component.get("traffic_relevant")
            if component.get("traffic_relevant") is not None
            else road.get("traffic_relevant", True)
        )
        cursor = connection.execute(
            """
            INSERT INTO road_components (
                component_id, road_id, seq, representative_lat, representative_lng,
                primary_admin_area_id, length_m, point_count,
                traffic_relevant, highway_class, bridge, tunnel, layer, oneway
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                component_key,
                road_id,
                seq,
                float(component["representative_lat"]),
                float(component["representative_lng"]),
                component.get("primary_admin_area_id"),
                float(component.get("length_m") or 0),
                int(component.get("point_count") or 0),
                1 if component_traffic else 0,
                component.get("highway_class") or road.get("highway_class"),
                1 if component.get("bridge") else 0,
                1 if component.get("tunnel") else 0,
                int(component.get("layer") or 0),
                1 if component.get("oneway") else 0,
            ),
        )
        component_id = int(cursor.lastrowid)
        wkt = component.get("geometry_wkt")
        if not wkt:
            point = component.get("point")
            if point is not None:
                wkt = point_geometry_wkt(float(point[0]), float(point[1]))
            else:
                wkt = line_geometry_wkt(component["points"])
        connection.execute(
            """
            UPDATE road_components
            SET geometry = GeomFromText(?, 4326)
            WHERE id = ?
            """,
            (wkt, component_id),
        )
        component_ids.append(component_id)
    insert_aliases(
        connection,
        "road",
        road_id,
        road.get("aliases") or [road["name"]],
        road["name"],
    )
    return road_id, component_ids


def insert_anchor(
    connection: sqlite3.Connection,
    anchor: dict[str, Any],
) -> int:
    normalized_name = anchor.get("normalized_name") or normalise(anchor["name"])
    entity_id = str(anchor.get("entity_id") or "").strip()
    if not entity_id:
        entity_id = stable_entity_id(
            "anchor",
            normalized_name,
            anchor.get("kind") or "landmark",
            anchor.get("osm_type") or "",
            anchor.get("osm_id") or "",
            round(float(anchor["lat"]), 5),
            round(float(anchor["lng"]), 5),
        )
    cursor = connection.execute(
        """
        INSERT INTO anchors (
            entity_id, osm_type, osm_id, name, normalized_name, kind, priority,
            lat, lng, generic, manual, in_hcmc,
            primary_admin_area_id, historical_admin_area_id,
            traffic_relevant, highway_class, poi_class
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_id,
            anchor.get("osm_type"),
            anchor.get("osm_id"),
            anchor["name"],
            normalized_name,
            anchor.get("kind") or "landmark",
            int(anchor.get("priority") or KIND_PRIORITY.get(anchor.get("kind"), 50)),
            float(anchor["lat"]),
            float(anchor["lng"]),
            1 if anchor.get("generic") else 0,
            1 if anchor.get("manual") else 0,
            1 if anchor.get("in_hcmc", True) else 0,
            anchor.get("primary_admin_area_id"),
            anchor.get("historical_admin_area_id"),
            1 if anchor.get("traffic_relevant", True) else 0,
            anchor.get("highway_class"),
            anchor.get("poi_class") or anchor.get("poiClass"),
        ),
    )
    anchor_id = int(cursor.lastrowid)
    connection.execute(
        """
        UPDATE anchors
        SET geometry = GeomFromText(?, 4326)
        WHERE id = ?
        """,
        (point_geometry_wkt(float(anchor["lat"]), float(anchor["lng"])), anchor_id),
    )
    insert_aliases(
        connection,
        "anchor",
        anchor_id,
        anchor.get("aliases") or [anchor["name"]],
        anchor["name"],
    )
    return anchor_id


def insert_intersection(
    connection: sqlite3.Connection,
    intersection: dict[str, Any],
    road_names: Iterable[str] = (),
) -> int:
    name = intersection.get("name")
    normalized_name = normalise(name) if name else None
    entity_id = str(intersection.get("entity_id") or "").strip()
    if not entity_id:
        if intersection.get("osm_node_id") is not None:
            entity_id = stable_entity_id(
                "intersection",
                "osm",
                int(intersection["osm_node_id"]),
            )
        else:
            entity_id = stable_entity_id(
                "intersection",
                normalized_name or "",
                round(float(intersection["lat"]), 5),
                round(float(intersection["lng"]), 5),
            )
    cursor = connection.execute(
        """
        INSERT INTO intersections (
            entity_id, osm_node_id, name, normalized_name, lat, lng, kind, generic,
            manual, primary_admin_area_id, historical_admin_area_id, derived
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_id,
            intersection.get("osm_node_id"),
            name,
            normalized_name,
            float(intersection["lat"]),
            float(intersection["lng"]),
            intersection.get("kind") or "junction",
            1 if intersection.get("generic") else 0,
            1 if intersection.get("manual") else 0,
            intersection.get("primary_admin_area_id"),
            intersection.get("historical_admin_area_id"),
            1 if intersection.get("derived") else 0,
        ),
    )
    intersection_id = int(cursor.lastrowid)
    connection.execute(
        """
        UPDATE intersections
        SET geometry = GeomFromText(?, 4326)
        WHERE id = ?
        """,
        (
            point_geometry_wkt(
                float(intersection["lat"]),
                float(intersection["lng"]),
            ),
            intersection_id,
        ),
    )
    if name:
        insert_aliases(
            connection,
            "intersection",
            intersection_id,
            intersection.get("aliases") or [name],
            name,
        )
    for road_name in sorted(set(str(value) for value in road_names if value)):
        connection.execute(
            """
            INSERT OR IGNORE INTO intersection_roads (
                intersection_id, road_id, road_name
            ) VALUES (?, NULL, ?)
            """,
            (intersection_id, road_name),
        )
    return intersection_id


def refresh_alias_statistics(connection: sqlite3.Connection) -> None:
    entity_signatures = set()
    for table, entity_type in (
        ("roads", "road"),
        ("anchors", "anchor"),
        ("intersections", "intersection"),
    ):
        for row in connection.execute(
            f"SELECT id FROM {table}"
        ).fetchall():
            entity_signatures.add((entity_type, int(row[0])))
    total_entities = max(1, len(entity_signatures))
    collision_rows = connection.execute(
        """
        SELECT normalized_alias,
               COUNT(DISTINCT entity_type || ':' || entity_id) AS total
        FROM aliases
        GROUP BY normalized_alias
        """
    ).fetchall()
    updates = []
    for row in collision_rows:
        alias = str(row[0])
        document_frequency = max(1, int(row[1]))
        collision_count = max(0, document_frequency - 1)
        idf_weight = round(
            math.log(1.0 + total_entities / float(1 + document_frequency)),
            6,
        )
        updates.append(
            (
                collision_count,
                document_frequency,
                max(0.0, idf_weight),
                alias,
            )
        )
    connection.executemany(
        """
        UPDATE aliases
        SET collision_count = ?, document_frequency = ?, idf_weight = ?
        WHERE normalized_alias = ?
        """,
        updates,
    )


def populate_road_topology(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        UPDATE intersection_roads
        SET road_id = (
            SELECT r.id FROM roads r
            WHERE r.normalized_name = intersection_roads.road_name
            ORDER BY r.id LIMIT 1
        )
        WHERE road_id IS NULL
        """
    )
    connection.execute("DELETE FROM road_topology")
    rows = connection.execute(
        """
        SELECT i.id AS intersection_id, i.osm_node_id, i.lat, i.lng,
               ir.road_id AS road_id
        FROM intersections i
        JOIN intersection_roads ir ON ir.intersection_id = i.id
        WHERE ir.road_id IS NOT NULL
        ORDER BY i.id, ir.road_id
        """
    ).fetchall()
    by_intersection: dict[int, list[Any]] = {}
    for row in rows:
        by_intersection.setdefault(int(row["intersection_id"]), []).append(row)
    edges = []
    for intersection_id, group in by_intersection.items():
        road_ids = sorted({int(row["road_id"]) for row in group})
        for index, left in enumerate(road_ids):
            for right in road_ids[index + 1:]:
                if left == right:
                    continue
                edges.append((
                    left,
                    right,
                    intersection_id,
                    group[0]["osm_node_id"],
                    float(group[0]["lat"]),
                    float(group[0]["lng"]),
                ))
    connection.executemany(
        """
        INSERT OR IGNORE INTO road_topology (
            road_a_id, road_b_id, intersection_id, osm_node_id, lat, lng
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        edges,
    )


def finalize_database(
    connection: sqlite3.Connection,
    metadata: dict[str, Any] | None = None,
) -> dict[str, str]:
    values = {
        "schema_version": str(SCHEMA_VERSION),
        "spatialite_version": str(
            connection.execute("SELECT spatialite_version()").fetchone()[0]
        ),
        "srid": "4326",
        "engine": "sqlite+spatialite",
    }
    for key, value in (metadata or {}).items():
        if value is None:
            continue
        values[str(key)] = str(value)
    for key, value in values.items():
        connection.execute(
            """
            INSERT INTO schema_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
    for row in connection.execute(
        "SELECT id, normalized_name, base_name, admin_area_id, kind FROM roads WHERE entity_id = ''"
    ).fetchall():
        connection.execute(
            "UPDATE roads SET entity_id = ? WHERE id = ?",
            (
                stable_entity_id(
                    "road",
                    row["base_name"] or row["normalized_name"],
                    row["admin_area_id"],
                    row["kind"],
                ),
                int(row["id"]),
            ),
        )
    for row in connection.execute(
        "SELECT rc.id, r.entity_id, rc.seq FROM road_components rc JOIN roads r ON r.id = rc.road_id WHERE rc.component_id = ''"
    ).fetchall():
        connection.execute(
            "UPDATE road_components SET component_id = ? WHERE id = ?",
            (component_entity_id(str(row["entity_id"]), int(row["seq"])), int(row["id"])),
        )
    for row in connection.execute(
        "SELECT id, normalized_name, kind, lat, lng, osm_type, osm_id FROM anchors WHERE entity_id = ''"
    ).fetchall():
        connection.execute(
            "UPDATE anchors SET entity_id = ? WHERE id = ?",
            (
                stable_entity_id(
                    "anchor",
                    row["normalized_name"],
                    row["kind"],
                    row["osm_type"] or "",
                    row["osm_id"] or "",
                    round(float(row["lat"]), 5),
                    round(float(row["lng"]), 5),
                ),
                int(row["id"]),
            ),
        )
    for row in connection.execute(
        "SELECT id, osm_node_id, normalized_name, lat, lng FROM intersections WHERE entity_id = ''"
    ).fetchall():
        if row["osm_node_id"] is not None:
            key = stable_entity_id("intersection", "osm", int(row["osm_node_id"]))
        else:
            key = stable_entity_id(
                "intersection",
                row["normalized_name"] or "",
                round(float(row["lat"]), 5),
                round(float(row["lng"]), 5),
            )
        connection.execute(
            "UPDATE intersections SET entity_id = ? WHERE id = ?",
            (key, int(row["id"])),
        )
    refresh_alias_statistics(connection)
    populate_road_topology(connection)
    for table in (
        "admin_areas",
        "admin_aliases",
        "roads",
        "road_components",
        "road_topology",
        "intersections",
        "anchors",
        "aliases",
    ):
        count = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        connection.execute(
            """
            INSERT INTO schema_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (f"count_{table}", str(count)),
        )
    connection.commit()
    connection.execute("ANALYZE")
    connection.commit()
    return values


def database_meta(connection: sqlite3.Connection) -> dict[str, str]:
    return {
        str(row["key"]): str(row["value"])
        for row in connection.execute("SELECT key, value FROM schema_meta")
    }


def passage_key(value: str) -> str:
    text = normalise(value)
    for prefix in GENERIC_ADMIN_PREFIXES:
        if text.startswith(f"{prefix} "):
            candidate = text[len(prefix) + 1:]
            if len(candidate) >= 2:
                return candidate
    return text


def _line_distance_meters(
    lat: float,
    lng: float,
    line: list[tuple[float, float]],
) -> float:
    if not line:
        return float("inf")
    if len(line) == 1:
        return haversine_meters(lat, lng, line[0][0], line[0][1])
    best = float("inf")
    for index in range(len(line) - 1):
        lat1, lng1 = line[index]
        lat2, lng2 = line[index + 1]
        mean_lat = math.radians((lat + lat1 + lat2) / 3.0)
        meters_lat = 111320.0
        meters_lng = 111320.0 * math.cos(mean_lat)
        px = (lng - lng1) * meters_lng
        py = (lat - lat1) * meters_lat
        sx = (lng2 - lng1) * meters_lng
        sy = (lat2 - lat1) * meters_lat
        denominator = sx * sx + sy * sy
        t = 0.0
        if denominator > 0.0:
            t = max(0.0, min(1.0, (px * sx + py * sy) / denominator))
        point_lat = lat1 + t * (lat2 - lat1)
        point_lng = lng1 + t * (lng2 - lng1)
        best = min(
            best,
            haversine_meters(lat, lng, point_lat, point_lng),
        )
    return best


def _normalised_ngrams(text: str, max_words: int = 10) -> list[str]:
    words = normalise(text).split()
    values = []
    seen = set()
    for start in range(len(words)):
        for end in range(start + 1, min(len(words), start + max_words) + 1):
            phrase = " ".join(words[start:end])
            if len(phrase) < 4 or phrase in seen:
                continue
            seen.add(phrase)
            values.append(phrase)
    return values


class GazetteerDB:
    def __init__(
        self,
        path: str,
        bounds: tuple[float, float, float, float] = HCMC_BOUNDS,
        cache_size: int = 512,
    ) -> None:
        self.path = str(path)
        self.bounds = bounds
        self._lock = threading.RLock()
        self._connection = connect(
            path,
            readonly=True,
            immutable=True,
            check_same_thread=False,
        )
        self._meta = database_meta(self._connection)
        try:
            self._schema_version = int(self._meta.get("schema_version") or 0)
        except ValueError:
            self._schema_version = 0
        if self._schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise SchemaError(
                f"unsupported spatialite schema: {self._meta.get('schema_version')}"
            )
        self._column_cache: dict[str, set[str]] = {}
        self._entry_cache: OrderedDict[str, GazetteerEntry] = OrderedDict()
        self._cache_size = max(16, int(cache_size))
        self._admin_cache: list[dict[str, Any]] | None = None
        self._alias_fallback: list[tuple[str, str, str, str]] | None = None
        self._admin_id_codes: dict[int, str] | None = None
        self._fuzzy_index_ready = False
        self._fuzzy_by_alias: dict[str, list[dict[str, Any]]] = {}
        self._fuzzy_alias_list: list[str] = []
        self._fuzzy_phonetic_keys: list[str] = []
        self._fuzzy_phonetic_aliases: dict[str, list[str]] = {}
        self._fuzzy_token_index: dict[str, set[str]] | None = None
        self._fuzzy_cache: OrderedDict[tuple[str, int], list[GazetteerMatch]] = OrderedDict()

    @property
    def schema_version(self) -> int:
        return self._schema_version

    def _columns(self, table: str) -> set[str]:
        cached = self._column_cache.get(table)
        if cached is None:
            cached = {
                str(row["name"])
                for row in self._fetchall(f"PRAGMA table_info({table})")
            }
            self._column_cache[table] = cached
        return cached

    def _column_expr(self, table: str, column: str, fallback: str) -> str:
        if column in self._columns(table):
            return column
        return f"{fallback} AS {column}"

    @property
    def meta(self) -> dict[str, str]:
        return dict(self._meta)

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> "GazetteerDB":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def _fetchone(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            return self._connection.execute(sql, params).fetchone()

    def _fetchall(self, sql: str, params: tuple[Any, ...] = ()):
        with self._lock:
            return self._connection.execute(sql, params).fetchall()

    def counts(self) -> dict[str, int]:
        result = {}
        tables = [
            "admin_areas",
            "roads",
            "road_components",
            "intersections",
            "anchors",
            "aliases",
        ]
        if "road_topology" in self._table_names():
            tables.append("road_topology")
        for table in tables:
            row = self._fetchone(f"SELECT COUNT(*) AS count FROM {table}")
            result[table] = int(row["count"] if row else 0)
        return result

    def _table_names(self) -> set[str]:
        if not hasattr(self, "_table_cache"):
            self._table_cache = {
                str(row["name"])
                for row in self._fetchall(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        return self._table_cache

    def _remember(self, key: str, entry: GazetteerEntry) -> GazetteerEntry:
        self._entry_cache[key] = entry
        self._entry_cache.move_to_end(key)
        while len(self._entry_cache) > self._cache_size:
            self._entry_cache.popitem(last=False)
        return entry

    def _admin_codes(self) -> dict[int, str]:
        if self._admin_id_codes is None:
            self._admin_id_codes = {
                int(row["id"]): str(row["code"])
                for row in self._fetchall("SELECT id, code FROM admin_areas")
            }
        return self._admin_id_codes

    def admin_areas(self) -> list[dict[str, Any]]:
        if self._admin_cache is None:
            rows = self._fetchall(
                """
                SELECT id, code, level, name, normalized_name, parent_id,
                       valid_from, valid_to, is_current, is_historical,
                       source, source_url, license, area_sqkm
                FROM admin_areas
                ORDER BY level, is_historical, name
                """
            )
            aliases: dict[int, list[str]] = {}
            for row in self._fetchall(
                """
                SELECT admin_area_id, alias, normalized_alias
                FROM admin_aliases
                ORDER BY admin_area_id, id
                """
            ):
                aliases.setdefault(int(row["admin_area_id"]), []).append(
                    str(row["alias"])
                )
            self._admin_cache = []
            for row in rows:
                item = dict(row)
                item["is_current"] = bool(item["is_current"])
                item["is_historical"] = bool(item["is_historical"])
                item["aliases"] = aliases.get(int(row["id"]), [])
                self._admin_cache.append(item)
        return self._admin_cache

    def admin_matches(self, text: str) -> list[dict[str, Any]]:
        wanted = passage_key(text)
        tokens = normalise(text).split()
        candidates = {wanted} if wanted else set()
        for start in range(len(tokens)):
            for end in range(start + 1, len(tokens) + 1):
                phrase = " ".join(tokens[start:end])
                candidates.add(phrase)
                stripped = passage_key(phrase)
                if stripped:
                    candidates.add(stripped)
        if not candidates:
            return []
        placeholders = ",".join("?" for _ in candidates)
        rows = self._fetchall(
            f"""
            SELECT DISTINCT aa.*
            FROM admin_aliases aa
            JOIN admin_areas a ON a.id = aa.admin_area_id
            WHERE aa.normalized_alias IN ({placeholders})
            """,
            tuple(sorted(candidates)),
        )
        matched_ids = {int(row["admin_area_id"]) for row in rows}
        return [
            item for item in self.admin_areas()
            if int(item["id"]) in matched_ids
        ]

    def admin_lookup(self, text: str) -> list[dict[str, Any]]:
        return self.admin_matches(text)

    def admin_for_point(self, lat: float, lng: float) -> int | None:
        row = self._fetchone(
            """
            SELECT a.id
            FROM admin_areas a
            WHERE a.level = 2 AND a.is_current = 1
              AND ST_Contains(
                a.geometry,
                GeomFromText(?, 4326)
              )
            LIMIT 1
            """,
            (point_geometry_wkt(lat, lng),),
        )
        return int(row["id"]) if row else None

    def ward_names(self) -> set[str]:
        names = {
            str(row["normalized_name"])
            for row in self._fetchall(
                "SELECT normalized_name FROM admin_areas WHERE level = 2"
            )
        }
        names.update(
            str(row["normalized_name"])
            for row in self._fetchall(
                "SELECT DISTINCT normalized_name FROM anchors WHERE kind = 'ward'"
            )
        )
        return names

    def entry_count(self) -> int:
        row = self._fetchone(
            """
            SELECT
              (SELECT COUNT(*) FROM roads) +
              (SELECT COUNT(*) FROM anchors) +
              (SELECT COUNT(*) FROM intersections WHERE name IS NOT NULL)
            AS total
            """
        )
        return int(row["total"] if row else 0)

    def summary(self) -> dict[str, Any]:
        return {
            "pipeline": "spatialite",
            "format": "spatialite",
            "schemaVersion": int(self._meta.get("schema_version") or 0),
            "spatialiteVersion": self._meta.get("spatialite_version"),
            "builtAt": self._meta.get("built_at"),
            "adminVersion": self._meta.get("admin_version"),
            "scope": self._meta.get("scope"),
            "counts": self.counts(),
            "entries": self.entry_count(),
        }

    @property
    def entries(self) -> list[GazetteerEntry]:
        result = []
        for row in self._fetchall(
            "SELECT DISTINCT normalized_name FROM roads ORDER BY normalized_name"
        ):
            normalized = str(row["normalized_name"])
            if normalized:
                entry = self.entry_for_normalized(normalized)
                if entry is not None:
                    result.append(entry)
        for row in self._fetchall(
            "SELECT DISTINCT normalized_name FROM anchors ORDER BY normalized_name"
        ):
            normalized = str(row["normalized_name"])
            if normalized:
                entry = self.entry_for_normalized(normalized)
                if entry is not None and entry not in result:
                    result.append(entry)
        return result

    def _component_admin_codes(self, component_id: int) -> tuple[str, ...]:
        rows = self._fetchall(
            """
            SELECT a.code, a.level, a.is_historical
            FROM road_component_admin_areas rca
            JOIN admin_areas a ON a.id = rca.admin_area_id
            WHERE rca.component_id = ?
            ORDER BY a.is_historical, a.level, a.code
            """,
            (component_id,),
        )
        codes = []
        for row in rows:
            code = str(row["code"])
            if code not in codes:
                codes.append(code)
        return tuple(codes)

    def entry_for_normalized(
        self,
        normalized_name: str,
        alias_hint: str | None = None,
    ) -> GazetteerEntry | None:
        normalized = normalise(normalized_name)
        if not normalized:
            return None
        cached = self._entry_cache.get(normalized)
        if cached is not None:
            self._entry_cache.move_to_end(normalized)
            if alias_hint is None or alias_hint in cached.aliases:
                return cached
        road_entity = self._column_expr("roads", "entity_id", "''")
        road_traffic = self._column_expr("roads", "traffic_relevant", "1")
        road_highway = self._column_expr("roads", "highway_class", "NULL")
        road_rows = self._fetchall(
            f"""
            SELECT id, {road_entity}, name, kind, priority, generic, ambiguous, manual,
                   in_hcmc, admin_area_id, component_span_meters,
                   {road_traffic}, {road_highway}
            FROM roads
            WHERE normalized_name = ?
            ORDER BY priority DESC, manual DESC, id
            """,
            (normalized,),
        )
        anchor_entity = self._column_expr("anchors", "entity_id", "''")
        anchor_traffic = self._column_expr("anchors", "traffic_relevant", "1")
        anchor_highway = self._column_expr("anchors", "highway_class", "NULL")
        anchor_rows = self._fetchall(
            f"""
            SELECT id, {anchor_entity}, name, kind, priority, lat, lng, generic, manual,
                   in_hcmc, primary_admin_area_id, historical_admin_area_id,
                   {anchor_traffic}, {anchor_highway}
            FROM anchors
            WHERE normalized_name = ?
            ORDER BY priority DESC, manual DESC, id
            """,
            (normalized,),
        )
        intersection_entity = self._column_expr(
            "intersections",
            "entity_id",
            "''",
        )
        intersection_rows = self._fetchall(
            f"""
            SELECT id, {intersection_entity}, name, lat, lng, kind, generic, manual,
                   primary_admin_area_id, historical_admin_area_id
            FROM intersections
            WHERE normalized_name = ?
            ORDER BY manual DESC, id
            """,
            (normalized,),
        )
        if not road_rows and not anchor_rows and not intersection_rows:
            return None
        admin_codes_map = self._admin_codes()
        components: list[tuple[tuple[float, float], ...]] = []
        component_admin_codes: list[tuple[str, ...]] = []
        component_admin_ids: list[int] = []
        entity_ids: list[str] = []
        component_ids: list[str] = []
        component_scopes: list[tuple[str, ...]] = []
        aliases: set[str] = {normalized}
        names: list[tuple[int, bool, str]] = []
        kinds: list[tuple[int, bool, str]] = []
        generic = False
        manual = False
        in_hcmc = True
        traffic_relevant = any(bool(row["traffic_relevant"]) for row in road_rows) if road_rows else True
        ambiguous = len(road_rows) > 1
        span = 0.0
        for row in road_rows:
            if not bool(row["traffic_relevant"]):
                continue
            road_id = int(row["id"])
            road_entity_id = str(row["entity_id"] or "").strip() or f"road:{road_id}"
            generic = generic or bool(row["generic"])
            manual = manual or bool(row["manual"])
            in_hcmc = in_hcmc and bool(row["in_hcmc"])
            ambiguous = ambiguous or bool(row["ambiguous"])
            span = max(span, float(row["component_span_meters"] or 0))
            scope_code = admin_codes_map.get(int(row["admin_area_id"])) if row["admin_area_id"] is not None else None
            road_scope = (str(scope_code),) if scope_code else ()
            kind = str(row["kind"])
            priority = int(row["priority"] or KIND_PRIORITY.get(kind, 70))
            names.append((priority, bool(row["manual"]), str(row["name"])))
            kinds.append((priority, bool(row["manual"]), kind))
            for alias_row in self._fetchall(
                "SELECT alias FROM aliases WHERE entity_type = 'road' AND entity_id = ?",
                (road_id,),
            ):
                alias_key = normalise(str(alias_row["alias"]))
                if alias_key:
                    aliases.add(alias_key)
            component_entity = self._column_expr(
                "road_components",
                "component_id",
                "''",
            )
            component_rows = self._fetchall(
                f"""
                SELECT id, {component_entity}, ASGeoJSON(geometry) AS geojson,
                       primary_admin_area_id
                FROM road_components
                WHERE road_id = ?
                ORDER BY seq, id
                """,
                (road_id,),
            )
            for component_row in component_rows:
                component_id = int(component_row["id"])
                component_entity_id = (
                    str(component_row["component_id"] or "").strip()
                    or f"{road_entity_id}:c{component_id}"
                )
                lines, point = geojson_to_lines(
                    json.loads(str(component_row["geojson"]))
                )
                codes = list(self._component_admin_codes(component_id))
                primary_id = component_row["primary_admin_area_id"]
                if primary_id is not None and not codes:
                    code = admin_codes_map.get(int(primary_id))
                    if code:
                        codes.append(code)
                if lines:
                    for line in lines:
                        if len(line) >= 2:
                            components.append(tuple(line))
                            component_admin_codes.append(tuple(codes))
                            component_admin_ids.append(
                                int(primary_id) if primary_id is not None else 0
                            )
                            entity_ids.append(road_entity_id)
                            component_ids.append(component_entity_id)
                            component_scopes.append(road_scope)
                elif point is not None:
                    components.append((point,))
                    component_admin_codes.append(tuple(codes))
                    component_admin_ids.append(
                        int(primary_id) if primary_id is not None else 0
                    )
                    entity_ids.append(road_entity_id)
                    component_ids.append(component_entity_id)
                    component_scopes.append(road_scope)
        if road_rows and not traffic_relevant:
            return None
        for row in anchor_rows:
            anchor_id = int(row["id"])
            anchor_entity_id = str(row["entity_id"] or "").strip() or f"anchor:{anchor_id}"
            generic = generic or bool(row["generic"])
            manual = manual or bool(row["manual"])
            in_hcmc = in_hcmc and bool(row["in_hcmc"])
            kind = str(row["kind"])
            priority = int(row["priority"] or KIND_PRIORITY.get(kind, 50))
            names.append((priority, bool(row["manual"]), str(row["name"])))
            kinds.append((priority, bool(row["manual"]), kind))
            aliases.add(normalise(str(row["name"])))
            for alias_row in self._fetchall(
                "SELECT alias FROM aliases WHERE entity_type = 'anchor' AND entity_id = ?",
                (anchor_id,),
            ):
                alias_key = normalise(str(alias_row["alias"]))
                if alias_key:
                    aliases.add(alias_key)
            components.append(((float(row["lat"]), float(row["lng"])),))
            anchor_scope_code = admin_codes_map.get(
                int(row["historical_admin_area_id"])
                if row["historical_admin_area_id"] is not None
                else int(row["primary_admin_area_id"])
            ) if (row["historical_admin_area_id"] is not None or row["primary_admin_area_id"] is not None) else None
            codes = []
            for admin_id in (
                row["primary_admin_area_id"],
                row["historical_admin_area_id"],
            ):
                if admin_id is not None:
                    code = admin_codes_map.get(int(admin_id))
                    if code and code not in codes:
                        codes.append(code)
            component_admin_codes.append(tuple(codes))
            component_admin_ids.append(
                int(row["primary_admin_area_id"])
                if row["primary_admin_area_id"] is not None
                else 0
            )
            entity_ids.append(anchor_entity_id)
            component_ids.append(anchor_entity_id)
            component_scopes.append((str(anchor_scope_code),) if anchor_scope_code else ())
        for row in intersection_rows:
            intersection_id = int(row["id"])
            intersection_entity_id = (
                str(row["entity_id"] or "").strip()
                or f"intersection:{intersection_id}"
            )
            generic = generic or bool(row["generic"])
            manual = manual or bool(row["manual"])
            kind = str(row["kind"])
            names.append((KIND_PRIORITY.get(kind, 80), bool(row["manual"]), str(row["name"])))
            kinds.append((KIND_PRIORITY.get(kind, 80), bool(row["manual"]), kind))
            if row["name"]:
                aliases.add(normalise(str(row["name"])))
            for alias_row in self._fetchall(
                "SELECT alias FROM aliases WHERE entity_type = 'intersection' AND entity_id = ?",
                (intersection_id,),
            ):
                alias_key = normalise(str(alias_row["alias"]))
                if alias_key:
                    aliases.add(alias_key)
            components.append(((float(row["lat"]), float(row["lng"])),))
            primary_id = row["primary_admin_area_id"]
            intersection_scope_code = admin_codes_map.get(
                int(row["historical_admin_area_id"])
                if row["historical_admin_area_id"] is not None
                else int(primary_id)
            ) if (row["historical_admin_area_id"] is not None or primary_id is not None) else None
            codes = []
            for admin_id in (
                primary_id,
                row["historical_admin_area_id"]
                if "historical_admin_area_id" in row.keys()
                else None,
            ):
                if admin_id is not None:
                    code = admin_codes_map.get(int(admin_id))
                    if code and code not in codes:
                        codes.append(code)
            component_admin_codes.append(tuple(codes))
            component_admin_ids.append(
                int(primary_id) if primary_id is not None else 0
            )
            entity_ids.append(intersection_entity_id)
            component_ids.append(intersection_entity_id)
            component_scopes.append((str(intersection_scope_code),) if intersection_scope_code else ())
        if not components:
            return None
        best_name = sorted(
            names,
            key=lambda item: (
                -item[0],
                -int(item[1]),
                0 if any(ord(char) > 127 for char in item[2]) else 1,
                item[2],
            ),
        )[0][2]
        best_kind = sorted(
            kinds,
            key=lambda item: (-item[0], -int(item[1]), item[2]),
        )[0][2]
        if generic:
            ambiguous = True
        if len(components) > 1 and span > AMBIGUOUS_SPAN_METERS:
            ambiguous = True
        if alias_hint is not None:
            aliases.add(normalise(alias_hint))
        points = tuple(point for component in components for point in component)
        if len(components) == 1:
            lat = sum(point[0] for point in points) / len(points)
            lng = sum(point[1] for point in points) / len(points)
        else:
            lat = sum(point[0] for point in components[0]) / len(components[0])
            lng = sum(point[1] for point in components[0]) / len(components[0])
        entry = GazetteerEntry(
            name=best_name,
            aliases=tuple(sorted(aliases)),
            lat=lat,
            lng=lng,
            kind=best_kind,
            points=points,
            components=tuple(components),
            ambiguous=ambiguous,
            generic=generic,
            in_hcmc=in_hcmc,
            manual=manual,
            admin_ids=tuple(component_admin_ids),
            admin_codes=tuple(component_admin_codes),
            span_meters=span,
            entity_ids=tuple(entity_ids),
            component_ids=tuple(component_ids),
            component_scopes=tuple(component_scopes),
            traffic_relevant=traffic_relevant,
        )
        return self._remember(normalized, entry)

    def lookup_normalized(self, text: str) -> GazetteerEntry | None:
        variants = search_variants(text)
        if not variants:
            return None
        candidates: list[str] = []
        for variant in variants:
            if variant not in candidates:
                candidates.append(variant)
            stripped = passage_key(variant)
            if stripped and stripped not in candidates:
                candidates.append(stripped)
        for candidate in candidates:
            entry = self.entry_for_normalized(candidate)
            if entry is not None:
                return entry
        placeholders = ",".join("?" for _ in candidates)
        rows = self._fetchall(
            f"""
            SELECT entity_type, entity_id
            FROM aliases
            WHERE normalized_alias IN ({placeholders})
            """,
            tuple(candidates),
        )
        names = set()
        for row in rows:
            normalized = self._normalized_for_entity(
                str(row["entity_type"]),
                int(row["entity_id"]),
            )
            if normalized:
                names.add(normalized)
        if len(names) == 1:
            entry = self.entry_for_normalized(next(iter(names)))
            if entry is not None:
                return entry
        return None

    def entry_for_entity_id(
        self,
        entity_id: str,
        alias_hint: str | None = None,
    ) -> GazetteerEntry | None:
        key = str(entity_id or "").strip()
        if not key or ":" not in key:
            return None
        if "entity_id" not in self._columns("roads"):
            return None
        row = self._fetchone(
            "SELECT normalized_name FROM roads WHERE entity_id = ?",
            (key,),
        )
        if row is not None:
            entry = self.entry_for_normalized(
                str(row["normalized_name"]),
                alias_hint,
            )
            if entry is not None and key in entry.entity_ids:
                return entry
        if "entity_id" in self._columns("anchors"):
            row = self._fetchone(
                "SELECT normalized_name FROM anchors WHERE entity_id = ?",
                (key,),
            )
            if row is not None:
                entry = self.entry_for_normalized(
                    str(row["normalized_name"]),
                    alias_hint,
                )
                if entry is not None and key in entry.entity_ids:
                    return entry
        if "entity_id" in self._columns("intersections"):
            row = self._fetchone(
                "SELECT normalized_name FROM intersections WHERE entity_id = ?",
                (key,),
            )
            if row is not None and row["normalized_name"]:
                entry = self.entry_for_normalized(
                    str(row["normalized_name"]),
                    alias_hint,
                )
                if entry is not None and key in entry.entity_ids:
                    return entry
        return None

    def topology_links(self, entity_id: str) -> list[dict[str, Any]]:
        if "road_topology" not in self._table_names():
            return []
        if "entity_id" not in self._columns("roads"):
            return []
        rows = self._fetchall(
            """
            SELECT t.road_a_id, t.road_b_id, t.intersection_id,
                   t.osm_node_id, t.lat, t.lng,
                   a.entity_id AS road_a_entity_id,
                   b.entity_id AS road_b_entity_id
            FROM road_topology t
            JOIN roads a ON a.id = t.road_a_id
            JOIN roads b ON b.id = t.road_b_id
            WHERE a.entity_id = ? OR b.entity_id = ?
            ORDER BY t.id
            """,
            (entity_id, entity_id),
        )
        return [dict(row) for row in rows]

    def nearest_road_components(
        self,
        lat: float,
        lng: float,
        limit: int = 12,
        max_meters: float = 1500.0,
    ) -> list[dict[str, Any]]:
        if "geometry" not in self._columns("road_components"):
            return []
        delta_lat = max(0.0001, float(max_meters) / 111320.0)
        delta_lng = max(
            0.0001,
            float(max_meters) / (111320.0 * max(0.1, math.cos(math.radians(lat)))),
        )
        min_lat = lat - delta_lat
        max_lat = lat + delta_lat
        min_lng = lng - delta_lng
        max_lng = lng + delta_lng
        rows = self._fetchall(
            """
            SELECT rc.id AS component_id_row, rc.component_id, rc.seq,
                   rc.representative_lat, rc.representative_lng,
                   rc.primary_admin_area_id,
                   ASGeoJSON(rc.geometry) AS geojson,
                   r.id AS road_id, r.entity_id, r.name, r.kind,
                   r.normalized_name, r.admin_area_id
            FROM road_components rc
            JOIN roads r ON r.id = rc.road_id
            WHERE r.traffic_relevant = 1
              AND rc.id IN (
                SELECT pkid FROM idx_road_components_geometry
                WHERE xmax >= ? AND xmin <= ?
                  AND ymax >= ? AND ymin <= ?
              )
            LIMIT ?
            """,
            (
                min_lng,
                max_lng,
                min_lat,
                max_lat,
                max(64, int(limit) * 16),
            ),
        )
        results = []
        for row in rows:
            lines, point = geojson_to_lines(json.loads(str(row["geojson"])))
            if lines:
                distance = min(
                    _line_distance_meters(lat, lng, list(line))
                    for line in lines
                )
            elif point is not None:
                distance = haversine_meters(lat, lng, point[0], point[1])
            else:
                continue
            if distance > max_meters:
                continue
            results.append({
                "entity_id": str(row["entity_id"]),
                "name": str(row["name"]),
                "kind": str(row["kind"]),
                "normalized_name": str(row["normalized_name"]),
                "component_id": str(row["component_id"]),
                "component_seq": int(row["seq"]),
                "lat": float(row["representative_lat"]),
                "lng": float(row["representative_lng"]),
                "lines": lines,
                "point": point,
                "distanceMeters": distance,
            })
        results.sort(key=lambda item: item["distanceMeters"])
        return results[:limit]

    def _build_fuzzy_index(self) -> None:
        if self._fuzzy_index_ready:
            return
        rows = self._fetchall(
            """
            SELECT entity_type, entity_id, alias, normalized_alias,
                   collision_count, document_frequency, idf_weight
            FROM aliases
            """
        )
        by_alias: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            alias = str(row["normalized_alias"] or "")
            if len(alias) < 4:
                continue
            by_alias.setdefault(alias, []).append({
                "entity_type": str(row["entity_type"]),
                "entity_id": int(row["entity_id"]),
                "alias": str(row["alias"] or alias),
                "collision_count": int(row["collision_count"] or 0),
                "document_frequency": int(row["document_frequency"] or 1),
                "idf_weight": float(row["idf_weight"] or 1.0),
            })
        phonetic_aliases: dict[str, list[str]] = {}
        for alias in by_alias:
            pkey = phonetic_key(alias)
            if pkey:
                phonetic_aliases.setdefault(pkey, []).append(alias)
        self._fuzzy_by_alias = by_alias
        self._fuzzy_alias_list = list(by_alias)
        self._fuzzy_phonetic_aliases = phonetic_aliases
        self._fuzzy_phonetic_keys = list(phonetic_aliases)
        self._fuzzy_index_ready = True

    def _fuzzy_tokens(self) -> dict[str, set[str]]:
        if self._fuzzy_token_index is None:
            index: dict[str, set[str]] = {}
            for alias in self._fuzzy_by_alias:
                for token in alias.split():
                    if len(token) >= 2:
                        index.setdefault(token, set()).add(alias)
            self._fuzzy_token_index = index
        return self._fuzzy_token_index

    def _fuzzy_alias_scores(
        self,
        variants: tuple[str, ...],
        threshold: float,
    ) -> dict[str, float]:
        self._build_fuzzy_index()
        scores: dict[str, float] = {}
        if _rapid_process is not None and _rapid_fuzz is not None:
            limit = 64
            coarse = max(55.0, threshold - 15.0)
            for variant in variants:
                for alias, score, _index in _rapid_process.extract(
                    variant,
                    self._fuzzy_alias_list,
                    scorer=_rapid_fuzz.WRatio,
                    limit=limit,
                    score_cutoff=coarse,
                ):
                    value = fuzzy_similarity(variant, alias)
                    if value >= threshold and value > scores.get(alias, 0.0):
                        scores[alias] = value
                pquery = phonetic_key(variant)
                if not pquery:
                    continue
                for pkey, score, _index in _rapid_process.extract(
                    pquery,
                    self._fuzzy_phonetic_keys,
                    scorer=_rapid_fuzz.WRatio,
                    limit=limit,
                    score_cutoff=coarse,
                ):
                    value = fuzzy_similarity(pquery, pkey) * 0.985
                    if value < threshold:
                        continue
                    for alias in self._fuzzy_phonetic_aliases.get(pkey, ()):
                        if value > scores.get(alias, 0.0):
                            scores[alias] = value
            return scores
        from difflib import SequenceMatcher

        aliases = self._fuzzy_alias_list
        if len(aliases) > 4000:
            tokens = self._fuzzy_tokens()
            candidates: set[str] = set()
            for variant in variants:
                for token in variant.split():
                    candidates.update(tokens.get(token, ()))
                if not candidates:
                    prefix = variant[:2]
                    candidates.update(
                        alias for alias in aliases if alias.startswith(prefix)
                    )
            aliases = list(candidates)
        for variant in variants:
            pquery = phonetic_key(variant)
            for alias in aliases:
                value = SequenceMatcher(None, variant, alias).ratio() * 100.0
                if pquery:
                    palias = phonetic_key(alias)
                    value = max(
                        value,
                        SequenceMatcher(None, pquery, palias).ratio() * 98.5,
                    )
                if value >= threshold and value > scores.get(alias, 0.0):
                    scores[alias] = value
        return scores

    def fuzzy_matches(
        self,
        text: str,
        limit: int = 8,
        threshold: float = 78.0,
    ) -> list[GazetteerMatch]:
        from .validation import is_non_location_label

        query = normalise(text)
        if len(query) < 3:
            return []
        cache_key = (query, int(limit))
        cached = self._fuzzy_cache.get(cache_key)
        if cached is not None:
            self._fuzzy_cache.move_to_end(cache_key)
            return cached
        variants = search_variants(text)
        scores = self._fuzzy_alias_scores(variants, threshold)
        grouped: dict[tuple[str, int], dict[str, Any]] = {}
        for alias, score in scores.items():
            for item in self._fuzzy_by_alias.get(alias, ()):
                key = (item["entity_type"], item["entity_id"])
                current = grouped.get(key)
                if current is None or score > current["score"]:
                    grouped[key] = {
                        **item,
                        "alias": alias,
                        "score": float(score),
                        "match_method": "fuzzy",
                    }
        entries: dict[str, dict[str, Any]] = {}
        for item in grouped.values():
            normalized = self._normalized_for_entity(
                item["entity_type"],
                item["entity_id"],
            )
            if not normalized:
                continue
            current = entries.get(normalized)
            if current is None or item["score"] > current["score"]:
                entries[normalized] = item
        ranked = sorted(
            entries.items(),
            key=lambda pair: (
                -pair[1]["score"],
                int(pair[1]["collision_count"]),
                -len(pair[0]),
                pair[0],
            ),
        )
        matches: list[GazetteerMatch] = []
        for index, (normalized, info) in enumerate(ranked[:limit]):
            entry = self.entry_for_normalized(normalized, info["alias"])
            if entry is None:
                continue
            if is_non_location_label(entry.name, entry.kind, entry.manual):
                continue
            next_score = (
                float(ranked[index + 1][1]["score"])
                if index + 1 < len(ranked) else 0.0
            )
            matches.append(GazetteerMatch(
                entry=entry,
                alias=str(info["alias"]),
                score=float(info["score"]),
                collision_count=int(info.get("collision_count") or 0),
                document_frequency=int(info.get("document_frequency") or 1),
                idf_weight=float(info.get("idf_weight") or 1.0),
                match_method="fuzzy",
                match_score=float(info["score"]),
                match_margin=max(0.0, float(info["score"]) - next_score),
            ))
        self._fuzzy_cache[cache_key] = matches
        while len(self._fuzzy_cache) > 64:
            self._fuzzy_cache.popitem(last=False)
        return matches

    def find(self, text: str, threshold: float = 0.72) -> GazetteerEntry | None:
        entry = self.lookup_normalized(text)
        if entry is not None:
            return entry
        matches = self.match(text, limit=3)
        cutoff = max(0.0, min(1.0, float(threshold))) * 100.0
        if matches and matches[0].score >= cutoff:
            return matches[0].entry
        return None

    def _normalized_for_entity(self, entity_type: str, entity_id: int) -> str | None:
        table = {
            "road": "roads",
            "anchor": "anchors",
            "intersection": "intersections",
        }.get(entity_type)
        if table is None:
            return None
        row = self._fetchone(
            f"SELECT normalized_name FROM {table} WHERE id = ?",
            (entity_id,),
        )
        return str(row["normalized_name"]) if row and row["normalized_name"] else None

    def match(self, text: str, limit: int = 8) -> list[GazetteerMatch]:
        from .validation import is_non_location_label

        query = normalise(text)
        if not query:
            return []
        variants = search_variants(text)
        short_query = len(query.split()) <= 12
        ngram_sources = variants if short_query else (query,)
        ngrams: list[str] = []
        seen_ngrams: set[str] = set()
        for source in ngram_sources:
            for value in _normalised_ngrams(source):
                if value not in seen_ngrams:
                    seen_ngrams.add(value)
                    ngrams.append(value)
        if not ngrams:
            return []
        placeholders = ",".join("?" for _ in ngrams)
        alias_collision = self._column_expr(
            "aliases",
            "collision_count",
            "0",
        )
        alias_df = self._column_expr("aliases", "document_frequency", "1")
        alias_idf = self._column_expr("aliases", "idf_weight", "1.0")
        rows = self._fetchall(
            f"""
            SELECT entity_type, entity_id, alias, normalized_alias,
                   {alias_collision}, {alias_df}, {alias_idf}
            FROM aliases
            WHERE normalized_alias IN ({placeholders})
            ORDER BY LENGTH(normalized_alias) DESC, collision_count ASC, entity_id
            """,
            tuple(ngrams),
        )
        best_by_name: dict[str, dict[str, Any]] = {}
        for row in rows:
            alias = str(row["normalized_alias"])
            alias_length = float(len(alias))
            idf_weight = float(row["idf_weight"] or 1.0)
            collisions = int(row["collision_count"] or 0)
            normalized = self._normalized_for_entity(
                str(row["entity_type"]),
                int(row["entity_id"]),
            )
            if not normalized:
                continue
            if any(variant == alias for variant in variants):
                score = 100.0
            elif short_query:
                score = max(
                    (similarity(variant, alias) for variant in variants),
                    default=0.0,
                )
            else:
                score = min(99.0, 88.0 + alias_length / 3.0 + idf_weight)
            current = best_by_name.get(normalized)
            if current is None or score > current["score"] or (
                score == current["score"]
                and collisions < current["collision_count"]
            ):
                best_by_name[normalized] = {
                    "score": float(score),
                    "alias": alias,
                    "collision_count": collisions,
                    "document_frequency": int(row["document_frequency"] or 1),
                    "idf_weight": idf_weight,
                    "match_method": "exact",
                }
        if short_query:
            top_exact = max(
                (info["score"] for info in best_by_name.values()),
                default=0.0,
            )
            if top_exact < 99.5:
                fuzzy = self.fuzzy_matches(
                    text,
                    limit=max(24, limit * 4),
                    threshold=78.0,
                )
                for candidate in fuzzy:
                    normalized = normalise(candidate.entry.name)
                    current = best_by_name.get(normalized)
                    if current is None or candidate.score > current["score"]:
                        best_by_name[normalized] = {
                            "score": float(candidate.score),
                            "alias": candidate.alias,
                            "collision_count": candidate.collision_count,
                            "document_frequency": candidate.document_frequency,
                            "idf_weight": candidate.idf_weight,
                            "match_method": "fuzzy",
                        }
        ranked = sorted(
            best_by_name.items(),
            key=lambda pair: (
                -pair[1]["score"],
                int(pair[1]["collision_count"]),
                -len(pair[0]),
                pair[0],
            ),
        )
        matches: list[GazetteerMatch] = []
        for index, (normalized, info) in enumerate(ranked[:limit]):
            entry = self.entry_for_normalized(normalized, info["alias"])
            if entry is None:
                continue
            if is_non_location_label(entry.name, entry.kind, entry.manual):
                continue
            next_score = (
                float(ranked[index + 1][1]["score"])
                if index + 1 < len(ranked) else 0.0
            )
            matches.append(
                GazetteerMatch(
                    entry=entry,
                    alias=str(info["alias"]),
                    score=float(info["score"]),
                    collision_count=int(info.get("collision_count") or 0),
                    document_frequency=int(
                        info.get("document_frequency") or 1
                    ),
                    idf_weight=float(info.get("idf_weight") or 1.0),
                    match_method=str(info.get("match_method") or "exact"),
                    match_score=float(info["score"]),
                    match_margin=max(0.0, float(info["score"]) - next_score),
                )
            )
        return matches

    def intersection_rows(
        self,
        road_names: Iterable[str],
        other_names: Iterable[str] | None = None,
        near: tuple[float, float] | None = None,
        max_meters: float | None = None,
    ):
        left = sorted({normalise(name) for name in road_names if normalise(name)})
        if not left:
            return []
        right = sorted({
            normalise(name) for name in (other_names or []) if normalise(name)
        })
        left_placeholders = ",".join("?" for _ in left)
        params: list[Any] = [*left]
        intersection_entity = self._column_expr(
            "intersections",
            "entity_id",
            "''",
        )
        sql = f"""
            SELECT i.id, {intersection_entity}, i.name, i.normalized_name, i.lat, i.lng,
                   i.primary_admin_area_id, i.historical_admin_area_id,
                   pa.code AS primary_code, ha.code AS historical_code,
                   GROUP_CONCAT(DISTINCT ir_all.road_name) AS roads
            FROM intersections i
            JOIN intersection_roads ir
              ON ir.intersection_id = i.id
             AND ir.road_name IN ({left_placeholders})
            JOIN intersection_roads ir_all
              ON ir_all.intersection_id = i.id
            LEFT JOIN admin_areas pa
              ON pa.id = i.primary_admin_area_id
            LEFT JOIN admin_areas ha
              ON ha.id = i.historical_admin_area_id
            GROUP BY i.id
        """
        rows = self._fetchall(sql, tuple(params))
        results = []
        for row in rows:
            roads = set(str(row["roads"] or "").split(","))
            if right and not any(name in roads for name in right):
                continue
            if near is not None:
                distance = haversine_meters(
                    near[0], near[1], float(row["lat"]), float(row["lng"])
                )
                if max_meters is not None and distance > max_meters:
                    continue
            else:
                distance = 0.0
            results.append((row, distance))
        results.sort(key=lambda item: (item[1], int(item[0]["id"])))
        return [item[0] for item in results]

    def nearest_intersection(
        self,
        road_names: Iterable[str],
        lat: float,
        lng: float,
        max_meters: float = 300,
    ):
        rows = self.intersection_rows(road_names, None, (lat, lng), max_meters)
        return rows[0] if rows else None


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
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(value), math.sqrt(1 - value))
