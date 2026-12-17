import argparse
import csv
import glob
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

QUEUE_DB = os.getenv("RADIO_MUSIC_QUEUE_DB", "/data/queue.db")
STATE_DB = os.getenv("RADIO_MUSIC_STATE_DB", "/data/music-gate/state.db")
MODEL = os.getenv("RADIO_MUSIC_MODEL", "/models/kws/yamnet_edgetpu.tflite")
LABELS = os.getenv("RADIO_MUSIC_LABELS", "/models/kws/yamnet_class_map.csv")
BACKEND = os.getenv("RADIO_MUSIC_BACKEND", "coral").strip().lower()
MODE = os.getenv("RADIO_MUSIC_MODE", "shadow").strip().lower()
INTERVAL = float(os.getenv("RADIO_MUSIC_INTERVAL", "1"))
LIMIT = int(os.getenv("RADIO_MUSIC_LIMIT", "500"))
PORT = int(os.getenv("RADIO_MUSIC_PORT", "8093"))
MUSIC_THRESHOLD = float(os.getenv("RADIO_MUSIC_THRESHOLD", "0.95"))
SPEECH_THRESHOLD = float(os.getenv("RADIO_MUSIC_SPEECH_THRESHOLD", "0.20"))
RETRY_SECONDS = float(os.getenv("RADIO_MUSIC_RETRY_SECONDS", "5"))
QUEUE_CACHE_SECONDS = float(os.getenv("RADIO_MUSIC_QUEUE_CACHE_SECONDS", "5"))
STALE_SECONDS = float(os.getenv("RADIO_MUSIC_STALE_SECONDS", "600"))
WATCHDOG_SECONDS = float(os.getenv("RADIO_MUSIC_WATCHDOG_SECONDS", "120"))
FFMPEG_TIMEOUT_SECONDS = float(
    os.getenv("RADIO_MUSIC_FFMPEG_TIMEOUT_SECONDS", "60")
)
LOGGER = logging.getLogger("radio.music_gate")
SAMPLE_RATE = 16000
WINDOW = 15600
HOP = 7800

FEATURE_CLASSES = {
    "siren": [
        "Siren",
        "Police car (siren)",
        "Ambulance (siren)",
        "Fire engine, fire truck (siren)",
        "Civil defense siren",
    ],
    "horn": [
        "Vehicle horn, car horn, honking",
        "Air horn, truck horn",
        "Honk",
    ],
    "skid": ["Skidding", "Tire squeal"],
    "crash": ["Smash, crash"],
    "trafficNoise": ["Traffic noise, roadway noise"],
    "emergencyVehicle": ["Emergency vehicle"],
    "jingle": ["Jingle (music)"],
    "themeMusic": ["Theme music"],
    "backgroundMusic": ["Background music"],
    "singing": ["Singing"],
}

LOCK = threading.Lock()
STATE = {
    "status": "starting",
    "backend": BACKEND,
    "runs": 0,
    "device": None,
    "mode": MODE,
    "model": os.path.basename(MODEL),
    "scored": 0,
    "musicOnly": 0,
    "skipped": 0,
    "missed": 0,
    "errors": 0,
    "last": None,
    "lastError": None,
    "latencyMs": None,
    "p95LatencyMs": None,
    "queue": {},
    "attempts": 0,
    "lastAttemptAt": None,
    "lastScoredAt": None,
    "lastProgressAt": None,
    "scoring": False,
    "healthy": False,
    "staleSeconds": None,
    "stale": False,
    "pendingAgeSeconds": None,
    "scoredLastHour": 0,
    "retrySeconds": RETRY_SECONDS,
    "staleLimitSeconds": STALE_SECONDS,
    "watchdogSeconds": WATCHDOG_SECONDS,
}

LATENCIES: deque[float] = deque(maxlen=200)
QUEUE_CACHE_LOCK = threading.Lock()
QUEUE_CACHE_AT = 0.0
QUEUE_CACHE_VALUE: dict[str, int] = {}
PENDING_CACHE_AT = 0.0
PENDING_CACHE_VALUE: float | None = None
SCORE_LOCK = threading.Lock()
READY = threading.Event()
GATE: "Gate | None" = None
PROGRESS = {
    "startedAt": 0.0,
    "lastProgressAt": 0.0,
    "stage": None,
    "path": None,
}


