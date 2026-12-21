#!/usr/bin/env python3
import argparse
import json
import math
import re
import sys
import tempfile
import unicodedata
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "data" / "hcmc_admin_areas.json"
CODAB_URL = (
    "https://data.humdata.org/dataset/"
    "3cb544a9-9d04-4f54-94e2-93230efd8ceb/resource/"
    "cbba8fa0-277c-483e-a0eb-41f01519318d/download/"
    "vnm_admin_boundaries.geojson.zip"
)
HISTORIC_URL = (
    "https://www.geoboundaries.org/data/snapshots/"
    "1c423398df24ddf6e730b116567d2181c9782778d0459c3f3b76ca2f9f12b6bc/"
    "gbOpen/VNM/ADM1/geoBoundaries-VNM-ADM1_simplified.geojson"
)
HCMC_PCODE = "VNM.032"
DEFAULT_TOLERANCE = 0.0002
HISTORIC_TOLERANCE = 0.0003
HISTORIC_AREAS = (
    (
        "HIST.VNM.SG",
        "TP. Hồ Chí Minh (trước sáp nhập)",
        ("Ho Chi Minh", "Ho Chi Minh City"),
        (
            "TP. Hồ Chí Minh cũ",
            "TP.HCM cũ",
            "HCMC cũ",
            "Sài Gòn",
            "Gia Định",
            "Sai Gon",
            "Ho Chi Minh truoc sap nhap",
        ),
    ),
    (
        "HIST.VNM.BD",
        "Bình Dương (trước sáp nhập)",
        ("Bình Dương",),
        (
            "Tỉnh Bình Dương",
            "Bình Dương cũ",
            "Binh Duong",
        ),
    ),
    (
        "HIST.VNM.BRVT",
        "Bà Rịa–Vũng Tàu (trước sáp nhập)",
        ("Bà Rịa–Vũng Tàu", "Bà Rịa - Vũng Tàu"),
        (
            "Tỉnh Bà Rịa Vũng Tàu",
            "Bà Rịa Vũng Tàu",
            "Bà Rịa cũ",
            "Vũng Tàu cũ",
            "BRVT",
            "Ba Ria Vung Tau",
        ),
    ),
)


