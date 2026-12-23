#!/usr/bin/env python3
import argparse
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def local_zone(name: str):
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return timezone(timedelta(hours=7))


def moment(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def minutes(value: str) -> int:
    hour, minute = value.strip().split(":")
    return int(hour) * 60 + int(minute)


def parse_windows(value: str) -> list[tuple[int, int]]:
    windows = []
    for part in (value or "").split(","):
        text = part.strip()
        if not text or "-" not in text:
            continue
        start, end = text.split("-", 1)
        try:
            windows.append((minutes(start), minutes(end)))
        except ValueError:
            continue
    return windows


def load_sources(root: str) -> list[dict]:
    for path in (
        os.path.join(root, "config", "sources.json"),
        os.path.join("/config", "sources.json"),
    ):
        try:
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, json.JSONDecodeError):
            continue
        sources = raw.get("sources") if isinstance(raw, dict) else raw
        if isinstance(sources, list):
            return [
                source for source in sources
                if isinstance(source, dict) and source.get("enabled") is not False
            ]
    return []


SEGMENT_NAME = re.compile(r"segment-(\d{8})-(\d{6})")


def segment_stamp(path: str) -> datetime | None:
    match = SEGMENT_NAME.search(os.path.basename(str(path)))
    if match is None:
        return None
    try:
        return datetime.strptime(
            match.group(1) + match.group(2),
            "%Y%m%d%H%M%S",
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_queue_segments(runtime: str, source_id: str) -> list[datetime] | None:
    path = os.path.join(runtime, "queue.db")
    if not os.path.isfile(path):
        return None
    try:
        connection = sqlite3.connect(path, timeout=5)
    except sqlite3.Error:
        return None
    try:
        rows = connection.execute(
            """
            SELECT path
            FROM jobs
            WHERE source_id = ?
              AND status IN ('DONE', 'SKIPPED', 'FAILED')
            """,
            (source_id,),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    stamps = {}
    for row in rows:
        stamp = segment_stamp(str(row[0] or ""))
        if stamp is None:
            continue
        stamps[stamp] = stamp
    return sorted(stamps.values())


def load_segments(runtime: str, source_id: str) -> list[datetime]:
    stamps = {}
    pattern = os.path.join(runtime, "transcripts", source_id, "*.jsonl")
    for path in glob.glob(pattern):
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
                stamp = moment(row.get("segmentStart") or row.get("ts"))
                if stamp is None:
                    continue
                key = str(row.get("segment") or row.get("segmentStart") or stamp)
                stamps[key] = stamp
    return sorted(stamps.values())


def boot_info() -> dict:
    uptime = 0.0
    try:
        with open("/proc/uptime", encoding="utf-8") as handle:
            uptime = float(handle.read().split()[0])
    except (OSError, ValueError):
        uptime = 0.0
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as handle:
            boot_id = handle.read().strip()
    except OSError:
        boot_id = None
    started = datetime.fromtimestamp(
        time.time() - uptime,
        tz=timezone.utc,
    )
    return {
        "bootId": boot_id,
        "bootAt": started,
        "uptimeSeconds": round(uptime, 1),
    }


def boot_intervals(boot_at: datetime, until: datetime) -> list[tuple[datetime, datetime]]:
    try:
        result = subprocess.run(
            ["journalctl", "--list-boots", "-o", "json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return [(boot_at, until.astimezone(timezone.utc))]
    intervals = []
    for line in result.stdout.splitlines():
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows = payload if isinstance(payload, list) else [payload]
        for row in rows:
            try:
                first = float(row["first_entry"]) / 1_000_000
                last = float(row["last_entry"]) / 1_000_000
            except (TypeError, ValueError, KeyError):
                continue
            start = datetime.fromtimestamp(min(first, last), tz=timezone.utc)
            end = datetime.fromtimestamp(max(first, last), tz=timezone.utc)
            intervals.append((start, end))
    if not intervals:
        return [(boot_at, until.astimezone(timezone.utc))]
    intervals.sort()
    return intervals


def is_up(moment: datetime, boots: list[tuple[datetime, datetime]]) -> bool:
    for start, end in boots:
        if start <= moment <= end:
            return True
    return False


def intervals(
    windows: list[tuple[int, int]],
    days: int,
    zone,
    until: datetime,
) -> list[tuple[datetime, datetime]]:
    today = until.astimezone(zone).date()
    first = today - timedelta(days=max(0, days - 1))
    since = datetime(
        first.year,
        first.month,
        first.day,
        tzinfo=zone,
    )
    result = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        for begin, finish in windows:
            start = datetime(
                day.year,
                day.month,
                day.day,
                begin // 60,
                begin % 60,
                tzinfo=zone,
            )
            end = datetime(
                day.year,
                day.month,
                day.day,
                finish // 60,
                finish % 60,
                tzinfo=zone,
            )
            if end <= start:
                end += timedelta(days=1)
            start = max(start, since)
            end = min(end, until.astimezone(zone))
            if start < end:
                result.append((start, end))
    result.sort()
    merged = []
    for start, end in result:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def source_report(
    source: dict,
    segments: list[datetime],
    windows: list[tuple[int, int]],
    days: int,
    zone,
    until: datetime,
    boots: list[tuple[datetime, datetime]],
    gap_seconds: int,
) -> dict:
    spans = intervals(windows, days, zone, until)
    inside = [
        stamp for stamp in segments
        if any(start <= stamp.astimezone(zone) <= end for start, end in spans)
    ]
    buckets = {
        stamp.astimezone(zone).replace(second=0, microsecond=0)
        for stamp in inside
    }
    scheduled = sum((end - start).total_seconds() for start, end in spans)
    observed = len(buckets) * 60
    gaps = []
    for start, end in spans:
        points = [start]
        points.extend(
            stamp.astimezone(zone)
            for stamp in inside
            if start <= stamp.astimezone(zone) <= end
        )
        points.append(end)
        for before, after in zip(points, points[1:]):
            seconds = (after - before).total_seconds()
            if seconds <= gap_seconds:
                continue
            midpoint = before.astimezone(timezone.utc) + (
                after - before
            ) / 2
            kind = "capture_gap" if is_up(midpoint, boots) else "host_down"
            gaps.append({
                "from": before.isoformat(),
                "to": after.isoformat(),
                "seconds": round(seconds),
                "kind": kind,
            })
    gaps.sort(key=lambda item: item["seconds"], reverse=True)
    return {
        "id": source.get("id"),
        "name": source.get("name"),
        "windows": source.get("windows") or "",
        "segments": len(inside),
        "scheduledSeconds": round(scheduled),
        "observedSeconds": round(observed),
        "coverage": round(observed / scheduled, 3) if scheduled else 0,
        "first": inside[0].isoformat() if inside else None,
        "last": inside[-1].isoformat() if inside else None,
        "maxGapSeconds": gaps[0]["seconds"] if gaps else 0,
        "gaps": gaps,
        "hours": dict(sorted(Counter(
            stamp.astimezone(zone).hour for stamp in inside
        ).items())),
    }


def build(root: str, days: int, timezone_name: str, gap_minutes: int) -> dict:
    zone = local_zone(timezone_name)
    now = datetime.now(zone)
    boot = boot_info()
    boots = boot_intervals(boot["bootAt"], now)
    runtime = os.path.join(root, "runtime")
    sources = []
    for source in load_sources(root):
        source_id = str(source.get("id") or "")
        if not source_id:
            continue
        segments = load_queue_segments(runtime, source_id)
        if segments is None:
            segments = load_segments(runtime, source_id)
        sources.append(source_report(
            source,
            segments,
            parse_windows(str(source.get("windows") or "")),
            days,
            zone,
            now,
            boots,
            max(1, gap_minutes) * 60,
        ))
    gaps = sorted(
        (
            {"source": source["id"], **gap}
            for source in sources
            for gap in source["gaps"]
        ),
        key=lambda item: item["seconds"],
        reverse=True,
    )
    return {
        "generated": datetime.now(timezone.utc).isoformat(),
        "window": {
            "days": days,
            "from": (
                now - timedelta(days=max(0, days - 1))
            ).replace(hour=0, minute=0, second=0, microsecond=0).isoformat(),
            "to": now.isoformat(),
            "timezone": timezone_name,
        },
        "host": {
            "bootId": boot["bootId"],
            "bootAt": boot["bootAt"].isoformat(),
            "uptimeSeconds": boot["uptimeSeconds"],
        },
        "sources": sources,
        "gaps": gaps,
    }


def render(report: dict) -> str:
    zone = local_zone(report["window"]["timezone"])

    def local(value: str) -> str:
        parsed = moment(value)
        return parsed.astimezone(zone).strftime("%Y-%m-%d %H:%M") if parsed else "-"

    lines = [
        (
            f"window {local(report['window']['from'])} .. "
            f"{local(report['window']['to'])}  "
            f"boot {local(report['host']['bootAt'])}  "
            f"uptime {report['host']['uptimeSeconds'] / 3600:.1f}h"
        ),
        "",
        (
            f"{'source':8} {'windows':14} {'seg':>5} {'sched':>6} "
            f"{'obs':>6} {'cov':>6} {'maxgap':>7}"
        ),
    ]
    for source in report["sources"]:
        lines.append(
            f"{str(source['id']):8} {source['windows'][:14]:14} "
            f"{source['segments']:>5} "
            f"{source['scheduledSeconds'] / 60:>6.0f} "
            f"{source['observedSeconds'] / 60:>6.0f} "
            f"{source['coverage']:>6.0%} "
            f"{source['maxGapSeconds']:>7}"
        )
    if report["gaps"]:
        lines.append("")
        lines.append("gaps")
        for gap in report["gaps"][:20]:
            lines.append(
                f"{str(gap['source']):8} "
                f"{local(gap['from'])} .. {local(gap['to'])} "
                f"{gap['seconds'] / 60:>6.0f}m {gap['kind']}"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    parser.add_argument("--gap-minutes", type=int, default=5)
    parser.add_argument("--output", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = build(
        args.root,
        max(1, args.days),
        args.timezone,
        args.gap_minutes,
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
        print(render(report))
        if args.output:
            print(f"\nreport {args.output}")


if __name__ == "__main__":
    main()
