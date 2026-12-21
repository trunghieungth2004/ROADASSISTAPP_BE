import glob
import json
import logging
import os
import re
import threading
import unicodedata
from collections import Counter, deque
from datetime import datetime, timezone
from typing import Any

from .config import Settings
from .geocode import HCMC_BOUNDS, boundary_path_for, haversine_meters, load_hcmc_boundary
from .validation import (
    is_non_location_label,
    outside_region_cue,
    structural_quarantine_reason,
)


LOGGER = logging.getLogger("radio.incidents")


PUBLISHABLE_TYPES = {"ACCIDENT", "FLOOD", "OBSTRUCTION", "CONGESTION"}
DEDUPE_MS = {
    "ACCIDENT": 45 * 60 * 1000,
    "FLOOD": 6 * 60 * 60 * 1000,
    "OBSTRUCTION": 90 * 60 * 1000,
    "CONGESTION": 45 * 60 * 1000,
}
DEDUPE_METERS = {
    "ACCIDENT": 300,
    "FLOOD": 500,
    "OBSTRUCTION": 300,
    "CONGESTION": 300,
}
CORRIDOR_METERS = {
    "ACCIDENT": 1500,
    "FLOOD": 5000,
    "OBSTRUCTION": 5000,
    "CONGESTION": 2000,
}
QUOTE_SIMILARITY = 0.6
QUOTE_CLUSTER_METERS = 3000
CORRIDOR_SIMILARITY = 0.3
CROSS_TYPE_TYPES = {"ACCIDENT", "OBSTRUCTION", "FLOOD"}
HAZARD_QUOTE_MS = 5 * 60 * 1000
WATCH_MIN_CONFIDENCE = 0.8
WATCH_TTL_HOURS = 24
WATCH_CLUSTER_MS = 45 * 60 * 1000
SUPPORTING_WINDOW_MS = 45 * 60 * 1000
STRONG_WORDING = (
    "ket xe",
    "un tac",
    "don u",
    "ngap",
    "va cham",
    "va quet",
    "lat xe",
    "can tro giao thong",
    "chan duong",
    "rao chan",
)


