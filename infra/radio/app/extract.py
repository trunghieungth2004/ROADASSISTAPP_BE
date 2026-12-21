import os
import re
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .geocode import (
    COMPONENT_ANCHOR_MAX_METERS,
    GazetteerEntry,
    GazetteerMatch,
    haversine_meters,
    normalise,
)


def _phrases(*values: str) -> tuple[str, ...]:
    return tuple(normalise(value) for value in values)


TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "FLOOD": _phrases(
        "ngập",
        "ngập nước",
        "ngập sâu",
        "ngập lụt",
        "ngập úng",
        "ngập cục bộ",
        "ngập trên diện rộng",
        "ngập lút bánh",
        "ngập nửa bánh",
        "ngập nặng",
        "ngập nhẹ",
        "nước ngập",
        "đường ngập",
        "nước dâng",
        "nước tràn",
        "triều cường",
        "nước lớn",
        "lũ",
        "lụt",
    ),
    "ACCIDENT": _phrases(
        "tai nạn",
        "tai nạn giao thông",
        "va chạm",
        "va chạm liên hoàn",
        "va quẹt",
        "tông xe",
        "tông nhau",
        "tông trực diện",
        "tông vào đuôi",
        "tông vào",
        "đâm xe",
        "đâm vào",
        "húc vào",
        "lật xe",
        "xe lật",
        "lật nhào",
        "xe bị lật",
        "container lật",
        "xe khách lật",
        "xe máy ngã",
        "ngã xe",
        "té xe",
        "mất lái",
        "lao vào dải phân cách",
        "lao vào xe",
        "thương vong",
        "tử vong",
        "cấp cứu",
        "hư hỏng nặng",
        "container đứt đầu",
    ),
    "OBSTRUCTION": _phrases(
        "cây đổ",
        "cây gãy",
        "cây bật gốc",
        "cành cây gãy",
        "cây ngã",
        "vật cản",
        "vật liệu rơi",
        "đất đá sạt lở",
        "sạt lở đất",
        "sạt lở",
        "cống sập",
        "sập mái che",
        "cầu sập",
        "sập cầu",
        "cấm đường",
        "cấm lưu thông",
        "rào chắn",
        "nút thắt cổ chai",
        "thu hẹp lòng đường",
        "thu hẹp mặt đường",
        "phong tỏa",
        "chắn đường",
        "chắn ngang",
        "xe chết máy",
        "xe hỏng",
        "xe gặp sự cố",
        "xe tải gặp sự cố",
        "xe khách gặp sự cố",
        "sự cố giao thông",
        "sự cố trên đường",
        "hàng rơi",
        "đá rơi",
        "hố sụt",
        "ổ gà lớn",
    ),
}

CLEAR_KEYWORDS = _phrases(
    "đã hết",
    "đã hết ngập",
    "đã thông xe",
    "đã xử lý",
    "đã giải tỏa",
    "thông xe",
    "rút nước",
    "nước rút",
    "đã di dời",
    "giao thông ổn định trở lại",
)

CONGESTION_KEYWORDS = _phrases(
    "kẹt xe",
    "ùn tắc",
    "ùn tắc giao thông",
    "ùn ứ",
    "dồn ứ",
    "dồn ứ cục bộ",
    "ách tắc",
    "tắc đường",
    "kẹt cứng",
    "lưu thông chậm",
    "di chuyển chậm",
    "xe nối đuôi",
    "nối đuôi nhau",
    "xếp hàng dài",
    "nhích từng chút",
    "chen chúc",
    "mật độ phương tiện tăng cao",
    "lưu lượng xe tăng",
    "giao thông tê liệt",
)

TYPE_KEYWORDS["CONGESTION"] = CONGESTION_KEYWORDS

FLOOD_CONSEQUENCE_OBSTRUCTION = set(_phrases(
    "xe chết máy",
    "xe hỏng",
    "xe gặp sự cố",
    "xe tải gặp sự cố",
    "xe khách gặp sự cố",
))

