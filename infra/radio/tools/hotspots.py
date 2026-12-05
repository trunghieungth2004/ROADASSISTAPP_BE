#!/usr/bin/env python3
import argparse
import glob
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
    incidents = [
        record for record in source
        if (moment(record.get("ts")) or since_utc) >= since_utc
        and not is_excluded(record)
        and record.get("candidateState") in {"confirmed", "watch"}
    ]
    transcripts = load_transcripts(runtime_dir, since_utc)
    mentions = exposure_counts(transcripts)

    groups: dict[str, dict] = {}
    for record in incidents:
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
            "hours": [],
            "lastSeen": None,
        })
        group["incidents"] += 1
        group["types"][str(record.get("type") or "?")] += 1
        group["states"][str(record.get("candidateState") or "?")] += 1
        group["precision"][
            str(record.get("locationPrecision") or "none")
        ] += 1
        stamp = moment(record.get("ts"))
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
            "mentions": mentions.get(group["key"], 0),
            "peakHour": hour,
            "peakShare": share,
            "lastSeen": group["lastSeen"],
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
            "incidents": len(incidents),
            "transcripts": len(transcripts),
            "roads": len(roads),
            "segments": sum(1 for item in roads if item["segmentId"]),
            "blackspots": sum(1 for item in roads if item["blackspot"]),
            "bottlenecks": sum(1 for item in roads if item["bottleneck"]),
            "precision": dict(Counter(
                str(record.get("locationPrecision") or "none")
                for record in incidents
            )),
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
            f"bottlenecks {report['totals']['bottlenecks']}"
        ),
        "",
        (
            f"{'road':32} {'inc':>4} {'acc':>4} {'con':>4} "
            f"{'obs':>4} {'conf':>4} {'ment':>5} {'peak':>5} "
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
    args = parser.parse_args()
    report = build(os.path.join(args.root, "runtime"), args.days, args.timezone)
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
