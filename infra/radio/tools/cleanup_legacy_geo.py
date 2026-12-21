#!/usr/bin/env python3
import argparse
import json
import os
import shutil
from pathlib import Path

SQLITE = "hcmc_gazetteer.sqlite"
LEGACY_FILES = ("hcmc_gazetteer.json",)
LEGACY_RADIO_ASSETS = ("data/hcmc_segments.json",)


def env_value(path: Path, key: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        return ""
    return ""


def resolve_runtime(root: Path, configured: str) -> Path:
    if configured:
        return Path(configured).resolve()
    data_dir = env_value(root / ".env", "RADIO_DATA_DIR")
    if data_dir and Path(data_dir).is_absolute() and Path(data_dir).exists():
        return Path(data_dir)
    return root / "runtime"


class Plan:
    def __init__(self):
        self.actions = []

    def remove(self, path: Path, reason: str, missing_skip: bool = True):
        if not path.exists() and not path.is_symlink():
            if missing_skip:
                self.actions.append({
                    "action": "skip",
                    "path": str(path),
                    "reason": "missing",
                })
            return
        self.actions.append({
            "action": "remove",
            "path": str(path),
            "reason": reason,
        })


def current_version_dir(gazetteer_dir: Path) -> Path | None:
    current = gazetteer_dir / "current"
    try:
        return current.resolve()
    except OSError:
        return None


def plan_cleanup_legacy(plan: Plan, root: Path, runtime: Path, force: bool):
    gazetteer_dir = runtime / "gazetteer"
    current_dir = current_version_dir(gazetteer_dir)
    if current_dir is not None:
        has_sqlite = (current_dir / SQLITE).exists()
        has_legacy = any((current_dir / name).exists() for name in LEGACY_FILES)
        if has_legacy and not has_sqlite and not force:
            raise SystemExit(
                "refusing legacy cleanup: current gazetteer version has no SQLite artifact"
            )
    if gazetteer_dir.exists():
        versions = gazetteer_dir / "versions"
        if versions.exists():
            for version in sorted(versions.iterdir()):
                if not version.is_dir():
                    continue
                for name in LEGACY_FILES:
                    plan.remove(
                        version / name,
                        "legacy JSON gazetteer fallback",
                    )
    for relative in (
        "data/hcmc_gazetteer.json",
        *LEGACY_RADIO_ASSETS,
    ):
        plan.remove(root / relative, "legacy baked asset")
    plan.remove(
        root.parent.parent / "functions/service/radio/data/segment_index.json",
        "legacy baked asset",
    )


def plan_teardown_legacy(plan: Plan, root: Path, runtime: Path, force: bool):
    plan_cleanup_legacy(plan, root, runtime, force)
    versions = runtime / "gazetteer" / "versions"
    if not versions.exists():
        return
    current = current_version_dir(runtime / "gazetteer")
    for version in sorted(versions.iterdir()):
        if not version.is_dir():
            continue
        if current is not None and version.resolve() == current.resolve():
            continue
        if not (version / SQLITE).exists():
            plan.remove(version, "legacy-only gazetteer version")


def plan_teardown_sqlite(plan: Plan, root: Path, runtime: Path, force: bool):
    configured = env_value(root / ".env", "RADIO_GAZETTEER_PATH")
    if configured.endswith(".sqlite") and not force:
        raise SystemExit(
            "refusing SQLite teardown while RADIO_GAZETTEER_PATH points at SQLite; "
            "pass --force after stopping the radio service"
        )
    gazetteer_dir = runtime / "gazetteer"
    versions = gazetteer_dir / "versions"
    if versions.exists():
        for version in sorted(versions.iterdir()):
            if not version.is_dir():
                continue
            plan.remove(version / SQLITE, "SQLite gazetteer artifact")
    plan.remove(gazetteer_dir / "current", "gazetteer current symlink")
    plan.remove(gazetteer_dir / "state.json", "gazetteer sync state")
    plan.remove(root / "data" / SQLITE, "baked SQLite gazetteer")


def plan_teardown_all(plan: Plan, root: Path, runtime: Path, force: bool):
    plan_teardown_legacy(plan, root, runtime, force)
    plan_teardown_sqlite(plan, root, runtime, force)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument(
        "--mode",
        choices=(
            "dry-run",
            "cleanup-legacy",
            "teardown-legacy",
            "teardown-sqlite",
            "teardown-all",
        ),
        default="dry-run",
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    runtime = resolve_runtime(root, args.runtime_dir)
    plan = Plan()
    if args.mode == "cleanup-legacy":
        plan_cleanup_legacy(plan, root, runtime, args.force)
    elif args.mode == "teardown-legacy":
        plan_teardown_legacy(plan, root, runtime, args.force)
    elif args.mode == "teardown-sqlite":
        plan_teardown_sqlite(plan, root, runtime, args.force)
    elif args.mode == "teardown-all":
        plan_teardown_all(plan, root, runtime, args.force)
    removed = 0
    for item in plan.actions:
        path = Path(item["path"])
        if item["action"] == "remove" and args.mode != "dry-run" and args.apply:
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                item["status"] = "removed"
                removed += 1
            except OSError as error:
                item["status"] = "error"
                item["error"] = str(error)
        elif item["action"] == "remove":
            item["status"] = "planned"
        else:
            item["status"] = item["action"]
    print(json.dumps({
        "root": str(root),
        "runtimeDir": str(runtime),
        "mode": args.mode,
        "apply": bool(args.apply and args.mode != "dry-run"),
        "actions": plan.actions,
        "removed": removed,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