ACCIDENT_SECONDARY_OBSTRUCTION = set(_phrases(
    "xe gặp sự cố",
    "xe tải gặp sự cố",
    "xe khách gặp sự cố",
    "sự cố giao thông",
    "sự cố trên đường",
    "chắn ngang",
))

EXCLUDED_FOLLOWERS = {
    normalise("ngập"): _phrases("ngừng"),
    normalise("tử vong"): _phrases("xoay"),
    normalise("phong tỏa"): _phrases("hiện trường"),
    normalise("tai nạn"): _phrases("lao động"),
}

SECTION_CUES = (
    "mở đầu bản tin",
    "chuyển sang",
    "cuối cùng là",
    "tiếp theo",
    "ngoài ra",
    "bên cạnh đó",
    "trong khi đó",
)

ADVISORY_CUES = (
    "quý thính giả",
    "quý vị",
    "người dân",
    "tài xế",
)

ROAD_CUES = _phrases(
    "tuyến đường",
    "trên đường",
    "đại lộ",
    "quốc lộ",
    "xa lộ",
    "tỉnh lộ",
    "huyện lộ",
)

GENERIC_ALIASES = set(_phrases(
    "giữa",
    "liên",
    "thanh",
    "đường",
    "trên",
    "hướng",
    "về",
    "qua",
    "từ",
    "đến",
    "khu vực",
    "nút giao",
    "ngã tư",
    "vòng xoay",
))

QUOTE_BOUNDARIES = (
    "hàng hơn",
    "lực lượng",
    "quý thính giả",
    "quý vị",
    "cảm ơn",
    "chuyển sang",
    "cuối cùng là",
    "ngoài ra",
    "đồng thời",
    "nội dung audio",
)


def _sections(transcript: str) -> list[str]:
    lower = transcript.lower()
    positions: set[int] = set()
    for cue in SECTION_CUES:
        start = lower.find(cue)
        while start != -1:
            positions.add(start)
            start = lower.find(cue, start + 1)
    if not positions:
        return [transcript]
    ordered = sorted(position for position in positions if position > 0)
    if not ordered:
        return [transcript]
    sections: list[str] = []
    start = 0
    for position in ordered:
        if position > start:
            sections.append(transcript[start:position].strip())
        start = position
    sections.append(transcript[start:].strip())
    return [section for section in sections if section]


def _without_advisory(text: str) -> str:
    lower = text.lower()
    positions = [
        position
        for position in (lower.find(cue) for cue in ADVISORY_CUES)
        if position > 0
        and _detected_types(normalise(text[:position]).split())
    ]
    if positions:
        return text[:min(positions)].strip()
    return text


def _phrase_positions(tokens: list[str], phrase: str) -> list[int]:
    words = phrase.split()
    if not words:
        return []
    return [
        index
        for index in range(len(tokens) - len(words) + 1)
        if tokens[index:index + len(words)] == words
    ]


def _keyword_positions(
    tokens: list[str],
    keywords: tuple[str, ...],
) -> list[tuple[int, str]]:
    positions: list[tuple[int, str]] = []
    for keyword in keywords:
        blocked = EXCLUDED_FOLLOWERS.get(keyword, ())
        for position in _phrase_positions(tokens, keyword):
            start = position + len(keyword.split())
            if any(
                tokens[start:start + len(phrase.split())] == phrase.split()
                for phrase in blocked
            ):
                continue
            positions.append((position, keyword))
    return positions