def device_info() -> dict:
    for vendor_path in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        base = os.path.dirname(vendor_path)
        try:
            with open(vendor_path, encoding="utf-8") as handle:
                vendor = handle.read().strip()
            with open(os.path.join(base, "idProduct"), encoding="utf-8") as handle:
                product = handle.read().strip()
        except OSError:
            continue
        if vendor == "18d1" and product == "9302":
            def read(name: str) -> str | None:
                try:
                    with open(os.path.join(base, name), encoding="utf-8") as handle:
                        return handle.read().strip()
                except OSError:
                    return None
            return {"present": True, "vendor": vendor, "product": product, "bus": read("busnum"), "device": read("devnum"), "speed": read("speed")}
    return {"present": False}


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_fatal_coral_error(error: BaseException) -> bool:
    message = str(error).lower()
    return any(
        token in message
        for token in ("edgetpu", "delegate", "usb", "tpu", "coral")
    )


def mark_retry(error: BaseException) -> None:
    try:
        device = device_info()
    except Exception as device_error:
        device = {
            "present": False,
            "error": str(device_error)[:200],
        }
    with LOCK:
        STATE["status"] = "error"
        STATE["lastError"] = str(error)[:500]
        STATE["device"] = device
        STATE["attempts"] = int(STATE.get("attempts") or 0) + 1
        STATE["lastAttemptAt"] = stamp()


def _note_progress(stage: str = "running") -> None:
    moment = time.monotonic()
    with LOCK:
        if PROGRESS["startedAt"] <= 0:
            PROGRESS["startedAt"] = moment
        PROGRESS["lastProgressAt"] = moment
        PROGRESS["stage"] = stage
        STATE["lastProgressAt"] = stamp()


def should_watchdog_restart(
    started_at: float,
    last_progress_at: float,
    now: float,
    timeout: float,
) -> bool:
    if started_at <= 0:
        return False
    reference = last_progress_at if last_progress_at > 0 else started_at
    return now - reference > max(1.0, timeout)


def is_stale(last_scored_at: str | None, now: datetime, limit: float) -> bool:
    if not last_scored_at:
        return False
    try:
        moment = datetime.fromisoformat(last_scored_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (now - moment).total_seconds() > max(1.0, limit)


def validate_score_path(path: object, root: str = "/data") -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    resolved = os.path.realpath(path)
    base = os.path.realpath(root)
    try:
        if os.path.commonpath([base, resolved]) != base:
            return None
    except ValueError:
        return None
    return resolved


def parse_moment(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def read_labels() -> tuple[list[str], int, int]:
    with open(LABELS, encoding="utf-8") as handle:
        names = [row["display_name"] for row in csv.DictReader(handle)]
    return names, names.index("Music"), names.index("Speech")


class Interpreter:
    def __init__(self) -> None:
        if BACKEND == "coral":
            import tflite_runtime.interpreter as tflite

            self.interpreter = tflite.Interpreter(
                model_path=MODEL,
                experimental_delegates=[tflite.load_delegate("libedgetpu.so.1")],
            )
        else:
            import tensorflow as tf

            self.interpreter = tf.lite.Interpreter(model_path=MODEL)
        self.interpreter.allocate_tensors()
        self.input = self.interpreter.get_input_details()[0]
        self.output = self.interpreter.get_output_details()[0]

    def invoke(self, audio: np.ndarray) -> np.ndarray:
        value = audio.reshape(self.input["shape"]).astype(self.input["dtype"])
        self.interpreter.set_tensor(self.input["index"], value)
        self.interpreter.invoke()
        return self.interpreter.get_tensor(self.output["index"]).reshape(-1)


def decode(path: str, timeout: float | None = None) -> np.ndarray:
    limit = FFMPEG_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        completed = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                path,
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "1",
                "-f",
                "f32le",
                "-",
            ],
            capture_output=True,
            check=True,
            timeout=max(1.0, float(limit)),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"ffmpeg decode timed out after {limit}s"
        ) from error
    return np.frombuffer(completed.stdout, dtype=np.float32).copy()


