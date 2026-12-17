import unittest

from app.extract import Extractor, usable_matches
from app.geocode import GazetteerEntry, GazetteerMatch, normalise
from app.config import load_settings


class CanonicalMatchTests(unittest.TestCase):
    def test_prefers_canonical_name_when_alias_collides(self):
        proper = GazetteerEntry(
            name="Nguyễn Hữu Thọ",
            aliases=("nguyen huu tho",),
            lat=10.6948815,
            lng=106.7179865,
            kind="road",
        )
        alley = GazetteerEntry(
            name="Hẻm 563 Nguyễn An Ninh",
            aliases=("nguyen huu tho",),
            lat=10.3654535,
            lng=107.0931336,
            kind="road",
        )
        selected = usable_matches([
            GazetteerMatch(alley, "nguyen huu tho", 14.0),
            GazetteerMatch(proper, "nguyen huu tho", 14.0),
        ])
        self.assertEqual(
            [match.entry.name for match in selected],
            ["Nguyễn Hữu Thọ"],
        )

    def test_filters_directional_and_generic_service_matches(self):
        directional = GazetteerEntry(
            name="Đi Tây Ninh",
            aliases=("di tay ninh",),
            lat=10.7165,
            lng=106.599,
            kind="bridge",
        )
        generic = GazetteerEntry(
            name="Đường Quản Lý",
            aliases=("duong quan ly", "quan ly"),
            lat=10.87023,
            lng=106.777917,
            kind="road",
        )
        normal = GazetteerEntry(
            name="Cầu Phú Cường",
            aliases=("cau phu cuong",),
            lat=10.9806,
            lng=106.6434,
            kind="bridge",
        )
        selected = usable_matches([
            GazetteerMatch(directional, "di tay ninh", 11.0),
            GazetteerMatch(generic, "quan ly", 8.0),
            GazetteerMatch(normal, "cau phu cuong", 13.0),
        ])
        self.assertEqual(
            [match.entry.name for match in selected],
            ["Cầu Phú Cường"],
        )


class FakeGazetteer:
    def __init__(self):
        self.entry = GazetteerEntry(
            name="Cầu Sài Gòn",
            aliases=("cau sai gon",),
            lat=10.7997,
            lng=106.7218,
            kind="bridge",
        )

    def match(self, text: str, limit: int = 8):
        if "cau sai gon" in text.lower():
            return [GazetteerMatch(self.entry, "cau sai gon", 11.0)]
        return []


class RouteGazetteer:
    def __init__(self):
        self.entries = [
            GazetteerEntry(
                name="Đường Nguyễn Hữu Cảnh",
                aliases=("duong nguyen huu canh",),
                lat=10.7847648,
                lng=106.7081311,
                kind="road",
            ),
            GazetteerEntry(
                name="Đường Nguyễn Hữu Thọ",
                aliases=("duong nguyen huu tho",),
                lat=10.6948815,
                lng=106.7179865,
                kind="road",
            ),
        ]

    def match(self, text: str, limit: int = 8):
        normalised = normalise(text)
        return [
            GazetteerMatch(entry, entry.aliases[0], 20.0)
            for entry in self.entries
            if entry.aliases[0] in normalised
        ]


class LongStreetGazetteer:
    def __init__(self):
        self.entries = [
            GazetteerEntry(
                name="Trường Chinh",
                aliases=("truong chinh",),
                lat=10.8202,
                lng=106.6321,
                kind="road",
                points=(
                    (10.7935, 106.6523),
                    (10.8129, 106.6328),
                    (10.8234, 106.6299),
                    (10.8422, 106.6158),
                ),
            ),
            GazetteerEntry(
                name="Đường Trường Chinh",
                aliases=("duong truong chinh", "truong chinh"),
                lat=10.7765,
                lng=106.9474,
                kind="road",
                points=((10.7765, 106.9474), (10.6659, 106.9684)),
            ),
            GazetteerEntry(
                name="Đường Tây Thạnh",
                aliases=("duong tay thanh", "tay thanh"),
                lat=10.8151,
                lng=106.6248,
                kind="road",
            ),
            GazetteerEntry(
                name="Ngã tư An Sương",
                aliases=("nga tu an suong", "an suong"),
                lat=10.8427,
                lng=106.6153,
                kind="road",
            ),
        ]

    def match(self, text: str, limit: int = 8):
        normalised = normalise(text)
        matches = []
        for entry in self.entries:
            for alias in entry.aliases:
                if f" {alias} " in f" {normalised} ":
                    matches.append(GazetteerMatch(entry, alias, 20.0))
                    break
        return matches[:limit]


