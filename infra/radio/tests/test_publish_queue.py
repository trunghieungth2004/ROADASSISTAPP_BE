import os
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.publish import Publisher
from app.publish_queue import PublishQueue


class PublishQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, "queue.db")
        self.queue = PublishQueue(self.path)
        self.source = {
            "id": "voh3",
            "station": "VOH3",
            "frequency": "FM 95.6",
            "segment": "one.mp3",
        }
        self.incident = {
            "type": "CONGESTION",
            "matchedLabel": "Trường Chinh",
            "lat": 10.81,
            "lng": 106.63,
            "confidence": 0.9,
            "quote": "kẹt xe trường chinh",
        }

    def enqueue(self):
        return self.queue.enqueue(
            "voh3",
            self.source,
            "kẹt xe trường chinh",
            self.incident,
        )

    def test_enqueue_is_idempotent(self):
        self.assertTrue(self.enqueue())
        self.assertFalse(self.enqueue())
        self.assertEqual(self.queue.stats()["pending"], 1)

    def test_claim_and_complete(self):
        self.enqueue()
        item = self.queue.claim_due()
        self.assertIsNotNone(item)
        self.assertIsNone(self.queue.claim_due())
        self.queue.complete(int(item["id"]))
        self.assertEqual(self.queue.stats()["done"], 1)

    def test_retryable_failure_backs_off(self):
        self.enqueue()
        item = self.queue.claim_due()
        status = self.queue.fail(int(item["id"]), "busy", True)
        self.assertEqual(status, "PENDING")
        self.assertIsNone(self.queue.claim_due())
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "UPDATE publish_queue SET next_attempt_at = ? WHERE id = ?",
                (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), item["id"]),
            )
        self.assertIsNotNone(self.queue.claim_due())

    def test_recover_running_items(self):
        self.enqueue()
        item = self.queue.claim_due()
        self.assertIsNotNone(item)
        recovered = PublishQueue(self.path)
        self.assertEqual(recovered.stats()["pending"], 1)

    def test_permanent_failure_marks_failed(self):
        self.enqueue()
        item = self.queue.claim_due()
        status = self.queue.fail(int(item["id"]), "invalid", False)
        self.assertEqual(status, "FAILED")
        self.assertEqual(self.queue.stats()["failed"], 1)


class PublisherQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = SimpleNamespace(
            outbox_dir=os.path.join(self.directory.name, "outbox"),
            queue_db=os.path.join(self.directory.name, "queue.db"),
            data_dir=self.directory.name,
            radio_api_url="https://api.invalid/radio/publish",
            radio_api_secret="secret",
            radio_api_timeout_seconds=5,
            dry_run=False,
            publish_enabled=True,
            max_publish_per_hour=10,
            publish_max_age_seconds=1200,
            timezone="Asia/Ho_Chi_Minh",
        )
        self.publisher = Publisher(self.settings)
        self.source = {
            "id": "voh3",
            "station": "VOH3",
            "frequency": "FM 95.6",
            "segment": "one.mp3",
        }
        self.extraction = {
            "text": "kẹt xe trường chinh",
            "engine": "gemini",
            "incidents": [{
                "type": "CONGESTION",
                "matchedLabel": "Trường Chinh",
                "lat": 10.81,
                "lng": 106.63,
                "confidence": 0.9,
                "quote": "kẹt xe trường chinh",
            }],
        }

    def test_retryable_publish_failure_queues(self):
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=503,
                text="busy",
                json=lambda: {},
            )
            result = self.publisher.publish(self.extraction, self.source)
        self.assertEqual(result["queued"], 1)
        self.assertEqual(self.publisher.queue_stats()["pending"], 1)

    def test_queue_flush_sends_due_item(self):
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=503,
                text="busy",
                json=lambda: {},
            )
            self.publisher.publish(self.extraction, self.source)
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=200,
                text="ok",
                json=lambda: {"data": {"published": 1}},
            )
            result = self.publisher.flush_queue()
        self.assertEqual(result, {"sent": 1, "failed": 0})
        self.assertEqual(self.publisher.queue_stats()["done"], 1)

    def test_queue_flush_respects_pause(self):
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=503,
                text="busy",
                json=lambda: {},
            )
            self.publisher.publish(self.extraction, self.source)
        open(os.path.join(self.directory.name, "pause_publish"), "w").close()
        with patch("app.publish.httpx.post") as post:
            result = self.publisher.flush_queue()
        self.assertEqual(result, {"sent": 0, "failed": 0})
        self.assertEqual(self.publisher.queue_stats()["pending"], 1)
        post.assert_not_called()

    def test_permanent_publish_failure_is_not_queued(self):
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=400,
                text="invalid",
                json=lambda: {},
            )
            result = self.publisher.publish(self.extraction, self.source)
        self.assertEqual(result["queued"], 0)
        self.assertEqual(self.publisher.queue_stats()["pending"], 0)

    def test_successful_publish_is_not_queued(self):
        with patch("app.publish.httpx.post") as post:
            post.return_value = SimpleNamespace(
                status_code=200,
                text="ok",
                json=lambda: {"data": {"published": 1}},
            )
            result = self.publisher.publish(self.extraction, self.source)
        self.assertEqual(result["published"], 1)
        self.assertEqual(self.publisher.queue_stats()["pending"], 0)

    def test_stale_source_is_not_published(self):
        source = dict(
            self.source,
            segment="segment-20200101-000000.mp3",
        )
        with patch("app.publish.httpx.post") as post:
            result = self.publisher.publish(self.extraction, source)
        self.assertEqual(result["stale"], 1)
        self.assertEqual(self.publisher.queue_stats()["pending"], 0)
        post.assert_not_called()

    def test_stale_queued_item_is_completed(self):
        source = dict(
            self.source,
            segment="segment-20200101-000000.mp3",
        )
        self.publisher.queue.enqueue(
            "voh3",
            source,
            "kẹt xe trường chinh",
            self.extraction["incidents"][0],
        )
        with patch("app.publish.httpx.post") as post:
            result = self.publisher.flush_queue()
        self.assertEqual(result, {"sent": 0, "failed": 0})
        self.assertEqual(self.publisher.queue_stats()["done"], 1)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
