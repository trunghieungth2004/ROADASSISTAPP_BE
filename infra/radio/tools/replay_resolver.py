#!/usr/bin/env python3
import argparse
import glob
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geodb import GazetteerDB
from app.geocode import haversine_meters, normalise
from app.resolver import resolve_location


def parse_moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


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


def load_incident_ledger(runtime_dir: str) -> list[dict]:
    path = os.path.join(runtime_dir, "incidents.jsonl")
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                if not row.get("transcript") or not row.get("quote"):
                    continue
                rows.append({
                    "origin": "incidents",
                    "source": row.get("source"),
                    "segment": row.get("segment"),
                    "ts": row.get("ts"),
                    "transcript": row.get("transcript"),
                    "type": row.get("type"),
                    "quote": row.get("quote"),
                    "matchedLabel": row.get("matchedLabel"),
                    "kind": row.get("kind"),
                    "lat": row.get("lat"),
                    "lng": row.get("lng"),
                    "confidence": row.get("confidence"),
                    "cleared": row.get("cleared"),
                    "locationPrecision": row.get("locationPrecision"),
                    "oldRow": row,
                })
    except OSError:
        return []
    return rows


def load_transcript_archive(transcripts_dir: str) -> list[dict]:
    rows = []
    for path in sorted(glob.glob(
        os.path.join(transcripts_dir, "*", "*.jsonl")
    )):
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
                if not isinstance(row, dict):
                    continue
                transcript = str(row.get("text") or "")
                gemini = row.get("gemini") or {}
                incidents = gemini.get("incidents") or []
                if not isinstance(incidents, list):
                    continue
                for incident in incidents:
                    if not isinstance(incident, dict):
                        continue
                    quote = str(incident.get("quote") or "")
                    if not quote or not transcript:
                        continue
                    rows.append({
                        "origin": "transcripts",
                        "source": row.get("source"),
                        "segment": row.get("segment"),
                        "ts": row.get("ts"),
                        "transcript": transcript,
                        "type": incident.get("type"),
                        "quote": quote,
                        "matchedLabel": incident.get("matchedLabel"),
                        "kind": incident.get("kind"),
                        "lat": incident.get("lat"),
                        "lng": incident.get("lng"),
                        "confidence": incident.get("confidence"),
                        "cleared": incident.get("cleared"),
                        "locationPrecision": incident.get("locationPrecision"),
                        "oldRow": incident,
                    })
    return rows


def record_clues(record: dict) -> dict:
    old = record.get("oldRow") or {}
    keys = (
        "roadText",
        "fromText",
        "toText",
        "nearText",
        "directionText",
        "landmarkText",
        "localityText",
        "locationText",
        "evidenceQuote",
    )
    row = {
        key: old.get(key)
        for key in keys
        if isinstance(old.get(key), str) and old.get(key)
    }
    row.setdefault("type", record.get("type"))
    row.setdefault("roadText", record.get("matchedLabel") or "")
    row.setdefault("evidenceQuote", record.get("quote") or "")
    return row


