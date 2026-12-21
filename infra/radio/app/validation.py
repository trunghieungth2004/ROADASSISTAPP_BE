import json
import re
from pathlib import Path

from .geocode import normalise

LEXICON_PATH = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "outside_region_lexicon.json"
)
_LEXICON: dict | None = None
_LEXICON_LANDMARKS: set[str] = set()
_LEXICON_ADMINS: set[str] = set()
_LEXICON_MAX_WORDS = 1
_LEXICON_DIRECTION_POINTS: dict[str, tuple[float, float]] | None = None
LOCALITY_CONTEXT_SINGLE = {
    "tai",
    "o",
    "phuong",
    "xa",
    "quan",
    "huyen",
    "tinh",
    "tu",
}
LOCALITY_CONTEXT_PAIRS = {
    ("khu", "vuc"),
    ("dia", "ban"),
    ("thi", "tran"),
    ("thi", "xa"),
    ("thanh", "pho"),
    ("thu", "do"),
    ("huong", "ve"),
    ("huong", "den"),
    ("huong", "toi"),
    ("huong", "vao"),
    ("huong", "di"),
    ("di", "den"),
    ("di", "ve"),
    ("ngoai", "tinh"),
}


def _load_lexicon() -> dict:
    global _LEXICON, _LEXICON_LANDMARKS, _LEXICON_ADMINS
    global _LEXICON_MAX_WORDS, _LEXICON_DIRECTION_POINTS
    if _LEXICON is not None:
        return _LEXICON
    try:
        _LEXICON = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _LEXICON = {"landmarks": [], "admins": [], "directionPoints": {}}
    landmarks = set()
    admins = set()
    max_words = 1
    for kind, target in (
        ("landmarks", landmarks),
        ("admins", admins),
    ):
        for item in _LEXICON.get(kind) or []:
            term = normalise(str(item.get("term") or ""))
            if len(term) < 4:
                continue
            target.add(term)
            max_words = max(max_words, len(term.split()))
    _LEXICON_LANDMARKS = landmarks
    _LEXICON_ADMINS = admins
    _LEXICON_MAX_WORDS = max_words
    _LEXICON_DIRECTION_POINTS = {
        normalise(str(key)): (float(value[0]), float(value[1]))
        for key, value in (_LEXICON.get("directionPoints") or {}).items()
        if isinstance(value, (list, tuple)) and len(value) >= 2
    }
    return _LEXICON


def _has_locality_context_tokens(tokens: list[str], start: int) -> bool:
    if start <= 0:
        return False
    if tokens[start - 1] in LOCALITY_CONTEXT_SINGLE:
        return True
    if start >= 2 and (tokens[start - 2], tokens[start - 1]) in LOCALITY_CONTEXT_PAIRS:
        return True
    return False


def direction_point_for(value: str) -> tuple[float, float] | None:
    _load_lexicon()
    text = normalise(value)
    if not text or _LEXICON_DIRECTION_POINTS is None:
        return None
    if text in _LEXICON_DIRECTION_POINTS:
        return _LEXICON_DIRECTION_POINTS[text]
    for key in sorted(_LEXICON_DIRECTION_POINTS, key=len, reverse=True):
        if len(key) < 4:
            continue
        if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", text):
            return _LEXICON_DIRECTION_POINTS[key]
    return None
ROAD_LIKE_KINDS = {"road", "bridge", "tunnel", "junction", "street"}
DIRECTIONAL_PREFIXES = (
    "di ",
    "den ",
    "huong di ",
    "huong ve ",
    "huong den ",
    "huong toi ",
    "huong vao ",
    "huong ra ",
    "loi vao ",
    "loi ra ",
    "duong vao ",
    "duong ra ",
)
DIRECTIONAL_ALLOW_PREFIXES = ("di tich ", "di chi ")
NON_LOCATION_LABELS = {
    "duong quan ly",
    "duong trung tam",
    "duong van hanh",
    "duong ven song",
    "duong dan tri",
    "duong chua",
    "duong lien",
    "duong noi bo",
    "duong vao",
    "duong ra",
    "loi vao",
    "loi ra",
}
STRUCTURAL_PRECISIONS = {
    "segment",
    "intersection",
    "near",
    "direction",
    "component",
}
STRUCTURAL_KINDS = {
    "road",
    "bridge",
    "tunnel",
    "junction",
}


def structural_quarantine_reason(record: dict) -> str | None:
    resolver_version = record.get("resolverVersion")
    has_structural_fields = any(
        record.get(key) not in (None, "")
        for key in ("entityId", "componentId", "trafficRelevant")
    )
    try:
        version = int(resolver_version or 0)
    except (TypeError, ValueError):
        version = 0
    if version < 2 and not has_structural_fields:
        return None
    if record.get("trafficRelevant") is False:
        return "traffic_ineligible"
    if not str(record.get("entityId") or "").strip():
        return "missing_entity_id"
    if not str(record.get("componentId") or "").strip():
        return "missing_component_id"
    if not str(record.get("matchedLabel") or "").strip():
        return "missing_label"
    kind = str(record.get("kind") or "").strip().lower()
    if not kind:
        return "missing_kind"
    if kind not in STRUCTURAL_KINDS:
        return "non_road_kind"
    precision = str(record.get("locationPrecision") or "").strip().lower()
    if not precision:
        return "missing_precision"
    if precision not in STRUCTURAL_PRECISIONS:
        return "invalid_precision"
    return None


def outside_region_cues(value: str) -> list[str]:
    _load_lexicon()
    text = normalise(value)
    if not text:
        return []
    tokens = text.split()
    matched: list[str] = []
    seen: set[str] = set()
    for start in range(len(tokens)):
        max_end = min(len(tokens), start + _LEXICON_MAX_WORDS)
        for end in range(start + 1, max_end + 1):
            term = " ".join(tokens[start:end])
            if term in seen:
                continue
            if term in _LEXICON_LANDMARKS:
                matched.append(term)
                seen.add(term)
            elif (
                term in _LEXICON_ADMINS
                and _has_locality_context_tokens(tokens, start)
            ):
                matched.append(term)
                seen.add(term)
    cues: list[str] = []
    for term in matched:
        if any(
            term != other and f" {term} " in f" {other} "
            for other in matched
        ):
            continue
        cues.append(term)
    cues.sort(key=lambda item: (-len(item), item))
    return cues


def outside_region_cue(value: str | None) -> str | None:
    cues = outside_region_cues(value or "")
    return cues[0] if cues else None


def is_directional_label(label: str | None) -> bool:
    text = normalise(label or "")
    if not text:
        return False
    if text.startswith(DIRECTIONAL_ALLOW_PREFIXES):
        return False
    return any(
        text == prefix.strip() or text.startswith(prefix)
        for prefix in DIRECTIONAL_PREFIXES
    )


def is_non_location_label(
    label: str | None,
    kind: str | None = "",
    manual: bool = False,
) -> bool:
    if manual:
        return False
    key = normalise(label or "")
    if not key:
        return False
    if key in NON_LOCATION_LABELS:
        return True
    kind_value = str(kind or "").strip().lower()
    if (not kind_value or kind_value in ROAD_LIKE_KINDS) and (
        is_directional_label(label)
    ):
        return True
    return False