def normalise(value: str) -> str:
    text = (value or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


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
    points = [tuple(point) for point in ring]
    if not points:
        return []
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
    if len(simplified) < 4:
        return points
    if simplified[0] != simplified[-1]:
        simplified.append(simplified[0])
    return simplified


def clean_ring(ring, tolerance):
    points = []
    for point in ring or []:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        lng = float(point[0])
        lat = float(point[1])
        if not math.isfinite(lng) or not math.isfinite(lat):
            continue
        points.append((lng, lat))
    if len(points) < 4:
        return None
    simplified = simplify_ring(points, tolerance)
    if len(simplified) < 4:
        return None
    unique = {simplified[index] for index in range(len(simplified) - 1)}
    if len(unique) < 3:
        return None
    return [
        [round(lng, 6), round(lat, 6)]
        for lng, lat in simplified
    ]


def simplify_geometry(geometry, tolerance):
    geometry_type = geometry.get("type")
    polygons = []
    if geometry_type == "Polygon":
        polygons = [geometry.get("coordinates") or []]
    elif geometry_type == "MultiPolygon":
        polygons = geometry.get("coordinates") or []
    else:
        return None
    simplified = []
    for polygon in polygons:
        if not polygon:
            continue
        outer = clean_ring(polygon[0], tolerance)
        if not outer:
            continue
        holes = []
        for hole in polygon[1:]:
            cleaned = clean_ring(hole, tolerance)
            if cleaned:
                holes.append(cleaned)
        simplified.append([outer, *holes])
    if not simplified:
        return None
    if geometry_type == "Polygon" and len(simplified) == 1:
        return {"type": "Polygon", "coordinates": simplified[0]}
    return {"type": "MultiPolygon", "coordinates": simplified}


def download(url: str, path: Path) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RoadAssistGazetteer/1.0"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        with open(path, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)


def load_codab(path: Path) -> tuple[dict, list[dict]]:
    with tempfile.TemporaryDirectory() as directory:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                admin1_name = next(
                    name for name in names
                    if name.endswith("admin1.geojson")
                )
                admin2_name = next(
                    name for name in names
                    if name.endswith("admin2.geojson")
                )
                admin1_path = Path(directory) / "admin1.geojson"
                admin2_path = Path(directory) / "admin2.geojson"
                admin1_path.write_bytes(archive.read(admin1_name))
                admin2_path.write_bytes(archive.read(admin2_name))
        else:
            raise SystemExit("COD-AB input must be the GeoJSON zip archive")
        admin1 = json.loads(admin1_path.read_text(encoding="utf-8"))
        admin2 = json.loads(admin2_path.read_text(encoding="utf-8"))
    return admin1, admin2.get("features", [])


def make_area(
    code: str,
    level: int,
    name: str,
    parent: str | None,
    valid_from: str | None,
    valid_to: str | None,
    current: bool,
    historical: bool,
    source: str,
    source_url: str,
    license_name: str,
    geometry,
    aliases,
    area_sqkm=None,
) -> dict:
    cleaned_aliases = []
    seen = set()
    for alias in [name, *aliases]:
        text = str(alias or "").strip()
        if not text:
            continue
        key = normalise(text)
        if not key or key in seen:
            continue
        seen.add(key)
        cleaned_aliases.append(text)
    return {
        "code": code,
        "level": level,
        "name": name,
        "normalized": normalise(name),
        "parent": parent,
        "validFrom": valid_from,
        "validTo": valid_to,
        "current": current,
        "historical": historical,
        "source": source,
        "sourceUrl": source_url,
        "license": license_name,
        "areaSqKm": area_sqkm,
        "aliases": cleaned_aliases,
        "geometry": geometry,
    }


def build(args) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        if args.codab:
            codab_path = Path(args.codab)
        else:
            codab_path = root / "codab.zip"
            download(args.codab_url, codab_path)
        if args.historic:
            historic_path = Path(args.historic)
        else:
            historic_path = root / "historic_adm1.geojson"
            download(args.historic_url, historic_path)
        admin1, admin2_features = load_codab(codab_path)
        historic = json.loads(historic_path.read_text(encoding="utf-8"))
    hcmc_feature = None
    for feature in admin1.get("features", []):
        properties = feature.get("properties") or {}
        if properties.get("adm1_pcode") == HCMC_PCODE:
            hcmc_feature = feature
            break
    if hcmc_feature is None:
        raise SystemExit(f"COD-AB admin1 {HCMC_PCODE} not found")
    hcmc_props = hcmc_feature.get("properties") or {}
    hcmc_geometry = simplify_geometry(
        hcmc_feature.get("geometry") or {},
        args.tolerance,
    )
    if hcmc_geometry is None:
        raise SystemExit("HCMC admin1 geometry is empty")
    areas = [
        make_area(
            code=HCMC_PCODE,
            level=1,
            name=str(hcmc_props.get("adm1_name") or "TP. Hồ Chí Minh"),
            parent=None,
            valid_from=str(hcmc_props.get("valid_from") or ""),
            valid_to=str(hcmc_props.get("valid_to") or "") or None,
            current=True,
            historical=False,
            source="OCHA HDX COD-AB Viet Nam vnm_admin1.geojson",
            source_url=args.codab_url,
            license_name="CC BY-IGO",
            geometry=hcmc_geometry,
            aliases=(
                "TP. Hồ Chí Minh",
                "TP Hồ Chí Minh",
                "Thành phố Hồ Chí Minh",
                "Hồ Chí Minh",
                "TPHCM",
                "TP.HCM",
                "HCMC",
                "Sài Gòn",
                "Sai Gon",
                "Ho Chi Minh City",
            ),
            area_sqkm=hcmc_props.get("area_sqkm"),
        )
    ]
    admin2_count = 0
    con_dao_geometry = None
    for feature in admin2_features:
        properties = feature.get("properties") or {}
        if properties.get("adm1_pcode") != HCMC_PCODE:
            continue
        geometry = simplify_geometry(
            feature.get("geometry") or {},
            args.tolerance,
        )
        if geometry is None:
            continue
        name = str(properties.get("adm2_name") or "").strip()
        code = str(properties.get("adm2_pcode") or "").strip()
        if not name or not code:
            continue
        if normalise(name) == "con dao":
            con_dao_geometry = geometry
        aliases = [name]
        for prefix in ("Phường ", "Xã ", "Thị trấn "):
            if name.startswith(prefix):
                aliases.append(name[len(prefix):])
        areas.append(
            make_area(
                code=code,
                level=2,
                name=name,
                parent=HCMC_PCODE,
                valid_from=str(properties.get("valid_from") or ""),
                valid_to=str(properties.get("valid_to") or "") or None,
                current=True,
                historical=False,
                source="OCHA HDX COD-AB Viet Nam vnm_admin2.geojson",
                source_url=args.codab_url,
                license_name="CC BY-IGO",
                geometry=geometry,
                aliases=aliases,
                area_sqkm=properties.get("area_sqkm"),
            )
        )
        admin2_count += 1
    historic_features = {
        str((feature.get("properties") or {}).get("shapeName") or ""): feature
        for feature in historic.get("features", [])
    }
    historic_count = 0
    for code, display_name, source_names, aliases in HISTORIC_AREAS:
        feature = None
        for source_name in source_names:
            if source_name in historic_features:
                feature = historic_features[source_name]
                break
        if feature is None:
            matches = [
                value for key, value in historic_features.items()
                if normalise(key) == normalise(source_names[0])
            ]
            feature = matches[0] if matches else None
        if feature is None:
            raise SystemExit(f"historic ADM1 feature not found: {display_name}")
        geometry = simplify_geometry(
            feature.get("geometry") or {},
            args.historic_tolerance,
        )
        if geometry is None:
            raise SystemExit(f"historic ADM1 geometry is empty: {display_name}")
        if code == "HIST.VNM.BRVT" and con_dao_geometry is not None:
            if geometry.get("type") == "Polygon":
                polygons = [geometry.get("coordinates")]
            else:
                polygons = list(geometry.get("coordinates") or [])
            extra = con_dao_geometry.get("coordinates") or []
            if con_dao_geometry.get("type") == "Polygon":
                extra = [extra]
            polygons.extend(extra)
            geometry = {"type": "MultiPolygon", "coordinates": polygons}
        areas.append(
            make_area(
                code=code,
                level=1,
                name=display_name,
                parent=None,
                valid_from=None,
                valid_to="2025-06-30",
                current=False,
                historical=True,
                source=(
                    "geoBoundaries gbOpen VNM ADM1 "
                    "(pre-2025 administrative boundaries)"
                ),
                source_url=args.historic_url,
                license_name="CC BY 4.0",
                geometry=geometry,
                aliases=aliases,
            )
        )
        historic_count += 1
    artifact = {
        "schemaVersion": 1,
        "version": args.version,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "sources": [
            {
                "name": "OCHA HDX COD-AB Viet Nam",
                "url": args.codab_url,
                "license": "CC BY-IGO",
                "effectiveDate": str(hcmc_props.get("valid_from") or ""),
                "version": "2026-12-08",
            },
            {
                "name": "geoBoundaries gbOpen VNM ADM1 historic",
                "url": args.historic_url,
                "license": "CC BY 4.0",
                "note": "Pre-2025 province boundaries for locality disambiguation",
            },
        ],
        "scope": HCMC_PCODE,
        "simplifyDegrees": args.tolerance,
        "areas": areas,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(artifact, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    result = {
        "output": str(output),
        "areas": len(areas),
        "admin2": admin2_count,
        "historical": historic_count,
        "bytes": output.stat().st_size,
    }
    print(json.dumps(result))
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codab", default="")
    parser.add_argument("--historic", default="")
    parser.add_argument("--codab-url", default=CODAB_URL)
    parser.add_argument("--historic-url", default=HISTORIC_URL)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
    parser.add_argument(
        "--historic-tolerance",
        type=float,
        default=HISTORIC_TOLERANCE,
    )
    parser.add_argument(
        "--version",
        default="cod-ab-vnm-2026-12-08+geoboundaries-vnm-adm1",
    )
    build(parser.parse_args())


if __name__ == "__main__":
    main()
