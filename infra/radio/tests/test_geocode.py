import json
import os
import tempfile
import unittest

from app.geocode import (
    Gazetteer,
    GazetteerEntry,
    HCMC_BOUNDS,
    base_name,
    boundary_path_for,
    load_hcmc_boundary,
    merge_prefix_entries,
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


class PrefixMergeTests(unittest.TestCase):
    def test_base_name_strips_road_prefix(self):
        self.assertEqual(base_name("Đường Nguyễn Văn Linh"), "nguyen van linh")
        self.assertEqual(base_name("Nguyễn Văn Linh"), "nguyen van linh")

    def test_prefix_variants_merge_points_and_aliases(self):
        first = GazetteerEntry(
            name="Nguyễn Văn Linh",
            aliases=("nguyen van linh",),
            lat=10.70,
            lng=106.60,
            kind="road",
            points=((10.70, 106.60), (10.71, 106.61)),
        )
        second = GazetteerEntry(
            name="Đường Nguyễn Văn Linh",
            aliases=("duong nguyen van linh",),
            lat=10.72,
            lng=106.62,
            kind="road",
            points=((10.72, 106.62), (10.73, 106.63)),
        )
        merged = merge_prefix_entries([first, second])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0].points), 4)
        self.assertIn("duong nguyen van linh", merged[0].aliases)
        self.assertIn("nguyen van linh", merged[0].aliases)

    def test_prefix_variants_stay_separate_when_far_apart(self):
        first = GazetteerEntry(
            name="Nguyễn Văn Linh",
            aliases=("nguyen van linh",),
            lat=10.70,
            lng=106.60,
            kind="road",
            points=((10.7000, 106.6000), (10.7050, 106.6050)),
        )
        second = GazetteerEntry(
            name="Đường Nguyễn Văn Linh",
            aliases=("duong nguyen van linh",),
            lat=11.00,
            lng=107.00,
            kind="road",
            points=((11.0000, 107.0000), (11.0050, 107.0050)),
        )
        merged = merge_prefix_entries([first, second])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0].components), 2)
        self.assertTrue(merged[0].ambiguous)

    def test_prefix_merge_preserves_generic_and_ambiguous(self):
        first = GazetteerEntry(
            name="Đường số 1",
            aliases=("duong so 1",),
            lat=10.70,
            lng=106.60,
            kind="road",
            ambiguous=True,
            generic=True,
        )
        second = GazetteerEntry(
            name="Đường Số 1",
            aliases=("duong so 1",),
            lat=10.71,
            lng=106.61,
            kind="road",
            ambiguous=True,
            generic=True,
        )
        merged = merge_prefix_entries([first, second])
        self.assertTrue(merged[0].ambiguous)
        self.assertTrue(merged[0].generic)


class GazetteerLoadTests(unittest.TestCase):
    def test_loads_ambiguity_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "gazetteer.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump([
                    {
                        "name": "Đường số 1",
                        "aliases": ["duong so 1"],
                        "lat": 10.70,
                        "lng": 106.60,
                        "kind": "road",
                        "points": [[10.70, 106.60], [10.90, 106.90]],
                        "components": [
                            [[10.70, 106.60]],
                            [[10.90, 106.90]],
                        ],
                        "ambiguous": True,
                        "generic": True,
                        "inHcmc": True,
                        "manual": False,
                    },
                ], handle)
            gazetteer = Gazetteer(path, HCMC_BOUNDS)
            entry = gazetteer.entries[0]
            self.assertTrue(entry.ambiguous)
            self.assertTrue(entry.generic)
            self.assertTrue(entry.in_hcmc)
            self.assertFalse(entry.manual)

    def test_derives_ambiguity_for_legacy_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "gazetteer.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump([
                    {
                        "name": "Đường tách rời",
                        "aliases": ["duong tach roi"],
                        "lat": 10.70,
                        "lng": 106.60,
                        "kind": "road",
                        "points": [[10.70, 106.60], [10.90, 106.90]],
                        "components": [
                            [[10.70, 106.60]],
                            [[10.90, 106.90]],
                        ],
                    },
                ], handle)
            gazetteer = Gazetteer(path, HCMC_BOUNDS)
            self.assertTrue(gazetteer.entries[0].ambiguous)


if __name__ == "__main__":
    unittest.main()
