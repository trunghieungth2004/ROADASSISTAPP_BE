#!/usr/bin/env python3
import argparse
import collections
import hashlib
import json
import os
import random
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from app.geocode import haversine_meters, normalise
from app.searchtext import search_variants


CONFUSIONS = (
    ("tr", "ch"),
    ("ch", "tr"),
    ("s", "x"),
    ("x", "s"),
    ("r", "g"),
    ("g", "r"),
    ("c", "k"),
    ("k", "c"),
    ("ng", "n"),
    ("n", "ng"),
    ("t", "c"),
    ("c", "t"),
    ("ph", "f"),
    ("f", "ph"),
)
ALPHABET = "abcdefghijklmnopqrstuvwxyz"
NUMBER_WORDS = {
    "0": "khong",
    "1": "mot",
    "2": "hai",
    "3": "ba",
    "4": "bon",
    "5": "nam",
    "6": "sau",
    "7": "bay",
    "8": "tam",
    "9": "chin",
}


def _digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


def _load_ledger(path: str) -> list[dict]:
    rows = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows


def _load_overrides(path: str) -> dict[int, dict]:
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    result = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                seq = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                result[seq] = value
    return result


def evaluate_overrides(runtime_dir: str) -> dict:
    records = _load_ledger(os.path.join(runtime_dir, "incidents.jsonl"))
    overrides = _load_overrides(
        os.path.join(runtime_dir, "location-overrides.json")
    )
    by_seq = {
        int(row.get("seq") or 0): row
        for row in records
        if row.get("seq") is not None
    }
    summary = collections.Counter()
    failed = []
    distances = []
    for seq, override in sorted(overrides.items()):
        action = str(override.get("action") or "").strip().lower()
        if not action:
            continue
        summary[f"{action}_total"] += 1
        record = by_seq.get(seq)
        if record is None:
            failed.append({
                "seq": seq,
                "action": action,
                "reason": "missing_record",
            })
            continue
        if action == "reject":
            ok = (
                bool(record.get("overrideReject"))
                or (record.get("backfill") or {}).get("status")
                == "override_reject"
                or record.get("candidateState") == "rejected"
            )
            if ok:
                summary["reject_pass"] += 1
            else:
                failed.append({
                    "seq": seq,
                    "action": action,
                    "reason": "not_rejected",
                    "state": record.get("candidateState"),
                    "backfill": (record.get("backfill") or {}).get("status"),
                })
        elif action == "relocate":
            try:
                distance = haversine_meters(
                    float(override.get("lat")),
                    float(override.get("lng")),
                    float(record.get("lat")),
                    float(record.get("lng")),
                )
            except (TypeError, ValueError):
                failed.append({
                    "seq": seq,
                    "action": action,
                    "reason": "missing_coordinates",
                })
                continue
            distances.append(distance)
            structural = bool(
                record.get("entityId") and record.get("componentId")
            )
            if distance <= 100.0 and structural:
                summary["relocate_pass"] += 1
            else:
                failed.append({
                    "seq": seq,
                    "action": action,
                    "reason": "target_mismatch",
                    "distanceMeters": round(distance, 1),
                    "structural": structural,
                })
        elif action == "keep":
            ok = (
                record.get("lat") is not None
                and record.get("lng") is not None
                and not record.get("overrideReject")
                and record.get("candidateState") != "rejected"
            )
            if ok:
                summary["keep_pass"] += 1
            else:
                failed.append({
                    "seq": seq,
                    "action": action,
                    "reason": "keep_not_preserved",
                    "state": record.get("candidateState"),
                })
    distances.sort()
    total = sum(
        1 for override in overrides.values()
        if str(override.get("action") or "").strip()
    )
    passed = (
        summary.get("reject_pass", 0)
        + summary.get("relocate_pass", 0)
        + summary.get("keep_pass", 0)
    )
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "runtimeDir": runtime_dir,
        "records": len(records),
        "overrides": total,
        "passed": passed,
        "failed": len(failed),
        "passRate": round(passed / total, 4) if total else 0.0,
        "byAction": {
            action: {
                "total": summary.get(f"{action}_total", 0),
                "passed": summary.get(f"{action}_pass", 0),
            }
            for action in ("reject", "relocate", "keep")
        },
        "relocateDistanceMeters": {
            "count": len(distances),
            "median": round(distances[len(distances) // 2], 1) if distances else None,
            "max": round(max(distances), 1) if distances else None,
        },
        "failures": failed[:50],
    }


def _corrupt_delete(value: str, rng: random.Random) -> str:
    positions = [index for index, char in enumerate(value) if char != " "]
    if not positions:
        return value
    index = rng.choice(positions)
    return value[:index] + value[index + 1:]


def _corrupt_transpose(value: str, rng: random.Random) -> str:
    positions = [
        index
        for index in range(len(value) - 1)
        if value[index] != " "
        and value[index + 1] != " "
        and value[index] != value[index + 1]
    ]
    if not positions:
        return value
    index = rng.choice(positions)
    return (
        value[:index]
        + value[index + 1]
        + value[index]
        + value[index + 2:]
    )


def _corrupt_substitute(value: str, rng: random.Random) -> str:
    positions = [index for index, char in enumerate(value) if char != " "]
    if not positions:
        return value
    index = rng.choice(positions)
    choices = [char for char in ALPHABET if char != value[index]]
    return value[:index] + rng.choice(choices) + value[index + 1:]


def _corrupt_phonetic(value: str, rng: random.Random) -> str:
    options = [
        (first, second)
        for first, second in CONFUSIONS
        if first in value
    ]
    if not options:
        return _corrupt_substitute(value, rng)
    first, second = rng.choice(options)
    return value.replace(first, second, 1)


def _corrupt_token_drop(value: str, rng: random.Random) -> str:
    tokens = value.split()
    if len(tokens) < 2:
        return _corrupt_delete(value, rng)
    tokens.pop(rng.randrange(len(tokens)))
    return " ".join(tokens)


def _corrupt_token_swap(value: str, rng: random.Random) -> str:
    tokens = value.split()
    if len(tokens) < 2:
        return _corrupt_transpose(value, rng)
    index = rng.randrange(len(tokens) - 1)
    tokens[index], tokens[index + 1] = tokens[index + 1], tokens[index]
    return " ".join(tokens)


def _corrupt_number(value: str, rng: random.Random) -> str:
    for char in value:
        if char.isdigit():
            return value.replace(char, NUMBER_WORDS[char], 1)
    return _corrupt_substitute(value, rng)


CORRUPTIONS = (
    ("delete", _corrupt_delete),
    ("transpose", _corrupt_transpose),
    ("substitute", _corrupt_substitute),
    ("phonetic", _corrupt_phonetic),
    ("token_drop", _corrupt_token_drop),
    ("token_swap", _corrupt_token_swap),
    ("number_word", _corrupt_number),
)


def _load_fuzzy_rows(db_path: str) -> list[dict]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    entity_name = {}
    try:
        for table, entity_type in (
            ("roads", "road"),
            ("anchors", "anchor"),
            ("intersections", "intersection"),
        ):
            for row in connection.execute(
                f"SELECT id, normalized_name FROM {table}"
            ):
                if row["normalized_name"]:
                    entity_name[(entity_type, int(row["id"]))] = str(
                        row["normalized_name"]
                    )
        rows = []
        seen = set()
        for row in connection.execute(
            """
            SELECT entity_type, entity_id, normalized_alias,
                   document_frequency
            FROM aliases
            WHERE document_frequency = 1
            ORDER BY normalized_alias
            """
        ):
            key = (str(row["entity_type"]), int(row["entity_id"]))
            name = entity_name.get(key)
            alias = str(row["normalized_alias"] or "")
            if not name or len(alias) < 8:
                continue
            marker = (key, alias)
            if marker in seen:
                continue
            seen.add(marker)
            rows.append({
                "key": key,
                "name": name,
                "alias": alias,
            })
        return rows
    finally:
        connection.close()


def evaluate_fuzzy(
    db_path: str,
    samples_per_type: int = 60,
    seed: int = 20261222,
) -> dict:
    from app.geodb import GazetteerDB

    rng = random.Random(seed)
    rows = _load_fuzzy_rows(db_path)
    samples = []
    for name, corruption in CORRUPTIONS:
        picks = list(rows)
        rng.shuffle(picks)
        count = 0
        for row in picks:
            query = corruption(row["alias"], rng)
            if not query or query == row["alias"]:
                continue
            samples.append({
                "type": name,
                "query": query,
                "target": row["name"],
                "alias": row["alias"],
                "targetKey": list(row["key"]),
            })
            count += 1
            if count >= samples_per_type:
                break
    db = GazetteerDB(db_path)
    stats = collections.defaultdict(lambda: [0, 0, 0, 0])
    failures = []
    started = time.monotonic()
    try:
        for sample in samples:
            matches = db.match(sample["query"], 5)
            target = sample["target"]
            top1 = bool(matches) and normalise(matches[0].entry.name) == target
            top5 = any(normalise(match.entry.name) == target for match in matches)
            exact_top = bool(matches) and matches[0].match_method == "exact" and top1
            bucket = stats[sample["type"]]
            bucket[0] += 1
            bucket[1] += int(top1)
            bucket[2] += int(top5)
            bucket[3] += int(exact_top)
            if not top5 and len(failures) < 25:
                failures.append({
                    "type": sample["type"],
                    "query": sample["query"],
                    "target": target,
                    "matches": [
                        {
                            "name": match.entry.name,
                            "score": round(match.score, 2),
                            "method": match.match_method,
                        }
                        for match in matches
                    ],
                })
    finally:
        db.close()
    elapsed = time.monotonic() - started
    total = sum(bucket[0] for bucket in stats.values())
    top1 = sum(bucket[1] for bucket in stats.values())
    top5 = sum(bucket[2] for bucket in stats.values())
    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "database": db_path,
        "seed": seed,
        "samples": total,
        "elapsedSeconds": round(elapsed, 2),
        "latencyMsPerQuery": round(elapsed * 1000.0 / total, 1) if total else 0.0,
        "top1Recall": round(top1 / total, 4) if total else 0.0,
        "top5Recall": round(top5 / total, 4) if total else 0.0,
        "byType": {
            name: {
                "samples": bucket[0],
                "top1Recall": round(bucket[1] / bucket[0], 4) if bucket[0] else 0.0,
                "top5Recall": round(bucket[2] / bucket[0], 4) if bucket[0] else 0.0,
            }
            for name, bucket in stats.items()
        },
        "failures": failures,
    }


