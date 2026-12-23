import os
import sqlite3
import threading
import time


class JobQueue:
    def __init__(self, path: str):
        self.path = path
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    source_id TEXT NOT NULL DEFAULT 'voh3',
                    priority INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "source_id" not in columns:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN source_id TEXT NOT NULL "
                    "DEFAULT 'voh3'"
                )
            if "priority" not in columns:
                conn.execute(
                    "ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL "
                    "DEFAULT 0"
                )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def recover(self) -> int:
        with self._lock, self._connect() as conn:
            result = conn.execute(
                """
                UPDATE jobs
                SET status = 'PENDING', started_at = NULL
                WHERE status = 'RUNNING'
                """
            )
            return result.rowcount

    def enqueue(
        self,
        path: str,
        source_id: str = "voh3",
        priority: int = 0,
    ) -> bool:
        with self._lock, self._connect() as conn:
            result = conn.execute(
                """
                INSERT OR IGNORE INTO jobs
                    (path, status, attempts, created_at, source_id, priority)
                VALUES (?, 'PENDING', 0, ?, ?, ?)
                """,
                (
                    path,
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    source_id,
                    priority,
                ),
            )
            return result.rowcount > 0

    def claim(self, min_age_seconds: float = 0) -> dict | None:
        cutoff = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ",
            time.gmtime(time.time() - max(0, min_age_seconds)),
        )
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT id, path, attempts, source_id, priority
                FROM jobs
                WHERE status = 'PENDING' AND created_at <= ?
                ORDER BY priority DESC, id
                LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            conn.execute(
                """
                UPDATE jobs
                SET status = 'RUNNING', started_at = ?
                WHERE id = ?
                """,
                (
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    row["id"],
                ),
            )
            conn.commit()
            return dict(row)

    def complete(self, job_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'DONE', finished_at = ?, error = NULL
                WHERE id = ?
                """,
                (
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    job_id,
                ),
            )

    def skip(self, job_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'SKIPPED', finished_at = ?, error = NULL
                WHERE id = ?
                """,
                (
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    job_id,
                ),
            )

    def fail(self, job_id: int, error: str, max_attempts: int = 3) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT attempts FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                return True
            attempts = int(row["attempts"]) + 1
            status = "FAILED" if attempts >= max_attempts else "PENDING"
            finished_at = (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                if status == "FAILED" else None
            )
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, attempts = ?, error = ?, started_at = NULL,
                    finished_at = ?
                WHERE id = ?
                """,
                (status, attempts, error[:2000], finished_at, job_id),
            )
            return status == "FAILED"

    def active_paths(self, source_id: str | None = None) -> set[str]:
        with self._lock, self._connect() as conn:
            if source_id is None:
                rows = conn.execute(
                    """
                    SELECT path
                    FROM jobs
                    WHERE status IN ('PENDING', 'RUNNING')
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT path
                    FROM jobs
                    WHERE status IN ('PENDING', 'RUNNING')
                      AND source_id = ?
                    """,
                    (source_id,),
                ).fetchall()
        return {str(row["path"]) for row in rows}

    def stats(self, source_id: str | None = None) -> dict:
        with self._lock, self._connect() as conn:
            if source_id is None:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS total FROM jobs "
                    "GROUP BY status"
                ).fetchall()
                oldest = conn.execute(
                    """
                    SELECT created_at, path
                    FROM jobs
                    WHERE status = 'PENDING'
                    ORDER BY priority DESC, id
                    LIMIT 1
                    """
                ).fetchone()
            else:
                rows = conn.execute(
                    """
                    SELECT status, COUNT(*) AS total
                    FROM jobs
                    WHERE source_id = ?
                    GROUP BY status
                    """,
                    (source_id,),
                ).fetchall()
                oldest = conn.execute(
                    """
                    SELECT created_at, path
                    FROM jobs
                    WHERE status = 'PENDING' AND source_id = ?
                    ORDER BY priority DESC, id
                    LIMIT 1
                    """,
                    (source_id,),
                ).fetchone()
        counts = {row["status"]: int(row["total"]) for row in rows}
        return {
            "pending": counts.get("PENDING", 0),
            "running": counts.get("RUNNING", 0),
            "done": counts.get("DONE", 0),
            "failed": counts.get("FAILED", 0),
            "skipped": counts.get("SKIPPED", 0),
            "oldestPending": oldest["created_at"] if oldest else None,
            "oldestPath": oldest["path"] if oldest else None,
        }

    def purge_pending(self, source_id: str) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT path
                FROM jobs
                WHERE status = 'PENDING' AND source_id = ?
                """,
                (source_id,),
            ).fetchall()
            conn.execute(
                """
                DELETE FROM jobs
                WHERE status = 'PENDING' AND source_id = ?
                """,
                (source_id,),
            )
        return [str(row["path"]) for row in rows]
