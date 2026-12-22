import os
import tempfile
import unittest

from app.geodb import GazetteerDB, connect, load_spatialite
from app.resolver import parse_deterministic_clues, resolve_location
from fixture_db import build_fixture_db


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
class ResolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.directory.name, "fixture.sqlite")
        build_fixture_db(cls.path)
        cls.db = GazetteerDB(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.directory.cleanup()

    def resolve(self, transcript, row):
        return resolve_location(self.db, transcript, row)

    def test_range_projects_midpoint_between_intersections(self):
        transcript = (
            "Trên tuyến đường Trường Chinh, đoạn từ giao lộ Tây Thạnh "
            "đến giao lộ An Sương đã xảy ra va chạm liên hoàn."
        )
        result = self.resolve(transcript, {
            "type": "ACCIDENT",
            "roadText": "Trường Chinh",
            "fromText": "Tây Thạnh",
            "toText": "An Sương",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["locationPrecision"], "segment")
        self.assertAlmostEqual(resolved["lat"], 10.2, places=4)
        self.assertAlmostEqual(resolved["lng"], 106.25, places=4)
        self.assertEqual(
            resolved["anchors"],
            ["Tây Thạnh", "An Sương"],
        )
        self.assertTrue(resolved["grounded"])

    def test_single_named_intersection_snaps_exactly(self):
        transcript = (
            "Trường Chinh tại ngã tư Hàng Xanh đang ùn tắc."
        )
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Trường Chinh",
            "nearText": "ngã tư Hàng Xanh",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["locationPrecision"], "intersection")
        self.assertAlmostEqual(resolved["lat"], 10.2, places=4)
        self.assertAlmostEqual(resolved["lng"], 106.25, places=4)

    def test_near_anchor_projects_onto_road_and_locality_filters_region(self):
        transcript = (
            "Kẹt xe trên đường Cách Mạng Tháng Tám gần chợ Bến Thành, "
            "phường Bến Thành."
        )
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Cách Mạng Tháng Tám",
            "nearText": "chợ Bến Thành",
            "localityText": "phường Bến Thành",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["locationPrecision"], "near")
        self.assertAlmostEqual(resolved["lat"], 10.3, places=4)
        self.assertAlmostEqual(resolved["lng"], 106.15, places=4)
        self.assertIn("HIST.VNM.SG", resolved["adminAreaCodes"])
        self.assertNotIn("HIST.VNM.BD", resolved["adminAreaCodes"])

    def test_locality_rejects_component_outside_locality(self):
        transcript = (
            "Kẹt xe trên đường Cách Mạng Tháng Tám gần chợ Bến Thành, "
            "khu vực Bình Dương."
        )
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Cách Mạng Tháng Tám",
            "nearText": "chợ Bến Thành",
            "localityText": "Bình Dương",
            "evidenceQuote": transcript,
        })
        self.assertFalse(result["accepted"])
        self.assertIn("anchor_not_on_road", result["reasons"])
        self.assertEqual(
            [area["code"] for area in result["adminAreas"]],
            ["HIST.VNM.BD"],
        )

    def test_ambiguity_rejected_when_multiple_components_tie(self):
        transcript = "Xe đông trên đường Hai Nhánh."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Đường Hai Nhánh",
            "evidenceQuote": transcript,
        })
        self.assertFalse(result["accepted"])
        self.assertIn("ambiguous_components", result["reasons"])
        self.assertTrue(result["ambiguity"]["ambiguous"])

    def test_direction_ranks_short_component_without_using_destination_point(self):
        transcript = "Xe đông trên Cầu Phú Cường hướng đi Tây Ninh."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Cầu Phú Cường",
            "directionText": "Tây Ninh",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["locationPrecision"], "direction")
        self.assertTrue(resolved["directionUsed"])
        self.assertAlmostEqual(resolved["lat"], 10.8005, places=4)
        self.assertAlmostEqual(resolved["lng"], 106.4005, places=4)
        self.assertLess(resolved["lat"], 11.0)
        self.assertLess(resolved["lng"], 107.0)

    def test_direction_only_does_not_localize_long_unanchored_road(self):
        transcript = "Kẹt xe kéo dài trên đường Cộng Hòa hướng đi Tây Ninh."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Cộng Hòa",
            "directionText": "Tây Ninh",
            "evidenceQuote": transcript,
        })
        self.assertFalse(result["accepted"])
        self.assertEqual(
            result["ambiguity"]["reason"],
            "unanchored_long_road",
        )

    def test_ungrounded_model_clue_is_ignored(self):
        transcript = "Kẹt xe trên đường Trường Chinh."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Trường Chinh",
            "nearText": "chợ Bến Thành",
            "evidenceQuote": transcript,
        })
        self.assertEqual(result["clues"]["near_text"], "")
        self.assertEqual(
            result["clues"]["near_text_source"],
            "ungrounded_model",
        )
        self.assertFalse(result["accepted"])

    def test_quote_not_in_transcript_is_rejected(self):
        result = self.resolve("Kẹt xe trên đường Cộng Hòa.", {
            "roadText": "Cộng Hòa",
            "evidenceQuote": "Đoạn này không có trong bản tin.",
        })
        self.assertFalse(result["accepted"])
        self.assertIn("quote_not_in_transcript", result["reasons"])

    def test_outside_region_quote_is_rejected(self):
        transcript = "Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài."
        result = self.resolve(transcript, {
            "roadText": "Thăng Long",
            "evidenceQuote": transcript,
        })
        self.assertFalse(result["accepted"])
        self.assertIn("outside_region", result["reasons"])

    def test_deterministic_cues_parse_range_near_and_direction(self):
        parsed = parse_deterministic_clues(
            "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình "
            "đang kẹt xe kéo dài."
        )
        self.assertIn("au co", parsed.get("from_text", ""))
        self.assertIn("hoa binh", parsed.get("to_text", ""))
        near = parse_deterministic_clues(
            "Xe đông gần chợ Bến Thành trên đường Lê Lợi."
        )
        self.assertIn("cho ben thanh", near.get("near_text", ""))
        direction = parse_deterministic_clues(
            "Kẹt xe trên đường Cộng Hòa hướng đi Tây Ninh."
        )
        self.assertEqual(direction.get("direction_text"), "tay ninh")

    def test_candidate_id_resolves_and_returns_stable_ids(self):
        entry = self.db.lookup_normalized("Cầu Phú Cường")
        self.assertIsNotNone(entry)
        transcript = "Xe đông trên Cầu Phú Cường."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "candidateId": entry.entity_ids[0],
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["entityId"], entry.entity_ids[0])
        self.assertTrue(resolved["componentId"].startswith(entry.entity_ids[0]))
        self.assertEqual(resolved["resolverVersion"], 2)
        self.assertEqual(resolved["labelSource"], "resolver")
        self.assertTrue(resolved["trafficRelevant"])
        self.assertEqual(result["clues"]["road_text_source"], "candidate_id")

    def test_ambiguous_alias_collision_abstains(self):
        import tempfile
        from app.geodb import connect, finalize_database, insert_road
        from fixture_db import insert_fixture_road, sample_admin_data
        from app.geodb import insert_admin_areas, create_schema

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ambiguous.sqlite")
            connection = connect(path, readonly=False)
            create_schema(connection)
            admin = sample_admin_data()
            code_to_id = insert_admin_areas(connection, admin)
            insert_fixture_road(
                connection,
                code_to_id,
                "Cầu Đông",
                "road",
                "HIST.VNM.SG",
                [{
                    "points": [(10.2, 106.2), (10.21, 106.21)],
                    "representative": (10.205, 106.205),
                    "primary_admin_code": "VNM.032.001",
                    "admin_codes": ["VNM.032", "VNM.032.001", "HIST.VNM.SG"],
                    "length_m": 100.0,
                }],
                aliases=["Cầu Đông", "cầu đông một"],
            )
            insert_fixture_road(
                connection,
                code_to_id,
                "Hẻm Đông",
                "road",
                "HIST.VNM.SG",
                [{
                    "points": [(10.22, 106.22), (10.23, 106.23)],
                    "representative": (10.225, 106.225),
                    "primary_admin_code": "VNM.032.001",
                    "admin_codes": ["VNM.032", "VNM.032.001", "HIST.VNM.SG"],
                    "length_m": 100.0,
                }],
                aliases=["Hẻm Đông", "cầu đông một"],
            )
            connection.commit()
            finalize_database(connection)
            connection.commit()
            connection.close()
            database = GazetteerDB(path)
            try:
                transcript = "Kẹt xe ở cầu đông một."
                result = resolve_location(database, transcript, {
                    "type": "CONGESTION",
                    "roadText": "cầu đông một",
                    "evidenceQuote": transcript,
                })
                self.assertFalse(result["accepted"])
                self.assertEqual(result["reasons"], ["ambiguous_alias"])
            finally:
                database.close()

    def test_fuzzy_road_name_is_grounded_and_reports_provenance(self):
        transcript = "Kẹt xe trên đường Trường Chinh, đoạn gần Tây Thạnh."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Trường Chihn",
            "nearText": "Tây Thạnh",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        resolved = result["resolved"]
        self.assertEqual(resolved["label"], "Trường Chinh")
        self.assertEqual(resolved["matchMethod"], "fuzzy")
        self.assertGreaterEqual(resolved["matchScore"], 78.0)
        self.assertIn("matchMargin", resolved)
        self.assertIn("collisionCount", resolved)
        self.assertEqual(result["clues"]["matchMethod"], "fuzzy")
        self.assertIn("clueDecisions", result["clues"])
        self.assertTrue(result["grounded"])

    def test_candidate_id_reports_exact_match_provenance(self):
        entry = self.db.lookup_normalized("Cầu Phú Cường")
        transcript = "Xe đông trên Cầu Phú Cường."
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "candidateId": entry.entity_ids[0],
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["resolved"]["matchMethod"], "candidate_id")
        self.assertEqual(result["clues"]["matchMethod"], "candidate_id")


    def test_model_missing_cues_fall_back_to_deterministic_parse(self):
        transcript = (
            "Trên Lũy Bán Bích từ giao lộ Âu Cơ đến giao lộ Hòa Bình "
            "đang kẹt xe kéo dài."
        )
        result = self.resolve(transcript, {
            "type": "CONGESTION",
            "roadText": "Cũng không có",
            "evidenceQuote": transcript,
        })
        self.assertTrue(result["clues"]["from_text"])
        self.assertTrue(result["clues"]["to_text"])
        self.assertEqual(
            result["clues"]["from_text_source"],
            "deterministic",
        )