def _quote_for(
    transcript: str,
    keywords: tuple[str, ...],
    location: str | None = None,
    limit: int = 480,
) -> str:
    text = transcript.strip()
    if location:
        index = text.lower().find(location.lower())
        if index >= 0:
            start = max(0, index - 80)
            marked = False
            for marker in (". ", "! ", "? "):
                position = text.rfind(marker, 0, index)
                if position >= 0 and index - position < 200:
                    start = position + len(marker)
                    marked = True
            if not marked and index < 200:
                start = 0
            if start > 0 and text[start - 1] not in " \t.!?,;:":
                boundary = text.find(" ", start)
                if 0 <= boundary < index:
                    start = boundary + 1
            end = min(len(text), start + limit)
            lower = text.lower()
            matches = [
                lower.find(phrase, max(start + 80, index))
                for phrase in QUOTE_BOUNDARIES
            ]
            matches = [
                position for position in matches
                if max(start + 80, index) <= position < end
            ]
            if matches:
                end = min(matches)
            if end < len(text):
                boundary = text.rfind(" ", 0, end)
                if boundary > start:
                    end = boundary
            quote = text[start:end].strip()
            for prefix in (
                "mở đầu bản tin là",
                "mở đầu bản tin",
                "bản tin là",
                "chuyển sang",
                "cuối cùng là",
            ):
                if quote.lower().startswith(prefix):
                    quote = quote[len(prefix):].lstrip(" :,-")
            return quote
    return text[:limit].strip()


def _confidence_for(match: GazetteerMatch | None, cleared: bool) -> float:
    if match is None:
        return 0.55
    base = 0.88 + min(match.score, 24.0) / 200.0
    if cleared:
        base += 0.02
    return min(base, 0.98)


def _congestion_severity(transcript: str) -> str:
    tokens = normalise(transcript).split()
    if _keyword_positions(
        tokens,
        _phrases("kẹt cứng", "tắc đường", "giao thông tê liệt"),
    ):
        return "HIGH"
    if _keyword_positions(
        tokens,
        _phrases("lưu thông chậm", "di chuyển chậm", "xe nối đuôi"),
    ):
        return "LOW"
    return "MEDIUM"


def _alias_core(alias: str) -> str:
    for prefix in (
        "tuyen duong",
        "dai lo",
        "quoc lo",
        "xa lo",
        "tinh lo",
        "huyen lo",
        "duong",
        "pho",
    ):
        if alias.startswith(f"{prefix} "):
            return alias[len(prefix) + 1:]
    return alias


def _primary_candidates(
    tokens: list[str],
    matches: list[GazetteerMatch],
) -> list[GazetteerMatch]:
    cue_ends: list[tuple[int, int]] = []
    for cue in ROAD_CUES:
        for position in _phrase_positions(tokens, cue):
            cue_ends.append((position, position + len(cue.split())))
    if not cue_ends:
        return []
    first_cue = min(position for position, _ in cue_ends)
    ranked: list[tuple[int, int, int, GazetteerMatch]] = []
    for match in matches:
        positions = _match_positions(tokens, match)
        name = normalise(match.entry.name)
        core = _alias_core(match.alias)
        if core not in name and name not in core:
            continue
        offset = len(match.alias.split()) - len(core.split())
        for position in positions:
            effective = position + offset
            for cue_start, cue_end in cue_ends:
                if cue_start != first_cue:
                    continue
                if cue_end <= effective <= cue_end + 3:
                    ranked.append(
                        (
                            effective - cue_end,
                            -len(core),
                            cue_start,
                            match,
                        )
                    )
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    selected: list[GazetteerMatch] = []
    seen: set[str] = set()
    for _, _, _, match in ranked:
        if match.entry.name in seen:
            continue
        seen.add(match.entry.name)
        selected.append(match)
        if len(selected) == 5:
            break
    return selected


def _nearby_matches(
    transcript: str,
    matches: list[GazetteerMatch],
    keywords: tuple[str, ...],
    limit: int = 3,
) -> list[GazetteerMatch]:
    tokens = normalise(transcript).split()
    keyword_positions = [
        position for position, _ in _keyword_positions(tokens, keywords)
    ]
    if not keyword_positions:
        return []
    ranked: list[tuple[int, float, GazetteerMatch]] = []
    for match in matches:
        if match.alias in GENERIC_ALIASES:
            continue
        positions = _phrase_positions(tokens, match.alias)
        if not positions:
            continue
        distance = min(
            abs(position - keyword)
            for position in positions
            for keyword in keyword_positions
        )
        if distance > 30:
            continue
        ranked.append((distance, -match.score, match))
    ranked.sort(key=lambda item: (item[0], item[1]))
    if not ranked:
        return []
    best = ranked[0][0]
    selected = [
        match for distance, _, match in ranked if distance <= best + 5
    ]
    return usable_matches(selected, limit)


