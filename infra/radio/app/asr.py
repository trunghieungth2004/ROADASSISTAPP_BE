import os
import subprocess
import tempfile
import threading
import wave
from typing import Any

import numpy as np

from .config import Settings


MIN_DECODE_SECONDS = 0.5


def _normalise_chunks(chunks: Any) -> list[dict[str, Any]]:
    if not isinstance(chunks, list):
        return []
    result: list[dict[str, Any]] = []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        timestamp = chunk.get("timestamp")
        if isinstance(timestamp, tuple):
            timestamp = list(timestamp)
        result.append(
            {
                "text": str(chunk.get("text", "")).strip(),
                "timestamp": timestamp,
            }
        )
    return result


def prepare_audio(path: str, timeout: float = 120.0) -> str:
    handle, target = tempfile.mkstemp(suffix=".wav")
    os.close(handle)
    try:
        completed = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                path,
                "-ar",
                "16000",
                "-ac",
                "1",
                target,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        if os.path.exists(target):
            os.unlink(target)
        raise
    if completed.returncode != 0:
        if os.path.exists(target):
            os.unlink(target)
        raise RuntimeError(completed.stderr.strip() or "ffmpeg conversion failed")
    return target


def _read_wav(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path, "rb") as handle:
        sample_rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples, sample_rate


def _silence_midpoints(
    samples: np.ndarray,
    sample_rate: int,
    frame_seconds: float = 0.02,
    min_silence_seconds: float = 0.30,
) -> list[float]:
    frame_size = max(1, int(sample_rate * frame_seconds))
    usable = len(samples) // frame_size * frame_size
    if usable == 0:
        return []
    frames = samples[:usable].reshape(-1, frame_size)
    energy = np.sqrt(np.mean(frames * frames, axis=1))
    threshold = max(0.0015, float(np.percentile(energy, 95)) * 0.02)
    quiet = energy < threshold
    midpoints: list[float] = []
    index = 0
    minimum = max(1, int(min_silence_seconds / frame_seconds))
    while index < len(quiet):
        if not quiet[index]:
            index += 1
            continue
        end = index
        while end < len(quiet) and quiet[end]:
            end += 1
        if end - index >= minimum:
            midpoints.append((index + end) / 2 * frame_seconds)
        index = end
    return midpoints


def _chunk_bounds(
    samples: np.ndarray,
    sample_rate: int,
    max_chunk_seconds: float = 24.0,
    min_chunk_seconds: float = 6.0,
    pad_seconds: float = 0.12,
) -> list[tuple[float, float]]:
    duration = len(samples) / sample_rate
    if duration <= max_chunk_seconds:
        return [(0.0, duration)]
    cuts = _silence_midpoints(samples, sample_rate)
    bounds: list[tuple[float, float]] = []
    start = 0.0
    while duration - start > max_chunk_seconds:
        low = start + min_chunk_seconds
        high = start + max_chunk_seconds
        choices = [cut for cut in cuts if low <= cut <= high]
        cut = choices[-1] if choices else high
        bounds.append((start, cut))
        start = cut
    bounds.append((start, duration))
    if len(bounds) > 1 and bounds[-1][1] - bounds[-1][0] < MIN_DECODE_SECONDS:
        bounds[-2] = (bounds[-2][0], bounds[-1][1])
        bounds.pop()
    padded: list[tuple[float, float]] = []
    for start, end in bounds:
        padded.append(
            (
                max(0.0, start - pad_seconds),
                min(duration, end + pad_seconds),
            )
        )
    return padded


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _sherpa_chunk_config() -> tuple[float, float, float]:
    maximum = _env_float("ASR_SHERPA_MAX_CHUNK_SECONDS", 20.0)
    minimum = _env_float("ASR_SHERPA_MIN_CHUNK_SECONDS", 6.0)
    pad = _env_float("ASR_SHERPA_CHUNK_PAD_SECONDS", 0.0)
    if maximum <= 0:
        return 0.0, max(1.0, minimum), max(0.0, pad)
    maximum = max(1.0, maximum)
    minimum = max(0.5, min(minimum, maximum))
    return maximum, minimum, max(0.0, pad)


