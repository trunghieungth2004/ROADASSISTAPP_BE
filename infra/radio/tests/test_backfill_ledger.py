import json
import os
import tempfile
import unittest

from app.geodb import GazetteerDB, connect, load_spatialite
from fixture_db import build_fixture_db
from tools.backfill_ledger import backfill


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
class BackfillLedgerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = self.directory.name
        self.db_path = os.path.join(self.root, "fixture.sqlite")
        build_fixture_db(self.db_path)
        self.runtime = os.path.join(self.root, "runtime")
        os.makedirs(os.path.join(self.runtime, "transcripts", "voh3"))
        self.ledger = os.path.join(self.runtime, "incidents.jsonl")
        quote = (
            "Trên tuyến đường Trường Chinh, đoạn từ giao lộ Tây Thạnh "
            "đến giao lộ An Sương đã xảy ra va chạm."
        )
        transcript_row = {
            "source": "voh3",
            "segment": "seg-1.mp3",
            "text": quote,
            "gemini": {
                "incidents": [{
                    "type": "ACCIDENT",
                    "roadText": "Trường Chinh",
                    "fromText": "Tây Thạnh",
                    "toText": "An Sương",
                    "evidenceQuote": quote,
                    "matchedLabel": "Sai",
                    "lat": 10.9,
                    "lng": 107.2,
                }],
            },
        }
        with open(
            os.path.join(
                self.runtime,
                "transcripts",
                "voh3",
                "2026-12-19.jsonl",
            ),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(json.dumps(transcript_row, ensure_ascii=False) + "\n")
        records = [
            {
                "seq": 1,
                "source": "voh3",
                "segment": "seg-1.mp3",
                "transcript": quote,
                "quote": quote,
                "type": "ACCIDENT",
                "matchedLabel": "Sai",
                "kind": "road",
                "lat": 10.9,
                "lng": 107.2,
                "confidence": 0.95,
            },
            {
                "seq": 2,
                "source": "voh3",
                "segment": "seg-2.mp3",
                "transcript": "Xe đông trên đường Không Tồn Tại.",
                "quote": "Xe đông trên đường Không Tồn Tại.",
                "type": "CONGESTION",
                "matchedLabel": "Không Tồn Tại",
                "kind": "road",
                "lat": 10.8,
                "lng": 106.7,
                "confidence": 0.95,
            },
        ]
        with open(self.ledger, "w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.db = GazetteerDB(self.db_path)
        self.addCleanup(self.db.close)

    def test_dry_run_reports_without_mutating_ledger(self):
        before = open(self.ledger, encoding="utf-8").read()
        report = backfill(self.db, self.runtime, apply=False)
        self.assertEqual(report["totals"].get("resolved"), 1)
        self.assertEqual(report["totals"].get("quarantined"), 1)
        self.assertEqual(open(self.ledger, encoding="utf-8").read(), before)
        self.assertNotIn("backup", report)

    def test_apply_updates_resolved_record_and_quarantines_wrong_one(self):
        report = backfill(self.db, self.runtime, apply=True)
        self.assertEqual(report["totals"].get("resolved"), 1)
        self.assertEqual(report["totals"].get("quarantined"), 1)
        self.assertTrue(os.path.exists(report["backup"]))
        rows = [
            json.loads(line)
            for line in open(self.ledger, encoding="utf-8")
            if line.strip()
        ]
        resolved = rows[0]
        self.assertEqual(resolved["matchedLabel"], "Trường Chinh")
        self.assertEqual(resolved["locationPrecision"], "segment")
        self.assertAlmostEqual(resolved["lat"], 10.2, places=3)
        self.assertAlmostEqual(resolved["lng"], 106.25, places=3)
        self.assertTrue(resolved["entityId"].startswith("road:"))
        self.assertTrue(resolved["componentId"].startswith(resolved["entityId"]))
        self.assertEqual(resolved["resolverVersion"], 2)
        quarantined = rows[1]
        self.assertTrue(
            quarantined["backfillQuarantineReason"].startswith(
                "resolver_rejected:"
            )
        )
        self.assertEqual(quarantined["matchedLabel"], "Không Tồn Tại")


    def test_location_overrides_are_authoritative_in_backfill(self):
        overrides_path = os.path.join(
            self.runtime,
            "location-overrides.json",
        )
        with open(overrides_path, "w", encoding="utf-8") as handle:
            json.dump({
                "1": {
                    "action": "reject",
                    "reason": "wrong road",
                },
                "2": {
                    "action": "relocate",
                    "lat": 10.2,
                    "lng": 106.25,
                    "label": "Trường Chinh",
                    "reason": "human target",
                },
            }, handle)
        rows = [
            json.loads(line)
            for line in open(self.ledger, encoding="utf-8")
            if line.strip()
        ]
        rows.append({
            "seq": 3,
            "source": "voh3",
            "segment": "seg-3.mp3",
            "transcript": "Kẹt xe trên đường Trường Chinh.",
            "quote": "Kẹt xe trên đường Trường Chinh.",
            "type": "CONGESTION",
            "matchedLabel": "Trường Chinh",
            "kind": "road",
            "lat": 10.201,
            "lng": 106.251,
            "confidence": 0.95,
        })
        with open(self.ledger, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        with open(overrides_path, encoding="utf-8") as handle:
            overrides = json.load(handle)
        overrides["3"] = {
            "action": "keep",
            "reason": "keep current",
        }
        with open(overrides_path, "w", encoding="utf-8") as handle:
            json.dump(overrides, handle)
        report = backfill(self.db, self.runtime, apply=True)
        self.assertEqual(report["totals"].get("override_reject"), 1)
        self.assertEqual(report["totals"].get("override_relocate"), 1)
        self.assertEqual(report["totals"].get("override_keep"), 1)
        updated = [
            json.loads(line)
            for line in open(self.ledger, encoding="utf-8")
            if line.strip()
        ]
        rejected = updated[0]
        self.assertEqual(rejected["overrideAction"], "reject")
        self.assertTrue(rejected["overrideReject"])
        self.assertEqual(rejected["backfill"]["status"], "override_reject")
        relocated = updated[1]
        self.assertEqual(relocated["overrideAction"], "relocate")
        self.assertEqual(relocated["lat"], 10.2)
        self.assertEqual(relocated["lng"], 106.25)
        self.assertEqual(relocated["backfill"]["status"], "resolved")
        self.assertEqual(relocated["backfill"]["method"], "override")
        self.assertEqual(relocated["matchedLabel"], "Trường Chinh")
        self.assertTrue(relocated["entityId"].startswith("road:"))
        kept = updated[2]
        self.assertEqual(kept["overrideAction"], "keep")
        self.assertEqual(kept["lat"], 10.201)
        self.assertEqual(kept["lng"], 106.251)
        self.assertEqual(kept["backfill"]["method"], "override")


if __name__ == "__main__":
    unittest.main()
