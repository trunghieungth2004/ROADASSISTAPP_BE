#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def fetch_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def download(url: str, target: str, timeout: float) -> None:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        with open(target, "wb") as handle:
            shutil.copyfileobj(response, handle)


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def artifact_list(manifest: dict) -> list[dict]:
    artifacts = manifest.get("artifacts")
    if isinstance(artifacts, dict):
        return [
            {"name": name, **value}
            for name, value in artifacts.items()
            if isinstance(value, dict)
        ]
    files = manifest.get("files")
    if isinstance(files, list):
        return [item for item in files if isinstance(item, dict)]
    raise ValueError("manifest has no artifacts")


def atomic_current(tiles_dir: str, version: str) -> None:
    os.makedirs(tiles_dir, exist_ok=True)
    target = os.path.join("..", "versions", version)
    temporary = os.path.join(tiles_dir, f".current-{os.getpid()}")
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    os.symlink(target, temporary)
    os.replace(temporary, os.path.join(tiles_dir, "current"))


def current_version(tiles_dir: str) -> str | None:
    try:
        target = os.readlink(os.path.join(tiles_dir, "current"))
    except OSError:
        return None
    return os.path.basename(target.rstrip("/"))


def atomic_write_json(path: str, payload: dict) -> None:
    temporary = f"{path}.{os.getpid()}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_manifest(version_dir: str, manifest: dict) -> None:
    if not os.path.isdir(version_dir):
        raise ValueError(f"version directory missing: {version_dir}")
    atomic_write_json(os.path.join(version_dir, "manifest.json"), manifest)


def verify_engine(url: str, seconds: float) -> None:
    deadline = time.monotonic() + max(0.0, seconds)
    last_error = "not started"
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except Exception as error:
            last_error = str(error)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"engine health check failed: {last_error}")
        time.sleep(0.5)


def prune_versions(versions_dir: str, current: str, keep: int) -> None:
    entries = []
    for name in os.listdir(versions_dir):
        path = os.path.join(versions_dir, name)
        if os.path.isdir(path) and name != current:
            entries.append((os.path.getmtime(path), path))
    entries.sort(reverse=True)
    for _, path in entries[max(0, keep - 1):]:
        shutil.rmtree(path, ignore_errors=True)


def restart_engine(compose_dir: str) -> None:
    subprocess.run(
        ["docker", "compose", "--profile", "routing", "restart", "valhalla"],
        cwd=compose_dir,
        check=True,
    )


def sync(args: argparse.Namespace) -> dict:
    os.umask(0o002)
    root = os.path.abspath(args.root)
    versions_dir = os.path.join(root, "versions")
    tiles_dir = os.path.join(root, "tiles")
    state_path = os.path.join(root, "state.json")
    os.makedirs(versions_dir, exist_ok=True)
    os.makedirs(tiles_dir, exist_ok=True)

    manifest = fetch_json(args.manifest_url, args.timeout)
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise ValueError("manifest version is empty")
    previous = {}
    try:
        with open(state_path, encoding="utf-8") as handle:
            previous = json.load(handle)
    except (OSError, json.JSONDecodeError):
        pass
    if previous.get("version") == version and not args.force:
        final = os.path.join(versions_dir, version)
        repaired = False
        if os.path.isdir(final):
            manifest_path = os.path.join(final, "manifest.json")
            expected = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
            try:
                with open(manifest_path, encoding="utf-8") as handle:
                    current_manifest = handle.read()
            except OSError:
                current_manifest = ""
            if current_manifest != expected:
                write_manifest(final, manifest)
                repaired = True
            if current_version(tiles_dir) != version:
                atomic_current(tiles_dir, version)
                repaired = True
        return {
            "changed": False,
            "version": version,
            "syncedAt": previous.get("syncedAt"),
            "repaired": repaired,
        }

    artifacts = artifact_list(manifest)
    if not artifacts:
        raise ValueError("manifest artifact list is empty")
    base = args.manifest_url.rsplit("/", 1)[0]
    staging = os.path.join(versions_dir, f".{version}-{os.getpid()}")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    installed = {}
    try:
        for artifact in artifacts:
            name = os.path.basename(str(artifact.get("name") or ""))
            if not name or name in installed:
                raise ValueError(f"invalid artifact name: {name}")
            source = str(artifact.get("url") or f"{base}/{name}")
            target = os.path.join(staging, name)
            download(source, target, args.timeout)
            expected_sha = str(artifact.get("sha256") or "").strip()
            expected_md5 = str(artifact.get("md5") or "").strip()
            actual_sha = sha256(target)
            actual_md5 = md5(target)
            if expected_sha and actual_sha != expected_sha:
                raise ValueError(f"checksum mismatch for {name}")
            if expected_md5 and actual_md5 != expected_md5:
                raise ValueError(f"md5 mismatch for {name}")
            if artifact.get("size") is not None:
                size = int(artifact["size"])
                if os.path.getsize(target) != size:
                    raise ValueError(f"size mismatch for {name}")
            installed[name] = {
                "sha256": actual_sha,
                "md5": actual_md5,
                "size": os.path.getsize(target),
            }
        write_manifest(staging, manifest)
        final = os.path.join(versions_dir, version)
        shutil.rmtree(final, ignore_errors=True)
        os.replace(staging, final)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    previous_version = previous.get("version") or current_version(tiles_dir)
    previous_state = dict(previous) if previous else {}
    atomic_current(tiles_dir, version)
    state = {
        "version": version,
        "syncedAt": now(),
        "artifacts": installed,
        "manifest": manifest,
    }
    atomic_write_json(state_path, state)
    if not args.no_restart:
        status_url = getattr(args, "status_url", "http://127.0.0.1:8002/status")
        verify_seconds = float(getattr(args, "verify_seconds", 30.0))
        try:
            restart_engine(args.compose_dir)
            verify_engine(status_url, verify_seconds)
        except Exception as error:
            if previous_version and os.path.isdir(os.path.join(versions_dir, previous_version)):
                atomic_current(tiles_dir, previous_version)
                if previous_state:
                    atomic_write_json(state_path, previous_state)
                try:
                    restart_engine(args.compose_dir)
                except Exception:
                    pass
                raise RuntimeError(
                    f"restart failed and rolled back to {previous_version}: {error}"
                ) from error
            raise
    prune_versions(versions_dir, version, max(1, args.keep))
    return {
        "changed": True,
        "version": version,
        "syncedAt": state["syncedAt"],
        "artifacts": sorted(installed),
        "restarted": not args.no_restart,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--manifest-url", required=True)
    parser.add_argument("--compose-dir", default="/home/archlinux/roadassist-radio")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--keep", type=int, default=2)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    parser.add_argument("--status-url", default="http://127.0.0.1:8002/status")
    parser.add_argument("--verify-seconds", type=float, default=30.0)
    args = parser.parse_args()
    os.makedirs(args.root, exist_ok=True)
    lock_path = os.path.join(args.root, "sync.lock")
    with open(lock_path, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"ok": False, "error": "sync already running"}))
            raise SystemExit(0)
        try:
            result = sync(args)
        except Exception as error:
            print(json.dumps({
                "ok": False,
                "error": str(error)[:500],
                "at": now(),
            }, ensure_ascii=False))
            raise SystemExit(1)
        print(json.dumps({"ok": True, **result}, ensure_ascii=False))


if __name__ == "__main__":
    main()