def _decode_sherpa_chunks(
    recognizer: Any,
    samples: np.ndarray,
    sample_rate: int,
    max_chunk_seconds: float = 20.0,
    min_chunk_seconds: float = 6.0,
    pad_seconds: float = 0.0,
) -> tuple[str, list[dict[str, Any]]]:
    duration = len(samples) / sample_rate if sample_rate > 0 else 0.0
    if duration <= 0:
        return "", []
    if max_chunk_seconds <= 0 or duration <= max_chunk_seconds:
        bounds = [(0.0, duration)]
    else:
        bounds = _chunk_bounds(
            samples,
            sample_rate,
            max_chunk_seconds=max_chunk_seconds,
            min_chunk_seconds=min_chunk_seconds,
            pad_seconds=pad_seconds,
        )
    parts: list[str] = []
    chunks: list[dict[str, Any]] = []
    for start, end in bounds:
        clip = samples[
            max(0, int(start * sample_rate)):
            max(0, int(end * sample_rate))
        ]
        if len(clip) == 0:
            continue
        if len(clip) < max(1, int(MIN_DECODE_SECONDS * sample_rate)):
            continue
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, clip)
        recognizer.decode_stream(stream)
        text = str(stream.result.text or "").strip().lower()
        if not text:
            continue
        parts.append(text)
        chunks.append({
            "text": text,
            "timestamp": [round(start, 3), round(end, 3)],
        })
    return " ".join(parts).strip(), chunks


def sherpa_recognizer_options(model: str) -> dict[str, Any]:
    decoding = os.getenv(
        "ASR_SHERPA_DECODING",
        "greedy_search",
    ).strip() or "greedy_search"
    options: dict[str, Any] = {
        "decoding_method": decoding,
    }
    if decoding == "modified_beam_search":
        try:
            paths = int(os.getenv("ASR_SHERPA_MAX_ACTIVE_PATHS", "4"))
        except ValueError:
            paths = 4
        options["max_active_paths"] = max(1, min(32, paths))
    hotwords_file = os.getenv("ASR_SHERPA_HOTWORDS_FILE", "").strip()
    if not hotwords_file:
        default_hotwords = os.getenv(
            "ASR_SHERPA_HOTWORDS_DEFAULT",
            "",
        ).strip()
        if default_hotwords:
            candidate = (
                default_hotwords
                if os.path.isabs(default_hotwords)
                else os.path.join(model, default_hotwords)
            )
            if os.path.exists(candidate):
                hotwords_file = candidate
    if hotwords_file:
        if options["decoding_method"] != "modified_beam_search":
            options["decoding_method"] = "modified_beam_search"
            options.setdefault("max_active_paths", 4)
        try:
            score = float(os.getenv("ASR_SHERPA_HOTWORDS_SCORE", "1.5"))
        except ValueError:
            score = 1.5
        options["hotwords_file"] = hotwords_file
        options["hotwords_score"] = score
        modeling_unit = os.getenv(
            "ASR_SHERPA_MODELING_UNIT",
            "bpe",
        ).strip() or "bpe"
        options["modeling_unit"] = modeling_unit
        if modeling_unit in {"bpe", "cjkchar+bpe", "bbpe"}:
            bpe_vocab = os.getenv("ASR_SHERPA_BPE_VOCAB", "").strip()
            if not bpe_vocab:
                bpe_vocab = os.path.join(model, "bpe.vocab")
            options["bpe_vocab"] = bpe_vocab
    return options


