#!/usr/bin/env python3
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
from collections import Counter
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.geocode import (
    HCMC_BOUNDS,
    haversine_meters,
    load_hcmc_boundary,
    normalise,
)
from app.geodb import GazetteerDB
from app.incidents import load_overrides
from app.resolver import (
    Candidate,
    _project_point_to_line,
    _resolved_record,
    resolve_location,
)
from app.geodb import ROAD_ENTITY_KINDS
from app.validation import is_non_location_label, structural_quarantine_reason

COORDINATE_SNAP_MAX_METERS = 1500.0
COORDINATE_SECOND_MARGIN_METERS = 300.0
STRUCTURAL_PRECISIONS = {
    "segment",
    "intersection",
    "near",
    "direction",
    "component",
}


def _cross_scope_outlier_seqs(records: list[dict]) -> set[int]:
    groups: dict[str, list[dict]] = {}
    for record in records:
        state = str(record.get("candidateState") or "").strip().lower()
        if state in {"rejected", "out_of_scope", "cleared"}:
            continue
        try:
            lat = float(record.get("lat"))
            lng = float(record.get("lng"))
        except (TypeError, ValueError):
            continue
        label = normalise(str(record.get("matchedLabel") or ""))
        if not label:
            continue
        item = dict(record)
        item["lat"] = lat
        item["lng"] = lng
        groups.setdefault(label, []).append(item)
    outliers: set[int] = set()
    for items in groups.values():
        if len(items) < 2:
            continue
        clusters: list[list[dict]] = []
        for item in items:
            placed = False
            for cluster in clusters:
                if any(
                    haversine_meters(
                        item["lat"],
                        item["lng"],
                        other["lat"],
                        other["lng"],
                    )
                    <= 20000.0
                    for other in cluster
                ):
                    cluster.append(item)
                    placed = True
                    break
            if not placed:
                clusters.append([item])
        if len(clusters) < 2:
            continue
        clusters.sort(
            key=lambda cluster: (
                -len(cluster),
                -sum(
                    1 for item in cluster
                    if item.get("candidateState") == "confirmed"
                ),
                min(int(item.get("seq") or 0) for item in cluster),
            )
        )
        main = clusters[0]
        if len(main) < 2:
            continue
        main_centroid = (
            sum(item["lat"] for item in main) / len(main),
            sum(item["lng"] for item in main) / len(main),
        )
        for cluster in clusters[1:]:
            centroid = (
                sum(item["lat"] for item in cluster) / len(cluster),
                sum(item["lng"] for item in cluster) / len(cluster),
            )
            if (
                haversine_meters(
                    main_centroid[0],
                    main_centroid[1],
                    centroid[0],
                    centroid[1],
                )
                <= 20000.0
            ):
                continue
            for item in cluster:
                outliers.add(int(item.get("seq") or 0))
    return outliers


def _coordinate_fallback(
    db: GazetteerDB,
    record: dict,
    transcript: str,
) -> dict | None:
    label = str(record.get("matchedLabel") or "").strip()
    if not label:
        return None
    try:
        lat = float(record.get("lat"))
        lng = float(record.get("lng"))
    except (TypeError, ValueError):
        return None
    entries = []
    exact = db.lookup_normalized(label)
    if exact is not None:
        entries.append(exact)
    if not entries:
        for match in db.match(label, 10):
            if match.entry not in entries:
                entries.append(match.entry)
    if not entries:
        return None
    best = None
    second_distance = float("inf")
    for entry in entries:
        if entry.kind not in ROAD_ENTITY_KINDS:
            continue
        if is_non_location_label(entry.name, entry.kind, entry.manual):
            continue
        if not bool(getattr(entry, "traffic_relevant", True)):
            continue
        for index, component in enumerate(entry.components):
            projection = _project_point_to_line(lat, lng, component)
            if projection is None:
                continue
            item = (
                projection.distance,
                index,
                entry,
                component,
                projection,
            )
            if best is None or item[0] < best[0]:
                if best is not None:
                    second_distance = min(second_distance, best[0])
                best = item
            else:
                second_distance = min(second_distance, item[0])
    if best is None:
        return None
    distance, index, entry, component, projection = best
    if distance > COORDINATE_SNAP_MAX_METERS:
        return None
    if (
        second_distance < float("inf")
        and second_distance - distance < COORDINATE_SECOND_MARGIN_METERS
        and distance > 100.0
    ):
        return None
    old_precision = str(record.get("locationPrecision") or "").strip().lower()
    precision = (
        old_precision
        if old_precision in STRUCTURAL_PRECISIONS
        else "component"
    )
    if entry.kind == "junction":
        precision = "intersection"
    candidate = Candidate(
        component_index=index,
        component=component,
        codes=entry.admin_codes_for(index),
        score=distance,
        point=projection.point,
        precision=precision,
    )
    resolved = _resolved_record(
        entry,
        candidate,
        entry.name,
        precision,
        grounded=True,
    )
    resolved["backfillDistanceMeters"] = round(distance, 1)
    return resolved


