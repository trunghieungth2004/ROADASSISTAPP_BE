import os
import sqlite3
import sys
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "coral_kws"))

import music_gate


class MusicGateTests(unittest.TestCase):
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

if __name__ == "__main__":
    unittest.main()
