from __future__ import annotations
import json
import math
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Iterable

from .geocode import GazetteerEntry, haversine_meters, normalise
from .geodb import ROAD_ENTITY_KINDS, GazetteerDB
from .validation import (
    direction_point_for,
    is_non_location_label,
    outside_region_cue,
)

NEAR_ANCHOR_MAX_METERS = 2500.0
RANGE_ANCHOR_MAX_METERS = 3500.0
INTERSECTION_SNAP_METERS = 80.0
INTERSECTION_AMBIGUITY_METERS = 300.0
ALIAS_COLLISION_SCORE_RATIO = 0.97
ALIAS_NEAR_TIE_RATIO = 0.985
MIN_SEGMENT_METERS = 40.0
MAX_SEGMENT_METERS = 8000.0
AMBIGUITY_DISTANCE_METERS = 300.0
AMBIGUITY_SCORE_METERS = 250.0
UNANCHORED_ROAD_MAX_METERS = 1500.0
GROUNDING_RATIO = 0.82
GROUNDING_STOP_WORDS = {
    "giao",
    "lo",
    "nga",
    "tu",
    "ba",
    "nut",
    "phuong",
    "xa",
    "quan",
    "huyen",
    "tinh",
    "thanh",
    "pho",
    "khu",
    "vuc",
    "tren",
    "tai",
    "gan",
    "canh",
    "ngay",
    "chan",
    "doi",
    "dien",
    "truoc",
    "sau",
    "huong",
    "di",
    "ve",
    "den",
    "toi",
    "tu",
    "va",
    "cua",
    "doan",
    "phia",
    "tuyen",
    "trong",
    "ngoai",
    "sat",
    "ben",
    "canh",
    "quanh",
    "khoang",
}
CONNECTOR_PREFIXES = (
    "giao lo ",
    "nga tu ",
    "nga ba ",
    "nut giao ",
    "tai ",
    "gan ",
    "khu vuc ",
    "doan ",
    "tren ",
    "phia ",
    "ve ",
    "di ",
    "den ",
    "toi ",
)
ROAD_SUBSTRING_PREFIXES = {
    "duong",
    "pho",
    "dai",
    "lo",
    "xa",
    "quoc",
    "tinh",
    "huyen",
    "cau",
    "hem",
    "kiet",
    "nga",
    "tu",
    "ba",
    "nut",
    "giao",
    "cao",
    "toc",
}
LOCALITY_CUE_PREFIXES = {
    "tai",
    "o",
    "khu",
    "vuc",
    "dia",
    "ban",
    "phuong",
    "xa",
    "thi",
    "tran",
    "quan",
    "huyen",
    "tinh",
    "thanh",
    "pho",
}
STOP_PHRASE_PATTERN = (
    r"(?:xe|co|dang|bi|da|thi|hien|nen|va|nhung|tren|tai|gan|"
    r"huong|do|khi|lam|cho|rat|nhieu|keo|dai|un|tac|ket|ngap|"
    r"va cham|tai nan|di chuyen|xe dong|xe dong|luu thong|"
    r"co the|duoc|dang bi|hien tai)"
)
RANGE_PATTERNS = (
    re.compile(
        r"\b(?:tu|doan tu)\s+(?P<from>.+?)\s+(?:den|toi|qua|sang)\s+"
        r"(?P<to>.+?)(?=\s+" + STOP_PHRASE_PATTERN + r"\b|[.,;!?]|$)"
    ),
    re.compile(
        r"\bgiua\s+(?P<from>.+?)\s+va\s+(?P<to>.+?)"
        r"(?=\s+" + STOP_PHRASE_PATTERN + r"\b|[.,;!?]|$)"
    ),
)
NEAR_PATTERN = re.compile(
    r"\b(?:gan|canh|ngay chan|doi dien|phia truoc|phia sau|"
    r"truoc|sau)\s+(?P<near>.+?)"
    r"(?=\s+" + STOP_PHRASE_PATTERN + r"\b|[.,;!?]|$)"
)
DIRECTION_PATTERN = re.compile(
    r"\b(?:huong\s+(?:di|ve|den|toi)|di\s+ve\s+phia|ve\s+phia|"
    r"huong\s+toi|di\s+toi)\s+(?:phia\s+)?(?P<direction>.+?)"
    r"(?=\s+" + STOP_PHRASE_PATTERN + r"\b|[.,;!?]|$)"
)
LOCALITY_PATTERN = re.compile(
    r"\b(?:tai|o|khu vuc|dia ban|phuong|xa|thi tran|quan|huyen|"
    r"thanh pho|tinh)\s+(?P<locality>.+?)"
    r"(?=\s+" + STOP_PHRASE_PATTERN + r"\b|[.,;!?]|$)"
)


@dataclass
class AnchorMatch:
    entry: GazetteerEntry
    label: str
    normalized: str
    kind: str
    points: tuple[tuple[float, float], ...]
    is_road: bool
    intersection: bool
    intersection_id: int | None
    raw_text: str
    intersection_ids: tuple[int, ...] = ()
    ambiguous: bool = False


@dataclass
class Projection:
    distance: float
    point: tuple[float, float]
    along: float
    total: float


@dataclass
class Candidate:
    component_index: int
    component: tuple[tuple[float, float], ...]
    codes: tuple[str, ...]
    score: float
    point: tuple[float, float]
    precision: str
    projection: dict[str, Projection] = field(default_factory=dict)
    direction_distance: float | None = None


def _text(row: dict[str, Any], *names: str) -> str:
    for name in names:
        value = row.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _grounded_phrase(value: str, window_norm: str) -> bool:
    wanted = normalise(value)
    if not wanted:
        return False
    padded = f" {window_norm} "
    if f" {wanted} " in padded:
        return True
    wanted_tokens = [
        token for token in wanted.split()
        if token not in GROUNDING_STOP_WORDS
    ]
    window_tokens = set(window_norm.split())
    if wanted_tokens and all(token in window_tokens for token in wanted_tokens):
        return True
    compact_wanted = " ".join(wanted_tokens) or wanted
    best = 0.0
    words = window_norm.split()
    wanted_count = len(compact_wanted.split())
    if wanted_count > 0:
        for start in range(max(0, len(words) - wanted_count + 1)):
            candidate = " ".join(words[start:start + wanted_count])
            ratio = SequenceMatcher(None, compact_wanted, candidate).ratio()
            if ratio > best:
                best = ratio
    if best >= GROUNDING_RATIO:
        return True
    wanted_len = len(compact_wanted)
    if wanted_len >= 4:
        for start in range(max(0, len(words) - wanted_count + 1)):
            candidate = " ".join(words[start:start + wanted_count])
            if candidate and (
                compact_wanted in candidate or candidate in compact_wanted
            ):
                return True
    return False