def evaluate_archive(
    runtime_dir: str,
    db_path: str,
    limit: int = 0,
) -> dict:
    from app.geodb import GazetteerDB
    from tools import replay_resolver

    records = replay_resolver.load_transcript_archive(
        os.path.join(runtime_dir, "transcripts")
    )
    if not records:
        records = replay_resolver.load_incident_ledger(runtime_dir)
    records = [
        record for record in records
        if record.get("transcript") and record.get("quote")
    ]
    records.sort(key=lambda item: str(item.get("ts") or ""))
    db = GazetteerDB(db_path)
    try:
        report = replay_resolver.replay(db, records, limit)
    finally:
        db.close()
    report["origin"] = "archive"
    return report


def _normalise_address(value: str) -> str:
    variants = search_variants(value)
    return variants[0] if variants else ""


def evaluate_address_dataset(path: str) -> dict:
    rows = []
    try:
        if path.endswith(".jsonl"):
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        else:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
            if isinstance(payload, list):
                rows = [row for row in payload if isinstance(row, dict)]
            elif isinstance(payload, dict):
                rows = [
                    row for row in payload.values() if isinstance(row, dict)
                ]
    except OSError as error:
        return {"available": False, "error": str(error)}
    total = 0
    exact = 0
    variant = 0
    examples = []
    for row in rows:
        source = str(
            row.get("old")
            or row.get("input")
            or row.get("raw")
            or row.get("source")
            or row.get("address")
            or ""
        )
        target = str(
            row.get("new")
            or row.get("output")
            or row.get("standardized")
            or row.get("normalized")
            or row.get("target")
            or ""
        )
        if not source or not target:
            continue
        total += 1
        left = normalise(source)
        right = normalise(target)
        if left == right:
            exact += 1
        elif _normalise_address(source) == _normalise_address(target):
            variant += 1
        elif len(examples) < 10:
            examples.append({"source": source, "target": target})
    return {
        "available": True,
        "path": path,
        "rows": total,
        "exactNormalizedMatchRate": round(exact / total, 4) if total else 0.0,
        "variantMatchRate": round((exact + variant) / total, 4) if total else 0.0,
        "examples": examples,
    }


