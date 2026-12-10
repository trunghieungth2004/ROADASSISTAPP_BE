import logging
import os
import time
from dataclasses import dataclass

LOGGER = logging.getLogger("radio.retention")
AUDIO_SUFFIXES = (".mp3", ".wav", ".m4a")


@dataclass(frozen=True)
class FileInfo:
    path: str
    size: int
    mtime: float


def _files(directory: str, suffixes: tuple[str, ...] | None) -> list[FileInfo]:
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return []
    files: list[FileInfo] = []
    for entry in entries:
        if not entry.is_file():
            continue
        if suffixes is not None and not entry.name.lower().endswith(suffixes):
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        files.append(
            FileInfo(
                path=os.path.abspath(entry.path),
                size=int(stat.st_size),
                mtime=float(stat.st_mtime),
            )
        )
    return files


def directory_stats(
    directory: str,
    suffixes: tuple[str, ...] | None = AUDIO_SUFFIXES,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _files(directory, suffixes)
    if not files:
        return {
            "count": 0,
            "bytes": 0,
            "zeroBytes": 0,
            "oldestAgeSeconds": 0,
        }
    oldest = max(0, int(current - min(item.mtime for item in files)))
    return {
        "count": len(files),
        "bytes": sum(item.size for item in files),
        "zeroBytes": sum(1 for item in files if item.size == 0),
        "oldestAgeSeconds": oldest,
    }


def _unlink(path: str) -> bool:
    try:
        os.unlink(path)
        return True
    except OSError:
        return False


def prune_segments(
    directory: str,
    *,
    max_files: int = 0,
    max_bytes: int = 0,
    zero_grace_seconds: int = 120,
    active_grace_seconds: int = 0,
    keep_paths: set[str] | None = None,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _files(directory, AUDIO_SUFFIXES)
    if not files:
        return {"deleted": 0, "freedBytes": 0}
    newest = max(files, key=lambda item: (item.mtime, item.path))
    protected = {os.path.abspath(path) for path in (keep_paths or set())}
    protected.add(newest.path)
    zero_cutoff = current - max(0, zero_grace_seconds)
    active_cutoff = current - max(0, active_grace_seconds)

    deleted = 0
    freed = 0
    remaining: list[FileInfo] = []
    for item in files:
        if item.path in protected:
            remaining.append(item)
            continue
        if item.size == 0 and item.mtime <= zero_cutoff:
            if _unlink(item.path):
                deleted += 1
            else:
                remaining.append(item)
            continue
        remaining.append(item)

    count = len(remaining)
    total = sum(item.size for item in remaining)
    candidates = sorted(
        (
            item for item in remaining
            if item.path not in protected and item.mtime <= active_cutoff
        ),
        key=lambda item: (item.mtime, item.path),
    )
    for item in candidates:
        over_files = max_files > 0 and count > max_files
        over_bytes = max_bytes > 0 and total > max_bytes
        if not over_files and not over_bytes:
            break
        if _unlink(item.path):
            deleted += 1
            freed += item.size
            count -= 1
            total -= item.size

    if max_files > 0 and count > max_files:
        LOGGER.warning(
            "segment count still above cap: %d > %d",
            count,
            max_files,
        )
    if max_bytes > 0 and total > max_bytes:
        LOGGER.warning(
            "segment bytes still above cap: %d > %d",
            total,
            max_bytes,
        )
    return {"deleted": deleted, "freedBytes": freed}


def prune_recent(
    directory: str,
    *,
    max_age_minutes: int = 30,
    max_bytes: int = 0,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _files(directory, AUDIO_SUFFIXES)
    if not files:
        return {"deleted": 0, "freedBytes": 0}
    cutoff = current - max(0, max_age_minutes) * 60
    deleted = 0
    freed = 0
    remaining: list[FileInfo] = []
    for item in files:
        if max_age_minutes > 0 and item.mtime < cutoff:
            if _unlink(item.path):
                deleted += 1
                freed += item.size
            continue
        remaining.append(item)
    total = sum(item.size for item in remaining)
    if max_bytes > 0 and total > max_bytes:
        remaining.sort(key=lambda item: (item.mtime, item.path))
        for item in remaining:
            if total <= max_bytes:
                break
            if _unlink(item.path):
                deleted += 1
                freed += item.size
                total -= item.size
    return {"deleted": deleted, "freedBytes": freed}


def prune_failed(
    directory: str,
    *,
    max_files: int = 0,
    max_age_days: int = 0,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _files(directory, None)
    if not files:
        return {"deleted": 0, "freedBytes": 0}
    cutoff = current - max(0, max_age_days) * 86400
    deleted = 0
    freed = 0
    remaining: list[FileInfo] = []
    for item in files:
        if max_age_days > 0 and item.mtime < cutoff:
            if _unlink(item.path):
                deleted += 1
                freed += item.size
            continue
        remaining.append(item)

    remaining.sort(key=lambda item: (item.mtime, item.path))
    if max_files > 0:
        excess = len(remaining) - max_files
        for item in remaining[:max(0, excess)]:
            if _unlink(item.path):
                deleted += 1
                freed += item.size
    return {"deleted": deleted, "freedBytes": freed}


def prune_outbox(
    directory: str,
    *,
    max_files: int = 500,
    max_age_days: int = 7,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _files(directory, (".json",))
    if not files:
        return {"deleted": 0, "freedBytes": 0}
    cutoff = current - max(0, max_age_days) * 86400
    deleted = 0
    freed = 0
    remaining: list[FileInfo] = []
    for item in files:
        if max_age_days > 0 and item.mtime < cutoff:
            if _unlink(item.path):
                deleted += 1
                freed += item.size
            continue
        remaining.append(item)
    remaining.sort(key=lambda item: (item.mtime, item.path))
    if max_files > 0:
        excess = len(remaining) - max_files
        for item in remaining[:max(0, excess)]:
            if _unlink(item.path):
                deleted += 1
                freed += item.size
    return {"deleted": deleted, "freedBytes": freed}
