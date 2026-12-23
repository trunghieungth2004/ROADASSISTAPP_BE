import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

RADIO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RADIO_ROOT, "tools"))

import nightly_eval


class NightlyEvalTests(unittest.TestCase):
    def _queue_db(self, path: Path) -> None:
        connection = sqlite3.connect(path)
        connection.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source_id TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO jobs (path, status, created_at, source_id) "
            "VALUES (?, 'DONE', ?, 'voh3')",
            (
                "/data/segments/segment-20261223-010000.mp3",
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ),
        )
        connection.commit()
        connection.close()

    def _empty_db(self, path: Path) -> None:
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE fixture (id INTEGER PRIMARY KEY)")
        connection.commit()
        connection.close()

    def _root(self):
        directory = tempfile.TemporaryDirectory()
        root = Path(directory.name)
        runtime = root / "runtime"
        (runtime / "audit").mkdir(parents=True)
        (runtime / "gazetteer").mkdir(parents=True)
        (root / "data").mkdir(parents=True)
        (root / "config").mkdir(parents=True)
        (root / "config" / "sources.json").write_text(
            json.dumps({"sources": [{
                "id": "voh3",
                "name": "VOH3",
                "windows": "00:00-23:59",
            }]}) + "\n",
            encoding="utf-8",
        )
        self._empty_db(runtime / "radio.db")
        self._queue_db(runtime / "queue.db")
        self._empty_db(root / "data" / "hcmc_gazetteer.sqlite")
        (runtime / "gazetteer" / "state.json").write_text(
            json.dumps({"version": "fixture", "schemaVersion": 3}) + "\n",
            encoding="utf-8",
        )
        now = datetime.now(timezone.utc).isoformat()
        with open(runtime / "incidents.jsonl", "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "seq": 1,
                "ts": now,
                "candidateState": "confirmed",
                "engine": "gemini",
                "resolverLatencyMs": 1200.0,
            }) + "\n")
        (runtime / "location-overrides.json").write_text("{}\n", encoding="utf-8")
        return directory, root

    def test_build_report_pass_baseline_and_fail_regression(self):
        directory, root = self._root()
        self.addCleanup(directory.cleanup)
        history = root / "runtime" / "audit" / "eval-history.jsonl"
        overrides = {
            "overrides": 3,
            "passed": 3,
            "failed": 0,
            "passRate": 1.0,
            "byAction": {},
            "failures": [],
        }
        archive = {
            "totals": {
                "records": 10,
                "accepted": 9,
                "rejected": 1,
                "errors": 0,
                "acceptRate": 0.9,
            },
            "precision": {"segment": 9},
            "reasons": {"ambiguous_components": 1},
            "drift": {"same": 9},
            "rejectedExamples": [],
        }
        fuzzy = {
            "samples": 60,
            "top1Recall": 0.8,
            "top5Recall": 0.9,
            "latencyMsPerQuery": 1.2,
            "failures": [],
        }
        coverage_sources = [{
            "id": "voh3",
            "coverage": 0.99,
            "maxGapSeconds": 0,
            "segments": 1400,
        }]
        originals = {
            name: (root / "runtime" / name).read_bytes()
            for name in ("incidents.jsonl", "location-overrides.json")
        }
        with patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_overrides",
            return_value=overrides,
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_archive",
            return_value=archive,
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_fuzzy",
            return_value=fuzzy,
        ), patch.object(
            nightly_eval,
            "_snapshot_coverage",
            return_value=coverage_sources,
        ):
            first = nightly_eval.build_report(
                root,
                days=2,
                history_path=history,
            )
            self.assertEqual(first["verdict"], "pass")
            self.assertFalse(first["baselineAvailable"])
            self.assertEqual(first["summary"]["failed"], 0)
            self.assertEqual(first["metrics"]["archiveAcceptRate"], 0.9)
            nightly_eval.append_history(history, first)
            archive["totals"]["acceptRate"] = 0.8
            second = nightly_eval.build_report(
                root,
                days=2,
                history_path=history,
            )
            self.assertEqual(second["verdict"], "fail")
            self.assertTrue(second["baselineAvailable"])
            archive_check = next(
                check for check in second["checks"]
                if check["id"] == "archive.acceptance"
            )
            self.assertEqual(archive_check["status"], "fail")
            self.assertEqual(archive_check["delta"], -0.1)
        for name, content in originals.items():
            self.assertEqual((root / "runtime" / name).read_bytes(), content)
        snapshots = list((root / "runtime" / "audit").glob(".eval-snapshot-*"))
        self.assertEqual(snapshots, [])
        rows = nightly_eval.load_history(history)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["verdict"], "pass")

    def test_build_report_accepts_explicit_runtime_dir(self):
        directory, root = self._root()
        self.addCleanup(directory.cleanup)
        alternate = root / "data-runtime"
        shutil.copytree(root / "runtime", alternate)
        with patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_overrides",
            return_value={
                "overrides": 0,
                "passed": 0,
                "failed": 0,
                "passRate": 0.0,
                "failures": [],
            },
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_archive",
            return_value={
                "totals": {
                    "records": 1,
                    "accepted": 1,
                    "rejected": 0,
                    "errors": 0,
                    "acceptRate": 1.0,
                },
                "drift": {},
            },
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_fuzzy",
            return_value={
                "samples": 1,
                "top1Recall": 1.0,
                "top5Recall": 1.0,
                "latencyMsPerQuery": 1.0,
            },
        ), patch.object(
            nightly_eval,
            "_snapshot_coverage",
            return_value=[{
                "id": "voh3",
                "coverage": 0.99,
                "maxGapSeconds": 0,
                "segments": 100,
            }],
        ):
            report = nightly_eval.build_report(
                root,
                days=2,
                runtime_dir=alternate,
            )
        self.assertEqual(report["verdict"], "pass")
        self.assertIn(".eval-snapshot-", report["details"]["snapshot"]["runtimeDir"])

    def test_override_failure_fails_evaluation(self):
        directory, root = self._root()
        self.addCleanup(directory.cleanup)
        bad_overrides = {
            "overrides": 3,
            "passed": 2,
            "failed": 1,
            "passRate": 0.6667,
            "failures": [{"seq": 1}],
        }
        with patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_overrides",
            return_value=bad_overrides,
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_archive",
            return_value={
                "totals": {
                    "records": 10,
                    "accepted": 9,
                    "rejected": 1,
                    "errors": 0,
                    "acceptRate": 0.9,
                },
                "drift": {},
            },
        ), patch.object(
            nightly_eval.eval_accuracy,
            "evaluate_fuzzy",
            return_value={
                "samples": 60,
                "top1Recall": 0.8,
                "top5Recall": 0.9,
                "latencyMsPerQuery": 1.2,
            },
        ), patch.object(
            nightly_eval,
            "_snapshot_coverage",
            return_value=[{
                "id": "voh3",
                "coverage": 0.99,
                "maxGapSeconds": 0,
                "segments": 1400,
            }],
        ):
            report = nightly_eval.build_report(root, days=2)
        self.assertEqual(report["verdict"], "fail")
        check = next(
            item for item in report["checks"]
            if item["id"] == "overrides.alignment"
        )
        self.assertEqual(check["status"], "fail")
        self.assertEqual(check["detail"], "2/3 passed, failed 1")


if __name__ == "__main__":
    unittest.main()
