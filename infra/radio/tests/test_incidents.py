import copy
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.config import load_settings
from app.incidents import IncidentStore


class IncidentStoreTests(unittest.TestCase):
    def setUp(self):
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
                "lat": 10.7997,
                "lng": 106.7218,
                "confidence": 0.95,
                "cleared": False,
                "quote": "Ngập nặng ở Cầu Sài Gòn",
            }],
        }

    def test_records_and_filters_incidents(self):
        first = self.store.record(
            "vov91",
            {"station": "VOV91", "frequency": "FM 91.0"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            self.extraction,
        )
        second = self.store.record(
            "voh3",
            {"station": "VOH3", "frequency": "FM 95.6"},
            "two.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            self.extraction,
        )
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(self.store.latest_seq(), 2)
        filtered = self.store.since(0, "vov91")
        self.assertEqual(len(filtered["incidents"]), 1)
        self.assertEqual(filtered["incidents"][0]["type"], "FLOOD")

    def test_records_segment_timing(self):
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "segment-20261129-044921.mp3",
            "text",
            self.extraction,
            timing={
                "segmentStart": "2026-11-29T04:49:21+00:00",
                "segmentEnd": "2026-11-29T04:49:51+00:00",
                "processedAt": "2026-11-29T04:50:03+00:00",
                "durationSeconds": 30.0,
                "gapBeforeSeconds": 30.0,
            },
        )
        self.assertEqual(rows[0]["ts"], "2026-11-29T04:49:21+00:00")
        self.assertEqual(rows[0]["gapBeforeSeconds"], 30.0)

    def test_marks_candidate_below_confidence_threshold(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0]["confidence"] = 0.85
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )
        self.assertFalse(rows[0]["publishable"])
        self.assertEqual(rows[0]["confidenceBand"], "candidate")

    def test_marks_out_of_scope_candidate(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "matchedLabel": "Dầu Giây",
            "lat": 10.943,
            "lng": 107.14,
        })
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Xe đông trên cao tốc Dầu Giây",
            extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )
        self.assertTrue(rows[0]["outOfScope"])
        self.assertFalse(rows[0]["publishable"])

    def test_rejects_high_confidence_point_outside_city_boundary(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "matchedLabel": "Nguyễn Thị Định",
            "lat": 10.943,
            "lng": 107.14,
            "confidence": 0.99,
        })
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Va chạm trên Nguyễn Thị Định",
            extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )
        self.assertFalse(rows[0]["publishable"])
        self.assertNotEqual(rows[0]["candidateState"], "confirmed")

    def test_quote_text_does_not_trigger_out_of_scope(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "type": "ACCIDENT",
            "matchedLabel": "Đường Nguyễn Văn Linh",
            "lat": 10.6897,
            "lng": 106.5946,
            "quote": "chợ bình đường điền hướng đi giao lộ bình thuận",
        })
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Va chạm trên đường Nguyễn Văn Linh",
            extraction,
            timing={"segmentStart": "2026-12-02T00:35:00+00:00"},
        )
        self.assertFalse(rows[0]["outOfScope"])
        self.assertTrue(rows[0]["publishable"])

    def test_groups_duplicate_incident_and_keeps_raw_view(self):
        first = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            self.extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )[0]
        second = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            self.extraction,
            timing={"segmentStart": "2026-11-29T04:50:00+00:00"},
        )[0]
        self.assertEqual(second["duplicateOf"], first["seq"])
        grouped = self.store.since(0)
        raw = self.store.since(0, view="raw")
        self.assertEqual(len(grouped["incidents"]), 1)
        self.assertEqual(len(raw["incidents"]), 2)
        self.assertEqual(grouped["summary"]["confirmed"], 1)
        self.assertEqual(grouped["summary"]["duplicates"], 1)
        self.assertEqual(grouped["summary"]["raw"], 2)

    def test_groups_same_label_short_window_across_bad_coordinates(self):
        first_extraction = copy.deepcopy(self.extraction)
        first_extraction["incidents"][0].update({
            "matchedLabel": "Lê Quang Định",
            "lat": 10.8192,
            "lng": 106.6902,
        })
        second_extraction = copy.deepcopy(self.extraction)
        second_extraction["incidents"][0].update({
            "matchedLabel": "Lê Quang Định",
            "lat": 10.7491,
            "lng": 106.6594,
        })
        first = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Va chạm ở Lê Quang Định",
            first_extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )[0]
        second = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Va chạm ở Lê Quang Định",
            second_extraction,
            timing={"segmentStart": "2026-11-29T04:51:21+00:00"},
        )[0]
        self.assertIsNone(second["duplicateOf"])
        self.assertEqual(second["candidateState"], "confirmed")
        self.assertIsNotNone(first["seq"])

    def test_groups_same_label_close_coordinates(self):
        first_extraction = copy.deepcopy(self.extraction)
        first_extraction["incidents"][0].update({
            "matchedLabel": "Lê Quang Định",
            "lat": 10.8192,
            "lng": 106.6902,
        })
        second_extraction = copy.deepcopy(self.extraction)
        second_extraction["incidents"][0].update({
            "matchedLabel": "Lê Quang Định",
            "lat": 10.8195,
            "lng": 106.6904,
        })
        first = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Va chạm ở Lê Quang Định",
            first_extraction,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )[0]
        second = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Va chạm ở Lê Quang Định",
            second_extraction,
            timing={"segmentStart": "2026-11-29T04:51:21+00:00"},
        )[0]
        self.assertEqual(second["duplicateOf"], first["seq"])

    def _watch_extraction(self, confidence=0.85, quote="Xe đông chậm"):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "type": "CONGESTION",
            "matchedLabel": "Đỗ Mười",
            "lat": 10.87,
            "lng": 106.77,
            "confidence": confidence,
            "quote": quote,
        })
        return extraction

    def test_watch_repeats_become_mentions_and_high_priority(self):
        now = datetime.now(timezone.utc)
        first_time = (now - timedelta(minutes=10)).isoformat()
        second_time = (now - timedelta(minutes=5)).isoformat()
        first = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Xe đông chậm",
            self._watch_extraction(),
            timing={"segmentStart": first_time},
        )[0]
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Xe đông chậm",
            self._watch_extraction(),
            timing={"segmentStart": second_time},
        )
        raw = self.store.since(0, view="raw")
        grouped = self.store.since(0)
        root = next(
            row for row in raw["incidents"]
            if int(row["seq"]) == int(first["seq"])
        )
        self.assertEqual(root["watchMentionCount"], 2)
        self.assertEqual(root["watchPriority"], "high")
        self.assertEqual(len(grouped["incidents"]), 1)
        self.assertEqual(grouped["summary"]["watch"], 1)
        self.assertEqual(grouped["summary"]["watchHigh"], 1)
        self.assertEqual(grouped["summary"]["duplicates"], 1)

    def test_watch_expires_after_ttl(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "old.mp3",
            "Xe đông chậm",
            self._watch_extraction(),
            timing={"segmentStart": old},
        )
        raw = self.store.since(0, view="raw")
        grouped = self.store.since(0)
        self.assertEqual(raw["incidents"][0]["candidateState"], "stale")
        self.assertEqual(len(grouped["incidents"]), 0)
        self.assertEqual(grouped["summary"]["stale"], 1)
        self.assertEqual(grouped["summary"]["watch"], 0)

    def test_watch_strong_wording_is_high_priority(self):
        now = datetime.now(timezone.utc).isoformat()
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "strong.mp3",
            "Kẹt xe kéo dài",
            self._watch_extraction(confidence=0.8, quote="Kẹt xe kéo dài"),
            timing={"segmentStart": now},
        )
        raw = self.store.since(0, view="raw")
        self.assertEqual(raw["incidents"][0]["candidateState"], "watch")
        self.assertEqual(raw["incidents"][0]["watchPriority"], "high")

    def test_backfills_from_transcripts(self):
        directory = os.path.join(
            self.settings.transcript_dir,
            "vov91",
        )
        os.makedirs(directory, exist_ok=True)
        row = {
            "ts": "2026-11-29T00:00:00+00:00",
            "source": "vov91",
            "segment": "old.mp3",
            "text": "Ngập nặng ở Cầu Sài Gòn",
            "gemini": {
                "called": True,
                "decision": {"isTrafficIncident": True},
                "incidents": self.extraction["incidents"],
            },
            "gate": {"reason": "keyword_candidate"},
        }
        with open(
            os.path.join(directory, "2026-11-29.jsonl"),
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(json.dumps(row) + "\n")
        store = IncidentStore(self.settings)
        self.assertEqual(store.latest_seq(), 1)
        self.assertEqual(len(store.since(0)["incidents"]), 1)

    def test_persists_jsonl_and_reloads(self):
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "text",
            self.extraction,
        )
        path = os.path.join(self.directory.name, "incidents.jsonl")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as handle:
            row = json.loads(handle.readline())
        self.assertEqual(row["matchedLabel"], "Cầu Sài Gòn")
        reloaded = IncidentStore(self.settings)
        self.assertEqual(reloaded.latest_seq(), 1)
        self.assertEqual(len(reloaded.since(0)["incidents"]), 1)


    def test_structural_gate_quarantines_missing_identity(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "kind": "bridge",
            "locationPrecision": "segment",
            "entityId": "road:fixture",
            "trafficRelevant": True,
            "resolverVersion": 2,
        })
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            extraction,
        )
        self.assertEqual(rows[0]["candidateState"], "quarantined")
        self.assertEqual(
            rows[0]["quarantineReason"],
            "missing_component_id",
        )
        self.assertTrue(rows[0]["quarantined"])
        self.assertFalse(rows[0]["publishable"])

    def test_structural_gate_confirms_complete_metadata(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "kind": "bridge",
            "locationPrecision": "segment",
            "entityId": "road:fixture",
            "componentId": "road:fixture:c0",
            "trafficRelevant": True,
            "resolverVersion": 2,
        })
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            extraction,
        )
        self.assertEqual(rows[0]["candidateState"], "confirmed")
        self.assertEqual(rows[0]["entityId"], "road:fixture")
        self.assertEqual(rows[0]["componentId"], "road:fixture:c0")
        self.assertEqual(rows[0]["resolverVersion"], 2)
        self.assertIsNone(rows[0]["quarantineReason"])

    def test_persists_resolver_provenance_fields(self):
        extraction = copy.deepcopy(self.extraction)
        extraction["incidents"][0].update({
            "entityId": "road:fixture",
            "componentId": "road:fixture:c0",
            "resolverVersion": 2,
            "matchMethod": "fuzzy",
            "matchScore": 91.5,
            "matchMargin": 4.2,
            "collisionCount": 1,
            "locationPrecision": "component",
        })
        extraction["latencyMs"] = 123.4
        extraction["resolverLatencyMs"] = 12.5
        rows = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng ở Cầu Sài Gòn",
            extraction,
        )
        self.assertEqual(rows[0]["matchMethod"], "fuzzy")
        self.assertEqual(rows[0]["matchScore"], 91.5)
        self.assertEqual(rows[0]["matchMargin"], 4.2)
        self.assertEqual(rows[0]["collisionCount"], 1)
        self.assertEqual(rows[0]["extractionLatencyMs"], 123.4)
        self.assertEqual(rows[0]["resolverLatencyMs"], 12.5)


    def test_entity_aware_dedupe_uses_component_identity(self):
        first = copy.deepcopy(self.extraction)
        first["incidents"][0].update({
            "matchedLabel": "Đường A",
            "kind": "road",
            "locationPrecision": "segment",
            "entityId": "road:a",
            "componentId": "road:a:c0",
            "resolverVersion": 2,
        })
        second = copy.deepcopy(self.extraction)
        second["incidents"][0].update({
            "matchedLabel": "Đường B",
            "kind": "road",
            "locationPrecision": "segment",
            "entityId": "road:a",
            "componentId": "road:a:c0",
            "resolverVersion": 2,
        })
        first["engine"] = "gemini"
        first["gate"] = "x"
        same_entity = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "Ngập nặng",
            first,
            timing={"segmentStart": "2026-11-29T04:49:21+00:00"},
        )[0]
        second["engine"] = "gemini"
        second["gate"] = "x"
        duplicate = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "Ngập nặng khác",
            second,
            timing={"segmentStart": "2026-11-29T04:50:21+00:00"},
        )[0]
        self.assertEqual(same_entity["candidateState"], "confirmed")
        self.assertEqual(duplicate["candidateState"], "duplicate")
        self.assertEqual(duplicate["duplicateOf"], same_entity["seq"])
        third = copy.deepcopy(first)
        third["incidents"][0].update({
            "entityId": "road:b",
            "componentId": "road:b:c0",
            "matchedLabel": "Đường B",
        })
        third["engine"] = "gemini"
        third["gate"] = "x"
        different_component = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "three.mp3",
            "Ngập nặng đoạn khác",
            third,
            timing={"segmentStart": "2026-11-29T04:51:21+00:00"},
        )[0]
        self.assertIsNone(different_component["duplicateOf"])
        self.assertEqual(different_component["candidateState"], "confirmed")

    def test_generic_label_is_rejected(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "vòng xoay",
                "lat": 10.7239,
                "lng": 106.6019,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe ở vòng xoay",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe ở vòng xoay",
            extraction,
        )
        self.assertEqual(records[0]["candidateState"], "rejected")
        self.assertFalse(records[0]["publishable"])
        self.assertEqual(records[0]["locationQuality"], "generic")

    def test_generic_service_road_and_directional_bridge_are_rejected(self):
        for label, kind, lat, lng in (
            ("Đường Quản Lý", "road", 10.87023, 106.777917),
            ("Đi Tây Ninh", "bridge", 10.7164773, 106.598959),
        ):
            extraction = {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [{
                    "type": "CONGESTION",
                    "matchedLabel": label,
                    "kind": kind,
                    "lat": lat,
                    "lng": lng,
                    "confidence": 0.95,
                    "cleared": False,
                    "quote": "xe đông di chuyển chậm",
                }],
            }
            records = self.store.record(
                "vov91",
                {"station": "VOV91"},
                "one.mp3",
                "xe đông di chuyển chậm",
                extraction,
            )
            self.assertEqual(records[0]["candidateState"], "rejected")
            self.assertFalse(records[0]["publishable"])
            self.assertEqual(records[0]["locationQuality"], "generic")

    def test_outside_region_quote_is_rejected(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Đường Số 23",
                "kind": "road",
                "lat": 10.964834,
                "lng": 106.506395,
                "confidence": 0.95,
                "cleared": False,
                "quote": (
                    "đường hai chấm năm đoạn cầu thượng đình "
                    "đang ùn tắc di chuyển khó khăn"
                ),
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "đường hai chấm năm đoạn cầu thượng đình đang ùn tắc",
            extraction,
        )
        self.assertEqual(records[0]["candidateState"], "rejected")
        self.assertFalse(records[0]["publishable"])
        self.assertEqual(records[0]["outsideRegionCue"], "cau thuong dinh")

    def test_outside_boundary_is_out_of_scope(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Nguyễn Khang",
                "lat": 10.943,
                "lng": 107.14,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe trên đường Nguyễn Khang",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe trên đường Nguyễn Khang",
            extraction,
        )
        self.assertEqual(records[0]["candidateState"], "out_of_scope")
        self.assertTrue(records[0]["outOfScope"])

    def test_inside_boundary_feature_with_expressway_name_is_in_scope(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Đường cao tốc Bến Lức - Long Thành",
                "kind": "road",
                "lat": 10.6679,
                "lng": 106.7113,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe trên cao tốc Bến Lức Long Thành",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe trên cao tốc Bến Lức Long Thành",
            extraction,
        )
        self.assertFalse(records[0]["outOfScope"])
        self.assertTrue(records[0]["publishable"])

    def test_merged_hcmc_area_is_in_scope(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Thủ Dầu Một",
                "kind": "road",
                "lat": 11.0,
                "lng": 106.65,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe ở Thủ Dầu Một",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe ở Thủ Dầu Một",
            extraction,
        )
        self.assertFalse(records[0]["outOfScope"])
        self.assertTrue(records[0]["publishable"])


    def test_xa_lo_is_not_generic(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Xa lộ Hà Nội",
                "kind": "road",
                "lat": 10.849,
                "lng": 106.774,
                "confidence": 0.95,
                "cleared": False,
                "quote": "xa lộ hà nội xe đông",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "xa lộ hà nội xe đông",
            extraction,
        )
        self.assertEqual(records[0]["locationQuality"], "specific")
        self.assertEqual(records[0]["kind"], "road")

    def test_ward_kind_is_rejected(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "ACCIDENT",
                "matchedLabel": "An Khánh",
                "kind": "ward",
                "lat": 10.785,
                "lng": 106.729,
                "confidence": 0.95,
                "cleared": False,
                "quote": "phường an khánh có va chạm",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "phường an khánh có va chạm",
            extraction,
        )
        self.assertEqual(records[0]["locationQuality"], "generic")
        self.assertFalse(records[0]["publishable"])
        self.assertEqual(records[0]["candidateState"], "rejected")

    def test_generic_place_kind_is_rejected(self):
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Đình",
                "kind": "place",
                "lat": 10.9422076,
                "lng": 106.5402563,
                "confidence": 0.95,
                "cleared": False,
                "quote": "đường đình tiên hoàng xe đông",
            }],
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "đường đình tiên hoàng xe đông",
            extraction,
        )
        self.assertEqual(records[0]["locationQuality"], "generic")
        self.assertFalse(records[0]["publishable"])
        self.assertEqual(records[0]["candidateState"], "rejected")

    def test_ward_label_is_backfilled_from_gazetteer(self):
        store = IncidentStore(
            self.settings,
            ward_names={"ben thanh"},
        )
        extraction = {
            "engine": "gemini",
            "gate": "keyword_candidate",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Bến Thành",
                "lat": 10.7725,
                "lng": 106.698,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe khu vực bến thành",
            }],
        }
        records = store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe khu vực bến thành",
            extraction,
        )
        self.assertEqual(records[0]["kind"], "ward")
        self.assertEqual(records[0]["locationQuality"], "generic")
        self.assertEqual(records[0]["candidateState"], "rejected")

    def test_quote_similarity_clusters_distant_accidents(self):
        first = {
            "type": "ACCIDENT",
            "matchedLabel": "Võ Nguyên Giáp",
            "kind": "road",
            "lat": 10.79983,
            "lng": 106.73171,
            "confidence": 0.95,
            "cleared": False,
            "quote": (
                "đường võ nguyên giáp qua giao lộ thảo điền hướng đi "
                "cầu sài gòn phường an khánh có va chạm giữa hai xe ô tô "
                "gây cản trở giao thông"
            ),
        }
        second = {
            "type": "ACCIDENT",
            "matchedLabel": "An Khánh",
            "kind": "road",
            "lat": 10.785089,
            "lng": 106.729365,
            "confidence": 0.95,
            "cleared": False,
            "quote": (
                "phường an khánh có va chạm xảy ra giữa hai xe ô tô "
                "gây cản trở giao thông"
            ),
        }
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            first["quote"],
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [first],
            },
        )
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            second["quote"],
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [second],
            },
        )
        self.assertEqual(len(records), 1)
        self.assertIsNone(records[0]["duplicateOf"])
        self.assertEqual(records[0]["candidateState"], "confirmed")

    def test_same_road_segment_clusters_close_incidents(self):
        segment = "test-road:10.10000:106.10000"
        first = {
            "type": "CONGESTION",
            "matchedLabel": "Road A",
            "kind": "road",
            "segmentId": segment,
            "lat": 10.75,
            "lng": 106.65,
            "confidence": 0.9,
            "cleared": False,
            "quote": "kẹt xe",
        }
        second = {
            "type": "CONGESTION",
            "matchedLabel": "Road B",
            "kind": "road",
            "segmentId": segment,
            "lat": 10.751,
            "lng": 106.651,
            "confidence": 0.9,
            "cleared": False,
            "quote": "ùn tắc",
        }
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [first],
            },
        )
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "ùn tắc",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [second],
            },
        )
        self.assertEqual(records[0]["candidateState"], "duplicate")
        self.assertEqual(records[0]["duplicateOf"], 1)

    def test_same_road_segment_does_not_cluster_far_incidents(self):
        segment = "test-road:10.10000:106.10000"
        first = {
            "type": "CONGESTION",
            "matchedLabel": "Road A",
            "kind": "road",
            "segmentId": segment,
            "lat": 10.75,
            "lng": 106.65,
            "confidence": 0.9,
            "cleared": False,
            "quote": "kẹt xe",
        }
        second = dict(
            first,
            matchedLabel="Road B",
            lat=10.77,
            lng=106.67,
            quote="ùn tắc",
        )
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [first],
            },
        )
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "ùn tắc",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [second],
            },
        )
        self.assertIsNone(records[0]["duplicateOf"])
        self.assertEqual(records[0]["candidateState"], "confirmed")

    def test_cluster_diameter_cap_prevents_transitive_chain(self):
        store = IncidentStore(
            self.settings,
            cluster_max_diameter_meters=1000,
        )

        def incident(lat):
            return {
                "type": "CONGESTION",
                "matchedLabel": "Trường Chinh",
                "kind": "road",
                "lat": lat,
                "lng": 106.63,
                "confidence": 0.95,
                "cleared": False,
                "quote": "kẹt xe trên trường chinh",
            }

        first = store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "kẹt xe",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [incident(10.70)],
            },
        )[0]
        second = store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            "kẹt xe",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [incident(10.7072)],
            },
        )[0]
        third = store.record(
            "vov91",
            {"station": "VOV91"},
            "three.mp3",
            "kẹt xe",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [incident(10.7144)],
            },
        )[0]
        self.assertEqual(second["duplicateOf"], first["seq"])
        self.assertIsNone(third["duplicateOf"])
        self.assertEqual(third["candidateState"], "confirmed")

    def test_close_cross_type_quote_clusters_hazard(self):
        first = {
            "type": "ACCIDENT",
            "matchedLabel": "Cầu Sài Gòn",
            "kind": "bridge",
            "lat": 10.7997,
            "lng": 106.7218,
            "confidence": 0.95,
            "cleared": False,
            "quote": "va chạm giữa hai xe ô tô gây cản trở giao thông",
        }
        second = dict(
            first,
            type="OBSTRUCTION",
            matchedLabel="Cầu Sài Gòn",
            lat=10.8001,
            lng=106.7221,
        )
        self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            first["quote"],
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [first],
            },
        )
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "two.mp3",
            second["quote"],
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [second],
            },
        )
        self.assertEqual(records[0]["duplicateOf"], 1)

    def test_same_response_multi_label_incidents_are_kept(self):
        first = {
            "type": "CONGESTION",
            "matchedLabel": "Trường Chinh",
            "kind": "road",
            "lat": 10.81359,
            "lng": 106.63312,
            "confidence": 0.95,
            "cleared": False,
            "quote": "mũi tàu trường chinh xe đang đông dần",
        }
        second = {
            "type": "CONGESTION",
            "matchedLabel": "Phạm Văn Bạch",
            "kind": "road",
            "lat": 10.81359,
            "lng": 106.63312,
            "confidence": 0.95,
            "cleared": False,
            "quote": "phạm văn bạch xe đông và di chuyển chậm",
        }
        records = self.store.record(
            "vov91",
            {"station": "VOV91"},
            "one.mp3",
            "trường chinh đông, phạm văn bạch chậm",
            {
                "engine": "gemini",
                "gate": "keyword_candidate",
                "incidents": [first, second],
            },
        )
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["duplicateOf"], None)
        self.assertEqual(records[1]["duplicateOf"], None)
        self.assertEqual(records[0]["candidateState"], "confirmed")
        self.assertEqual(records[1]["candidateState"], "confirmed")


if __name__ == "__main__":
    unittest.main()
