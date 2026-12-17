import json
import os
import tempfile
import unittest

from scripts.validate_gazetteer import validation_report


class GazetteerValidationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.boundary = os.path.join(self.directory.name, "boundary.json")
        with open(self.boundary, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "source": "test",
                    "polygons": [[
                        [10.0, 106.0],
                        [10.0, 106.2],
                        [10.2, 106.2],
                        [10.2, 106.0],
                    ]],
                },
                handle,
            )
        self.artifact = os.path.join(self.directory.name, "gazetteer.json")

    def tearDown(self):
        self.directory.cleanup()

    def write(self, entries):
        with open(self.artifact, "w", encoding="utf-8") as handle:
            json.dump(entries, handle)

    def entry(self, name, lat, lng, **fields):
        value = {
            "name": name,
            "aliases": [name.lower()],
            "lat": lat,
            "lng": lng,
            "kind": "road",
            "points": [[lat, lng]],
            "components": [[[lat, lng]]],
        }
        value.update(fields)
        value.setdefault("componentCount", len(value.get("components") or []))
        value.setdefault("componentSpanMeters", 0.0)
        return value

    def test_accepts_inside_and_flagged_ambiguous(self):
        self.write([
            self.entry("Trong thành phố", 10.1, 106.1),
            self.entry(
                "Đường dài",
                10.1,
                106.1,
                points=[[10.1, 106.1], [10.18, 106.18]],
                components=[
                    [[10.1, 106.1]],
                    [[10.18, 106.18]],
                ],
                ambiguous=True,
            ),
            self.entry(
                "Đường số 1",
                10.1,
                106.1,
                components=[
                    [[10.1, 106.1]],
                    [[10.15, 106.15]],
                ],
                ambiguous=True,
                generic=True,
            ),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["counts"]["ambiguous"], 2)
        self.assertEqual(report["counts"]["generic"], 1)

    def test_rejects_unflagged_far_components(self):
        self.write([
            self.entry(
                "Đường tách rời",
                10.1,
                106.1,
                components=[
                    [[10.1, 106.1]],
                    [[10.18, 106.18]],
                ],
            ),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("without ambiguous flag" in error for error in report["errors"])
        )

    def test_rejects_outside_component(self):
        self.write([
            self.entry(
                "Đường ngoài",
                10.1,
                106.1,
                points=[[10.1, 106.1], [11.0, 107.0]],
                components=[
                    [[10.1, 106.1]],
                    [[11.0, 107.0]],
                ],
                ambiguous=True,
            ),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("outside HCMC" in error for error in report["errors"])
        )


    def test_requires_component_metadata_when_strict(self):
        entry = self.entry("Trong thành phố", 10.1, 106.1)
        entry.pop("componentCount")
        entry.pop("componentSpanMeters")
        self.write([entry])
        lenient = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertTrue(lenient["ok"], lenient["errors"])
        strict = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
            require_metadata=True,
        )
        self.assertFalse(strict["ok"])
        self.assertTrue(
            any("componentCount is missing" in error for error in strict["errors"])
        )

    def test_allows_manual_outside_entry(self):
        self.write([
            self.entry(
                "Dầu Giây",
                10.94,
                107.14,
                manual=True,
                inHcmc=False,
            ),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["counts"]["manualOutsideComponents"], 1)

    def test_rejects_directional_and_generic_service_labels(self):
        self.write([
            self.entry("Đi Tây Ninh", 10.1, 106.1, kind="bridge"),
            self.entry("Đường Quản Lý", 10.1, 106.1, kind="road"),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("directional or access" in e for e in report["errors"])
        )
        self.assertTrue(
            any("generic service-road" in e for e in report["errors"])
        )

    def test_allows_manual_directional_override(self):
        self.write([
            self.entry(
                "Đi Tây Ninh",
                10.1,
                106.1,
                kind="bridge",
                manual=True,
            ),
        ])
        report = validation_report(
            self.artifact,
            self.boundary,
            min_entries=0,
            max_ambiguous_ratio=1.0,
        )
        self.assertTrue(report["ok"], report["errors"])


if __name__ == "__main__":
    unittest.main()
