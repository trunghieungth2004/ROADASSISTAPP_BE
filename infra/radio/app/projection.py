import json
import os
import sqlite3
from datetime import datetime, timezone

from .geocode import haversine_meters
from .incidents import grouped, summarise


SCHEMA_VERSION = 2
EVENT_GROUP_METERS = 300

SCHEMA = """
CREATE TABLE reports (
    seq INTEGER PRIMARY KEY,
    ts TEXT,
    source TEXT,
    type TEXT,
    candidate_state TEXT,
    duplicate_of INTEGER,
    cluster_id TEXT,
    data TEXT NOT NULL
);
CREATE INDEX reports_ts ON reports(ts);
CREATE INDEX reports_source ON reports(source);
CREATE INDEX reports_state ON reports(candidate_state);
CREATE TABLE events (
    event_id TEXT PRIMARY KEY,
    root_seq INTEGER,
    type TEXT,
    state TEXT,
    first_ts TEXT,
    last_ts TEXT,
    lat REAL,
    lng REAL,
    label TEXT,
    members INTEGER NOT NULL DEFAULT 0,
    confirmed INTEGER NOT NULL DEFAULT 0,
    labels TEXT,
    locations TEXT
);
CREATE INDEX events_last ON events(last_ts);
CREATE TABLE overrides (
    seq INTEGER PRIMARY KEY,
    action TEXT,
    lat REAL,
    lng REAL,
    label TEXT,
    reason TEXT
);
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def event_distance(left: dict, right: dict) -> float | None:
    try:
        return haversine_meters(
            float(left.get("lat")),
            float(left.get("lng")),
            float(right.get("lat")),
            float(right.get("lng")),
        )
    except (TypeError, ValueError):
        return None


def build_events(records: list[dict]) -> list[dict]:
    events: dict[str, dict] = {}
    for record in records:
        event_id = str(
            record.get("clusterId") or f"incident-{record.get('seq')}"
        )
        moment = record.get("ts")
        event = events.get(event_id)
        if event is None:
            event = {
                "eventId": event_id,
                "rootSeq": int(record.get("seq") or 0),
                "type": record.get("type"),
                "state": record.get("candidateState"),
                "firstTs": moment,
                "lastTs": moment,
                "lat": record.get("lat"),
                "lng": record.get("lng"),
                "label": record.get("matchedLabel"),
                "members": 0,
                "confirmed": 0,
                "confidence": 0.0,
                "batchIds": set(),
                "labels": [],
                "locations": [],
                "seqs": [],
            }
            events[event_id] = event
        event["members"] += 1
        event["seqs"].append(int(record.get("seq") or 0))
        batch = str(
            record.get("batchId") or record.get("segment") or ""
        ).strip()
        if batch:
            event["batchIds"].add(batch)
        label = str(record.get("matchedLabel") or "").strip()
        if label and label not in event["labels"]:
            event["labels"].append(label)
        if label:
            location = {
                "label": label,
                "lat": record.get("lat"),
                "lng": record.get("lng"),
            }
            if location not in event["locations"]:
                event["locations"].append(location)
        confidence = record.get("confidence")
        try:
            confidence_value = float(confidence)
        except (TypeError, ValueError):
            confidence_value = 0.0
        if record.get("duplicateOf") is None:
            event.update({
                "rootSeq": int(record.get("seq") or 0),
                "type": record.get("type"),
                "state": record.get("candidateState"),
                "lat": record.get("lat"),
                "lng": record.get("lng"),
                "label": record.get("matchedLabel"),
                "confidence": confidence_value,
            })
        if record.get("candidateState") == "confirmed":
            event["confirmed"] += 1
        if moment:
            if event["firstTs"] is None or moment < event["firstTs"]:
                event["firstTs"] = moment
            if event["lastTs"] is None or moment > event["lastTs"]:
                event["lastTs"] = moment
    items = list(events.values())
    parent = {event["eventId"]: event["eventId"] for event in items}

    def find(value: str) -> str:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: str, right: str) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    for index, left in enumerate(items):
        for right in items[index + 1:]:
            if str(left.get("type")) != str(right.get("type")):
                continue
            if not (left["batchIds"] & right["batchIds"]):
                continue
            distance = event_distance(left, right)
            if distance is None or distance > EVENT_GROUP_METERS:
                continue
            union(left["eventId"], right["eventId"])
    clusters: dict[str, list[dict]] = {}
    for event in items:
        clusters.setdefault(find(event["eventId"]), []).append(event)
    result = []
    for members in clusters.values():
        best = max(members, key=lambda item: (
            1 if item["confirmed"] else 0,
            item["confirmed"],
            item["confidence"],
            -item["rootSeq"],
        ))
        labels: list[str] = []
        locations: list[dict] = []
        seqs: list[int] = []
        first_ts = None
        last_ts = None
        member_count = 0
        confirmed = 0
        for event in members:
            member_count += event["members"]
            confirmed += event["confirmed"]
            if event["firstTs"] and (
                first_ts is None or event["firstTs"] < first_ts
            ):
                first_ts = event["firstTs"]
            if event["lastTs"] and (
                last_ts is None or event["lastTs"] > last_ts
            ):
                last_ts = event["lastTs"]
            for label in event["labels"]:
                if label not in labels:
                    labels.append(label)
            for location in event["locations"]:
                if location not in locations:
                    locations.append(location)
            for seq in event["seqs"]:
                if seq not in seqs:
                    seqs.append(seq)
        label = str(best.get("label") or "").strip()
        if label in labels:
            labels.remove(label)
            labels.insert(0, label)
        result.append({
            "eventId": best["eventId"],
            "rootSeq": best["rootSeq"],
            "type": best["type"],
            "state": "confirmed" if confirmed > 0 else best["state"],
            "firstTs": first_ts,
            "lastTs": last_ts,
            "lat": best["lat"],
            "lng": best["lng"],
            "label": best["label"],
            "members": member_count,
            "confirmed": confirmed,
            "labels": labels,
            "locations": locations,
            "seqs": seqs,
        })
    return result


class IncidentProjection:
    def __init__(self, data_dir: str, db_path: str | None = None):
        self.db_path = db_path or os.path.join(data_dir, "radio.db")

    def _connect(self, path: str) -> sqlite3.Connection:
        connection = sqlite3.connect(path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def rebuild(
        self,
        records: list[dict],
        overrides: dict[int, dict] | None = None,
    ) -> None:
        directory = os.path.dirname(self.db_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        temporary = f"{self.db_path}.tmp-{os.getpid()}"
        if os.path.exists(temporary):
            os.remove(temporary)
        connection = self._connect(temporary)
        try:
            connection.executescript(SCHEMA)
            for record in records:
                connection.execute(
                    """
                    INSERT INTO reports (
                        seq, ts, source, type, candidate_state,
                        duplicate_of, cluster_id, data
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(record.get("seq") or 0),
                        record.get("ts"),
                        record.get("source"),
                        record.get("type"),
                        record.get("candidateState"),
                        record.get("duplicateOf"),
                        record.get("clusterId"),
                        json.dumps(record, ensure_ascii=False),
                    ),
                )
            for event in build_events(records):
                connection.execute(
                    """
                    INSERT INTO events (
                        event_id, root_seq, type, state, first_ts,
                        last_ts, lat, lng, label, members, confirmed,
                        labels, locations
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event["eventId"],
                        event["rootSeq"],
                        event["type"],
                        event["state"],
                        event["firstTs"],
                        event["lastTs"],
                        event["lat"],
                        event["lng"],
                        event["label"],
                        event["members"],
                        event["confirmed"],
                        json.dumps(event["labels"], ensure_ascii=False),
                        json.dumps(event["locations"], ensure_ascii=False),
                    ),
                )
            for seq, override in (overrides or {}).items():
                connection.execute(
                    """
                    INSERT OR REPLACE INTO overrides (
                        seq, action, lat, lng, label, reason
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(seq),
                        override.get("action"),
                        override.get("lat"),
                        override.get("lng"),
                        override.get("label"),
                        override.get("reason"),
                    ),
                )
            seq = max(
                (int(record.get("seq") or 0) for record in records),
                default=0,
            )
            built = datetime.now(timezone.utc).isoformat()
            for key, value in (
                ("schema", str(SCHEMA_VERSION)),
                ("builtAt", built),
                ("seq", str(seq)),
            ):
                connection.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    (key, value),
                )
            connection.commit()
        finally:
            connection.close()
        os.replace(temporary, self.db_path)

    def _records(self) -> list[dict]:
        if not os.path.exists(self.db_path):
            return []
        connection = self._connect(self.db_path)
        try:
            rows = connection.execute(
                "SELECT data FROM reports ORDER BY seq"
            ).fetchall()
        except sqlite3.Error:
            return []
        finally:
            connection.close()
        records = []
        for row in rows:
            try:
                records.append(json.loads(row["data"]))
            except (TypeError, json.JSONDecodeError):
                continue
        return records

    def records(
        self,
        after: int = 0,
        source: str | None = None,
        view: str = "grouped",
    ) -> dict:
        records = self._records()
        seq = max(
            (int(record.get("seq") or 0) for record in records),
            default=0,
        )
        source_records = [
            record
            for record in records
            if source is None or record.get("source") == source
        ]
        selected = [
            record
            for record in source_records
            if int(record.get("seq") or 0) > after
        ]
        events: dict[int, dict] = {}
        for event in build_events(records):
            for seq in event.get("seqs") or []:
                events[int(seq)] = event
        for record in selected:
            event = events.get(int(record.get("seq") or 0))
            if event is None:
                continue
            record["eventRootSeq"] = int(event.get("rootSeq") or 0)
            label = str(record.get("matchedLabel") or "").strip()
            also = [
                item for item in event.get("labels") or []
                if item and item != label
            ]
            if also:
                record["alsoLabels"] = also
            locations = event.get("locations") or []
            if len(locations) > 1:
                record["alsoLocations"] = [
                    item for item in locations
                    if item.get("label") != label
                ]
        if view != "raw":
            selected = grouped(selected)
        return {
            "seq": seq,
            "incidents": selected,
            "summary": summarise(source_records),
            "view": view,
            "builtAt": self.meta().get("builtAt"),
        }

    def events(self) -> list[dict]:
        if not os.path.exists(self.db_path):
            return []
        connection = self._connect(self.db_path)
        try:
            rows = connection.execute(
                """
                SELECT event_id, root_seq, type, state, first_ts,
                       last_ts, lat, lng, label, members, confirmed,
                       labels, locations
                FROM events
                ORDER BY last_ts DESC
                """
            ).fetchall()
        except sqlite3.Error:
            return []
        finally:
            connection.close()
        result = []
        for row in rows:
            try:
                labels = json.loads(row["labels"] or "[]")
            except (TypeError, json.JSONDecodeError):
                labels = []
            try:
                locations = json.loads(row["locations"] or "[]")
            except (TypeError, json.JSONDecodeError):
                locations = []
            result.append({
                "eventId": row["event_id"],
                "rootSeq": row["root_seq"],
                "type": row["type"],
                "state": row["state"],
                "firstTs": row["first_ts"],
                "lastTs": row["last_ts"],
                "lat": row["lat"],
                "lng": row["lng"],
                "label": row["label"],
                "members": row["members"],
                "confirmed": row["confirmed"],
                "labels": labels,
                "locations": locations,
            })
        return result

    def meta(self) -> dict:
        if not os.path.exists(self.db_path):
            return {}
        connection = self._connect(self.db_path)
        try:
            rows = connection.execute("SELECT key, value FROM meta").fetchall()
        except sqlite3.Error:
            return {}
        finally:
            connection.close()
        return {row["key"]: row["value"] for row in rows}
