#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, time as clock_time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def fetch_json(url: str, timeout: int = 30) -> dict:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RoadAssistRadio/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def download(url: str, path: Path, timeout: int = 120) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RoadAssistRadio/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        with open(path, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def parse_clock(value: str) -> clock_time:
    hour, minute = value.split(":", 1)
    return clock_time(int(hour), int(minute))


def in_window(now: clock_time, start: str, end: str) -> bool:
    begin = parse_clock(start)
    finish = parse_clock(end)
    if begin <= finish:
        return begin <= now <= finish
    return now >= begin or now <= finish


def write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def read_current(gazetteer_dir: Path) -> str | None:
    current = gazetteer_dir / "current"
    try:
        target = os.readlink(current)
    except OSError:
        return None
    return Path(target).name


def set_current(gazetteer_dir: Path, version: str | None) -> None:
    current = gazetteer_dir / "current"
    temporary = gazetteer_dir / ".current.tmp"
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    if version is None:
        if current.exists() or current.is_symlink():
            current.unlink()
        return
    target = os.path.join("versions", version)
    os.symlink(target, temporary)
    os.replace(temporary, current)


def seed(root: Path, gazetteer_dir: Path, runtime_dir: Path) -> None:
    current = read_current(gazetteer_dir)
    if current and (
        gazetteer_dir / "versions" / current / "hcmc_gazetteer.json"
    ).exists():
        return
    baked = root / "data" / "hcmc_gazetteer.json"
    if not baked.exists():
        return
    version = "seed"
    target = gazetteer_dir / "versions" / version
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(baked, target / "hcmc_gazetteer.json")
    set_current(gazetteer_dir, version)
    write_state(
        gazetteer_dir / "state.json",
        {
            "status": "seeded",
            "version": version,
            "at": datetime.now(timezone.utc).isoformat(),
            "runtimeDir": str(runtime_dir),
        },
    )


def validate(
    root: Path,
    artifact: Path,
    boundary: Path,
    min_entries: int,
) -> dict:
    script = root / "scripts" / "validate_gazetteer.py"
    if not script.exists() or not boundary.exists():
        with open(artifact, encoding="utf-8") as handle:
            raw = json.load(handle)
        if not isinstance(raw, list) or len(raw) < min_entries:
            raise RuntimeError("artifact schema or entry count is invalid")
        return {"ok": True, "counts": {"entries": len(raw)}}
    temporary = artifact.with_suffix(".validation.json")
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--input",
            str(artifact),
            "--boundary",
            str(boundary),
            "--min-entries",
            str(min_entries),
            "--output",
            str(temporary),
        ],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=300,
    )
    if temporary.exists():
        report = json.loads(temporary.read_text(encoding="utf-8"))
        temporary.unlink()
    else:
        report = {
            "ok": False,
            "errors": [result.stderr.strip() or result.stdout.strip()],
        }
    if result.returncode != 0 or not report.get("ok"):
        errors = report.get("errors") or ["validation failed"]
        raise RuntimeError("; ".join(errors[:3]))
    return report


def restart(root: Path, compose_file: str, command: str, service: str) -> None:
    if command:
        argv = shlex.split(command)
    else:
        argv = [
            "docker",
            "compose",
            "-f",
            compose_file,
            "restart",
            service,
        ]
    subprocess.run(
        argv,
        cwd=str(root),
        check=True,
        timeout=180,
    )


def healthy(url: str, attempts: int = 30) -> bool:
    if not url:
        return True
    for _ in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if 200 <= response.status < 300:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(2)
    return False


