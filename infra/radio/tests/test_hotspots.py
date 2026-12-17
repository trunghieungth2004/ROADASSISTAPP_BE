import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import hotspots


def stamp(hours_ago: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.isoformat()


class HotspotReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.root = self.directory.name
        os.makedirs(os.path.join(self.root, "runtime", "transcripts", "voh3"))

    def tearDown(self) -> None:
        self.directory.cleanup()

    def write_incidents(self, records: list[dict]) -> None:
        path = os.path.join(self.root, "runtime", "incidents.jsonl")
        with open(path, "w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def write_transcripts(self, rows: list[dict]) -> None:
        path = os.path.join(
            self.root,
            "runtime",
            "transcripts",
            "voh3",
            "2026-12-03.jsonl",
        )
        with open(path, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_groups_by_road_and_flags_blackspot(self) -> None:
        self.write_incidents([
            {
                "seq": 1,
                "ts": stamp(2),
                "type": "ACCIDENT",
                "matchedLabel": "Hẻm Phạm Văn Đồng",
                "candidateState": "confirmed",
                "lat": 10.8,
                "lng": 106.7,
            },
            {
                "seq": 2,
                "ts": stamp(3),
                "type": "ACCIDENT",
                "matchedLabel": "Hẻm Phạm Văn Đồng",
                "candidateState": "confirmed",
                "lat": 10.8,
                "lng": 106.7,
            },
            {
                "seq": 3,
                "ts": stamp(4),
                "type": "CONGESTION",
                "matchedLabel": "Cộng Hòa",
                "candidateState": "watch",
                "lat": 10.79,
                "lng": 106.66,
            },
            {
                "seq": 4,
                "ts": stamp(5),
                "type": "CONGESTION",
                "matchedLabel": "Cộng Hòa",
                "candidateState": "duplicate",
                "lat": 10.79,
                "lng": 106.66,
            },
            {
                "seq": 5,
                "ts": stamp(6),
                "type": "ACCIDENT",
                "matchedLabel": "Võ Thị Sáu",
                "candidateState": "watch",
                "lat": 10.79,
                "lng": 106.68,
            },
        ])
        self.write_transcripts([
            {
                "ts": stamp(2),
                "candidates": [
                    {"name": "Hẻm Phạm Văn Đồng", "kind": "road"},
                    {"name": "Cộng Hòa", "kind": "road"},
                ],
            },
        ])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        roads = {item["road"]: item for item in report["roads"]}
        self.assertEqual(roads["Hẻm Phạm Văn Đồng"]["incidents"], 2)
        self.assertEqual(roads["Hẻm Phạm Văn Đồng"]["accident"], 2)
        self.assertTrue(roads["Hẻm Phạm Văn Đồng"]["blackspot"])
        self.assertNotIn("Cộng Hòa", roads)
        self.assertNotIn("Võ Thị Sáu", roads)
        self.assertEqual(roads["Hẻm Phạm Văn Đồng"]["mentions"], 1)
        self.assertEqual(report["totals"]["incidents"], 2)

    def test_flags_a_bottleneck_with_a_peak_window(self) -> None:
        records = []
        for index in range(3):
            records.append({
                "seq": index + 1,
                "ts": stamp(index + 1),
                "type": "CONGESTION",
                "matchedLabel": "Đường Đỗ Mười",
                "candidateState": "confirmed",
                "lat": 10.8,
                "lng": 106.6,
            })
        self.write_incidents(records)
        self.write_transcripts([])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        road = report["roads"][0]
        self.assertEqual(road["road"], "Đường Đỗ Mười")
        self.assertEqual(road["congestion"], 3)
        self.assertTrue(road["bottleneck"])
        self.assertGreaterEqual(road["peakHour"], 0)

    def test_skips_out_of_scope_and_duplicate_states(self) -> None:
        self.write_incidents([
            {
                "seq": 1,
                "ts": stamp(1),
                "type": "CONGESTION",
                "matchedLabel": "Dầu Giây",
                "candidateState": "out_of_scope",
                "lat": 10.94,
                "lng": 107.14,
            },
            {
                "seq": 2,
                "ts": stamp(1),
                "type": "CONGESTION",
                "matchedLabel": "Cộng Hòa",
                "candidateState": "duplicate",
                "lat": 10.79,
                "lng": 106.66,
            },
        ])
        self.write_transcripts([])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        self.assertEqual(report["totals"]["incidents"], 0)


    def test_counts_same_batch_locations_as_one_event(self) -> None:
        self.write_incidents([
            {
                "seq": 1,
                "ts": stamp(2),
                "type": "CONGESTION",
                "matchedLabel": "Trường Chinh",
                "candidateState": "confirmed",
                "lat": 10.81359,
                "lng": 106.63312,
                "segment": "segment-1.mp3",
                "segmentId": "truong chinh:10.81359:106.63312",
            },
            {
                "seq": 2,
                "ts": stamp(2),
                "type": "CONGESTION",
                "matchedLabel": "Phạm Văn Bạch",
                "candidateState": "confirmed",
                "lat": 10.81359,
                "lng": 106.63312,
                "segment": "segment-1.mp3",
                "segmentId": "pham van bach:10.81359:106.63312",
            },
        ])
        self.write_transcripts([])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        self.assertEqual(report["totals"]["incidents"], 1)
        self.assertEqual(report["totals"]["reports"], 2)
        roads = {item["road"]: item for item in report["roads"]}
        self.assertIn("Trường Chinh", roads)
        self.assertEqual(roads["Trường Chinh"]["incidents"], 1)
        self.assertIn("Phạm Văn Bạch", roads["Trường Chinh"]["also"])

    def test_same_batch_event_does_not_inflate_blackspot(self) -> None:
        self.write_incidents([
            {
                "seq": 1,
                "ts": stamp(2),
                "type": "ACCIDENT",
                "matchedLabel": "Cầu Sài Gòn",
                "candidateState": "confirmed",
                "lat": 10.7997,
                "lng": 106.7218,
                "segment": "segment-1.mp3",
                "segmentId": "cau sai gon:10.7997:106.7218",
            },
            {
                "seq": 2,
                "ts": stamp(2),
                "type": "ACCIDENT",
                "matchedLabel": "Ngã tư Hàng Xanh",
                "candidateState": "confirmed",
                "lat": 10.7997,
                "lng": 106.7218,
                "segment": "segment-1.mp3",
                "segmentId": "hang xanh:10.7997:106.7218",
            },
        ])
        self.write_transcripts([])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        self.assertEqual(report["totals"]["incidents"], 1)
        self.assertFalse(report["roads"][0]["blackspot"])

    def test_excludes_watch_from_totals_and_flags(self) -> None:
        self.write_incidents([
            {
                "seq": 1,
                "ts": stamp(2),
                "type": "ACCIDENT",
                "matchedLabel": "Hẻm Phạm Văn Đồng",
                "candidateState": "confirmed",
                "lat": 10.8,
                "lng": 106.7,
            },
            {
                "seq": 2,
                "ts": stamp(3),
                "type": "ACCIDENT",
                "matchedLabel": "Hẻm Phạm Văn Đồng",
                "candidateState": "watch",
                "lat": 10.8,
                "lng": 106.7,
            },
        ])
        self.write_transcripts([])
        report = hotspots.build(
            os.path.join(self.root, "runtime"),
            days=7,
            timezone_name="Asia/Ho_Chi_Minh",
        )
        self.assertEqual(report["totals"]["incidents"], 1)
        road = report["roads"][0]
        self.assertEqual(road["incidents"], 1)
        self.assertEqual(road["accident"], 1)
        self.assertFalse(road["blackspot"])
        self.assertEqual(road["watch"], 0)


if __name__ == "__main__":
    unittest.main()
