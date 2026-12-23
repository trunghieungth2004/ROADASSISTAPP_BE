import json
import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from app.config import load_settings
from app.gate import TrafficGate
from app.jobs import JobQueue
from app.sources import load_sources, save_source_state
from app.transcripts import TranscriptStore

CANDIDATES = [{
    "name": "Cầu Sài Gòn",
    "kind": "bridge",
    "lat": 10.7997,
    "lng": 106.7218,
}]


class GateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = replace(
            load_settings(),
            gate_config_path=os.path.join(
                self.directory.name,
                "gate.json",
            ),
            gate_mode="enforce",
            gate_shadow_rate=0.0,
            gate_hot_minutes=15,
            transcript_dir=os.path.join(
                self.directory.name,
                "transcripts",
            ),
        )
        self.gate = TrafficGate(self.settings)

    def test_empty_transcript_skips(self):
        decision = self.gate.evaluate("", CANDIDATES, "voh3")
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, "empty")

    def test_non_traffic_ad_skips(self):
        decision = self.gate.evaluate(
            "Quảng cáo vitamin và khuyến mãi hôm nay.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "skip")

    def test_traffic_keyword_with_candidate_calls_gemini(self):
        decision = self.gate.evaluate(
            "Tai nạn ở Cầu Sài Gòn.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_candidate_without_keyword_skips(self):
        decision = self.gate.evaluate(
            "Chương trình ca nhạc tại Cầu Sài Gòn.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, "candidate_no_keyword")

    def test_flexible_congestion_phrase_calls(self):
        decision = self.gate.evaluate(
            "Xe đang rất đông và di chuyển rất chậm trên đường.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_dong_cham_calls(self):
        decision = self.gate.evaluate(
            "Khu vực này xe đông chậm ở làn xe máy.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_negative_context_with_candidate_and_condition_calls(self):
        decision = self.gate.evaluate(
            "Quảng cáo vitamin và xe đông chậm.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_negative_context_without_candidate_still_skips(self):
        decision = self.gate.evaluate(
            "Quảng cáo vitamin và khuyến mãi hôm nay.",
            [],
            "voh3",
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, "negative_context")

    def test_asr_cham_cham_calls(self):
        decision = self.gate.evaluate(
            "Trên Lũy Bán Bích từ Âu Cơ đến Hòa Bình xe chầm chậm.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_negative_ad_section_does_not_veto_traffic_report(self):
        decision = self.gate.evaluate(
            "Quảng cáo nước tăng lực. Sau đó trên Lũy Bán Bích từ "
            "giao lộ Âu Cơ đến Hòa Bình xe đông và di chuyển chậm.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")

    def test_ton_duc_thang_khanh_hoi_calls(self):
        decision = self.gate.evaluate(
            "Tôn Đức Thắng hướng về Cầu Khánh Hội xe đông, di chuyển chậm.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")

    def test_nguyen_thi_minh_khai_nguyen_binh_khiem_calls(self):
        decision = self.gate.evaluate(
            "Nguyễn Thị Minh Khai qua Nguyễn Bỉnh Khiêm lưu thông chậm.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")

    def test_hot_mode_calls_with_signal(self):
        self.gate.note_hit("voh3")
        decision = self.gate.evaluate(
            "Tai nạn ở Cầu Sài Gòn.",
            CANDIDATES,
            "voh3",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "hot")

    def test_hot_mode_requires_signal(self):
        self.gate.note_hit("voh3")
        decision = self.gate.evaluate(
            "Chương trình ca nhạc.",
            [],
            "voh3",
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, "hot_no_signal")

    def test_out_of_hcmc_candidate_skips(self):
        decision = self.gate.evaluate(
            "Xe gặp sự cố trên cao tốc Long Thành.",
            [{
                "name": "Long Thành",
                "lat": 10.95,
                "lng": 106.85,
                "kind": "road",
            }],
            "vov91",
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.reason, "out_of_hcmc")

    def test_named_expressway_inside_merged_city_is_in_scope(self):
        decision = self.gate.evaluate(
            "Xe đông chậm trên cao tốc Long Thành Dầu Giây.",
            [{
                "name": "Cao tốc Long Thành - Dầu Giây",
                "lat": 10.79,
                "lng": 106.75,
                "kind": "road",
            }],
            "vov91",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_merged_province_candidate_is_in_scope(self):
        decision = self.gate.evaluate(
            "Xe đông chậm trên đường Thủ Dầu Một.",
            [{
                "name": "Thủ Dầu Một",
                "lat": 11.0,
                "lng": 106.65,
                "kind": "road",
            }],
            "vov91",
        )
        self.assertEqual(decision.action, "call")
        self.assertEqual(decision.reason, "keyword_candidate")

    def test_shadow_marks_skipped_candidate(self):
        self.gate.shadow_rate = 1.0
        with patch("app.gate.random.random", return_value=0.0):
            decision = self.gate.evaluate(
                "Chương trình ca nhạc.",
                [],
                "voh3",
            )
            shadow = self.gate.maybe_shadow(decision)
        self.assertEqual(shadow.action, "shadow")
        self.assertTrue(shadow.shadow)

    def test_transcript_store_writes_jsonl(self):
        store = TranscriptStore(self.settings)
        store.write("voh3", {"source": "voh3", "text": "hello"})
        files = os.listdir(os.path.join(
            self.settings.transcript_dir,
            "voh3",
        ))
        self.assertEqual(len(files), 1)
        with open(
            os.path.join(
                self.settings.transcript_dir,
                "voh3",
                files[0],
            ),
            encoding="utf-8",
        ) as handle:
            payload = json.loads(handle.readline())
        self.assertEqual(payload["text"], "hello")
        self.assertEqual(store.stats()["files"], 1)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = os.path.join(self.directory.name, "sources.json")
        self.state = os.path.join(self.directory.name, "state.json")
        self.settings = replace(
            load_settings(),
            sources_config_path=self.config,
            source_state_path=self.state,
            data_dir=self.directory.name,
            segments_dir=os.path.join(self.directory.name, "segments"),
            failed_dir=os.path.join(self.directory.name, "failed"),
            outbox_dir=os.path.join(self.directory.name, "outbox"),
            transcript_dir=os.path.join(self.directory.name, "transcripts"),
        )
        with open(self.config, "w", encoding="utf-8") as handle:
            json.dump({
                "sources": [
                    {
                        "id": "voh3",
                        "name": "VOH3",
                        "frequency": "FM 95.6 MHz",
                        "url": "https://example.test/voh3.m3u8",
                        "enabled": True,
                        "priority": 10,
                    },
                    {
                        "id": "vov91",
                        "name": "VOV91",
                        "frequency": "FM 91.0 MHz",
                        "url": "https://example.test/vov91.m3u8",
                        "enabled": False,
                        "priority": 5,
                    },
                ]
            }, handle)

    def test_loads_sources_and_applies_state(self):
        save_source_state(self.settings, {"voh3": True, "vov91": True})
        sources = load_sources(self.settings)
        self.assertEqual([source.id for source in sources], ["voh3", "vov91"])
        self.assertTrue(sources[1].enabled)
        self.assertIn("sources/vov91", sources[1].segments_dir)

    def test_queue_prioritizes_high_priority_source(self):
        queue = JobQueue(os.path.join(self.directory.name, "queue.db"))
        first = os.path.join(self.directory.name, "first.mp3")
        second = os.path.join(self.directory.name, "second.mp3")
        queue.enqueue(first, "vov91", 5)
        queue.enqueue(second, "voh3", 10)
        claimed = queue.claim()
        self.assertEqual(claimed["path"], second)
        self.assertEqual(queue.active_paths("vov91"), {first})

    def test_queue_claim_grace_waits_for_gate(self):
        queue = JobQueue(os.path.join(self.directory.name, "queue.db"))
        path = os.path.join(self.directory.name, "grace.mp3")
        queue.enqueue(path, "vov91", 5)
        self.assertIsNone(queue.claim(5))
        with sqlite3.connect(queue.path) as connection:
            connection.execute(
                "UPDATE jobs SET created_at = ? WHERE path = ?",
                ("2026-01-01T00:00:00Z", path),
            )
        claimed = queue.claim(5)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["path"], path)




    def test_queue_fail_records_finished_at_only_for_terminal_failure(self):
        queue = JobQueue(os.path.join(self.directory.name, "queue.db"))
        retry_path = os.path.join(self.directory.name, "retry.mp3")
        queue.enqueue(retry_path)
        claimed = queue.claim()
        self.assertFalse(queue.fail(int(claimed["id"]), "first", max_attempts=2))
        with sqlite3.connect(queue.path) as connection:
            row = connection.execute(
                "SELECT status, finished_at FROM jobs WHERE id = ?",
                (int(claimed["id"]),),
            ).fetchone()
        self.assertEqual(row[0], "PENDING")
        self.assertIsNone(row[1])
        claimed = queue.claim()
        self.assertTrue(queue.fail(int(claimed["id"]), "final", max_attempts=2))
        with sqlite3.connect(queue.path) as connection:
            row = connection.execute(
                "SELECT status, finished_at FROM jobs WHERE id = ?",
                (int(claimed["id"]),),
            ).fetchone()
        self.assertEqual(row[0], "FAILED")
        self.assertRegex(row[1], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")




class GateConfigTests(unittest.TestCase):
    def test_gate_configs_are_identical(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = [
            os.path.join(root, "config", name)
            for name in ("gate.json", "gate-voh3.json", "gate-vov91.json")
        ]
        contents = [open(path, encoding="utf-8").read() for path in paths]
        self.assertEqual(contents[0], contents[1])
        self.assertEqual(contents[0], contents[2])

if __name__ == "__main__":
    unittest.main()