def prune(gazetteer_dir: Path, current: str | None, keep: int) -> None:
    versions = gazetteer_dir / "versions"
    if not versions.exists():
        return
    directories = sorted(
        (
            path
            for path in versions.iterdir()
            if path.is_dir() and path.name != current
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in directories[max(0, keep - 1):]:
        shutil.rmtree(path, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--manifest-url", default=os.getenv(
        "RADIO_GAZETTEER_MANIFEST_URL",
        "",
    ))
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--gazetteer-dir", default="")
    parser.add_argument("--boundary", default="")
    parser.add_argument("--service", default="radio")
    parser.add_argument("--compose-file", default="docker-compose.yml")
    parser.add_argument("--restart-command", default="")
    parser.add_argument("--health-url", default="http://127.0.0.1:8090/health")
    parser.add_argument("--timezone", default=os.getenv(
        "RADIO_TIMEZONE",
        "Asia/Ho_Chi_Minh",
    ))
    parser.add_argument("--window-start", default="23:00")
    parser.add_argument("--window-end", default="04:45")
    parser.add_argument("--min-entries", type=int, default=30000)
    parser.add_argument("--keep", type=int, default=4)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--seed-only", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    runtime_dir = Path(args.runtime_dir).resolve() if args.runtime_dir else root / "runtime"
    gazetteer_dir = (
        Path(args.gazetteer_dir).resolve()
        if args.gazetteer_dir
        else runtime_dir / "gazetteer"
    )
    boundary = (
        Path(args.boundary).resolve()
        if args.boundary
        else root / "data" / "hcmc_boundary.json"
    )
    state_path = gazetteer_dir / "state.json"
    gazetteer_dir.mkdir(parents=True, exist_ok=True)
    seed(root, gazetteer_dir, runtime_dir)
    if args.seed_only:
        print(json.dumps({"status": "seeded", "current": read_current(gazetteer_dir)}))
        return
    if not args.manifest_url:
        raise SystemExit("--manifest-url or RADIO_GAZETTEER_MANIFEST_URL is required")
    now = datetime.now(ZoneInfo(args.timezone)).time()
    if not args.force and not args.dry_run and not in_window(
        now,
        args.window_start,
        args.window_end,
    ):
        write_state(
            state_path,
            {
                "status": "outside_window",
                "at": datetime.now(timezone.utc).isoformat(),
                "window": [args.window_start, args.window_end],
            },
        )
        print(json.dumps({"status": "outside_window"}))
        return
    current = read_current(gazetteer_dir)
    try:
        manifest = fetch_json(args.manifest_url)
    except (OSError, ValueError, urllib.error.URLError) as error:
        write_state(
            state_path,
            {
                "status": "manifest_error",
                "at": datetime.now(timezone.utc).isoformat(),
                "error": str(error),
            },
        )
        raise SystemExit(f"cannot fetch manifest: {error}")
    if int(manifest.get("schemaVersion") or 0) < 2:
        raise SystemExit("unsupported manifest schema")
    version = str(manifest.get("version") or "").strip()
    artifact_url = str(manifest.get("artifactUrl") or "").strip()
    expected_sha = str(manifest.get("artifactSha256") or "").strip()
    if not version or not artifact_url or not expected_sha:
        raise SystemExit("manifest is missing version, artifactUrl or artifactSha256")
    current_artifact = (
        gazetteer_dir / "versions" / current / "hcmc_gazetteer.json"
        if current
        else None
    )
    if current == version and current_artifact and current_artifact.exists():
        write_state(
            state_path,
            {
                "status": "current",
                "version": version,
                "at": datetime.now(timezone.utc).isoformat(),
                "artifactSha256": expected_sha,
            },
        )
        print(json.dumps({"status": "current", "version": version}))
        return
    target = gazetteer_dir / "versions" / version
    target.mkdir(parents=True, exist_ok=True)
    artifact = target / "hcmc_gazetteer.json"
    temporary = target / ".hcmc_gazetteer.tmp"
    try:
        download(artifact_url, temporary)
        actual_sha = sha256(temporary)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"artifact checksum mismatch: {actual_sha} != {expected_sha}"
            )
        expected_bytes = manifest.get("artifactBytes")
        if expected_bytes is not None and temporary.stat().st_size != int(expected_bytes):
            raise RuntimeError("artifact size mismatch")
        report = validate(root, temporary, boundary, args.min_entries)
        previous = current
        if args.dry_run:
            print(json.dumps({
                "status": "dry_run",
                "version": version,
                "counts": report.get("counts"),
            }))
            temporary.unlink(missing_ok=True)
            return
        os.replace(temporary, artifact)
        set_current(gazetteer_dir, version)
        restart(root, args.compose_file, args.restart_command, args.service)
        if not healthy(args.health_url):
            raise RuntimeError("radio health check failed after swap")
        prune(gazetteer_dir, version, args.keep)
        write_state(
            state_path,
            {
                "status": "updated",
                "version": version,
                "previous": previous,
                "at": datetime.now(timezone.utc).isoformat(),
                "artifactSha256": actual_sha,
                "counts": report.get("counts"),
            },
        )
        print(json.dumps({
            "status": "updated",
            "version": version,
            "previous": previous,
            "counts": report.get("counts"),
        }))
    except Exception as error:
        temporary.unlink(missing_ok=True)
        previous = read_current(gazetteer_dir)
        if previous != current:
            set_current(gazetteer_dir, current)
            try:
                restart(root, args.compose_file, args.restart_command, args.service)
                healthy(args.health_url)
            except Exception:
                pass
        write_state(
            state_path,
            {
                "status": "failed",
                "version": version,
                "current": current,
                "at": datetime.now(timezone.utc).isoformat(),
                "error": str(error),
            },
        )
        raise SystemExit(f"gazetteer sync failed: {error}")


if __name__ == "__main__":
    main()
