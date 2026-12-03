import json
import os
import tempfile
import unittest

from app.segments import Segments


class SegmentsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        path = os.path.join(self.directory.name, "segments.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "roads": {
                    "duong a": {"name": "Đường A", "segments": []},
                    "duong b": {"name": "Đường B", "segments": []},
                    "duong c": {"name": "Đường C", "segments": []},
                },
                "intersections": [
                    {
                        "id": "n1",
                        "lat": 10.0,
                        "lng": 106.0,
                        "name": None,
                        "roads": ["duong a", "duong b"],
                    },
                    {
                        "id": "n2",
                        "lat": 10.02,
                        "lng": 106.02,
                        "name": None,
                        "roads": ["duong a", "duong c"],
                    },
                ],
            }, handle)
        self.segments = Segments(path)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_intersection_between(self) -> None:
        point = self.segments.intersection_between(["duong a", "duong b"])
        self.assertEqual(point, (10.0, 106.0))
        self.assertIsNone(
            self.segments.intersection_between(["duong b", "duong c"])
        )

    def test_nearest_intersection(self) -> None:
        point = self.segments.nearest_intersection(
            ["duong a"], 10.001, 106.001, 300,
        )
        self.assertEqual(point, (10.0, 106.0))
        self.assertIsNone(
            self.segments.nearest_intersection(
                ["duong a"], 10.5, 106.5, 300,
            )
        )

    def test_resolves_a_stretch(self) -> None:
        point = self.segments.resolve("Đường A", [
            ("Đường B", 10.0, 106.0),
            ("Đường C", 10.02, 106.02),
        ])
        self.assertAlmostEqual(point[0], 10.01)
        self.assertAlmostEqual(point[1], 106.01)

    def test_resolves_a_single_crossing(self) -> None:
        point = self.segments.resolve("Đường A", [
            ("Đường B", 10.0, 106.0),
        ])
        self.assertEqual(point, (10.0, 106.0))

    def test_rejects_unknown_road(self) -> None:
        self.assertIsNone(
            self.segments.resolve("Đường X", [("Đường B", 10.0, 106.0)])
        )


if __name__ == "__main__":
    unittest.main()
