#!/usr/bin/env python3
import argparse
import json
import os
import shutil
from datetime import datetime, timezone


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def path_for(root: str) -> str:
    import sys

    tools = os.path.join(ROOT, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    from hotspots import resolve_runtime

    return os.path.join(resolve_runtime(root), "location-overrides.json")


def load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save(path: str, overrides: dict) -> None:
    if os.path.exists(path):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shutil.copy2(path, f"{path}.bak-{stamp}")
    temporary = f"{path}.tmp-{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(overrides, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    setter = sub.add_parser("set")
    setter.add_argument("seq", type=int)
    setter.add_argument("--lat", type=float)
    setter.add_argument("--lng", type=float)
    setter.add_argument("--label")
    setter.add_argument("--kind")
    setter.add_argument("--reason", default="")
    setter.add_argument("--reject", action="store_true")
    setter.add_argument("--keep", action="store_true")
    setter.add_argument("--precision")
    remover = sub.add_parser("remove")
    remover.add_argument("seq", type=int)
    args = parser.parse_args()

    path = path_for(args.root)
    overrides = load(path)
    if args.command == "list":
        print(json.dumps(overrides, ensure_ascii=False, indent=2, sort_keys=True))
        return
    key = str(args.seq)
    if args.command == "remove":
        overrides.pop(key, None)
        save(path, overrides)
        print(f"removed {key}")
        return
    entry = {"reason": args.reason}
    if args.reject:
        entry["action"] = "reject"
    elif args.keep:
        entry["action"] = "keep"
    else:
        if args.lat is None or args.lng is None:
            parser.error("set requires --lat and --lng unless --reject is used")
        entry.update({
            "action": "relocate",
            "lat": args.lat,
            "lng": args.lng,
        })
        if args.label:
            entry["label"] = args.label
        if args.kind:
            entry["kind"] = args.kind
    if args.precision:
        entry["precision"] = args.precision
    overrides[key] = entry
    save(path, overrides)
    print(f"wrote {key}: {json.dumps(entry, ensure_ascii=False)}")


if __name__ == "__main__":
    main()
