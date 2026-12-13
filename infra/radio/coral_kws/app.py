import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np
import tflite_runtime.interpreter as tflite

from features import FeatureExtractor, load_audio, SAMPLE_RATE, WINDOW


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


class Spotter:
    def __init__(self) -> None:
        self.model_path = os.getenv(
            "RADIO_KWS_MODEL",
            "/models/kws/model_edgetpu.tflite",
        )
        self.labels_path = os.getenv(
            "RADIO_KWS_LABELS",
            "/models/kws/labels.json",
        )
        self.thresholds_path = os.getenv(
            "RADIO_KWS_THRESHOLDS",
            "/models/kws/thresholds.json",
        )
        self.features_path = os.getenv(
            "RADIO_KWS_FILTERS",
            "/app/mel_filters.npy",
        )
        self.hop = env_float("RADIO_KWS_HOP", 0.5)
        self.default_threshold = env_float("RADIO_KWS_THRESHOLD", 0.8)
        self.min_windows = max(1, env_int("RADIO_KWS_MIN_WINDOWS", 1))
        self.incident_classes = [
            value.strip()
            for value in os.getenv(
                "RADIO_KWS_PRIORITY_CLASSES",
                "un_tac,tai_nan,ngap,chay,no,ket_xe",
            ).split(",")
            if value.strip()
        ]
        self.extractor = FeatureExtractor(self.features_path)
        with open(self.labels_path, encoding="utf-8") as handle:
            self.labels = json.load(handle)
        self.thresholds = {}
        try:
            with open(self.thresholds_path, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.thresholds = payload.get("thresholds", payload)
        except (OSError, ValueError, json.JSONDecodeError):
            self.thresholds = {}
        self.interpreter = tflite.Interpreter(
            model_path=self.model_path,
            experimental_delegates=[tflite.load_delegate("libedgetpu.so.1")],
        )
        self.interpreter.allocate_tensors()
        self.input_detail = self.interpreter.get_input_details()[0]
        self.output_detail = self.interpreter.get_output_details()[0]

    def threshold(self, label: str) -> float:
        value = self.thresholds.get(label)
        if isinstance(value, (int, float)):
            return float(value)
        return self.default_threshold

    def score(self, path: str) -> dict:
        audio = load_audio(path)
        target = int(WINDOW * SAMPLE_RATE)
        hop = max(1, int(self.hop * SAMPLE_RATE))
        starts = list(range(0, max(1, len(audio) - target + 1), hop)) or [0]
        scores = []
        latencies = []
        for start in starts:
            feature = self.extractor.features(audio[start:start + target])
            self.interpreter.set_tensor(
                self.input_detail["index"],
                feature[None, ..., None],
            )
            began = time.perf_counter()
            self.interpreter.invoke()
            latencies.append((time.perf_counter() - began) * 1000)
            raw = self.interpreter.get_tensor(self.output_detail["index"])[0]
            scale, zero = self.output_detail["quantization"]
            scores.append((raw.astype(np.float32) - zero) * scale)
        matrix = np.stack(scores)
        maxima = matrix.max(axis=0)
        top_index = int(maxima.argmax())
        counts = {
            label: int(np.sum(matrix[:, index] >= self.threshold(label)))
            for index, label in enumerate(self.labels)
        }
        hits = [
            label
            for label in self.incident_classes
            if label in self.labels
            and float(maxima[self.labels.index(label)]) >= self.threshold(label)
            and counts.get(label, 0) >= self.min_windows
        ]
        return {
            "topLabel": self.labels[top_index],
            "topScore": round(float(maxima[top_index]), 4),
            "hits": hits,
            "scores": {
                label: round(float(maxima[index]), 4)
                for index, label in enumerate(self.labels)
            },
            "counts": counts,
            "windows": len(starts),
            "latencyMs": round(float(np.mean(latencies)), 3),
            "latencyP95Ms": round(float(np.percentile(latencies, 95)), 3),
        }


class State:
    def __init__(self, path: str) -> None:
        self.path = path
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self.lock = threading.Lock()
        self.connection = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS scores (
                path TEXT PRIMARY KEY,
                scored_at TEXT NOT NULL,
                top_label TEXT,
                top_score REAL,
                priority INTEGER NOT NULL DEFAULT 0,
                hits TEXT NOT NULL DEFAULT '[]',
                latency_ms REAL,
                windows INTEGER,
                error TEXT
            )
            """
        )
        self.connection.commit()

    def known(self, path: str) -> bool:
        with self.lock:
            row = self.connection.execute(
                "SELECT 1 FROM scores WHERE path = ?",
                (path,),
            ).fetchone()
            return row is not None

    def save(
        self,
        path: str,
        result: dict | None,
        priority: int,
        error: str | None = None,
    ) -> None:
        with self.lock:
            self.connection.execute(
                """
                INSERT OR REPLACE INTO scores
                    (path, scored_at, top_label, top_score, priority, hits,
                     latency_ms, windows, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    path,
                    stamp(),
                    (result or {}).get("topLabel"),
                    (result or {}).get("topScore"),
                    priority,
                    json.dumps((result or {}).get("hits", [])),
                    (result or {}).get("latencyMs"),
                    (result or {}).get("windows"),
                    error,
                ),
            )
            self.connection.commit()

    def recent(self, limit: int = 20) -> list[dict]:
        with self.lock:
            rows = self.connection.execute(
                """
                SELECT path, scored_at, top_label, top_score, priority, hits,
                       latency_ms, windows, error
                FROM scores
                ORDER BY scored_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [
            {
                "path": row[0],
                "scoredAt": row[1],
                "topLabel": row[2],
                "topScore": row[3],
                "priority": row[4],
                "hits": json.loads(row[5] or "[]"),
                "latencyMs": row[6],
                "windows": row[7],
                "error": row[8],
            }
            for row in rows
        ]


class Runtime:
    def __init__(self) -> None:
        self.queue_db = os.getenv("RADIO_KWS_QUEUE_DB", "/data/queue.db")
        self.state = State(
            os.getenv("RADIO_KWS_STATE_DB", "/data/coral-kws/state.db")
        )
        self.priority = env_int("RADIO_KWS_PRIORITY", 100)
        self.interval = env_float("RADIO_KWS_INTERVAL", 2.0)
        self.limit = env_int("RADIO_KWS_LIMIT", 500)
        self.port = env_int("RADIO_KWS_PORT", 8092)
        self.spotter = Spotter()
        self.started = time.time()
        self.lock = threading.Lock()
        self.scored = 0
        self.hits = 0
        self.errors = 0
        self.last: dict | None = None
        self.last_error: str | None = None

    def pending(self) -> list[dict]:
        connection = sqlite3.connect(self.queue_db, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                """
                SELECT id, path, priority
                FROM jobs
                WHERE status = 'PENDING'
                ORDER BY id DESC
                LIMIT ?
                """,
                (self.limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def promote(self, job_id: int) -> None:
        connection = sqlite3.connect(self.queue_db, timeout=30)
        try:
            connection.execute(
                """
                UPDATE jobs
                SET priority = MAX(priority, ?)
                WHERE id = ? AND status = 'PENDING'
                """,
                (self.priority, job_id),
            )
            connection.commit()
        finally:
            connection.close()

    def run(self) -> None:
        while True:
            try:
                for job in self.pending():
                    path = str(job["path"])
                    if self.state.known(path):
                        continue
                    if not os.path.exists(path):
                        self.state.save(path, None, 0, "missing audio")
                        with self.lock:
                            self.errors += 1
                            self.last_error = f"missing {path}"
                        continue
                    try:
                        result = self.spotter.score(path)
                    except Exception as error:
                        self.state.save(path, None, 0, str(error)[:500])
                        with self.lock:
                            self.errors += 1
                            self.last_error = str(error)[:500]
                        continue
                    priority = self.priority if result["hits"] else 0
                    if priority:
                        self.promote(int(job["id"]))
                    result["path"] = path
                    result["priority"] = priority
                    result["scoredAt"] = stamp()
                    self.state.save(path, result, priority)
                    with self.lock:
                        self.scored += 1
                        self.hits += 1 if priority else 0
                        self.last = result
                        self.last_error = None
            except Exception as error:
                with self.lock:
                    self.last_error = str(error)[:500]
            time.sleep(self.interval)

    def health(self) -> dict:
        with self.lock:
            last = self.last
            return {
                "status": "ok",
                "model": os.path.basename(self.spotter.model_path),
                "labels": self.spotter.labels,
                "thresholds": {
                    label: self.spotter.threshold(label)
                    for label in self.spotter.labels
                },
                "priorityClasses": self.spotter.incident_classes,
                "priority": self.priority,
                "scored": self.scored,
                "hits": self.hits,
                "errors": self.errors,
                "queue": self.queue_stats(),
                "last": last,
                "lastError": self.last_error,
                "uptimeSeconds": round(time.time() - self.started, 1),
            }

    def queue_stats(self) -> dict:
        try:
            connection = sqlite3.connect(self.queue_db, timeout=5)
            try:
                rows = connection.execute(
                    "SELECT status, COUNT(*) FROM jobs GROUP BY status"
                ).fetchall()
                priority = connection.execute(
                    "SELECT priority, COUNT(*) FROM jobs "
                    "WHERE status = 'PENDING' GROUP BY priority"
                ).fetchall()
            finally:
                connection.close()
            return {
                "status": {str(row[0]): int(row[1]) for row in rows},
                "pendingPriority": {
                    str(row[0]): int(row[1]) for row in priority
                },
            }
        except Exception:
            return {}


RUNTIME: Runtime | None = None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self.send(200, RUNTIME.health() if RUNTIME else {"status": "starting"})
            return
        if parsed.path == "/scores":
            limit = int(parse_qs(parsed.query).get("limit", ["20"])[0])
            self.send(
                200,
                {"scores": RUNTIME.state.recent(limit) if RUNTIME else []},
            )
            return
        self.send(404, {"error": "not found"})

    def send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args) -> None:
        return


def main() -> None:
    global RUNTIME
    RUNTIME = Runtime()
    threading.Thread(target=RUNTIME.run, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", RUNTIME.port), Handler)
    print(
        json.dumps(
            {
                "started": stamp(),
                "port": RUNTIME.port,
                "model": RUNTIME.spotter.model_path,
                "priority": RUNTIME.priority,
            }
        ),
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
