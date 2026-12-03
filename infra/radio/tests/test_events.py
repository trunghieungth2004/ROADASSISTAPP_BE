import unittest
from dataclasses import replace

from app.config import load_settings
from app.events import EventBus


class EventBusTests(unittest.TestCase):
    def setUp(self):
        self.events = EventBus(replace(load_settings()), max_events=10)

    def test_emits_monotonic_sequence(self):
        self.assertEqual(self.events.emit("voh3", "decision", "one"), 1)
        self.assertEqual(self.events.emit("vov91", "error", "two"), 2)
        self.assertEqual(self.events.latest_seq(), 2)

    def test_since_returns_new_events(self):
        self.events.emit("voh3", "decision", "one")
        self.events.emit("vov91", "decision", "two")
        result = self.events.since(1)
        self.assertEqual(result["seq"], 2)
        self.assertEqual(len(result["events"]), 1)
        self.assertEqual(result["events"][0]["message"], "two")

    def test_ring_buffer_caps_history(self):
        for index in range(20):
            self.events.emit("voh3", "decision", str(index))
        result = self.events.since(0)
        self.assertEqual(len(result["events"]), 10)
        self.assertEqual(result["events"][0]["message"], "10")


if __name__ == "__main__":
    unittest.main()
