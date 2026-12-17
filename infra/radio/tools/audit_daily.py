#!/usr/bin/env python3
import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import coverage
import hotspots
from app.geocode import (
    boundary_path_for,
    load_hcmc_boundary,
)
from app.projection import build_events
from app.validation import (
    is_non_location_label,
    outside_region_cues,
)


def local_zone(name: str):
    return coverage.local_zone(name)


def moment(value):
    return coverage.moment(value)


def haversine_meters(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
) -> float:
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lng2 - lng1)
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * radius * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def _geo_summary(root: str, recent: list[dict], records: list[dict]) -> dict:
    boundary = load_hcmc_boundary(
        boundary_path_for(os.path.join(root, "data", "hcmc_gazetteer.json"))
    )
    if boundary is None:
        return {
            "available": False,
            "scopeConflicts": [],
            "ledgerConfirmedPrecisionNone": 0,
            "window": {},
        }

    def inside(record: dict) -> bool:
        lat = record.get("lat")
        lng = record.get("lng")
        if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
            return False
        return boundary.contains(float(lat), float(lng))

    def clean_record(record: dict) -> dict:
        return {
            "seq": record.get("seq"),
            "ts": record.get("ts"),
            "label": record.get("matchedLabel"),
            "kind": record.get("kind"),
            "precision": record.get("locationPrecision"),
            "quality": record.get("locationQuality"),
            "state": record.get("candidateState"),
            "lat": record.get("lat"),
            "lng": record.get("lng"),
        }

    scope_conflicts = [
        clean_record(record)
        for record in records
        if (
            record.get("outOfScope")
            or record.get("candidateState") == "out_of_scope"
        )
        and inside(record)
    ]
    outside_boundary = [
        clean_record(record)
        for record in recent
        if (
            record.get("candidateState") in {"confirmed", "watch"}
            and not inside(record)
        )
    ]
    confirmed = [
        record for record in recent
        if record.get("candidateState") == "confirmed"
    ]
    confirmed_geocode = [
        clean_record(record)
        for record in confirmed
        if record.get("locationPrecision") in {"geocode", "regeocoded"}
    ]
    generic_kinds = {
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
    confirmed_generic = [
        clean_record(record)
        for record in confirmed
        if (
            record.get("locationQuality") == "generic"
            or str(record.get("kind") or "").strip().lower()
            in generic_kinds
        )
    ]
    confirmed_precision_none = [
        clean_record(record)
        for record in confirmed
        if not record.get("locationPrecision")
    ]
    outside_region = []
    non_location_labels = []
    for record in recent:
        if record.get("candidateState") not in {"confirmed", "watch"}:
            continue
        cues = outside_region_cues(str(record.get("quote") or ""))
        if cues:
            outside_region.append({
                **clean_record(record),
                "cues": cues,
                "quote": str(record.get("quote") or "")[:240],
            })
        if is_non_location_label(
            str(record.get("matchedLabel") or ""),
            str(record.get("kind") or ""),
        ):
            non_location_labels.append({
                **clean_record(record),
                "quote": str(record.get("quote") or "")[:160],
            })
    groups: dict[str, list[dict]] = defaultdict(list)
    for record in recent:
        if record.get("candidateState") != "confirmed":
            continue
        label = str(record.get("matchedLabel") or "")
        if (
            label
            and isinstance(record.get("lat"), (int, float))
            and isinstance(record.get("lng"), (int, float))
        ):
            groups[label].append(record)
    outliers = []
    for label, group in groups.items():
        if len(group) < 2:
            continue
        points = [(float(item["lat"]), float(item["lng"])) for item in group]
        maximum = max(
            haversine_meters(points[i][0], points[i][1], points[j][0], points[j][1])
            for i in range(len(points))
            for j in range(i + 1, len(points))
        )
        if maximum > 10000:
            outliers.append({
                "label": label,
                "records": len(group),
                "spanMeters": round(maximum, 1),
                "seqs": [item.get("seq") for item in group[:8]],
            })
    outliers.sort(key=lambda item: item["spanMeters"], reverse=True)
    ledger_precision_none = sum(
        1 for record in records
        if record.get("candidateState") == "confirmed"
        and not record.get("locationPrecision")
    )
    return {
        "available": True,
        "scopeConflicts": scope_conflicts[:30],
        "scopeConflictCount": len(scope_conflicts),
        "outsideBoundary": outside_boundary[:30],
        "outsideBoundaryCount": len(outside_boundary),
        "confirmedGeocode": confirmed_geocode[:30],
        "confirmedGeocodeCount": len(confirmed_geocode),
        "confirmedGeneric": confirmed_generic[:30],
        "confirmedGenericCount": len(confirmed_generic),
        "confirmedPrecisionNone": confirmed_precision_none[:30],
        "confirmedPrecisionNoneCount": len(confirmed_precision_none),
        "outsideRegionQuotes": outside_region[:30],
        "outsideRegionQuoteCount": len(outside_region),
        "nonLocationLabels": non_location_labels[:30],
        "nonLocationLabelCount": len(non_location_labels),
        "sameLabelOutliers": outliers[:20],
        "ledgerConfirmedPrecisionNone": ledger_precision_none,
    }


def build(root: str, days: int, timezone_name: str) -> dict:
    zone = local_zone(timezone_name)
    now = datetime.now(zone)
    since = (now - timedelta(days=max(1, days) - 1)).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    runtime = os.path.join(root, "runtime")
    records = hotspots.load_projected_incidents(runtime)
    by_seq = {int(record.get("seq") or 0): record for record in records}
    events = build_events(records)
    recent = [
        record for record in records
        if (moment(record.get("ts")) or since) >= since
    ]
    recent_events = [
        event for event in events
        if (moment(event.get("lastTs")) or since) >= since
    ]
    states = Counter(
        str(record.get("candidateState") or "?") for record in recent
    )
    multi_location = [
        {
            "eventId": event.get("eventId"),
            "rootSeq": event.get("rootSeq"),
            "label": event.get("label"),
            "labels": event.get("labels") or [],
            "type": event.get("type"),
            "confirmed": event.get("confirmed"),
            "members": event.get("members"),
            "lastTs": event.get("lastTs"),
        }
        for event in recent_events
        if len(event.get("labels") or []) > 1 and int(event.get("confirmed") or 0) > 0
    ]
    collapses = []
    for record in recent:
        duplicate_of = record.get("duplicateOf")
        if duplicate_of is None:
            continue
        parent = by_seq.get(int(duplicate_of))
        if parent is None:
            continue
        batch = record.get("batchId") or record.get("segment")
        parent_batch = parent.get("batchId") or parent.get("segment")
        if not batch or batch != parent_batch:
            continue
        if hotspots.normalise(str(record.get("matchedLabel") or "")) != (
            hotspots.normalise(str(parent.get("matchedLabel") or ""))
        ):
            continue
        collapses.append({
            "seq": record.get("seq"),
            "rootSeq": duplicate_of,
            "label": record.get("matchedLabel"),
            "batchId": batch,
            "ts": record.get("ts"),
        })
    fallback = [
        {
            "seq": record.get("seq"),
            "ts": record.get("ts"),
            "engine": record.get("engine"),
            "label": record.get("matchedLabel"),
            "confidence": record.get("confidence"),
            "providerConfidence": record.get("providerConfidence"),
            "fallbackReason": record.get("fallbackReason"),
            "state": record.get("candidateState"),
        }
        for record in recent
        if record.get("fallback")
    ]
    precision_none = [
        {
            "seq": record.get("seq"),
            "ts": record.get("ts"),
            "label": record.get("matchedLabel"),
            "state": record.get("candidateState"),
        }
        for record in recent
        if not record.get("locationPrecision")
        and record.get("candidateState") in {"confirmed", "watch"}
    ]
    coverage_report = coverage.build(root, days, timezone_name, 5)
    host_down = [
        gap for gap in coverage_report.get("gaps") or []
        if gap.get("kind") == "host_down"
    ]
    capture_gaps = [
        gap for gap in coverage_report.get("gaps") or []
        if gap.get("kind") == "capture_gap"
    ]
    geo = _geo_summary(root, recent, records)
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "window": {
            "days": days,
            "from": since.isoformat(),
            "to": now.isoformat(),
            "timezone": timezone_name,
        },
        "summary": {
            "records": len(recent),
            "confirmed": states.get("confirmed", 0),
            "watch": states.get("watch", 0),
            "duplicate": states.get("duplicate", 0),
            "rejected": states.get("rejected", 0),
            "outOfScope": states.get("out_of_scope", 0),
            "fallback": len(fallback),
            "precisionNone": len(precision_none),
            "multiLocationEvents": len(multi_location),
            "sameResponseCollapses": len(collapses),
            "hostDownGaps": len(host_down),
            "captureGaps": len(capture_gaps),
            "geoScopeConflicts": geo.get("scopeConflictCount", 0),
            "geoOutsideBoundary": geo.get("outsideBoundaryCount", 0),
            "geoConfirmedGeocode": geo.get("confirmedGeocodeCount", 0),
            "geoConfirmedGeneric": geo.get("confirmedGenericCount", 0),
            "geoConfirmedPrecisionNone": geo.get("confirmedPrecisionNoneCount", 0),
            "geoOutsideRegionQuotes": geo.get("outsideRegionQuoteCount", 0),
            "geoNonLocationLabels": geo.get("nonLocationLabelCount", 0),
            "ledgerConfirmedPrecisionNone": geo.get("ledgerConfirmedPrecisionNone", 0),
        },
        "multiLocation": multi_location,
        "sameResponseCollapses": collapses,
        "fallback": fallback,
        "precisionNone": precision_none,
        "geo": geo,
        "coverage": {
            "host": coverage_report.get("host"),
            "sources": [
                {
                    "id": source.get("id"),
                    "coverage": source.get("coverage"),
                    "segments": source.get("segments"),
                    "maxGapSeconds": source.get("maxGapSeconds"),
                    "gaps": source.get("gaps") or [],
                }
                for source in coverage_report.get("sources") or []
            ],
            "gaps": coverage_report.get("gaps") or [],
        },
    }


