import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from google.api_core.exceptions import NotFound
from google.cloud import storage


OSM_URL = os.getenv(
    "GAZETTEER_OSM_URL",
    "https://download.geofabrik.de/asia/vietnam-latest.osm.pbf",
)
BUCKET = os.getenv("GAZETTEER_BUCKET", "")
PREFIX = os.getenv("GAZETTEER_PREFIX", "gazetteer").strip("/")
BOUNDARY = os.getenv(
    "GAZETTEER_BOUNDARY",
    "/app/data/hcmc_boundary.json",
)
ADMIN_AREAS = os.getenv(
    "GAZETTEER_ADMIN_AREAS",
    "/app/data/hcmc_admin_areas.json",
)
OVERRIDES = os.getenv(
    "GAZETTEER_OVERRIDES",
    "/app/data/gazetteer_overrides.json",
)
MIN_ENTRIES = os.getenv("GAZETTEER_MIN_ENTRIES", "30000")
MAX_AMBIGUOUS_RATIO = os.getenv("GAZETTEER_MAX_AMBIGUOUS_RATIO", "0.15")
MAX_ENTRY_DROP = os.getenv("GAZETTEER_MAX_ENTRY_DROP", "0.05")
PUBLIC_BASE = os.getenv("GAZETTEER_PUBLIC_BASE", "").rstrip("/")
PUBLISH_CURRENT = os.getenv("GAZETTEER_PUBLISH_CURRENT", "1").strip() != "0"
SCHEMA_VERSION = 3
SPATIALITE_SCHEMA_VERSION = 3


def download(url: str, path: str) -> str:
    digest = hashlib.md5()
    with urllib.request.urlopen(url, timeout=120) as response:
        with open(path, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
    with urllib.request.urlopen(f"{url}.md5", timeout=30) as response:
        expected = response.read().decode("utf-8").split()[0].strip()
    actual = digest.hexdigest()
    if expected != actual:
        raise RuntimeError(f"PBF checksum mismatch: {actual} != {expected}")
    return actual


def build(pbf: str, spatialite_output: str, pbf_md5: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "/app/scripts/build_spatialite.py",
            "--pbf",
            pbf,
            "--output",
            spatialite_output,
            "--admin",
            ADMIN_AREAS,
            "--overrides",
            OVERRIDES,
            "--boundary",
            BOUNDARY,
            "--osm-url",
            OSM_URL,
            "--osm-md5",
            pbf_md5,
        ],
        check=True,
    )


def validate(artifact: str, output: str) -> dict:
    subprocess.run(
        [
            sys.executable,
            "/app/scripts/validate_spatialite.py",
            "--input",
            artifact,
            "--boundary",
            BOUNDARY,
            "--min-entries",
            MIN_ENTRIES,
            "--max-ambiguous-ratio",
            MAX_AMBIGUOUS_RATIO,
            "--require-metadata",
            "--require-scope",
            "--output",
            output,
        ],
        check=True,
    )
    with open(output, encoding="utf-8") as handle:
        return json.load(handle)


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def public_url(version: str, name: str) -> str:
    base = PUBLIC_BASE or f"https://storage.googleapis.com/{BUCKET}/{PREFIX}"
    return f"{base}/versions/{version}/{name}"


def previous_manifest(bucket) -> dict:
    blob = bucket.blob(f"{PREFIX}/current/manifest.json")
    try:
        return json.loads(blob.download_as_text())
    except NotFound:
        return {}


def check_drop(previous: dict, report: dict) -> None:
    old_entries = int((previous.get("counts") or {}).get("entries") or 0)
    new_entries = int((report.get("counts") or {}).get("entries") or 0)
    if not old_entries:
        return
    allowed = old_entries * (1.0 - float(MAX_ENTRY_DROP))
    if new_entries < allowed:
        raise RuntimeError(
            f"spatialite entry count dropped from {old_entries} to {new_entries}"
        )


def upload(
    spatialite_artifact: str,
    validation_path: str,
    report: dict,
    pbf_md5: str,
) -> dict:
    if not BUCKET:
        raise RuntimeError("GAZETTEER_BUCKET is required")
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    artifact_sha = sha256(spatialite_artifact)
    artifact_bytes = os.path.getsize(spatialite_artifact)
    client = storage.Client()
    bucket = client.bucket(BUCKET)
    previous = previous_manifest(bucket)
    check_drop(previous, report)
    meta = report.get("schemaMeta") or {}
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "version": version,
        "format": "spatialite",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "osmUrl": OSM_URL,
        "osmMd5": pbf_md5,
        "attribution": "OpenStreetMap contributors, ODbL",
        "spatialiteVersion": report.get("spatialiteVersion"),
        "spatialiteSchemaVersion": report.get("schemaVersion"),
        "spatialiteSchemaExpected": SPATIALITE_SCHEMA_VERSION,
        "adminVersion": meta.get("admin_version"),
        "adminSources": json.loads(meta.get("admin_sources") or "[]"),
        "artifactUrl": public_url(version, "hcmc_gazetteer.sqlite"),
        "artifactSha256": artifact_sha,
        "artifactBytes": artifact_bytes,
        "validationUrl": public_url(version, "validation.json"),
        "counts": report.get("counts") or {},
        "ambiguousRatio": report.get("ambiguousRatio"),
        "spatialite": {
            "format": "spatialite",
            "filename": "hcmc_gazetteer.sqlite",
            "url": public_url(version, "hcmc_gazetteer.sqlite"),
            "sha256": artifact_sha,
            "bytes": artifact_bytes,
            "schemaVersion": report.get("schemaVersion"),
            "spatialiteVersion": report.get("spatialiteVersion"),
            "counts": report.get("counts") or {},
        },
        "licenses": [
            {
                "name": "OpenStreetMap ODbL",
                "url": "https://www.openstreetmap.org/copyright",
            },
            {
                "name": "OCHA HDX COD-AB Viet Nam CC BY-IGO",
                "url": "https://data.humdata.org/dataset/cod-ab-vnm",
            },
            {
                "name": "geoBoundaries gbOpen VNM ADM1 CC BY 4.0",
                "url": "https://www.geoboundaries.org/",
            },
        ],
    }
    bucket.blob(
        f"{PREFIX}/versions/{version}/hcmc_gazetteer.sqlite"
    ).upload_from_filename(
        spatialite_artifact,
        content_type="application/vnd.sqlite3",
    )
    bucket.blob(
        f"{PREFIX}/versions/{version}/validation.json"
    ).upload_from_filename(validation_path, content_type="application/json")
    payload = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    bucket.blob(
        f"{PREFIX}/versions/{version}/manifest.json"
    ).upload_from_string(payload, content_type="application/json")
    if PUBLISH_CURRENT:
        current = bucket.blob(f"{PREFIX}/current/manifest.json")
        current.cache_control = "no-cache, max-age=0"
        current.upload_from_string(payload, content_type="application/json")
    return manifest


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        pbf = root / "vietnam.osm.pbf"
        spatialite_artifact = root / "hcmc_gazetteer.sqlite"
        validation_path = root / "validation.json"
        pbf_md5 = download(OSM_URL, str(pbf))
        build(str(pbf), str(spatialite_artifact), pbf_md5)
        report = validate(str(spatialite_artifact), str(validation_path))
        if not report.get("ok"):
            raise RuntimeError("spatialite gazetteer validation failed")
        manifest = upload(
            str(spatialite_artifact),
            str(validation_path),
            report,
            pbf_md5,
        )
        print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
