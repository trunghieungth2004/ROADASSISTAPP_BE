import argparse
import glob
import json
import os
import subprocess
import time
from collections import Counter

import numpy as np

import music_gate as gate


def capture(url: str, output: str, minutes: int, segment: int) -> list[str]:
    os.makedirs(output, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-i",
            url,
            "-t",
            str(minutes * 60),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(gate.SAMPLE_RATE),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "64k",
            "-f",
            "segment",
            "-segment_time",
            str(segment),
            "-strftime",
            "1",
            "-reset_timestamps",
            "1",
            os.path.join(output, "%Y%m%d-%H%M%S.mp3"),
        ],
        check=True,
    )
    return sorted(
        os.path.join(output, name)
        for name in os.listdir(output)
        if name.endswith(".mp3")
    )


def score(model: gate.Interpreter, names: list[str], path: str) -> dict:
    audio = gate.decode(path)
    starts = list(range(0, max(1, len(audio) - gate.WINDOW + 1), gate.HOP)) or [0]
    counts: Counter[str] = Counter()
    max_music = 0.0
    max_speech = 0.0
    latencies = []
    for start in starts:
        clip = audio[start:start + gate.WINDOW]
        if len(clip) < gate.WINDOW:
            clip = np.pad(clip, (0, gate.WINDOW - len(clip)))
        began = time.perf_counter()
        scores = model.invoke(clip)
        latencies.append((time.perf_counter() - began) * 1000)
        counts[names[int(scores.argmax())]] += 1
        max_music = max(max_music, float(scores[names.index("Music")]))
        max_speech = max(max_speech, float(scores[names.index("Speech")]))
    total = max(1, len(starts))
    music_fraction = counts["Music"] / total
    speech_fraction = counts["Speech"] / total
    return {
        "path": os.path.basename(path),
        "musicFraction": round(music_fraction, 4),
        "speechFraction": round(speech_fraction, 4),
        "maxMusic": round(max_music, 4),
        "maxSpeech": round(max_speech, 4),
        "skipped": (
            music_fraction >= gate.MUSIC_THRESHOLD
            and max_speech < gate.SPEECH_THRESHOLD
        ),
        "latencyMs": round(float(np.mean(latencies)), 3),
        "p95LatencyMs": round(float(np.percentile(latencies, 95)), 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=False, default="")
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", default="/data/music-audit")
    parser.add_argument("--minutes", type=int, default=10)
    parser.add_argument("--segment", type=int, default=60)
    parser.add_argument("--input", default="")
    args = parser.parse_args()

    output = args.input or os.path.join(args.out, args.label)
    if args.input:
        files = sorted(glob.glob(os.path.join(args.input, "*.mp3")))
    else:
        files = capture(args.url, output, args.minutes, args.segment)
    names, _, _ = gate.read_labels()
    model = gate.Interpreter()
    rows = []
    for path in files:
        row = score(model, names, path)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    scores_path = os.path.join(output, "scores.jsonl")
    with open(scores_path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    skipped = sum(1 for row in rows if row["skipped"])
    summary = {
        "label": args.label,
        "files": len(rows),
        "skipped": skipped,
        "skipRate": round(skipped / max(1, len(rows)), 4),
        "meanMusic": round(float(np.mean([row["musicFraction"] for row in rows])), 4),
        "maxSpeech": round(float(max(row["maxSpeech"] for row in rows)), 4),
        "scores": scores_path,
    }
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