def _resolve_override_location(
    db: GazetteerDB,
    lat: float,
    lng: float,
    label: str,
    precision: str | None,
) -> dict | None:
    entries = []
    if label:
        entry = db.lookup_normalized(label)
        if entry is not None:
            entries.append(entry)
        if not entries:
            for match in db.match(label, 10):
                if match.entry not in entries:
                    entries.append(match.entry)
    best = None
    for entry in entries:
        if entry.kind not in ROAD_ENTITY_KINDS:
            continue
        if is_non_location_label(entry.name, entry.kind, entry.manual):
            continue
        if not bool(getattr(entry, "traffic_relevant", True)):
            continue
        for index, component in enumerate(entry.components):
            projection = _project_point_to_line(lat, lng, component)
            if projection is None:
                continue
            item = (projection.distance, entry, index, component, projection)
            if best is None or item[0] < best[0]:
                best = item
    if best is None:
        for nearby in db.nearest_road_components(
            lat,
            lng,
            limit=12,
            max_meters=COORDINATE_SNAP_MAX_METERS,
        ):
            entry = db.entry_for_entity_id(nearby["entity_id"])
            if entry is None or entry.kind not in ROAD_ENTITY_KINDS:
                continue
            if not bool(getattr(entry, "traffic_relevant", True)):
                continue
            for index, component in enumerate(entry.components):
                if entry.component_ids[index] != nearby["component_id"]:
                    continue
                projection = _project_point_to_line(lat, lng, component)
                if projection is None:
                    continue
                item = (projection.distance, entry, index, component, projection)
                if best is None or item[0] < best[0]:
                    best = item
            if best is not None:
                break
    if best is None:
        return None
    distance, entry, index, component, projection = best
    selected_precision = (
        precision
        if precision in STRUCTURAL_PRECISIONS
        else "component"
    )
    if entry.kind == "junction":
        selected_precision = "intersection"
    candidate = Candidate(
        component_index=index,
        component=component,
        codes=entry.admin_codes_for(index),
        score=0.0,
        point=(lat, lng),
        precision=selected_precision,
    )
    resolved = _resolved_record(
        entry,
        candidate,
        entry.name,
        selected_precision,
        grounded=True,
        match_method="override",
        match_score=100.0,
        match_margin=100.0,
        collision_count=0,
    )
    resolved["overrideDistanceMeters"] = round(distance, 1)
    return resolved


