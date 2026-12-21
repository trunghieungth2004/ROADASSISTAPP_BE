#!/usr/bin/env python3
import argparse
import base64
import gzip
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

MAX_MERCATOR_LAT = 85.05112878
TILE_SIZE = 256
BLOCK_TILES = 8
BLOCK_PIXELS = TILE_SIZE * BLOCK_TILES
FONT_CDN = "https://tiles.openfreemap.org/fonts"


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--osm-url", default=os.environ.get(
        "WATCH_TILES_OSM_URL",
        "https://download.geofabrik.de/asia/vietnam-latest.osm.pbf",
    ))
    parser.add_argument("--boundary", default="/app/hcmc_boundary.json")
    parser.add_argument("--themes", default=os.environ.get("WATCH_TILES_THEMES", "light,dark"))
    parser.add_argument("--zmin", type=int, default=int(os.environ.get("WATCH_TILES_ZMIN", "14")))
    parser.add_argument("--zmax", type=int, default=int(os.environ.get("WATCH_TILES_ZMAX", "17")))
    parser.add_argument("--quality", type=int, default=int(os.environ.get("WATCH_TILES_WEBP_QUALITY", "70")))
    parser.add_argument("--version", default=os.environ.get("WATCH_TILES_VERSION") or
                        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    parser.add_argument("--out", default=os.environ.get("WATCH_TILES_OUT", "/tmp/watch-tiles-out"))
    parser.add_argument("--work", default=os.environ.get("WATCH_TILES_WORK", "/tmp/watch-tiles-work"))
    parser.add_argument("--planetiler-classpath", default=os.environ.get("PLANETILER_CLASSPATH", "/opt/planetiler/classpath"))
    parser.add_argument("--heap", default=os.environ.get("WATCH_TILES_HEAP", "6g"))
    parser.add_argument("--bucket", default=os.environ.get("WATCH_TILES_BUCKET", ""))
    parser.add_argument("--prefix", default=os.environ.get("WATCH_TILES_PREFIX", "watch-tiles"))
    parser.add_argument("--public-base", default=os.environ.get("WATCH_TILES_PUBLIC_BASE", ""))
    parser.add_argument("--keep-versions", type=int, default=int(os.environ.get("WATCH_TILES_KEEP_VERSIONS", "4")))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-render", action="store_true")
    return parser.parse_args()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, target, label):
    target = Path(target)
    if target.exists() and target.stat().st_size > 0:
        print(f"[watch-tiles] reusing {label}: {target}", flush=True)
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    print(f"[watch-tiles] downloading {label}: {url}", flush=True)
    request = urllib.request.Request(url, headers={"User-Agent": "RoadAssistWatchTiles/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, open(temporary, "wb") as handle:
        shutil.copyfileobj(response, handle, length=1024 * 1024)
    os.replace(temporary, target)
    return target


def build_vector_tiles(args, work):
    mbtiles = work / "vector.mbtiles"
    if args.skip_render:
        return mbtiles
    if mbtiles.exists() and mbtiles.stat().st_size > 0:
        print(f"[watch-tiles] reusing vector tiles: {mbtiles}", flush=True)
        return mbtiles
    osm = work / "vietnam.osm.pbf"
    download(args.osm_url, osm, "OSM extract")
    command = [
        "java",
        "--enable-native-access=ALL-UNNAMED",
        f"-Xmx{args.heap}",
        "-cp",
        f"@{args.planetiler_classpath}",
        "com.onthegomap.planetiler.Main",
        f"--osm-path={osm}",
        f"--output={mbtiles}",
        "--force",
        "--languages=vi,en",
    ]
    print("[watch-tiles] running planetiler", flush=True)
    subprocess.run(command, check=True)
    if not mbtiles.exists() or mbtiles.stat().st_size == 0:
        raise RuntimeError("planetiler produced no vector tiles")
    return mbtiles


def load_boundary(path):
    data = json.load(open(path, encoding="utf-8"))
    polygons = []
    for polygon in data.get("polygons", []):
        ring = []
        for point in polygon:
            lat, lng = float(point[0]), float(point[1])
            ring.append((lat, lng))
        if len(ring) >= 3:
            polygons.append(ring)
    if not polygons:
        raise RuntimeError("boundary has no polygons")
    return data, polygons


def tile_x(lng, z):
    return (lng + 180.0) / 360.0 * (2 ** z)


def tile_y(lat, z):
    lat = max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat))
    rad = math.radians(lat)
    return (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * (2 ** z)


def tile_center_latlon(x, y, z):
    n = 2 ** z
    lng = (x + 0.5) / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 0.5) / n)))
    return math.degrees(lat_rad), lng


