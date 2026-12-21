import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import gazetteer_sync
from tools.gazetteer_sync import (
    in_window,
    manifest_artifact,
    read_current,
    seed,
)


class GazetteerSyncTests(unittest.TestCase):
    def test_overnight_window(self):
        from datetime import time

        self.assertTrue(in_window(time(23, 30), "23:00", "04:45"))
        self.assertTrue(in_window(time(4, 30), "23:00", "04:45"))
        self.assertFalse(in_window(time(12, 0), "23:00", "04:45"))

    def test_daytime_window(self):
        from datetime import time

        self.assertTrue(in_window(time(1, 30), "01:00", "04:00"))
        self.assertFalse(in_window(time(23, 30), "01:00", "04:00"))

    def test_seed_creates_current_symlink_from_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.sqlite").write_bytes(b"sqlite-fixture")
            runtime = root / "runtime"
            gazetteer = runtime / "gazetteer"
            seed(root, gazetteer, runtime)
            self.assertEqual(read_current(gazetteer), "seed")
            self.assertTrue(
                (gazetteer / "current" / "hcmc_gazetteer.sqlite").exists()
            )
            self.assertFalse(
                (gazetteer / "current" / "hcmc_gazetteer.json").exists()
            )
            state = json.loads(
                (gazetteer / "state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["status"], "seeded")
            self.assertEqual(state["format"], "spatialite")

    def test_seed_does_nothing_without_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.json").write_text("[]", encoding="utf-8")
            runtime = root / "runtime"
            gazetteer = runtime / "gazetteer"
            seed(root, gazetteer, runtime)
            self.assertIsNone(read_current(gazetteer))
            self.assertFalse((gazetteer / "versions" / "seed").exists())

    def test_manifest_artifact_spatialite(self):
        manifest = {
            "schemaVersion": 3,
            "version": "20261218T000000Z",
            "format": "spatialite",
            "artifactUrl": "https://example.test/hcmc_gazetteer.sqlite",
            "artifactSha256": "a" * 64,
            "artifactBytes": 123,
            "spatialite": {
                "url": "https://example.test/hcmc_gazetteer.sqlite",
                "sha256": "b" * 64,
                "bytes": 456,
                "filename": "hcmc_gazetteer.sqlite",
            },
        }
        artifact = manifest_artifact(manifest)
        self.assertEqual(artifact["format"], "spatialite")
        self.assertEqual(artifact["sha256"], "b" * 64)
        self.assertEqual(artifact["bytes"], 456)
        self.assertEqual(artifact["filename"], "hcmc_gazetteer.sqlite")

    def test_manifest_rejects_schema_v3_json(self):
        with self.assertRaises(RuntimeError):
            manifest_artifact({
                "schemaVersion": 3,
                "format": "json",
                "artifactUrl": "https://example.test/hcmc_gazetteer.json",
                "artifactSha256": "a" * 64,
            })

    def test_manifest_rejects_json_and_missing_spatialite(self):
        with self.assertRaises(RuntimeError):
            manifest_artifact({
                "schemaVersion": 2,
                "format": "json",
                "artifactUrl": "https://example.test/hcmc_gazetteer.json",
                "artifactSha256": "a" * 64,
            })
        with self.assertRaises(RuntimeError):
            manifest_artifact({
                "schemaVersion": 3,
                "format": "spatialite",
                "counts": {},
            })


    def run_sync_main(self, root, extra_args, manifest):
        payload = b"sqlite-artifact"
        digest = hashlib.sha256(payload).hexdigest()

        def fake_download(url, path, timeout=120):
            Path(path).write_bytes(payload)

        argv = [
            "gazetteer_sync.py",
            "--root", str(root),
            "--runtime-dir", str(root / "runtime"),
            "--manifest-url", "https://example.test/manifest.json",
            "--stage-only" if "--stage-only" in extra_args else "--force",
        ]
        if "--stage-only" in extra_args:
            argv.append("--force")
        manifest = {
            **manifest,
            "schemaVersion": 3,
            "version": manifest.get("version", "v1"),
            "format": "spatialite",
            "spatialite": {
                "filename": "hcmc_gazetteer.sqlite",
                "url": "https://example.test/hcmc_gazetteer.sqlite",
                "sha256": digest,
                "bytes": len(payload),
            },
        }
        with patch.object(gazetteer_sync, "fetch_json", return_value=manifest):
            with patch.object(gazetteer_sync, "download", side_effect=fake_download):
                with patch.object(
                    gazetteer_sync,
                    "validate",
                    return_value={"ok": True, "counts": {"entries": 1}},
                ):
                    with patch.object(gazetteer_sync, "restart") as restart:
                        with patch.object(gazetteer_sync, "healthy", return_value=True):
                            with patch.object(sys, "argv", argv):
                                with redirect_stdout(io.StringIO()):
                                    gazetteer_sync.main()
        return restart

    def test_stage_only_validates_without_switching_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.sqlite").write_bytes(b"seed")
            boundary = data / "hcmc_boundary.json"
            boundary.write_text("{}")
            restart = self.run_sync_main(
                root,
                ["--stage-only"],
                {"version": "v1"},
            )
            gazetteer = root / "runtime" / "gazetteer"
            self.assertEqual(read_current(gazetteer), "seed")
            self.assertTrue(
                (gazetteer / "versions" / "v1" / "hcmc_gazetteer.sqlite").exists()
            )
            state = json.loads(
                (gazetteer / "state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["status"], "staged")
            self.assertEqual(state["format"], "spatialite")
            restart.assert_not_called()

    def test_promote_switches_current_and_restarts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.sqlite").write_bytes(b"seed")
            (data / "hcmc_boundary.json").write_text("{}")
            restart = self.run_sync_main(root, [], {"version": "v2"})
            gazetteer = root / "runtime" / "gazetteer"
            self.assertEqual(read_current(gazetteer), "v2")
            state = json.loads(
                (gazetteer / "state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["status"], "updated")
            self.assertEqual(state["format"], "spatialite")
            restart.assert_called_once()

    def test_json_manifest_exits_without_changing_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.sqlite").write_bytes(b"seed")
            (data / "hcmc_boundary.json").write_text("{}")
            argv = [
                "gazetteer_sync.py",
                "--root", str(root),
                "--runtime-dir", str(root / "runtime"),
                "--manifest-url", "https://example.test/manifest.json",
                "--force",
            ]
            manifest = {
                "schemaVersion": 3,
                "version": "v3",
                "format": "json",
                "artifactUrl": "https://example.test/hcmc_gazetteer.json",
                "artifactSha256": "a" * 64,
            }
            with patch.object(gazetteer_sync, "fetch_json", return_value=manifest):
                with patch.object(sys, "argv", argv):
                    with self.assertRaises(SystemExit):
                        with redirect_stdout(io.StringIO()):
                            gazetteer_sync.main()
            gazetteer = root / "runtime" / "gazetteer"
            self.assertEqual(read_current(gazetteer), "seed")
            self.assertFalse((gazetteer / "versions" / "v3").exists())



if __name__ == "__main__":
    unittest.main()
