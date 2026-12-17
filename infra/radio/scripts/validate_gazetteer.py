#!/usr/bin/env python3
import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.geocode import (
    haversine_meters,
    load_hcmc_boundary,
    normalise,
    split_components,
)
from app.validation import (
    NON_LOCATION_LABELS,
    ROAD_LIKE_KINDS,
    is_directional_label,
)

DEFAULT_BOUNDARY = ROOT / "data" / "hcmc_boundary.json"
AMBIGUOUS_SPAN_METERS = 2000
GENERIC_PATTERNS = (
    r"^(duong|pho|hem|kiet|ngach|ngo) (so )?\d+[a-z]?$",
    r"^(duong|pho|hem|kiet|ngach|ngo) so \d+",
    r"^(quoc lo|tinh lo|huyen lo|dai lo|xa lo|cao toc) \d+[a-z]?$",
    r"^(cau|ham) so \d+",
)


def generic_name(name: str) -> bool:
    value = normalise(name)
    return any(re.match(pattern, value) for pattern in GENERIC_PATTERNS)


def component_span_meters(components) -> float:
    span = 0.0
    for index, component in enumerate(components):
        for other in components[index + 1:]:
            distance = min(
                haversine_meters(point[0], point[1], candidate[0], candidate[1])
                for point in component
                for candidate in other
            )
            if distance > span:
                span = distance
    return span


def validation_report(
    path: str,
    boundary_path: str = str(DEFAULT_BOUNDARY),
    min_entries: int = 30000,
    max_ambiguous_ratio: float = 0.15,
    max_outside: int = 0,
    max_span: float = AMBIGUOUS_SPAN_METERS,
    require_metadata: bool = False,
) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    boundary = load_hcmc_boundary(boundary_path)
    if boundary is None:
        return {
            "ok": False,
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "errors": [f"cannot load boundary: {boundary_path}"],
            "warnings": [],
            "counts": {},
        }
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return {
            "ok": False,
            "checkedAt": datetime.now(timezone.utc).isoformat(),
            "artifact": path,
            "boundary": boundary_path,
            "errors": [f"cannot load artifact: {error}"],
            "warnings": [],
            "counts": {},
        }
    if not isinstance(raw, list):
        errors.append("artifact must be a JSON list")
        raw = []
    counts = Counter()
    ambiguous_spans: list[tuple[float, str]] = []
    outside_labels: list[str] = []
    generic_unflagged: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"entry {index} is not an object")
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            errors.append(f"entry {index} has no name")
            continue
        counts["entries"] += 1
        manual = bool(item.get("manual"))
        if manual:
            counts["manual"] += 1
        kind = str(item.get("kind") or "").strip().lower()
        key = normalise(name)
        if not manual and key in NON_LOCATION_LABELS:
            errors.append(f"{name}: generic service-road name")
        if (
            not manual
            and kind in ROAD_LIKE_KINDS
            and is_directional_label(name)
        ):
            errors.append(f"{name}: directional or access road name")
        try:
            lat = float(item["lat"])
            lng = float(item["lng"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"{name}: invalid lat/lng")
            continue
        points = [
            (float(point[0]), float(point[1]))
            for point in item.get("points") or []
            if isinstance(point, list) and len(point) >= 2
        ]
        if not points:
            points = [(lat, lng)]
        components = [
            tuple(
                (float(point[0]), float(point[1]))
                for point in component
            )
            for component in item.get("components") or []
            if component
        ]
        if not components:
            components = list(split_components(points))
        counts["components"] += len(components)
        try:
            declared_components = int(item.get("componentCount", -1))
        except (TypeError, ValueError):
            declared_components = -1
        if "componentCount" not in item:
            if require_metadata:
                errors.append(f"{name}: componentCount is missing")
            else:
                warnings.append(f"{name}: componentCount is missing")
        elif declared_components != len(components):
            errors.append(f"{name}: componentCount does not match components")
        if "componentSpanMeters" not in item:
            if require_metadata:
                errors.append(f"{name}: componentSpanMeters is missing")
            else:
                warnings.append(f"{name}: componentSpanMeters is missing")
        if len(components) > 1:
            counts["multiComponent"] += 1
            span = component_span_meters(components)
            if span > max_span:
                ambiguous_spans.append((span, name))
                if not bool(item.get("ambiguous")):
                    errors.append(
                        f"{name}: components span {span:.0f} m without ambiguous flag"
                    )
        outside = 0
        for component in components:
            for point in component:
                if not boundary.contains(point[0], point[1]):
                    outside += 1
                    break
        if outside:
            if manual:
                counts["manualOutsideComponents"] += 1
            else:
                counts["outsideComponents"] += 1
                errors.append(f"{name}: {outside} component(s) outside HCMC")
                outside_labels.append(name)
        if bool(item.get("ambiguous")):
            counts["ambiguous"] += 1
        if bool(item.get("generic")) or generic_name(name):
            counts["generic"] += 1
            if not bool(item.get("generic")):
                generic_unflagged.append(name)
            if not bool(item.get("ambiguous")) and not manual:
                errors.append(f"{name}: generic name without ambiguous flag")
        if not manual and not bool(item.get("inHcmc", True)):
            errors.append(f"{name}: inHcmc is false")
    if counts["entries"] < min_entries:
        errors.append(
            f"only {counts['entries']} entries; minimum is {min_entries}"
        )
    ratio = (
        counts["ambiguous"] / counts["entries"]
        if counts["entries"]
        else 1.0
    )
    if ratio > max_ambiguous_ratio:
        errors.append(
            f"ambiguous ratio {ratio:.3f} exceeds {max_ambiguous_ratio:.3f}"
        )
    if counts["outsideComponents"] > max_outside:
        errors.append(
            f"{counts['outsideComponents']} outside components; maximum is {max_outside}"
        )
    if generic_unflagged:
        warnings.append(
            f"{len(generic_unflagged)} generic names are not marked generic"
        )
    ambiguous_spans.sort(reverse=True)
    return {
        "ok": not errors,
        "checkedAt": datetime.now(timezone.utc).isoformat(),
        "artifact": path,
        "boundary": boundary_path,
        "thresholds": {
            "minEntries": min_entries,
            "maxAmbiguousRatio": max_ambiguous_ratio,
            "maxOutsideComponents": max_outside,
            "maxComponentSpanMeters": max_span,
        },
        "counts": dict(counts),
        "ambiguousRatio": round(ratio, 4),
        "topAmbiguous": [
            {"label": name, "spanMeters": round(span, 1)}
            for span, name in ambiguous_spans[:20]
        ],
        "outsideLabels": outside_labels[:20],
        "errors": errors[:100],
        "warnings": warnings[:100],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--boundary", default=str(DEFAULT_BOUNDARY))
    parser.add_argument("--min-entries", type=int, default=30000)
    parser.add_argument("--max-ambiguous-ratio", type=float, default=0.15)
    parser.add_argument("--max-outside", type=int, default=0)
    parser.add_argument("--max-span", type=float, default=AMBIGUOUS_SPAN_METERS)
    parser.add_argument("--require-metadata", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = validation_report(
        args.input,
        args.boundary,
        args.min_entries,
        args.max_ambiguous_ratio,
        args.max_outside,
        args.max_span,
        args.require_metadata,
    )
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    print(text)
    raise SystemExit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
