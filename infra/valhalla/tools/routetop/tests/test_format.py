import unittest
from datetime import datetime

from routetop.app import overview_text, tiles_age


class FormatTests(unittest.TestCase):
    def test_tiles_age(self):
        value = datetime.now().timestamp() - 90
        self.assertEqual(tiles_age(value), "1m")

    def test_overview_contains_status_and_smoke(self):
        text = str(overview_text({
            "url": "https://valhalla.example",
            "status": {
                "statusCode": 200,
                "latencyMs": 12,
                "body": {
                    "version": "3.9.3",
                    "tileset_last_modified": datetime.now().timestamp(),
                },
            },
            "smoke": {
                "statusCode": 200,
                "latencyMs": 40,
                "body": {
                    "trip": {
                        "status": 0,
                        "summary": {"length": 1000, "time": 120},
                    },
                },
            },
        }))
        self.assertIn("https://valhalla.example", text)
        self.assertIn("3.9.3", text)
        self.assertIn("1000", text)


if __name__ == "__main__":
    unittest.main()
