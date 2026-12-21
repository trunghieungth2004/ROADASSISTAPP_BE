import json
import os
import tempfile
import unittest
from pathlib import Path

from app.geodb import connect, load_spatialite
from fixture_db import build_fixture_db
from scripts.validate_spatialite import validation_report


def spatialite_available():
    try:
        connection = connect(":memory:")
        load_spatialite(connection)
        connection.close()
        return True
    except Exception:
        return False


SPATIALITE_OK = spatialite_available()


@unittest.skipUnless(SPATIALITE_OK, "mod_spatialite is not available")
class SpatialiteValidationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.path = str(root / "fixture.sqlite")
        build_fixture_db(self.path, include_ineligible=False)
        self.boundary = str(root / "boundary.json")
        with open(self.boundary, "w", encoding="utf-8") as handle:
            json.dump({
                "source": "fixture",
                "polygons": [[
                    [10.0, 106.0],
                    [10.0, 107.0],
                    [11.0, 107.0],
                    [11.0, 106.0],
                    [10.0, 106.0],
                ]],
            }, handle)

    def test_valid_spatialite_artifact_passes(self):
        report = validation_report(
            self.path,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
            require_metadata=True,
        )
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["format"], "spatialite")
        self.assertEqual(report["schemaVersion"], 3)
        self.assertEqual(report["counts"]["roads"], 13)
        self.assertEqual(report["counts"]["adminAreas"], 6)
        self.assertGreaterEqual(report["counts"]["roadTopology"], 1)
        self.assertEqual(report["spatialIndexes"], [
            "idx_admin_areas_geometry",
            "idx_road_components_geometry",
            "idx_intersections_geometry",
            "idx_anchors_geometry",
        ])
        self.assertEqual(report["outsideComponents"], 0)
        self.assertEqual(report["orphanAliases"], 0)

    def test_requires_scope_and_entry_counts_when_requested(self):
        report = validation_report(
            self.path,
            self.boundary,
            min_entries=100,
            require_metadata=True,
            require_scope=True,
        )
        self.assertFalse(report["ok"])
        errors = " ".join(report["errors"])
        self.assertIn("minimum is 100", errors)
        self.assertIn("current commune/ward admin areas", errors)

    def test_missing_artifact_reports_failure(self):
        report = validation_report(
            str(Path(self.directory.name) / "missing.sqlite"),
            self.boundary,
            min_entries=0,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(report["errors"])


if __name__ == "__main__":
    unittest.main()
