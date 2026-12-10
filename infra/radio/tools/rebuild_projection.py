#!/usr/bin/env python3
import argparse
import json
import os
import sys


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import hotspots


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=ROOT)
    args = parser.parse_args()
    runtime = hotspots.resolve_runtime(args.root)
    database = hotspots.ensure_projection(runtime, force=True)
    records = hotspots.load_projected_incidents(runtime)
    print(json.dumps({
        "database": database,
        "reports": len(records),
    }, indent=2))


if __name__ == "__main__":
    main()
