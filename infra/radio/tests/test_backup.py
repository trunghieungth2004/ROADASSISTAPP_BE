import json
import os
import sqlite3
import tarfile
import tempfile
import unittest
from pathlib import Path

from tools.backup_radio import (
    backup_if_due,
    create_backup,
    restore_backup,
    verify_archive,
)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "radio"
        runtime = self.root / "runtime"
        config = self.root / "config"
        runtime.mkdir(parents=True)
        config.mkdir(parents=True)
        connection = sqlite3.connect(runtime / "radio.db")
        connection.execute("CREATE TABLE reports (seq INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO reports VALUES (1)")
        connection.commit()
        connection.close()
        connection = sqlite3.connect(runtime / "queue.db")
        connection.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY)")
        connection.commit()
        connection.close()
        (runtime / "location-overrides.json").write_text(
            json.dumps({"1": {"action": "keep"}}),
            encoding="utf-8",
        )
        (runtime / "source-state.json").write_text(
            json.dumps({"sources": {"voh3": {"enabled": True}}}),
            encoding="utf-8",
        )
        (runtime / "radio-settings.json").write_text(
            json.dumps({"audioRetentionGb": 2.5}),
            encoding="utf-8",
        )
        (config / "gate.json").write_text(
            json.dumps({"hazard_keywords": ["tai nan"]}),
            encoding="utf-8",
        )
        (config / "radio.json").write_text(
            json.dumps({"apiSecret": "super-secret"}),
            encoding="utf-8",
        )
        (config / "sources.json").write_text(
            json.dumps({"sources": [{
                "id": "voh3",
                "url": "https://example.test/live.m3u8?token=very-secret-token",
            }]}),
            encoding="utf-8",
        )
        (self.root / ".env").write_text(
            "RADIO_API_SECRET=super-secret\n",
            encoding="utf-8",
        )
        (runtime / "gazetteer").mkdir()
        (runtime / "gazetteer" / "state.json").write_text(
            json.dumps({"status": "current", "version": "20261212T174044Z"}),
            encoding="utf-8",
        )

    def members(self, path: str) -> list[str]:
        with tarfile.open(path, "r:gz") as archive:
            return archive.getnames()

    def test_backup_contains_databases_and_sanitized_external(self):
        external = Path(self.directory.name) / "external"
        result = create_backup(
            self.root,
            external_dir=external,
            keep=2,
        )
        self.assertEqual(result["status"], "ok")
        self.assertTrue(Path(result["archive"]).exists())
        self.assertTrue(Path(result["external"]).exists())
        local_members = self.members(result["archive"])
        self.assertIn("radio.db", local_members)
        self.assertIn("queue.db", local_members)
        self.assertIn("location-overrides.json", local_members)
        self.assertIn("radio-settings.json", local_members)
        self.assertNotIn(".env", local_members)
        self.assertNotIn("config/radio.json", local_members)
        self.assertTrue(verify_archive(result["archive"])["ok"])
        self.assertTrue(verify_archive(result["external"])["ok"])
        with tarfile.open(result["external"], "r:gz") as archive:
            sources = archive.extractfile("config/sources.json").read().decode(
                "utf-8"
            )
            self.assertNotIn("very-secret-token", sources)
            self.assertIn("<redacted>", sources)
            text = archive.extractfile("metadata.json").read().decode("utf-8")
            self.assertNotIn("super-secret", text)
        for member in local_members:
            self.assertNotIn("very-secret-token", member)

    def test_restore_backup_recreates_runtime_files(self):
        result = create_backup(self.root)
        target = Path(self.directory.name) / "restore"
        restored = restore_backup(result["archive"], target)
        self.assertEqual(restored["status"], "restored")
        self.assertTrue((target / "radio.db").exists())
        self.assertEqual(
            json.loads((target / "location-overrides.json").read_text()),
            {"1": {"action": "keep"}},
        )
        self.assertEqual(
            json.loads((target / "radio-settings.json").read_text()),
            {"audioRetentionGb": 2.5},
        )

    def test_backup_if_due_skips_recent_archive(self):
        first = backup_if_due(self.root, interval_seconds=3600)
        self.assertIsNotNone(first)
        second = backup_if_due(self.root, interval_seconds=3600)
        self.assertIsNone(second)

    def test_retention_keeps_newest_archives(self):
        for _ in range(3):
            create_backup(self.root, keep=2)
            import time
            time.sleep(0.01)
        archives = sorted(
            (self.root / "runtime" / "backups").glob("radio-backup-*.tar.gz")
        )
        self.assertLessEqual(len(archives), 2)


if __name__ == "__main__":
    unittest.main()
