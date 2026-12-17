import unittest

from scripts.build_gazetteer import (
    GazetteerBuilder,
    aliases_for,
    classify,
    generic_name,
)


class BuildGazetteerTests(unittest.TestCase):
    def test_ramp_link_is_not_a_bridge_candidate(self):
        self.assertIsNone(classify({
            "highway": "trunk_link",
            "bridge": "yes",
            "name": "Đi Tây Ninh",
        }))
        self.assertEqual(
            classify({
                "highway": "trunk_link",
                "bridge": "yes",
                "name": "Cầu vượt Sóng Thần",
            }),
            "bridge",
        )
        self.assertIsNone(classify({
            "highway": "trunk_link",
            "bridge": "yes",
            "name": "Nhánh A1",
        }))

    def test_bridge_classification_uses_name_not_bridge_tag_alone(self):
        self.assertEqual(
            classify({
                "highway": "primary",
                "bridge": "yes",
                "name": "Cầu Phú Cường",
            }),
            "bridge",
        )
        self.assertEqual(
            classify({
                "highway": "primary",
                "bridge": "yes",
                "name": "Nguyễn Văn Linh",
            }),
            "road",
        )
        self.assertEqual(
            classify({
                "highway": "primary",
                "tunnel": "yes",
                "name": "Hầm Thủ Thiêm",
            }),
            "tunnel",
        )

    def test_slash_directional_names_do_not_create_destination_aliases(self):
        aliases = aliases_for(
            {"name": "Đi Nam Sài Gòn/Hiệp Phước/Tây Ninh"},
            "Đi Nam Sài Gòn/Hiệp Phước/Tây Ninh",
        )
        self.assertIn(
            "di nam sai gon hiep phuoc tay ninh",
            aliases,
        )
        self.assertNotIn("tay ninh", aliases)
        self.assertNotIn("hiep phuoc", aliases)

    def test_builder_skips_directional_ramps_and_generic_service_roads(self):
        builder = GazetteerBuilder((8.62, 106.32, 11.51, 107.58), {})
        builder.add_feature(
            {
                "highway": "trunk_link",
                "bridge": "yes",
                "name": "Đi Tây Ninh",
            },
            10.7165,
            106.599,
            "way",
            1,
        )
        builder.add_feature(
            {"highway": "primary", "name": "Đường Quản Lý"},
            10.87023,
            106.777917,
            "way",
            2,
        )
        builder.add_feature(
            {
                "highway": "primary",
                "bridge": "yes",
                "name": "Cầu Phú Cường",
            },
            10.9806,
            106.6434,
            "way",
            3,
        )
        builder.add_feature(
            {"highway": "secondary", "name": "Hương Lộ 2"},
            10.7,
            106.6,
            "way",
            4,
        )
        entries = builder.build()
        self.assertEqual(
            [entry["name"] for entry in entries],
            ["Cầu Phú Cường", "Hương Lộ 2"],
        )
        self.assertEqual(entries[0]["kind"], "bridge")
        self.assertTrue(generic_name("Đường Quản Lý"))
        self.assertTrue(generic_name("Đường Trung Tâm"))

    def test_builder_skips_directional_named_road(self):
        builder = GazetteerBuilder((8.62, 106.32, 11.51, 107.58), {})
        builder.add_feature(
            {"highway": "primary", "name": "Đi Võ Văn Kiệt"},
            10.749,
            106.661,
            "way",
            4,
        )
        self.assertEqual(builder.build(), [])


if __name__ == "__main__":
    unittest.main()