def open_state() -> sqlite3.Connection:
    directory = os.path.dirname(STATE_DB)
    if directory:
        os.makedirs(directory, exist_ok=True)
    connection = sqlite3.connect(STATE_DB, check_same_thread=False, timeout=30)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS scores (
            path TEXT PRIMARY KEY,
            scored_at TEXT NOT NULL,
            music_fraction REAL,
            speech_fraction REAL,
            max_music REAL,
            max_speech REAL,
            music_only INTEGER NOT NULL DEFAULT 0,
            skipped INTEGER NOT NULL DEFAULT 0,
            latency_ms REAL,
            error TEXT
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS features (
            path TEXT PRIMARY KEY,
            source_id TEXT,
            scored_at TEXT NOT NULL,
            features TEXT NOT NULL,
            top_classes TEXT NOT NULL
        )
        """
    )
    connection.commit()
    return connection


def pending(connection: sqlite3.Connection) -> list[dict]:
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT id, path, source_id
        FROM jobs
        WHERE status = 'PENDING'
        ORDER BY id
        LIMIT ?
        """,
        (LIMIT,),
    ).fetchall()
    return [dict(row) for row in rows]


def known(state: sqlite3.Connection, path: str) -> bool:
    return state.execute("SELECT 1 FROM scores WHERE path = ?", (path,)).fetchone() is not None


def cached_score(state: sqlite3.Connection, path: str) -> dict | None:
    state.row_factory = sqlite3.Row
    row = state.execute(
        """
        SELECT path, scored_at, music_fraction, speech_fraction,
               max_music, max_speech, music_only, skipped, latency_ms, error
        FROM scores WHERE path = ?
        """,
        (path,),
    ).fetchone()
    if row is None or row["error"] is not None or row["music_fraction"] is None:
        return None
    return {
        "path": path,
        "scoredAt": row["scored_at"],
        "musicFraction": row["music_fraction"],
        "speechFraction": row["speech_fraction"],
        "maxMusic": row["max_music"],
        "maxSpeech": row["max_speech"],
        "musicOnly": bool(row["music_only"]),
        "skipped": bool(row["skipped"]),
        "latencyMs": row["latency_ms"],
    }


def mark_skip(connection: sqlite3.Connection, job_id: int) -> bool:
    cursor = connection.execute(
        "UPDATE jobs SET status = 'SKIPPED' WHERE id = ? AND status = 'PENDING'",
        (job_id,),
    )
    connection.commit()
    return cursor.rowcount > 0


def reconcile_skips(
    state: sqlite3.Connection,
    queue: sqlite3.Connection,
) -> int:
    scored = {
        str(row[0])
        for row in state.execute(
            "SELECT path FROM scores WHERE skipped = 1"
        )
    }
    status = {
        str(row[0]): str(row[1])
        for row in queue.execute("SELECT path, status FROM jobs")
    }
    stale = [
        path
        for path in scored
        if path in status and status[path] != "SKIPPED"
    ]
    if stale:
        state.executemany(
            "UPDATE scores SET skipped = 0 WHERE path = ?",
            [(path,) for path in stale],
        )
        state.commit()
    return len(stale)


class Gate:
    def __init__(self) -> None:
        self.names, self.music_index, self.speech_index = read_labels()
        self.feature_indices = {
            key: [
                self.names.index(name)
                for name in class_names
                if name in self.names
            ]
            for key, class_names in FEATURE_CLASSES.items()
        }
        self.model = Interpreter()
        self.state = open_state()

    def score(self, path: str) -> dict:
        _note_progress("decode")
        audio = decode(path)
        _note_progress("decode_done")
        starts = list(range(0, max(1, len(audio) - WINDOW + 1), HOP)) or [0]
        counts: dict[str, int] = {}
        max_music = 0.0
        max_speech = 0.0
        max_features = {key: 0.0 for key in self.feature_indices}
        top_classes: Counter[str] = Counter()
        latencies = []
        for start in starts:
            clip = audio[start:start + WINDOW]
            if len(clip) < WINDOW:
                clip = np.pad(clip, (0, WINDOW - len(clip)))
            _note_progress("invoke")
            began = time.perf_counter()
            scores = self.model.invoke(clip)
            latencies.append((time.perf_counter() - began) * 1000)
            _note_progress("invoke_done")
            name = self.names[int(scores.argmax())]
            counts[name] = counts.get(name, 0) + 1
            top_classes[name] += 1
            max_music = max(max_music, float(scores[self.music_index]))
            max_speech = max(max_speech, float(scores[self.speech_index]))
            for key, indices in self.feature_indices.items():
                if indices:
                    max_features[key] = max(
                        max_features[key],
                        max(float(scores[index]) for index in indices),
                    )
        total = max(1, len(starts))
        music_fraction = counts.get("Music", 0) / total
        speech_fraction = counts.get("Speech", 0) / total
        return {
            "musicFraction": round(music_fraction, 4),
            "speechFraction": round(speech_fraction, 4),
            "maxMusic": round(max_music, 4),
            "maxSpeech": round(max_speech, 4),
            "musicOnly": music_fraction >= MUSIC_THRESHOLD and max_speech < SPEECH_THRESHOLD,
            "latencyMs": round(float(np.mean(latencies)), 3),
            "p95LatencyMs": round(float(np.percentile(latencies, 95)), 3),
            "features": {
                key: round(value, 4)
                for key, value in max_features.items()
            },
            "topClasses": [
                [name, count]
                for name, count in top_classes.most_common(8)
            ],
        }


