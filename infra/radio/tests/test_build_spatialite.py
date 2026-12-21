import os
import tempfile
import unittest

from app.geodb import GazetteerDB, connect, load_spatialite
from fixture_db import sample_admin_data
from scripts.build_spatialite import (
    AdminLocator,
    Piece,
    SpatialGazetteerBuilder,
    aliases_for,
    classify,
    poi_class,
    road_attributes,
    traffic_eligible,
)


def spatialite_available():
    try:
        connection = connect(":memory:")
        load_spatialite(connection)
        connection.close()
        return True
    except Exception:
        return False


SPATIALITE_OK = spatialite_available()


class FakeBoundary:
    def contains(self, lat, lng):
        return True


class BuildSpatialiteTests(unittest.TestCase):
    def test_traffic_eligibility_uses_osm_tags(self):
        self.assertFalse(traffic_eligible({"highway": "footway"}))
        self.assertFalse(traffic_eligible({"highway": "pedestrian"}))
        self.assertFalse(traffic_eligible({"highway": "steps"}))
        self.assertFalse(traffic_eligible({
            "highway": "residential",
            "motor_vehicle": "private",
        }))
        self.assertFalse(traffic_eligible({
            "highway": "path",
            "route": "hiking",
        }))
        self.assertTrue(traffic_eligible({"highway": "residential"}))
        self.assertTrue(traffic_eligible({"highway": "service"}))
        self.assertIsNone(classify({
            "highway": "footway",
            "bridge": "yes",
        }, "Cầu Đi Bộ"))
        self.assertIsNone(classify({
            "highway": "pedestrian",
            "man_made": "bridge",
        }, "Cầu Bộ Hành"))
        self.assertEqual(
            classify({"highway": "residential", "bridge": "yes"}, "Cầu Lớn"),
            "bridge",
        )
        self.assertEqual(
            classify({"highway": "primary", "tunnel": "yes"}, "Hầm Thủ Thiêm"),
            "tunnel",
        )
        self.assertIsNone(classify({"man_made": "bridge"}, "Cầu Không Xe"))
        self.assertEqual(
            classify({"amenity": "marketplace"}, "Chợ Bến Thành"),
            "landmark",
        )

    def test_admin_locator_uses_geometry_bbox(self):
        locator = AdminLocator(sample_admin_data(), None)
        self.assertEqual(len(locator.areas), 6)
        self.assertEqual(locator.current_code(10.2, 106.2), "VNM.032.001")
        self.assertEqual(locator.current_code(10.8, 106.8), "VNM.032.002")
        self.assertEqual(locator.historical_code(10.8, 106.8), "HIST.VNM.BD")
        self.assertEqual(locator.historical_code(8.0, 100.0), "VNM.032")

    def test_builder_module_imports_and_initializes(self):
        builder = SpatialGazetteerBuilder(
            None,
            sample_admin_data(),
            {"aliases": {"test": ["fixture"]}},
        )
        self.assertIn("fixture", builder.alias_overrides["test"])
        self.assertEqual(builder.locator.merged_code, "VNM.032")


    def test_poi_classes_and_road_attributes(self):
        self.assertEqual(
            poi_class({"amenity": "marketplace"}, "landmark"),
            "market",
        )
        self.assertEqual(
            poi_class({"amenity": "hospital"}, "landmark"),
            "hospital",
        )
        self.assertEqual(
            poi_class({"highway": "services"}, "landmark"),
            "services",
        )
        self.assertEqual(
            poi_class({"landuse": "industrial"}, "landmark"),
            "industrial",
        )
        attributes = road_attributes({
            "bridge": "yes",
            "layer": "2",
            "oneway": "yes",
        })
        self.assertTrue(attributes["bridge"])
        self.assertFalse(attributes["tunnel"])
        self.assertEqual(attributes["layer"], 2)
        self.assertTrue(attributes["oneway"])
        self.assertEqual(
            classify({"highway": "services"}, "Trạm dừng nghỉ"),
            "landmark",
        )
        self.assertEqual(
            classify({"landuse": "industrial"}, "Khu công nghiệp A"),
            "landmark",
        )

    def test_aliases_include_number_variants(self):
        aliases = aliases_for({}, "Đường 3 Tháng 2")
        self.assertIn("duong 3 thang 2", aliases)
        self.assertIn("duong ba thang hai", aliases)

    def test_geometric_crossing_detection_skips_bridges(self):
        builder = SpatialGazetteerBuilder(
            None,
            sample_admin_data(),
            {},
        )
        horizontal = [(10.0, 106.0), (10.0, 106.01)]
        vertical = [(9.995, 106.005), (10.005, 106.005)]
        attrs = {"bridge": False, "tunnel": False, "layer": 0}
        builder._record_crossing_segment(
            "road one",
            ("road one", "HIST.VNM.SG"),
            (1, 2),
            horizontal,
            attrs,
        )
        builder._record_crossing_segment(
            "road two",
            ("road two", "HIST.VNM.SG"),
            (3, 4),
            vertical,
            attrs,
        )
        self.assertEqual(len(builder._crossing_clusters), 1)
        cluster = builder._crossing_clusters[0]
        self.assertAlmostEqual(cluster["lat"], 10.0, places=4)
        self.assertAlmostEqual(cluster["lng"], 106.005, places=4)
        self.assertEqual(
            cluster["base_keys"],
            {"road one", "road two"},
        )
        bridge_builder = SpatialGazetteerBuilder(
            None,
            sample_admin_data(),
            {},
        )
        bridge_builder._record_crossing_segment(
            "road one",
            ("road one", "HIST.VNM.SG"),
            (1, 2),
            horizontal,
            {"bridge": True, "tunnel": False, "layer": 0},
        )
        bridge_builder._record_crossing_segment(
            "road two",
            ("road two", "HIST.VNM.SG"),
            (3, 4),
            vertical,
            attrs,
        )
        self.assertEqual(len(bridge_builder._crossing_clusters), 0)


