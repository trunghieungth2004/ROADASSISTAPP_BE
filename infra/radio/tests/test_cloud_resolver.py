import os
import tempfile
import unittest
from unittest.mock import patch

from app.geodb import connect, load_spatialite
from cloud.resolver.app import manifest_spatialite
from fixture_db import build_fixture_db


def spatialite_available():
    try:
        connection = connect(":memory:")
        load_spatialite(connection)
        connection.close()
        return True
    except Exception:
        return False


SPATIALITE_OK = spatialite_available()


@unittest.skipUnless(SPATIALITE_OK, "mod_spatialite is not available")
class CloudResolverApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from cloud.resolver.app import DatabaseManager, create_app

        cls.directory = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.directory.name, "fixture.sqlite")
        build_fixture_db(cls.path)
        cls.env = patch.dict(
            os.environ,
            {
                "RADIO_GAZETTEER_DB_PATH": cls.path,
                "RADIO_RESOLVER_SECRET": "test-secret",
                "RADIO_GAZETTEER_MANIFEST_URL": "",
            },
            clear=False,
        )
        cls.env.start()
        cls.manager = DatabaseManager()
        cls.app = create_app(cls.manager)
        cls.client = TestClient(cls.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        cls.env.stop()
        cls.directory.cleanup()

    def test_manifest_rejects_json_and_missing_spatialite(self):
        with self.assertRaises(RuntimeError):
            manifest_spatialite({
                "schemaVersion": 3,
                "format": "json",
                "artifactUrl": "https://example.test/hcmc_gazetteer.json",
                "artifactSha256": "a" * 64,
            })
        with self.assertRaises(RuntimeError):
            manifest_spatialite({
                "schemaVersion": 3,
                "format": "spatialite",
                "spatialite": {"filename": "hcmc_gazetteer.sqlite"},
            })

    def test_health_reports_database(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["database"]["format"], "spatialite")
        self.assertEqual(payload["database"]["counts"]["admin_areas"], 6)

    def test_resolve_requires_secret(self):
        response = self.client.post("/resolve", json={
            "transcript": "Kẹt xe trên đường Cộng Hòa.",
            "incident": {"roadText": "Cộng Hòa"},
        })
        self.assertEqual(response.status_code, 401)

    def test_resolve_returns_resolver_result(self):
        transcript = (
            "Trên tuyến đường Trường Chinh, đoạn từ giao lộ Tây Thạnh "
            "đến giao lộ An Sương đã xảy ra va chạm liên hoàn."
        )
        response = self.client.post(
            "/resolve",
            headers={"X-Radio-Resolver-Secret": "test-secret"},
            json={
                "transcript": transcript,
                "incident": {
                    "type": "ACCIDENT",
                    "roadText": "Trường Chinh",
                    "fromText": "Tây Thạnh",
                    "toText": "An Sương",
                    "evidenceQuote": transcript,
                },
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        result = payload["result"]
        self.assertTrue(result["accepted"])
        self.assertEqual(result["resolved"]["locationPrecision"], "segment")
        self.assertAlmostEqual(result["resolved"]["lng"], 106.25, places=4)

    def test_candidates_endpoint(self):
        response = self.client.post(
            "/candidates",
            headers={"X-Radio-Resolver-Secret": "test-secret"},
            json={"transcript": "Kẹt xe trên đường Cộng Hòa.", "limit": 5},
        )
        self.assertEqual(response.status_code, 200)
        names = [item["name"] for item in response.json()["candidates"]]
        self.assertIn("Cộng Hòa", names)


if __name__ == "__main__":
    unittest.main()
