import argparse
import csv
import glob
import json
import os
import sqlite3
import subprocess
import threading
import time
from collections import Counter, deque
from datetime import datetime, timezone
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
}

LATENCIES: deque[float] = deque(maxlen=200)


def device_info() -> dict:
    for vendor_path in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        base = os.path.dirname(vendor_path)
        try:
            vendor = open(vendor_path, encoding="utf-8").read().strip()
            product = open(os.path.join(base, "idProduct"), encoding="utf-8").read().strip()
        except OSError:
            continue
        if vendor == "18d1" and product == "9302":
            def read(name: str) -> str | None:
                try:
                    return open(os.path.join(base, name), encoding="utf-8").read().strip()
                except OSError:
                    return None
            return {"present": True, "vendor": vendor, "product": product, "bus": read("busnum"), "device": read("devnum"), "speed": read("speed")}
    return {"present": False}


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def decode(path: str) -> np.ndarray:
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
    )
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
        audio = decode(path)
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
            began = time.perf_counter()
            scores = self.model.invoke(clip)
            latencies.append((time.perf_counter() - began) * 1000)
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


def queue_stats() -> dict:
    try:
        connection = sqlite3.connect(QUEUE_DB, timeout=5)
        try:
            rows = connection.execute(
                "SELECT status, COUNT(*) FROM jobs GROUP BY status"
            ).fetchall()
        finally:
            connection.close()
        return {str(row[0]): int(row[1]) for row in rows}
    except Exception:
        return {}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/health":
            self.send_response(404)
            self.end_headers()
            return
        with LOCK:
            payload = dict(STATE)
            payload["queue"] = queue_stats()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args) -> None:
        return


def run() -> None:
    try:
        gate = Gate()
        queue = sqlite3.connect(QUEUE_DB, timeout=30)
        reconcile_skips(gate.state, queue)
    except Exception as error:
        with LOCK:
            STATE["status"] = "error"
            STATE["lastError"] = str(error)[:500]
        return
    counts = gate.state.execute(
        "SELECT COUNT(*), COALESCE(SUM(music_only),0), "
        "COALESCE(SUM(skipped),0), "
        "COALESCE(SUM(CASE WHEN music_only=1 AND skipped=0 THEN 1 ELSE 0 END),0) "
        "FROM scores"
    ).fetchone()
    with LOCK:
        STATE["status"] = "online"
        STATE["device"] = device_info()
        STATE["scored"] = int(counts[0] or 0)
        STATE["runs"] = int(counts[0] or 0)
        STATE["musicOnly"] = int(counts[1] or 0)
        STATE["skipped"] = int(counts[2] or 0)
        STATE["missed"] = int(counts[3] or 0)
    while True:
        try:
            for job in pending(queue):
                path = str(job["path"])
                if known(gate.state, path):
                    if MODE == "skip":
                        row = gate.state.execute(
                            "SELECT music_only, skipped FROM scores WHERE path = ?",
                            (path,),
                        ).fetchone()
                        if row and row[0] and not row[1]:
                            if mark_skip(queue, int(job["id"])):
                                gate.state.execute(
                                    "UPDATE scores SET skipped = 1 WHERE path = ?",
                                    (path,),
                                )
                                gate.state.commit()
                                with LOCK:
                                    STATE["skipped"] += 1
                            else:
                                with LOCK:
                                    STATE["missed"] += 1
                    continue
                if not os.path.exists(path):
                    gate.state.execute(
                        "INSERT OR REPLACE INTO scores (path, scored_at, error) VALUES (?, ?, ?)",
                        (path, stamp(), "missing audio"),
                    )
                    gate.state.commit()
                    with LOCK:
                        STATE["errors"] += 1
                        STATE["lastError"] = f"missing {path}"
                    continue
                try:
                    result = gate.score(path)
                except Exception as error:
                    gate.state.execute(
                        "INSERT OR REPLACE INTO scores (path, scored_at, error) VALUES (?, ?, ?)",
                        (path, stamp(), str(error)[:500]),
                    )
                    gate.state.commit()
                    with LOCK:
                        STATE["errors"] += 1
                        STATE["lastError"] = str(error)[:500]
                    continue
                skipped = 0
                missed = 0
                if MODE == "skip" and result["musicOnly"]:
                    if mark_skip(queue, int(job["id"])):
                        skipped = 1
                    else:
                        missed = 1
                gate.state.execute(
                    """
                    INSERT OR REPLACE INTO scores
                        (path, scored_at, music_fraction, speech_fraction,
                         max_music, max_speech, music_only, skipped, latency_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        path,
                        stamp(),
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
                        job.get("source_id"),
                        stamp(),
                        json.dumps(result["features"], ensure_ascii=False),
                        json.dumps(result["topClasses"], ensure_ascii=False),
                    ),
                )
                gate.state.commit()
                with LOCK:
                    LATENCIES.append(result["latencyMs"])
                    STATE["scored"] += 1
                    STATE["runs"] += 1
                    STATE["musicOnly"] += 1 if result["musicOnly"] else 0
                    STATE["skipped"] += skipped
                    STATE["missed"] += missed
                    STATE["last"] = {"path": path, **result}
                    STATE["lastError"] = None
                    STATE["latencyMs"] = round(float(np.mean(LATENCIES)), 3)
                    STATE["p95LatencyMs"] = round(float(np.percentile(LATENCIES, 95)), 3)
        except Exception as error:
            with LOCK:
                STATE["lastError"] = str(error)[:500]
        time.sleep(max(1.0, INTERVAL))


def main() -> None:
    threading.Thread(target=run, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(json.dumps({"started": True, "port": PORT, "backend": BACKEND, "mode": MODE}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
