import os
import sys
import unittest

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import audit_daily


class OutsideRegionCueTests(unittest.TestCase):
    def test_ledger_summary_detects_far_minority_entity_cluster(self) -> None:
        records = [
            {
                "seq": index + 1,
                "ts": "2026-12-19T00:00:00+00:00",
                "type": "CONGESTION",
                "matchedLabel": "Lý Thường Kiệt",
                "kind": "road",
                "locationPrecision": "segment",
                "candidateState": "confirmed",
                "entityId": "road:fixture",
                "componentId": "road:fixture:c0",
                "lat": 10.76 + index * 0.001,
                "lng": 106.66,
            }
            for index in range(3)
        ]
        records.append({
            "seq": 9,
            "ts": "2026-12-19T01:00:00+00:00",
            "type": "CONGESTION",
            "matchedLabel": "Lý Thường Kiệt",
            "kind": "road",
            "locationPrecision": "segment",
            "candidateState": "confirmed",
            "entityId": "road:fixture",
            "componentId": "road:fixture:c0",
            "lat": 10.6456,
            "lng": 107.2346,
        })
        records.append({
            "seq": 10,
            "ts": "2026-12-19T02:00:00+00:00",
            "type": "FLOOD",
            "matchedLabel": "Cầu Sài Gòn",
            "kind": "bridge",
            "locationPrecision": "segment",
            "candidateState": "quarantined",
            "quarantineReason": "missing_component_id",
            "lat": 10.7997,
            "lng": 106.7218,
        })
        ledger = audit_daily._ledger_summary(records, None)
        self.assertEqual(ledger["crossScopeOutlierCount"], 1)
        self.assertEqual(ledger["crossScopeOutliers"][0]["seq"], 9)
        self.assertGreater(
            ledger["crossScopeOutliers"][0]["distanceToMainMeters"],
            20000,
        )
        self.assertEqual(ledger["quarantinedCount"], 1)
        self.assertEqual(ledger["quarantined"][0]["reason"], "missing_component_id")

    def test_flags_hanoi_bridge_and_locality_quotes(self) -> None:
        cues = audit_daily.outside_region_cues(
            "Kẹt xe trên cầu Thăng Long hướng về sân bay Nội Bài.",
        )
        self.assertIn("cau thang long", cues)
        self.assertIn("san bay noi bai", cues)
        self.assertNotIn("cau thang", cues)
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

        cues = audit_daily.outside_region_cues(
            "Quốc lộ một qua ngã tư Bồn Nước, địa bàn thành phố Đồng Nai.",
        )
        self.assertTrue(any("dong nai" in cue for cue in cues), cues)
        self.assertTrue(
            audit_daily.outside_region_cues(
                "Tai nạn trên quốc lộ hai mươi, khu vực Thống Nhất Đồng Nai.",
            )
        )
        self.assertNotIn(
            "duong hai cham nam",
            audit_daily.outside_region_cues(
                "Đường hai chấm năm đoạn cầu Thượng Đình đang ùn tắc.",
            ),
        )

    def test_override_summary_flags_mismatches(self) -> None:
        records = [
            {
                "seq": 1,
                "candidateState": "rejected",
                "overrideAction": "reject",
                "overrideReject": True,
                "lat": 10.7,
                "lng": 106.7,
            },
            {
                "seq": 2,
                "candidateState": "confirmed",
                "overrideAction": "relocate",
                "lat": 10.2,
                "lng": 106.2,
            },
        ]
        report = audit_daily._override_summary(records, {
            "1": {"action": "reject"},
            "2": {
                "action": "relocate",
                "lat": 10.8,
                "lng": 106.8,
            },
            "3": {"action": "keep"},
        })
        self.assertEqual(report["total"], 3)
        self.assertEqual(report["aligned"]["reject"], 1)
        self.assertEqual(report["aligned"].get("relocate", 0), 0)
        self.assertEqual(report["failed"], 2)


    def test_keeps_hcmc_road_names_that_contain_ha_noi(self) -> None:
        for quote in (
            "Xe đông trên Xa lộ Hà Nội đoạn qua Thủ Đức.",
            "Xe đông trên đường Hà Nội đoạn qua Bình Chánh.",
            "Kẹt xe ở Bình Hạ Đông.",
        ):
            self.assertEqual(audit_daily.outside_region_cues(quote), [])


if __name__ == "__main__":
    unittest.main()