def _sentence_window(transcript: str, quote: str) -> str:
    transcript = (transcript or "").strip()
    quote = (quote or "").strip()
    if not transcript:
        return quote
    if not quote:
        return transcript[:500]
    quote_norm = normalise(quote)
    if not quote_norm:
        return quote
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", transcript)
        if sentence.strip()
    ]
    for sentence in sentences:
        if len(sentence) > 600:
            continue
        sentence_norm = normalise(sentence)
        if quote_norm in sentence_norm:
            return sentence
    return quote

def _trim_phrase(value: str) -> str:
    text = normalise(value)
    changed = True
    while changed and text:
        changed = False
        for prefix in CONNECTOR_PREFIXES:
            if text.startswith(prefix):
                candidate = text[len(prefix):].strip()
                if len(candidate) >= 3:
                    text = candidate
                    changed = True
                    break
    words = text.split()
    while words and words[0] in {"tai", "o", "cua", "tren", "trong", "tai"}:
        words.pop(0)
    return " ".join(words).strip()


def _clean_text_value(value: str) -> str:
    text = (value or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _valid_cue_phrase(value: str, max_words: int) -> str:
    cleaned = _clean_text_value(value)
    words = cleaned.split()
    if not words or len(words) > max_words:
        return ""
    if any(
        word in {
            "quy",
            "vi",
            "thinh",
            "gia",
            "cam",
            "on",
            "xin",
            "loi",
            "hien",
            "tai",
            "tren",
            "duoi",
            "trong",
            "ngoai",
        }
        for word in words
    ):
        return ""
    return cleaned


def parse_deterministic_clues(evidence_text: str) -> dict[str, str]:
    normalized = normalise(evidence_text)
    result: dict[str, str] = {}
    for pattern in RANGE_PATTERNS:
        match = pattern.search(normalized)
        if match:
            from_value = _valid_cue_phrase(match.group("from"), 8)
            to_value = _valid_cue_phrase(match.group("to"), 8)
            if from_value and to_value:
                result["from_text"] = from_value
                result["to_text"] = to_value
                break
    near_match = NEAR_PATTERN.search(normalized)
    if near_match:
        value = _valid_cue_phrase(near_match.group("near"), 6)
        if value:
            result["near_text"] = value
    direction_match = DIRECTION_PATTERN.search(normalized)
    if direction_match:
        value = _valid_cue_phrase(direction_match.group("direction"), 6)
        if value:
            result["direction_text"] = value
    locality_match = LOCALITY_PATTERN.search(normalized)
    if locality_match:
        value = _valid_cue_phrase(locality_match.group("locality"), 6)
        if value:
            result["locality_text"] = value
    return result


@dataclass
class EntityChoice:
    entry: GazetteerEntry | None
    ambiguous: bool = False
    reason: str = ""
    match_method: str = "exact"
    match_score: float = 0.0
    match_margin: float = 0.0
    collision_count: int = 0
    match_alias: str = ""
    match_query: str = ""


def _strip_connector_candidates(text: str) -> list[str]:
    values = [text]
    current = normalise(text)
    if current and current not in values:
        values.append(current)
    changed = True
    while changed:
        changed = False
        for prefix in CONNECTOR_PREFIXES:
            if current.startswith(prefix):
                candidate = current[len(prefix):].strip()
                if len(candidate) >= 3:
                    current = candidate
                    if current not in values:
                        values.append(current)
                    changed = True
                    break
    return values


def _choose_named_entity(
    db: GazetteerDB,
    text: str,
    exclude: set[str] | None = None,
    prefer_road: bool = False,
    match_limit: int = 10,
) -> EntityChoice:
    if not text:
        return EntityChoice(None)
    exclude = exclude or set()
    candidate_texts = _strip_connector_candidates(text)
    for candidate_text in candidate_texts:
        entry = db.lookup_normalized(candidate_text)
        if entry is not None and normalise(entry.name) not in exclude:
            return EntityChoice(
                entry,
                match_method="exact",
                match_score=100.0,
                match_margin=100.0,
                collision_count=0,
                match_alias=normalise(candidate_text),
                match_query=normalise(candidate_text),
            )
    scored: list[tuple[float, int, int, int, str, GazetteerEntry, str, str, str]] = []
    seen: set[str] = set()
    for candidate_text in candidate_texts:
        for match in db.match(candidate_text, match_limit):
            entry = match.entry
            if entry is None:
                continue
            normalized = normalise(entry.name)
            if normalized in exclude or normalized in seen:
                continue
            seen.add(normalized)
            rank = 0 if entry.kind in ROAD_ENTITY_KINDS else 1
            if prefer_road and rank > 0:
                rank = 2
            if entry.kind == "ward":
                rank += 1
            score = float(match.match_score or match.score or 0.0)
            scored.append((
                score,
                rank,
                match.collision_count,
                len(entry.name),
                match.alias,
                entry,
                match.match_method,
                normalise(candidate_text),
                match.alias,
            ))
        if scored:
            break
    if not scored:
        return EntityChoice(None)
    scored.sort(
        key=lambda item: (
            item[1],
            -item[0],
            item[2],
            item[3],
        )
    )
    top = scored[0]
    for other in scored[1:]:
        if other[1] != top[1]:
            continue
        if other[0] <= 0 or top[0] <= 0:
            continue
        ratio = other[0] / top[0]
        same_alias = other[4] == top[4]
        if same_alias and ratio >= ALIAS_COLLISION_SCORE_RATIO:
            return EntityChoice(
                None,
                ambiguous=True,
                reason="ambiguous_alias",
                match_method=top[6],
                match_score=top[0],
                collision_count=top[2],
                match_alias=top[4],
                match_query=top[7],
            )
        if (
            ratio >= ALIAS_NEAR_TIE_RATIO
            and len(other[4]) == len(top[4])
            and normalise(other[5].name) != normalise(top[5].name)
        ):
            return EntityChoice(
                None,
                ambiguous=True,
                reason="ambiguous_alias",
                match_method=top[6],
                match_score=top[0],
                collision_count=top[2],
                match_alias=top[4],
                match_query=top[7],
            )
    next_score = 0.0
    for other in scored[1:]:
        if other[1] == top[1]:
            next_score = max(next_score, other[0])
    margin = max(0.0, top[0] - next_score) if next_score else top[0]
    return EntityChoice(
        top[5],
        match_method=top[6],
        match_score=top[0],
        match_margin=margin,
        collision_count=top[2],
        match_alias=top[4],
        match_query=top[7],
    )

def _named_entity_entry(
    db: GazetteerDB,
    text: str,
    exclude: set[str] | None = None,
    prefer_road: bool = False,
) -> GazetteerEntry | None:
    return _choose_named_entity(
        db,
        text,
        exclude=exclude,
        prefer_road=prefer_road,
    ).entry

def _sample_line_points(line, limit: int = 24) -> list[tuple[float, float]]:
    if len(line) <= limit:
        return list(line)
    step = (len(line) - 1) / (limit - 1)
    return [line[round(index * step)] for index in range(limit)]


def _multi_scope_entry(entry: GazetteerEntry) -> bool:
    scopes = {
        tuple(str(code) for code in scope)
        for scope in getattr(entry, "component_scopes", ())
        if scope
    }
    return entry.component_count() > 1 and len(scopes) > 1


def _entry_points(entry: GazetteerEntry) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    for component in entry.components:
        if len(component) == 1:
            points.append(component[0])
        else:
            points.extend(_sample_line_points(component, 32))
    if not points:
        points.append((entry.lat, entry.lng))
    unique = []
    seen = set()
    for point in points:
        if point not in seen:
            seen.add(point)
            unique.append(point)
    return unique


def _line_length(line) -> float:
    total = 0.0
    for index in range(1, len(line)):
        total += haversine_meters(
            line[index - 1][0],
            line[index - 1][1],
            line[index][0],
            line[index][1],
        )
    return total


def _project_point_to_line(
    lat: float,
    lng: float,
    line,
) -> Projection | None:
    if not line:
        return None
    if len(line) == 1:
        point = line[0]
        return Projection(
            distance=haversine_meters(lat, lng, point[0], point[1]),
            point=point,
            along=0.0,
            total=0.0,
        )
    prefix = 0.0
    best: Projection | None = None
    for index in range(len(line) - 1):
        lat1, lng1 = line[index]
        lat2, lng2 = line[index + 1]
        segment_length = haversine_meters(lat1, lng1, lat2, lng2)
        segment_start = prefix
        prefix += segment_length
        if segment_length <= 0.0001:
            distance = haversine_meters(lat, lng, lat1, lng1)
            candidate = Projection(
                distance=distance,
                point=(lat1, lng1),
                along=segment_start,
                total=prefix,
            )
            if best is None or candidate.distance < best.distance:
                best = candidate
            continue
        mean_lat = math.radians((lat + lat1 + lat2) / 3.0)
        meters_per_deg_lat = 111320.0
        meters_per_deg_lng = 111320.0 * math.cos(mean_lat)
        px = (lng - lng1) * meters_per_deg_lng
        py = (lat - lat1) * meters_per_deg_lat
        sx = (lng2 - lng1) * meters_per_deg_lng
        sy = (lat2 - lat1) * meters_per_deg_lat
        denominator = sx * sx + sy * sy
        if denominator <= 0.0:
            t = 0.0
        else:
            t = max(0.0, min(1.0, (px * sx + py * sy) / denominator))
        point_lat = lat1 + t * (lat2 - lat1)
        point_lng = lng1 + t * (lng2 - lng1)
        distance = haversine_meters(lat, lng, point_lat, point_lng)
        projection = Projection(
            distance=distance,
            point=(point_lat, point_lng),
            along=segment_start + t * segment_length,
            total=prefix,
        )
        if best is None or projection.distance < best.distance:
            best = projection
    if best is None:
        point = line[0]
        return Projection(
            distance=haversine_meters(lat, lng, point[0], point[1]),
            point=point,
            along=0.0,
            total=0.0,
        )
    best.total = prefix
    return best


def _point_at_distance(line, target_distance: float) -> tuple[float, float]:
    if not line:
        raise ValueError("empty line")
    if len(line) == 1:
        return line[0]
    total = _line_length(line)
    if total <= 0.0:
        return line[0]
    remaining = max(0.0, min(total, target_distance))
    for index in range(len(line) - 1):
        start = line[index]
        end = line[index + 1]
        segment_length = haversine_meters(
            start[0], start[1], end[0], end[1]
        )
        if remaining <= segment_length or index == len(line) - 2:
            fraction = (
                remaining / segment_length if segment_length > 0.0 else 0.0
            )
            fraction = max(0.0, min(1.0, fraction))
            return (
                start[0] + fraction * (end[0] - start[0]),
                start[1] + fraction * (end[1] - start[1]),
            )
        remaining -= segment_length
    return line[-1]


def _component_midpoint(component) -> tuple[float, float]:
    if len(component) == 1:
        return component[0]
    total = _line_length(component)
    return _point_at_distance(component, total / 2.0)


def _component_span(entry: GazetteerEntry) -> float:
    if entry.span_meters > 0:
        return entry.span_meters
    points = _entry_points(entry)
    if len(points) < 2:
        return 0.0
    max_distance = 0.0
    for index in range(len(points)):
        for other in range(index + 1, len(points)):
            distance = haversine_meters(
                points[index][0],
                points[index][1],
                points[other][0],
                points[other][1],
            )
            if distance > max_distance:
                max_distance = distance
    return max_distance


def _is_explicit_locality_at(evidence_norm: str, start: int) -> bool:
    before = evidence_norm[:start].split()
    if not before:
        return False
    last = before[-1]
    previous = before[-2] if len(before) >= 2 else ""
    if last == "vuc" and previous == "khu":
        return True
    if last == "ban" and previous == "dia":
        return True
    if last == "tran" and previous == "thi":
        return True
    if last == "pho" and previous == "thanh":
        return True
    if last in {"phuong", "xa", "quan", "huyen", "tinh", "tai", "o"}:
        return True
    return False


def _admin_filter(
    db: GazetteerDB,
    locality_text: str,
    evidence_norm: str,
    road_text: str,
    anchor_texts: Iterable[str],
) -> tuple[list[dict[str, Any]], set[str], str | None]:
    areas: list[dict[str, Any]] = []
    if locality_text:
        provided = _trim_phrase(locality_text) or normalise(locality_text)
        matches = db.admin_lookup(provided)
        if not matches:
            matches = db.admin_lookup(locality_text)
        if matches:
            road_norm = normalise(road_text)
            locality_norm = normalise(locality_text)
            if locality_norm and (
                locality_norm in road_norm
                or _is_road_prefixed(evidence_norm, locality_norm)
            ):
                matches = []
        areas = matches
    if not areas:
        explicit_areas = []
        seen_codes = set()
        admin_names = db.admin_areas()
        for area in admin_names:
            aliases = set(area.get("aliases") or [])
            aliases.add(str(area.get("name") or ""))
            found = False
            for alias in aliases:
                key = normalise(str(alias))
                if len(key) < 4:
                    continue
                for match in re.finditer(
                    rf"(?<!\w){re.escape(key)}(?!\w)",
                    evidence_norm,
                ):
                    if _is_explicit_locality_at(evidence_norm, match.start()):
                        code = str(area.get("code") or "")
                        if code not in seen_codes:
                            seen_codes.add(code)
                            explicit_areas.append(area)
                        found = True
                        break
                if found:
                    break
        areas = explicit_areas
    if not areas:
        return [], set(), None
    has_other = any(
        not (
            bool(area.get("is_current"))
            and int(area.get("level") or 0) == 1
        )
        for area in areas
    )
    if has_other:
        areas = [
            area for area in areas
            if not (
                bool(area.get("is_current"))
                and int(area.get("level") or 0) == 1
            )
        ]
    codes = {str(area["code"]) for area in areas if area.get("code")}
    if codes == {"VNM.032"}:
        codes = set()
    return areas, codes, None

def _phrase_positions(haystack: str, phrase: str) -> list[int]:
    if not phrase:
        return []
    return [
        match.start()
        for match in re.finditer(
            rf"(?<!\w){re.escape(phrase)}(?!\w)",
            haystack,
        )
    ]


def _is_road_prefixed(evidence_norm: str, phrase: str) -> bool:
    if not phrase:
        return False
    for position in _phrase_positions(evidence_norm, phrase):
        before = evidence_norm[:position].split()
        if before and before[-1] in ROAD_SUBSTRING_PREFIXES:
            if before[-1] in {"dai", "xa", "quoc", "tinh", "huyen"}:
                return True
            return True
    return False


def _resolve_anchor(
    db: GazetteerDB,
    text: str,
    target: GazetteerEntry,
    locality_codes: set[str],
    prefer_road: bool = False,
) -> AnchorMatch | None:
    if not text:
        return None
    target_keys = {normalise(target.name)}
    exclude = {normalise(target.name)}
    choice = _choose_named_entity(
        db,
        text,
        exclude=exclude,
        prefer_road=prefer_road,
    )
    if choice.ambiguous:
        return AnchorMatch(
            entry=GazetteerEntry(
                name=text,
                aliases=(),
                lat=target.lat,
                lng=target.lng,
                kind="junction",
            ),
            label=text,
            normalized=normalise(text),
            kind="junction",
            points=(),
            is_road=False,
            intersection=True,
            intersection_id=None,
            raw_text=text,
            ambiguous=True,
        )
    entry = choice.entry
    if entry is None:
        return None
    if is_non_location_label(entry.name, entry.kind, entry.manual):
        return None
    entry_norm = normalise(entry.name)
    if entry_norm in target_keys:
        return None
    if entry.kind == "junction":
        points = tuple(_entry_points(entry))
        return AnchorMatch(
            entry=entry,
            label=entry.name,
            normalized=entry_norm,
            kind=entry.kind,
            points=points,
            is_road=False,
            intersection=True,
            intersection_id=None,
            raw_text=text,
        )
    if is_road_entry(entry):
        target_names = (normalise(target.name),)
        anchor_names = (normalise(entry.name),)
        intersection_rows = db.intersection_rows(
            target_names,
            anchor_names,
        )
        if intersection_rows:
            rows = list(intersection_rows)
            if locality_codes:
                local_rows = [
                    row for row in rows
                    if {
                        str(row["primary_code"]),
                        str(row["historical_code"]),
                    }.intersection(locality_codes)
                ]
                if local_rows:
                    rows = local_rows
            points = tuple(
                (float(row["lat"]), float(row["lng"]))
                for row in rows
            )
            ids = tuple(int(row["id"]) for row in rows)
            spread = 0.0
            for index, point in enumerate(points):
                for other in points[index + 1:]:
                    spread = max(
                        spread,
                        haversine_meters(
                            point[0], point[1], other[0], other[1]
                        ),
                    )
            if len(rows) > 1 and spread > INTERSECTION_AMBIGUITY_METERS:
                return AnchorMatch(
                    entry=entry,
                    label=entry.name,
                    normalized=entry_norm,
                    kind="junction",
                    points=points,
                    is_road=True,
                    intersection=True,
                    intersection_id=None,
                    raw_text=text,
                    intersection_ids=ids,
                    ambiguous=True,
                )
            if not locality_codes and _multi_scope_entry(entry):
                return AnchorMatch(
                    entry=entry,
                    label=entry.name,
                    normalized=entry_norm,
                    kind=entry.kind,
                    points=tuple(_entry_points(entry)),
                    is_road=True,
                    intersection=False,
                    intersection_id=None,
                    raw_text=text,
                    intersection_ids=ids,
                )
            best_row = rows[0]
            best_point = points[0]
            if len(rows) > 1:
                reference = _entry_points(entry)
                reference_points = reference + _entry_points(target)
                best_distance = float("inf")
                for row, point in zip(rows, points):
                    distance = min(
                        haversine_meters(
                            point[0], point[1], ref[0], ref[1]
                        )
                        for ref in reference_points
                    )
                    if distance < best_distance:
                        best_distance = distance
                        best_row = row
                        best_point = point
            return AnchorMatch(
                entry=entry,
                label=entry.name,
                normalized=entry_norm,
                kind="junction",
                points=(best_point,),
                is_road=True,
                intersection=True,
                intersection_id=int(best_row["id"]),
                raw_text=text,
                intersection_ids=ids,
            )
        points = tuple(_entry_points(entry))
        return AnchorMatch(
            entry=entry,
            label=entry.name,
            normalized=entry_norm,
            kind=entry.kind,
            points=points,
            is_road=True,
            intersection=False,
            intersection_id=None,
            raw_text=text,
        )
    points = tuple(_entry_points(entry))
    return AnchorMatch(
        entry=entry,
        label=entry.name,
        normalized=entry_norm,
        kind=entry.kind,
        points=points,
        is_road=False,
        intersection=False,
        intersection_id=None,
        raw_text=text,
    )


def is_road_entry(entry: GazetteerEntry) -> bool:
    return entry.kind in ROAD_ENTITY_KINDS


def _intersection_names(entry: GazetteerEntry) -> tuple[str, ...]:
    names = {normalise(entry.name)}
    names.update(normalise(alias) for alias in entry.aliases if alias)
    return tuple(name for name in sorted(names) if len(name) >= 4)


def _resolve_direction_point(
    db: GazetteerDB,
    direction_text: str,
    target: GazetteerEntry,
    locality_codes: set[str],
) -> tuple[float, float] | None:
    if not direction_text:
        return None
    anchor = _resolve_anchor(
        db,
        direction_text,
        target,
        locality_codes,
        prefer_road=False,
    )
    if anchor is not None:
        points = list(anchor.points)
        if points:
            return points[0]
    normalized = normalise(direction_text)
    stripped = _trim_phrase(direction_text)
    for key in (normalized, stripped):
        point = direction_point_for(key)
        if point is not None:
            return point
    return direction_point_for(normalized) or direction_point_for(stripped)


def _allowed_indices(
    entry: GazetteerEntry,
    locality_codes: set[str],
) -> list[int]:
    indices = []
    for index in range(entry.component_count()):
        if not locality_codes:
            indices.append(index)
            continue
        codes = set(entry.admin_codes_for(index))
        if codes and codes.intersection(locality_codes):
            indices.append(index)
    return indices


def _project_anchor(
    anchor: AnchorMatch,
    component,
) -> Projection | None:
    best: Projection | None = None
    for point in anchor.points:
        projection = _project_point_to_line(
            point[0],
            point[1],
            component,
        )
        if projection is None:
            continue
        if best is None or projection.distance < best.distance:
            best = projection
    return best


def _segment_id(
    label: str,
    index: int,
    point: tuple[float, float],
    component_id: str | None = None,
    precision: str = "component",
) -> str:
    if component_id:
        return f"{component_id}:{precision}:{point[0]:.5f}:{point[1]:.5f}"
    key = normalise(label).replace(" ", "-")
    return f"{key}-{index}:{point[0]:.5f}:{point[1]:.5f}"


def _select_candidate(
    candidates: list[Candidate],
) -> tuple[Candidate | None, bool, str]:
    if not candidates:
        return None, False, "no_candidate"
    candidates.sort(key=lambda item: (item.score, item.component_index))
    best = candidates[0]
    for other in candidates[1:]:
        if other.component_index == best.component_index:
            continue
        score_delta = other.score - best.score
        point_distance = haversine_meters(
            best.point[0],
            best.point[1],
            other.point[0],
            other.point[1],
        )
        if (
            score_delta <= AMBIGUITY_SCORE_METERS
            and point_distance > AMBIGUITY_DISTANCE_METERS
        ):
            return None, True, "ambiguous_components"
    return best, False, "matched"


def _result_payload(
    *,
    accepted: bool,
    resolved: dict[str, Any] | None,
    reasons: list[str],
    clues: dict[str, Any],
    ambiguity: dict[str, Any] | None = None,
    grounded: bool = False,
    admin_areas: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "accepted": bool(accepted),
        "resolved": resolved,
        "grounded": bool(grounded),
        "reasons": reasons,
        "clues": clues,
        "ambiguity": ambiguity or {"ambiguous": False},
        "adminAreas": admin_areas or [],
    }


def _resolved_record(
    entry: GazetteerEntry,
    candidate: Candidate,
    label: str,
    location_precision: str,
    anchors: Iterable[str] = (),
    direction_used: bool = False,
    grounded: bool = False,
    match_method: str = "exact",
    match_score: float = 100.0,
    match_margin: float = 100.0,
    collision_count: int = 0,
    match_alias: str = "",
    match_query: str = "",
) -> dict[str, Any]:
    point = candidate.point
    index = candidate.component_index
    admin_ids = entry.admin_ids[index] if index < len(entry.admin_ids) else 0
    entity_id = (
        entry.entity_ids[index]
        if index < len(entry.entity_ids)
        else None
    )
    component_id = (
        entry.component_ids[index]
        if index < len(entry.component_ids)
        else None
    )
    return {
        "lat": float(point[0]),
        "lng": float(point[1]),
        "label": label,
        "kind": entry.kind,
        "aliases": list(entry.aliases[:12]),
        "locationPrecision": location_precision,
        "segmentId": _segment_id(
            label,
            index,
            point,
            component_id=component_id,
            precision=location_precision,
        )
        if location_precision in {"segment", "near", "direction", "intersection", "component"}
        else None,
        "componentIndex": index,
        "primaryAdminAreaId": int(admin_ids or 0),
        "adminAreaCodes": list(candidate.codes),
        "entityId": entity_id,
        "componentId": component_id,
        "trafficRelevant": bool(getattr(entry, "traffic_relevant", True)),
        "resolverVersion": 2,
        "labelSource": "resolver",
        "anchors": list(anchors),
        "directionUsed": bool(direction_used),
        "grounded": bool(grounded),
        "matchMethod": match_method,
        "matchScore": round(float(match_score), 3),
        "matchMargin": round(float(match_margin), 3),
        "collisionCount": int(collision_count),
        "matchAlias": match_alias,
        "matchQuery": match_query,
    }


def resolve_location(
    db: GazetteerDB,
    transcript: str,
    row: dict[str, Any],
) -> dict[str, Any]:
    transcript = transcript or ""
    transcript_norm = normalise(transcript)
    raw_quote = _text(row, "evidenceQuote", "evidence_quote", "quote")
    quote = raw_quote
    if quote and transcript_norm and normalise(quote) not in transcript_norm:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["quote_not_in_transcript"],
            clues={"evidenceQuote": quote},
        )
    window = _sentence_window(transcript, quote)
    window_norm = normalise(window)
    quote_norm = normalise(quote) if quote else window_norm
    evidence_text = window if window_norm else quote
    evidence_norm = normalise(evidence_text)
    model_fields = {
        "road_text": _text(row, "roadText", "road_text"),
        "from_text": _text(row, "fromText", "from_text"),
        "to_text": _text(row, "toText", "to_text"),
        "near_text": _text(row, "nearText", "near_text"),
        "direction_text": _text(row, "directionText", "direction_text"),
        "landmark_text": _text(row, "landmarkText", "landmark_text"),
        "locality_text": _text(row, "localityText", "locality_text"),
        "location_text": _text(row, "locationText", "location_text"),
    }
    candidate_id = _text(
        row,
        "candidateId",
        "candidate_id",
        "roadCandidateId",
        "road_candidate_id",
    )
    ungrounded_fields = []
    clues: dict[str, Any] = {
        "evidenceQuote": quote,
        "window": evidence_text,
        "candidate_id": candidate_id,
        "candidate_id_source": "model" if candidate_id else "missing",
    }
    for name, value in model_fields.items():
        if not value:
            clues[name] = ""
            clues[f"{name}_source"] = "missing"
            continue
        if _grounded_phrase(value, window_norm):
            clues[name] = value
            clues[f"{name}_source"] = "model"
        else:
            clues[name] = ""
            clues[f"{name}_source"] = "ungrounded_model"
            ungrounded_fields.append(name)
    deterministic = parse_deterministic_clues(evidence_text)
    deterministic_map = {
        "from_text": deterministic.get("from_text", ""),
        "to_text": deterministic.get("to_text", ""),
        "near_text": deterministic.get("near_text", ""),
        "direction_text": deterministic.get("direction_text", ""),
        "locality_text": deterministic.get("locality_text", ""),
    }
    for name, value in deterministic_map.items():
        if not value or clues.get(name):
            continue
        if name == "locality_text" and not db.admin_lookup(value):
            continue
        clues[name] = value
        clues[f"{name}_source"] = "deterministic"
    if not clues.get("road_text"):
        choice = _choose_named_entity(
            db,
            evidence_text,
            prefer_road=True,
            match_limit=20,
        )
        if choice.entry is not None and choice.entry.kind in ROAD_ENTITY_KINDS:
            clues["road_text"] = choice.entry.name
            clues["road_text_source"] = "deterministic_match"
    clue_field_names = (
        "road_text",
        "from_text",
        "to_text",
        "near_text",
        "direction_text",
        "landmark_text",
        "locality_text",
        "location_text",
    )
    for field_name in clue_field_names:
        clues.setdefault(field_name, "")
        clues.setdefault(f"{field_name}_source", "missing")
    clues["ungroundedFields"] = ungrounded_fields
    clues["clueDecisions"] = {
        field_name: clues.get(f"{field_name}_source", "missing")
        for field_name in clue_field_names
    }

    for value in (
        clues.get("road_text"),
        clues.get("location_text"),
        clues.get("from_text"),
        clues.get("to_text"),
        clues.get("near_text"),
        clues.get("landmark_text"),
        clues.get("locality_text"),
    ):
        if value and outside_region_cue(str(value)):
            return _result_payload(
                accepted=False,
                resolved=None,
                reasons=["outside_region"],
                clues=clues,
            )
    if quote and outside_region_cue(quote):
        non_direction_quote = quote
        direction = clues.get("direction_text") or ""
        if direction:
            direction_norm = normalise(direction)
            pattern = re.compile(
                rf"(?:huong\s+(?:di|ve|den|toi)|di\s+ve\s+phia|"
                rf"ve\s+phia)\s+(?:phia\s+)?{re.escape(direction_norm)}"
            )
            non_direction_quote = pattern.sub(" ", normalise(quote))
            if not outside_region_cue(non_direction_quote):
                non_direction_quote = ""
        if outside_region_cue(quote if not clues.get("direction_text") else non_direction_quote):
            return _result_payload(
                accepted=False,
                resolved=None,
                reasons=["outside_region"],
                clues=clues,
            )

    road_text = str(clues.get("road_text") or "")
    location_text = str(clues.get("location_text") or "")
    from_text = str(clues.get("from_text") or "")
    to_text = str(clues.get("to_text") or "")
    near_text = str(clues.get("near_text") or "")
    direction_text = str(clues.get("direction_text") or "")
    landmark_text = str(clues.get("landmark_text") or "")
    locality_text = str(clues.get("locality_text") or "")

    target = None
    target_choice: EntityChoice | None = None
    ambiguous_choice: EntityChoice | None = None
    if candidate_id:
        target = db.entry_for_entity_id(candidate_id)
        if target is not None:
            clues["road_text"] = target.name
            clues["road_text_source"] = "candidate_id"
            target_choice = EntityChoice(
                target,
                match_method="candidate_id",
                match_score=100.0,
                match_margin=100.0,
                match_alias=normalise(target.name),
                match_query=normalise(target.name),
            )
    if target is None and road_text:
        choice = _choose_named_entity(db, road_text, prefer_road=True)
        if choice.ambiguous:
            ambiguous_choice = choice
        else:
            target = choice.entry
            target_choice = choice if target is not None else None
    if target is None and not ambiguous_choice and location_text:
        choice = _choose_named_entity(db, location_text, prefer_road=True)
        if choice.ambiguous:
            ambiguous_choice = choice
        else:
            target = choice.entry
            target_choice = choice if target is not None else None
    if target is None and not ambiguous_choice and evidence_text:
        choice = _choose_named_entity(
            db,
            evidence_text,
            prefer_road=True,
            match_limit=25,
        )
        if choice.ambiguous:
            ambiguous_choice = choice
        elif choice.entry is not None and choice.entry.kind in ROAD_ENTITY_KINDS:
            target = choice.entry
            target_choice = choice
    if ambiguous_choice is not None:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["ambiguous_alias"],
            clues=clues,
            ambiguity={
                "ambiguous": True,
                "reason": ambiguous_choice.reason or "ambiguous_alias",
            },
        )
    if target is None:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["road_not_found"],
            clues=clues,
        )
    if target_choice is not None:
        clues["matchMethod"] = target_choice.match_method
        clues["matchScore"] = round(float(target_choice.match_score), 3)
        clues["matchMargin"] = round(float(target_choice.match_margin), 3)
        clues["collisionCount"] = int(target_choice.collision_count)
        clues["matchAlias"] = target_choice.match_alias
    if is_non_location_label(target.name, target.kind, target.manual):
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["non_location_label"],
            clues=clues,
        )
    if not bool(getattr(target, "traffic_relevant", True)):
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["traffic_ineligible"],
            clues=clues,
        )
    if direction_text and normalise(direction_text) in {
        normalise(target.name),
        *[normalise(alias) for alias in target.aliases],
    }:
        direction_text = ""
    admin_areas, locality_codes, _locality_reason = _admin_filter(
        db,
        locality_text,
        evidence_norm,
        road_text,
        (from_text, to_text, near_text, landmark_text),
    )
    allowed_indices = _allowed_indices(target, locality_codes)
    if not allowed_indices:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["locality_mismatch"],
            clues=clues,
            admin_areas=admin_areas,
        )
    grounded = any(
        normalise(alias) and normalise(alias) in window_norm
        for alias in (target.aliases or (normalise(target.name),))
    )
    if not grounded and target_choice is not None:
        query = target_choice.match_query or target_choice.match_alias
        if query and target_choice.match_score >= 82.0:
            grounded = _grounded_phrase(query, window_norm)
    anchors_used = []
    from_anchor = (
        _resolve_anchor(
            db,
            from_text,
            target,
            locality_codes,
            prefer_road=True,
        )
        if from_text
        else None
    )
    to_anchor = (
        _resolve_anchor(
            db,
            to_text,
            target,
            locality_codes,
            prefer_road=True,
        )
        if to_text
        else None
    )
    near_anchor = None
    if near_text:
        near_anchor = _resolve_anchor(
            db,
            near_text,
            target,
            locality_codes,
            prefer_road=False,
        )
    landmark_anchor = None
    if landmark_text:
        landmark_anchor = _resolve_anchor(
            db,
            landmark_text,
            target,
            locality_codes,
            prefer_road=True,
        )
        if (
            landmark_anchor is None
            and from_anchor is None
            and to_anchor is None
        ):
            landmark_anchor = _resolve_anchor(
                db,
                landmark_text,
                target,
                locality_codes,
                prefer_road=False,
            )
    for anchor in (from_anchor, to_anchor, near_anchor, landmark_anchor):
        if anchor is not None and anchor.ambiguous:
            return _result_payload(
                accepted=False,
                resolved=None,
                reasons=["ambiguous_intersections"],
                clues=clues,
                ambiguity={
                    "ambiguous": True,
                    "reason": "ambiguous_intersections",
                    "intersectionIds": list(anchor.intersection_ids),
                },
                admin_areas=admin_areas,
            )
    for anchor in (from_anchor, to_anchor, near_anchor, landmark_anchor):
        if anchor is not None and anchor.label not in anchors_used:
            anchors_used.append(anchor.label)
    range_anchors = [anchor for anchor in (from_anchor, to_anchor) if anchor]
    single_anchors = []
    for anchor in (near_anchor, landmark_anchor):
        if anchor is None:
            continue
        if any(
            existing.label == anchor.label
            and existing.points == anchor.points
            for existing in single_anchors
        ):
            continue
        single_anchors.append(anchor)
    if not single_anchors and range_anchors:
        single_anchors = [range_anchors[0]]
    if (
        not locality_codes
        and from_anchor is None
        and to_anchor is None
        and not single_anchors
    ):
        scopes = {
            scope
            for index in allowed_indices
            for scope in (
                target.component_scopes[index]
                if index < len(getattr(target, "component_scopes", ()))
                else ()
            )
        }
        if len(scopes) > 1:
            return _result_payload(
                accepted=False,
                resolved=None,
                reasons=["ambiguous_components"],
                clues=clues,
                ambiguity={
                    "ambiguous": True,
                    "reason": "cross_scope_components",
                    "candidateCount": len(allowed_indices),
                    "scopeCount": len(scopes),
                },
                admin_areas=admin_areas,
            )
    direction_point = _resolve_direction_point(
        db,
        direction_text,
        target,
        locality_codes,
    )
    candidates: list[Candidate] = []
    if range_anchors:
        for index in allowed_indices:
            component = target.components[index]
            codes = target.admin_codes_for(index)
            projections = []
            valid = True
            for anchor in range_anchors:
                projection = _project_anchor(anchor, component)
                if projection is None or projection.distance > RANGE_ANCHOR_MAX_METERS:
                    valid = False
                    break
                projections.append((anchor, projection))
            if not valid:
                continue
            score = sum(projection.distance for _, projection in projections)
            if len(projections) == 2 and len(component) >= 2:
                first = projections[0][1]
                second = projections[1][1]
                if abs(first.along - second.along) <= MIN_SEGMENT_METERS:
                    point = (
                        (first.point[0] + second.point[0]) / 2.0,
                        (first.point[1] + second.point[1]) / 2.0,
                    )
                    precision = (
                        "intersection"
                        if projections[0][0].intersection
                        and projections[1][0].intersection
                        else "segment"
                    )
                else:
                    midpoint = (first.along + second.along) / 2.0
                    point = _point_at_distance(component, midpoint)
                    precision = "segment"
            else:
                projection = projections[0][1]
                anchor = projections[0][0]
                point = projection.point
                if anchor.intersection and projection.distance <= INTERSECTION_SNAP_METERS:
                    precision = "intersection"
                else:
                    precision = "near"
            candidates.append(Candidate(
                component_index=index,
                component=component,
                codes=codes,
                score=score,
                point=point,
                precision=precision,
                projection={
                    str(position): projection
                    for position, (_, projection) in enumerate(projections)
                },
            ))
    elif single_anchors:
        for index in allowed_indices:
            component = target.components[index]
            projections = []
            valid = True
            for anchor in single_anchors:
                projection = _project_anchor(anchor, component)
                if (
                    projection is None
                    or projection.distance > NEAR_ANCHOR_MAX_METERS
                ):
                    valid = False
                    break
                projections.append((anchor, projection))
            if not valid:
                continue
            score = sum(
                projection.distance for _, projection in projections
            )
            point = projections[0][1].point
            if all(
                anchor.intersection
                and projection.distance <= INTERSECTION_SNAP_METERS
                for anchor, projection in projections
            ):
                precision = "intersection"
            else:
                precision = "near"
            candidates.append(Candidate(
                component_index=index,
                component=component,
                codes=target.admin_codes_for(index),
                score=score,
                point=point,
                precision=precision,
                projection={
                    str(position): projection
                    for position, (_, projection) in enumerate(projections)
                },
            ))
    else:
        if direction_point is not None and len(allowed_indices) > 1:
            direction_candidates = []
            for index in allowed_indices:
                component = target.components[index]
                midpoint = _component_midpoint(component)
                distance = haversine_meters(
                    midpoint[0],
                    midpoint[1],
                    direction_point[0],
                    direction_point[1],
                )
                direction_candidates.append((distance, index, midpoint))
            direction_candidates.sort()
            if len(direction_candidates) > 1:
                best_distance, best_index, best_midpoint = direction_candidates[0]
                second_distance = direction_candidates[1][0]
                if second_distance - best_distance <= AMBIGUITY_SCORE_METERS:
                    return _result_payload(
                        accepted=False,
                        resolved=None,
                        reasons=["ambiguous_direction_components"],
                        clues=clues,
                        ambiguity={
                            "ambiguous": True,
                            "reason": "ambiguous_direction_components",
                            "candidateCount": len(direction_candidates),
                        },
                        admin_areas=admin_areas,
                    )
                component = target.components[best_index]
                if len(component) > 1 and _line_length(component) > UNANCHORED_ROAD_MAX_METERS:
                    return _result_payload(
                        accepted=False,
                        resolved=None,
                        reasons=["ambiguous_or_unanchored"],
                        clues=clues,
                        ambiguity={
                            "ambiguous": False,
                            "reason": "unanchored_long_road",
                            "candidateCount": len(allowed_indices),
                        },
                        admin_areas=admin_areas,
                    )
                precision = (
                    "intersection"
                    if target.kind == "junction"
                    else "direction"
                )
                candidates.append(Candidate(
                    component_index=best_index,
                    component=component,
                    codes=target.admin_codes_for(best_index),
                    score=best_distance,
                    point=best_midpoint,
                    precision=precision,
                    direction_distance=best_distance,
                ))
        elif direction_point is not None and len(allowed_indices) == 1:
            index = allowed_indices[0]
            component = target.components[index]
            if len(component) > 1 and _line_length(component) > UNANCHORED_ROAD_MAX_METERS:
                return _result_payload(
                    accepted=False,
                    resolved=None,
                    reasons=["ambiguous_or_unanchored"],
                    clues=clues,
                    ambiguity={
                        "ambiguous": False,
                        "reason": "unanchored_long_road",
                        "candidateCount": len(allowed_indices),
                    },
                    admin_areas=admin_areas,
                )
            midpoint = _component_midpoint(component)
            distance = haversine_meters(
                midpoint[0],
                midpoint[1],
                direction_point[0],
                direction_point[1],
            )
            candidates.append(Candidate(
                component_index=index,
                component=component,
                codes=target.admin_codes_for(index),
                score=distance,
                point=midpoint,
                precision=(
                    "intersection"
                    if target.kind == "junction"
                    else "direction"
                ),
                direction_distance=distance,
            ))
        else:
            for index in allowed_indices:
                component = target.components[index]
                is_point = len(component) <= 1
                span = _component_span(target)
                if not is_point and span > UNANCHORED_ROAD_MAX_METERS:
                    continue
                midpoint = _component_midpoint(component)
                precision = "component"
                if target.kind == "junction" or (is_point and len(allowed_indices) == 1 and target.kind in {"bridge", "tunnel"}):
                    precision = "intersection" if target.kind == "junction" else "component"
                candidates.append(Candidate(
                    component_index=index,
                    component=component,
                    codes=target.admin_codes_for(index),
                    score=0.0,
                    point=midpoint,
                    precision=precision,
                ))
    if not candidates and range_anchors:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["anchor_not_on_road"],
            clues=clues,
            admin_areas=admin_areas,
        )
    if not candidates and single_anchors:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["anchor_not_on_road"],
            clues=clues,
            admin_areas=admin_areas,
        )
    if not candidates:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=["ambiguous_or_unanchored"],
            clues=clues,
            ambiguity={
                "ambiguous": len(allowed_indices) > 1,
                "reason": "ambiguous_or_unanchored",
                "candidateCount": len(allowed_indices),
            },
            admin_areas=admin_areas,
        )
    if not locality_codes and candidates:
        candidate_scopes = {
            scope
            for candidate in candidates
            for scope in (
                target.component_scopes[candidate.component_index]
                if candidate.component_index < len(getattr(target, "component_scopes", ()))
                else ()
            )
        }
        if len(candidate_scopes) > 1:
            return _result_payload(
                accepted=False,
                resolved=None,
                reasons=["ambiguous_components"],
                clues=clues,
                ambiguity={
                    "ambiguous": True,
                    "reason": "cross_scope_components",
                    "candidateCount": len(candidates),
                    "scopeCount": len(candidate_scopes),
                },
                admin_areas=admin_areas,
            )
    best, ambiguous, reason = _select_candidate(candidates)
    if best is None or ambiguous:
        return _result_payload(
            accepted=False,
            resolved=None,
            reasons=[reason],
            clues=clues,
            ambiguity={
                "ambiguous": True,
                "reason": reason,
                "candidateCount": len(candidates),
            },
            admin_areas=admin_areas,
        )
    direction_used = bool(
        direction_text
        and best.precision == "direction"
        and not range_anchors
        and not single_anchors
    )
    resolved = _resolved_record(
        target,
        best,
        target.name,
        best.precision,
        anchors_used,
        direction_used=direction_used,
        grounded=grounded,
        match_method=target_choice.match_method if target_choice else "exact",
        match_score=target_choice.match_score if target_choice else 100.0,
        match_margin=target_choice.match_margin if target_choice else 100.0,
        collision_count=target_choice.collision_count if target_choice else 0,
        match_alias=target_choice.match_alias if target_choice else "",
        match_query=target_choice.match_query if target_choice else "",
    )
    if not grounded:
        resolved["grounded"] = False
    return _result_payload(
        accepted=True,
        resolved=resolved,
        reasons=[],
        clues=clues,
        ambiguity={
            "ambiguous": False,
            "candidateCount": len(candidates),
        },
        grounded=grounded,
        admin_areas=admin_areas,
    )


def resolve_incident(
    db: GazetteerDB,
    transcript: str,
    row: dict[str, Any],
) -> dict[str, Any]:
    return resolve_location(db, transcript, row)
