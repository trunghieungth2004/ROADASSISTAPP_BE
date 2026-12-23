import os
import unittest
from unittest.mock import patch

import numpy as np

from app.asr import _decode_sherpa_chunks, _sherpa_chunk_config, sherpa_recognizer_options


class FakeStream:
    def __init__(self, recognizer):
        self.recognizer = recognizer
        self.audio = None
        self.result = type("Result", (), {"text": ""})()

    def accept_waveform(self, sample_rate, samples):
        self.audio = np.array(samples, copy=True)
        self.recognizer.calls.append((sample_rate, len(samples)))


class FakeRecognizer:
    def __init__(self, text="Xin chào"):
        self.text = text
        self.calls = []

    def create_stream(self):
        return FakeStream(self)

    def decode_stream(self, stream):
        stream.result = type("Result", (), {"text": self.text})()


class SherpaChunkTests(unittest.TestCase):
    def test_short_audio_uses_one_decode(self):
        recognizer = FakeRecognizer("Xin chào")
        samples = np.zeros(16000 * 5, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=20.0,
        )
        self.assertEqual(text, "xin chào")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0]["timestamp"], [0.0, 5.0])
        self.assertEqual(len(recognizer.calls), 1)

    def test_long_audio_is_chunked_and_concatenated(self):
        recognizer = FakeRecognizer("Đoạn văn")
        samples = np.full(16000 * 60, 0.1, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=20.0,
            min_chunk_seconds=6.0,
        )
        self.assertEqual(text, "đoạn văn đoạn văn đoạn văn")
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(length <= 16000 * 20 for _, length in recognizer.calls))
        self.assertAlmostEqual(chunks[-1]["timestamp"][1], 60.0, places=2)

    def test_zero_max_chunk_disables_chunking(self):
        recognizer = FakeRecognizer("Cả đoạn")
        samples = np.zeros(16000 * 60, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=0,
        )
        self.assertEqual(text, "cả đoạn")
        self.assertEqual(len(recognizer.calls), 1)
        self.assertEqual(len(recognizer.calls[0][1:]), 1)
        self.assertEqual(recognizer.calls[0][1], 16000 * 60)
        self.assertEqual(chunks[0]["timestamp"], [0.0, 60.0])

    def test_empty_audio_returns_empty(self):
        recognizer = FakeRecognizer()
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            np.zeros(0, dtype=np.float32),
            16000,
        )
        self.assertEqual(text, "")
        self.assertEqual(chunks, [])
        self.assertEqual(recognizer.calls, [])

    def test_tiny_tail_merges_into_previous_chunk(self):
        recognizer = FakeRecognizer("Đuôi")
        samples = np.full(int(16000 * 60.015), 0.1, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=20.0,
            min_chunk_seconds=6.0,
        )
        self.assertEqual(text, "đuôi đuôi đuôi")
        self.assertEqual(len(recognizer.calls), 3)
        self.assertTrue(
            all(length >= 16000 * 0.5 for _, length in recognizer.calls)
        )
        self.assertGreaterEqual(recognizer.calls[-1][1], 16000 * 20)
        self.assertEqual(chunks[-1]["timestamp"], [40.0, 60.015])

    def test_short_tail_after_two_chunks_merges(self):
        recognizer = FakeRecognizer("Cuối")
        samples = np.full(int(16000 * 40.01), 0.1, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=20.0,
            min_chunk_seconds=6.0,
        )
        self.assertEqual(text, "cuối cuối")
        self.assertEqual(len(recognizer.calls), 2)
        self.assertEqual(recognizer.calls[-1][1], int(16000 * 20.01))
        self.assertEqual(chunks[-1]["timestamp"], [20.0, 40.01])

    def test_tiny_audio_is_not_decoded(self):
        recognizer = FakeRecognizer()
        samples = np.full(int(16000 * 0.2), 0.1, dtype=np.float32)
        text, chunks = _decode_sherpa_chunks(
            recognizer,
            samples,
            16000,
            max_chunk_seconds=20.0,
        )
        self.assertEqual(text, "")
        self.assertEqual(chunks, [])
        self.assertEqual(recognizer.calls, [])

    def test_chunk_config_reads_env_and_clamps(self):
        with patch.dict(os.environ, {
            "ASR_SHERPA_MAX_CHUNK_SECONDS": "18",
            "ASR_SHERPA_MIN_CHUNK_SECONDS": "30",
            "ASR_SHERPA_CHUNK_PAD_SECONDS": "0.1",
        }, clear=False):
            self.assertEqual(_sherpa_chunk_config(), (18.0, 18.0, 0.1))
        with patch.dict(os.environ, {
            "ASR_SHERPA_MAX_CHUNK_SECONDS": "0",
            "ASR_SHERPA_MIN_CHUNK_SECONDS": "6",
            "ASR_SHERPA_CHUNK_PAD_SECONDS": "0",
        }, clear=False):
            maximum, minimum, pad = _sherpa_chunk_config()
            self.assertEqual(maximum, 0.0)
            self.assertEqual(minimum, 6.0)
            self.assertEqual(pad, 0.0)


    def test_recognizer_options_default_greedy(self):
        with patch.dict(os.environ, {
            "ASR_SHERPA_DECODING": "greedy_search",
            "ASR_SHERPA_HOTWORDS_FILE": "",
            "ASR_SHERPA_HOTWORDS_DEFAULT": "",
        }, clear=False):
            options = sherpa_recognizer_options("/models/test")
        self.assertEqual(options["decoding_method"], "greedy_search")
        self.assertNotIn("hotwords_file", options)
        self.assertNotIn("bpe_vocab", options)

    def test_recognizer_options_enable_hotwords_and_beam(self):
        with patch.dict(os.environ, {
            "ASR_SHERPA_DECODING": "greedy_search",
            "ASR_SHERPA_HOTWORDS_FILE": "/data/hotwords.txt",
            "ASR_SHERPA_HOTWORDS_SCORE": "2.0",
            "ASR_SHERPA_BPE_VOCAB": "",
        }, clear=False):
            options = sherpa_recognizer_options("/models/test")
        self.assertEqual(options["decoding_method"], "modified_beam_search")
        self.assertEqual(options["max_active_paths"], 4)
        self.assertEqual(options["hotwords_file"], "/data/hotwords.txt")
        self.assertEqual(options["hotwords_score"], 2.0)
        self.assertEqual(options["modeling_unit"], "bpe")
        self.assertEqual(
            options["bpe_vocab"],
            "/models/test/bpe.vocab",
        )


if __name__ == "__main__":
    unittest.main()
