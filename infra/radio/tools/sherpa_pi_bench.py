import json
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
    manifest = json.load(open("/data/manifest.json", encoding="utf-8"))
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder="/data/model/encoder.int8.onnx",
        decoder="/data/model/decoder.onnx",
        joiner="/data/model/joiner.int8.onnx",
        tokens="/data/model/tokens.txt",
        num_threads=4,
        decoding_method="greedy_search",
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
    print(
        json.dumps(
            {
                "files": len(rows),
                "wallSeconds": round(wall, 2),
                "audioSeconds": round(audio_seconds, 2),
                "rtf": round(audio_seconds / wall, 2) if wall else None,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
