#!/usr/bin/env python3
import argparse
import json
import math
import re
import shlex
import sqlite3
import statistics
import subprocess
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path


REMOTE_SCRIPT = r'''
import json
import sqlite3

db = sqlite3.connect("file:runtime/radio.db?mode=ro", uri=True)
db.row_factory = sqlite3.Row
reports = []
for row in db.execute(
    "SELECT seq, ts, source, type, candidate_state, data FROM reports"
):
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        data = {}
    reports.append({
        "seq": row["seq"],
        "ts": row["ts"],
        "source": row["source"],
        "type": row["type"],
        "state": row["candidate_state"],
        "segmentStart": data.get("segmentStart"),
        "label": data.get("matchedLabel"),
        "lat": data.get("lat"),
        "lng": data.get("lng"),
        "quality": data.get("locationQuality"),
        "publishable": bool(data.get("publishable")),
        "confidence": data.get("confidence"),
        "fallback": bool(data.get("fallback")),
        "quote": data.get("quote") or "",
    })
events = []
for row in db.execute(
    "SELECT event_id, root_seq, type, state, first_ts, last_ts, "
    "lat, lng, label, members, confirmed, labels FROM events"
):
    events.append(dict(row))
print(json.dumps({"reports": reports, "events": events}, ensure_ascii=False))
'''


def parse_time(value):
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def parse_since(value, now):
    text = str(value or "").strip().lower()
    if text in {"", "now"}:
        return now
    if text == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    match = re.fullmatch(r"(\d+)([mhd])", text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        if unit == "m":
            return now - timedelta(minutes=amount)
        if unit == "h":
            return now - timedelta(hours=amount)
        return now - timedelta(days=amount)
    moment = parse_time(value)
    if moment is None:
        raise ValueError(f"invalid time: {value}")
    return moment


def normalise(text):
    value = (text or "").lower().replace("đ", "d")
    value = unicodedata.normalize("NFD", value)
    value = "".join(
        char for char in value
        if unicodedata.category(char) != "Mn"
    )
    return re.sub(r"[^a-z0-9 ]+", " ", value).strip()


def similarity(left, right):
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, normalise(left), normalise(right)).ratio()


def haversine_meters(lat1, lng1, lat2, lng2):
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2)
        * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction / 100
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    return (
        ordered[lower] * (upper - position)
        + ordered[upper] * (position - lower)
    )


def load_db(path):
    database = Path(path).expanduser().resolve()
    if not database.exists():
        raise FileNotFoundError(str(database))
    connection = sqlite3.connect(
        f"file:{database}?mode=ro",
        uri=True,
    )
    connection.row_factory = sqlite3.Row
    reports = []
    for row in connection.execute(
        "SELECT seq, ts, source, type, candidate_state, data FROM reports"
    ):
        try:
            data = json.loads(row["data"])
        except (TypeError, ValueError):
            data = {}
        reports.append({
            "seq": row["seq"],
            "ts": row["ts"],
            "source": row["source"],
            "type": row["type"],
            "state": row["candidate_state"],
            "segmentStart": data.get("segmentStart"),
            "label": data.get("matchedLabel"),
            "lat": data.get("lat"),
            "lng": data.get("lng"),
            "quality": data.get("locationQuality"),
            "publishable": bool(data.get("publishable")),
            "confidence": data.get("confidence"),
            "fallback": bool(data.get("fallback")),
            "quote": data.get("quote") or "",
        })
    events = []
    for row in connection.execute(
        "SELECT event_id, root_seq, type, state, first_ts, last_ts, "
        "lat, lng, label, members, confirmed, labels FROM events"
    ):
        events.append(dict(row))
    connection.close()
    return {"reports": reports, "events": events}


