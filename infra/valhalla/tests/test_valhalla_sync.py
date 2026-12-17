import argparse
import hashlib
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import valhalla_sync


class ValhallaSyncTests(unittest.TestCase):
    def args(self, root: str) -> argparse.Namespace:
        return argparse.Namespace(
            root=root,
            manifest_url="https://example.test/current/manifest.json",
            compose_dir=root,
            timeout=10,
            keep=2,
            force=False,
            no_restart=True,
        )

    def test_downloads_verifies_and_switches_current(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            payload = b"tiles"
            digest = hashlib.sha256(payload).hexdigest()
            manifest = {
                "version": "v1",
                "artifacts": {
                    "tiles.tar": {"sha256": digest, "size": len(payload)},
                },
            }
            original_fetch = valhalla_sync.fetch_json
            original_download = valhalla_sync.download
            valhalla_sync.fetch_json = lambda _url, _timeout: manifest

            def fake_download(_url: str, target: str, _timeout: float) -> None:
                with open(target, "wb") as handle:
                    handle.write(payload)

            valhalla_sync.download = fake_download
            try:
                result = valhalla_sync.sync(self.args(root))
            finally:
                valhalla_sync.fetch_json = original_fetch
                valhalla_sync.download = original_download
            self.assertTrue(result["changed"])
            current = os.path.join(root, "tiles", "current", "tiles.tar")
            self.assertTrue(os.path.exists(current))
            with open(current, "rb") as handle:
                self.assertEqual(handle.read(), payload)
            with open(os.path.join(root, "state.json"), encoding="utf-8") as handle:
                state = json.load(handle)
            self.assertEqual(state["version"], "v1")
            manifest_path = os.path.join(root, "tiles", "current", "manifest.json")
            self.assertTrue(os.path.exists(manifest_path))
            with open(manifest_path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["version"], "v1")

    def test_unchanged_manifest_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            manifest = {
                "version": "v1",
                "artifacts": {
                    "tiles.tar": {"sha256": hashlib.sha256(b"x").hexdigest()},
                },
            }
            original_fetch = valhalla_sync.fetch_json
            original_download = valhalla_sync.download
            valhalla_sync.fetch_json = lambda _url, _timeout: manifest
            def fake_download(_url: str, target: str, _timeout: float) -> None:
                with open(target, "wb") as handle:
                    handle.write(b"x")

            valhalla_sync.download = fake_download
            try:
                valhalla_sync.sync(self.args(root))
                result = valhalla_sync.sync(self.args(root))
                manifest_path = os.path.join(
                    root,
                    "versions",
                    "v1",
                    "manifest.json",
                )
                os.unlink(manifest_path)
                repaired = valhalla_sync.sync(self.args(root))
            finally:
                valhalla_sync.fetch_json = original_fetch
                valhalla_sync.download = original_download
            self.assertFalse(result["changed"])
            self.assertTrue(repaired["repaired"])
            self.assertTrue(os.path.exists(manifest_path))

    def test_failed_restart_rolls_back_to_previous_version(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            payloads = {"v1": b"one", "v2": b"two"}
            current_manifest = {
                "version": "v1",
                "artifacts": {
                    "tiles.tar": {
                        "sha256": hashlib.sha256(payloads["v1"]).hexdigest(),
                    },
                },
            }
            original_fetch = valhalla_sync.fetch_json
            original_download = valhalla_sync.download
            original_restart = valhalla_sync.restart_engine
            valhalla_sync.fetch_json = lambda _url, _timeout: current_manifest

            def fake_download(_url: str, target: str, _timeout: float) -> None:
                with open(target, "wb") as handle:
                    handle.write(payloads[current_manifest["version"]])

            def failing_restart(_compose_dir: str) -> None:
                raise RuntimeError("compose restart failed")

            valhalla_sync.download = fake_download
            try:
                valhalla_sync.sync(self.args(root))
                current_manifest = {
                    "version": "v2",
                    "artifacts": {
                        "tiles.tar": {
                            "sha256": hashlib.sha256(payloads["v2"]).hexdigest(),
                        },
                    },
                }
                args = self.args(root)
                args.no_restart = False
                valhalla_sync.restart_engine = failing_restart
                with self.assertRaises(RuntimeError):
                    valhalla_sync.sync(args)
                current = os.path.realpath(
                    os.path.join(root, "tiles", "current")
                )
            finally:
                valhalla_sync.fetch_json = original_fetch
                valhalla_sync.download = original_download
                valhalla_sync.restart_engine = original_restart
            self.assertTrue(current.endswith(os.path.join("versions", "v1")))
            with open(os.path.join(root, "state.json"), encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["version"], "v1")

    def test_checksum_mismatch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            manifest = {
                "version": "v1",
                "artifacts": {
                    "tiles.tar": {"sha256": "0" * 64},
                },
            }
            original_fetch = valhalla_sync.fetch_json
            original_download = valhalla_sync.download
            valhalla_sync.fetch_json = lambda _url, _timeout: manifest
            def fake_download(_url: str, target: str, _timeout: float) -> None:
                with open(target, "wb") as handle:
                    handle.write(b"wrong")

            valhalla_sync.download = fake_download
            try:
                with self.assertRaises(ValueError):
                    valhalla_sync.sync(self.args(root))
            finally:
                valhalla_sync.fetch_json = original_fetch
                valhalla_sync.download = original_download
            self.assertFalse(os.path.exists(
                os.path.join(root, "tiles", "current")
            ))


if __name__ == "__main__":
    unittest.main()
