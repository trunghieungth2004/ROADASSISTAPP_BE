import argparse
import glob
import json
import os
import subprocess
import time

import numpy as np
import sherpa_onnx


def pick(model_dir: str, patterns: list[str]) -> str:
    for pattern in patterns:
        matches = sorted(glob.glob(os.path.join(model_dir, pattern)))
        if matches:
            return matches[0]
    raise FileNotFoundError(f"no {patterns} in {model_dir}")


def load_audio(path: str) -> np.ndarray:
    completed = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            path,
            "-ar",
            "16000",
            "-ac",
            "1",
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(completed.stdout, dtype=np.float32).copy()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--decoding", default="greedy_search")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=pick(args.model_dir, ["encoder*.int8.onnx", "encoder*.onnx"]),
        decoder=pick(args.model_dir, ["decoder*.onnx"]),
        joiner=pick(args.model_dir, ["joiner*.int8.onnx", "joiner*.onnx"]),
        tokens=os.path.join(args.model_dir, "tokens.txt"),
        num_threads=args.threads,
        decoding_method=args.decoding,
    )
    with open(args.manifest, encoding="utf-8") as handle:
        items = json.load(handle)
    if args.limit:
        items = items[: args.limit]

    rows = []
    wall = 0.0
    audio_seconds = 0.0
    for index, item in enumerate(items, 1):
        samples = load_audio(item["audio"])
        started = time.perf_counter()
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        recognizer.decode_stream(stream)
        elapsed = time.perf_counter() - started
        duration = len(samples) / 16000
        wall += elapsed
        audio_seconds += duration
        rows.append(
            {
                "segment": item["segment"],
                "text": stream.result.text.strip().lower(),
                "elapsed": round(elapsed, 3),
                "audioSeconds": round(duration, 3),
            }
        )
        if index % 10 == 0 or index == len(items):
            print(
                json.dumps(
                    {
                        "done": index,
                        "total": len(items),
                        "rtf": round(audio_seconds / wall, 3) if wall else None,
                    }
                ),
                flush=True,
            )

    summary = {
        "model": os.path.basename(os.path.normpath(args.model_dir)),
        "threads": args.threads,
        "decoding": args.decoding,
        "files": len(rows),
        "wallSeconds": round(wall, 3),
        "audioSeconds": round(audio_seconds, 3),
        "rtf": round(audio_seconds / wall, 3) if wall else None,
        "rows": rows,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)
    print(json.dumps({key: summary[key] for key in summary if key != "rows"}))


if __name__ == "__main__":
    main()
