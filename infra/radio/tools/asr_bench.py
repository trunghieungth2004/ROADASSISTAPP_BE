import argparse
import json
import os
import subprocess
import time
import unicodedata

import numpy as np


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = "".join(
        character if character.isalnum() or character.isspace() else " "
        for character in text
    )
    return " ".join(text.split())


def edit_distance(left: list[str], right: list[str]) -> int:
    previous = list(range(len(right) + 1))
    for i, left_item in enumerate(left, 1):
        current = [i]
        for j, right_item in enumerate(right, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + (left_item != right_item),
                )
            )
        previous = current
    return previous[-1]


def metrics(reference: str, hypothesis: str) -> dict:
    ref = normalize(reference)
    hyp = normalize(hypothesis)
    ref_words = ref.split()
    hyp_words = hyp.split()
    ref_chars = list(ref.replace(" ", ""))
    hyp_chars = list(hyp.replace(" ", ""))
    return {
        "wer": edit_distance(ref_words, hyp_words) / max(1, len(ref_words)),
        "cer": edit_distance(ref_chars, hyp_chars) / max(1, len(ref_chars)),
    }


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


def whisper_result(model, path: str, beam: int) -> tuple[str, float]:
    started = time.perf_counter()
    samples = load_audio(path)
    segments, _ = model.transcribe(
        samples,
        language="vi",
        beam_size=beam,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    text = " ".join(segment.text.strip() for segment in segments).strip()
    return text, time.perf_counter() - started


def sherpa_result(recognizer, samples: np.ndarray) -> tuple[str, float]:
    started = time.perf_counter()
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, samples)
    recognizer.decode_stream(stream)
    return stream.result.text.strip(), time.perf_counter() - started


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", default="/work/asr-bench-manifest.json")
    parser.add_argument("--models", default="/models")
    parser.add_argument("--out", default="/work/asr-bench-results.json")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--beam", type=int, default=5)
    parser.add_argument("--only", default="")
    args = parser.parse_args()

    with open(args.manifest, encoding="utf-8") as handle:
        items = json.load(handle)
    results = {}
    candidates = [
        ("phowhisper-small", os.path.join(args.models, "phowhisper-small-ct2")),
        ("phowhisper-base", os.path.join(args.models, "phowhisper-base-ct2")),
        ("phowhisper-medium", os.path.join(args.models, "phowhisper-medium-ct2")),
        ("phowhisper-tiny", os.path.join(args.models, "phowhisper-tiny-ct2")),
    ]
    from faster_whisper import WhisperModel

    for name, path in candidates:
        if args.only and name not in args.only.split(","):
            continue
        if not os.path.isdir(path):
            results[name] = {"error": "missing model", "path": path}
            continue
        print(json.dumps({"model": name, "status": "loading"}), flush=True)
        model = WhisperModel(
            path,
            device="cpu",
            compute_type="int8",
            cpu_threads=args.threads,
        )
        rows = []
        wall_total = 0.0
        duration_total = 0.0
        for item in items:
            text, elapsed = whisper_result(model, item["audio"], args.beam)
            score = metrics(item["reference"], text)
            rows.append({"segment": item["segment"], **score, "text": text, "elapsed": round(elapsed, 3)})
            wall_total += elapsed
            duration_total += float(item.get("duration", 60))
        results[name] = {
            "engine": "faster-whisper-ct2",
            "beam": args.beam,
            "threads": args.threads,
            "files": len(rows),
            "wer": round(float(np.mean([row["wer"] for row in rows])), 4),
            "cer": round(float(np.mean([row["cer"] for row in rows])), 4),
            "rtf": round(duration_total / wall_total, 3) if wall_total else None,
            "wallSeconds": round(wall_total, 1),
            "rows": rows,
        }
        print(json.dumps({key: results[name][key] for key in ("files", "wer", "cer", "rtf")}), flush=True)

    if args.only and "zipformer" not in args.only:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump(results, handle, ensure_ascii=False, indent=2)
        print(json.dumps({name: {k: value.get(k) for k in ("files", "wer", "cer", "rtf", "error") if k in value} for name, value in results.items()}, ensure_ascii=False, indent=2))
        return
    try:
        import sherpa_onnx

        model_dir = os.path.join(args.models, "zipformer-vi-30m-int8")
        recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=os.path.join(model_dir, "encoder.int8.onnx"),
            decoder=os.path.join(model_dir, "decoder.onnx"),
            joiner=os.path.join(model_dir, "joiner.int8.onnx"),
            tokens=os.path.join(model_dir, "tokens.txt"),
            num_threads=args.threads,
            decoding_method="greedy_search",
        )
        rows = []
        wall_total = 0.0
        duration_total = 0.0
        for item in items:
            audio = load_audio(item["audio"])
            text, elapsed = sherpa_result(recognizer, audio)
            score = metrics(item["reference"], text)
            rows.append({"segment": item["segment"], **score, "text": text, "elapsed": round(elapsed, 3)})
            wall_total += elapsed
            duration_total += float(item.get("duration", 60))
        results["zipformer-vi-30m-int8"] = {
            "engine": "sherpa-onnx",
            "threads": args.threads,
            "files": len(rows),
            "wer": round(float(np.mean([row["wer"] for row in rows])), 4),
            "cer": round(float(np.mean([row["cer"] for row in rows])), 4),
            "rtf": round(duration_total / wall_total, 3) if wall_total else None,
            "wallSeconds": round(wall_total, 1),
            "rows": rows,
        }
    except Exception as error:
        results["zipformer-vi-30m-int8"] = {"error": str(error)[:500]}

    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(results, handle, ensure_ascii=False, indent=2)
    summary = {
        name: {
            key: value.get(key)
            for key in ("engine", "files", "wer", "cer", "rtf", "error")
            if key in value
        }
        for name, value in results.items()
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
