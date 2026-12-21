import argparse
import json
import os
import subprocess
import time

import numpy as np
import sherpa_onnx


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
    parser.add_argument("--decoding", default="greedy_search")
    parser.add_argument("--max-active-paths", type=int, default=4)
    parser.add_argument("--hotwords-file", default="")
    parser.add_argument("--hotwords-score", type=float, default=1.5)
    parser.add_argument("--modeling-unit", default="bpe")
    parser.add_argument("--bpe-vocab", default="/data/model/bpe.vocab")
    parser.add_argument("--manifest", default="/data/manifest.json")
    parser.add_argument("--output", default="")
    args = parser.parse_args()
    manifest = json.load(open(args.manifest, encoding="utf-8"))
    options = {
        "decoding_method": args.decoding,
        "num_threads": 4,
    }
    if args.decoding == "modified_beam_search":
        options["max_active_paths"] = args.max_active_paths
    if args.hotwords_file:
        options.update({
            "decoding_method": "modified_beam_search",
            "hotwords_file": args.hotwords_file,
            "hotwords_score": args.hotwords_score,
            "modeling_unit": args.modeling_unit,
            "max_active_paths": args.max_active_paths,
        })
        if args.modeling_unit in {"bpe", "bbpe", "cjkchar+bpe"}:
            options["bpe_vocab"] = args.bpe_vocab
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder="/data/model/encoder.int8.onnx",
        decoder="/data/model/decoder.onnx",
        joiner="/data/model/joiner.int8.onnx",
        tokens="/data/model/tokens.txt",
        **options,
    )
    rows = []
    wall = 0.0
    audio_seconds = 0.0
    for item in manifest:
        audio = load_audio(item["audio"])
        started = time.perf_counter()
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, audio)
        recognizer.decode_stream(stream)
        elapsed = time.perf_counter() - started
        wall += elapsed
        audio_seconds += len(audio) / 16000
        rows.append(
            {
                "segment": item["segment"],
                "text": stream.result.text.strip(),
                "elapsed": round(elapsed, 3),
            }
        )
        print(json.dumps({"done": len(rows), "segment": item["segment"], "elapsed": round(elapsed, 3)}), flush=True)
    summary = {
        "files": len(rows),
        "wallSeconds": round(wall, 2),
        "audioSeconds": round(audio_seconds, 2),
        "rtf": round(audio_seconds / wall, 2) if wall else None,
        "decoding": options.get("decoding_method", args.decoding),
        "hotwordsFile": args.hotwords_file,
        "hotwordsScore": args.hotwords_score if args.hotwords_file else None,
        "rows": rows,
    }
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump(summary, handle, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