def number(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def drift_bucket(distance: float | None) -> str:
    if distance is None:
        return "unknown"
    if distance > 5000:
        return "over5km"
    if distance > 2000:
        return "over2km"
    if distance > 500:
        return "over500m"
    if distance > 50:
        return "over50m"
    return "within50m"


def replay(
    db: GazetteerDB,
    records: list[dict],
    limit: int = 0,
) -> dict:
    if limit > 0:
        records = records[:limit]
    reason_counts = Counter()
    precision_counts = Counter()
    resolution_sources = Counter()
    drift_counts = Counter()
    label_changed = 0
    grounded_count = 0
    accepted = 0
    rejected = 0
    errors = 0
    entity_resolved = 0
    component_resolved = 0
    resolver_version_counts = Counter()
    traffic_relevant_counts = Counter()
    rejected_examples = []
    changed_examples = []
    drift_examples = []
    for record in records:
        row = record_clues(record)
        try:
            result = resolve_location(
                db,
                str(record.get("transcript") or ""),
                row,
            )
        except Exception as error:
            errors += 1
            if len(rejected_examples) < 20:
                rejected_examples.append({
                    "origin": record.get("origin"),
                    "source": record.get("source"),
                    "label": record.get("matchedLabel"),
                    "error": str(error),
                })
            continue
        if not result.get("accepted"):
            rejected += 1
            reasons = result.get("reasons") or ["unknown"]
            for reason in reasons:
                reason_counts[str(reason)] += 1
            if len(rejected_examples) < 30:
                rejected_examples.append({
                    "origin": record.get("origin"),
                    "source": record.get("source"),
                    "label": record.get("matchedLabel"),
                    "reasons": reasons,
                    "ambiguity": result.get("ambiguity"),
                    "roadText": row.get("roadText"),
                    "quote": str(row.get("evidenceQuote") or "")[:220],
                })
            continue
        accepted += 1
        resolved = result.get("resolved") or {}
        precision = str(resolved.get("locationPrecision") or "unknown")
        precision_counts[precision] += 1
        if result.get("grounded"):
            grounded_count += 1
        if resolved.get("entityId"):
            entity_resolved += 1
        if resolved.get("componentId"):
            component_resolved += 1
        resolver_version_counts[str(resolved.get("resolverVersion") or "?")] += 1
        traffic_relevant_counts[str(resolved.get("trafficRelevant"))] += 1
        clues = result.get("clues") or {}
        for key, value in clues.items():
            if key.endswith("_source") and value in {
                "deterministic",
                "deterministic_match",
                "ungrounded_model",
            }:
                resolution_sources[f"{key}:{value}"] += 1
        old_label = normalise(str(record.get("matchedLabel") or ""))
        new_label = normalise(str(resolved.get("label") or ""))
        if old_label and new_label and old_label != new_label:
            label_changed += 1
            if len(changed_examples) < 20:
                changed_examples.append({
                    "origin": record.get("origin"),
                    "oldLabel": record.get("matchedLabel"),
                    "newLabel": resolved.get("label"),
                    "precision": precision,
                    "quote": str(row.get("evidenceQuote") or "")[:180],
                })
        old_lat = number(record.get("lat"))
        old_lng = number(record.get("lng"))
        new_lat = number(resolved.get("lat"))
        new_lng = number(resolved.get("lng"))
        distance = None
        if (
            old_lat is not None
            and old_lng is not None
            and new_lat is not None
            and new_lng is not None
        ):
            distance = haversine_meters(
                old_lat,
                old_lng,
                new_lat,
                new_lng,
            )
        drift_counts[drift_bucket(distance)] += 1
        if distance is not None and distance > 500 and len(drift_examples) < 20:
            drift_examples.append({
                "origin": record.get("origin"),
                "label": resolved.get("label"),
                "oldLat": old_lat,
                "oldLng": old_lng,
                "newLat": new_lat,
                "newLng": new_lng,
                "distanceMeters": round(distance, 1),
                "precision": precision,
                "quote": str(row.get("evidenceQuote") or "")[:160],
            })
    total = len(records)
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "database": db.path,
        "databaseSummary": db.summary(),
        "totals": {
            "records": total,
            "accepted": accepted,
            "rejected": rejected,
            "errors": errors,
            "acceptRate": round(accepted / total, 4) if total else 0.0,
            "grounded": grounded_count,
            "entityResolved": entity_resolved,
            "componentResolved": component_resolved,
            "labelChanged": label_changed,
        },
        "precision": dict(precision_counts),
        "reasons": dict(reason_counts),
        "drift": dict(drift_counts),
        "clueSources": dict(resolution_sources),
        "resolverVersions": dict(resolver_version_counts),
        "trafficRelevant": dict(traffic_relevant_counts),
        "rejectedExamples": rejected_examples,
        "labelChangedExamples": changed_examples,
        "driftExamples": drift_examples,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--origin", choices=("archive", "incidents"), default="archive")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    root = os.path.abspath(args.root)
    runtime_dir = (
        os.path.abspath(args.runtime_dir)
        if args.runtime_dir
        else resolve_runtime(root)
    )
    candidates = []
    if args.db:
        candidates.append(args.db)
    candidates.extend([
        os.getenv("RADIO_GAZETTEER_DB_PATH", ""),
        os.path.join(runtime_dir, "gazetteer", "current", "hcmc_gazetteer.sqlite"),
        os.path.join(root, "data", "hcmc_gazetteer.sqlite"),
    ])
    db_path = next(
        (path for path in candidates if path and os.path.exists(path)),
        "",
    )
    if not db_path:
        raise SystemExit(
            "spatialite database not found; pass --db or set RADIO_GAZETTEER_DB_PATH"
        )
    if args.origin == "incidents":
        records = load_incident_ledger(runtime_dir)
    else:
        records = load_transcript_archive(
            os.path.join(runtime_dir, "transcripts")
        )
        if not records:
            records = load_incident_ledger(runtime_dir)
    records = [
        record for record in records
        if record.get("transcript") and record.get("quote")
    ]
    records.sort(key=lambda item: str(item.get("ts") or ""))
    db = GazetteerDB(db_path)
    try:
        report = replay(db, records, args.limit)
    finally:
        db.close()
    report["origin"] = args.origin
    output = args.output or os.path.join(
        runtime_dir,
        "audit",
        f"replay-resolver-{datetime.now(timezone.utc).date().isoformat()}.json",
    )
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    summary = {
        "output": output,
        "origin": args.origin,
        "totals": report["totals"],
        "precision": report["precision"],
        "reasons": report["reasons"],
        "drift": report["drift"],
        "clueSources": report["clueSources"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