def _apply_override_record(
    record: dict,
    override: dict,
    db: GazetteerDB,
    stamp: str,
) -> tuple[dict, str, dict | None]:
    action = str(override.get("action") or "").strip().lower()
    updated = dict(record)
    previous = {
        "label": record.get("matchedLabel"),
        "lat": record.get("lat"),
        "lng": record.get("lng"),
        "precision": record.get("locationPrecision"),
        "entityId": record.get("entityId"),
        "componentId": record.get("componentId"),
    }
    updated["overrideAction"] = action
    updated["overrideReason"] = override.get("reason")
    if action == "reject":
        updated["overrideReject"] = True
        updated["backfillQuarantineReason"] = None
        updated["backfill"] = {
            "at": stamp,
            "status": "override_reject",
            "method": "override",
            "previous": previous,
            "reasons": ["manual_override_reject"],
        }
        return updated, "override_reject", previous
    if action == "relocate":
        updated.pop("overrideReject", None)
        try:
            target_lat = float(override.get("lat"))
            target_lng = float(override.get("lng"))
        except (TypeError, ValueError):
            updated["backfill"] = {
                "at": stamp,
                "status": "override_error",
                "method": "override",
                "previous": previous,
                "reasons": ["invalid_override_coordinates"],
            }
            return updated, "override_error", previous
        label = str(
            override.get("label") or record.get("matchedLabel") or ""
        ).strip()
        precision = override.get("precision")
        resolved = _resolve_override_location(
            db,
            target_lat,
            target_lng,
            label,
            precision,
        )
        resolved_label = str(
            override.get("label")
            or (resolved or {}).get("label")
            or label
        )
        resolved_kind = str(
            override.get("kind")
            or (resolved or {}).get("kind")
            or record.get("kind")
            or ""
        )
        resolved_precision = (
            precision
            if precision in STRUCTURAL_PRECISIONS
            else (resolved or {}).get("locationPrecision")
            or "component"
        )
        updated.update({
            "matchedLabel": resolved_label,
            "kind": resolved_kind,
            "lat": target_lat,
            "lng": target_lng,
            "locationPrecision": resolved_precision,
        })
        if resolved is not None:
            updated.update({
                "segmentId": resolved.get("segmentId"),
                "entityId": resolved.get("entityId"),
                "componentId": resolved.get("componentId"),
                "trafficRelevant": resolved.get("trafficRelevant"),
                "resolverVersion": resolved.get("resolverVersion", 2),
                "matchMethod": resolved.get("matchMethod"),
                "matchScore": resolved.get("matchScore"),
                "matchMargin": resolved.get("matchMargin"),
                "collisionCount": resolved.get("collisionCount"),
                "backfillQuarantineReason": None,
            })
        quarantine = structural_quarantine_reason(updated)
        if quarantine:
            updated["backfillQuarantineReason"] = quarantine
            status = "quarantined"
            reasons = [quarantine]
        else:
            updated["backfillQuarantineReason"] = None
            status = "resolved"
            reasons = []
        updated["backfill"] = {
            "at": stamp,
            "status": status,
            "method": "override",
            "overrideAction": "relocate",
            "previous": previous,
            "reasons": reasons,
            "distanceMeters": round(
                haversine_meters(
                    float(record.get("lat")),
                    float(record.get("lng")),
                    target_lat,
                    target_lng,
                ),
                1,
            ) if isinstance(record.get("lat"), (int, float)) and isinstance(record.get("lng"), (int, float)) else None,
        }
        return updated, status, previous
    if action == "keep":
        updated.pop("overrideReject", None)
        label = str(
            override.get("label") or record.get("matchedLabel") or ""
        ).strip()
        try:
            target_lat = float(override.get("lat", record.get("lat")))
            target_lng = float(override.get("lng", record.get("lng")))
        except (TypeError, ValueError):
            target_lat = record.get("lat")
            target_lng = record.get("lng")
        precision = override.get("precision")
        if precision:
            updated["locationPrecision"] = precision
        updated["lat"] = target_lat
        updated["lng"] = target_lng
        if override.get("label"):
            updated["matchedLabel"] = override["label"]
        if override.get("kind"):
            updated["kind"] = override["kind"]
        if (
            not updated.get("entityId")
            or not updated.get("componentId")
        ) and (
            isinstance(target_lat, (int, float))
            and isinstance(target_lng, (int, float))
            and str(updated.get("kind") or "").strip().lower()
            in {"road", "bridge", "tunnel", "junction"}
        ):
            resolved = _resolve_override_location(
                db,
                float(target_lat),
                float(target_lng),
                label,
                precision,
            )
            if resolved is not None and normalise(str(resolved.get("label") or "")) == normalise(label):
                updated.update({
                    "segmentId": resolved.get("segmentId"),
                    "entityId": resolved.get("entityId"),
                    "componentId": resolved.get("componentId"),
                    "trafficRelevant": resolved.get("trafficRelevant"),
                    "resolverVersion": resolved.get("resolverVersion", 2),
                })
        updated["backfillQuarantineReason"] = None
        quarantine = structural_quarantine_reason(updated)
        status = "resolved" if quarantine is None else "override_keep"
        updated["backfill"] = {
            "at": stamp,
            "status": status,
            "method": "override",
            "overrideAction": "keep",
            "previous": previous,
            "reasons": [quarantine] if quarantine else [],
        }
        return updated, status, previous
    return updated, "override_skipped", previous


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


