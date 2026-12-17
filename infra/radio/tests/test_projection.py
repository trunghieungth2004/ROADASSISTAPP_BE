import copy
import json
import os
import tempfile
import unittest
from dataclasses import replace

from app.config import load_settings
from app.incidents import IncidentStore
from app.projection import IncidentProjection


class ProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = replace(
            load_settings(),
            data_dir=self.directory.name,
            transcript_dir=os.path.join(
                self.directory.name,
                "transcripts",
            ),
        )
        self.store = IncidentStore(self.settings)
        self.extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "FLOOD",
                "matchedLabel": "Cầu Sài Gòn",
                "kind": "bridge",
                "lat": 10.7997,
                "lng": 106.7218,
                "confidence": 0.95,
                "cleared": False,
                "quote": "Ngập nặng ở Cầu Sài Gòn",
                "segmentId": "cau sai gon:10.7997:106.7218",
            }],
        }

    def record(self, transcript: str = "Ngập nặng ở Cầu Sài Gòn"):
        return self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            transcript,
            copy.deepcopy(self.extraction),
        )

    def test_projection_matches_store_records(self):
        self.record()
        self.record()
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        raw = projection.records(0, view="raw")
        expected = self.store.since(0, view="raw")
        self.assertEqual(raw["seq"], expected["seq"])
        self.assertEqual(
            [item["seq"] for item in raw["incidents"]],
            [item["seq"] for item in expected["incidents"]],
        )
        self.assertEqual(raw["summary"], expected["summary"])
        grouped = projection.records(0, view="grouped")
        self.assertEqual(len(grouped["incidents"]), 1)

    def test_projection_groups_duplicates_into_one_event(self):
        self.record()
        self.record()
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        events = projection.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["members"], 2)
        self.assertEqual(events[0]["confirmed"], 1)
        self.assertEqual(events[0]["state"], "confirmed")

    def test_projection_groups_same_batch_locations_into_one_event(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"].append({
            "type": "FLOOD",
            "matchedLabel": "Ngã tư Hàng Xanh",
            "kind": "junction",
            "lat": 10.7997,
            "lng": 106.7218,
            "confidence": 0.94,
            "cleared": False,
            "quote": "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            "segmentId": "hang xanh:10.7997:106.7218",
        })
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            extraction,
        )
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        events = projection.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(
            set(events[0]["labels"]),
            {"Cầu Sài Gòn", "Ngã tư Hàng Xanh"},
        )
        self.assertEqual(events[0]["confirmed"], 2)

    def test_projection_keeps_far_same_batch_locations_separate(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"].append({
            "type": "FLOOD",
            "matchedLabel": "Ngã tư Hàng Xanh",
            "kind": "junction",
            "lat": 10.8014,
            "lng": 106.7116,
            "confidence": 0.94,
            "cleared": False,
            "quote": "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            "segmentId": "hang xanh:10.8014:106.7116",
        })
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            extraction,
        )
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        events = projection.events()
        self.assertEqual(len(events), 2)

    def test_projection_marks_also_labels(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"].append({
            "type": "FLOOD",
            "matchedLabel": "Ngã tư Hàng Xanh",
            "kind": "junction",
            "lat": 10.7997,
            "lng": 106.7218,
            "confidence": 0.94,
            "cleared": False,
            "quote": "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            "segmentId": "hang xanh:10.7997:106.7218",
        })
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn và Ngã tư Hàng Xanh",
            extraction,
        )
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        records = projection.records(0, view="grouped")["incidents"]
        self.assertEqual(len(records), 2)
        labels = {
            record["matchedLabel"]: record.get("alsoLabels") or []
            for record in records
        }
        self.assertIn("Ngã tư Hàng Xanh", labels["Cầu Sài Gòn"])
        self.assertIn("Cầu Sài Gòn", labels["Ngã tư Hàng Xanh"])

    def test_projection_is_idempotent(self):
        self.record()
        projection = IncidentProjection(self.directory.name)
        records = self.store.since(0, view="raw")["incidents"]
        projection.rebuild(records)
        first = projection.records(0, view="raw")
        projection.rebuild(records)
        second = projection.records(0, view="raw")
        first.pop("builtAt", None)
        second.pop("builtAt", None)
        self.assertEqual(first, second)

    def test_projection_writes_meta(self):
        self.record()
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(
            self.store.since(0, view="raw")["incidents"],
        )
        meta = projection.meta()
        self.assertEqual(meta["schema"], "3")
        self.assertEqual(meta["seq"], "1")

    def test_incremental_sync_matches_full_rebuild(self):
        self.record()
        records = self.store.since(0, view="raw")["incidents"]
        projection = IncidentProjection(self.directory.name)
        first = projection.sync(records)
        self.assertTrue(first["rebuilt"])
        self.record()
        updated = self.store.since(0, view="raw")["incidents"]
        second = projection.sync(updated)
        self.assertFalse(second["rebuilt"])
        self.assertGreater(second["changed"], 0)
        third = projection.sync(updated)
        self.assertEqual(third["changed"], 0)
        fresh = IncidentProjection(
            self.directory.name,
            os.path.join(self.directory.name, "fresh.db"),
        )
        fresh.rebuild(updated)
        raw = projection.records(0, view="raw")
        fresh_raw = fresh.records(0, view="raw")
        raw.pop("builtAt", None)
        fresh_raw.pop("builtAt", None)
        self.assertEqual(raw, fresh_raw)
        self.assertEqual(projection.events(), fresh.events())

    def test_incremental_sync_removes_trimmed_records(self):
        self.record()
        self.record()
        records = self.store.since(0, view="raw")["incidents"]
        projection = IncidentProjection(self.directory.name)
        projection.sync(records)
        projection.sync(records[1:])
        raw = projection.records(0, view="raw")
        self.assertEqual([item["seq"] for item in raw["incidents"]], [2])
        self.assertEqual(raw["summary"]["raw"], 1)

    def test_event_union_respects_diameter_cap(self):
        from app.projection import build_events

        records = []
        for index in range(8):
            records.append({
                "seq": index + 1,
                "ts": f"2026-12-15T00:0{index}:00+00:00",
                "source": "voh3",
                "type": "CONGESTION",
                "candidateState": "confirmed",
                "clusterId": f"incident-{index + 1}",
                "batchId": "same-batch",
                "matchedLabel": "Trường Chinh",
                "lat": 10.80 + index * 0.0027,
                "lng": 106.62,
                "confidence": 0.95,
            })
        events = build_events(records)
        self.assertGreater(len(events), 1)
        from app.geocode import haversine_meters
        for event in events:
            points = [
                (item["lat"], item["lng"])
                for item in event["locations"]
            ]
            for index, first in enumerate(points):
                for second in points[index + 1:]:
                    self.assertLessEqual(
                        haversine_meters(
                            first[0], first[1], second[0], second[1],
                        ),
                        1500.0,
                    )

    def test_on_change_rebuilds_projection(self):
        projection = IncidentProjection(self.directory.name)
        self.store.on_change = lambda store: projection.rebuild(
            store.since(0, view="raw")["incidents"],
        )
        self.record()
        stored = projection.records(0, view="raw")
        self.assertEqual(stored["seq"], 1)
        self.assertEqual(len(stored["incidents"]), 1)

    def test_fallback_confidence_records_provider_metadata(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["engine"] = "cloudflare"
        extraction["fallbackReason"] = "incomplete"
        extraction["incidents"][0].update({
            "confidence": 0.9,
            "providerConfidence": 0.95,
            "fallback": True,
        })
        records = self.store.record(
            "voh3",
            {"station": "VOH3"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            extraction,
        )
        self.assertEqual(records[0]["engine"], "cloudflare")
        self.assertEqual(records[0]["confidence"], 0.9)
        self.assertEqual(records[0]["providerConfidence"], 0.95)
        self.assertTrue(records[0]["fallback"])
        self.assertEqual(records[0]["fallbackReason"], "incomplete")
        self.assertEqual(records[0]["candidateState"], "confirmed")

    def test_later_confirmed_report_promotes_watch_cluster(self):
        watch = copy.deepcopy(self.extraction)
        watch["incidents"][0]["confidence"] = 0.85
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            watch,
        )
        confirmed = copy.deepcopy(self.extraction)
        confirmed["incidents"][0]["confidence"] = 0.95
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            confirmed,
        )
        records = self.store.since(0, view="raw")["incidents"]
        by_seq = {record["seq"]: record for record in records}
        self.assertEqual(by_seq[1]["candidateState"], "duplicate")
        self.assertEqual(by_seq[2]["candidateState"], "confirmed")
        self.assertEqual(by_seq[1]["duplicateOf"], 2)
        self.assertIsNone(by_seq[2]["duplicateOf"])
        projection = IncidentProjection(self.directory.name)
        projection.rebuild(records)
        events = projection.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["rootSeq"], 2)
        self.assertEqual(events[0]["state"], "confirmed")


class OverrideTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = replace(
            load_settings(),
            data_dir=self.directory.name,
            transcript_dir=os.path.join(
                self.directory.name,
                "transcripts",
            ),
        )

    def extraction(self):
        return {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "ACCIDENT",
                "matchedLabel": "Nguyễn Tất Thành",
                "kind": "road",
                "lat": 10.7579,
                "lng": 106.7162,
                "confidence": 0.95,
                "cleared": False,
                "quote": "va chạm trên nguyễn tất thành",
            }],
        }

    def test_relocate_override_changes_point(self):
        store = IncidentStore(
            self.settings,
            overrides={
                1: {
                    "action": "relocate",
                    "lat": 10.75,
                    "lng": 106.70,
                    "reason": "test",
                },
            },
        )
        records = store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "va chạm trên nguyễn tất thành",
            self.extraction(),
        )
        self.assertEqual(records[0]["lat"], 10.75)
        self.assertEqual(records[0]["lng"], 106.70)
        self.assertEqual(records[0]["locationPrecision"], "regeocoded")
        self.assertEqual(records[0]["overrideReason"], "test")

    def test_reject_override_marks_record_rejected(self):
        store = IncidentStore(
            self.settings,
            overrides={1: {"action": "reject", "reason": "wrong label"}},
        )
        records = store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "va chạm trên nguyễn tất thành",
            self.extraction(),
        )
        self.assertEqual(records[0]["candidateState"], "rejected")
        self.assertEqual(records[0]["candidateReason"], "wrong label")
        self.assertFalse(records[0]["publishable"])

    def test_override_applies_on_reload(self):
        store = IncidentStore(self.settings)
        store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "va chạm trên nguyễn tất thành",
            self.extraction(),
        )
        reloaded = IncidentStore(
            self.settings,
            overrides={
                1: {
                    "action": "relocate",
                    "lat": 10.76,
                    "lng": 106.69,
                    "reason": "reload",
                },
            },
        )
        records = reloaded.since(0, view="raw")["incidents"]
        self.assertEqual(records[0]["lat"], 10.76)
        self.assertEqual(records[0]["lng"], 106.69)

    def test_override_file_change_reloads_store(self):
        store = IncidentStore(self.settings)
        store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "va chạm trên nguyễn tất thành",
            self.extraction(),
        )
        path = os.path.join(
            self.directory.name,
            "location-overrides.json",
        )
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({
                "1": {
                    "action": "relocate",
                    "lat": 10.77,
                    "lng": 106.68,
                    "reason": "file change",
                },
            }, handle)
        self.assertTrue(store.reload_overrides_if_changed())
        records = store.since(0, view="raw")["incidents"]
        self.assertEqual(records[0]["lat"], 10.77)
        self.assertEqual(records[0]["lng"], 106.68)
        self.assertFalse(store.reload_overrides_if_changed())
