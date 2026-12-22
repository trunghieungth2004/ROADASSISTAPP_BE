#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ALLOWED_THEMES = {"light", "dark"}


def now():
    return datetime.now(timezone.utc).isoformat()


def fetch_json(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "RoadAssistWatchTiles/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def download(url, target, timeout, expected_bytes=None):
    request = urllib.request.Request(url, headers={"User-Agent": "RoadAssistWatchTiles/1.0"})
    written = 0
    with urllib.request.urlopen(request, timeout=timeout) as response, open(target, "wb") as handle:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if expected_bytes and expected_bytes > 0 and written > expected_bytes:
                raise RuntimeError("download exceeded manifest size")
            handle.write(chunk)
    if expected_bytes and expected_bytes > 0 and written != expected_bytes:
        raise RuntimeError(f"download size mismatch: {written} != {expected_bytes}")
    return written


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_manifest(manifest):
    if not isinstance(manifest, dict):
        raise RuntimeError("manifest is not an object")
    if manifest.get("format") != "watch-tiles-v1":
        raise RuntimeError("unsupported watch tiles manifest format")
    version = str(manifest.get("version") or "").strip()
    if not VERSION_RE.match(version):
        raise RuntimeError(f"invalid manifest version: {version!r}")
    url = str(manifest.get("url") or "").strip()
    if not url:
        raise RuntimeError("manifest url is missing")
    digest = str(manifest.get("sha256") or "").strip()
    if not SHA_RE.match(digest):
        raise RuntimeError("manifest sha256 is invalid")
    themes = manifest.get("themes")
    if not isinstance(themes, list) or not themes or not set(themes).issubset(ALLOWED_THEMES):
        raise RuntimeError("manifest themes are invalid")
    return version, url, digest.lower(), themes


def read_current(current):
    try:
        target = os.readlink(current)
    except OSError:
        return None
    return Path(target).name


def atomic_symlink(current, version):
    temporary = current.parent / f".current-{os.getpid()}"
    try:
        temporary.unlink()
    except FileNotFoundError:
        pass
    os.symlink(os.path.join("versions", version), temporary)
    os.replace(temporary, current)


def atomic_json(path, payload):
    temporary = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def read_state(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def record_check_state(path, status, version=None, error=None):
    state = read_state(path)
    state["lastCheckAt"] = now()
    state["lastCheckStatus"] = status
    if version is not None:
        state["lastCheckedVersion"] = version
    if error:
        state["lastError"] = str(error)[:300]
    else:
        state.pop("lastError", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, state)


def extract_bundle(bundle, target):
    with tarfile.open(bundle, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            normalized = os.path.normpath(member.name)
            if member.name.startswith("/") or normalized.startswith("..") or "/../" in member.name:
                raise RuntimeError(f"unsafe bundle path: {member.name}")
            if member.issym() or member.islnk():
                raise RuntimeError(f"links are not allowed in bundle: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise RuntimeError(f"unsupported bundle member type: {member.name}")
        archive.extractall(target, members=members, filter="data")


def validate_extracted(version_dir, manifest):
    themes = manifest.get("themes") or []
    total = 0
    for theme in themes:
        theme_dir = version_dir / theme
        if not theme_dir.is_dir():
            raise RuntimeError(f"missing theme directory: {theme}")
        count = sum(1 for _ in theme_dir.rglob("*.webp"))
        if count == 0:
            raise RuntimeError(f"theme has no tiles: {theme}")
        expected = manifest.get("tileCount")
        if isinstance(expected, dict) and isinstance(expected.get(theme), int):
            if expected[theme] != count:
                raise RuntimeError(f"tile count mismatch for {theme}: {count} != {expected[theme]}")
        total += count
    if total == 0:
        raise RuntimeError("bundle contains no tiles")
    return total


def prune_versions(versions_dir, current_version, keep):
    candidates = []
    for entry in versions_dir.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if entry.name == current_version:
            continue
        candidates.append((entry.stat().st_mtime, entry))
    candidates.sort(reverse=True)
    keep_extra = max(0, keep - 1)
    for _, entry in candidates[keep_extra:]:
        shutil.rmtree(entry, ignore_errors=True)


def sync(args):
    root = Path(args.root).resolve()
    state_root = root / "runtime" / "watch-tiles"
    versions_dir = state_root / "versions"
    current = state_root / "current"
    state_path = state_root / "state.json"
    lock_path = state_root / "sync.lock"
    versions_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[watch-tiles-sync] another sync is running", flush=True)
            return 0
        current_version = read_current(current)
        if args.seed_only and current_version:
            print(f"[watch-tiles-sync] seed skipped; current={current_version}", flush=True)
            return 0
        manifest = fetch_json(args.manifest_url, args.timeout)
        version, url, digest, themes = validate_manifest(manifest)
        current_dir = versions_dir / current_version if current_version else None
        if (
            not args.force
            and current_version == version
            and current_dir is not None
            and current_dir.is_dir()
            and (current_dir / "manifest.json").exists()
        ):
            record_check_state(state_path, "up_to_date", version)
            print(f"[watch-tiles-sync] up to date: {version}", flush=True)
            return 0
        timestamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        download_path = state_root / f".download-{version}-{os.getpid()}.tar.gz"
        temp_dir = versions_dir / f".tmp-{version}-{os.getpid()}"
        try:
            if temp_dir.exists():
                shutil.rmtree(temp_dir)
            temp_dir.mkdir(parents=True)
            print(f"[watch-tiles-sync] downloading {version} from {url}", flush=True)
            downloaded = download(url, download_path, args.timeout, manifest.get("bytes"))
            actual = sha256_file(download_path)
            if actual != digest:
                raise RuntimeError(f"sha256 mismatch: {actual} != {digest}")
            extract_bundle(download_path, temp_dir)
            (temp_dir / "manifest.json").write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            tiles = validate_extracted(temp_dir, manifest)
            final_dir = versions_dir / version
            if final_dir.exists():
                if final_dir.resolve() == (current.resolve() if current.exists() else None):
                    current_version = None
                    try:
                        current.unlink()
                    except FileNotFoundError:
                        pass
                shutil.rmtree(final_dir)
            os.replace(temp_dir, final_dir)
            atomic_symlink(current, version)
            checked_at = now()
            state = {
                "status": "updated",
                "version": version,
                "previous": current_version,
                "at": checked_at,
                "lastCheckAt": checked_at,
                "lastCheckStatus": "updated",
                "lastCheckedVersion": version,
                "manifestUrl": args.manifest_url,
                "url": url,
                "sha256": digest,
                "bytes": downloaded,
                "tiles": tiles,
                "themes": themes,
            }
            atomic_json(state_path, state)
            prune_versions(versions_dir, version, max(1, args.keep))
            print(f"[watch-tiles-sync] updated to {version} tiles={tiles} bytes={downloaded}", flush=True)
            return 0
        finally:
            try:
                download_path.unlink()
            except FileNotFoundError:
                pass
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=os.environ.get("WATCH_TILES_ROOT", "/home/archlinux/roadassist-watch-tiles"))
    parser.add_argument("--manifest-url", default=os.environ.get("WATCH_TILES_MANIFEST_URL", ""))
    parser.add_argument("--keep", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--seed-only", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not args.manifest_url:
        print("[watch-tiles-sync] --manifest-url is required", file=sys.stderr)
        return 2
    try:
        return sync(args)
    except Exception as error:
        try:
            state_path = Path(args.root).resolve() / "runtime" / "watch-tiles" / "state.json"
            record_check_state(state_path, "failed", error=str(error))
        except Exception:
            pass
        print(f"[watch-tiles-sync] failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