def load_transcript_clues(transcripts_dir: str) -> tuple[dict, dict]:
    clues: dict[tuple, dict] = {}
    transcripts: dict[tuple, str] = {}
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
                source = str(row.get("source") or "")
                segment = str(row.get("segment") or "")
                text = str(row.get("text") or "")
                if not segment:
                    continue
                transcripts[(source, segment)] = text
                gemini = row.get("gemini") or {}
                incidents = gemini.get("incidents") or []
                if not isinstance(incidents, list):
                    continue
                for incident in incidents:
                    if not isinstance(incident, dict):
                        continue
                    clues[(
                        source,
                        segment,
                        normalise(str(incident.get("quote") or "")),
                    )] = incident
                    clues[(
                        source,
                        segment,
                        normalise(str(incident.get("matchedLabel") or "")),
                    )] = incident
    return clues, transcripts


def clue_row(
    record: dict,
    clue_index: dict,
    transcripts: dict,
) -> tuple[str, dict]:
    source = str(record.get("source") or "")
    segment = str(record.get("segment") or "")
    transcript = str(record.get("transcript") or "")
    archive = transcripts.get((source, segment))
    if archive and len(archive) >= len(transcript):
        transcript = archive
    quote = str(record.get("quote") or "")
    matched = clue_index.get(
        (source, segment, normalise(quote))
    ) or clue_index.get(
        (source, segment, normalise(str(record.get("matchedLabel") or "")))
    ) or {}
    row = {
        key: archive_value
        for key, archive_value in matched.items()
        if isinstance(archive_value, str) and archive_value
    }
    row.setdefault("type", record.get("type"))
    row.setdefault("roadText", record.get("matchedLabel") or "")
    row.setdefault("evidenceQuote", quote)
    for key in (
        "roadText",
        "candidateId",
        "fromText",
        "toText",
        "nearText",
        "directionText",
        "landmarkText",
        "localityText",
        "locationText",
        "evidenceQuote",
    ):
        if isinstance(record.get(key), str) and record.get(key):
            row[key] = record[key]
    return transcript, row


