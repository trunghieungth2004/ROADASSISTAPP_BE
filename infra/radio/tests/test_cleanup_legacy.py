import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "cleanup_legacy_geo.py"


class CleanupLegacyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "infra" / "radio"
        self.runtime = self.root / "runtime"
        self.data = self.root / "data"
        self.radio_segment_index = (
            Path(self.directory.name)
            / "functions" / "service" / "radio" / "data" / "segment_index.json"
        )
        self.radio_segment_index.parent.mkdir(parents=True)
        self.data.mkdir(parents=True)
        self.versions = self.runtime / "gazetteer" / "versions" / "v1"
        self.versions.mkdir(parents=True)
        (self.versions / "hcmc_gazetteer.sqlite").write_bytes(b"sqlite")
        (self.versions / "hcmc_gazetteer.json").write_text("[]")
        (self.data / "hcmc_gazetteer.json").write_text("[]")
        (self.data / "hcmc_segments.json").write_text("{}")
        self.radio_segment_index.write_text("{}")
        os.symlink("versions/v1", self.runtime / "gazetteer" / "current")
        (self.root / ".env").write_text(
            "RADIO_GAZETTEER_PATH=/data/gazetteer/current/hcmc_gazetteer.sqlite\n"
        )

    def run_script(self, *args):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
        )
        return result, json.loads(result.stdout) if result.stdout else None

    def test_dry_run_changes_nothing(self):
        result, payload = self.run_script("--mode", "cleanup-legacy")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(payload["removed"], 0)
        self.assertTrue(
            (self.versions / "hcmc_gazetteer.json").exists()
        )

    def test_cleanup_legacy_removes_only_legacy_files(self):
        result, payload = self.run_script(
            "--mode",
            "cleanup-legacy",
            "--apply",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.versions / "hcmc_gazetteer.json").exists())
        self.assertFalse((self.data / "hcmc_gazetteer.json").exists())
        self.assertFalse((self.data / "hcmc_segments.json").exists())
        self.assertFalse(self.radio_segment_index.exists())
        self.assertTrue((self.versions / "hcmc_gazetteer.sqlite").exists())
        self.assertGreater(payload["removed"], 0)

    def test_cleanup_refuses_when_current_has_only_json(self):
        (self.versions / "hcmc_gazetteer.sqlite").unlink()
        result, _ = self.run_script("--mode", "cleanup-legacy", "--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.versions / "hcmc_gazetteer.json").exists())

    def test_teardown_legacy_removes_only_legacy_versions(self):
        old = self.runtime / "gazetteer" / "versions" / "v0"
        old.mkdir(parents=True)
        (old / "hcmc_gazetteer.json").write_text("[]")
        result, payload = self.run_script(
            "--mode",
            "teardown-legacy",
            "--apply",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(old.exists())
        self.assertFalse((self.versions / "hcmc_gazetteer.json").exists())
        self.assertTrue((self.versions / "hcmc_gazetteer.sqlite").exists())
        self.assertGreater(payload["removed"], 0)

    def test_sqlite_teardown_requires_force(self):
        result, _ = self.run_script("--mode", "teardown-sqlite", "--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.versions / "hcmc_gazetteer.sqlite").exists())
        result, payload = self.run_script(
            "--mode",
            "teardown-sqlite",
            "--apply",
            "--force",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.versions / "hcmc_gazetteer.sqlite").exists())
        self.assertGreater(payload["removed"], 0)

    def test_teardown_all_requires_force_when_configured_sqlite(self):
        result, _ = self.run_script("--mode", "teardown-all", "--apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.versions / "hcmc_gazetteer.sqlite").exists())
        self.assertTrue((self.runtime / "gazetteer" / "current").exists())

    def test_teardown_all_removes_runtime_gazetteer(self):
        result, _ = self.run_script(
            "--mode",
            "teardown-all",
            "--apply",
            "--force",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.runtime / "gazetteer" / "current").exists())
        self.assertFalse((self.versions / "hcmc_gazetteer.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
