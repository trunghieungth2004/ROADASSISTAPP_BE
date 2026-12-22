import logging
import os
import shutil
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


def _retained_files(directory: str) -> list[FileInfo]:
    files: list[FileInfo] = []
    if not directory or not os.path.isdir(directory):
        return files
    for root, _directories, names in os.walk(directory):
        for name in names:
            if not name.lower().endswith(AUDIO_SUFFIXES):
                continue
            path = os.path.abspath(os.path.join(root, name))
            try:
                stat = os.stat(path)
            except OSError:
                continue
            files.append(
                FileInfo(
                    path=path,
                    size=int(stat.st_size),
                    mtime=float(stat.st_mtime),
                )
            )
    return files


def retained_audio_stats(
    directory: str,
    now: float | None = None,
) -> dict[str, int]:
    current = time.time() if now is None else now
    files = _retained_files(directory)
    if not files:
        return {
            "count": 0,
            "bytes": 0,
            "oldestAgeSeconds": 0,
            "newestAgeSeconds": 0,
        }
    oldest = max(0, int(current - min(item.mtime for item in files)))
    newest = max(0, int(current - max(item.mtime for item in files)))
    return {
        "count": len(files),
        "bytes": sum(item.size for item in files),
        "oldestAgeSeconds": oldest,
        "newestAgeSeconds": newest,
    }


def archive_audio(
    path: str,
    directory: str,
    source_id: str,
) -> str | None:
    if not directory or not path or not os.path.isfile(path):
        return None
    source_dir = os.path.join(
        directory,
        os.path.basename(str(source_id or "unknown")) or "unknown",
    )
    os.makedirs(source_dir, exist_ok=True)
    name = os.path.basename(path)
    target = os.path.join(source_dir, name)
    if os.path.exists(target):
        try:
            if os.path.samefile(path, target):
                return target
        except OSError:
            pass
        stem, suffix = os.path.splitext(name)
        try:
            mtime_ns = os.stat(path).st_mtime_ns
        except OSError:
            mtime_ns = time.time_ns()
        target = os.path.join(source_dir, f"{stem}-{mtime_ns}{suffix}")
        if os.path.exists(target):
            try:
                if os.path.samefile(path, target):
                    return target
            except OSError:
                pass
    temporary = f"{target}.tmp-{os.getpid()}-{time.time_ns()}"
    try:
        os.link(path, temporary)
        os.replace(temporary, target)
        return target
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
    try:
        shutil.copy2(path, temporary)
        os.replace(temporary, target)
        return target
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        LOGGER.exception(
            "audio archive failed source=%s path=%s",
            source_id,
            path,
        )
        return None


def prune_retained_audio(
    directory: str,
    *,
    max_bytes: int = 0,
    keep_paths: set[str] | None = None,
) -> dict[str, int]:
    files = _retained_files(directory)
    if not files:
        return {"deleted": 0, "freedBytes": 0}
    protected = {os.path.abspath(path) for path in (keep_paths or set())}
    deleted = 0
    freed = 0
    remaining: list[FileInfo] = []
    if max_bytes <= 0:
        for item in files:
            if item.path in protected:
                remaining.append(item)
                continue
            if _unlink(item.path):
                deleted += 1
                freed += item.size
            else:
                remaining.append(item)
    else:
        remaining = list(files)
        total = sum(item.size for item in remaining)
        remaining.sort(key=lambda item: (item.mtime, item.path))
        for item in remaining:
            if total <= max_bytes:
                break
            if item.path in protected:
                continue
            if _unlink(item.path):
                deleted += 1
                freed += item.size
                total -= item.size
    for root, _directories, _names in os.walk(directory, topdown=False):
        if os.path.abspath(root) == os.path.abspath(directory):
            continue
        try:
            os.rmdir(root)
        except OSError:
            pass
    return {"deleted": deleted, "freedBytes": freed}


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