class SpecificRoadGazetteer:
    def __init__(self):
        self.entries = [
            GazetteerEntry(
                name="Cách Mạng Tháng Tám",
                aliases=("cach mang thang tam",),
                lat=10.7825,
                lng=106.6728,
                kind="road",
            ),
            GazetteerEntry(
                name="Cách Mạng",
                aliases=("cach mang",),
                lat=10.7894,
                lng=106.6353,
                kind="road",
            ),
        ]

    def match(self, text: str, limit: int = 8):
        normalised = normalise(text)
        return [
            GazetteerMatch(entry, entry.aliases[0], 20.0)
            for entry in self.entries
            if f" {entry.aliases[0]} " in f" {normalised} "
        ][:limit]


class AmbiguousGazetteer:
    def __init__(self):
        self.entries = [
            GazetteerEntry(
                name="Hoàng Văn Thụ",
                aliases=("hoang van thu",),
                lat=10.7990,
                lng=106.6730,
                kind="road",
                points=(
                    (10.7990, 106.6730),
                    (10.3600, 107.0850),
                ),
                components=(
                    ((10.7990, 106.6730),),
                    ((10.3600, 107.0850),),
                ),
                ambiguous=True,
            ),
            GazetteerEntry(
                name="Đường số 1",
                aliases=("duong so 1",),
                lat=10.7995,
                lng=106.6735,
                kind="road",
                points=(
                    (10.7995, 106.6735),
                    (10.3600, 107.0850),
                ),
                components=(
                    ((10.7995, 106.6735),),
                    ((10.3600, 107.0850),),
                ),
                ambiguous=True,
                generic=True,
            ),
            GazetteerEntry(
                name="Cầu Sài Gòn",
                aliases=("cau sai gon",),
                lat=10.7995,
                lng=106.6740,
                kind="bridge",
            ),
            GazetteerEntry(
                name="Phường Bến Thành",
                aliases=("phuong ben thanh", "ben thanh"),
                lat=10.7991,
                lng=106.6741,
                kind="ward",
            ),
        ]

    def match(self, text: str, limit: int = 8):
        normalised = normalise(text)
        matches = []
        for entry in self.entries:
            for alias in entry.aliases:
                if f" {alias} " in f" {normalised} ":
                    matches.append(GazetteerMatch(entry, alias, 20.0))
                    break
        return matches[:limit]


