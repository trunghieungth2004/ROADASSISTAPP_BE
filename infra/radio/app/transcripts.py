import json
import os
import threading
from datetime import datetime, timezone

from .config import Settings


class TranscriptStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()

    def _path(self, source_id: str, moment: datetime) -> str:
        directory = os.path.join(
            self.settings.transcript_dir,
            source_id,
        )
        os.makedirs(directory, exist_ok=True)
        return os.path.join(
            directory,
            f"{moment.strftime('%Y-%m-%d')}.jsonl",
        )

    def write(self, source_id: str, payload: dict) -> None:
        moment = datetime.now(timezone.utc)
        path = self._path(source_id, moment)
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            descriptor = os.open(
                path,
                os.O_APPEND | os.O_CREAT | os.O_WRONLY,
                0o600,
            )
            try:
                os.write(descriptor, (line + "\n").encode("utf-8"))
            finally:
                os.close(descriptor)

    def stats(self, source_id: str | None = None) -> dict[str, int]:
        files = 0
        total = 0
        oldest = 0.0
        root_dir = self.settings.transcript_dir
        if source_id is not None:
            root_dir = os.path.join(root_dir, source_id)
        try:
            for root, _, names in os.walk(root_dir):
                for name in names:
                    if not name.endswith(".jsonl") and not name.endswith(".gz"):
                        continue
                    path = os.path.join(root, name)
                    try:
                        stat = os.stat(path)
                    except OSError:
                        continue
                    files += 1
                    total += stat.st_size
                    if oldest == 0 or stat.st_mtime < oldest:
                        oldest = stat.st_mtime
        except OSError:
            pass
        age = 0
        if oldest > 0:
            age = max(0, int(datetime.now(timezone.utc).timestamp() - oldest))
        return {"files": files, "bytes": total, "oldestAgeSeconds": age}