def _prefer_canonical(
    matches: list[GazetteerMatch],
) -> list[GazetteerMatch]:
    grouped: dict[str, GazetteerMatch] = {}
    for match in matches:
        current = grouped.get(match.alias)
        if current is None:
            grouped[match.alias] = match
            continue
        canonical = normalise(match.entry.name) == match.alias
        current_canonical = normalise(current.entry.name) == current.alias
        if canonical and not current_canonical:
            grouped[match.alias] = match
        elif canonical == current_canonical and match.score > current.score:
            grouped[match.alias] = match
    return list(grouped.values())


def usable_matches(
    matches: list[GazetteerMatch],
    limit: int = 3,
) -> list[GazetteerMatch]:
    from .validation import is_non_location_label

    matches = _prefer_canonical(matches)
    selected: list[GazetteerMatch] = []
    seen_aliases: set[str] = set()
    for match in matches:
        if is_non_location_label(
            match.entry.name,
            match.entry.kind,
            match.entry.manual,
        ):
            continue
        covered = any(
            match.alias != other.alias
            and match.score < other.score
            and f" {match.alias} " in f" {other.alias} "
            and haversine_meters(
                match.entry.lat,
                match.entry.lng,
                other.entry.lat,
                other.entry.lng,
            ) < 500
            for other in matches
        )
        if covered or match.alias in seen_aliases:
            continue
        seen_aliases.add(match.alias)
        selected.append(match)
    return selected[:limit]


def _cleared_for(transcript: str, keywords: tuple[str, ...]) -> bool:
    for sentence in re.split(r"(?<=[.!?])\s+", transcript):
        tokens = normalise(sentence).split()
        if _keyword_positions(tokens, keywords) and _keyword_positions(
            tokens,
            CLEAR_KEYWORDS,
        ):
            return True
    return False


def _detected_types(
    tokens: list[str],
) -> dict[str, list[tuple[int, str]]]:
    detected: dict[str, list[tuple[int, str]]] = {}
    for hazard_type, keywords in TYPE_KEYWORDS.items():
        hits = _keyword_positions(tokens, keywords)
        if hits:
            detected[hazard_type] = hits
    if "FLOOD" in detected and "OBSTRUCTION" in detected:
        obstruction = detected["OBSTRUCTION"]
        if all(keyword in FLOOD_CONSEQUENCE_OBSTRUCTION
               for _, keyword in obstruction):
            del detected["OBSTRUCTION"]
    if "ACCIDENT" in detected and "OBSTRUCTION" in detected:
        obstruction = detected["OBSTRUCTION"]
        if all(keyword in ACCIDENT_SECONDARY_OBSTRUCTION
               for _, keyword in obstruction):
            del detected["OBSTRUCTION"]
    if "CONGESTION" in detected and any(
        hazard in detected
        for hazard in ("FLOOD", "ACCIDENT", "OBSTRUCTION")
    ):
        del detected["CONGESTION"]
    return detected


def _match_positions(
    tokens: list[str],
    match: GazetteerMatch,
) -> list[int]:
    return _phrase_positions(tokens, match.alias)


@dataclass(frozen=True)
class _Anchor:
    match: GazetteerMatch
    lat: float
    lng: float


def _nearest_pair(
    primary: GazetteerEntry,
    anchor: GazetteerEntry,
) -> tuple[float, tuple[float, float]]:
    best_distance = float("inf")
    best_point = (anchor.lat, anchor.lng)
    anchor_points = anchor.points
    primary_points = primary.points
    for anchor_point in anchor_points:
        for primary_point in primary_points:
            distance = haversine_meters(
                primary_point[0],
                primary_point[1],
                anchor_point[0],
                anchor_point[1],
            )
            if distance < best_distance:
                best_distance = distance
                best_point = anchor_point
    return best_distance, best_point