def render(report: dict) -> str:
    summary = report["summary"]
    lines = [
        (
            f"audit {report['window']['days']}d  records {summary['records']}  "
            f"confirmed {summary['confirmed']}  watch {summary['watch']}  "
            f"duplicate {summary['duplicate']}  fallback {summary['fallback']}"
        ),
        (
            f"precision none {summary['precisionNone']}  "
            f"multi-location {summary['multiLocationEvents']}  "
            f"same-response collapses {summary['sameResponseCollapses']}  "
            f"host gaps {summary['hostDownGaps']}  "
            f"capture gaps {summary['captureGaps']}"
        ),
        (
            f"geo conflicts {summary['geoScopeConflicts']}  "
            f"outside boundary {summary['geoOutsideBoundary']}  "
            f"confirmed geocode {summary['geoConfirmedGeocode']}  "
            f"confirmed generic {summary['geoConfirmedGeneric']}  "
            f"confirmed precision none {summary['geoConfirmedPrecisionNone']}  "
            f"outside region quotes {summary['geoOutsideRegionQuotes']}  "
            f"non-location labels {summary['geoNonLocationLabels']}  "
            f"ledger precision none {summary['ledgerConfirmedPrecisionNone']}"
        ),
    ]
    if report["multiLocation"]:
        lines.append("")
        lines.append("multi-location")
        for event in report["multiLocation"][:20]:
            lines.append(
                f"  #{event['rootSeq']} {event['label']}  "
                f"{' + '.join(event['labels'])}  "
                f"confirmed {event['confirmed']}/{event['members']}"
            )
    if report["fallback"]:
        lines.append("")
        lines.append("fallback")
        for item in report["fallback"][:10]:
            lines.append(
                f"  #{item['seq']} {item['engine']} {item['label']} "
                f"{item['confidence']} raw {item['providerConfidence']} "
                f"{item.get('fallbackReason') or ''}"
            )
    if report["precisionNone"]:
        lines.append("")
        lines.append("precision none")
        for item in report["precisionNone"][:10]:
            lines.append(f"  #{item['seq']} {item['label']} {item['state']}")
    geo = report.get("geo") or {}
    if geo.get("scopeConflictCount"):
        lines.append("")
        lines.append("geo scope conflicts")
        for item in geo.get("scopeConflicts", [])[:10]:
            lines.append(
                f"  #{item['seq']} {item['label']} inside boundary "
                f"but {item['state']}"
            )
    if geo.get("confirmedGeocodeCount"):
        lines.append("")
        lines.append("confirmed geocode locations")
        for item in geo.get("confirmedGeocode", [])[:10]:
            lines.append(
                f"  #{item['seq']} {item['label']} {item['kind']} "
                f"{item['precision']}"
            )
    if geo.get("outsideRegionQuoteCount"):
        lines.append("")
        lines.append("outside-region quotes")
        for item in geo.get("outsideRegionQuotes", [])[:10]:
            lines.append(
                f"  #{item['seq']} {item['label']} {item['state']} "
                f"cues={','.join(item['cues'])}"
            )
    if geo.get("nonLocationLabelCount"):
        lines.append("")
        lines.append("non-location labels")
        for item in geo.get("nonLocationLabels", [])[:10]:
            lines.append(
                f"  #{item['seq']} {item['label']} {item['kind']} "
                f"{item['state']}"
            )
    if geo.get("sameLabelOutliers"):
        lines.append("")
        lines.append("same-label outliers")
        for item in geo.get("sameLabelOutliers", [])[:10]:
            lines.append(
                f"  {item['label']} {item['spanMeters']}m "
                f"{item['records']} records"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--timezone", default="Asia/Ho_Chi_Minh")
    parser.add_argument("--output", default="runtime/audit/latest.json")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = build(args.root, max(1, args.days), args.timezone)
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
