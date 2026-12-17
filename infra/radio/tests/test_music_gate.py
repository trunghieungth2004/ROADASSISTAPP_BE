import os
import sqlite3
import sys
import tempfile
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "coral_kws"))

import music_gate


class MusicGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.saved_state = dict(music_gate.STATE)
        self.saved_latencies = list(music_gate.LATENCIES)
        self.saved_queue_db = music_gate.QUEUE_DB
        self.saved_state_db = music_gate.STATE_DB
        self.saved_mode = music_gate.MODE
        self.saved_cache_at = music_gate.QUEUE_CACHE_AT
        self.saved_cache_value = dict(music_gate.QUEUE_CACHE_VALUE)

    def tearDown(self) -> None:
        music_gate.STATE.clear()
        music_gate.STATE.update(self.saved_state)
        music_gate.LATENCIES.clear()
        music_gate.LATENCIES.extend(self.saved_latencies)
        music_gate.QUEUE_DB = self.saved_queue_db
        music_gate.STATE_DB = self.saved_state_db
        music_gate.MODE = self.saved_mode
        music_gate.QUEUE_CACHE_AT = self.saved_cache_at
        music_gate.QUEUE_CACHE_VALUE = self.saved_cache_value
        music_gate.PENDING_CACHE_AT = 0.0
        music_gate.PENDING_CACHE_VALUE = None

    def connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:")
        connection.execute(
            "CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)"
        )
        connection.executemany(
            "INSERT INTO jobs (id, status) VALUES (?, ?)",
            [(1, "PENDING"), (2, "DONE")],
        )
        connection.commit()
        return connection

    def test_mark_skip_only_updates_pending(self) -> None:
        connection = self.connection()
        self.assertTrue(music_gate.mark_skip(connection, 1))
        self.assertEqual(
            connection.execute(
                "SELECT status FROM jobs WHERE id = 1"
            ).fetchone()[0],
            "SKIPPED",
        )
        self.assertFalse(music_gate.mark_skip(connection, 1))
        self.assertFalse(music_gate.mark_skip(connection, 2))
        self.assertEqual(
            connection.execute(
                "SELECT status FROM jobs WHERE id = 2"
            ).fetchone()[0],
            "DONE",
        )
        connection.close()


    def test_reconcile_clears_skips_for_non_skipped_jobs(self) -> None:
        state = sqlite3.connect(":memory:")
        state.execute(
            "CREATE TABLE scores (path TEXT PRIMARY KEY, skipped INTEGER)"
        )
        state.executemany(
            "INSERT INTO scores (path, skipped) VALUES (?, ?)",
            [
                ("done.mp3", 1),
                ("skipped.mp3", 1),
                ("missing.mp3", 1),
                ("kept.mp3", 0),
            ],
        )
        queue = sqlite3.connect(":memory:")
        queue.execute(
            "CREATE TABLE jobs (path TEXT PRIMARY KEY, status TEXT)"
        )
        queue.executemany(
            "INSERT INTO jobs (path, status) VALUES (?, ?)",
            [
                ("done.mp3", "DONE"),
                ("skipped.mp3", "SKIPPED"),
                ("kept.mp3", "DONE"),
            ],
        )
        self.assertEqual(music_gate.reconcile_skips(state, queue), 1)
        rows = dict(state.execute("SELECT path, skipped FROM scores"))
        self.assertEqual(rows["done.mp3"], 0)
        self.assertEqual(rows["skipped.mp3"], 1)
        self.assertEqual(rows["missing.mp3"], 1)
        self.assertEqual(rows["kept.mp3"], 0)
        state.close()
        queue.close()


    def test_load_gate_retries_until_the_delegate_works(self) -> None:
        calls = []
        sleeps = []

        class FakeGate:
            pass

        def factory():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("Failed to load delegate from libedgetpu.so.1")
            return FakeGate()

        gate = music_gate.load_gate_with_retry(
            gate_factory=factory,
            sleep=sleeps.append,
            retry_seconds=0,
        )
        self.assertIsInstance(gate, FakeGate)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [1.0, 1.0])
        self.assertEqual(music_gate.STATE["attempts"], 2)
        self.assertEqual(music_gate.STATE["status"], "error")

    def test_fatal_coral_error_detection(self) -> None:
        self.assertTrue(music_gate.is_fatal_coral_error(
            RuntimeError("Failed to load delegate from libedgetpu.so.1")
        ))
        self.assertTrue(music_gate.is_fatal_coral_error(
            RuntimeError("USB device disappeared")
        ))
        self.assertFalse(music_gate.is_fatal_coral_error(
            RuntimeError("missing audio")
        ))

    def test_queue_stats_are_cached_briefly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "queue.db")
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)"
            )
            connection.execute(
                "INSERT INTO jobs (status) VALUES ('PENDING')"
            )
            connection.commit()
            connection.close()
            music_gate.QUEUE_DB = path
            music_gate.QUEUE_CACHE_AT = 0.0
            music_gate.QUEUE_CACHE_VALUE = {}
            self.assertEqual(music_gate.queue_stats(), {"PENDING": 1})
            connection = sqlite3.connect(path)
            connection.execute("INSERT INTO jobs (status) VALUES ('DONE')")
            connection.commit()
            connection.close()
            self.assertEqual(music_gate.queue_stats(), {"PENDING": 1})
            music_gate.QUEUE_CACHE_AT = 0.0
            self.assertEqual(
                music_gate.queue_stats(),
                {"PENDING": 1, "DONE": 1},
            )

    def test_validate_score_path_stays_under_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = os.path.join(directory, "data")
            os.makedirs(root)
            target = os.path.join(root, "segment.mp3")
            open(target, "w").close()
            self.assertEqual(
                music_gate.validate_score_path(target, root=root),
                os.path.realpath(target),
            )
            self.assertIsNone(
                music_gate.validate_score_path("../escape.mp3", root=root)
            )
            self.assertIsNone(music_gate.validate_score_path("", root=root))
            self.assertIsNone(music_gate.validate_score_path(None, root=root))

    def test_watchdog_restart_detection(self) -> None:
        self.assertFalse(music_gate.should_watchdog_restart(0, 0, 100, 120))
        self.assertFalse(music_gate.should_watchdog_restart(
            100, 150, 200, 120,
        ))
        self.assertTrue(music_gate.should_watchdog_restart(
            100, 100, 250, 120,
        ))
        self.assertTrue(music_gate.should_watchdog_restart(
            100, 0, 250, 120,
        ))

    def test_decode_uses_timeout(self) -> None:
        import subprocess

        calls = []

        class Completed:
            returncode = 0
            stdout = b""

        def run(command, **kwargs):
            calls.append(kwargs)
            return Completed()

        original = music_gate.subprocess.run
        music_gate.subprocess.run = run
        try:
            music_gate.decode("sample.wav", timeout=7.5)
        finally:
            music_gate.subprocess.run = original
        self.assertEqual(calls[0]["timeout"], 7.5)

        def timeout_run(command, **kwargs):
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

        music_gate.subprocess.run = timeout_run
        try:
            with self.assertRaises(RuntimeError) as raised:
                music_gate.decode("sample.wav", timeout=2)
        finally:
            music_gate.subprocess.run = original
        self.assertIn("timed out", str(raised.exception))

    def test_on_demand_score_cache_and_skip_state(self) -> None:
        class FakeGate:
            def __init__(self, state):
                self.state = state
                self.calls = 0

            def score(self, path):
                self.calls += 1
                return {
                    "musicFraction": 1.0,
                    "speechFraction": 0.0,
                    "maxMusic": 0.99,
                    "maxSpeech": 0.01,
                    "musicOnly": True,
                    "latencyMs": 2.0,
                    "p95LatencyMs": 2.0,
                    "features": {"siren": 0.0},
                    "topClasses": [["Music", 5]],
                }

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "segment.mp3")
            open(path, "w").close()
            music_gate.STATE_DB = os.path.join(directory, "state.db")
            music_gate.QUEUE_DB = os.path.join(directory, "queue.db")
            music_gate.MODE = "skip"
            state = music_gate.open_state()
            gate = FakeGate(state)
            try:
                first = music_gate.score_and_store(gate, path, "voh3")
                second = music_gate.score_and_store(gate, path, "voh3")
                self.assertFalse(first["cached"])
                self.assertTrue(first["musicOnly"])
                self.assertTrue(second["cached"])
                self.assertEqual(gate.calls, 1)
                row = state.execute(
                    "SELECT skipped, music_only FROM scores WHERE path = ?",
                    (path,),
                ).fetchone()
                self.assertEqual(tuple(row), (1, 1))
                with music_gate.LOCK:
                    music_gate.STATE["status"] = "online"
                payload = music_gate.health_payload()
                self.assertIn("lastScoredAt", payload)
                self.assertTrue(payload["healthy"])
                self.assertFalse(payload["stale"])
                self.assertEqual(payload["scoredLastHour"], 1)
                state.execute(
                    "UPDATE scores SET scored_at = ? WHERE path = ?",
                    ("2020-01-01T00:00:00+00:00", path),
                )
                state.commit()
                with music_gate.LOCK:
                    music_gate.STATE["lastScoredAt"] = (
                        "2020-01-01T00:00:00+00:00"
                    )
                stale_payload = music_gate.health_payload()
                self.assertTrue(stale_payload["stale"])
            finally:
                state.close()

    def test_old_score_row_is_reused_without_scoring(self) -> None:
        class FakeGate:
            def __init__(self, state):
                self.state = state
                self.calls = 0

            def score(self, path):
                self.calls += 1
                raise AssertionError("should use cached row")

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "segment.mp3")
            open(path, "w").close()
            connection = sqlite3.connect(os.path.join(directory, "state.db"))
            music_gate.STATE_DB = os.path.join(directory, "state.db")
            connection.execute(
                "CREATE TABLE scores (path TEXT PRIMARY KEY, "
                "scored_at TEXT NOT NULL, music_fraction REAL, "
                "speech_fraction REAL, max_music REAL, max_speech REAL, "
                "music_only INTEGER NOT NULL DEFAULT 0, "
                "skipped INTEGER NOT NULL DEFAULT 0, latency_ms REAL, "
                "error TEXT)"
            )
            connection.execute(
                "CREATE TABLE features (path TEXT PRIMARY KEY, "
                "source_id TEXT, scored_at TEXT NOT NULL, "
                "features TEXT NOT NULL, top_classes TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO scores VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path, "2026-12-15T00:00:00+00:00", 0.0, 1.0,
                    0.0, 1.0, 0, 0, 3.0, None,
                ),
            )
            connection.commit()
            cached = music_gate.cached_score(connection, path)
            gate = FakeGate(connection)
            result = music_gate.score_and_store(gate, path, "voh3")
            self.assertFalse(cached["musicOnly"])
            self.assertTrue(result["cached"])
            self.assertEqual(gate.calls, 0)
            connection.close()

    def test_broken_pipe_is_silenced(self) -> None:
        class BrokenWriter:
            def write(self, value):
                raise BrokenPipeError("client disconnected")

        class DummyHandler(music_gate.Handler):
            def __init__(self):
                self.wfile = BrokenWriter()

            def send_response(self, status):
                pass

            def send_header(self, key, value):
                pass

            def end_headers(self):
                pass

        DummyHandler()._send_json(200, {"ok": True})


if __name__ == "__main__":
    unittest.main()
