import unittest
from datetime import datetime, timezone

from app.main import _today_health


class FakeIncidents:
    def __init__(self, records: list[dict]):
        self.records = records

    def since(self, _after: int, view: str = "raw") -> dict:
        return {"incidents": self.records}


class TodayHealthTest(unittest.TestCase):
    def test_counts_location_precision(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        records = [
            {
                "ts": now,
                "type": "CONGESTION",
                "candidateState": "watch",
                "locationPrecision": "segment",
            },
            {
                "ts": now,
                "type": "ACCIDENT",
                "candidateState": "confirmed",
                "locationPrecision": "intersection",
            },
            {
                "ts": now,
                "type": "CONGESTION",
                "candidateState": "watch",
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertEqual(result["incidents"], 3)
        self.assertEqual(result["precision"], {
            "segment": 1,
            "intersection": 1,
            "none": 1,
        })

    def test_ignores_records_before_local_midnight(self) -> None:
        records = [
            {
                "ts": "2020-01-01T00:00:00+00:00",
                "type": "CONGESTION",
                "candidateState": "watch",
                "locationPrecision": "segment",
            },
        ]
        result = _today_health(FakeIncidents(records), "Asia/Ho_Chi_Minh")
        self.assertEqual(result["incidents"], 0)
        self.assertEqual(result["precision"], {})


if __name__ == "__main__":
    unittest.main()
