import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "teardown.sh"


class MasterTeardownTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.radio_root = Path(self.directory.name) / "radio"
        self.radio_root.mkdir()
        self.env = os.environ.copy()
        self.env.update({
            "RADIO_ROOT": str(self.radio_root),
            "GCLOUD_PROJECT": "test-project",
        })

    def run_script(self, *args):
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def test_default_dry_run_prints_each_component_once(self):
        result = self.run_script("--only", "all", "--scope", "local")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("dry-run; pass --apply to execute", result.stdout)
        markers = [
            "[teardown] engine",
            "[teardown] cloud resolver",
            "[teardown] cloud gazetteer job/scheduler",
            "[teardown] legacy gazetteer artifacts scope=local",
            "[teardown] SQLite gazetteer artifacts scope=local",
            "[teardown] watch-tiles",
            "[teardown] Pi gateway",
            "[teardown] radio scope=local",
        ]
        for marker in markers:
            self.assertEqual(result.stdout.count(marker), 1, marker)
        self.assertIn("shared Firestore, Storage, Functions, seeds and Artifact Registry repo kept", result.stdout)

    def test_dry_run_does_not_invoke_radio_setup(self):
        marker = self.radio_root / "called"
        setup = self.radio_root / "setup.sh"
        setup.write_text(f"#!/usr/bin/env bash\necho called > {marker}\n")
        result = self.run_script("--only", "radio", "--scope", "local")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())

    def test_apply_delegates_local_radio_remove(self):
        marker = self.radio_root / "called"
        setup = self.radio_root / "setup.sh"
        setup.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s|%s\\n' \"$RADIO_PURGE\" \"$*\" > {marker}\n"
        )
        result = self.run_script(
            "--only",
            "radio",
            "--scope",
            "local",
            "--apply",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text(), "off|-remove\n")
        marker.unlink()
        result = self.run_script(
            "--only",
            "radio",
            "--scope",
            "local",
            "--purge",
            "--apply",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text(), "on|-remove\n")


if __name__ == "__main__":
    unittest.main()
