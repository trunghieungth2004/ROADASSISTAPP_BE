import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

from .geocode import haversine_meters
from .incidents import grouped


SCHEMA_VERSION = 3
EVENT_GROUP_METERS = 300
try:
    CLUSTER_MAX_DIAMETER_METERS = max(
        100.0,
        float(os.getenv("RADIO_CLUSTER_DIAMETER_METERS", "1500")),
    )
except ValueError:
    CLUSTER_MAX_DIAMETER_METERS = 1500.0

SCHEMA = """
CREATE TABLE reports (
    seq INTEGER PRIMARY KEY,
    ts TEXT,
    source TEXT,
    type TEXT,
    candidate_state TEXT,
    duplicate_of INTEGER,
    cluster_id TEXT,
    publishable INTEGER NOT NULL DEFAULT 0,
    watch_priority TEXT,
    data TEXT NOT NULL
);
CREATE INDEX reports_ts ON reports(ts);
CREATE INDEX reports_source ON reports(source);
CREATE INDEX reports_source_seq ON reports(source, seq);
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
CREATE TABLE event_seq (
    seq INTEGER PRIMARY KEY,
    event_id TEXT NOT NULL
);
CREATE INDEX event_seq_event ON event_seq(event_id);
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


def _point(value: dict) -> tuple[float, float] | None:
    try:
        return float(value.get("lat")), float(value.get("lng"))
    except (TypeError, ValueError):
        return None


def _cross_diameter(
    first: list[tuple[float, float]],
    second: list[tuple[float, float]],
) -> float:
    maximum = 0.0
    for lat1, lng1 in first:
        for lat2, lng2 in second:
            distance = haversine_meters(lat1, lng1, lat2, lng2)
            if distance > maximum:
                maximum = distance
    return maximum


def _medoid(points: list[tuple[float, float]]) -> tuple[float, float]:
    if not points:
        return (0.0, 0.0)
    unique = list(dict.fromkeys(points))
    if len(unique) == 1:
        return unique[0]
    best = unique[0]
    best_score = float("inf")
    for candidate in unique:
        score = sum(
            haversine_meters(
                candidate[0],
                candidate[1],
                other[0],
                other[1],
            )
            for other in unique
        )
        if score < best_score:
            best = candidate
            best_score = score
    return best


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
                "_points": [],
            }
            events[event_id] = event
        event["members"] += 1
        event["seqs"].append(int(record.get("seq") or 0))
        coordinate = _point(record)
        if coordinate is not None:
            event["_points"].append(coordinate)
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
    members: dict[str, list[dict]] = {
        event["eventId"]: [event] for event in items
    }

    def find(value: str) -> str:
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def tries(left: str, right: str) -> bool:
        left_root = find(left)
        right_root = find(right)
        if left_root == right_root:
            return False
        left_points = [
            point
            for event in members[left_root]
            for point in event["_points"]
        ]
        right_points = [
            point
            for event in members[right_root]
            for point in event["_points"]
        ]
        if (
            left_points
            and right_points
            and _cross_diameter(left_points, right_points)
            > CLUSTER_MAX_DIAMETER_METERS
        ):
            return False
        return True

    def union(left: str, right: str) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root == right_root:
            return
        if len(members[left_root]) < len(members[right_root]):
            left_root, right_root = right_root, left_root
        parent[right_root] = left_root
        members[left_root].extend(members.pop(right_root, []))

    buckets: dict[tuple[str, str], list[dict]] = {}
    for event in items:
        for batch in event["batchIds"]:
            buckets.setdefault((str(event.get("type")), batch), []).append(event)
    seen_pairs: set[tuple[str, str]] = set()
    for bucket in buckets.values():
        for index, left in enumerate(bucket):
            for right in bucket[index + 1:]:
                pair = tuple(sorted((left["eventId"], right["eventId"])))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                if find(left["eventId"]) == find(right["eventId"]):
                    continue
                if not (left["batchIds"] & right["batchIds"]):
                    continue
                distance = event_distance(left, right)
                if distance is None or distance > EVENT_GROUP_METERS:
                    continue
                if not tries(left["eventId"], right["eventId"]):
                    continue
                union(left["eventId"], right["eventId"])
    clusters: dict[str, list[dict]] = {}
    for event in items:
        clusters.setdefault(find(event["eventId"]), []).append(event)
    result = []
    for group in clusters.values():
        best = max(group, key=lambda item: (
            1 if item["confirmed"] else 0,
            item["confirmed"],
            item["confidence"],
            -item["rootSeq"],
        ))
        labels: list[str] = []
        locations: list[dict] = []
        seqs: list[int] = []
        points: list[tuple[float, float]] = []
        first_ts = None
        last_ts = None
        member_count = 0
        confirmed = 0
        for event in group:
            member_count += event["members"]
            confirmed += event["confirmed"]
            points.extend(event["_points"])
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
        medoid = _medoid(points)
        lat = medoid[0] if points else best["lat"]
        lng = medoid[1] if points else best["lng"]
        result.append({
            "eventId": best["eventId"],
            "rootSeq": best["rootSeq"],
            "type": best["type"],
            "state": "confirmed" if confirmed > 0 else best["state"],
            "firstTs": first_ts,
            "lastTs": last_ts,
            "lat": lat,
            "lng": lng,
            "label": best["label"],
            "members": member_count,
            "confirmed": confirmed,
            "labels": labels,
            "locations": locations,
            "seqs": seqs,
        })
    return result


def _report_row(record: dict) -> tuple:
    return (
        int(record.get("seq") or 0),
        record.get("ts"),
        record.get("source"),
        record.get("type"),
        record.get("candidateState"),
        record.get("duplicateOf"),
        record.get("clusterId"),
        1 if record.get("publishable") else 0,
        record.get("watchPriority"),
        json.dumps(record, ensure_ascii=False),
    )


def _event_row(event: dict) -> tuple:
    return (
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
    )


def _override_row(seq: int, override: dict) -> tuple:
    return (
        int(seq),
        override.get("action"),
        override.get("lat"),
        override.get("lng"),
        override.get("label"),
        override.get("reason"),
    )


class IncidentProjection:
    def __init__(self, data_dir: str, db_path: str | None = None):
        self.db_path = db_path or os.path.join(data_dir, "radio.db")
        self._lock = threading.RLock()

    def _connect(self, path: str, wal: bool = False) -> sqlite3.Connection:
        connection = sqlite3.connect(path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        if wal:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    def _schema_version(self, connection: sqlite3.Connection) -> int | None:
        try:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = 'schema'"
            ).fetchone()
        except sqlite3.Error:
            return None
        try:
            return int(row["value"]) if row is not None else None
        except (TypeError, ValueError):
            return None

    def _needs_rebuild(self) -> bool:
        if not os.path.exists(self.db_path):
            return True
        try:
            connection = self._connect(self.db_path)
            try:
                version = self._schema_version(connection)
                columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(reports)"
                    ).fetchall()
                }
                tables = {
                    row["name"]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
            finally:
                connection.close()
        except sqlite3.Error:
            return True
        return (
            version != SCHEMA_VERSION
            or "publishable" not in columns
            or "watch_priority" not in columns
            or "event_seq" not in tables
        )

    def _rebuild_full(
        self,
        records: list[dict],
        overrides: dict[int, dict] | None = None,
    ) -> None:
        directory = os.path.dirname(self.db_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        temporary = f"{self.db_path}.tmp-{os.getpid()}"
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = temporary + suffix
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
        connection = self._connect(temporary)
        try:
            connection.executescript(SCHEMA)
            connection.executemany(
                """
                INSERT INTO reports (
                    seq, ts, source, type, candidate_state,
                    duplicate_of, cluster_id, publishable,
                    watch_priority, data
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [_report_row(record) for record in records],
            )
            events = build_events(records)
            connection.executemany(
                """
                INSERT INTO events (
                    event_id, root_seq, type, state, first_ts,
                    last_ts, lat, lng, label, members, confirmed,
                    labels, locations
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [_event_row(event) for event in events],
            )
            connection.executemany(
                "INSERT OR REPLACE INTO event_seq (seq, event_id) VALUES (?, ?)",
                [
                    (int(seq), event["eventId"])
                    for event in events
                    for seq in event["seqs"]
                ],
            )
            connection.executemany(
                """
                INSERT OR REPLACE INTO overrides (
                    seq, action, lat, lng, label, reason
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    _override_row(seq, override)
                    for seq, override in (overrides or {}).items()
                ],
            )
            seq = max(
                (int(record.get("seq") or 0) for record in records),
                default=0,
            )
            built = datetime.now(timezone.utc).isoformat()
            connection.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("schema", str(SCHEMA_VERSION)),
                    ("builtAt", built),
                    ("seq", str(seq)),
                ],
            )
            connection.commit()
        finally:
            connection.close()
        if os.path.exists(self.db_path):
            try:
                previous = self._connect(self.db_path, wal=True)
                try:
                    previous.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    previous.close()
            except sqlite3.Error:
                pass
        os.replace(temporary, self.db_path)
        for suffix in ("-wal", "-shm"):
            try:
                os.remove(self.db_path + suffix)
            except OSError:
                pass
        final = self._connect(self.db_path, wal=True)
        try:
            final.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        finally:
            final.close()

    def rebuild(
        self,
        records: list[dict],
        overrides: dict[int, dict] | None = None,
    ) -> None:
        with self._lock:
            self._rebuild_full(records or [], overrides)

    def sync(
        self,
        records: list[dict],
        overrides: dict[int, dict] | None = None,
    ) -> dict:
        records = list(records or [])
        with self._lock:
            if self._needs_rebuild():
                self._rebuild_full(records, overrides)
                return {"reports": len(records), "rebuilt": True}
            connection = self._connect(self.db_path, wal=True)
            changed = 0
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = {
                    int(row["seq"]): row
                    for row in connection.execute(
                        """
                        SELECT seq, ts, source, type, candidate_state,
                               duplicate_of, cluster_id, publishable,
                               watch_priority, data
                        FROM reports
                        """
                    ).fetchall()
                }
                current = {int(record.get("seq") or 0): record for record in records}
                for seq in list(existing):
                    if seq not in current:
                        connection.execute(
                            "DELETE FROM reports WHERE seq = ?",
                            (seq,),
                        )
                        existing.pop(seq)
                        changed += 1
                for record in records:
                    row = _report_row(record)
                    seq = int(row[0])
                    previous = existing.get(seq)
                    if previous is not None and tuple(previous) == row:
                        continue
                    connection.execute(
                        """
                        INSERT INTO reports (
                            seq, ts, source, type, candidate_state,
                            duplicate_of, cluster_id, publishable,
                            watch_priority, data
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(seq) DO UPDATE SET
                            ts = excluded.ts,
                            source = excluded.source,
                            type = excluded.type,
                            candidate_state = excluded.candidate_state,
                            duplicate_of = excluded.duplicate_of,
                            cluster_id = excluded.cluster_id,
                            publishable = excluded.publishable,
                            watch_priority = excluded.watch_priority,
                            data = excluded.data
                        """,
                        row,
                    )
                    changed += 1
                events = build_events(records)
                event_rows = {event["eventId"]: _event_row(event) for event in events}
                current_events = {
                    str(row["event_id"]): tuple(row)
                    for row in connection.execute(
                        """
                        SELECT event_id, root_seq, type, state, first_ts,
                               last_ts, lat, lng, label, members, confirmed,
                               labels, locations
                        FROM events
                        """
                    ).fetchall()
                }
                for event_id in list(current_events):
                    if event_id not in event_rows:
                        connection.execute(
                            "DELETE FROM events WHERE event_id = ?",
                            (event_id,),
                        )
                        current_events.pop(event_id)
                        changed += 1
                for event_id, row in event_rows.items():
                    previous = current_events.get(event_id)
                    if previous is not None and tuple(previous) == row:
                        continue
                    connection.execute(
                        """
                        INSERT INTO events (
                            event_id, root_seq, type, state, first_ts,
                            last_ts, lat, lng, label, members, confirmed,
                            labels, locations
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(event_id) DO UPDATE SET
                            root_seq = excluded.root_seq,
                            type = excluded.type,
                            state = excluded.state,
                            first_ts = excluded.first_ts,
                            last_ts = excluded.last_ts,
                            lat = excluded.lat,
                            lng = excluded.lng,
                            label = excluded.label,
                            members = excluded.members,
                            confirmed = excluded.confirmed,
                            labels = excluded.labels,
                            locations = excluded.locations
                        """,
                        row,
                    )
                    changed += 1
                new_seq_map: dict[int, str] = {}
                for event in events:
                    for seq_value in event["seqs"]:
                        new_seq_map[int(seq_value)] = event["eventId"]
                current_seq_map = {
                    int(row["seq"]): str(row["event_id"])
                    for row in connection.execute(
                        "SELECT seq, event_id FROM event_seq"
                    ).fetchall()
                }
                for seq_value, event_id in current_seq_map.items():
                    if new_seq_map.get(seq_value) != event_id:
                        connection.execute(
                            "DELETE FROM event_seq WHERE seq = ?",
                            (seq_value,),
                        )
                        changed += 1
                for seq_value, event_id in new_seq_map.items():
                    if current_seq_map.get(seq_value) == event_id:
                        continue
                    connection.execute(
                        """
                        INSERT INTO event_seq (seq, event_id)
                        VALUES (?, ?)
                        ON CONFLICT(seq) DO UPDATE SET
                            event_id = excluded.event_id
                        """,
                        (seq_value, event_id),
                    )
                    changed += 1
                current_overrides = {
                    int(row["seq"]): tuple(row)
                    for row in connection.execute(
                        """
                        SELECT seq, action, lat, lng, label, reason
                        FROM overrides
                        """
                    ).fetchall()
                }
                new_overrides = {
                    int(seq): _override_row(seq, override)
                    for seq, override in (overrides or {}).items()
                }
                for seq in list(current_overrides):
                    if seq not in new_overrides:
                        connection.execute(
                            "DELETE FROM overrides WHERE seq = ?",
                            (seq,),
                        )
                        current_overrides.pop(seq)
                        changed += 1
                for seq, row in new_overrides.items():
                    if current_overrides.get(seq) == row:
                        continue
                    connection.execute(
                        """
                        INSERT INTO overrides (
                            seq, action, lat, lng, label, reason
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(seq) DO UPDATE SET
                            action = excluded.action,
                            lat = excluded.lat,
                            lng = excluded.lng,
                            label = excluded.label,
                            reason = excluded.reason
                        """,
                        row,
                    )
                    changed += 1
                built = datetime.now(timezone.utc).isoformat()
                seq = max(
                    (int(record.get("seq") or 0) for record in records),
                    default=0,
                )
                connection.execute(
                    """
                    INSERT INTO meta (key, value) VALUES ('schema', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(SCHEMA_VERSION),),
                )
                connection.execute(
                    """
                    INSERT INTO meta (key, value) VALUES ('builtAt', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (built,),
                )
                connection.execute(
                    """
                    INSERT INTO meta (key, value) VALUES ('seq', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(seq),),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return {"reports": len(records), "rebuilt": False, "changed": changed}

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

    @staticmethod
    def _summary(connection: sqlite3.Connection, source: str | None) -> dict:
        where = "WHERE source = ?" if source is not None else ""
        params: tuple = (source,) if source is not None else ()
        row = connection.execute(
            f"""
            SELECT
                COUNT(*) AS raw,
                COALESCE(SUM(CASE WHEN candidate_state = 'confirmed'
                    THEN 1 ELSE 0 END), 0) AS confirmed,
                COALESCE(SUM(CASE WHEN publishable = 0
                    AND duplicate_of IS NULL
                    AND candidate_state != 'stale'
                    THEN 1 ELSE 0 END), 0) AS candidates,
                COALESCE(SUM(CASE WHEN duplicate_of IS NOT NULL
                    THEN 1 ELSE 0 END), 0) AS duplicates,
                COALESCE(SUM(CASE WHEN candidate_state = 'watch'
                    THEN 1 ELSE 0 END), 0) AS watch,
                COALESCE(SUM(CASE WHEN candidate_state = 'watch'
                    AND watch_priority = 'high'
                    THEN 1 ELSE 0 END), 0) AS watch_high,
                COALESCE(SUM(CASE WHEN candidate_state = 'stale'
                    THEN 1 ELSE 0 END), 0) AS stale,
                COALESCE(SUM(CASE WHEN candidate_state = 'supporting'
                    THEN 1 ELSE 0 END), 0) AS supporting,
                COALESCE(SUM(CASE WHEN candidate_state = 'cleared'
                    THEN 1 ELSE 0 END), 0) AS cleared,
                COALESCE(SUM(CASE WHEN candidate_state = 'out_of_scope'
                    THEN 1 ELSE 0 END), 0) AS out_of_scope,
                COALESCE(SUM(CASE WHEN candidate_state = 'rejected'
                    THEN 1 ELSE 0 END), 0) AS rejected,
                COALESCE(SUM(CASE WHEN candidate_state = 'quarantined'
                    THEN 1 ELSE 0 END), 0) AS quarantined
            FROM reports
            {where}
            """,
            params,
        ).fetchone()
        return {
            "raw": int(row["raw"] or 0),
            "confirmed": int(row["confirmed"] or 0),
            "candidates": int(row["candidates"] or 0),
            "duplicates": int(row["duplicates"] or 0),
            "watch": int(row["watch"] or 0),
            "watchHigh": int(row["watch_high"] or 0),
            "stale": int(row["stale"] or 0),
            "supporting": int(row["supporting"] or 0),
            "cleared": int(row["cleared"] or 0),
            "outOfScope": int(row["out_of_scope"] or 0),
            "rejected": int(row["rejected"] or 0),
            "quarantined": int(row["quarantined"] or 0),
        }

    def records(
        self,
        after: int = 0,
        source: str | None = None,
        view: str = "grouped",
    ) -> dict:
        if not os.path.exists(self.db_path):
            return {
                "seq": 0,
                "incidents": [],
                "summary": {
                    "raw": 0,
                    "confirmed": 0,
                    "candidates": 0,
                    "duplicates": 0,
                    "watch": 0,
                    "watchHigh": 0,
                    "stale": 0,
                    "supporting": 0,
                    "cleared": 0,
                    "outOfScope": 0,
                    "rejected": 0,
                    "quarantined": 0,
                },
                "view": view,
                "builtAt": None,
            }
        connection = self._connect(self.db_path)
        try:
            seq_row = connection.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM reports"
            ).fetchone()
            seq = int(seq_row["seq"] or 0)
            summary = self._summary(connection, source)
            params: list = [int(after)]
            where = "WHERE r.seq > ?"
            if source is not None:
                where += " AND r.source = ?"
                params.append(source)
            rows = connection.execute(
                f"""
                SELECT r.data, e.root_seq AS event_root_seq,
                       e.labels AS event_labels,
                       e.locations AS event_locations
                FROM reports r
                LEFT JOIN event_seq es ON es.seq = r.seq
                LEFT JOIN events e ON e.event_id = es.event_id
                {where}
                ORDER BY r.seq
                """,
                params,
            ).fetchall()
            meta_row = connection.execute(
                "SELECT value FROM meta WHERE key = 'builtAt'"
            ).fetchone()
            built_at = meta_row["value"] if meta_row is not None else None
        except sqlite3.Error:
            return {
                "seq": 0,
                "incidents": [],
                "summary": {
                    "raw": 0,
                    "confirmed": 0,
                    "candidates": 0,
                    "duplicates": 0,
                    "watch": 0,
                    "watchHigh": 0,
                    "stale": 0,
                    "supporting": 0,
                    "cleared": 0,
                    "outOfScope": 0,
                    "rejected": 0,
                    "quarantined": 0,
                },
                "view": view,
                "builtAt": None,
            }
        finally:
            connection.close()
        selected = []
        for row in rows:
            try:
                record = json.loads(row["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if row["event_root_seq"] is not None:
                record["eventRootSeq"] = int(row["event_root_seq"] or 0)
            label = str(record.get("matchedLabel") or "").strip()
            try:
                labels = json.loads(row["event_labels"] or "[]")
            except (TypeError, json.JSONDecodeError):
                labels = []
            also = [
                item for item in labels
                if item and item != label
            ]
            if also:
                record["alsoLabels"] = also
            try:
                locations = json.loads(row["event_locations"] or "[]")
            except (TypeError, json.JSONDecodeError):
                locations = []
            if len(locations) > 1:
                record["alsoLocations"] = [
                    item for item in locations
                    if item.get("label") != label
                ]
            selected.append(record)
        if view != "raw":
            selected = grouped(selected)
        return {
            "seq": seq,
            "incidents": selected,
            "summary": summary,
            "view": view,
            "builtAt": built_at,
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
