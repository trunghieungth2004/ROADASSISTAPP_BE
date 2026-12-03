import threading
from collections import deque
from datetime import datetime, timezone

from .config import Settings


class EventBus:
    def __init__(self, settings: Settings, max_events: int = 500):
        self.settings = settings
        self._events: deque[dict] = deque(maxlen=max(10, max_events))
        self._lock = threading.Lock()
        self._seq = 0

    def emit(
        self,
        source: str,
        kind: str,
        message: str,
        severity: str = "info",
        **extra,
    ) -> int:
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "ts": datetime.now(timezone.utc).isoformat(),
                "source": source,
                "kind": kind,
                "severity": severity,
                "message": message,
                **extra,
            }
            self._events.append(event)
            return self._seq

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def since(self, after: int = 0) -> dict:
        with self._lock:
            events = [
                event
                for event in self._events
                if int(event.get("seq", 0)) > after
            ]
            return {
                "seq": self._seq,
                "events": events,
            }
