import os
import tempfile
import unittest

from app.geodb import (
    GazetteerDB,
    SpatialiteUnavailable,
    connect,
    load_spatialite,
)
from fixture_db import build_fixture_db
from app.geocode import normalise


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
class GazetteerDBTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.directory.name, "fixture.sqlite")
        cls.inserted = build_fixture_db(cls.path)
        cls.db = GazetteerDB(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.directory.cleanup()

    def test_summary_and_counts(self):
        summary = self.db.summary()
        self.assertEqual(summary["pipeline"], "spatialite")
        self.assertEqual(summary["format"], "spatialite")
        self.assertEqual(summary["schemaVersion"], 3)
        self.assertEqual(summary["counts"]["admin_areas"], 6)
        self.assertEqual(summary["counts"]["roads"], 14)
        self.assertGreaterEqual(summary["entries"], 11)
        self.assertGreater(self.db.entry_count(), 0)

    def test_preserves_full_component_geometry(self):
        entry = self.db.lookup_normalized("Trường Chinh")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.component_count(), 1)
        self.assertEqual(len(entry.components[0]), 4)
        self.assertIn("HIST.VNM.SG", entry.admin_codes_for(0))
        self.assertIn("VNM.032.001", entry.admin_codes_for(0))

    def test_same_name_roads_keep_admin_component_identity(self):
        entry = self.db.lookup_normalized("Cách Mạng Tháng Tám")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.component_count(), 2)
        codes = [
            set(entry.admin_codes_for(index))
            for index in range(entry.component_count())
        ]
        self.assertTrue(any("HIST.VNM.SG" in item for item in codes))
        self.assertTrue(any("HIST.VNM.BD" in item for item in codes))
        rows = self.db._fetchall(
            """
            SELECT a.code FROM roads r
            JOIN admin_areas a ON a.id = r.admin_area_id
            WHERE r.normalized_name = 'cach mang thang tam'
            ORDER BY a.code
            """
        )
        self.assertEqual(
            [str(row["code"]) for row in rows],
            ["HIST.VNM.BD", "HIST.VNM.SG"],
        )

    def test_match_returns_admin_aliases_and_components(self):
        matches = self.db.match(
            "Kẹt xe trên đường Cách Mạng Tháng Tám, khu vực Bình Dương",
            10,
        )
        labels = [match.entry.name for match in matches]
        self.assertIn("Cách Mạng Tháng Tám", labels)
        entry = next(
            match.entry for match in matches
            if match.entry.name == "Cách Mạng Tháng Tám"
        )
        self.assertEqual(entry.component_count(), 2)
        self.assertTrue(entry.ambiguous)

    def test_admin_lookup_historical_and_current_aliases(self):
        historical = self.db.admin_lookup("Bình Dương")
        codes = {str(area["code"]) for area in historical}
        self.assertIn("HIST.VNM.BD", codes)
        current = self.db.admin_lookup("phường Bến Thành")
        self.assertEqual(
            [str(area["code"]) for area in current],
            ["VNM.032.001"],
        )
        ward_names = self.db.ward_names()
        self.assertIn("ben thanh", ward_names)

    def test_intersection_rows_include_other_road_names(self):
        rows = self.db.intersection_rows(
            ("truong chinh",),
            ("tay thanh",),
        )
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(float(rows[0]["lat"]), 10.2)
        self.assertAlmostEqual(float(rows[0]["lng"]), 106.2)
        rows = self.db.intersection_rows(("truong chinh",), ("an suong",))
        self.assertEqual(len(rows), 1)
        named = self.db.intersection_rows(
            ("truong chinh",),
            None,
            (10.2, 106.25),
            100.0,
        )
        self.assertEqual(str(named[0]["name"]), "Ngã tư Hàng Xanh")

    def test_entity_ids_alias_statistics_and_topology_are_stable(self):
        entry = self.db.lookup_normalized("Trường Chinh")
        self.assertIsNotNone(entry)
        self.assertTrue(entry.entity_ids)
        self.assertTrue(entry.entity_ids[0].startswith("road:"))
        self.assertNotIn(str(entry.entity_ids[0]).split(":")[-1], {"1"})
        self.assertTrue(entry.component_ids[0].startswith(entry.entity_ids[0]))
        self.assertEqual(entry.component_ids[0], f"{entry.entity_ids[0]}:c0")
        rebuilt = GazetteerDB(self.path)
        try:
            again = rebuilt.lookup_normalized("Trường Chinh")
            self.assertEqual(again.entity_ids, entry.entity_ids)
            self.assertEqual(again.component_ids, entry.component_ids)
        finally:
            rebuilt.close()
        rows = self.db._fetchall(
            """
            SELECT normalized_alias, collision_count, document_frequency,
                   idf_weight
            FROM aliases
            WHERE normalized_alias = 'cach mang thang tam'
            """
        )
        self.assertTrue(rows)
        self.assertEqual(int(rows[0]["collision_count"]), 1)
        self.assertEqual(int(rows[0]["document_frequency"]), 2)
        self.assertGreater(float(rows[0]["idf_weight"]), 0.0)
        links = self.db.topology_links(entry.entity_ids[0])
        self.assertTrue(links)
        self.assertTrue(all(row["osm_node_id"] is not None for row in links))
        restored = self.db.entry_for_entity_id(entry.entity_ids[0])
        self.assertIsNotNone(restored)
        self.assertEqual(restored.name, "Trường Chinh")

    def test_component_rows_store_entity_and_traffic_metadata(self):
        entry = self.db.lookup_normalized("Cách Mạng Tháng Tám")
        row = self.db._fetchone(
            """
            SELECT r.entity_id, rc.component_id, rc.traffic_relevant, rc.highway_class
            FROM road_components rc
            JOIN roads r ON r.id = rc.road_id
            WHERE r.normalized_name = 'cach mang thang tam'
              AND rc.component_id = ?
            """,
            (entry.component_ids[0],),
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["entity_id"], entry.entity_ids[0])
        self.assertEqual(int(row["traffic_relevant"]), 1)
        self.assertEqual(row["highway_class"], "residential")

    def test_traffic_ineligible_road_is_not_resolved(self):
        self.assertIsNone(self.db.lookup_normalized("Cầu Đi Bộ"))
        self.assertEqual(
            self.db.match("Cầu Đi Bộ tại khu vực Bến Thành", 10),
            [],
        )

    def test_lookup_does_not_merge_ambiguous_short_alias_into_wrong_road(self):
        entry = self.db.lookup_normalized("Tây Thạnh")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.name, "Tây Thạnh")
        self.assertEqual(entry.component_count(), 1)


    def test_fuzzy_and_numeric_match_are_labeled_with_provenance(self):
        matches = self.db.match("truong chihn", 5)
        self.assertTrue(matches)
        self.assertEqual(matches[0].entry.name, "Trường Chinh")
        self.assertEqual(matches[0].match_method, "fuzzy")
        self.assertGreaterEqual(matches[0].match_score, 78.0)
        self.assertGreaterEqual(matches[0].match_margin, 0.0)
        numeric = self.db.match("duong 1", 5)
        self.assertTrue(numeric)
        self.assertTrue(
            any(match.entry.name == "Đường Một" for match in numeric)
        )

    def test_nearest_road_components_finds_fixture_segment(self):
        rows = self.db.nearest_road_components(10.2, 106.25, limit=5)
        self.assertTrue(rows)
        self.assertTrue(
            any(row["name"] == "Trường Chinh" for row in rows)
        )
        self.assertIn("lines", rows[0])

    def test_hotwords_are_canonical_uppercase_without_punctuation(self):
        from tools.build_hotwords import build_hotwords
        words = build_hotwords(self.path, limit=50, min_length=6)
        self.assertTrue(words)
        self.assertIn("TRƯỜNG CHINH", words)
        for word in words:
            self.assertEqual(word, word.upper())
            self.assertNotIn("(", word)
            self.assertNotIn(")", word)

    def test_component_attribute_columns_exist(self):
        columns = {
            str(row["name"])
            for row in self.db._fetchall(
                "PRAGMA table_info(road_components)"
            )
        }
        self.assertTrue({"bridge", "tunnel", "layer", "oneway"} <= columns)
        anchor_columns = {
            str(row["name"])
            for row in self.db._fetchall("PRAGMA table_info(anchors)")
        }
        self.assertIn("poi_class", anchor_columns)
        intersection_columns = {
            str(row["name"])
            for row in self.db._fetchall("PRAGMA table_info(intersections)")
        }
        self.assertIn("derived", intersection_columns)


if __name__ == "__main__":
    unittest.main()