def _normalise(value: str) -> str:
    text = (value or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        character
        for character in text
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _quote_similarity(left: str, right: str) -> float:
    first = set(_normalise(left).split())
    second = set(_normalise(right).split())
    if not first or not second:
        return 0.0
    return len(first & second) / min(len(first), len(second))


GENERIC_KINDS = {
    "ward",
    "generic",
    "place",
    "admin_area",
    "locality",
    "neighbourhood",
    "city",
    "district",
    "region",
}


def _in_hcmc(lat, lng) -> bool:
    if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
        return False
    south, west, north, east = HCMC_BOUNDS
    return south <= lat <= north and west <= lng <= east


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def load_overrides(path: str) -> dict[int, dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    overrides: dict[int, dict] = {}
    for key, value in raw.items():
        try:
            seq = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            overrides[seq] = value
    return overrides


def grouped(records: list[dict]) -> list[dict]:
    return [
        record
        for record in records
        if record.get("duplicateOf") is None
        and record.get("candidateState") != "stale"
    ]


def summarise(records: list[dict]) -> dict:
    states = Counter(
        str(record.get("candidateState") or "unknown")
        for record in records
    )
    return {
        "raw": len(records),
        "confirmed": states["confirmed"],
        "candidates": sum(
            1 for record in records
            if not record.get("publishable")
            and record.get("duplicateOf") is None
            and record.get("candidateState") != "stale"
        ),
        "duplicates": sum(
            1 for record in records
            if record.get("duplicateOf") is not None
        ),
        "watch": states["watch"],
        "watchHigh": sum(
            1 for record in records
            if record.get("candidateState") == "watch"
            and record.get("watchPriority") == "high"
        ),
        "stale": states["stale"],
        "supporting": states["supporting"],
        "cleared": states["cleared"],
        "outOfScope": states["out_of_scope"],
        "rejected": states["rejected"],
        "quarantined": states["quarantined"],
    }


class IncidentStore:
    def __init__(
        self,
        settings: Settings,
        max_records: int = 2000,
        ward_names: set[str] | None = None,
        overrides: dict[int, dict] | None = None,
        cluster_max_diameter_meters: float | None = None,
    ):
        self.settings = settings
        if cluster_max_diameter_meters is None:
            try:
                cluster_max_diameter_meters = float(
                    os.getenv("RADIO_CLUSTER_DIAMETER_METERS", "1500")
                )
            except ValueError:
                cluster_max_diameter_meters = 1500.0
        self.max_cluster_diameter = max(
            100.0,
            float(cluster_max_diameter_meters),
        )
        self.path = os.path.join(settings.data_dir, "incidents.jsonl")
        self._records: deque[dict] = deque(maxlen=max(100, max_records))
        self._lock = threading.Lock()
        self._seq = 0
        self.ward_names = ward_names or set()
        self.overrides = overrides or {}
        self.overrides_path = os.path.join(
            settings.data_dir,
            "location-overrides.json",
        )
        self._overrides_mtime = self._overrides_file_mtime()
        self.on_change = None
        boundary_path = boundary_path_for(settings.gazetteer_path)
        self.boundary = load_hcmc_boundary(boundary_path)
        self._load()
        if not self._records:
            self._backfill()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                rows = []
                for line in handle:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
                for row in rows[-self._records.maxlen:]:
                    self._seq = max(self._seq, int(row.get("seq", 0)))
                    self._apply_override(row)
                    self._enrich(row)
                    self._records.append(row)
        except OSError:
            pass
        self._refresh_states()

    def _apply_override(self, record: dict) -> None:
        try:
            seq = int(record.get("seq") or 0)
        except (TypeError, ValueError):
            return
        override = self.overrides.get(seq)
        if not override:
            return
        action = str(override.get("action") or "").strip().lower()
        if not action:
            return
        record["overrideAction"] = action
        record["overrideReason"] = override.get("reason")
        if action == "relocate":
            record.pop("overrideReject", None)
            record["lat"] = override.get("lat")
            record["lng"] = override.get("lng")
            if override.get("label"):
                record["matchedLabel"] = override["label"]
            if override.get("kind"):
                record["kind"] = override["kind"]
            record["locationPrecision"] = (
                override.get("precision")
                or record.get("locationPrecision")
                or "regeocoded"
            )
        elif action == "reject":
            record["overrideReject"] = True
        elif action == "keep":
            record.pop("overrideReject", None)
            if override.get("precision"):
                record["locationPrecision"] = override["precision"]

    def _overrides_file_mtime(self) -> float | None:
        try:
            return os.path.getmtime(self.overrides_path)
        except OSError:
            return None

    def reload(self) -> None:
        with self._lock:
            self._records.clear()
            self._seq = 0
            self._load()
            if not self._records:
                self._backfill()

    def reload_overrides_if_changed(self) -> bool:
        stamp = self._overrides_file_mtime()
        if stamp == self._overrides_mtime:
            return False
        self.overrides = load_overrides(self.overrides_path)
        self.reload()
        self._overrides_mtime = stamp
        return True

    def _label_quality(self, label: str, kind: str = "") -> str:
        if kind in GENERIC_KINDS:
            return "generic"
        if is_non_location_label(label, kind):
            return "generic"
        normalised = _normalise(label)
        if normalised in {"vong xoay", "vanh dai", "duong dan sinh"}:
            return "generic"
        if normalised.startswith("xa lo "):
            return "specific"
        if normalised == "pham van" or re.match(
            r"^(phuong|xa|hem|kiet|duong trung tam|kenh)\b",
            normalised,
        ):
            return "generic"
        return "specific"

    def _out_of_scope(self, record: dict) -> bool:
        return not self._in_hcmc(record.get("lat"), record.get("lng"))

    def _in_hcmc(self, lat, lng) -> bool:
        if self.boundary is not None:
            if not isinstance(lat, (int, float)):
                return False
            if not isinstance(lng, (int, float)):
                return False
            return self.boundary.contains(float(lat), float(lng))
        if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
            return False
        south, west, north, east = HCMC_BOUNDS
        return south <= lat <= north and west <= lng <= east

    @staticmethod
    def _distance(left: dict, right: dict) -> float | None:
        try:
            return haversine_meters(
                float(left.get("lat")),
                float(left.get("lng")),
                float(right.get("lat")),
                float(right.get("lng")),
            )
        except (TypeError, ValueError):
            return None

    def _cluster_members(self, prior: dict) -> list[dict]:
        root_seq = prior.get("duplicateOf")
        if root_seq is None:
            root_seq = prior.get("seq")
        cluster_id = prior.get("clusterId")
        members: list[dict] = []
        seen: set[int] = set()
        for record in self._records:
            if record is prior:
                continue
            match = False
            if root_seq is not None and (
                record.get("seq") == root_seq
                or record.get("duplicateOf") == root_seq
            ):
                match = True
            if (
                not match
                and cluster_id
                and record.get("clusterId") == cluster_id
            ):
                match = True
            if not match:
                continue
            seq = int(record.get("seq") or 0)
            if seq in seen:
                continue
            seen.add(seq)
            members.append(record)
        members.append(prior)
        return members

    def _cluster_fits(self, record: dict, prior: dict) -> bool:
        members = self._cluster_members(prior)
        for member in members:
            if member is record:
                continue
            distance = self._distance(record, member)
            if distance is not None and distance > self.max_cluster_diameter:
                return False
        coordinates = [
            (member.get("lat"), member.get("lng"))
            for member in members
            if isinstance(member.get("lat"), (int, float))
            and isinstance(member.get("lng"), (int, float))
        ]
        if isinstance(record.get("lat"), (int, float)) and isinstance(
            record.get("lng"),
            (int, float),
        ):
            coordinates.append((record.get("lat"), record.get("lng")))
        for index, (lat, lng) in enumerate(coordinates):
            for other_lat, other_lng in coordinates[index + 1:]:
                distance = haversine_meters(
                    float(lat),
                    float(lng),
                    float(other_lat),
                    float(other_lng),
                )
                if distance > self.max_cluster_diameter:
                    return False
        return True

    @staticmethod
    def _identity(record: dict) -> tuple[str, str]:
        return (
            str(record.get("entityId") or "").strip(),
            str(record.get("componentId") or "").strip(),
        )

    @classmethod
    def _has_structural_identity(cls, record: dict) -> bool:
        entity_id, component_id = cls._identity(record)
        return bool(entity_id or component_id)

    @classmethod
    def _same_entity(cls, left: dict, right: dict) -> bool:
        left_entity, left_component = cls._identity(left)
        right_entity, right_component = cls._identity(right)
        if left_component and right_component:
            return left_component == right_component
        if left_entity and right_entity:
            return left_entity == right_entity
        left_label = _normalise(str(left.get("matchedLabel") or ""))
        right_label = _normalise(str(right.get("matchedLabel") or ""))
        if not left_label or not right_label:
            return False
        return (
            left_label == right_label
            or left_label in right_label
            or right_label in left_label
        )

    def _cluster_match(self, record: dict, prior: dict) -> bool:
        if not self._pair_match(record, prior):
            return False
        return self._cluster_fits(record, prior)

    def _pair_match(self, record: dict, prior: dict) -> bool:
        incident_type = str(record.get("type") or "").upper()
        prior_type = str(prior.get("type") or "").upper()
        hazard = (
            incident_type != prior_type
            and {incident_type, prior_type} <= CROSS_TYPE_TYPES
        )
        if incident_type != prior_type and not hazard:
            return False
        moment = _moment(record.get("ts"))
        previous = _moment(prior.get("ts"))
        if moment is None or previous is None:
            return False
        age = (moment - previous).total_seconds() * 1000
        window = max(
            DEDUPE_MS.get(incident_type, 0),
            DEDUPE_MS.get(prior_type, 0),
        )
        if age < 0 or age > window:
            return False
        similarity = _quote_similarity(
            str(record.get("quote") or ""),
            str(prior.get("quote") or ""),
        )
        both_structural = (
            self._has_structural_identity(record)
            and self._has_structural_identity(prior)
        )
        same_entity = self._same_entity(record, prior)
        if (
            not both_structural
            and record.get("segment")
            and record.get("segment") == prior.get("segment")
            and _normalise(str(record.get("matchedLabel") or ""))
            != _normalise(str(prior.get("matchedLabel") or ""))
        ):
            return False
        if hazard and age <= HAZARD_QUOTE_MS and similarity >= QUOTE_SIMILARITY:
            return True
        if both_structural and not same_entity:
            return False
        segment = str(record.get("segmentId") or "")
        prior_segment = str(prior.get("segmentId") or "")
        if segment and segment == prior_segment:
            return True
        try:
            distance = haversine_meters(
                float(record.get("lat")),
                float(record.get("lng")),
                float(prior.get("lat")),
                float(prior.get("lng")),
            )
        except (TypeError, ValueError):
            return False
        if distance <= DEDUPE_METERS.get(incident_type, 0):
            return True
        if (
            hazard and
            distance <= QUOTE_CLUSTER_METERS and
            similarity >= QUOTE_SIMILARITY
        ):
            return True
        if not same_entity:
            return False
        if (
            incident_type == "CONGESTION" and
            distance <= 1000 and
            similarity >= QUOTE_SIMILARITY
        ):
            return True
        if incident_type != prior_type and similarity < CORRIDOR_SIMILARITY:
            return False
        corridor = CORRIDOR_METERS.get(incident_type, CORRIDOR_METERS["ACCIDENT"])
        if distance > corridor:
            return False
        return distance <= 1500 or similarity >= CORRIDOR_SIMILARITY

    def _supporting_match(self, record: dict, confirmed: list[dict]) -> dict | None:
        if not self._has_structural_identity(record):
            label = _normalise(str(record.get("matchedLabel") or ""))
            if not label:
                return None
        moment = _moment(record.get("ts"))
        if moment is None:
            return None
        for prior in confirmed:
            if prior.get("seq") == record.get("seq"):
                continue
            if str(prior.get("type") or "").upper() != str(
                record.get("type") or ""
            ).upper():
                continue
            if not self._same_entity(record, prior):
                continue
            previous = _moment(prior.get("ts"))
            if previous is None:
                continue
            if abs((moment - previous).total_seconds() * 1000) <= (
                SUPPORTING_WINDOW_MS
            ):
                return prior
        return None

    def _state_for(
        self,
        record: dict,
        confirmed: list[dict] | None = None,
    ) -> tuple[str, str]:
        if record.get("cleared"):
            return "cleared", "incident marked cleared"
        if record.get("outOfScope"):
            return "out_of_scope", "location outside HCMC scope"
        if record.get("overrideReject"):
            reason = str(record.get("overrideReason") or "").strip()
            return "rejected", reason or "manual location review"
        if record.get("outsideRegionCue"):
            cue = str(record.get("outsideRegionCue"))
            return "rejected", f"outside-region quote cue: {cue}"
        if record.get("duplicateOf") is not None:
            return "duplicate", f"duplicate of #{record.get('duplicateOf')}"
        quarantine_reason = record.get("backfillQuarantineReason") or record.get("quarantineReason")
        if quarantine_reason:
            return "quarantined", f"structural gate: {quarantine_reason}"
        if record.get("locationQuality") == "generic":
            return "rejected", "generic location label"
        if record.get("publishable"):
            return "confirmed", "passes publishability checks"
        confidence = float(record.get("confidence") or 0)
        if confidence < WATCH_MIN_CONFIDENCE:
            return "rejected", f"confidence {confidence:.2f} below watch floor"
        supporting = self._supporting_match(
            record,
            confirmed if confirmed is not None else self._confirmed_records(),
        )
        if supporting is not None:
            return "supporting", f"supports confirmed #{supporting.get('seq')}"
        moment = _moment(record.get("ts"))
        if moment is not None and (
            datetime.now(timezone.utc) - moment
        ).total_seconds() > WATCH_TTL_HOURS * 3600:
            return "stale", f"watch older than {WATCH_TTL_HOURS}h"
        return "watch", f"confidence {confidence:.2f} below confirmation floor"

    def _confirmed_records(self) -> list[dict]:
        return [
            record
            for record in self._records
            if record.get("publishable")
            and record.get("duplicateOf") is None
        ]

    def _record_identity_key(self, record: dict) -> tuple[Any, ...]:
        entity_id, component_id = self._identity(record)
        if entity_id or component_id:
            return (entity_id, component_id)
        return ("label", _normalise(str(record.get("matchedLabel") or "")))

    def _refresh_states(self) -> None:
        confirmed = self._confirmed_records()
        for record in self._records:
            state, reason = self._state_for(record, confirmed)
            record["candidateState"] = state
            record["candidateReason"] = reason
            record["watchMentionCount"] = 0
            record["watchPriority"] = None
            record["watchClusterId"] = None
        by_seq = {
            int(record.get("seq", 0)): record
            for record in self._records
        }
        for record in self._records:
            duplicate_of = record.get("duplicateOf")
            if duplicate_of is None:
                continue
            root = by_seq.get(int(duplicate_of))
            if root is None or root.get("candidateState") != "watch":
                continue
            root["watchMentionCount"] = int(
                root.get("watchMentionCount") or 0
            ) + 1
        roots: list[dict] = []
        for record in self._records:
            if record.get("candidateState") != "watch":
                continue
            entity_id, component_id = self._identity(record)
            identity = (
                (entity_id, component_id)
                if (entity_id or component_id)
                else ("label", _normalise(str(record.get("matchedLabel") or "")))
            )
            moment = _moment(record.get("ts"))
            root = None
            if identity[0] and moment is not None:
                for candidate in reversed(roots):
                    if str(candidate.get("type") or "") != str(
                        record.get("type") or ""
                    ):
                        continue
                    candidate_identity = self._identity(candidate)
                    candidate_key = (
                        candidate_identity
                        if any(candidate_identity)
                        else (
                            "label",
                            _normalise(str(candidate.get("matchedLabel") or "")),
                        )
                    )
                    if candidate_key != identity:
                        continue
                    previous = _moment(candidate.get("ts"))
                    if previous is None:
                        continue
                    age = (moment - previous).total_seconds() * 1000
                    if 0 <= age <= WATCH_CLUSTER_MS:
                        root = candidate
                        break
            if root is None:
                record["watchMentionCount"] = (
                    int(record.get("watchMentionCount") or 0) + 1
                )
                record["watchClusterId"] = f"watch-{record.get('seq')}"
                roots.append(record)
                continue
            record["candidateState"] = "duplicate"
            record["candidateReason"] = (
                f"watch repeat of #{root.get('seq')}"
            )
            record["duplicateOf"] = root.get("seq")
            record["clusterId"] = root.get("clusterId")
            root["watchMentionCount"] = int(
                root.get("watchMentionCount") or 0
            ) + 1
        for root in roots:
            text = _normalise(
                f"{root.get('quote') or ''} {root.get('transcript') or ''}"
            )
            strong = any(term in text for term in STRONG_WORDING)
            corroborated = int(root.get("watchMentionCount") or 0) >= 2
            if strong or corroborated:
                root["watchPriority"] = "high"
                suffix = "strong wording" if strong else "corroborated"
                root["candidateReason"] = (
                    f"{root.get('candidateReason')}; {suffix}"
                )
            else:
                root["watchPriority"] = "normal"

    def _promote_root(self, record: dict, root: dict) -> None:
        cluster_id = (
            root.get("clusterId") or f"incident-{root.get('seq')}"
        )
        seq = record.get("seq")
        root_seq = root.get("seq")
        record["duplicateOf"] = None
        record["clusterId"] = cluster_id
        root["duplicateOf"] = seq
        root["clusterId"] = cluster_id
        for prior in self._records:
            if prior is root:
                continue
            if prior.get("duplicateOf") == root_seq:
                prior["duplicateOf"] = seq
                prior["clusterId"] = cluster_id

    def _enrich(self, record: dict) -> dict:
        incident_type = str(record.get("type") or "").upper()
        label = str(record.get("matchedLabel") or "")
        if not str(record.get("kind") or "").strip():
            if _normalise(label) in self.ward_names:
                record["kind"] = "ward"
        confidence = record.get("confidence")
        try:
            confidence_value = float(confidence)
        except (TypeError, ValueError):
            confidence_value = 0.0
        out_of_scope = self._out_of_scope(record)
        kind = str(record.get("kind") or "").strip().lower()
        quality = self._label_quality(label, kind)
        outside_cue = outside_region_cue(str(record.get("quote") or ""))
        quarantine_reason = (
            record.get("backfillQuarantineReason")
            or structural_quarantine_reason(record)
        )
        publishable = (
            incident_type in PUBLISHABLE_TYPES
            and confidence_value >= self.settings.min_confidence
            and self._in_hcmc(record.get("lat"), record.get("lng"))
            and not out_of_scope
            and quality != "generic"
            and outside_cue is None
            and not quarantine_reason
            and not bool(record.get("cleared"))
            and not bool(record.get("overrideReject"))
        )
        record["publishable"] = publishable
        record["confidenceBand"] = (
            "confirmed" if publishable else "candidate"
        )
        record["locationQuality"] = quality
        record["outsideRegionCue"] = outside_cue
        record["outOfScope"] = out_of_scope
        record["quarantined"] = bool(quarantine_reason)
        record["quarantineReason"] = quarantine_reason
        record["duplicateOf"] = None
        record["clusterId"] = f"incident-{record.get('seq')}"
        for prior in reversed(self._records):
            if (
                record.get("segment") and
                record.get("segment") == prior.get("segment") and
                self._has_structural_identity(record) and
                self._has_structural_identity(prior) and
                not self._same_entity(record, prior)
            ):
                break
            if not self._cluster_match(record, prior):
                continue
            record["duplicateOf"] = (
                prior.get("duplicateOf") or prior.get("seq")
            )
            record["clusterId"] = (
                prior.get("clusterId") or f"incident-{prior.get('seq')}"
            )
            break
        if publishable and record.get("duplicateOf") is not None:
            root = next(
                (
                    prior
                    for prior in self._records
                    if prior.get("seq") == record.get("duplicateOf")
                ),
                None,
            )
            if (
                root is not None
                and not root.get("publishable")
                and not root.get("cleared")
            ):
                self._promote_root(record, root)
        state, reason = self._state_for(record)
        record["candidateState"] = state
        record["candidateReason"] = reason
        return record

    def _backfill(self) -> None:
        pattern = os.path.join(
            self.settings.transcript_dir,
            "*",
            "*.jsonl",
        )
        for path in sorted(glob.glob(pattern)):
            try:
                handle = open(path, encoding="utf-8")
            except OSError:
                continue
            with handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    gemini = row.get("gemini")
                    if not isinstance(gemini, dict):
                        continue
                    called = gemini.get("called")
                    if called is False:
                        continue
                    decision = gemini.get("decision") or {}
                    reason = str(decision.get("reason") or "")
                    if called is None and (
                        reason.startswith("gate:") or
                        reason.startswith("duplicate") or
                        reason.startswith("radio extract API")
                    ):
                        continue
                    incidents = gemini.get("incidents") or []
                    if not isinstance(incidents, list):
                        continue
                    for incident in incidents:
                        if not isinstance(incident, dict):
                            continue
                        self._seq += 1
                        record = {
                            "seq": self._seq,
                            "ts": row.get("segmentStart") or row.get("ts"),
                            "segmentStart": row.get("segmentStart"),
                            "segmentEnd": row.get("segmentEnd"),
                            "processedAt": row.get("processedAt") or row.get("ts"),
                            "durationSeconds": row.get("durationSeconds"),
                            "gapBeforeSeconds": row.get("gapBeforeSeconds"),
                            "source": row.get("source"),
                            "station": row.get("station"),
                            "frequency": row.get("frequency"),
                            "segment": row.get("segment"),
                            "batchId": row.get("segment") or
                            row.get("segmentStart"),
                            "type": incident.get("type"),
                            "severity": incident.get("severity"),
                            "matchedLabel": incident.get("matchedLabel"),
                            "kind": incident.get("kind"),
                            "lat": incident.get("lat"),
                            "lng": incident.get("lng"),
                            "segmentId": incident.get("segmentId"),
                            "locationPrecision": incident.get(
                                "locationPrecision"
                            ),
                            "entityId": incident.get("entityId"),
                            "componentId": incident.get("componentId"),
                            "trafficRelevant": incident.get(
                                "trafficRelevant"
                            ),
                            "resolverVersion": incident.get(
                                "resolverVersion"
                            ),
                            "matchMethod": incident.get("matchMethod"),
                            "matchScore": incident.get("matchScore"),
                            "matchMargin": incident.get("matchMargin"),
                            "collisionCount": incident.get("collisionCount"),
                            "confidence": incident.get("confidence"),
                            "providerConfidence": incident.get(
                                "providerConfidence"
                            ),
                            "fallback": bool(incident.get("fallback")),
                            "fallbackReason": gemini.get("fallbackReason"),
                            "extractionLatencyMs": gemini.get("latencyMs"),
                            "resolverLatencyMs": gemini.get("resolverLatencyMs"),
                            "cleared": bool(incident.get("cleared")),
                            "quote": incident.get("quote"),
                            "transcript": str(row.get("text") or "")[:2000],
                            "gate": (row.get("gate") or {}).get("reason"),
                            "engine": "gemini",
                            "repeat": False,
                        }
                        self._apply_override(record)
                        self._enrich(record)
                        self._records.append(record)
                        try:
                            self._append(record)
                        except OSError:
                            pass
        self._refresh_states()

    def _append(self, record: dict) -> None:
        descriptor = os.open(
            self.path,
            os.O_APPEND | os.O_CREAT | os.O_WRONLY,
            0o600,
        )
        try:
            os.write(
                descriptor,
                (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"),
            )
        finally:
            os.close(descriptor)

    def record(
        self,
        source_id: str,
        source: dict,
        segment: str,
        transcript: str,
        extraction: dict,
        timing: dict | None = None,
    ) -> list[dict]:
        timing = timing or {}
        incidents = [
            incident
            for incident in extraction.get("incidents") or []
            if isinstance(incident, dict)
        ]
        if not incidents:
            return []
        written = []
        with self._lock:
            for incident in incidents:
                self._seq += 1
                processed_at = datetime.now(timezone.utc)
                record = {
                    "seq": self._seq,
                    "ts": timing.get("segmentStart")
                    or processed_at.isoformat(),
                    "segmentStart": timing.get("segmentStart"),
                    "segmentEnd": timing.get("segmentEnd"),
                    "processedAt": timing.get("processedAt")
                    or processed_at.isoformat(),
                    "durationSeconds": timing.get("durationSeconds"),
                    "gapBeforeSeconds": timing.get("gapBeforeSeconds"),
                    "source": source_id,
                    "station": source.get("station"),
                    "frequency": source.get("frequency"),
                    "segment": segment,
                    "batchId": segment,
                    "type": incident.get("type"),
                    "severity": incident.get("severity"),
                    "matchedLabel": incident.get("matchedLabel"),
                    "kind": incident.get("kind"),
                    "lat": incident.get("lat"),
                    "lng": incident.get("lng"),
                    "segmentId": incident.get("segmentId"),
                    "locationPrecision": incident.get("locationPrecision"),
                    "entityId": incident.get("entityId"),
                    "componentId": incident.get("componentId"),
                    "trafficRelevant": incident.get("trafficRelevant"),
                    "resolverVersion": incident.get("resolverVersion"),
                    "matchMethod": incident.get("matchMethod"),
                    "matchScore": incident.get("matchScore"),
                    "matchMargin": incident.get("matchMargin"),
                    "collisionCount": incident.get("collisionCount"),
                    "confidence": incident.get("confidence"),
                    "providerConfidence": incident.get(
                        "providerConfidence"
                    ),
                    "fallback": bool(incident.get("fallback")),
                    "fallbackReason": extraction.get("fallbackReason"),
                    "extractionLatencyMs": extraction.get("latencyMs"),
                    "resolverLatencyMs": extraction.get("resolverLatencyMs"),
                    "cleared": bool(incident.get("cleared")),
                    "quote": incident.get("quote"),
                    "transcript": transcript[:2000],
                    "gate": extraction.get("gate"),
                    "engine": extraction.get("engine"),
                    "repeat": bool(extraction.get("repeat")),
                }
                self._apply_override(record)
                self._enrich(record)
                self._records.append(record)
                try:
                    self._append(record)
                except OSError:
                    pass
                written.append(record)
            self._refresh_states()
        if written and callable(self.on_change):
            try:
                self.on_change(self)
            except Exception:
                LOGGER.warning("projection update failed", exc_info=True)
        return written

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def since(
        self,
        after: int = 0,
        source: str | None = None,
        view: str = "grouped",
    ) -> dict:
        with self._lock:
            source_records = [
                record
                for record in self._records
                if source is None or record.get("source") == source
            ]
            summary = summarise(source_records)
            records = [
                record
                for record in source_records
                if int(record.get("seq", 0)) > after
            ]
            if view != "raw":
                records = grouped(records)
            return {
                "seq": self._seq,
                "incidents": records,
                "summary": summary,
                "view": view,
            }