def load_remote(host, root, key):
    if root.startswith("~/"):
        command = f'cd "$HOME/{root[2:]}" && python3 -'
    else:
        command = f"cd {shlex.quote(root)} && python3 -"
    result = subprocess.run(
        [
            "ssh",
            "-i",
            str(Path(key).expanduser()),
            "-o",
            "BatchMode=yes",
            host,
            command,
        ],
        input=REMOTE_SCRIPT,
        text=True,
        capture_output=True,
        timeout=120,
    )
    if result.returncode != 0:
        message = result.stderr.strip() or "remote audit failed"
        raise RuntimeError(message)
    return json.loads(result.stdout)


def prepare(data, side, since, until):
    reports = []
    for item in data.get("reports", []):
        moment = parse_time(item.get("segmentStart") or item.get("ts"))
        if moment is None or moment < since or moment > until:
            continue
        item = dict(item)
        item["side"] = side
        item["_time"] = moment
        reports.append(item)
    events = []
    for item in data.get("events", []):
        moment = parse_time(item.get("first_ts"))
        last = parse_time(item.get("last_ts")) or moment
        if moment is None or last is None or last < since or moment > until:
            continue
        item = dict(item)
        try:
            labels = set(json.loads(item.get("labels") or "[]"))
        except (TypeError, ValueError):
            labels = set()
        if not labels and item.get("label"):
            labels = {item["label"]}
        item["_time"] = moment
        item["_labels"] = labels
        events.append(item)
    return reports, events


