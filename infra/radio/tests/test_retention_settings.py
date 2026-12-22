import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from app import main as main_module
from app.config import (
    GIB_BYTES,
    RuntimeSettings,
    audio_retention_bytes,
    load_settings,
    validate_audio_retention_gb,
)
from app.main import _apply_audio_retention, _settings_payload
from app.worker import RadioWorker


class FakeEvents:
    def __init__(self):
        self.events = []

    def emit(self, source, kind, message, severity, **fields):
        self.events.append({
            "source": source,
            "kind": kind,
            "message": message,
            "severity": severity,
            **fields,
        })


class FakeRetentionWorker:
    def __init__(self, stats=None):
        self.value = 0.0
        self.stats = dict(stats or {"bytes": 0})
        self.set_calls = []

    def audio_retention_gb(self):
        return self.value

    def retention_stats(self):
        return dict(self.stats)

    def set_audio_retention_gb(self, value):
        value = validate_audio_retention_gb(value)
        self.set_calls.append(value)
        self.value = value
        return {
            "audioRetentionGb": value,
            "retention": self.retention_stats(),
            "pruned": {"deleted": 0, "freedBytes": 0},
        }


class RuntimeSettingsTests(unittest.TestCase):
    def test_default_and_persisted_override(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = RuntimeSettings(directory, 1.5)
            self.assertEqual(settings.audio_retention_gb(), 1.5)
            settings.set_audio_retention_gb(2.25)
            self.assertEqual(settings.audio_retention_gb(), 2.25)
            self.assertEqual(
                json.loads(open(
                    os.path.join(directory, "radio-settings.json"),
                    encoding="utf-8",
                ).read()),
                {"audioRetentionGb": 2.25},
            )
            reloaded = RuntimeSettings(directory, 8.0)
            self.assertEqual(reloaded.audio_retention_gb(), 2.25)
            self.assertEqual(
                reloaded.snapshot(),
                {"audioRetentionGb": 2.25},
            )

    def test_validation_and_byte_conversion(self):
        self.assertEqual(validate_audio_retention_gb(0), 0.0)
        self.assertEqual(validate_audio_retention_gb(2.5), 2.5)
        self.assertEqual(audio_retention_bytes(1), GIB_BYTES)
        for bad in (-1, float("nan"), float("inf"), True, "2"):
            with self.assertRaises(ValueError):
                validate_audio_retention_gb(bad)
        with tempfile.TemporaryDirectory() as directory:
            settings = RuntimeSettings(directory, 0)
            with self.assertRaises(ValueError):
                settings.set_audio_retention_gb(-2)

    def test_failed_persist_leaves_memory_and_file_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = RuntimeSettings(directory, 0)
            settings.set_audio_retention_gb(1.0)
            with patch(
                "app.config.os.replace",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    settings.set_audio_retention_gb(2.0)
            self.assertEqual(settings.audio_retention_gb(), 1.0)
            self.assertEqual(
                RuntimeSettings(directory, 0).audio_retention_gb(),
                1.0,
            )
            leftovers = [
                name for name in os.listdir(directory)
                if name.startswith(".radio-settings-")
            ]
            self.assertEqual(leftovers, [])

    def test_load_settings_reads_env_defaults_and_validates(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {
                "RADIO_DATA_DIR": directory,
                "RADIO_AUDIO_RETENTION_GB": "1.5",
            }
            with patch.dict(os.environ, env, clear=False):
                os.environ.pop("RADIO_RETAINED_AUDIO_DIR", None)
                settings = load_settings()
                self.assertEqual(settings.audio_retention_gb, 1.5)
                self.assertEqual(
                    settings.retained_audio_dir,
                    os.path.join(directory, "retained-audio"),
                )
            with patch.dict(
                os.environ,
                {"RADIO_AUDIO_RETENTION_GB": "nan"},
                clear=False,
            ):
                self.assertEqual(load_settings().audio_retention_gb, 0.0)


class WorkerRetentionTests(unittest.TestCase):
    def test_worker_set_retention_persists_and_prunes(self):
        with tempfile.TemporaryDirectory() as directory:
            retained = os.path.join(directory, "retained-audio")
            source_dir = os.path.join(retained, "voh3")
            os.makedirs(source_dir)
            old = os.path.join(source_dir, "old.mp3")
            new = os.path.join(source_dir, "new.mp3")
            for path, size, age in ((old, 200000, 300), (new, 100000, 10)):
                with open(path, "wb") as handle:
                    handle.write(b"x" * size)
                os.utime(path, (100000 - age, 100000 - age))
            worker = RadioWorker.__new__(RadioWorker)
            worker.settings = SimpleNamespace(
                data_dir=directory,
                retained_audio_dir=retained,
                audio_retention_gb=0.0,
            )
            result = worker.set_audio_retention_gb(0.0001)
            limit = audio_retention_bytes(0.0001)
            self.assertEqual(result["audioRetentionGb"], 0.0001)
            self.assertEqual(limit, 107374)
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(new))
            self.assertTrue(
                os.path.exists(os.path.join(directory, "radio-settings.json"))
            )
            stats = worker.retention_stats()
            self.assertTrue(stats["enabled"])
            self.assertEqual(stats["limitBytes"], limit)
            self.assertEqual(stats["count"], 1)
            self.assertEqual(stats["bytes"], 100000)
            worker.set_audio_retention_gb(0)
            self.assertFalse(os.path.exists(new))
            self.assertFalse(worker.retention_stats()["enabled"])


    def test_worker_retention_sweep_prunes_retained_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            retained = os.path.join(directory, "retained-audio")
            source_dir = os.path.join(retained, "voh3")
            os.makedirs(source_dir)
            old = os.path.join(source_dir, "old.mp3")
            new = os.path.join(source_dir, "new.mp3")
            for path, size, age in ((old, 200000, 300), (new, 100000, 10)):
                with open(path, "wb") as handle:
                    handle.write(b"x" * size)
                os.utime(path, (100000 - age, 100000 - age))
            worker = RadioWorker.__new__(RadioWorker)
            worker.settings = SimpleNamespace(
                data_dir=directory,
                retained_audio_dir=retained,
                audio_retention_gb=0.0001,
                retention_sweep_seconds=60,
            )
            worker.sources = {}
            worker._last_retention = 0.0
            worker._retention_if_due()
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(new))
            self.assertEqual(worker.retention_stats()["bytes"], 100000)


class SettingsApiHelperTests(unittest.TestCase):
    def test_settings_payload(self):
        worker = FakeRetentionWorker({"bytes": 123})
        worker.value = 2.5
        self.assertEqual(_settings_payload(worker), {
            "audioRetentionGb": 2.5,
            "retention": {"bytes": 123},
        })

    def test_apply_retention_validates_payload_and_disk_space(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = FakeRetentionWorker()
            with patch("app.main.shutil.disk_usage") as usage:
                usage.return_value = SimpleNamespace(
                    total=10 * GIB_BYTES,
                    used=5 * GIB_BYTES,
                    free=5 * GIB_BYTES,
                )
                result = _apply_audio_retention(
                    worker,
                    {"audioRetentionGb": 2},
                    directory,
                )
                self.assertEqual(result["audioRetentionGb"], 2.0)
                self.assertEqual(worker.set_calls, [2.0])
                with self.assertRaises(ValueError):
                    _apply_audio_retention(
                        worker,
                        {"audioRetentionGb": 6},
                        directory,
                    )
                with self.assertRaises(ValueError):
                    _apply_audio_retention(
                        worker,
                        {"audioRetentionGb": 1, "other": 1},
                        directory,
                    )
                with self.assertRaises(ValueError):
                    _apply_audio_retention(
                        worker,
                        {"audioRetentionGb": -1},
                        directory,
                    )
                self.assertEqual(worker.set_calls, [2.0])

    def test_apply_retention_allows_reduction_when_disk_is_nearly_full(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = FakeRetentionWorker({"bytes": 5 * GIB_BYTES})
            with patch("app.main.shutil.disk_usage") as usage:
                usage.return_value = SimpleNamespace(
                    total=8 * GIB_BYTES,
                    used=8 * GIB_BYTES,
                    free=0,
                )
                result = _apply_audio_retention(
                    worker,
                    {"audioRetentionGb": 4.5},
                    directory,
                )
                self.assertEqual(result["audioRetentionGb"], 4.5)
                self.assertEqual(worker.set_calls, [4.5])
            with patch(
                "app.main.shutil.disk_usage",
                side_effect=OSError("unavailable"),
            ):
                with self.assertRaises(ValueError):
                    _apply_audio_retention(
                        worker,
                        {"audioRetentionGb": 8.0},
                        directory,
                    )

    def test_settings_api_requires_control_and_invalidates_health(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = FakeRetentionWorker({"bytes": 0})
            events = FakeEvents()
            with patch.dict(
                main_module.app.state._state,
                {
                    "settings": SimpleNamespace(
                        control_secret="secret",
                        data_dir=directory,
                    ),
                    "worker": worker,
                    "events": events,
                },
            ), patch(
                "app.main.shutil.disk_usage",
                return_value=SimpleNamespace(free=10 * GIB_BYTES),
            ), patch.dict(
                main_module._HEALTH_CACHE,
                {"at": 123.0, "payload": {"stale": True}},
            ):
                for secret, status in (
                    (None, 401),
                    ("wrong", 401),
                ):
                    with self.assertRaises(HTTPException) as error:
                        main_module.settings_get(x_radio_control=secret)
                    self.assertEqual(error.exception.status_code, status)
                payload = main_module.settings_get(
                    x_radio_control="secret"
                )
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["audioRetentionGb"], 0.0)
                response = main_module.settings_patch(
                    payload={"audioRetentionGb": 2.0},
                    x_radio_control="secret",
                )
                self.assertEqual(response["audioRetentionGb"], 2.0)
                self.assertEqual(worker.set_calls, [2.0])
                self.assertEqual(events.events[0]["kind"], "settings")
                self.assertIsNone(main_module._HEALTH_CACHE["payload"])
                self.assertEqual(main_module._HEALTH_CACHE["at"], 0.0)
                with self.assertRaises(HTTPException) as error:
                    main_module.settings_patch(
                        payload={"audioRetentionGb": -1},
                        x_radio_control="secret",
                    )
                self.assertEqual(error.exception.status_code, 400)
                main_module.app.state._state["settings"].control_secret = ""
                with self.assertRaises(HTTPException) as error:
                    main_module.settings_get(x_radio_control="secret")
                self.assertEqual(error.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
