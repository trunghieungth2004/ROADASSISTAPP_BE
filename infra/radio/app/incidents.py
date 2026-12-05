import glob
import json
import os
import re
import threading
import unicodedata
from collections import Counter, deque
from datetime import datetime, timezone

from .config import Settings
from .geocode import HCMC_BOUNDS, haversine_meters, load_hcmc_boundary


PUBLISHABLE_TYPES = {"ACCIDENT", "FLOOD", "OBSTRUCTION", "CONGESTION"}
DEDUPE_MS = {
    "ACCIDENT": 45 * 60 * 1000,
    "FLOOD": 6 * 60 * 60 * 1000,
    "OBSTRUCTION": 90 * 60 * 1000,
    "CONGESTION": 20 * 60 * 1000,
}
DEDUPE_METERS = {
    "ACCIDENT": 300,
    "FLOOD": 500,
    "OBSTRUCTION": 300,
    "CONGESTION": 300,
}
CORRIDOR_METERS = 1500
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
EXCLUDED_TERMS = (
    "dau giay",
    "cau phu cuong",
    "long thanh",
    "vung tau",
    "dong nai",
    "binh duong",
    "ba ria",
    "tay ninh",
    "long an",
    "tien giang",
    "ben tre",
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


class IncidentStore:
    def __init__(self, settings: Settings, max_records: int = 500):
        self.settings = settings
        self.path = os.path.join(settings.data_dir, "incidents.jsonl")
        self._records: deque[dict] = deque(maxlen=max(100, max_records))
        self._lock = threading.Lock()
        self._seq = 0
        self.boundary = load_hcmc_boundary(
            os.path.join(
                os.path.dirname(settings.gazetteer_path),
                "hcmc_boundary.json",
            )
        )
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
                    self._enrich(row)
                    self._records.append(row)
        except OSError:
            pass
        self._refresh_states()

    def _label_quality(self, label: str) -> str:
        normalised = _normalise(label)
        if normalised in {"vong xoay", "vanh dai", "duong dan sinh"}:
            return "generic"
        if normalised == "pham van" or re.match(
            r"^(phuong|xa|hem|kiet|duong trung tam|kenh)\b",
            normalised,
        ):
            return "generic"
        return "specific"

    def _out_of_scope(self, record: dict) -> bool:
        text = _normalise(str(record.get("matchedLabel") or ""))
        if any(term in text for term in EXCLUDED_TERMS):
            return True
        return not self._in_hcmc(record.get("lat"), record.get("lng"))

    def _in_hcmc(self, lat, lng) -> bool:
        if self.boundary is not None:
            if not isinstance(lat, (int, float)):
                return False
            if not isinstance(lng, (int, float)):
                return False
            return self.boundary.contains(float(lat), float(lng))
        return _in_hcmc(lat, lng)

    def _cluster_match(self, record: dict, prior: dict) -> bool:
        incident_type = str(record.get("type") or "").upper()
        if incident_type != str(prior.get("type") or "").upper():
            return False
        moment = _moment(record.get("ts"))
        previous = _moment(prior.get("ts"))
        if moment is None or previous is None:
            return False
        age = (moment - previous).total_seconds() * 1000
        if age < 0 or age > DEDUPE_MS.get(incident_type, 0):
            return False
        current = _normalise(str(record.get("matchedLabel") or ""))
        previous_label = _normalise(str(prior.get("matchedLabel") or ""))
        if (
            current and
            current == previous_label and
            age <= 5 * 60 * 1000
        ):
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
        if not current or not previous_label:
            return False
        if (
            current == previous_label or
            current in previous_label or
            previous_label in current
        ):
            return distance <= CORRIDOR_METERS
        return False

    def _supporting_match(self, record: dict, confirmed: list[dict]) -> dict | None:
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
            if _normalise(str(prior.get("matchedLabel") or "")) != label:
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
        if record.get("duplicateOf") is not None:
            return "duplicate", f"duplicate of #{record.get('duplicateOf')}"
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
            label = _normalise(str(record.get("matchedLabel") or ""))
            moment = _moment(record.get("ts"))
            root = None
            if label and moment is not None:
                for candidate in reversed(roots):
                    if str(candidate.get("type") or "") != str(
                        record.get("type") or ""
                    ):
                        continue
                    if _normalise(str(
                        candidate.get("matchedLabel") or ""
                    )) != label:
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

    def _enrich(self, record: dict) -> dict:
        incident_type = str(record.get("type") or "").upper()
        confidence = record.get("confidence")
        try:
            confidence_value = float(confidence)
        except (TypeError, ValueError):
            confidence_value = 0.0
        out_of_scope = self._out_of_scope(record)
        quality = self._label_quality(
            str(record.get("matchedLabel") or ""),
        )
        publishable = (
            incident_type in PUBLISHABLE_TYPES
            and confidence_value >= self.settings.min_confidence
            and self._in_hcmc(record.get("lat"), record.get("lng"))
            and not out_of_scope
            and quality != "generic"
            and not bool(record.get("cleared"))
        )
        record["publishable"] = publishable
        record["confidenceBand"] = (
            "confirmed" if publishable else "candidate"
        )
        record["locationQuality"] = quality
        record["outOfScope"] = out_of_scope
        record["duplicateOf"] = None
        record["clusterId"] = f"incident-{record.get('seq')}"
        for prior in reversed(self._records):
            if not self._cluster_match(record, prior):
                continue
            record["duplicateOf"] = (
                prior.get("duplicateOf") or prior.get("seq")
            )
            record["clusterId"] = (
                prior.get("clusterId") or f"incident-{prior.get('seq')}"
            )
            break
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
                            "type": incident.get("type"),
                            "severity": incident.get("severity"),
                            "matchedLabel": incident.get("matchedLabel"),
                            "lat": incident.get("lat"),
                            "lng": incident.get("lng"),
                            "segmentId": incident.get("segmentId"),
                            "locationPrecision": incident.get(
                                "locationPrecision"
                            ),
                            "confidence": incident.get("confidence"),
                            "cleared": bool(incident.get("cleared")),
                            "quote": incident.get("quote"),
                            "transcript": str(row.get("text") or "")[:2000],
                            "gate": (row.get("gate") or {}).get("reason"),
                            "engine": "gemini",
                            "repeat": False,
                        }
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
                    "type": incident.get("type"),
                    "severity": incident.get("severity"),
                    "matchedLabel": incident.get("matchedLabel"),
                    "lat": incident.get("lat"),
                    "lng": incident.get("lng"),
                    "segmentId": incident.get("segmentId"),
                    "locationPrecision": incident.get("locationPrecision"),
                    "confidence": incident.get("confidence"),
                    "cleared": bool(incident.get("cleared")),
                    "quote": incident.get("quote"),
                    "transcript": transcript[:2000],
                    "gate": extraction.get("gate"),
                    "engine": extraction.get("engine"),
                    "repeat": bool(extraction.get("repeat")),
                }
                self._enrich(record)
                self._records.append(record)
                try:
                    self._append(record)
                except OSError:
                    pass
                written.append(record)
            self._refresh_states()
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
            states = Counter(
                str(record.get("candidateState") or "unknown")
                for record in source_records
            )
            summary = {
                "raw": len(source_records),
                "confirmed": states["confirmed"],
                "candidates": sum(
                    1 for record in source_records
                    if not record.get("publishable")
                    and record.get("duplicateOf") is None
                    and record.get("candidateState") != "stale"
                ),
                "duplicates": sum(
                    1 for record in source_records
                    if record.get("duplicateOf") is not None
                ),
                "watch": states["watch"],
                "watchHigh": sum(
                    1 for record in source_records
                    if record.get("candidateState") == "watch"
                    and record.get("watchPriority") == "high"
                ),
                "stale": states["stale"],
                "supporting": states["supporting"],
                "cleared": states["cleared"],
                "outOfScope": states["out_of_scope"],
                "rejected": states["rejected"],
            }
            records = [
                record
                for record in source_records
                if int(record.get("seq", 0)) > after
            ]
            if view != "raw":
                records = [
                    record
                    for record in records
                    if record.get("duplicateOf") is None
                    and record.get("candidateState") != "stale"
                ]
            return {
                "seq": self._seq,
                "incidents": records,
                "summary": summary,
                "view": view,
            }
