import json
import logging
import os
import random
import re
import threading
import time
import unicodedata
from dataclasses import dataclass

from .config import Settings


LOGGER = logging.getLogger("radio.gate")

DEFAULT_CONFIG = {
    "min_chars": 20,
    "require_candidate": False,
    "hazard_keywords": [
        "tai nan",
        "va cham",
        "va quet",
        "tong vao",
        "lat xe",
        "xe bi hong",
        "xe chet may",
        "ngap",
        "ngap nuoc",
        "trieu cuong",
        "sat lo",
        "cay do",
        "cay bat goc",
        "rao chan",
        "chan duong",
        "thi cong",
        "su co",
        "sap mai che",
        "nut thuc co chai",
        "thu hep long duong",
    ],
    "congestion_keywords": [
        "ket xe",
        "un tac",
        "un u",
        "don u",
        "di chuyen cham",
        "xep hang dai",
        "chon chan",
        "dung han",
        "keo dai",
        "giao thong dong",
        "dong cham",
        "dong duc",
        "xe dong",
        "do dam",
        "mau do",
        "cung duong do",
        "rat la dong",
    ],
    "strong_keywords": [
        "tai nan",
        "va cham",
        "va quet",
        "tong vao",
        "lat xe",
        "ngap nuoc",
        "ngap sau",
        "trieu cuong",
        "rao chan",
        "chan duong",
        "cay do",
        "sat lo",
    ],
    "strong_congestion_keywords": [
        "ket xe",
        "un tac",
        "xep hang dai",
        "di chuyen rat cham",
        "dong cham keo dai",
        "ket cung",
        "un u",
    ],
    "negative_keywords": [
        "quang cao",
        "khuyen mai",
        "mua ngay",
        "gia ban",
        "suc khoe",
        "bac si",
        "thuoc",
        "vitamin",
        "am nhac",
        "bai hat",
        "ca si",
        "lich su",
        "chien tranh",
        "thoi tiet",
        "luat giao thong",
        "tu van",
    ],
    "excluded_candidate_terms": [
        "long thanh",
        "dau giay",
        "phan thiet",
        "dong nai",
        "vung tau",
        "ba ria",
        "binh duong",
        "ben luc",
        "trung luong",
        "quoc lo 51",
        "ql 51",
        "tay ninh",
        "long an",
        "tien giang",
        "ben tre",
        "tan van",
    ],
}

HCMC_BOUNDS = {
    "south": 10.3,
    "west": 106.3,
    "north": 11.2,
    "east": 107.2,
}


def _normalise(value: str) -> str:
    text = value.lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        character
        for character in text
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _in_hcmc(candidate: dict) -> bool:
    lat = candidate.get("lat")
    lng = candidate.get("lng")
    return (
        isinstance(lat, (int, float))
        and isinstance(lng, (int, float))
        and HCMC_BOUNDS["south"] <= lat <= HCMC_BOUNDS["north"]
        and HCMC_BOUNDS["west"] <= lng <= HCMC_BOUNDS["east"]
    )


@dataclass(frozen=True)
class GateDecision:
    action: str
    reason: str
    shadow: bool
    score: float


