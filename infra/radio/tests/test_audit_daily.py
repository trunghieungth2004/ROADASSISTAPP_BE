import os
import sys
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import audit_daily


class OutsideRegionCueTests(unittest.TestCase):
    def test_flags_hanoi_bridge_and_locality_quotes(self) -> None:
        self.assertEqual(
            audit_daily.outside_region_cues(
                "Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài.",
            ),
            ["cau thang long", "san bay noi bai", "noi bai"],
        )
        self.assertIn(
            "cau chuong duong",
            audit_daily.outside_region_cues(
                "Đường Nguyễn Văn Cừ hướng về cầu Chương Dương Hà Nội.",
            ),
        )
        self.assertIn(
            "ha noi",
            audit_daily.outside_region_cues(
                "Ùn tắc tại khu vực Hà Nội.",
            ),
        )

        self.assertIn(
            "ngoai tinh",
            audit_daily.outside_region_cues(
                "Quốc lộ một qua ngã tư Bồn Nước, địa bàn thành phố Đồng Nai.",
            ),
        )
        self.assertIn(
            "thong nhat dong nai",
            audit_daily.outside_region_cues(
                "Tai nạn trên quốc lộ hai mươi, khu vực Thống Nhất Đồng Nai.",
            ),
        )
        self.assertIn(
            "cau thuong dinh",
            audit_daily.outside_region_cues(
                "Đường hai chấm năm đoạn cầu Thượng Đình đang ùn tắc.",
            ),
        )
        self.assertIn(
            "duong hai cham nam",
            audit_daily.outside_region_cues(
                "Đường hai chấm năm đoạn cầu Thượng Đình đang ùn tắc.",
            ),
        )

    def test_keeps_hcmc_road_names_that_contain_ha_noi(self) -> None:
        for quote in (
            "Xe đông trên Xa lộ Hà Nội đoạn qua Thủ Đức.",
            "Xe đông trên đường Hà Nội đoạn qua Bình Chánh.",
            "Kẹt xe ở Bình Hạ Đông.",
        ):
            self.assertEqual(audit_daily.outside_region_cues(quote), [])


if __name__ == "__main__":
    unittest.main()
