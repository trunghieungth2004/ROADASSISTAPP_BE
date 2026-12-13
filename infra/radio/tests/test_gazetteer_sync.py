import json
import tempfile
import unittest
from pathlib import Path

from tools.gazetteer_sync import in_window, read_current, seed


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

    def test_seed_creates_current_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "hcmc_gazetteer.json").write_text(
                json.dumps([]),
                encoding="utf-8",
            )
            runtime = root / "runtime"
            gazetteer = runtime / "gazetteer"
            seed(root, gazetteer, runtime)
            self.assertEqual(read_current(gazetteer), "seed")
            self.assertTrue(
                (gazetteer / "current" / "hcmc_gazetteer.json").exists()
            )
            self.assertEqual(
                json.loads(
                    (gazetteer / "state.json").read_text(encoding="utf-8")
                )["status"],
                "seeded",
            )


if __name__ == "__main__":
    unittest.main()
