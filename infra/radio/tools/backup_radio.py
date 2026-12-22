#!/usr/bin/env python3
import argparse
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATABASES = ("radio.db", "queue.db")
SECRET_FILES = {".env", ".env.example", "radio.json"}
SECRET_PATTERNS = (
    re.compile(r"(?i)(token|secret|password|api[_-]?key)([=:]\s*)\S+"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"([?&](?:token|key|sig|signature|expires)=)[^&\s]+"),
)


def _sqlite_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(str(source), timeout=30)
    target_connection = sqlite3.connect(str(target), timeout=30)
    try:
        source_connection.backup(target_connection)
        result = target_connection.execute("PRAGMA integrity_check").fetchone()
        if not result or str(result[0]).lower() != "ok":
            raise RuntimeError(f"backup integrity check failed for {source.name}")
    finally:
        target_connection.close()
        source_connection.close()


def _sanitize_text(text: str) -> str:
    value = SECRET_PATTERNS[0].sub(r"\1\2***", text)
    value = SECRET_PATTERNS[1].sub("Bearer ***", value)
    return SECRET_PATTERNS[2].sub(r"\1***", value)


def _sanitize_sources(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sources = raw.get("sources") if isinstance(raw, dict) else None
    if not isinstance(sources, list):
        return None
    sanitized = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        item = dict(source)
        for key in ("url", "fallback_url", "fallback_urls"):
            if key in item:
                if isinstance(item[key], list):
                    item[key] = ["<redacted>"] * len(item[key])
                else:
                    item[key] = "<redacted>"
        sanitized.append(item)
    return {"sources": sanitized}


def _stage_files(
    root: Path,
    staging: Path,
    sanitized: bool,
) -> list[str]:
    runtime = root / "runtime"
    files: list[str] = []
    for name in DATABASES:
        source = runtime / name
        if not source.exists():
            continue
        target = staging / name
        _sqlite_copy(source, target)
        files.append(name)
    for name in (
        "location-overrides.json",
        "source-state.json",
        "radio-settings.json",
    ):
        source = runtime / name
        if not source.exists():
            continue
        shutil.copy2(source, staging / name)
        files.append(name)
    config_source = root / "config"
    config_target = staging / "config"
    if config_source.is_dir():
        config_target.mkdir(parents=True, exist_ok=True)
        for path in sorted(config_source.iterdir()):
            if not path.is_file():
                continue
            if path.name in SECRET_FILES:
                continue
            if path.name == "sources.json":
                sanitized_payload = _sanitize_sources(path)
                if sanitized_payload is not None:
                    (config_target / path.name).write_text(
                        json.dumps(sanitized_payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                continue
            if path.name.startswith("gate") and path.suffix == ".json":
                text = _sanitize_text(path.read_text(encoding="utf-8"))
                (config_target / path.name).write_text(text, encoding="utf-8")
                continue
        if any(config_target.iterdir()):
            files.append("config")
    gazetteer_state = runtime / "gazetteer" / "state.json"
    if gazetteer_state.exists():
        (staging / "gazetteer-state.json").write_text(
            _sanitize_text(gazetteer_state.read_text(encoding="utf-8")),
            encoding="utf-8",
        )
        files.append("gazetteer-state.json")
    metadata = {
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "sanitized": sanitized,
        "files": sorted(files),
        "hostBootId": _boot_id(),
    }
    (staging / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    files.append("metadata.json")
    return files


def _boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return None


def _archive(staging: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    with tarfile.open(temporary, "w:gz") as archive:
        for path in sorted(staging.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=str(path.relative_to(staging)))
    os.chmod(temporary, 0o600)
    os.replace(temporary, destination)


def _prune(directory: Path, keep: int) -> list[str]:
    if not directory.exists():
        return []
    archives = sorted(
        directory.glob("radio-backup-*.tar.gz"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for path in archives[max(1, keep):]:
        try:
            path.unlink()
            removed.append(str(path))
        except OSError:
            continue
    return removed


def create_backup(
    root: Path | str,
    output_dir: Path | str | None = None,
    external_dir: Path | str | None = None,
    keep: int = 14,
) -> dict:
    root = Path(root).resolve()
    output = Path(output_dir).resolve() if output_dir else root / "runtime" / "backups"
    output.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(output, 0o700)
    except OSError:
        pass
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    local_name = f"radio-backup-{stamp}.tar.gz"
    local_path = output / local_name
    external_path = None
    with tempfile.TemporaryDirectory(prefix="radio-backup-") as temporary:
        staging = Path(temporary) / "full"
        staging.mkdir()
        files = _stage_files(root, staging, sanitized=False)
        _archive(staging, local_path)
        if external_dir:
            external_output = Path(external_dir).resolve()
            external_output.mkdir(parents=True, exist_ok=True)
            sanitized_staging = Path(temporary) / "external"
            sanitized_staging.mkdir()
            _stage_files(root, sanitized_staging, sanitized=True)
            external_path = external_output / local_name
            _archive(sanitized_staging, external_path)
            external_path.chmod(0o644)
    pruned = _prune(output, keep)
    if external_dir and external_path is not None:
        _prune(Path(external_dir).resolve(), keep)
    return {
        "status": "ok",
        "archive": str(local_path),
        "external": str(external_path) if external_path else None,
        "files": files,
        "bytes": local_path.stat().st_size,
        "pruned": pruned,
    }


def backup_if_due(
    root: Path | str,
    interval_seconds: float = 86400.0,
    keep: int = 14,
    external_dir: str | None = None,
) -> dict | None:
    root_path = Path(root).resolve()
    output = root_path / "runtime" / "backups"
    now = time.time()
    if output.exists():
        archives = sorted(
            output.glob("radio-backup-*.tar.gz"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if archives and now - archives[0].stat().st_mtime < max(60.0, interval_seconds):
            return None
    return create_backup(
        root_path,
        output,
        external_dir or os.getenv("RADIO_BACKUP_EXTERNAL_DIR") or None,
        keep,
    )


def verify_archive(path: Path | str) -> dict:
    archive_path = Path(path).resolve()
    result = {"archive": str(archive_path), "ok": False, "members": []}
    with tempfile.TemporaryDirectory(prefix="radio-backup-verify-") as temporary:
        target = Path(temporary)
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                relative = Path(member.name)
                if relative.is_absolute() or ".." in relative.parts:
                    raise RuntimeError("archive contains unsafe path")
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source:
                    if source is None:
                        continue
                    with open(destination, "wb") as handle:
                        shutil.copyfileobj(source, handle)
                result["members"].append(member.name)
        for name in DATABASES:
            candidate = target / name
            if not candidate.exists():
                continue
            connection = sqlite3.connect(str(candidate))
            try:
                check = connection.execute("PRAGMA integrity_check").fetchone()
                if not check or str(check[0]).lower() != "ok":
                    raise RuntimeError(f"invalid database in archive: {name}")
            finally:
                connection.close()
        result["ok"] = True
    return result


def restore_backup(
    path: Path | str,
    target_dir: Path | str,
) -> dict:
    archive_path = Path(path).resolve()
    target = Path(target_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            relative = Path(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError("archive contains unsafe path")
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source:
                if source is None:
                    continue
                with open(destination, "wb") as handle:
                    shutil.copyfileobj(source, handle)
    verify = verify_archive(archive_path)
    return {"status": "restored", "target": str(target), "verified": verify["ok"]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--external-dir", default=os.getenv("RADIO_BACKUP_EXTERNAL_DIR", ""))
    parser.add_argument("--keep", type=int, default=14)
    parser.add_argument("--verify", default="")
    parser.add_argument("--restore", default="")
    parser.add_argument("--restore-target", default="")
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify_archive(args.verify), ensure_ascii=False, indent=2))
        return
    if args.restore:
        if not args.restore_target:
            raise SystemExit("--restore requires --restore-target")
        print(json.dumps(
            restore_backup(args.restore, args.restore_target),
            ensure_ascii=False,
            indent=2,
        ))
        return
    print(json.dumps(
        create_backup(
            args.root,
            args.output_dir or None,
            args.external_dir or None,
            args.keep,
        ),
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    main()