class ExtractorTests(unittest.TestCase):
    def setUp(self):
        self.extractor = Extractor(load_settings(), FakeGazetteer())

    def types(self, text: str) -> list[str]:
        result = self.extractor.extract(text)
        return [incident["type"] for incident in result["incidents"]]

    def test_flood(self):
        self.assertEqual(
            self.types("Ngập nặng ở Cầu Sài Gòn."),
            ["FLOOD"],
        )

    def test_trieu_cuong(self):
        self.assertEqual(
            self.types("Triều cường khiến đường ngập lút bánh ở Cầu Sài Gòn."),
            ["FLOOD"],
        )

    def test_accident(self):
        self.assertEqual(
            self.types("Bốn ô tô va chạm liên hoàn gần Cầu Sài Gòn."),
            ["ACCIDENT"],
        )

    def test_va_quat(self):
        self.assertEqual(
            self.types("Xe máy va quẹt ở Cầu Sài Gòn."),
            ["ACCIDENT"],
        )

    def test_obstruction(self):
        self.assertEqual(
            self.types("Cây đổ chắn đường ở Cầu Sài Gòn."),
            ["OBSTRUCTION"],
        )

    def test_flood_suppresses_vehicle_breakdown(self):
        self.assertEqual(
            self.types("Ngập sâu, nhiều xe chết máy ở Cầu Sài Gòn."),
            ["FLOOD"],
        )

    def test_accident_suppresses_vehicle_issue(self):
        self.assertEqual(
            self.types("Tai nạn xe tải gặp sự cố ở Cầu Sài Gòn."),
            ["ACCIDENT"],
        )

    def test_accident_and_obstruction_can_coexist(self):
        self.assertEqual(
            set(self.types("Tai nạn và cây đổ chắn đường ở Cầu Sài Gòn.")),
            {"ACCIDENT", "OBSTRUCTION"},
        )

    def test_sections_extract_multiple_events(self):
        result = self.extractor.extract(
            "Mở đầu bản tin: va chạm liên hoàn ở Cầu Sài Gòn. "
            "Chuyển sang tình hình ngập sâu ở Cầu Sài Gòn. "
            "Cuối cùng là rào chắn một phần mặt đường ở Cầu Sài Gòn.",
        )
        self.assertEqual(
            set(incident["type"] for incident in result["incidents"]),
            {"ACCIDENT", "FLOOD", "OBSTRUCTION"},
        )

    def test_construction_rào_chắn_is_obstruction(self):
        self.assertEqual(
            self.types("Rào chắn một phần mặt đường ở Cầu Sài Gòn."),
            ["OBSTRUCTION"],
        )

    def test_advisory_route_is_not_hazard_location(self):
        extractor = Extractor(load_settings(), RouteGazetteer())
        result = extractor.extract(
            "Chuyển sang tình hình ngập sâu trên đường Nguyễn Hữu Cảnh. "
            "Quý vị có thể chuyển hướng sang đường Nguyễn Hữu Thọ.",
        )
        self.assertEqual(
            result["incidents"][0]["location_text"],
            "Đường Nguyễn Hữu Cảnh",
        )

    def test_accident_vehicle_block_is_not_obstruction(self):
        self.assertEqual(
            self.types(
                "Va chạm giữa hai xe tải, các phương tiện nằm chắn ngang "
                "hai làn ở Cầu Sài Gòn.",
            ),
            ["ACCIDENT"],
        )

    def test_greeting_advisory_does_not_hide_hazard(self):
        self.assertEqual(
            self.types(
                "Xin kính chào quý thính giả. Va chạm liên hoàn ở Cầu Sài Gòn. "
                "Quý thính giả nên chủ động né tuyến đường này.",
            ),
            ["ACCIDENT"],
        )

    def test_long_street_uses_anchor_segment(self):
        extractor = Extractor(load_settings(), LongStreetGazetteer())
        incident = extractor.extract(
            "Trên tuyến đường Trường Chinh, đoạn qua nút giao Tây Thạnh "
            "hướng về ngã tư An Sương đã xảy ra va chạm.",
        )["incidents"][0]
        self.assertEqual(incident["location_text"], "Trường Chinh")
        self.assertEqual(incident["kind"], "road")
        self.assertGreater(incident["lat"], 10.80)
        self.assertLess(incident["lat"], 10.845)
        self.assertGreater(incident["lng"], 106.61)
        self.assertLess(incident["lng"], 106.64)

    def test_longer_road_name_wins_over_prefix(self):
        extractor = Extractor(load_settings(), SpecificRoadGazetteer())
        incident = extractor.extract(
            "Trên tuyến đường Cách Mạng Tháng Tám đang có rào chắn.",
        )["incidents"][0]
        self.assertEqual(
            incident["location_text"],
            "Cách Mạng Tháng Tám",
        )

    def test_ambiguous_road_without_anchor_has_no_coordinate(self):
        extractor = Extractor(load_settings(), AmbiguousGazetteer())
        incident = extractor.extract(
            "Ngập nặng ở Hoàng Văn Thụ.",
        )["incidents"][0]
        self.assertIsNone(incident["lat"])
        self.assertIsNone(incident["lng"])

    def test_ambiguous_road_uses_strong_anchor_component(self):
        extractor = Extractor(load_settings(), AmbiguousGazetteer())
        incident = extractor.extract(
            "Ngập nặng trên đường Hoàng Văn Thụ, đoạn gần Cầu Sài Gòn.",
        )["incidents"][0]
        self.assertIsNotNone(incident["lat"])
        self.assertGreater(incident["lat"], 10.79)
        self.assertLess(incident["lat"], 10.82)
        self.assertLess(incident["lng"], 106.69)

    def test_ambiguous_road_rejects_ward_only_anchor(self):
        extractor = Extractor(load_settings(), AmbiguousGazetteer())
        incident = extractor.extract(
            "Ngập nặng trên đường Hoàng Văn Thụ, khu vực Phường Bến Thành.",
        )["incidents"][0]
        self.assertIsNone(incident["lat"])
        self.assertIsNone(incident["lng"])

    def test_generic_road_without_anchor_has_no_coordinate(self):
        extractor = Extractor(load_settings(), AmbiguousGazetteer())
        incident = extractor.extract(
            "Ngập nặng ở Đường số 1.",
        )["incidents"][0]
        self.assertIsNone(incident["lat"])
        self.assertIsNone(incident["lng"])

    def test_generic_road_uses_strong_anchor_component(self):
        extractor = Extractor(load_settings(), AmbiguousGazetteer())
        incident = extractor.extract(
            "Ngập nặng trên Đường số 1, đoạn gần Cầu Sài Gòn.",
        )["incidents"][0]
        self.assertIsNotNone(incident["lat"])
        self.assertGreater(incident["lat"], 10.79)
        self.assertLess(incident["lng"], 106.69)

    def test_congestion_only(self):
        result = self.extractor.extract(
            "Dồn ứ cục bộ trên đường Cộng Hòa.",
        )
        self.assertEqual(result["incidents"], [])
        self.assertTrue(result["congestion"])

    def test_accident_with_congestion(self):
        result = self.extractor.extract(
            "Tai nạn gây ùn tắc ở Cầu Sài Gòn.",
        )
        self.assertEqual(
            [incident["type"] for incident in result["incidents"]],
            ["ACCIDENT"],
        )
        self.assertTrue(result["congestion"])

    def test_tu_vong_xoay_is_not_accident(self):
        result = self.extractor.extract("Đoạn từ vòng xoay Lăng Cha Cả.")
        self.assertEqual(result["incidents"], [])

    def test_don_u_is_congestion_not_accident(self):
        result = self.extractor.extract("Dồn ứ cục bộ ở cửa ngõ tây bắc.")
        self.assertEqual(result["incidents"], [])
        self.assertTrue(result["congestion"])

    def test_ngap_ngung_is_not_flood(self):
        result = self.extractor.extract("Anh ấy ngập ngừng rồi đi tiếp.")
        self.assertEqual(result["incidents"], [])
        self.assertFalse(result["congestion"])

    def test_clear_flood(self):
        result = self.extractor.extract(
            "Ngập đã rút nước ở Cầu Sài Gòn.",
        )
        self.assertEqual(result["incidents"][0]["type"], "FLOOD")
        self.assertTrue(result["incidents"][0]["cleared"])

    def test_mua_lon_alone_is_not_flood(self):
        result = self.extractor.extract("Mưa lớn kéo dài ở Cầu Sài Gòn.")
        self.assertEqual(result["incidents"], [])

    def test_tai_nan_lao_dong_is_not_traffic_accident(self):
        result = self.extractor.extract(
            "Chương trình hỗ trợ người bị tai nạn lao động ở Cầu Sài Gòn.",
        )
        self.assertEqual(result["incidents"], [])


if __name__ == "__main__":
    unittest.main()