def _edge_cells(cells, x0, y0, x1, y1, limit):
    dx = x1 - x0
    dy = y1 - y0
    if dx == 0.0 and dy == 0.0:
        tx = int(math.floor(x0))
        ty = int(math.floor(y0))
        if 0 <= tx < limit and 0 <= ty < limit:
            cells.add((tx, ty))
        return
    cuts = [0.0, 1.0]
    if dx != 0.0:
        lo = int(math.floor(min(x0, x1)))
        hi = int(math.floor(max(x0, x1)))
        for line in range(lo + 1, hi + 1):
            t = (line - x0) / dx
            if 0.0 < t < 1.0:
                cuts.append(t)
    if dy != 0.0:
        lo = int(math.floor(min(y0, y1)))
        hi = int(math.floor(max(y0, y1)))
        for line in range(lo + 1, hi + 1):
            t = (line - y0) / dy
            if 0.0 < t < 1.0:
                cuts.append(t)
    cuts.sort()
    for start, stop in zip(cuts, cuts[1:]):
        if stop - start <= 1e-12:
            continue
        t = (start + stop) * 0.5
        tx = int(math.floor(x0 + dx * t))
        ty = int(math.floor(y0 + dy * t))
        if 0 <= tx < limit and 0 <= ty < limit:
            cells.add((tx, ty))


def ring_bbox(ring):
    lats = [point[0] for point in ring]
    lngs = [point[1] for point in ring]
    return min(lats), max(lats), min(lngs), max(lngs)


def tiles_for_zoom(z, polygons):
    limit = 2 ** z
    rings = []
    min_tx = min_ty = float("inf")
    max_tx = max_ty = float("-inf")
    for ring in polygons:
        points = []
        for lat, lng in ring:
            tx = tile_x(lng, z)
            ty = tile_y(lat, z)
            points.append((tx, ty))
            min_tx = min(min_tx, tx)
            max_tx = max(max_tx, tx)
            min_ty = min(min_ty, ty)
            max_ty = max(max_ty, ty)
        rings.append(points)
    x0 = max(0, int(math.floor(min_tx)))
    y0 = max(0, int(math.floor(min_ty)))
    x1 = min(limit - 1, int(math.floor(max_tx)))
    y1 = min(limit - 1, int(math.floor(max_ty)))
    if x1 < x0 or y1 < y0:
        return []
    width = x1 - x0 + 1
    height = y1 - y0 + 1
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    for points in rings:
        draw.polygon([(x - x0, y - y0) for x, y in points], fill=255)
    cells = set()
    for points in rings:
        previous = points[-1]
        for current in points:
            _edge_cells(cells, previous[0], previous[1], current[0], current[1], limit)
            previous = current
    pixels = image.tobytes()
    for index, value in enumerate(pixels):
        if value:
            ty = index // width
            tx = index - ty * width + x0
            ty += y0
            if x0 <= tx <= x1 and y0 <= ty <= y1:
                cells.add((tx, ty))
    return [(z, tx, ty) for tx, ty in sorted(cells)]


