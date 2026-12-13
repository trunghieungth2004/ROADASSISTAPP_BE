#!/usr/bin/env python3
import argparse
import glob
import json
import os
import sqlite3
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEATURES = (
    "siren",
    "horn",
    "skid",
    "crash",
    "trafficNoise",
    "emergencyVehicle",
)


def load_scores(path: str) -> list[dict]:
    connection = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        """
        SELECT s.path, s.scored_at, s.music_fraction, s.speech_fraction,
               s.max_music, s.max_speech, s.music_only, s.skipped, s.error,
               f.features, f.top_classes
        FROM scores s
        LEFT JOIN features f ON f.path = s.path
        """
    ).fetchall()
    connection.close()
    return [dict(row) for row in rows]


def load_jobs(path: str) -> dict[str, dict]:
    connection = sqlite3.connect("file:" + path + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT path, status, source_id FROM jobs"
    ).fetchall()
    connection.close()
    return {
        str(row["path"]): {
            "status": str(row["status"]),
            "source": str(row["source_id"] or ""),
        }
        for row in rows
    }


def load_transcripts(root: str) -> list[dict]:
    rows = []
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        source = os.path.basename(os.path.dirname(path))
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                segment = item.get("segment")
                if segment:
                    rows.append({
                        "source": item.get("source") or source,
                        "segment": os.path.basename(str(segment)),
                        "ts": item.get("ts"),
                    })
    return rows


def decode(value: object) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def decode_pairs(value: object) -> list[list]:
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def score_source(path: str, job: dict | None) -> str:
    if job and job.get("source"):
        return str(job["source"])
    if "/sources/vov91/" in path:
        return "vov91"
    if "/sources/voh3/" in path:
        return "voh3"
    return ""


def build_report(
    scores: list[dict],
    jobs: dict[str, dict],
    transcripts: list[dict],
) -> dict:
    by_key = {}
    by_name = {}
    for score in scores:
        path = str(score.get("path"))
        name = os.path.basename(path)
        source = score_source(path, jobs.get(path))
        by_key[(source, name)] = score
        by_name.setdefault(name, []).append((source, score))
    status_counts = Counter()
    missed = []
    skipped = []
    feature_max = {key: 0.0 for key in FEATURES}
    feature_hits = {key: 0 for key in FEATURES}
    top_classes = Counter()
    for score in scores:
        path = str(score.get("path"))
        if not score.get("music_only"):
            continue
        status = str(jobs.get(path, {}).get("status") or "missing")
        status_counts[status] += 1
        if score.get("skipped") and status == "SKIPPED":
            skipped.append(path)
        else:
            missed.append({"path": path, "status": status})
        if not score.get("skipped"):
            continue
        feature = decode(score.get("features"))
        for key in FEATURES:
            value = float(feature.get(key, 0) or 0)
            feature_max[key] = max(feature_max[key], value)
            if value >= 0.1:
                feature_hits[key] += 1
        for name, count in decode_pairs(score.get("top_classes")):
            top_classes[str(name)] += int(count)
    transcript_music = []
    transcript_after = []
    transcript_before = []
    transcript_skipped = []
    transcript_missing = 0
    for item in transcripts:
        name = item["segment"]
        score = by_key.get((item["source"], name))
        if not score:
            candidates = by_name.get(name, [])
            if len(candidates) == 1:
                score = candidates[0][1]
        if not score:
            transcript_missing += 1
            continue
        if not score.get("music_only"):
            continue
        transcript_music.append(item)
        scored_at = str(score.get("scored_at") or "")
        transcript_at = str(item.get("ts") or "")
        if scored_at and transcript_at and transcript_at >= scored_at:
            transcript_after.append(item)
        else:
            transcript_before.append(item)
        if score.get("skipped"):
            transcript_skipped.append(item)
    total = len(scores)
    music_only = sum(1 for score in scores if score.get("music_only"))
    return {
        "scores": total,
        "musicOnly": music_only,
        "skipped": len(skipped),
        "missed": len(missed),
        "missedSamples": missed[:10],
        "skipRate": round(len(skipped) / max(1, music_only), 4),
        "errorScores": sum(1 for score in scores if score.get("error")),
        "queueStatus": dict(status_counts),
        "transcripts": len(transcripts),
        "transcriptsMissingScores": transcript_missing,
        "transcriptsMusicOnly": len(transcript_music),
        "transcriptsMusicAfterScore": len(transcript_after),
        "transcriptsMusicBeforeScore": len(transcript_before),
        "transcriptsSkipped": len(transcript_skipped),
        "transcriptMusicSamples": transcript_after[:10],
        "skippedFeatureMax": {
            key: round(value, 4)
            for key, value in feature_max.items()
        },
        "skippedFeatureHitsAtLeastPointOne": feature_hits,
        "skippedTopClasses": [
            [name, count]
            for name, count in top_classes.most_common(12)
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--state",
        default=os.path.join(ROOT, "runtime", "music-gate", "state.db"),
    )
    parser.add_argument(
        "--queue",
        default=os.path.join(ROOT, "runtime", "queue.db"),
    )
    parser.add_argument(
        "--transcripts",
        default=os.path.join(ROOT, "runtime", "transcripts"),
    )
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    report = build_report(
        load_scores(args.state),
        load_jobs(args.queue),
        load_transcripts(args.transcripts),
    )
    body = json.dumps(report, indent=2, ensure_ascii=False)
    print(body)
    if args.output:
        directory = os.path.dirname(args.output)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(body + "\n")


if __name__ == "__main__":
    main()
