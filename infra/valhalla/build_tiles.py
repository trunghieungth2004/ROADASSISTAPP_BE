import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone

from google.cloud import storage


OSM_URL = os.getenv(
    "VALHALLA_OSM_URL",
    "https://download.geofabrik.de/asia/vietnam-latest.osm.pbf",
)
BUCKET = os.getenv("VALHALLA_TILES_BUCKET", "")
PUBLIC_BUCKET = os.getenv("VALHALLA_PUBLIC_BUCKET", "")
PREFIX = os.getenv("VALHALLA_TILES_PREFIX", "tiles").strip("/")
PUBLIC_PREFIX = os.getenv("VALHALLA_PUBLIC_PREFIX", "current").strip("/")
WORK = os.getenv("VALHALLA_WORK_DIR", "/tmp/valhalla")
PBF = os.path.join(WORK, "region.osm.pbf")
CONFIG = os.path.join(WORK, "valhalla.json")
TILES = os.path.join(WORK, "tiles")
TAR = os.path.join(WORK, "tiles.tar")
ADMINS = os.path.join(WORK, "admins.sqlite")
TIMEZONES = os.path.join(WORK, "timezones.sqlite")


def download() -> str:
    os.makedirs(WORK, exist_ok=True)
    digest = hashlib.md5()
    with urllib.request.urlopen(OSM_URL, timeout=120) as response:
        with open(PBF, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
    with urllib.request.urlopen(f"{OSM_URL}.md5", timeout=30) as response:
        expected = response.read().decode("utf-8").split()[0].strip()
    actual = digest.hexdigest()
    if expected != actual:
        raise RuntimeError(f"PBF checksum mismatch: {actual} != {expected}")
    return actual


def build() -> None:
    if os.path.exists(TILES):
        shutil.rmtree(TILES)
    for path in (TAR, ADMINS, TIMEZONES, CONFIG):
        if os.path.exists(path):
            os.unlink(path)
    with open(CONFIG, "w", encoding="utf-8") as handle:
        subprocess.run(
            [
                "valhalla_build_config",
                "--mjolnir-tile-dir",
                TILES,
                "--mjolnir-tile-extract",
                TAR,
                "--mjolnir-timezone",
                os.path.join(WORK, "timezones.sqlite"),
                "--mjolnir-admin",
                ADMINS,
            ],
            check=True,
            stdout=handle,
        )
    with open(CONFIG, "r", encoding="utf-8") as handle:
        config = handle.read()
    config = re.sub(
        r'"max_exclude_polygons_length":\s*\d+',
        '"max_exclude_polygons_length": 100000',
        config,
    )
    config = re.sub(
        r'"max_alternates":\s*\d+',
        '"max_alternates": 6',
        config,
    )
    with open(CONFIG, "w", encoding="utf-8") as handle:
        handle.write(config)
    subprocess.run(
        ["valhalla_build_tiles", "-c", CONFIG, PBF],
        check=True,
    )
    with open(TIMEZONES, "wb") as handle:
        subprocess.run(
            ["valhalla_build_timezones"],
            check=True,
            stdout=handle,
        )
    subprocess.run(
        ["valhalla_build_admins", "-c", CONFIG, PBF],
        check=True,
    )
    subprocess.run(
        ["valhalla_build_extract", "-c", CONFIG],
        check=True,
    )
    if not os.path.exists(TAR) or os.path.getsize(TAR) == 0:
        raise RuntimeError("tiles.tar was not created")


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload(pbf_md5: str) -> None:
    if not BUCKET:
        raise RuntimeError("VALHALLA_TILES_BUCKET is required")
    if not PUBLIC_BUCKET:
        raise RuntimeError("VALHALLA_PUBLIC_BUCKET is required")
    version = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    client = storage.Client()
    private = client.bucket(BUCKET)
    public = client.bucket(PUBLIC_BUCKET)
    artifacts = {}
    for source, name in (
        (TAR, "tiles.tar"),
        (ADMINS, "admins.sqlite"),
        (TIMEZONES, "timezones.sqlite"),
    ):
        artifacts[name] = {
            "sha256": sha256(source),
            "size": os.path.getsize(source),
        }
        private.blob(
            f"{PREFIX}/versions/{version}/{name}"
        ).upload_from_filename(source)
        private.blob(f"{PREFIX}/current/{name}").upload_from_filename(source)
        public.blob(
            f"{PUBLIC_PREFIX}/{name}"
        ).upload_from_filename(source)
    manifest = {
        "version": version,
        "builtAt": datetime.now(timezone.utc).isoformat(),
        "source": OSM_URL,
        "pbfMd5": pbf_md5,
        "tilesBytes": os.path.getsize(TAR),
        "artifacts": artifacts,
    }
    body = json.dumps(manifest, indent=2)
    private.blob(
        f"{PREFIX}/versions/{version}/manifest.json"
    ).upload_from_string(body, content_type="application/json")
    private.blob(
        f"{PREFIX}/current/manifest.json"
    ).upload_from_string(body, content_type="application/json")
    manifest_blob = public.blob(f"{PUBLIC_PREFIX}/manifest.json")
    manifest_blob.cache_control = "no-cache"
    manifest_blob.upload_from_string(
        body,
        content_type="application/json",
    )
    print(json.dumps(manifest, indent=2))


def main() -> None:
    md5 = download()
    build()
    upload(md5)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"valhalla tile refresh failed: {error}", file=sys.stderr)
        raise
