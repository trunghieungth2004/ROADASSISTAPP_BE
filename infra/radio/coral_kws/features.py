import json
import subprocess

import numpy as np

SAMPLE_RATE = 16000
WINDOW = 2.0
FRAMES = 198
MELS = 32
N_FFT = 400
HOP = 160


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
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    audio = np.frombuffer(completed.stdout, dtype=np.float32).copy()
    target = int(WINDOW * SAMPLE_RATE)
    if len(audio) < target:
        audio = np.pad(audio, (0, target - len(audio)))
    return audio


class FeatureExtractor:
    def __init__(self, filters_path: str):
        self.filters = np.load(filters_path).astype(np.float32)
        self.window = np.hanning(N_FFT + 1)[:-1].astype(np.float32)

    def features(self, audio: np.ndarray) -> np.ndarray:
        target = int(WINDOW * SAMPLE_RATE)
        if len(audio) < target:
            audio = np.pad(audio, (0, target - len(audio)))
        elif len(audio) > target:
            audio = audio[:target]
        pad = N_FFT // 2
        padded = np.pad(audio.astype(np.float32), (pad, pad), mode="constant")
        frames = np.lib.stride_tricks.sliding_window_view(padded, N_FFT)[::HOP]
        spectrum = np.fft.rfft(frames * self.window, n=N_FFT, axis=1)
        power = np.abs(spectrum) ** 2
        mel = (power @ self.filters.T).T
        logmel = np.log(mel + 1e-6)
        logmel = (logmel - logmel.min()) / (logmel.max() - logmel.min() + 1e-6)
        values = (logmel.T * 255).astype(np.uint8)
        if values.shape[0] < FRAMES:
            values = np.pad(values, ((0, FRAMES - values.shape[0]), (0, 0)))
        return values[:FRAMES]