class AsrEngine:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._transformers_pipe = None
        self._faster_model = None
        self._sherpa = None

    def _load(self) -> None:
        if self.settings.asr_backend == "sherpa":
            import sherpa_onnx

            model = self.settings.asr_model
            options = sherpa_recognizer_options(model)
            self._sherpa = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=os.getenv(
                    "ASR_SHERPA_ENCODER",
                    os.path.join(model, "encoder.int8.onnx"),
                ),
                decoder=os.getenv(
                    "ASR_SHERPA_DECODER",
                    os.path.join(model, "decoder.onnx"),
                ),
                joiner=os.getenv(
                    "ASR_SHERPA_JOINER",
                    os.path.join(model, "joiner.int8.onnx"),
                ),
                tokens=os.getenv(
                    "ASR_SHERPA_TOKENS",
                    os.path.join(model, "tokens.txt"),
                ),
                num_threads=self.settings.asr_cpu_threads,
                **options,
            )
            return
        if self.settings.asr_backend == "faster-whisper":
            from faster_whisper import WhisperModel

            self._faster_model = WhisperModel(
                self.settings.asr_model,
                device=self.settings.asr_device,
                compute_type=self.settings.asr_compute_type,
                cpu_threads=self.settings.asr_cpu_threads,
            )
            return
        import torch
        from transformers import pipeline

        device = 0 if self.settings.asr_device == "cuda" else -1
        dtype = torch.float16 if device == 0 else torch.float32
        self._transformers_pipe = pipeline(
            "automatic-speech-recognition",
            model=self.settings.asr_model,
            device=device,
            torch_dtype=dtype,
            chunk_length_s=30,
            stride_length_s=5,
        )

    def transcribe(self, audio_path: str) -> dict[str, Any]:
        wav_path = prepare_audio(audio_path)
        try:
            with self._lock:
                if (
                    self._transformers_pipe is None
                    and self._faster_model is None
                    and self._sherpa is None
                ):
                    self._load()
                if self._sherpa is not None:
                    samples, sample_rate = _read_wav(wav_path)
                    maximum, minimum, pad = _sherpa_chunk_config()
                    text, chunks = _decode_sherpa_chunks(
                        self._sherpa,
                        samples,
                        sample_rate,
                        max_chunk_seconds=maximum,
                        min_chunk_seconds=minimum,
                        pad_seconds=pad,
                    )
                    duration = len(samples) / sample_rate
                    return {
                        "text": text,
                        "chunks": chunks,
                        "backend": "sherpa",
                        "model": self.settings.asr_model,
                        "language": self.settings.asr_language,
                        "duration": duration,
                    }
                if self._faster_model is not None:
                    samples, sample_rate = _read_wav(wav_path)
                    parts: list[str] = []
                    chunks: list[dict[str, Any]] = []
                    for start, end in _chunk_bounds(samples, sample_rate):
                        clip = samples[
                            int(start * sample_rate):int(end * sample_rate)
                        ]
                        segments, _ = self._faster_model.transcribe(
                            clip,
                            language=self.settings.asr_language,
                            beam_size=self.settings.asr_beam_size,
                            vad_filter=self.settings.asr_vad_filter,
                            condition_on_previous_text=(
                                self.settings.asr_condition_on_previous_text
                            ),
                        )
                        text = " ".join(
                            segment.text.strip()
                            for segment in segments
                            if segment.text.strip()
                        ).strip()
                        if not text:
                            continue
                        parts.append(text)
                        chunks.append(
                            {
                                "text": text,
                                "timestamp": [start, end],
                            }
                        )
                    return {
                        "text": " ".join(parts).strip(),
                        "chunks": chunks,
                        "backend": "faster-whisper",
                        "model": self.settings.asr_model,
                        "language": self.settings.asr_language,
                        "duration": len(samples) / sample_rate,
                    }
                generate_kwargs: dict[str, Any] = {"task": "transcribe"}
                if self.settings.asr_language:
                    generate_kwargs["language"] = self.settings.asr_language
                result = self._transformers_pipe(
                    wav_path,
                    return_timestamps=True,
                    generate_kwargs=generate_kwargs,
                )
                return {
                    "text": str(result.get("text", "")).strip(),
                    "chunks": _normalise_chunks(result.get("chunks")),
                    "backend": "transformers",
                    "model": self.settings.asr_model,
                    "language": self.settings.asr_language,
                    "duration": None,
                }
        finally:
            if os.path.exists(wav_path):
                os.unlink(wav_path)

    def health(self) -> dict[str, Any]:
        return {
            "backend": self.settings.asr_backend,
            "model": self.settings.asr_model,
            "device": self.settings.asr_device,
            "compute_type": self.settings.asr_compute_type,
            "loaded": self._transformers_pipe is not None
            or self._faster_model is not None
            or self._sherpa is not None,
        }
