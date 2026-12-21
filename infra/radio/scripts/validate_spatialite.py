#!/usr/bin/env python3
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geodb import (
    SCHEMA_VERSION,
    SpatialiteUnavailable,
    connect,
    database_meta,
)
from app.geocode import load_hcmc_boundary

DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
REQUIRED_GEOMETRY_TABLES = (
    "admin_areas",
    "road_components",
    "intersections",
    "anchors",
)


def validation_report(
    path: str,
    boundary_path: str = str(DEFAULT_BOUNDARY),
    min_entries: int = 30000,
    max_ambiguous_ratio: float = 0.15,
    max_outside: int = 0,
    require_metadata: bool = False,
    require_scope: bool = False,
) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    counts: dict[str, int] = {}
    boundary = load_hcmc_boundary(boundary_path)
    if boundary is None:
        return {
            "ok": False,
            "format": "spatialite",
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "errors": [f"cannot load boundary: {boundary_path}"],
            "warnings": [],
            "counts": {},
        }
    connection = None
    try:
        connection = connect(path, readonly=True, immutable=True)
    except (OSError, SpatialiteUnavailable, Exception) as error:
        return {
            "ok": False,
            "format": "spatialite",
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "errors": [f"cannot open spatialite artifact: {error}"],
            "warnings": [],
            "counts": {},
        }
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        integrity_values = [str(row[0]) for row in integrity]
        if integrity_values != ["ok"]:
            errors.append("sqlite integrity_check failed")
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            errors.append(
                f"{len(foreign_keys)} foreign key violation(s)"
            )
        meta = database_meta(connection)
        spatialite_version = str(
            connection.execute("SELECT spatialite_version()").fetchone()[0]
        )
        schema_version = meta.get("schema_version")
        if str(schema_version) != str(SCHEMA_VERSION):
            errors.append(
                f"schema_version {schema_version!r} != {SCHEMA_VERSION}"
            )
        if meta.get("srid") not in (None, "4326"):
            errors.append(f"unexpected schema srid: {meta.get('srid')}")
        if not meta.get("spatialite_version"):
            errors.append("schema metadata missing spatialite_version")
        if require_metadata:
            for key in (
                "built_at",
                "admin_version",
                "scope",
                "spatialite_version",
                "schema_version",
            ):
                if not meta.get(key):
                    errors.append(f"schema metadata missing {key}")
        geometry_rows = {
            (str(row["f_table_name"]), str(row["f_geometry_column"])): dict(row)
            for row in connection.execute(
                "SELECT * FROM geometry_columns"
            ).fetchall()
        }
        spatial_indexes = []
        for table in REQUIRED_GEOMETRY_TABLES:
            geometry = geometry_rows.get((table, "geometry"))
            if geometry is None:
                errors.append(f"missing geometry column {table}.geometry")
                continue
            if int(geometry.get("srid") or 0) != 4326:
                errors.append(f"{table}.geometry SRID is not 4326")
            if not int(geometry.get("spatial_index_enabled") or 0):
                errors.append(f"{table}.geometry spatial index is disabled")
            index_name = f"idx_{table}_geometry"
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = ?",
                (index_name,),
            ).fetchone()
            if not exists:
                errors.append(f"missing spatial index {index_name}")
            else:
                spatial_indexes.append(index_name)
        required_v3_columns = {
            "road_components": {"bridge", "tunnel", "layer", "oneway"},
            "anchors": {"poi_class"},
            "intersections": {"derived"},
        }
        for table, columns in required_v3_columns.items():
            existing = {
                str(row["name"])
                for row in connection.execute(
                    f"PRAGMA table_info({table})"
                ).fetchall()
            }
            missing = sorted(columns - existing)
            if missing:
                errors.append(
                    f"{table} missing schema v3 columns: {', '.join(missing)}"
                )
        table_counts = {}
        for table in (
            "admin_areas",
            "admin_aliases",
            "roads",
            "road_components",
            "road_component_admin_areas",
            "intersections",
            "intersection_roads",
            "road_topology",
            "anchors",
            "aliases",
        ):
            table_counts[table] = int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
        named_intersections = int(
            connection.execute(
                "SELECT COUNT(*) FROM intersections WHERE name IS NOT NULL"
            ).fetchone()[0]
        )
        derived_intersections = int(
            connection.execute(
                "SELECT COUNT(*) FROM intersections WHERE derived = 1"
            ).fetchone()[0]
        )
        poi_anchors = int(
            connection.execute(
                "SELECT COUNT(*) FROM anchors WHERE poi_class IS NOT NULL"
            ).fetchone()[0]
        )
        counts = {
            "entries": (
                table_counts["roads"]
                + table_counts["anchors"]
                + named_intersections
            ),
            "roads": table_counts["roads"],
            "roadComponents": table_counts["road_components"],
            "intersections": table_counts["intersections"],
            "namedIntersections": named_intersections,
            "derivedIntersections": derived_intersections,
            "anchors": table_counts["anchors"],
            "poiAnchors": poi_anchors,
            "adminAreas": table_counts["admin_areas"],
            "adminAliases": table_counts["admin_aliases"],
            "aliases": table_counts["aliases"],
            "componentAdminAreas": table_counts["road_component_admin_areas"],
            "roadTopology": table_counts["road_topology"],
        }
        if table_counts["admin_areas"] < 1:
            errors.append("admin_areas is empty")
        if table_counts["roads"] < 1:
            errors.append("roads is empty")
        if table_counts["road_components"] < 1:
            errors.append("road_components is empty")
        if table_counts["aliases"] < 1:
            errors.append("aliases is empty")
        if require_scope:
            merged = connection.execute(
                "SELECT id FROM admin_areas WHERE code = 'VNM.032'"
            ).fetchone()
            if merged is None:
                errors.append("merged HCMC admin area VNM.032 is missing")
            historical = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM admin_areas
                    WHERE is_historical = 1
                    """
                ).fetchone()[0]
            )
            if historical < 3:
                errors.append(
                    f"only {historical} historical admin areas; expected at least 3"
                )
            wards = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM admin_areas
                    WHERE level = 2 AND is_current = 1
                    """
                ).fetchone()[0]
            )
            if wards < 100:
                errors.append(
                    f"only {wards} current commune/ward admin areas"
                )
        if counts["entries"] < min_entries:
            errors.append(
                f"only {counts['entries']} entries; minimum is {min_entries}"
            )
        ambiguous = int(
            connection.execute(
                "SELECT COUNT(*) FROM roads WHERE ambiguous = 1"
            ).fetchone()[0]
        )
        ambiguous_anchors = int(
            connection.execute(
                "SELECT COUNT(*) FROM anchors WHERE generic = 1"
            ).fetchone()[0]
        )
        ambiguous_total = ambiguous + ambiguous_anchors
        ratio = (
            ambiguous_total / counts["entries"]
            if counts["entries"]
            else 1.0
        )
        if ratio > max_ambiguous_ratio:
            errors.append(
                f"ambiguous ratio {ratio:.3f} exceeds {max_ambiguous_ratio:.3f}"
            )
        outside_components = 0
        outside_examples = []
        rows = connection.execute(
            """
            SELECT rc.id, rc.representative_lat, rc.representative_lng,
                   r.name, r.manual
            FROM road_components rc
            JOIN roads r ON r.id = rc.road_id
            WHERE r.manual = 0
            """
        ).fetchall()
        for row in rows:
            lat = float(row["representative_lat"])
            lng = float(row["representative_lng"])
            if not boundary.contains(lat, lng):
                outside_components += 1
                if len(outside_examples) < 20:
                    outside_examples.append(str(row["name"]))
        if outside_components > max_outside:
            errors.append(
                f"{outside_components} outside components; maximum is {max_outside}"
            )
        outside_anchors = 0
        anchor_rows = connection.execute(
            """
            SELECT lat, lng, name FROM anchors WHERE manual = 0 AND in_hcmc = 1
            """
        ).fetchall()
        for row in anchor_rows:
            if not boundary.contains(float(row["lat"]), float(row["lng"])):
                outside_anchors += 1
                if len(outside_examples) < 20:
                    outside_examples.append(str(row["name"]))
        if outside_anchors > 0:
            errors.append(
                f"{outside_anchors} anchors outside merged HCMC boundary"
            )
        unassigned_components = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM road_components rc
                JOIN roads r ON r.id = rc.road_id
                WHERE r.manual = 0 AND NOT EXISTS (
                    SELECT 1 FROM road_component_admin_areas rca
                    WHERE rca.component_id = rc.id
                )
                """
            ).fetchone()[0]
        )
        if unassigned_components:
            errors.append(
                f"{unassigned_components} non-manual components lack admin areas"
            )
        unassigned_anchors = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM anchors
                WHERE manual = 0 AND in_hcmc = 1
                  AND primary_admin_area_id IS NULL
                """
            ).fetchone()[0]
        )
        if unassigned_anchors:
            errors.append(
                f"{unassigned_anchors} non-manual anchors lack primary admin area"
            )
        geometry_sample = connection.execute(
            "SELECT ST_AsText(geometry) FROM road_components LIMIT 1"
        ).fetchone()
        if geometry_sample is None or not geometry_sample[0]:
            errors.append("geometry smoke query failed")
        orphan_aliases = int(
            connection.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM aliases a
                   WHERE a.entity_type = 'road' AND NOT EXISTS (
                     SELECT 1 FROM roads r WHERE r.id = a.entity_id
                   )) +
                  (SELECT COUNT(*) FROM aliases a
                   WHERE a.entity_type = 'anchor' AND NOT EXISTS (
                     SELECT 1 FROM anchors r WHERE r.id = a.entity_id
                   )) +
                  (SELECT COUNT(*) FROM aliases a
                   WHERE a.entity_type = 'intersection' AND NOT EXISTS (
                     SELECT 1 FROM intersections r WHERE r.id = a.entity_id
                   ))
                """
            ).fetchone()[0]
        )
        if orphan_aliases:
            errors.append(f"{orphan_aliases} orphan alias rows")
        non_traffic_roads = int(
            connection.execute(
                "SELECT COUNT(*) FROM roads WHERE traffic_relevant != 1"
            ).fetchone()[0]
        )
        if non_traffic_roads:
            errors.append(
                f"{non_traffic_roads} traffic-ineligible road rows were published"
            )
        missing_road_entities = int(
            connection.execute(
                "SELECT COUNT(*) FROM roads WHERE entity_id IS NULL OR entity_id = ''"
            ).fetchone()[0]
        )
        missing_component_entities = int(
            connection.execute(
                "SELECT COUNT(*) FROM road_components WHERE component_id IS NULL OR component_id = ''"
            ).fetchone()[0]
        )
        missing_anchor_entities = int(
            connection.execute(
                "SELECT COUNT(*) FROM anchors WHERE entity_id IS NULL OR entity_id = ''"
            ).fetchone()[0]
        )
        missing_intersection_entities = int(
            connection.execute(
                "SELECT COUNT(*) FROM intersections WHERE entity_id IS NULL OR entity_id = ''"
            ).fetchone()[0]
        )
        if (
            missing_road_entities
            or missing_component_entities
            or missing_anchor_entities
            or missing_intersection_entities
        ):
            errors.append(
                "missing stable entity ids: "
                f"roads={missing_road_entities}, "
                f"components={missing_component_entities}, "
                f"anchors={missing_anchor_entities}, "
                f"intersections={missing_intersection_entities}"
            )
        invalid_aliases = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM aliases
                WHERE collision_count != document_frequency - 1
                   OR document_frequency < 1
                   OR idf_weight <= 0
                """
            ).fetchone()[0]
        )
        if invalid_aliases:
            errors.append(
                f"{invalid_aliases} alias rows have invalid IDF/collision metadata"
            )
        mislinked_intersection_roads = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM intersection_roads
                WHERE road_id IS NULL
                """
            ).fetchone()[0]
        )
        if mislinked_intersection_roads:
            errors.append(
                f"{mislinked_intersection_roads} intersection road links lack road_id"
            )
        derived_without_two_roads = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM intersections i
                WHERE i.derived = 1
                  AND (
                    SELECT COUNT(DISTINCT road_id)
                    FROM intersection_roads ir
                    WHERE ir.intersection_id = i.id AND ir.road_id IS NOT NULL
                  ) < 2
                """
            ).fetchone()[0]
        )
        if derived_without_two_roads:
            errors.append(
                f"{derived_without_two_roads} derived intersections lack two linked roads"
            )
        return {
            "ok": not errors,
            "format": "spatialite",
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "thresholds": {
                "minEntries": min_entries,
                "maxAmbiguousRatio": max_ambiguous_ratio,
                "maxOutsideComponents": max_outside,
            },
            "counts": counts,
            "ambiguousRatio": round(ratio, 4),
            "ambiguousCount": ambiguous_total,
            "spatialiteVersion": spatialite_version,
            "schemaVersion": int(schema_version or 0),
            "spatialIndexes": spatial_indexes,
            "schemaMeta": meta,
            "outsideComponents": outside_components,
            "outsideAnchors": outside_anchors,
            "outsideExamples": outside_examples,
            "unassignedComponents": unassigned_components,
            "orphanAliases": orphan_aliases,
            "nonTrafficRoads": non_traffic_roads,
            "missingEntityIds": {
                "roads": missing_road_entities,
                "components": missing_component_entities,
                "anchors": missing_anchor_entities,
                "intersections": missing_intersection_entities,
            },
            "invalidAliasStatistics": invalid_aliases,
            "mislinkedIntersectionRoads": mislinked_intersection_roads,
            "derivedWithoutTwoRoads": derived_without_two_roads,
            "errors": errors[:100],
            "warnings": warnings[:100],
        }
    except Exception as error:
        errors.append(f"validation exception: {error}")
        return {
            "ok": False,
            "format": "spatialite",
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "counts": counts,
            "errors": errors[:100],
            "warnings": warnings[:100],
        }
    finally:
        if connection is not None:
            connection.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    parser.add_argument("--min-entries", type=int, default=30000)
    parser.add_argument("--max-ambiguous-ratio", type=float, default=0.15)
    parser.add_argument("--max-outside", type=int, default=0)
    parser.add_argument("--require-metadata", action="store_true")
    parser.add_argument("--require-scope", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = validation_report(
        args.input,
        args.boundary,
        args.min_entries,
        args.max_ambiguous_ratio,
        args.max_outside,
        args.require_metadata,
        args.require_scope,
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    print(text)
    raise SystemExit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