def _anchor_matches(
    tokens: list[str],
    matches: list[GazetteerMatch],
    primary: GazetteerMatch,
    hazard_positions: list[int],
) -> list[_Anchor]:
    primary_positions = _match_positions(tokens, primary)
    if not primary_positions:
        return []
    anchors: list[tuple[float, _Anchor]] = []
    for match in matches:
        if match.entry.name == primary.entry.name:
            continue
        if (
            match.alias == primary.alias
            or match.alias in primary.alias
            or primary.alias in match.alias
        ):
            continue
        core = _alias_core(match.alias)
        name = normalise(match.entry.name)
        if core not in name and name not in core:
            continue
        positions = _match_positions(tokens, match)
        if not positions:
            continue
        distance = min(
            abs(position - reference)
            for position in positions
            for reference in (*primary_positions, *hazard_positions)
        )
        if distance > 80:
            continue
        nearest, point = _nearest_pair(primary.entry, match.entry)
        if nearest > 1500:
            continue
        anchors.append(
            (
                nearest,
                _Anchor(match=match, lat=point[0], lng=point[1]),
            )
        )
    anchors.sort(key=lambda item: item[0])
    names = [normalise(anchor.match.entry.name) for _, anchor in anchors]
    selected: list[_Anchor] = []
    seen: set[str] = set()
    for _, anchor in anchors:
        name = normalise(anchor.match.entry.name)
        if any(
            name != other
            and f" {name} " in f" {other} "
            for other in names
        ):
            continue
        if anchor.match.entry.name in seen:
            continue
        seen.add(anchor.match.entry.name)
        selected.append(anchor)
        if len(selected) == 2:
            break
    return selected


WEAK_ANCHOR_KINDS = {
    "district",
    "hamlet",
    "neighbourhood",
    "place",
    "quarter",
    "suburb",
    "village",
    "ward",
}
GENERIC_ANCHOR_KINDS = {
    "bridge",
    "junction",
    "road",
    "tunnel",
}


def _strong_anchors(anchors: list[_Anchor]) -> bool:
    return any(
        anchor.match.entry.kind not in WEAK_ANCHOR_KINDS
        and not anchor.match.entry.generic
        for anchor in anchors
    )


def _generic_anchors(anchors: list[_Anchor]) -> bool:
    return any(
        anchor.match.entry.kind in GENERIC_ANCHOR_KINDS
        and not anchor.match.entry.generic
        for anchor in anchors
    )


def _needs_context(
    primary: GazetteerMatch,
    anchors: list[_Anchor],
) -> bool:
    if not primary.entry.ambiguous and not primary.entry.generic:
        return False
    if not anchors:
        return True
    if primary.entry.generic:
        return not _generic_anchors(anchors)
    return not _strong_anchors(anchors)



def _entry_point(
    primary: GazetteerMatch,
    anchors: list[_Anchor],
) -> tuple[float, float] | tuple[None, None]:
    if _needs_context(primary, anchors):
        return None, None
    if primary.entry.point_count() <= 1 or not anchors:
        if primary.entry.ambiguous or primary.entry.generic:
            return None, None
        return primary.entry.lat, primary.entry.lng
    anchor_points = [(anchor.lat, anchor.lng) for anchor in anchors]
    component_scopes = getattr(primary.entry, "component_scopes", ())
    if component_scopes:
        valid_scopes = {
            scope
            for index, component in enumerate(primary.entry.components)
            if index < len(component_scopes)
            and any(
                haversine_meters(point[0], point[1], anchor[0], anchor[1])
                <= COMPONENT_ANCHOR_MAX_METERS
                for point in component
                for anchor in anchor_points
            )
            for scope in component_scopes[index]
        }
        if len(valid_scopes) > 1:
            return None, None
    components = [
        component
        for component in primary.entry.components
        if len(component) >= 2
    ]
    points = primary.entry.points
    if len(components) > 1:
        points = min(
            components,
            key=lambda component: sum(
                min(
                    haversine_meters(
                        point[0],
                        point[1],
                        anchor[0],
                        anchor[1],
                    )
                    for point in component
                )
                for anchor in anchor_points
            ),
        )
    point = min(
        points,
        key=lambda candidate: sum(
            haversine_meters(
                candidate[0],
                candidate[1],
                anchor[0],
                anchor[1],
            )
            for anchor in anchor_points
        ),
    )
    anchor_distance = min(
        haversine_meters(point[0], point[1], anchor[0], anchor[1])
        for anchor in anchor_points
    )
    if (
        primary.entry.ambiguous
        or primary.entry.generic
        or len(components) > 1
    ) and anchor_distance > COMPONENT_ANCHOR_MAX_METERS:
        return None, None
    return point[0], point[1]


