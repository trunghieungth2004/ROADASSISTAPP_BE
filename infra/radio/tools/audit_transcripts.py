import argparse
import glob
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

SEGMENT_NAME = re.compile(r"segment-(\d{8})-(\d{6})", re.IGNORECASE)


def parse_moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def row_start(row: dict) -> datetime | None:
    moment = parse_moment(row.get("segmentStart"))
    if moment is not None:
        return moment
    match = SEGMENT_NAME.search(str(row.get("segment") or ""))
    if match:
        try:
            return datetime.strptime(
                match.group(1) + match.group(2),
                "%Y%m%d%H%M%S",
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return parse_moment(row.get("ts"))


def sort_rows(rows: list[dict]) -> list[dict]:
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(rows, key=lambda row: row_start(row) or epoch)


def gap_stats(
    rows: list[dict],
    threshold: float,
) -> dict[str, dict]:
    result = {}
    for source in sorted({str(row.get("source") or "?") for row in rows}):
        starts = sorted({
            moment
            for row in rows
            if str(row.get("source") or "?") == source
            for moment in [row_start(row)]
            if moment is not None
        })
        gaps = [
            (second - first).total_seconds()
            for first, second in zip(starts, starts[1:])
            if (second - first).total_seconds() > threshold
        ]
        result[source] = {
            "segments": len(starts),
            "first": starts[0].isoformat() if starts else None,
            "last": starts[-1].isoformat() if starts else None,
            "gaps": len(gaps),
            "over60": sum(1 for gap in gaps if gap > 60),
            "maxGapSeconds": round(max(gaps), 3) if gaps else 0,
            "totalGapSeconds": round(sum(gaps), 3),
        }
    return result


def load_rows(root: str) -> list[dict]:
    rows = []
    pattern = os.path.join(root, "runtime", "transcripts", "*", "*.jsonl")
    for path in glob.glob(pattern):
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return rows


def action(row: dict) -> str:
    return str((row.get("gate") or {}).get("action") or "none")


def reason(row: dict) -> str:
    return str((row.get("gate") or {}).get("reason") or "")


def called(row: dict) -> bool:
    gemini = row.get("gemini")
    if not isinstance(gemini, dict):
        return False
    if isinstance(gemini.get("called"), bool):
        return gemini["called"]
    return action(row) in ("call", "shadow")


def incident(row: dict) -> bool:
    gemini = row.get("gemini") or {}
    decision = gemini.get("decision") or {}
    return bool(gemini.get("incidents")) or (
        decision.get("isTrafficIncident") is True
    )


def selected(rows: list[dict], args) -> list[dict]:
    result = []
    for row in rows:
        if args.source and row.get("source") != args.source:
            continue
        if args.action and action(row) != args.action:
            continue
        if args.reason and reason(row) != args.reason:
            continue
        if args.labeled and not called(row):
            continue
        if args.unlabeled and called(row):
            continue
        if args.false_negatives and not (
            called(row) and
            action(row) in ("skip", "duplicate", "repeat", "shadow") and
            incident(row)
        ):
            continue
        if args.wasted and not (
            called(row) and
            action(row) in ("call", "shadow") and
            not incident(row)
        ):
            continue
        result.append(row)
    return result


def read_env(root: str) -> dict:
    values = {}
    try:
        with open(os.path.join(root, ".env"), encoding="utf-8") as handle:
            for line in handle:
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def gemini_audit(
    rows: list[dict],
    root: str,
    sample: int,
    url: str,
    secret: str,
) -> None:
    directory = os.path.join(root, "runtime", "audit")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(
        directory,
        f"audit-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.jsonl",
    )
    true_count = 0
    error_count = 0
    for row in rows[-sample:]:
        body = json.dumps({
            "source": {
                "station": row.get("station"),
                "frequency": row.get("frequency"),
                "heardAt": row.get("segmentStart") or row.get("ts"),
                "segment": row.get("segment"),
            },
            "transcript": row.get("text") or "",
            "candidates": [],
        }).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Radio-Secret": secret,
            },
            method="POST",
        )
        result = None
        error = None
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
            result = payload.get("data", payload)
        except Exception as caught:
            error = str(caught)
            error_count += 1
        decision = (result or {}).get("decision") or {}
        incidents = (result or {}).get("incidents") or []
        truth = bool(incidents) or decision.get("isTrafficIncident") is True
        if truth:
            true_count += 1
        record = {
            "auditedAt": datetime.now(timezone.utc).isoformat(),
            "source": row.get("source"),
            "segment": row.get("segment"),
            "segmentStart": row.get("segmentStart"),
            "gate": row.get("gate"),
            "text": row.get("text"),
            "decision": decision,
            "incidents": incidents,
            "error": error,
        }
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("audited", row.get("source"), row.get("segment"),
              "incident", truth, "error", error)
        time.sleep(0.25)
    print("audit_records", len(rows[-sample:]),
          "true", true_count, "errors", error_count, "file", path)


