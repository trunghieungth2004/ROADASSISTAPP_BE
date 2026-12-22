import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pi"))
import watch_tiles_sync as sync_module


def make_bundle(path, version, tiles=("light/16/1/1.webp", "dark/16/1/1.webp"), extra=None):
    with tarfile.open(path, "w:gz") as archive:
        for name in tiles:
            data = b"RIFF" + version.encode() + b"-" + name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for name, data in (extra or {}).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


class WatchTilesSyncTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "pi-root"
        self.bucket = self.base / "bucket"
        self.bucket.mkdir(parents=True)
        self.root.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self, version, tiles=("light/16/1/1.webp", "dark/16/1/1.webp"),
                       extra=None, corrupt_sha=False):
        bundle = self.bucket / f"{version}.tar.gz"
        digest, size = make_bundle(bundle, version, tiles=tiles, extra=extra)
        if corrupt_sha:
            digest = "0" * 64
        counts = {"light": sum(1 for t in tiles if t.startswith("light/")),
                  "dark": sum(1 for t in tiles if t.startswith("dark/"))}
        manifest = {
            "version": version,
            "format": "watch-tiles-v1",
            "themes": ["light", "dark"],
            "tileCount": counts,
            "bytes": size,
            "sha256": digest,
            "url": bundle.as_uri(),
        }
        path = self.bucket / f"{version}.manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path.as_uri()

    def run_sync(self, url, keep=2, force=False):
        args = sync_module.parse_args([
            "--root", str(self.root),
            "--manifest-url", url,
            "--keep", str(keep),
        ])
        if force:
            args.force = True
        return sync_module.sync(args)

    def test_installs_and_swaps_current(self):
        url = self.write_manifest("20261218T000000Z")
        self.assertEqual(self.run_sync(url), 0)
        state_root = self.root / "runtime" / "watch-tiles"
        self.assertTrue((state_root / "current").is_symlink())
        self.assertEqual((state_root / "current").resolve().name, "20261218T000000Z")
        self.assertTrue((state_root / "current" / "light" / "16" / "1" / "1.webp").exists())
        state = json.loads((state_root / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["version"], "20261218T000000Z")
        self.assertEqual(state["tiles"], 2)

    def test_unchanged_version_records_heartbeat_without_swapping(self):
        url = self.write_manifest("v1")
        self.run_sync(url)
        state_root = self.root / "runtime" / "watch-tiles"
        before = (state_root / "state.json").stat().st_mtime_ns
        self.assertEqual(self.run_sync(url), 0)
        self.assertEqual((state_root / "current").resolve().name, "v1")
        self.assertGreater((state_root / "state.json").stat().st_mtime_ns, before)
        state = json.loads((state_root / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["version"], "v1")
        self.assertEqual(state["lastCheckStatus"], "up_to_date")
        self.assertEqual(state["lastCheckedVersion"], "v1")
        self.assertTrue(state["lastCheckAt"])

    def test_checksum_failure_keeps_previous(self):
        self.run_sync(self.write_manifest("v1"))
        bad_url = self.write_manifest("v2", corrupt_sha=True)
        with self.assertRaises(RuntimeError):
            self.run_sync(bad_url)
        state_root = self.root / "runtime" / "watch-tiles"
        self.assertEqual((state_root / "current").resolve().name, "v1")
        self.assertFalse((state_root / "versions" / "v2").exists())

    def test_rejects_path_traversal(self):
        url = self.write_manifest("v1", extra={"../escape.webp": b"bad"})
        with self.assertRaises(RuntimeError):
            self.run_sync(url)
        self.assertFalse((self.root / "runtime" / "escape.webp").exists())

    def test_prunes_old_versions(self):
        for version in ("v1", "v2", "v3"):
            self.run_sync(self.write_manifest(version), keep=2)
        versions = sorted(p.name for p in (self.root / "runtime" / "watch-tiles" / "versions").iterdir()
                          if not p.name.startswith("."))
        self.assertEqual(versions, ["v2", "v3"])
        self.assertEqual((self.root / "runtime" / "watch-tiles" / "current").resolve().name, "v3")


if __name__ == "__main__":
    unittest.main()