def _resolve_candidate(
    tokens: list[str],
    matches: list[GazetteerMatch],
    candidates: list[GazetteerMatch],
    hazard_positions: list[int],
) -> tuple[GazetteerMatch, list[GazetteerMatch]]:
    best: GazetteerMatch | None = None
    best_anchors: list[_Anchor] = []
    best_key: tuple[float, ...] | None = None
    for match in candidates:
        anchors = _anchor_matches(
            tokens,
            matches,
            match,
            hazard_positions,
        )
        positions = _match_positions(tokens, match)
        hazard_distance = min(
            abs(position - hazard)
            for position in positions
            for hazard in hazard_positions
        ) if positions and hazard_positions else 0.0
        core = _alias_core(match.alias)
        canonical = 0 if normalise(match.entry.name) == core else 1
        if anchors:
            point = _entry_point(match, anchors)
            anchor_distance = (
                min(
                    haversine_meters(
                        point[0],
                        point[1],
                        anchor.lat,
                        anchor.lng,
                    )
                    for anchor in anchors
                )
                if point[0] is not None
                else float("inf")
            )
            key = (
                0,
                -len(core),
                canonical,
                (
                    round(anchor_distance / 250)
                    if point[0] is not None
                    else float("inf")
                ),
                hazard_distance,
            )
        else:
            key = (
                1,
                -len(core),
                canonical,
                hazard_distance,
                -match.score,
            )
        if best_key is None or key < best_key:
            best = match
            best_anchors = anchors
            best_key = key
    return best or candidates[0], best_anchors


