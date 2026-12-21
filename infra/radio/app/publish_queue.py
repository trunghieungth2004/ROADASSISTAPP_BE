import hashlib
import json
import os
import sqlite3
import threading
import time


class PublishQueue:
    def __init__(self, path: str):
        self.path = path
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_key TEXT NOT NULL UNIQUE,
                    source_id TEXT,
                    station TEXT,
                    frequency TEXT,
                    segment TEXT,
                    heard_at TEXT,
                    transcript TEXT NOT NULL,
                    incident TEXT NOT NULL,
                    repeat INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    next_attempt_at TEXT NOT NULL,
                    last_attempt_at TEXT,
                    finished_at TEXT,
                    last_error TEXT
                )
                """
            )
            columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(publish_queue)"
                ).fetchall()
            }
            if "heard_at" not in columns:
                conn.execute(
                    "ALTER TABLE publish_queue ADD COLUMN heard_at TEXT"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_stats (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
        self.recover()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def recover(self) -> int:
        with self._lock, self._connect() as conn:
            result = conn.execute(
                """
                UPDATE publish_queue
                SET status = 'PENDING'
                WHERE status = 'RUNNING'
                """
            )
            return result.rowcount

    def enqueue(
        self,
        source_id: str,
        source: dict,
        transcript: str,
        incident: dict,
        repeat: bool = False,
    ) -> bool:
        segment = str(source.get("segment") or "")
        material = "|".join([
            source_id,
            segment,
            str(incident.get("type") or ""),
            str(incident.get("componentId") or "") or
            str(incident.get("entityId") or "") or
            str(incident.get("matchedLabel") or ""),
            f"{float(incident.get('lat') or 0):.5f}",
            f"{float(incident.get('lng') or 0):.5f}",
            str(incident.get("quote") or ""),
        ])
        key = hashlib.sha256(material.encode("utf-8")).hexdigest()
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        heard_at = source.get("heardAt")
        with self._lock, self._connect() as conn:
            result = conn.execute(
                """
                INSERT OR IGNORE INTO publish_queue
                    (incident_key, source_id, station, frequency, segment,
                     heard_at, transcript, incident, repeat, status, attempts,
                     created_at, next_attempt_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, ?, ?)
                """,
                (
                    key,
                    source_id,
                    source.get("station"),
                    source.get("frequency"),
                    segment,
                    heard_at if isinstance(heard_at, str) else None,
                    transcript,
                    json.dumps(incident, ensure_ascii=False),
                    1 if repeat else 0,
                    now,
                    now,
                ),
            )
            if result.rowcount > 0:
                self._bump_locked(conn, "queued")
            return result.rowcount > 0

    def claim_due(self) -> dict | None:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT *
                FROM publish_queue
                WHERE status = 'PENDING' AND next_attempt_at <= ?
                ORDER BY id
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            conn.execute(
                """
                UPDATE publish_queue
                SET status = 'RUNNING', last_attempt_at = ?
                WHERE id = ?
                """,
                (now, row["id"]),
            )
            conn.commit()
            return dict(row)

    def claim_due_batch(self, limit: int = 100) -> list[dict]:
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT *
                FROM publish_queue
                WHERE status = 'PENDING' AND next_attempt_at <= ?
                ORDER BY id
                LIMIT ?
                """,
                (now, max(1, int(limit))),
            ).fetchall()
            if not rows:
                conn.commit()
                return []
            ids = [int(row["id"]) for row in rows]
            conn.executemany(
                """
                UPDATE publish_queue
                SET status = 'RUNNING', last_attempt_at = ?
                WHERE id = ?
                """,
                [(now, item_id) for item_id in ids],
            )
            conn.commit()
        groups: dict[tuple, dict] = {}
        for row in rows:
            item = dict(row)
            key = (
                item.get("source_id"),
                item.get("segment"),
                1 if item.get("repeat") else 0,
            )
            group = groups.get(key)
            if group is None:
                group = {
                    "source_id": item.get("source_id"),
                    "station": item.get("station"),
                    "frequency": item.get("frequency"),
                    "segment": item.get("segment"),
                    "heard_at": item.get("heard_at"),
                    "transcript": item.get("transcript") or "",
                    "repeat": item.get("repeat") or 0,
                    "items": [],
                }
                groups[key] = group
            group["items"].append(item)
        return list(groups.values())

    def complete(self, item_id: int) -> None:
        self.complete_many([item_id], "DONE")

    def complete_many(self, item_ids: list[int], status: str = "DONE") -> None:
        if not item_ids:
            return
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                UPDATE publish_queue
                SET status = ?, finished_at = ?, last_error = NULL
                WHERE id = ?
                """,
                [(status, now, int(item_id)) for item_id in item_ids],
            )
            if status == "EXPIRED":
                self._bump_locked(conn, "expired", len(item_ids))

    def expire(self, item_ids: list[int], reason: str = "stale") -> None:
        if not item_ids:
            return
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                UPDATE publish_queue
                SET status = 'EXPIRED', finished_at = ?, last_error = ?
                WHERE id = ?
                """,
                [(now, reason[:2000], int(item_id)) for item_id in item_ids],
            )
            self._bump_locked(conn, "expired", len(item_ids))

    def fail(
        self,
        item_id: int,
        error: str,
        retryable: bool,
        max_attempts: int = 12,
    ) -> str:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT attempts FROM publish_queue WHERE id = ?",
                (item_id,),
            ).fetchone()
            if row is None:
                return "MISSING"
            attempts = int(row["attempts"]) + 1
            if not retryable or attempts >= max_attempts:
                status = "FAILED"
                next_attempt = time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ",
                    time.gmtime(now),
                )
                finished = next_attempt
            else:
                status = "PENDING"
                delay = min(3600, 30 * (2 ** max(0, attempts - 1)))
                next_attempt = time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ",
                    time.gmtime(now + delay),
                )
                finished = None
            conn.execute(
                """
                UPDATE publish_queue
                SET status = ?, attempts = ?, next_attempt_at = ?,
                    finished_at = ?, last_error = ?
                WHERE id = ?
                """,
                (status, attempts, next_attempt, finished, error[:2000], item_id),
            )
            return status

    def _bump_locked(
        self,
        conn: sqlite3.Connection,
        key: str,
        amount: int = 1,
    ) -> None:
        row = conn.execute(
            "SELECT value FROM publish_stats WHERE key = ?",
            (key,),
        ).fetchone()
        current = int(float(row["value"])) if row else 0
        conn.execute(
            """
            INSERT INTO publish_stats (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, str(current + int(amount))),
        )

    def bump_stat(self, key: str, amount: int = 1) -> None:
        with self._lock, self._connect() as conn:
            self._bump_locked(conn, key, amount)

    def set_stat(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO publish_stats (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def get_stats(self) -> dict:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM publish_stats"
            ).fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def stats(self) -> dict:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS total FROM publish_queue GROUP BY status"
            ).fetchall()
            oldest = conn.execute(
                """
                SELECT created_at
                FROM publish_queue
                WHERE status IN ('PENDING', 'RUNNING')
                ORDER BY id
                LIMIT 1
                """
            ).fetchone()
            counts = {row["status"]: int(row["total"]) for row in rows}
            return {
                "pending": counts.get("PENDING", 0),
                "running": counts.get("RUNNING", 0),
                "done": counts.get("DONE", 0),
                "failed": counts.get("FAILED", 0),
                "expired": counts.get("EXPIRED", 0),
                "oldestPending": oldest["created_at"] if oldest else None,
            }
