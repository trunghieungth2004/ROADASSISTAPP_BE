import json
import unittest
from pathlib import Path

from app.geodb import point_in_geometry, polygon_geometry_wkt
from app.geocode import load_hcmc_boundary, normalise


DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "hcmc_admin_areas.json"
BOUNDARY_PATH = Path(__file__).resolve().parents[1] / "data" / "hcmc_boundary.json"


class AdminAreaDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        cls.areas = cls.data["areas"]
        cls.boundary = load_hcmc_boundary(str(BOUNDARY_PATH))

    def test_current_merged_scope_and_wards_present(self):
        codes = {area["code"] for area in self.areas}
        self.assertIn("VNM.032", codes)
        current_wards = [
            area for area in self.areas
            if int(area["level"]) == 2 and area.get("current")
        ]
        self.assertEqual(len(current_wards), 168)
        historical = {
            area["code"] for area in self.areas if area.get("historical")
        }
        self.assertEqual(historical, {
            "HIST.VNM.SG",
            "HIST.VNM.BD",
            "HIST.VNM.BRVT",
        })
        self.assertIn("VNM.032.043", codes)

    def test_historical_areas_cover_old_provinces_and_con_dao(self):
        historical = {
            area["code"]: area
            for area in self.areas
            if area.get("historical")
        }
        samples = {
            "HIST.VNM.SG": (10.776, 106.700),
            "HIST.VNM.BD": (11.0, 106.65),
            "HIST.VNM.BRVT": (10.35, 107.08),
        }
        for code, (lat, lng) in samples.items():
            self.assertTrue(
                point_in_geometry(
                    lat,
                    lng,
                    historical[code]["geometry"],
                ),
                code,
            )
        self.assertTrue(
            point_in_geometry(
                8.68,
                106.60,
                historical["HIST.VNM.BRVT"]["geometry"],
            )
        )

    def test_merged_geometry_matches_boundary_and_wkt_builds(self):
        merged = next(
            area for area in self.areas if area["code"] == "VNM.032"
        )
        self.assertTrue(
            point_in_geometry(10.776, 106.700, merged["geometry"])
        )
        self.assertFalse(
            point_in_geometry(21.03, 105.83, merged["geometry"])
        )
        wkt = polygon_geometry_wkt(merged["geometry"])
        self.assertTrue(wkt.startswith("MULTIPOLYGON("))
        self.assertIn("106.7", wkt)

    def test_sources_and_aliases_present(self):
        self.assertGreaterEqual(len(self.data["sources"]), 2)
        merged = next(
            area for area in self.areas if area["code"] == "VNM.032"
        )
        aliases = {normalise(alias) for alias in merged["aliases"]}
        self.assertIn("tp hcm", aliases)
        self.assertIn("sai gon", aliases)
        bd = next(
            area for area in self.areas if area["code"] == "HIST.VNM.BD"
        )
        self.assertIn(
            "binh duong",
            {normalise(alias) for alias in bd["aliases"]},
        )


if __name__ == "__main__":
    unittest.main()