def rules_extract(
    transcript: str,
    matches: list[GazetteerMatch],
    resolve_fn=None,
) -> list[dict[str, Any]]:
    tokens = normalise(transcript).split()
    detected = _detected_types(tokens)
    incidents: list[dict[str, Any]] = []
    for hazard_type, keywords in TYPE_KEYWORDS.items():
        if hazard_type not in detected:
            continue
        cleared = _cleared_for(transcript, keywords)
        candidates = _primary_candidates(tokens, matches)
        if not candidates:
            candidates = _nearby_matches(transcript, matches, keywords, 3)
        if not candidates:
            if hazard_type == "CONGESTION":
                continue
            quote = _quote_for(transcript, keywords)
            entry = {
                "type": hazard_type,
                "location_text": None,
                "matched_label": None,
                "lat": None,
                "lng": None,
                "kind": None,
                "confidence": 0.55,
                "cleared": cleared,
                "quote": quote,
            }
            if hazard_type == "CONGESTION":
                entry["severity"] = _congestion_severity(transcript)
            incidents.append(entry)
            continue
        hazard_positions = [
            position for position, _ in _keyword_positions(tokens, keywords)
        ]
        if resolve_fn is not None:
            from .resolver import parse_deterministic_clues

            deterministic = parse_deterministic_clues(transcript)
            resolved_payload = None
            resolved_match = None
            for candidate in candidates:
                row: dict[str, Any] = {
                    "type": hazard_type,
                    "roadText": candidate.entry.name,
                }
                quote = _quote_for(
                    transcript,
                    keywords,
                    candidate.entry.name,
                )
                row["evidenceQuote"] = quote
                for clue_key, clue_value in {
                    "fromText": deterministic.get("from_text"),
                    "toText": deterministic.get("to_text"),
                    "nearText": deterministic.get("near_text"),
                    "directionText": deterministic.get("direction_text"),
                    "landmarkText": deterministic.get("near_text"),
                    "localityText": deterministic.get("locality_text"),
                }.items():
                    if clue_value:
                        row[clue_key] = clue_value
                result = resolve_fn(transcript, row)
                if (
                    result.get("accepted")
                    and result.get("resolved")
                    and result.get("grounded", True)
                ):
                    resolved_payload = result["resolved"]
                    resolved_match = candidate
                    break
            if resolved_payload is None or resolved_match is None:
                continue
            entry = {
                "type": hazard_type,
                "location_text": resolved_payload.get("label"),
                "matched_label": resolved_payload.get("label"),
                "lat": resolved_payload.get("lat"),
                "lng": resolved_payload.get("lng"),
                "kind": resolved_payload.get("kind"),
                "confidence": _confidence_for(resolved_match, cleared),
                "cleared": cleared,
                "quote": row.get("evidenceQuote"),
                "locationPrecision": resolved_payload.get(
                    "locationPrecision"
                ),
                "segmentId": resolved_payload.get("segmentId"),
                "entityId": resolved_payload.get("entityId"),
                "componentId": resolved_payload.get("componentId"),
                "trafficRelevant": resolved_payload.get("trafficRelevant"),
            }
            if hazard_type == "CONGESTION":
                entry["severity"] = _congestion_severity(transcript)
            incidents.append(entry)
            continue
        match, anchors = _resolve_candidate(
            tokens,
            matches,
            candidates,
            hazard_positions,
        )
        lat, lng = _entry_point(match, anchors)
        quote = _quote_for(transcript, keywords, match.entry.name)
        entry = {
            "type": hazard_type,
            "location_text": match.entry.name,
            "matched_label": match.entry.name,
            "lat": lat,
            "lng": lng,
            "kind": match.entry.kind,
            "confidence": _confidence_for(match, cleared),
            "cleared": cleared,
            "quote": quote,
        }
        if hazard_type == "CONGESTION":
            entry["severity"] = _congestion_severity(transcript)
        incidents.append(entry)
    return incidents


class Extractor:
    def __init__(self, settings: Settings, gazetteer: Any):
        self.settings = settings
        self.gazetteer = gazetteer

    def extract(
        self,
        transcript: str,
        source: dict[str, Any] | None = None,
        timing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .geodb import GazetteerDB

        matches = self.gazetteer.match(transcript)
        tokens = normalise(transcript).split()
        congestion = bool(_keyword_positions(tokens, CONGESTION_KEYWORDS))
        incidents: list[dict[str, Any]] = []
        resolve_fn = None
        if isinstance(self.gazetteer, GazetteerDB):
            from .resolver import resolve_location

            def resolve_fn(section: str, row: dict[str, Any]):
                return resolve_location(self.gazetteer, section, row)

        for section in _sections(transcript):
            section = _without_advisory(section)
            if not section or not _detected_types(normalise(section).split()):
                continue
            section_matches = self.gazetteer.match(section, limit=60)
            incidents.extend(
                rules_extract(
                    section,
                    section_matches,
                    resolve_fn=resolve_fn,
                )
            )
        unique: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for incident in incidents:
            key = (
                incident["type"],
                str(incident.get("matched_label") or incident.get("location_text")),
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(incident)
        return {
            "text": transcript,
            "incidents": unique,
            "matches": [match.entry.name for match in matches],
            "congestion": congestion,
            "engine": "rules" if unique else "none",
            "timing": timing or {},
        }

    def health(self) -> dict[str, Any]:
        return {"engine": "rules"}