def evaluate_asr_results(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        return {"available": False, "error": str(error)}
    models = payload if isinstance(payload, dict) else {}
    summary = {}
    for name, value in models.items():
        if not isinstance(value, dict):
            continue
        rows = value.get("rows") or []
        if not rows:
            summary[name] = {
                "files": value.get("files"),
                "wer": value.get("wer"),
                "cer": value.get("cer"),
                "rtf": value.get("rtf"),
                "error": value.get("error"),
            }
            continue
        summary[name] = {
            "files": len(rows),
            "wer": round(sum(float(row.get("wer") or 0) for row in rows) / len(rows), 4),
            "cer": round(sum(float(row.get("cer") or 0) for row in rows) / len(rows), 4),
            "rtf": value.get("rtf"),
        }
    return {
        "available": True,
        "path": path,
        "models": summary,
    }


def _print_report(report: dict) -> None:
    if "overrides" in report:
        section = report["overrides"]
        print(
            f"overrides {section['passed']}/{section['overrides']} "
            f"failed {section['failed']}"
        )
    if "fuzzy" in report:
        section = report["fuzzy"]
        print(
            f"fuzzy samples {section['samples']} "
            f"top1 {section['top1Recall']:.3f} "
            f"top5 {section['top5Recall']:.3f} "
            f"ms/query {section['latencyMsPerQuery']}"
        )
    if "archive" in report:
        section = report["archive"]
        totals = section.get("totals") or {}
        print(
            f"archive records {totals.get('records', 0)} "
            f"accepted {totals.get('accepted', 0)} "
            f"rejected {totals.get('rejected', 0)} "
            f"acceptRate {totals.get('acceptRate', 0.0)}"
        )
    if "addressDataset" in report:
        section = report["addressDataset"]
        print(
            f"address dataset rows {section.get('rows', 0)} "
            f"exact {section.get('exactNormalizedMatchRate', 0.0)} "
            f"variant {section.get('variantMatchRate', 0.0)}"
        )
    if "asr" in report:
        section = report["asr"]
        for name, value in (section.get("models") or {}).items():
            print(
                f"asr {name} files {value.get('files')} "
                f"wer {value.get('wer')} cer {value.get('cer')} rtf {value.get('rtf')}"
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--modes", default="overrides,archive,fuzzy")
    parser.add_argument("--fuzzy-samples", type=int, default=60)
    parser.add_argument("--fuzzy-seed", type=int, default=20261222)
    parser.add_argument("--archive-limit", type=int, default=0)
    parser.add_argument("--address-dataset", default="")
    parser.add_argument("--asr-results", default="")
    args = parser.parse_args()
    root = os.path.abspath(args.root)
    runtime_dir = (
        os.path.abspath(args.runtime_dir)
        if args.runtime_dir
        else os.path.join(root, "runtime")
    )
    db_path = args.db
    if not db_path:
        for candidate in (
            os.path.join(runtime_dir, "gazetteer", "current", "hcmc_gazetteer.sqlite"),
            os.path.join(root, "data", "hcmc_gazetteer.sqlite"),
        ):
            if os.path.exists(candidate):
                db_path = candidate
                break
    modes = {
        item.strip()
        for item in args.modes.split(",")
        if item.strip()
    }
    report = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }
    if "overrides" in modes:
        report["overrides"] = evaluate_overrides(runtime_dir)
    if "fuzzy" in modes:
        if not db_path or not os.path.exists(db_path):
            report["fuzzy"] = {"error": "gazetteer database not found"}
        else:
            report["fuzzy"] = evaluate_fuzzy(
                db_path,
                args.fuzzy_samples,
                args.fuzzy_seed,
            )
    if "archive" in modes:
        if not db_path or not os.path.exists(db_path):
            report["archive"] = {"error": "gazetteer database not found"}
        else:
            report["archive"] = evaluate_archive(
                runtime_dir,
                db_path,
                args.archive_limit,
            )
    if args.address_dataset:
        report["addressDataset"] = evaluate_address_dataset(
            args.address_dataset
        )
    if args.asr_results:
        report["asr"] = evaluate_asr_results(args.asr_results)
    _print_report(report)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