def cluster_reports(reports, tolerance, threshold):
    groups = []
    by_source = {}
    for report in reports:
        by_source.setdefault(report["source"], []).append(report)
    for source in sorted(by_source):
        rows = sorted(by_source[source], key=lambda item: item["_time"])
        parent = list(range(len(rows)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left, right):
            left_root = find(left)
            right_root = find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for left in range(len(rows)):
            for right in range(left + 1, len(rows)):
                delta = (
                    rows[right]["_time"] - rows[left]["_time"]
                ).total_seconds()
                if delta > tolerance:
                    break
                if similarity(
                    rows[left].get("quote", ""),
                    rows[right].get("quote", ""),
                ) < threshold:
                    continue
                union(left, right)
        clustered = {}
        for index, report in enumerate(rows):
            clustered.setdefault(find(index), []).append(report)
        groups.extend(clustered.values())
    return groups


def labels_for(cluster, side):
    return {
        item["label"]
        for item in cluster
        if item["side"] == side and item.get("label")
    }


def publishable_for(cluster, side):
    return {
        item["label"]
        for item in cluster
        if item["side"] == side
        and item.get("label")
        and item.get("publishable")
    }


def compare_reports(
    pi_reports,
    local_reports,
    since,
    until,
    tolerance=75,
    threshold=0.72,
    top=10,
):
    reports = list(pi_reports) + list(local_reports)
    clusters = cluster_reports(reports, tolerance, threshold)
    both = [
        cluster for cluster in clusters
        if {item["side"] for item in cluster} == {"pi", "local"}
    ]
    only_pi = [
        cluster for cluster in clusters
        if {item["side"] for item in cluster} == {"pi"}
    ]
    only_local = [
        cluster for cluster in clusters
        if {item["side"] for item in cluster} == {"local"}
    ]
    exact = 0
    partial = 0
    disjoint = 0
    label_intersection = 0
    label_union = 0
    publishable_mismatch = 0
    pi_only_publishable = 0
    local_only_publishable = 0
    coordinates = []
    quote_scores = []
    timing = []
    label_differences = []
    coordinate_differences = []
    for cluster in both:
        pi_labels = labels_for(cluster, "pi")
        local_labels = labels_for(cluster, "local")
        label_intersection += len(pi_labels & local_labels)
        label_union += len(pi_labels | local_labels)
        if pi_labels == local_labels:
            exact += 1
        elif pi_labels & local_labels:
            partial += 1
        else:
            disjoint += 1
        pi_publishable = publishable_for(cluster, "pi")
        local_publishable = publishable_for(cluster, "local")
        if pi_publishable != local_publishable:
            publishable_mismatch += 1
        pi_only_publishable += len(pi_publishable - local_publishable)
        local_only_publishable += len(local_publishable - pi_publishable)
        if pi_labels != local_labels:
            moment = max(item["_time"] for item in cluster)
            label_differences.append({
                "time": moment.isoformat(),
                "source": cluster[0]["source"],
                "pi": sorted(pi_labels),
                "local": sorted(local_labels),
                "piQuote": next(
                    (item.get("quote", "") for item in cluster
                     if item["side"] == "pi"),
                    "",
                )[:160],
                "localQuote": next(
                    (item.get("quote", "") for item in cluster
                     if item["side"] == "local"),
                    "",
                )[:160],
            })
        for label in pi_labels & local_labels:
            pi_points = [
                item for item in cluster
                if item["side"] == "pi"
                and item.get("label") == label
                and isinstance(item.get("lat"), (int, float))
                and isinstance(item.get("lng"), (int, float))
            ]
            local_points = [
                item for item in cluster
                if item["side"] == "local"
                and item.get("label") == label
                and isinstance(item.get("lat"), (int, float))
                and isinstance(item.get("lng"), (int, float))
            ]
            for pi_point in pi_points:
                for local_point in local_points:
                    distance = haversine_meters(
                        pi_point["lat"],
                        pi_point["lng"],
                        local_point["lat"],
                        local_point["lng"],
                    )
                    coordinates.append(distance)
                    if distance > 500:
                        coordinate_differences.append({
                            "time": max(
                                item["_time"] for item in cluster
                            ).isoformat(),
                            "label": label,
                            "meters": round(distance, 1),
                            "pi": [
                                pi_point["lat"],
                                pi_point["lng"],
                            ],
                            "local": [
                                local_point["lat"],
                                local_point["lng"],
                            ],
                        })
        pi_quotes = [
            item.get("quote", "") for item in cluster
            if item["side"] == "pi"
        ]
        local_quotes = [
            item.get("quote", "") for item in cluster
            if item["side"] == "local"
        ]
        if pi_quotes and local_quotes:
            quote_scores.append(max(
                similarity(pi_quote, local_quote)
                for pi_quote in pi_quotes
                for local_quote in local_quotes
            ))
        pi_times = [
            item["_time"] for item in cluster if item["side"] == "pi"
        ]
        local_times = [
            item["_time"] for item in cluster if item["side"] == "local"
        ]
        if pi_times and local_times:
            timing.append(min(
                abs((pi_time - local_time).total_seconds())
                for pi_time in pi_times
                for local_time in local_times
            ))
    pi_only_publishable_clusters = sum(
        1 for cluster in only_pi
        if any(item.get("publishable") for item in cluster)
    )
    local_only_publishable_clusters = sum(
        1 for cluster in only_local
        if any(item.get("publishable") for item in cluster)
    )
    pi_only_publishable_reports = sum(
        1 for cluster in only_pi for item in cluster
        if item.get("publishable")
    )
    local_only_publishable_reports = sum(
        1 for cluster in only_local for item in cluster
        if item.get("publishable")
    )
    micro_f1 = (
        2 * label_intersection / (label_intersection + label_union)
        if label_union else None
    )
    providers = {}
    for side, rows in (("pi", pi_reports), ("local", local_reports)):
        providers[side] = {}
        for source in sorted({item["source"] for item in rows}):
            source_rows = [
                item for item in rows if item["source"] == source
            ]
            providers[side][source] = {
                "reports": len(source_rows),
                "fallback": sum(
                    1 for item in source_rows if item.get("fallback")
                ),
                "gemini": sum(
                    1 for item in source_rows if not item.get("fallback")
                ),
                "publishable": sum(
                    1 for item in source_rows
                    if item.get("publishable")
                ),
            }
    only_pi_labels = [
        {
            "time": item["_time"].isoformat(),
            "source": item["source"],
            "type": item["type"],
            "label": item.get("label"),
            "quote": item.get("quote", "")[:160],
        }
        for cluster in only_pi for item in cluster
    ]
    only_local_labels = [
        {
            "time": item["_time"].isoformat(),
            "source": item["source"],
            "type": item["type"],
            "label": item.get("label"),
            "quote": item.get("quote", "")[:160],
        }
        for cluster in only_local for item in cluster
    ]
    return {
        "window": {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "piReports": len(pi_reports),
            "localReports": len(local_reports),
            "piPublishable": sum(
                1 for item in pi_reports if item.get("publishable")
            ),
            "localPublishable": sum(
                1 for item in local_reports if item.get("publishable")
            ),
        },
        "coverage": {
            "clusters": len(clusters),
            "both": len(both),
            "piOnly": len(only_pi),
            "localOnly": len(only_local),
        },
        "labels": {
            "exact": exact,
            "partial": partial,
            "disjoint": disjoint,
            "microF1": round(micro_f1, 4) if micro_f1 is not None else None,
            "publishableMismatch": publishable_mismatch,
            "piOnlyPublishableLabels": pi_only_publishable,
            "localOnlyPublishableLabels": local_only_publishable,
            "piOnlyPublishableClusters": pi_only_publishable_clusters,
            "localOnlyPublishableClusters": local_only_publishable_clusters,
            "piOnlyPublishableReports": pi_only_publishable_reports,
            "localOnlyPublishableReports": local_only_publishable_reports,
        },
        "coordinates": {
            "pairs": len(coordinates),
            "mean": round(statistics.mean(coordinates), 1)
            if coordinates else None,
            "p50": round(percentile(coordinates, 50), 1)
            if coordinates else None,
            "p90": round(percentile(coordinates, 90), 1)
            if coordinates else None,
            "p95": round(percentile(coordinates, 95), 1)
            if coordinates else None,
            "max": round(max(coordinates), 1) if coordinates else None,
            "over100": sum(1 for value in coordinates if value > 100),
            "over500": sum(1 for value in coordinates if value > 500),
            "over1000": sum(1 for value in coordinates if value > 1000),
        },
        "quotes": {
            "mean": round(statistics.mean(quote_scores), 4)
            if quote_scores else None,
            "p10": round(percentile(quote_scores, 10), 4)
            if quote_scores else None,
            "p50": round(percentile(quote_scores, 50), 4)
            if quote_scores else None,
            "p90": round(percentile(quote_scores, 90), 4)
            if quote_scores else None,
        },
        "timing": {
            "mean": round(statistics.mean(timing), 1) if timing else None,
            "p50": round(percentile(timing, 50), 1) if timing else None,
            "p90": round(percentile(timing, 90), 1) if timing else None,
            "max": round(max(timing), 1) if timing else None,
        },
        "providers": providers,
        "top": {
            "labelDifferences": sorted(
                label_differences,
                key=lambda item: item["time"],
                reverse=True,
            )[:top],
            "coordinateDifferences": sorted(
                coordinate_differences,
                key=lambda item: item["meters"],
                reverse=True,
            )[:top],
            "onlyPi": sorted(
                only_pi_labels,
                key=lambda item: item["time"],
                reverse=True,
            )[:top],
            "onlyLocal": sorted(
                only_local_labels,
                key=lambda item: item["time"],
                reverse=True,
            )[:top],
        },
    }


def compare_events(
    pi_events,
    local_events,
    since,
    until,
    window=600,
    top=10,
):
    used_pi = set()
    used_local = set()
    matched = 0
    exact = 0
    partial = 0
    state_difference = 0
    examples = []
    for pi_index, pi_event in enumerate(pi_events):
        best = None
        for local_index, local_event in enumerate(local_events):
            if local_index in used_local:
                continue
            if local_event["type"] != pi_event["type"]:
                continue
            delta = abs(
                (local_event["_time"] - pi_event["_time"]).total_seconds()
            )
            if delta > window:
                continue
            overlap = len(
                pi_event["_labels"] & local_event["_labels"]
            )
            if overlap == 0:
                continue
            if best is None or (overlap, -delta) > (best[0], -best[1]):
                best = (overlap, delta, local_index, local_event)
        if best is None:
            continue
        used_pi.add(pi_index)
        used_local.add(best[2])
        matched += 1
        local_event = best[3]
        if pi_event["_labels"] == local_event["_labels"]:
            exact += 1
        else:
            partial += 1
        if pi_event["state"] != local_event["state"]:
            state_difference += 1
        if (
            pi_event["state"] != local_event["state"]
            or pi_event["_labels"] != local_event["_labels"]
        ):
            examples.append({
                "time": pi_event["_time"].isoformat(),
                "type": pi_event["type"],
                "pi": sorted(pi_event["_labels"]),
                "piState": pi_event["state"],
                "local": sorted(local_event["_labels"]),
                "localState": local_event["state"],
                "seconds": round(best[1], 1),
            })
    return {
        "pi": len(pi_events),
        "local": len(local_events),
        "matched": matched,
        "exact": exact,
        "partial": partial,
        "stateDifference": state_difference,
        "unmatchedPi": len(pi_events) - len(used_pi),
        "unmatchedLocal": len(local_events) - len(used_local),
        "confirmedUnmatchedPi": sum(
            1 for index, item in enumerate(pi_events)
            if index not in used_pi and item["state"] == "confirmed"
        ),
        "confirmedUnmatchedLocal": sum(
            1 for index, item in enumerate(local_events)
            if index not in used_local and item["state"] == "confirmed"
        ),
        "examples": sorted(
            examples,
            key=lambda item: item["time"],
            reverse=True,
        )[:top],
    }


def format_report(result, top=10):
    window = result["window"]
    coverage = result["coverage"]
    labels = result["labels"]
    coordinates = result["coordinates"]
    quotes = result["quotes"]
    timing = result["timing"]
    events = result["events"]
    lines = [
        "Pi/local incident audit",
        f"Window: {window['since']} to {window['until']}",
        (
            f"Reports: Pi {window['piReports']} "
            f"({window['piPublishable']} publishable), "
            f"local {window['localReports']} "
            f"({window['localPublishable']} publishable)"
        ),
        *(
            ["Warning: one or both nodes have no reports in this window; "
             "check capture/health or widen --since."]
            if not window["piReports"] or not window["localReports"]
            else []
        ),
        (
            f"Coverage: {coverage['clusters']} clusters; "
            f"both {coverage['both']}, "
            f"Pi-only {coverage['piOnly']}, "
            f"local-only {coverage['localOnly']}"
        ),
        (
            f"Shared clusters: exact {labels['exact']}, "
            f"partial {labels['partial']}, disjoint {labels['disjoint']}; "
            f"micro label F1 {labels['microF1']}"
        ),
        (
            f"Publishable: {labels['publishableMismatch']} shared clusters "
            f"have different publishable label sets; "
            f"Pi-only labels {labels['piOnlyPublishableLabels']}, "
            f"local-only labels {labels['localOnlyPublishableLabels']}; "
            f"Pi-only clusters {labels['piOnlyPublishableClusters']} "
            f"({labels['piOnlyPublishableReports']} reports), "
            f"local-only clusters {labels['localOnlyPublishableClusters']} "
            f"({labels['localOnlyPublishableReports']} reports)"
        ),
        (
            f"Coordinates: {coordinates['pairs']} shared-label pairs; "
            f"p50 {coordinates['p50']} m, p90 {coordinates['p90']} m, "
            f"p95 {coordinates['p95']} m, max {coordinates['max']} m; "
            f">1km {coordinates['over1000']}"
        ),
        (
            f"Quotes: mean {quotes['mean']}, p10 {quotes['p10']}, "
            f"p50 {quotes['p50']}, p90 {quotes['p90']}"
        ),
        (
            f"Timing: mean {timing['mean']} s, p50 {timing['p50']} s, "
            f"p90 {timing['p90']} s, max {timing['max']} s"
        ),
        (
            f"Events: Pi {events['pi']}, local {events['local']}; "
            f"matched {events['matched']} "
            f"(exact {events['exact']}, partial {events['partial']}), "
            f"state differences {events['stateDifference']}; "
            f"unmatched Pi {events['unmatchedPi']} "
            f"({events['confirmedUnmatchedPi']} confirmed), "
            f"local {events['unmatchedLocal']} "
            f"({events['confirmedUnmatchedLocal']} confirmed)"
        ),
        "Providers:",
    ]
    for side, sources in result["providers"].items():
        for source, values in sources.items():
            lines.append(
                f"  {side} {source}: {values['reports']} reports, "
                f"{values['fallback']} fallback, "
                f"{values['gemini']} primary, "
                f"{values['publishable']} publishable"
            )
    if result["top"]["labelDifferences"]:
        lines.append("Top label differences:")
        for item in result["top"]["labelDifferences"][:top]:
            lines.append(
                f"  {item['time']} {item['source']} "
                f"Pi {item['pi']} vs local {item['local']}"
            )
            lines.append(f"    Pi: {item['piQuote']}")
            lines.append(f"    local: {item['localQuote']}")
    if result["top"]["coordinateDifferences"]:
        lines.append("Top coordinate differences:")
        for item in result["top"]["coordinateDifferences"][:top]:
            lines.append(
                f"  {item['time']} {item['label']} "
                f"{item['meters']} m"
            )
    if result["top"]["onlyPi"]:
        lines.append("Latest Pi-only incidents:")
        for item in result["top"]["onlyPi"][:top]:
            lines.append(
                f"  {item['time']} {item['source']} "
                f"{item['type']} {item['label']}"
            )
    if result["top"]["onlyLocal"]:
        lines.append("Latest local-only incidents:")
        for item in result["top"]["onlyLocal"][:top]:
            lines.append(
                f"  {item['time']} {item['source']} "
                f"{item['type']} {item['label']}"
            )
    if events["examples"]:
        lines.append("Event differences:")
        for item in events["examples"][:top]:
            lines.append(
                f"  {item['time']} {item['type']} "
                f"Pi {item['pi']} ({item['piState']}) vs "
                f"local {item['local']} ({item['localState']})"
            )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-db", default="runtime/radio.db")
    parser.add_argument("--pi-db", default="")
    parser.add_argument("--pi-host", default="")
    parser.add_argument("--pi-root", default="~/roadassist-radio")
    parser.add_argument("--ssh-key", default="~/.ssh/roadassist_pi")
    parser.add_argument("--since", default="24h")
    parser.add_argument("--until", default="now")
    parser.add_argument("--quote-threshold", type=float, default=0.72)
    parser.add_argument("--time-tolerance", type=float, default=75)
    parser.add_argument("--event-window", type=float, default=600)
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    try:
        since = parse_since(args.since, now)
        until = parse_since(args.until, now)
    except ValueError as error:
        raise SystemExit(str(error))
    if until < since:
        raise SystemExit("--until must be after --since")
    try:
        if args.pi_db:
            pi_data = load_db(args.pi_db)
        elif args.pi_host:
            pi_data = load_remote(
                args.pi_host,
                args.pi_root,
                args.ssh_key,
            )
        else:
            raise SystemExit("--pi-db or --pi-host is required")
        local_data = load_db(args.local_db)
    except (FileNotFoundError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error))
    pi_reports, pi_events = prepare(pi_data, "pi", since, until)
    local_reports, local_events = prepare(
        local_data,
        "local",
        since,
        until,
    )
    result = compare_reports(
        pi_reports,
        local_reports,
        since,
        until,
        args.time_tolerance,
        args.quote_threshold,
        args.top,
    )
    result["events"] = compare_events(
        pi_events,
        local_events,
        since,
        until,
        args.event_window,
        args.top,
    )
    if args.out:
        output = Path(args.out).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_report(result, args.top))
        if args.out:
            print(f"JSON written to {args.out}")


if __name__ == "__main__":
    main()