def backfill(
    db: GazetteerDB,
    runtime_dir: str,
    *,
    apply: bool = False,
) -> dict:
    ledger_path = os.path.join(runtime_dir, "incidents.jsonl")
    if not os.path.exists(ledger_path):
        raise SystemExit(f"incident ledger not found: {ledger_path}")
    overrides = load_overrides(
        os.path.join(runtime_dir, "location-overrides.json")
    )
    clue_index, transcripts = load_transcript_clues(
        os.path.join(runtime_dir, "transcripts")
    )
    records = []
    with open(ledger_path, encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                records.append(row)
    boundary = load_hcmc_boundary(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data",
            "hcmc_boundary.json",
        )
    )
    outlier_seqs = _cross_scope_outlier_seqs(records)
    summary = Counter()
    reasons = Counter()
    changes = []
    stamp = datetime.now(timezone.utc).isoformat()
    output_records = []
    for record in records:
        seq = int(record.get("seq") or 0)
        state = str(record.get("candidateState") or "").strip().lower()
        override = overrides.get(seq)
        if override is not None:
            updated, status, previous = _apply_override_record(
                record,
                override,
                db,
                stamp,
            )
            action = str(override.get("action") or "").strip().lower()
            summary[f"override_{action or 'unknown'}"] += 1
            if status == "resolved":
                summary["resolved"] += 1
            elif status == "quarantined":
                summary["quarantined"] += 1
                reason = updated.get("backfillQuarantineReason") or "override_quarantined"
                reasons[reason] += 1
            elif status == "override_error":
                summary["errors"] += 1
            changes.append({
                "seq": seq,
                "status": status,
                "method": "override",
                "overrideAction": action,
                "old": previous,
                "new": {
                    "label": updated.get("matchedLabel"),
                    "lat": updated.get("lat"),
                    "lng": updated.get("lng"),
                    "precision": updated.get("locationPrecision"),
                    "entityId": updated.get("entityId"),
                    "componentId": updated.get("componentId"),
                },
                "reasons": (updated.get("backfill") or {}).get("reasons") or [],
            })
            output_records.append(updated)
            continue
        if str(record.get("overrideAction") or "").strip():
            summary["skipped_override"] += 1
            output_records.append(record)
            changes.append({
                "seq": seq,
                "status": "skipped_override",
                "overrideAction": record.get("overrideAction"),
            })
            continue
        skip_state = state in {"rejected", "cleared"}
        if state == "out_of_scope":
            try:
                lat = float(record.get("lat"))
                lng = float(record.get("lng"))
            except (TypeError, ValueError):
                lat = lng = None
            if boundary is None or lat is None or lng is None:
                skip_state = True
            elif not boundary.contains(lat, lng):
                skip_state = True
        if skip_state:
            summary["skippedInactiveState"] += 1
            output_records.append(record)
            changes.append({
                "seq": seq,
                "status": "skipped_inactive_state",
                "state": state,
            })
            continue
        if seq in outlier_seqs:
            summary["quarantined"] += 1
            reasons["cross_scope_outlier"] += 1
            updated = dict(record)
            updated.update({
                "backfillQuarantineReason": "cross_scope_outlier",
                "resolverVersion": 2,
            })
            updated["backfill"] = {
                "at": stamp,
                "status": "quarantined",
                "previous": {
                    "label": record.get("matchedLabel"),
                    "lat": record.get("lat"),
                    "lng": record.get("lng"),
                    "precision": record.get("locationPrecision"),
                    "entityId": record.get("entityId"),
                    "componentId": record.get("componentId"),
                },
                "reasons": ["cross_scope_outlier"],
            }
            changes.append({
                "seq": seq,
                "status": "quarantined",
                "old": updated["backfill"]["previous"],
                "reasons": ["cross_scope_outlier"],
            })
            output_records.append(updated)
            continue
        transcript, row = clue_row(record, clue_index, transcripts)
        if not transcript or not row.get("evidenceQuote"):
            summary["skipped_missing_context"] += 1
            output_records.append(record)
            continue
        try:
            result = resolve_location(db, transcript, row)
        except Exception as error:
            summary["errors"] += 1
            output_records.append(record)
            changes.append({
                "seq": seq,
                "status": "error",
                "error": str(error)[:300],
            })
            continue
        updated = dict(record)
        previous = {
            "label": record.get("matchedLabel"),
            "lat": record.get("lat"),
            "lng": record.get("lng"),
            "precision": record.get("locationPrecision"),
            "entityId": record.get("entityId"),
            "componentId": record.get("componentId"),
        }
        fallback_used = False
        resolved = None
        old_label_norm = normalise(str(record.get("matchedLabel") or ""))
        old_label_known = bool(
            old_label_norm
            and (
                db.lookup_normalized(old_label_norm) is not None
                or db.match(old_label_norm, 5)
            )
        )
        resolved = _coordinate_fallback(db, record, transcript)
        if resolved is not None:
            fallback_used = True
            summary["resolvedByCoordinate"] += 1
        elif result.get("accepted") and result.get("resolved"):
            candidate_resolved = result["resolved"]
            if result.get("grounded") is True:
                label_key = normalise(str(candidate_resolved.get("label") or ""))
                alias_keys = {
                    normalise(str(alias))
                    for alias in candidate_resolved.get("aliases") or []
                }
                if (
                    not old_label_norm
                    or not old_label_known
                    or label_key == old_label_norm
                    or old_label_norm in (alias_keys | {label_key})
                ):
                    resolved = candidate_resolved
                    summary["resolvedByClue"] += 1
        if resolved is not None:
            status = "resolved"
            updated.update({
                "matchedLabel": resolved.get("label"),
                "kind": resolved.get("kind"),
                "lat": resolved.get("lat"),
                "lng": resolved.get("lng"),
                "locationPrecision": resolved.get("locationPrecision"),
                "segmentId": resolved.get("segmentId"),
                "entityId": resolved.get("entityId"),
                "componentId": resolved.get("componentId"),
                "trafficRelevant": resolved.get("trafficRelevant"),
                "resolverVersion": resolved.get("resolverVersion", 2),
                "matchMethod": resolved.get("matchMethod"),
                "matchScore": resolved.get("matchScore"),
                "matchMargin": resolved.get("matchMargin"),
                "collisionCount": resolved.get("collisionCount"),
                "backfillQuarantineReason": None,
            })
            quarantine = structural_quarantine_reason(updated)
            if quarantine:
                status = "quarantined"
                updated["backfillQuarantineReason"] = quarantine
                reasons[quarantine] += 1
                summary["quarantined"] += 1
            else:
                summary["resolved"] += 1
            old_label = normalise(str(previous.get("label") or ""))
            new_label = normalise(str(resolved.get("label") or ""))
            if old_label and new_label and old_label != new_label:
                summary["labelChanged"] += 1
            try:
                distance = haversine_meters(
                    float(previous["lat"]),
                    float(previous["lng"]),
                    float(resolved["lat"]),
                    float(resolved["lng"]),
                )
            except (TypeError, ValueError):
                distance = None
            if distance is not None:
                if distance > 500:
                    summary["movedOver500m"] += 1
                if distance > 50:
                    summary["movedOver50m"] += 1
            updated["backfill"] = {
                "at": stamp,
                "status": status,
                "method": (
                    "coordinate_snap" if fallback_used else "clues"
                ),
                "previous": previous,
                "reasons": result.get("reasons") or [],
                "distanceMeters": (
                    round(distance, 1) if distance is not None else None
                ),
            }
            changes.append({
                "seq": seq,
                "status": status,
                "method": updated["backfill"]["method"],
                "old": previous,
                "new": {
                    "label": updated.get("matchedLabel"),
                    "lat": updated.get("lat"),
                    "lng": updated.get("lng"),
                    "precision": updated.get("locationPrecision"),
                    "entityId": updated.get("entityId"),
                    "componentId": updated.get("componentId"),
                },
                "distanceMeters": (
                    round(distance, 1) if distance is not None else None
                ),
            })
        else:
            rejection_reasons = result.get("reasons") or ["resolver_rejected"]
            state = str(record.get("candidateState") or "").strip().lower()
            if state in {"rejected", "out_of_scope", "cleared", "stale"}:
                summary["skippedInactiveRejected"] += 1
                changes.append({
                    "seq": seq,
                    "status": "skipped_inactive",
                    "old": previous,
                    "reasons": rejection_reasons,
                })
                output_records.append(record)
                continue
            reason = "resolver_rejected:" + ",".join(
                str(item) for item in rejection_reasons
            )
            reasons[reason] += 1
            summary["quarantined"] += 1
            updated.update({
                "backfillQuarantineReason": reason,
                "resolverRejectedReasons": rejection_reasons,
                "resolverVersion": 2,
            })
            updated["backfill"] = {
                "at": stamp,
                "status": "quarantined",
                "previous": previous,
                "reasons": rejection_reasons,
                "ambiguity": result.get("ambiguity"),
            }
            changes.append({
                "seq": seq,
                "status": "quarantined",
                "old": previous,
                "reasons": rejection_reasons,
                "ambiguity": result.get("ambiguity"),
            })
        output_records.append(updated)
    report = {
        "generatedAt": stamp,
        "runtimeDir": runtime_dir,
        "database": db.path,
        "databaseSummary": db.summary(),
        "apply": bool(apply),
        "totals": {
            "records": len(records),
            **dict(summary),
        },
        "reasons": dict(reasons),
        "changes": changes[:5000],
        "changedCount": sum(
            1 for item in changes
            if item.get("status") in {"resolved", "quarantined"}
        ),
    }
    if apply:
        backup = f"{ledger_path}.pre-backfill-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        shutil.copy2(ledger_path, backup)
        temporary = f"{ledger_path}.tmp-{os.getpid()}"
        with open(temporary, "w", encoding="utf-8") as handle:
            for record in output_records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        os.replace(temporary, ledger_path)
        report["backup"] = backup
        report["written"] = len(output_records)
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    root = os.path.abspath(args.root)
    runtime_dir = (
        os.path.abspath(args.runtime_dir)
        if args.runtime_dir
        else resolve_runtime(root)
    )
    candidates = [
        args.db,
        os.getenv("RADIO_GAZETTEER_DB_PATH", ""),
        os.path.join(runtime_dir, "gazetteer", "current", "hcmc_gazetteer.sqlite"),
        os.path.join(root, "data", "hcmc_gazetteer.sqlite"),
    ]
    db_path = next(
        (path for path in candidates if path and os.path.exists(path)),
        "",
    )
    if not db_path:
        raise SystemExit(
            "spatialite database not found; pass --db or set RADIO_GAZETTEER_DB_PATH"
        )
    db = GazetteerDB(db_path, HCMC_BOUNDS)
    try:
        report = backfill(db, runtime_dir, apply=args.apply)
    finally:
        db.close()
    output = args.output or os.path.join(
        runtime_dir,
        "audit",
        f"backfill-ledger-{datetime.now(timezone.utc).date().isoformat()}.json",
    )
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({
        "output": output,
        "apply": report["apply"],
        "totals": report["totals"],
        "reasons": report["reasons"],
        "backup": report.get("backup"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