class MultiScopeAnchorTests(unittest.TestCase):
    def test_multi_scope_anchor_uses_all_components_instead_of_one_duplicate_intersection(self):
        from app.geodb import GazetteerEntry
        from app.resolver import _resolve_anchor

        anchor = GazetteerEntry(
            name="Hàm Nghi",
            aliases=("ham nghi",),
            lat=10.77,
            lng=106.70,
            kind="road",
            points=((10.77, 106.70), (10.78, 106.70)),
            components=(
                ((10.77, 106.70), (10.78, 106.70)),
                ((10.85, 106.77), (10.85, 106.78)),
            ),
            component_ids=("road:a:c0", "road:a:c1"),
            component_scopes=(
                ("VNM.032.043",),
                ("VNM.032.022",),
            ),
        )
        target = GazetteerEntry(
            name="Lê Lợi",
            aliases=(),
            lat=10.77,
            lng=106.70,
            kind="road",
            points=((10.77, 106.70), (10.78, 106.70)),
            components=(
                ((10.77, 106.70), (10.78, 106.70)),
                ((10.85, 106.77), (10.86, 106.77)),
            ),
            component_ids=("road:t:c0", "road:t:c1"),
            component_scopes=(
                ("VNM.032.043",),
                ("VNM.032.022",),
            ),
        )
        class FakeDB:
            def lookup_normalized(self, key):
                return anchor if key == "ham nghi" else None
            def intersection_rows(self, left, right):
                return [{
                    "id": 99,
                    "lat": 10.8505,
                    "lng": 106.7701,
                    "primary_code": "VNM.032.022",
                    "historical_code": "HIST.VNM.SG",
                }]
        result = _resolve_anchor(
            FakeDB(),
            "Hàm Nghi",
            target,
            set(),
            prefer_road=False,
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.intersection)
        self.assertIsNone(result.intersection_id)
        self.assertGreater(len(result.points), 2)


if __name__ == "__main__":
    unittest.main()
