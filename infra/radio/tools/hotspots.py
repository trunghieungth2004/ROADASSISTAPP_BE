#!/usr/bin/env python3
import argparse
import glob
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.projection import build_events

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
GENERIC_KEYS = {
    "dong",
    "tien",
    "dinh",
    "thuong",
    "trung",
    "nam hai",
    "duong chua",
    "duong lien",
    "pho binh",
    "duong quan ly",
    "duong van hanh",
}
ROAD_KINDS = {"road", "bridge", "tunnel"}
BLACKSPOT_ACCIDENTS = 2
BOTTLENECK_CONGESTION = 3
BOTTLENECK_SHARE = 0.5


def normalise(value: str) -> str:
    import re
    import unicodedata

    text = (value or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Mn")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


STRIP_PREFIXES = (
    "duong",
    "pho",
    "dai lo",
    "tinh lo",
    "huyen lo",
    "hem",
    "kiet",
    "nga ba",
    "nga tu",
    "nut giao",
    "quoc lo",
    "xa lo",
    "cao toc",
)


def base_name(value: str) -> str:
    text = normalise(value)
    for prefix in STRIP_PREFIXES:
        if text.startswith(f"{prefix} "):
            candidate = text[len(prefix) + 1:]
            if len(candidate) >= 4:
                return candidate
    return text


def road_key(name: str) -> str:
    key = base_name(name)
    return key if key not in GENERIC_KEYS else ""


def moment(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def local_zone(name: str):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return timezone(timedelta(hours=7))


def resolve_runtime(root: str) -> str:
    configured = os.getenv("RADIO_DATA_DIR", "").strip()
    if configured and os.path.isdir(configured):
        return configured
    local = os.path.join(root, "runtime")
    if os.path.exists(os.path.join(local, "incidents.jsonl")):
        return local
    if os.path.isdir("/data"):
        return "/data"
    return local


def load_incidents(runtime_dir: str) -> list[dict]:
    path = os.path.join(runtime_dir, "incidents.jsonl")
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows


def ensure_projection(runtime_dir: str, force: bool = False) -> str:
    database = os.path.join(runtime_dir, "radio.db")
    ledger = os.path.join(runtime_dir, "incidents.jsonl")
    if not force and os.path.exists(database):
        if not os.path.exists(ledger):
            return database
        if os.path.getmtime(database) >= os.path.getmtime(ledger):
            return database
    import sys
    from dataclasses import replace

    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from app.config import load_settings
    from app.geocode import HCMC_BOUNDS, Gazetteer, normalise
    from app.incidents import IncidentStore, load_overrides
    from app.projection import IncidentProjection

    settings = replace(
        load_settings(),
        data_dir=runtime_dir,
        transcript_dir=os.path.join(runtime_dir, "transcripts"),
    )
    if not os.path.exists(settings.gazetteer_path):
        local = os.path.join(ROOT, "data", "hcmc_gazetteer.json")
        if os.path.exists(local):
            settings = replace(settings, gazetteer_path=local)
    ward_names = set()
    if os.path.exists(settings.gazetteer_path):
        gazetteer = Gazetteer(settings.gazetteer_path, HCMC_BOUNDS)
        ward_names = {
            normalise(entry.name)
            for entry in gazetteer.entries
            if entry.kind == "ward"
        }
    overrides = load_overrides(
        os.path.join(runtime_dir, "location-overrides.json"),
    )
    store = IncidentStore(
        settings,
        max_records=2000,
        ward_names=ward_names,
        overrides=overrides,
    )
    projection = IncidentProjection(runtime_dir, database)
    projection.rebuild(
        store.since(0, view="raw").get("incidents") or [],
        overrides,
    )
    return database


def load_projected_incidents(runtime_dir: str) -> list[dict]:
    database = ensure_projection(runtime_dir)
    if not os.path.exists(database):
        return []
    connection = sqlite3.connect(database, timeout=30)
    connection.row_factory = sqlite3.Row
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


def load_transcripts(runtime_dir: str, since: datetime | None) -> list[dict]:
    rows = []
    for path in glob.glob(
        os.path.join(runtime_dir, "transcripts", "*", "*.jsonl"),
    ):
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    stamp = moment(row.get("ts"))
                    if since and (stamp is None or stamp < since):
                        continue
                    rows.append(row)
        except OSError:
            continue
    return rows


def exposure_counts(rows: list[dict]) -> Counter:
    counts = Counter()
    for row in rows:
        seen = set()
        for candidate in row.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            if str(candidate.get("kind") or "") not in ROAD_KINDS:
                continue
            key = road_key(str(candidate.get("name") or ""))
            if not key or len(key) < 5:
                continue
            seen.add(key)
        counts.update(seen)
    return counts


def is_excluded(record: dict) -> bool:
    label = normalise(str(record.get("matchedLabel") or ""))
    return any(term in label for term in EXCLUDED_TERMS)


def is_fallback(record: dict) -> bool:
    value = record.get("fallback")
    if isinstance(value, bool):
        return value
    return str(record.get("engine") or "") == "cloudflare"


def peak_window(hours: list[int]) -> tuple[int, float]:
    if not hours:
        return -1, 0.0
    histogram = Counter(hours)
    best_hour = 0
    best_score = -1
    for hour in range(24):
        score = histogram[hour] + histogram[(hour + 1) % 24]
        if score > best_score:
            best_score = score
            best_hour = hour
    total = len(hours)
    return best_hour, round(best_score / total, 3) if total else 0.0


def build(
    runtime_dir: str,
    days: int,
    timezone_name: str,
    incidents: list[dict] | None = None,
) -> dict:
    zone = local_zone(timezone_name)
    now = datetime.now(zone)
    since = (
        now - timedelta(days=days)
    ).replace(hour=0, minute=0, second=0, microsecond=0)
    since_utc = since.astimezone(timezone.utc)
    source = incidents if incidents is not None else load_incidents(runtime_dir)
    confirmed = [
        record for record in source
        if (moment(record.get("ts")) or since_utc) >= since_utc
        and not is_excluded(record)
        and record.get("candidateState") == "confirmed"
    ]
    events = build_events(confirmed)
    by_seq = {
        int(record.get("seq") or 0): record
        for record in confirmed
    }
    transcripts = load_transcripts(runtime_dir, since_utc)
    mentions = exposure_counts(transcripts)

    groups: dict[str, dict] = {}
    for event in events:
        record = by_seq.get(int(event.get("rootSeq") or 0))
        if record is None:
            continue
        label = str(record.get("matchedLabel") or "").strip()
        key = road_key(label)
        if not key:
            continue
        segment = str(record.get("segmentId") or "").strip()
        group_id = segment or f"road:{key}"
        group = groups.setdefault(group_id, {
            "id": group_id,
            "segmentId": segment or None,
            "key": key,
            "road": label,
            "lat": record.get("lat"),
            "lng": record.get("lng"),
            "incidents": 0,
            "types": Counter(),
            "states": Counter(),
            "precision": Counter(),
            "engines": Counter(),
            "fallback": 0,
            "hours": [],
            "lastSeen": None,
            "also": set(),
        })
        group["incidents"] += 1
        group["types"][str(event.get("type") or "?")] += 1
        group["states"][str(event.get("state") or "?")] += 1
        group["precision"][
            str(record.get("locationPrecision") or "none")
        ] += 1
        group["engines"][str(record.get("engine") or "?")] += 1
        if is_fallback(record):
            group["fallback"] += 1
        for other in event.get("labels") or []:
            if other and other != label:
                group["also"].add(other)
        stamp = moment(event.get("lastTs") or record.get("ts"))
        if stamp is not None:
            group["hours"].append(stamp.astimezone(zone).hour)
            if (
                group["lastSeen"] is None or
                stamp > moment(group["lastSeen"])
            ):
                group["lastSeen"] = stamp.isoformat()

    roads = []
    for group in groups.values():
        hour, share = peak_window(group["hours"])
        accidents = group["types"].get("ACCIDENT", 0)
        congestion = group["types"].get("CONGESTION", 0)
        roads.append({
            "id": group["id"],
            "segmentId": group["segmentId"],
            "key": group["key"],
            "road": group["road"],
            "lat": group["lat"],
            "lng": group["lng"],
            "incidents": group["incidents"],
            "accident": accidents,
            "congestion": congestion,
            "obstruction": group["types"].get("OBSTRUCTION", 0),
            "flood": group["types"].get("FLOOD", 0),
            "confirmed": group["states"].get("confirmed", 0),
            "watch": group["states"].get("watch", 0),
            "precision": dict(group["precision"]),
            "engines": dict(group["engines"]),
            "fallback": group["fallback"],
            "mentions": mentions.get(group["key"], 0),
            "peakHour": hour,
            "peakShare": share,
            "lastSeen": group["lastSeen"],
            "also": sorted(group["also"]),
            "blackspot": accidents >= BLACKSPOT_ACCIDENTS,
            "bottleneck": (
                congestion >= BOTTLENECK_CONGESTION and
                share >= BOTTLENECK_SHARE
            ),
        })
    roads.sort(key=lambda item: (
        -item["incidents"],
        -item["accident"],
        item["road"],
    ))
    return {
        "generated": datetime.now(timezone.utc).isoformat(),
        "window": {
            "days": days,
            "from": since.isoformat(),
            "to": now.isoformat(),
            "timezone": timezone_name,
        },
        "totals": {
            "incidents": len(events),
            "reports": len(confirmed),
            "transcripts": len(transcripts),
            "roads": len(roads),
            "segments": sum(1 for item in roads if item["segmentId"]),
            "blackspots": sum(1 for item in roads if item["blackspot"]),
            "bottlenecks": sum(1 for item in roads if item["bottleneck"]),
            "precision": dict(Counter(
                str(record.get("locationPrecision") or "none")
                for record in (
                    by_seq.get(int(event.get("rootSeq") or 0))
                    for event in events
                )
                if record is not None
            )),
            "engines": dict(Counter(
                str(record.get("engine") or "?")
                for record in (
                    by_seq.get(int(event.get("rootSeq") or 0))
                    for event in events
                )
                if record is not None
            )),
            "fallback": sum(
                1 for record in (
                    by_seq.get(int(event.get("rootSeq") or 0))
                    for event in events
                )
                if record is not None and is_fallback(record)
            ),
        },
        "roads": roads,
    }


def render(report: dict, limit: int) -> str:
    lines = [
        (
            f"window {report['window']['from'][:10]} .. "
            f"{report['window']['to'][:10]}  "
            f"incidents {report['totals']['incidents']}  "
            f"roads {report['totals']['roads']}  "
            f"segments {report['totals']['segments']}  "
            f"blackspots {report['totals']['blackspots']}  "
            f"bottlenecks {report['totals']['bottlenecks']}  "
            f"fallback {report['totals'].get('fallback', 0)}"
        ),
        "",
        (
            f"{'road':32} {'inc':>4} {'acc':>4} {'con':>4} "
            f"{'obs':>4} {'conf':>4} {'cf':>3} {'ment':>5} {'peak':>5} "
            f"{'seg':>3} {'flag':>10}"
        ),
    ]
    for item in report["roads"][:limit]:
        flag = ""
        if item["blackspot"]:
            flag += "BLACKSPOT"
        if item["bottleneck"]:
            flag += " BOTTLENECK"
        peak = (
            f"{item['peakHour']:02d}h {item['peakShare']:.0%}"
            if item["peakHour"] >= 0 else "-"
        )
        lines.append(
            f"{item['road'][:32]:32} {item['incidents']:>4} "
            f"{item['accident']:>4} {item['congestion']:>4} "
            f"{item['obstruction']:>4} {item['confirmed']:>4} "
            f"{item.get('fallback', 0):>3} "
            f"{item['mentions']:>5} {peak:>5} "
            f"{'Y' if item['segmentId'] else '-':>3} {flag:>10}"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--output", default="")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    runtime_dir = resolve_runtime(args.root)
    incidents = (
        load_incidents(runtime_dir)
        if args.raw
        else load_projected_incidents(runtime_dir)
    )
    report = build(
        runtime_dir,
        args.days,
        args.timezone,
        incidents=incidents,
    )
    if args.output:
        path = args.output
        if not os.path.isabs(path):
            path = os.path.join(args.root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report, args.limit))
        if args.output:
            print(f"\nreport {args.output}")


if __name__ == "__main__":
    main()
