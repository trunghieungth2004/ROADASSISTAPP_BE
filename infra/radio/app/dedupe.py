import re
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from difflib import SequenceMatcher

from .config import Settings


CLEAR_TERMS = (
    "da thong",
    "da het",
    "da xu ly",
    "da giai toa",
    "thong xe",
    "rut nuoc",
    "on dinh tro lai",
)
UPDATE_TERMS = (
    "ket cung",
    "ngap sau",
    "tai nan",
    "va cham",
    "rao chan",
    "cay do",
    "sat lo",
)


def _normalise(value: str) -> str:
    text = value.lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        character
        for character in text
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _tokens(value: str) -> set[str]:
    return {token for token in _normalise(value).split() if len(token) > 1}


def _similarity(first: str, second: str) -> float:
    left = _tokens(first)
    right = _tokens(second)
    if not left or not right:
        return 0.0
    union = left | right
    jaccard = len(left & right) / len(union) if union else 0.0
    ratio = SequenceMatcher(
        None,
        _normalise(first),
        _normalise(second),
    ).ratio()
    return max(jaccard, ratio)


@dataclass(frozen=True)
class DedupeResult:
    action: str
    similarity: float
    duplicate_of: str | None
    incidents: list[dict]
    reason: str


@dataclass
class _Entry:
    timestamp: float
    segment: str
    text: str
    candidates: set[str]
    incidents: list[dict]


class TranscriptDeduper:
    def __init__(self, settings: Settings):
        self.window = max(0, settings.dedupe_window_seconds)
        self.reminder = max(self.window, settings.reminder_seconds)
        self.similarity = max(0.0, min(1.0, settings.dedupe_similarity))
        self.history = max(1, settings.dedupe_history)
        self._entries: deque[_Entry] = deque(maxlen=self.history)
        self._lock = threading.Lock()
        self._checks = 0
        self._duplicates = 0
        self._repeats = 0
        self._updates = 0

    def _current(self) -> float:
        return time.time()

    def _is_update(
        self,
        text: str,
        candidates: list[dict],
        entry: _Entry,
    ) -> bool:
        normalised = _normalise(text)
        previous = _normalise(entry.text)
        for term in CLEAR_TERMS + UPDATE_TERMS:
            if term in normalised and term not in previous:
                return True
        current = {
            str(item.get("name", "")).strip()
            for item in candidates
            if str(item.get("name", "")).strip()
        }
        return bool(current - entry.candidates)

    def check(
        self,
        text: str,
        candidates: list[dict],
        now: float | None = None,
    ) -> DedupeResult:
        with self._lock:
            self._checks += 1
            current = self._current() if now is None else now
            best: _Entry | None = None
            best_score = 0.0
            for entry in reversed(self._entries):
                if current - entry.timestamp > self.reminder:
                    continue
                score = _similarity(text, entry.text)
                if score > best_score:
                    best = entry
                    best_score = score
            if best is None:
                return DedupeResult("none", best_score, None, [], "unique")
            normalised = _normalise(text)
            if any(term in normalised for term in CLEAR_TERMS):
                self._updates += 1
                return DedupeResult(
                    "update",
                    best_score,
                    best.segment,
                    [],
                    "clear",
                )
            if best_score < self.similarity:
                return DedupeResult("none", best_score, None, [], "unique")
            if self._is_update(text, candidates, best):
                self._updates += 1
                return DedupeResult(
                    "update",
                    best_score,
                    best.segment,
                    [],
                    "new_information",
                )
            if current - best.timestamp <= self.window:
                self._duplicates += 1
                return DedupeResult(
                    "duplicate",
                    best_score,
                    best.segment,
                    [],
                    "duplicate_transcript",
                )
            if best.incidents:
                self._repeats += 1
                return DedupeResult(
                    "repeat",
                    best_score,
                    best.segment,
                    [dict(item) for item in best.incidents],
                    "repeat_incident",
                )
            self._duplicates += 1
            return DedupeResult(
                "duplicate",
                best_score,
                best.segment,
                [],
                "duplicate_transcript",
            )

    def remember(
        self,
        text: str,
        segment: str,
        candidates: list[dict],
        incidents: list[dict],
        now: float | None = None,
    ) -> None:
        with self._lock:
            self._entries.append(_Entry(
                timestamp=self._current() if now is None else now,
                segment=segment,
                text=text,
                candidates={
                    str(item.get("name", "")).strip()
                    for item in candidates
                    if str(item.get("name", "")).strip()
                },
                incidents=[dict(item) for item in incidents],
            ))

    def health(self) -> dict:
        with self._lock:
            return {
                "checks": self._checks,
                "duplicates": self._duplicates,
                "repeats": self._repeats,
                "updates": self._updates,
                "entries": len(self._entries),
            }