def incident_summary(root: str) -> dict:
    path = os.path.join(root, "runtime", "incidents.jsonl")
    if not os.path.exists(path):
        return {}
    try:
        from dataclasses import replace
        from app.config import load_settings
        from app.incidents import IncidentStore
    except ImportError:
        return {}
    settings = replace(
        load_settings(),
        data_dir=os.path.join(root, "runtime"),
        transcript_dir=os.path.join(root, "runtime", "transcripts"),
        gazetteer_path=os.path.join(
            root,
            "data",
            "hcmc_gazetteer.sqlite",
        ),
    )
    return IncidentStore(settings).since(0)["summary"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="audit_transcripts")
    parser.add_argument("--root", default=".")
    parser.add_argument("--source")
    parser.add_argument("--action")
    parser.add_argument("--reason")
    parser.add_argument("--labeled", action="store_true")
    parser.add_argument("--unlabeled", action="store_true")
    parser.add_argument("--false-negatives", action="store_true")
    parser.add_argument("--wasted", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--sample", type=int, default=50)
    parser.add_argument("--gap-threshold", type=float, default=45.0)
    parser.add_argument("--url", default=None)
    parser.add_argument("--secret", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = os.path.abspath(args.root)
    rows = sort_rows(load_rows(root))
    calls = [row for row in rows if called(row)]
    labeled_skips = [
        row for row in calls
        if action(row) in ("skip", "duplicate", "repeat", "shadow")
    ]
    unlabeled = [
        row for row in rows
        if not called(row) and action(row) in ("skip", "duplicate", "repeat")
    ]
    missed = [row for row in labeled_skips if incident(row)]
    print("records", len(rows))
    print("sources", Counter(row.get("source") for row in rows))
    print("calls", len(calls), "true", sum(1 for row in calls if incident(row)))
    print("labeled_skips", len(labeled_skips), "missed", len(missed))
    print("unlabeled_skips", len(unlabeled))
    print("errors", sum(1 for row in rows if row.get("error")))
    actions = Counter(action(row) for row in rows)
    reasons = Counter(reason(row) for row in rows)
    print("actions", actions)
    print("reasons", reasons.most_common(12))
    gaps = gap_stats(rows, args.gap_threshold)
    for source, stats in gaps.items():
        print(
            "cadence",
            source,
            "segments", stats["segments"],
            "gaps", stats["gaps"],
            "over60", stats["over60"],
            "max", stats["maxGapSeconds"],
        )
    directory = os.path.join(root, "runtime", "audit")
    os.makedirs(directory, exist_ok=True)
    report_path = os.path.join(directory, "latest.json")
    incidents = incident_summary(root)
    report = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "records": len(rows),
        "sources": dict(Counter(
            str(row.get("source") or "?") for row in rows
        )),
        "calls": len(calls),
        "true": sum(1 for row in calls if incident(row)),
        "labeledSkips": len(labeled_skips),
        "missed": len(missed),
        "unlabeledSkips": len(unlabeled),
        "errors": sum(1 for row in rows if row.get("error")),
        "actions": dict(actions),
        "reasons": dict(reasons),
        "gapThresholdSeconds": args.gap_threshold,
        "gaps": gaps,
        "incidents": incidents,
    }
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    if incidents:
        print("incidents", incidents)
    print("report", report_path)
    result = selected(rows, args)
    if args.gemini:
        pending = [
            row for row in result
            if not called(row) and
            action(row) in ("skip", "duplicate", "repeat")
        ]
        env = read_env(root)
        url = args.url or env.get("RADIO_EXTRACT_URL")
        secret = (
            args.secret or
            env.get("RADIO_EXTRACT_SECRET") or
            env.get("RADIO_INGEST_SECRET")
        )
        if not url or not secret:
            raise SystemExit("RADIO_EXTRACT_URL/secret are required")
        gemini_audit(
            pending,
            root,
            max(1, args.sample),
            url,
            secret,
        )
        return
    if args.json:
        print(json.dumps(result[-args.limit:], ensure_ascii=False, indent=2))
        return
    for row in result[-args.limit:]:
        print("---", row.get("source"), row.get("segment"), action(row),
              reason(row), "called", called(row), "incident", incident(row))
        print((row.get("text") or "")[:400])
        print((row.get("gemini") or {}).get("decision"))


if __name__ == "__main__":
    main()