class TrafficGate:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.mode = settings.gate_mode
        self.shadow_rate = max(0.0, min(1.0, settings.gate_shadow_rate))
        self.hot_minutes = max(0, settings.gate_hot_minutes)
        self._lock = threading.Lock()
        self._mtime = 0.0
        self._config = DEFAULT_CONFIG
        self._compiled: dict[
            tuple[str, int],
            tuple[tuple[str, ...], list[re.Pattern]],
        ] = {}
        self._hot_until: dict[str, float] = {}
        self._calls = 0
        self._skips = 0
        self._shadow = 0
        self._load()

    def _load(self) -> None:
        path = self.settings.gate_config_path
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        if mtime == self._mtime and self._config is not DEFAULT_CONFIG:
            return
        self._mtime = mtime
        try:
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if not isinstance(loaded, dict):
                loaded = {}
        except (OSError, ValueError, json.JSONDecodeError):
            loaded = {}
        config = dict(DEFAULT_CONFIG)
        for key, value in loaded.items():
            if key in config and isinstance(value, type(config[key])):
                config[key] = value
        self._config = config
        self._compiled.clear()

    def _keywords(self, name: str) -> list[str]:
        return [
            _normalise(str(item))
            for item in self._config.get(name, [])
            if str(item).strip()
        ]

    def _patterns(self, name: str, gap: int = 0) -> list[re.Pattern]:
        keywords = tuple(self._keywords(name))
        key = (name, gap)
        cached = self._compiled.get(key)
        if cached is not None and cached[0] == keywords:
            return cached[1]
        separator = (
            r"\s+"
            if gap <= 0
            else rf"(?:\s+[a-z0-9]+){{0,{gap}}}\s+"
        )
        patterns = []
        for keyword in keywords:
            tokens = keyword.split()
            if not tokens:
                continue
            body = separator.join(re.escape(token) for token in tokens)
            patterns.append(re.compile(rf"\b{body}\b"))
        self._compiled[key] = (keywords, patterns)
        return patterns

    def _hot_active(self, source_id: str) -> bool:
        return self._hot_until.get(source_id, 0.0) > time.time()

    def note_hit(self, source_id: str) -> None:
        if self.hot_minutes <= 0:
            return
        with self._lock:
            self._hot_until[source_id] = (
                time.time() + self.hot_minutes * 60
            )

    def record(self, called: bool, shadow: bool = False) -> None:
        with self._lock:
            if called:
                self._calls += 1
            else:
                self._skips += 1
            if shadow:
                self._shadow += 1

    def evaluate(
        self,
        transcript: str,
        candidates: list[dict],
        source_id: str,
        force: bool = False,
    ) -> GateDecision:
        self._load()
        if force:
            return GateDecision("call", "forced", False, 1.0)
        text = transcript.strip()
        if not text:
            return GateDecision("skip", "empty", False, 0.0)
        minimum = int(self._config.get("min_chars", 20))
        if len(text) < minimum:
            return GateDecision("skip", "too_short", False, 0.0)
        normalised = _normalise(text)
        hazard = any(
            pattern.search(normalised)
            for pattern in self._patterns("hazard_keywords")
        )
        congestion = any(
            pattern.search(normalised)
            for pattern in self._patterns("congestion_keywords", 2)
        )
        strong = any(
            pattern.search(normalised)
            for pattern in self._patterns("strong_keywords")
        ) or any(
            pattern.search(normalised)
            for pattern in self._patterns("strong_congestion_keywords")
        )
        negative = any(
            pattern.search(normalised)
            for pattern in self._patterns("negative_keywords")
        )
        has_candidate = len(candidates) > 0
        if has_candidate:
            inside = any(
                _in_hcmc(candidate)
                for candidate in candidates
                if isinstance(candidate, dict)
            )
            excluded = self._keywords("excluded_candidate_terms")
            all_excluded = all(
                any(
                    term in _normalise(str(candidate.get("name") or ""))
                    for term in excluded
                )
                for candidate in candidates
                if isinstance(candidate, dict)
            )
            if not inside or all_excluded:
                return GateDecision("skip", "out_of_hcmc", False, 0.1)
        if negative and not strong:
            return GateDecision("skip", "negative_context", False, 0.2)
        if self._hot_active(source_id):
            if hazard or congestion or strong:
                return GateDecision("call", "hot", False, 0.9)
            return GateDecision("skip", "hot_no_signal", False, 0.2)
        if not hazard and not congestion:
            if has_candidate:
                return GateDecision("skip", "candidate_no_keyword", False, 0.1)
            return GateDecision("skip", "no_signal", False, 0.0)
        if has_candidate:
            return GateDecision("call", "keyword_candidate", False, 0.8)
        if strong:
            return GateDecision("call", "strong_keyword", False, 0.7)
        if bool(self._config.get("require_candidate", False)):
            return GateDecision("skip", "keyword_no_location", False, 0.3)
        return GateDecision("call", "keyword_no_location", False, 0.5)

    def maybe_shadow(self, decision: GateDecision) -> GateDecision:
        if (
            decision.action == "skip" and
            self.mode == "enforce" and
            self.shadow_rate > 0 and
            random.random() < self.shadow_rate
        ):
            return GateDecision(
                "shadow",
                decision.reason,
                True,
                decision.score,
            )
        return decision

    def health(self) -> dict:
        with self._lock:
            hot = [
                source_id
                for source_id, until in self._hot_until.items()
                if until > time.time()
            ]
            return {
                "mode": self.mode,
                "calls": self._calls,
                "skips": self._skips,
                "shadow": self._shadow,
                "hot": hot,
                "configVersion": int(self._mtime),
            }