def load_gate_with_retry(
    gate_factory=Gate,
    sleep=time.sleep,
    retry_seconds: float = RETRY_SECONDS,
) -> Gate:
    while True:
        try:
            return gate_factory()
        except Exception as error:
            mark_retry(error)
            sleep(max(1.0, retry_seconds))


def queue_stats() -> dict:
    global QUEUE_CACHE_AT, QUEUE_CACHE_VALUE
    now = time.monotonic()
    with QUEUE_CACHE_LOCK:
        if QUEUE_CACHE_AT and now - QUEUE_CACHE_AT < QUEUE_CACHE_SECONDS:
            return dict(QUEUE_CACHE_VALUE)
    try:
        connection = sqlite3.connect(QUEUE_DB, timeout=5)
        try:
            rows = connection.execute(
                "SELECT status, COUNT(*) FROM jobs GROUP BY status"
            ).fetchall()
        finally:
            connection.close()
        value = {str(row[0]): int(row[1]) for row in rows}
    except Exception:
        value = {}
    with QUEUE_CACHE_LOCK:
        QUEUE_CACHE_AT = now
        QUEUE_CACHE_VALUE = dict(value)
    return value


def pending_age_seconds() -> float | None:
    global PENDING_CACHE_AT, PENDING_CACHE_VALUE
    now = time.monotonic()
    with QUEUE_CACHE_LOCK:
        if PENDING_CACHE_AT and now - PENDING_CACHE_AT < QUEUE_CACHE_SECONDS:
            return PENDING_CACHE_VALUE
    value: float | None = None
    try:
        connection = sqlite3.connect(QUEUE_DB, timeout=1)
        try:
            row = connection.execute(
                """
                SELECT created_at
                FROM jobs
                WHERE status = 'PENDING'
                ORDER BY id
                LIMIT 1
                """
            ).fetchone()
        finally:
            connection.close()
        if row and row[0]:
            moment = parse_moment(str(row[0]))
            if moment is not None:
                value = round(
                    max(
                        0.0,
                        (
                            datetime.now(timezone.utc) - moment
                        ).total_seconds(),
                    ),
                    1,
                )
    except Exception:
        value = None
    with QUEUE_CACHE_LOCK:
        PENDING_CACHE_AT = now
        PENDING_CACHE_VALUE = value
    return value


def scored_last_hour() -> int:
    threshold = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat()
    try:
        connection = sqlite3.connect(STATE_DB, timeout=1)
        try:
            row = connection.execute(
                """
                SELECT COUNT(*)
                FROM scores
                WHERE scored_at >= ? AND error IS NULL
                """,
                (threshold,),
            ).fetchone()
        finally:
            connection.close()
        return int(row[0] or 0) if row else 0
    except Exception:
        with LOCK:
            return int(STATE.get("scoredLastHour") or 0)


def health_payload() -> dict:
    now_dt = datetime.now(timezone.utc)
    now_mono = time.monotonic()
    with LOCK:
        payload = dict(STATE)
        started_at = PROGRESS["startedAt"]
        last_progress_at = PROGRESS["lastProgressAt"]
        scoring = bool(STATE.get("scoring"))
        last_scored_at = STATE.get("lastScoredAt")
    if last_scored_at:
        moment = parse_moment(last_scored_at)
        stale_seconds = (
            round(max(0.5, (now_dt - moment).total_seconds()), 1)
            if moment is not None else None
        )
    else:
        stale_seconds = None
    stale = bool(
        last_scored_at is not None and is_stale(
            last_scored_at,
            now_dt,
            STALE_SECONDS,
        )
    )
    stuck = scoring and should_watchdog_restart(
        started_at,
        last_progress_at,
        now_mono,
        WATCHDOG_SECONDS,
    )
    healthy = payload.get("status") == "online" and not stuck
    payload.update({
        "queue": queue_stats(),
        "healthy": healthy,
        "staleSeconds": stale_seconds,
        "stale": stale,
        "staleLimitSeconds": STALE_SECONDS,
        "pendingAgeSeconds": pending_age_seconds(),
        "scoredLastHour": scored_last_hour(),
    })
    return payload