@unittest.skipUnless(SPATIALITE_OK, "mod_spatialite is not available")
class DerivedIntersectionBuildTests(unittest.TestCase):
    def test_writes_derived_intersection_and_component_attributes(self):
        with tempfile.TemporaryDirectory() as directory:
            boundary = FakeBoundary()
            admin = sample_admin_data()
            builder = SpatialGazetteerBuilder(boundary, admin, {})
            first_coords = [(10.0, 106.0), (10.0, 106.01)]
            second_coords = [(9.995, 106.005), (10.005, 106.005)]
            first_code = builder.locator.historical_code(10.0, 106.005)
            second_code = builder.locator.historical_code(10.0, 106.005)
            first_key = ("road one", first_code)
            second_key = ("road two", second_code)
            first = Piece(
                [1, 2],
                first_coords,
                "Road One",
                "road",
                {"road one"},
                "way",
                "1",
                highway_class="residential",
                oneway=True,
            )
            second = Piece(
                [3, 4],
                second_coords,
                "Road Two",
                "road",
                {"road two"},
                "way",
                "2",
                highway_class="residential",
                layer=0,
            )
            builder.road_groups[first_key].append(first)
            builder.road_groups[second_key].append(second)
            builder.road_key_names["road one"].add("Road One")
            builder.road_key_names["road two"].add("Road Two")
            attrs = {"bridge": False, "tunnel": False, "layer": 0}
            builder._record_crossing_segment(
                "road one",
                first_key,
                [1, 2],
                first_coords,
                attrs,
            )
            builder._record_crossing_segment(
                "road two",
                second_key,
                [3, 4],
                second_coords,
                attrs,
            )
            output = os.path.join(directory, "derived.sqlite")
            result = builder.write_database(
                __import__("pathlib").Path(output),
                admin,
                {
                    "built_at": "2026-12-20T00:00:00+00:00",
                    "admin_version": admin["version"],
                    "scope": "VNM.032",
                },
            )
            self.assertEqual(result["counts"]["derivedIntersections"], 1)
            self.assertEqual(result["counts"]["intersections"], 1)
            self.assertGreaterEqual(result["counts"]["roadTopology"], 1)
            database = GazetteerDB(output)
            try:
                row = database._fetchone(
                    "SELECT derived, name, lat, lng FROM intersections"
                )
                self.assertEqual(int(row["derived"]), 1)
                self.assertIsNone(row["name"])
                self.assertAlmostEqual(float(row["lat"]), 10.0, places=4)
                self.assertAlmostEqual(float(row["lng"]), 106.005, places=4)
                links = database._fetchall(
                    "SELECT DISTINCT road_id FROM intersection_roads"
                )
                self.assertEqual(len(links), 2)
                component = database._fetchone(
                    "SELECT bridge, tunnel, layer, oneway FROM road_components "
                    "WHERE road_id = (SELECT id FROM roads WHERE name = 'Road One')"
                )
                self.assertEqual(int(component["oneway"]), 1)
            finally:
                database.close()


if __name__ == "__main__":
    unittest.main()