def block_center_latlon(bx, by, z):
    n = 2 ** z
    tx = bx * BLOCK_TILES + BLOCK_TILES / 2.0
    ty = by * BLOCK_TILES + BLOCK_TILES / 2.0
    lng = tx / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * ty / n))))
    return [round(lng, 8), round(lat, 8)]


class TileServer:
    def __init__(self, mbtiles, root, font_cache, font_root=""):
        self.mbtiles = str(mbtiles)
        self.root = Path(root)
        self.font_cache = Path(font_cache)
        self.font_root = Path(font_root) if font_root else self.root / "fonts"
        self.server = None
        self.thread = None
        self.port = None

    def start(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                path = urllib.parse.unquote(parsed.path)
                if path.startswith("/tiles/"):
                    self.serve_tile(path)
                elif path.startswith("/fonts/"):
                    self.serve_font(path)
                else:
                    target = outer.root / path.lstrip("/")
                    if target.exists() and target.is_file():
                        data = target.read_bytes()
                        content_type = "application/javascript" if path.endswith(".js") else (
                            "text/css" if path.endswith(".css") else "text/html"
                        )
                        self.send_response(200)
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                    else:
                        self.send_response(404)
                        self.end_headers()

            def serve_tile(self, path):
                try:
                    parts = path.strip("/").split("/")
                    z, x, y = int(parts[1]), int(parts[2]), int(parts[3].split(".")[0])
                    tms_y = (2 ** z) - 1 - y
                    connection = sqlite3.connect(outer.mbtiles, timeout=30)
                    row = connection.execute(
                        "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                        (z, x, tms_y),
                    ).fetchone()
                    connection.close()
                except Exception:
                    row = None
                if not row:
                    self.send_response(204)
                    self.end_headers()
                    return
                data = bytes(row[0])
                if data[:2] == b"\x1f\x8b":
                    try:
                        data = gzip.decompress(data)
                    except OSError:
                        pass
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def serve_font(self, path):
                parts = path.strip("/").split("/")
                if len(parts) < 3:
                    self.send_response(404)
                    self.end_headers()
                    return
                stack = parts[1]
                filename = parts[2]
                candidates = (
                    outer.font_root / stack / filename,
                    outer.font_cache / stack / filename,
                )
                target = next((candidate for candidate in candidates if candidate.exists()), None)
                if target is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def style_for(theme, root, port):
    style_path = Path(root) / f"style-{theme}.json"
    style = json.loads(style_path.read_text(encoding="utf-8"))
    style["sources"]["omt"]["tiles"] = [f"http://127.0.0.1:{port}/tiles/{{z}}/{{x}}/{{y}}.pbf"]
    style["glyphs"] = f"http://127.0.0.1:{port}/fonts/{{fontstack}}/{{range}}.pbf"
    return style


def start_xvfb():
    if os.environ.get("DISPLAY"):
        return None
    display = ":99"
    socket = Path("/tmp/.X11-unix/X99")
    process = subprocess.Popen(
        ["Xvfb", display, "-screen", "0", f"{BLOCK_PIXELS + 512}x{BLOCK_PIXELS + 512}x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 15
    while time.time() < deadline:
        if socket.exists():
            break
        if process.poll() is not None:
            raise RuntimeError("Xvfb failed to start")
        time.sleep(0.1)
    else:
        process.terminate()
        raise RuntimeError("Xvfb did not become ready")
    os.environ["DISPLAY"] = display
    return process


def stop_xvfb(process):
    if process is None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def render_theme(args, theme, blocks, out_dir, server, root):
    browser_args = [
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-gl=angle",
        "--use-angle=gl",
        "--ignore-gpu-blocklist",
    ]
    style = style_for(theme, root, server.port)
    count = 0
    created_dirs = set()
    started = time.time()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False, args=browser_args)
        context = browser.new_context(
            viewport={"width": BLOCK_PIXELS, "height": BLOCK_PIXELS},
            device_scale_factor=1,
        )
        page = context.new_page()
        page.set_default_timeout(30000)
        page.goto(f"http://127.0.0.1:{server.port}/render.html", wait_until="load")
        ready = page.evaluate(
            "(args) => window.initMap(args.style, args.size, args.size)",
            {"style": style, "size": BLOCK_PIXELS},
        )
        if not ready:
            raise RuntimeError(f"map style failed to load for theme {theme}")
        for index, (block_key, tiles) in enumerate(blocks.items()):
            z, bx, by = block_key
            center = block_center_latlon(bx, by, z)
            ok = page.evaluate(
                "async (args) => await window.renderBlock(args.center, args.zoom)",
                {"center": center, "zoom": z - 1},
            )
            if not ok:
                print(f"[watch-tiles] block render timeout {theme} {block_key}", flush=True)
            encoded = page.evaluate(
                "async (args) => await window.extractTiles(args.tiles, args.bx, args.by, args.size, args.quality)",
                {
                    "tiles": [[z, tx, ty] for _, tx, ty in tiles],
                    "bx": bx,
                    "by": by,
                    "size": TILE_SIZE,
                    "quality": args.quality,
                },
            )
            for key, value in encoded.items():
                tz, tx, ty = key.split("/")
                target = out_dir / theme / tz / tx / f"{ty}.webp"
                parent = target.parent
                if parent not in created_dirs:
                    parent.mkdir(parents=True, exist_ok=True)
                    created_dirs.add(parent)
                target.write_bytes(base64.b64decode(value))
                count += 1
            if index > 0 and index % 100 == 0:
                elapsed = max(time.time() - started, 1e-6)
                print(
                    f"[watch-tiles] {theme} blocks {index + 1}/{len(blocks)} tiles={count} rate={(index + 1) / elapsed:.2f}/s",
                    flush=True,
                )
        context.close()
        browser.close()
    return count


def make_blocks(selected):
    blocks = {}
    for z, x, y in selected:
        bx, by = x // BLOCK_TILES, y // BLOCK_TILES
        blocks.setdefault((z, bx, by), []).append((z, x, y))
    return blocks


def write_manifest(args, out_dir, version, themes, tile_counts, boundary, bundle_path, bundle_bytes, bundle_sha):
    boxes = [ring_bbox(ring) for ring in boundary]
    min_lat = min(box[0] for box in boxes)
    max_lat = max(box[1] for box in boxes)
    min_lng = min(box[2] for box in boxes)
    max_lng = max(box[3] for box in boxes)
    public_base = args.public_base.rstrip("/") if args.public_base else (
        f"https://storage.googleapis.com/{args.bucket}/{args.prefix.strip('/')}" if args.bucket else ""
    )
    manifest = {
        "version": version,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "format": "watch-tiles-v1",
        "tileSize": TILE_SIZE,
        "zoom": {"min": args.zmin, "max": args.zmax},
        "themes": themes,
        "bounds": {
            "minLat": round(min_lat, 6),
            "maxLat": round(max_lat, 6),
            "minLng": round(min_lng, 6),
            "maxLng": round(max_lng, 6),
        },
        "tileCount": tile_counts,
        "totalTiles": sum(tile_counts.values()),
        "bytes": bundle_bytes,
        "sha256": bundle_sha,
        "attribution": "© OpenStreetMap contributors",
    }
    if public_base:
        manifest["baseUrl"] = f"{public_base}/current"
        manifest["url"] = f"{public_base}/versions/{version}/{bundle_path.name}"
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def bundle_output(out_dir, version):
    bundle_path = out_dir.parent / f"watch-tiles-{version}.tar.gz"
    with tarfile.open(bundle_path, "w:gz") as archive:
        for entry in sorted(out_dir.iterdir()):
            archive.add(entry, arcname=entry.name)
    return bundle_path, bundle_path.stat().st_size, sha256_file(bundle_path)


def prune_versions(bucket, prefix: str, current_version: str, keep: int) -> list[str]:
    root = f"{prefix}/versions/"
    versions = set()
    for blob in bucket.list_blobs(prefix=root):
        relative = blob.name[len(root):]
        if "/" not in relative:
            continue
        version = relative.split("/", 1)[0]
        if version and version != current_version:
            versions.add(version)
    ordered = sorted(versions, reverse=True)
    keep_extra = max(0, max(1, keep) - 1)
    removed = []
    for version in ordered[keep_extra:]:
        for blob in bucket.list_blobs(prefix=f"{root}{version}/"):
            blob.delete()
        removed.append(version)
    return removed


def upload_output(args, version, bundle_path, manifest):
    from google.cloud import storage

    client = storage.Client()
    bucket = client.bucket(args.bucket)
    prefix = args.prefix.strip("/")
    immutable = "public, max-age=31536000, immutable"
    bundle_blob = bucket.blob(f"{prefix}/versions/{version}/{bundle_path.name}")
    bundle_blob.cache_control = immutable
    bundle_blob.upload_from_filename(str(bundle_path), content_type="application/gzip")
    manifest_data = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    version_manifest = bucket.blob(f"{prefix}/versions/{version}/manifest.json")
    version_manifest.cache_control = immutable
    version_manifest.upload_from_string(manifest_data, content_type="application/json")
    current_manifest = bucket.blob(f"{prefix}/current/manifest.json")
    current_manifest.cache_control = "no-cache, max-age=0"
    current_manifest.upload_from_string(manifest_data, content_type="application/json")
    removed = prune_versions(bucket, prefix, version, args.keep_versions)
    print(f"[watch-tiles] uploaded gs://{args.bucket}/{prefix}/current/manifest.json", flush=True)
    if removed:
        print(f"[watch-tiles] pruned versions: {','.join(removed)}", flush=True)


def main():
    args = parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    out_dir = Path(args.out)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    themes = [theme.strip() for theme in args.themes.split(",") if theme.strip()]
    for theme in themes:
        if theme not in {"light", "dark"}:
            raise RuntimeError(f"unsupported theme: {theme}")
    boundary_data, boundary = load_boundary(args.boundary)
    vector = build_vector_tiles(args, work)
    tiles = []
    for z in range(args.zmin, args.zmax + 1):
        zoom_tiles = tiles_for_zoom(z, boundary)
        print(f"[watch-tiles] zoom {z} tiles {len(zoom_tiles)}", flush=True)
        tiles.extend(zoom_tiles)
    if not tiles:
        raise RuntimeError("no tiles selected")
    font_cache = work / "fonts"
    root = Path(__file__).resolve().parent
    os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")
    xvfb = start_xvfb()
    server = TileServer(vector, root, font_cache, root / "fonts")
    server.start()
    tile_counts = {}
    try:
        for theme in themes:
            blocks = make_blocks(tiles)
            tile_counts[theme] = render_theme(args, theme, blocks, out_dir, server, root)
    finally:
        server.stop()
        stop_xvfb(xvfb)
    manifest_placeholder = write_manifest(
        args, out_dir, args.version, themes, tile_counts, boundary, Path("bundle.tar.gz"), 0, ""
    )
    (out_dir / "manifest.json").write_text(json.dumps(manifest_placeholder, indent=2) + "\n", encoding="utf-8")
    bundle_path, bundle_bytes, bundle_sha = bundle_output(out_dir, args.version)
    manifest = write_manifest(
        args, out_dir, args.version, themes, tile_counts, boundary, bundle_path, bundle_bytes, bundle_sha
    )
    if args.dry_run or not args.bucket:
        print(f"[watch-tiles] dry run complete: {out_dir} bundle={bundle_path} bytes={bundle_bytes}", flush=True)
        return
    upload_output(args, args.version, bundle_path, manifest)
    print(json.dumps(manifest, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