def score_and_store(
    gate: Gate,
    path: str,
    source_id: str | None = None,
) -> dict:
    started_at = stamp()
    with LOCK:
        STATE["lastAttemptAt"] = started_at
        STATE["attempts"] = int(STATE.get("attempts") or 0) + 1
        STATE["scoring"] = True
        STATE["lastProgressAt"] = started_at
        PROGRESS["startedAt"] = time.monotonic()
        PROGRESS["lastProgressAt"] = time.monotonic()
        PROGRESS["stage"] = "start"
        PROGRESS["path"] = path
    try:
        cached = cached_score(gate.state, path)
        if cached is not None:
            if MODE == "skip" and cached["musicOnly"] and not cached["skipped"]:
                gate.state.execute(
                    "UPDATE scores SET skipped = 1 WHERE path = ?",
                    (path,),
                )
                gate.state.commit()
                cached["skipped"] = True
                with LOCK:
                    STATE["skipped"] = int(STATE.get("skipped") or 0) + 1
            with LOCK:
                STATE["lastScoredAt"] = stamp()
                STATE["lastError"] = None
            return {
                "path": path,
                "mode": MODE,
                "scoredAt": cached["scoredAt"],
                "musicFraction": cached["musicFraction"],
                "speechFraction": cached["speechFraction"],
                "maxMusic": cached["maxMusic"],
                "maxSpeech": cached["maxSpeech"],
                "musicOnly": cached["musicOnly"],
                "latencyMs": cached["latencyMs"],
                "cached": True,
            }
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        result = gate.score(path)
        skipped = 1 if MODE == "skip" and result["musicOnly"] else 0
        scored_at = stamp()
        gate.state.execute(
            """
            INSERT OR REPLACE INTO scores
                (path, scored_at, music_fraction, speech_fraction,
                 max_music, max_speech, music_only, skipped, latency_ms, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                path,
                scored_at,
                result["musicFraction"],
                result["speechFraction"],
                result["maxMusic"],
                result["maxSpeech"],
                1 if result["musicOnly"] else 0,
                skipped,
                result["latencyMs"],
            ),
        )
        gate.state.execute(
            """
            INSERT OR REPLACE INTO features
                (path, source_id, scored_at, features, top_classes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                path,
                source_id,
                scored_at,
                json.dumps(result["features"], ensure_ascii=False),
                json.dumps(result["topClasses"], ensure_ascii=False),
            ),
        )
        gate.state.commit()
        with LOCK:
            LATENCIES.append(result["latencyMs"])
            STATE["scored"] = int(STATE.get("scored") or 0) + 1
            STATE["runs"] = int(STATE.get("runs") or 0) + 1
            STATE["musicOnly"] = (
                int(STATE.get("musicOnly") or 0)
                + (1 if result["musicOnly"] else 0)
            )
            STATE["skipped"] = int(STATE.get("skipped") or 0) + skipped
            STATE["last"] = {"path": path, **result}
            STATE["lastError"] = None
            STATE["lastScoredAt"] = scored_at
            STATE["latencyMs"] = round(float(np.mean(LATENCIES)), 3)
            STATE["p95LatencyMs"] = round(
                float(np.percentile(LATENCIES, 95)),
                3,
            )
        return {
            **result,
            "path": path,
            "mode": MODE,
            "scoredAt": scored_at,
            "cached": False,
        }
    except Exception as error:
        try:
            gate.state.execute(
                """
                INSERT OR REPLACE INTO scores (path, scored_at, error)
                VALUES (?, ?, ?)
                """,
                (path, stamp(), str(error)[:500]),
            )
            gate.state.commit()
        except Exception:
            pass
        with LOCK:
            STATE["errors"] = int(STATE.get("errors") or 0) + 1
            STATE["lastError"] = str(error)[:500]
        if is_fatal_coral_error(error):
            with LOCK:
                STATE["status"] = "error"
                STATE["healthy"] = False
            LOGGER.error("fatal music gate error: %s", error)
            threading.Timer(0.25, lambda: os._exit(1)).start()
        raise
    finally:
        with LOCK:
            PROGRESS["startedAt"] = 0.0
            PROGRESS["lastProgressAt"] = 0.0
            PROGRESS["stage"] = None
            PROGRESS["path"] = None
            STATE["scoring"] = False


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self._send_json(404, {"error": "not found"})
            return
        self._send_json(200, health_payload())

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/score":
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > 8192:
            self._send_json(400, {"error": "invalid body"})
            return
        try:
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid json"})
            return
        if not isinstance(body, dict):
            self._send_json(400, {"error": "invalid json"})
            return
        path = validate_score_path(body.get("path"))
        if path is None:
            self._send_json(400, {"error": "invalid path"})
            return
        if not READY.wait(timeout=6.0):
            self._send_json(503, {"error": "starting"})
            return
        gate = GATE
        if gate is None:
            self._send_json(503, {"error": "starting"})
            return
        source_id = body.get("source_id")
        try:
            with SCORE_LOCK:
                result = score_and_store(
                    gate,
                    path,
                    source_id if isinstance(source_id, str) else None,
                )
        except Exception as error:
            self._send_json(500, {"error": str(error)[:300]})
            return
        self._send_json(200, result)

    def log_message(self, _format: str, *_args) -> None:
        return


class MusicGateServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        import sys

        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError, OSError)):
            return
        super().handle_error(request, client_address)


def initialize() -> None:
    global GATE
    while True:
        gate: Gate | None = None
        try:
            gate = load_gate_with_retry()
            queue = sqlite3.connect(QUEUE_DB, timeout=30)
            reconcile_skips(gate.state, queue)
            queue.close()
            counts = gate.state.execute(
                "SELECT COUNT(*), COALESCE(SUM(music_only),0), "
                "COALESCE(SUM(skipped),0) "
                "FROM scores"
            ).fetchone()
            hour_cutoff = (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat()
            missed_row = gate.state.execute(
                "SELECT COUNT(*) FROM scores "
                "WHERE music_only=1 AND skipped=0 AND scored_at >= ?",
                (hour_cutoff,),
            ).fetchone()
            last_scored = gate.state.execute(
                "SELECT MAX(scored_at) FROM scores WHERE error IS NULL"
            ).fetchone()[0]
            with LOCK:
                GATE = gate
                STATE["status"] = "online"
                STATE["lastError"] = None
                STATE["device"] = device_info()
                STATE["scored"] = int(counts[0] or 0)
                STATE["runs"] = int(counts[0] or 0)
                STATE["musicOnly"] = int(counts[1] or 0)
                STATE["skipped"] = int(counts[2] or 0)
                STATE["missed"] = int(missed_row[0] or 0)
                STATE["lastScoredAt"] = last_scored
                STATE["lastProgressAt"] = None
                STATE["scoring"] = False
                STATE["healthy"] = True
            READY.set()
            return
        except Exception as error:
            mark_retry(error)
            if gate is not None:
                try:
                    gate.state.close()
                except Exception:
                    pass
            time.sleep(max(1.0, RETRY_SECONDS))


def watchdog_loop() -> None:
    while True:
        time.sleep(min(5.0, max(0.5, WATCHDOG_SECONDS / 4.0)))
        if not READY.is_set():
            continue
        with LOCK:
            started_at = PROGRESS["startedAt"]
            last_progress_at = PROGRESS["lastProgressAt"]
            scoring = bool(STATE.get("scoring"))
        if not scoring:
            continue
        if should_watchdog_restart(
            started_at or time.monotonic(),
            last_progress_at,
            time.monotonic(),
            WATCHDOG_SECONDS,
        ):
            LOGGER.error(
                "music gate scoring watchdog expired after %.0fs",
                WATCHDOG_SECONDS,
            )
            print(
                json.dumps({
                    "fatal": "music gate scoring watchdog expired",
                    "timeoutSeconds": WATCHDOG_SECONDS,
                }),
                flush=True,
            )
            os._exit(1)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    threading.Thread(target=initialize, daemon=True).start()
    threading.Thread(target=watchdog_loop, daemon=True).start()
    server = MusicGateServer(("0.0.0.0", PORT), Handler)
    print(json.dumps({
        "started": True,
        "port": PORT,
        "backend": BACKEND,
        "mode": MODE,
    }), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
