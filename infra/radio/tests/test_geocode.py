import os
import tempfile
import unittest
from pathlib import Path

from app.geocode import (
    GazetteerEntry,
    base_name,
    boundary_path_for,
    load_gazetteer,
    load_hcmc_boundary,
    resolve_gazetteer_path,
    split_components,
)


class BoundaryScopeTests(unittest.TestCase):
    def test_merged_hcmc_boundary_scope(self):
        boundary = load_hcmc_boundary(boundary_path_for())
        self.assertIsNotNone(boundary)
        for point in (
            (10.776, 106.700),
            (11.0, 106.65),
            (10.35, 107.08),
            (8.68, 106.60),
        ):
            self.assertTrue(boundary.contains(*point), point)
        for point in (
            (10.943, 107.14),
            (10.79, 106.95),
            (11.3, 106.1),
            (21.03, 105.83),
        ):
            self.assertFalse(boundary.contains(*point), point)


class ComponentTests(unittest.TestCase):
    def test_near_points_form_one_component(self):
        components = split_components([
            (10.80, 106.70),
            (10.801, 106.701),
            (10.799, 106.699),
        ])
        self.assertEqual(len(components), 1)
        self.assertEqual(len(components[0]), 3)

    def test_far_points_form_separate_components(self):
        components = split_components([
            (10.80, 106.70),
            (10.801, 106.701),
            (10.95, 106.95),
            (10.951, 106.951),
        ])
        self.assertEqual(len(components), 2)
        self.assertEqual(len(components[0]), 2)
        self.assertEqual(len(components[1]), 2)

    def test_entry_derives_components_from_points(self):
        entry = GazetteerEntry(
            name="Nguyễn Văn Linh",
            aliases=("nguyen van linh",),
            lat=10.8,
            lng=106.7,
            kind="road",
            points=(
                (10.80, 106.70),
                (10.95, 106.95),
            ),
        )
        self.assertEqual(len(entry.components), 2)

    def test_base_name_strips_road_prefix(self):
        self.assertEqual(base_name("Đường Nguyễn Văn Linh"), "nguyen van linh")
        self.assertEqual(base_name("Nguyễn Văn Linh"), "nguyen van linh")


class GazetteerSourceTests(unittest.TestCase):
    def test_rejects_json_configuration_and_json_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "gazetteer.json")
            Path(path).write_text("[]", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                resolve_gazetteer_path(path, root=directory)
            with self.assertRaises(RuntimeError):
                load_gazetteer(path, (8.62, 106.32, 11.51, 107.58))

    def test_resolves_sqlite_sibling_baked_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            sqlite_path = data / "hcmc_gazetteer.sqlite"
            sqlite_path.write_bytes(b"SQLite format 3\x00")
            resolved = resolve_gazetteer_path(
                "/missing/runtime/hcmc_gazetteer.sqlite",
                root=directory,
            )
            self.assertEqual(resolved, str(sqlite_path))


if __name__ == "__main__":
    unittest.main()
