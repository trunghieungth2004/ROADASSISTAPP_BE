import argparse
import json
import os
import sys
from pathlib import Path

from .status import collect_status, remote_status


def main():
    parser = argparse.ArgumentParser(prog="watchtop")
    parser.add_argument("--root", default=os.getenv("WATCH_TILES_ROOT", "/home/archlinux/roadassist-watch-tiles"))
    parser.add_argument("--gateway-url", default=os.getenv("WATCH_TILES_GATEWAY_URL", "http://127.0.0.1:8080/watch-tiles/current"))
    parser.add_argument("--token-file", default=os.getenv("WATCH_TILES_TOKEN_FILE", ""))
    parser.add_argument("--manifest-url", default=os.getenv("WATCH_TILES_MANIFEST_URL", ""))
    parser.add_argument("--stale-hours", type=float, default=float(os.getenv("WATCHTOP_STALE_HOURS", "192")))
    parser.add_argument("--tz-offset", type=float, default=float(os.getenv("WATCHTOP_TZ_OFFSET", "7")))
    parser.add_argument("--auto-refresh", type=float, default=float(os.getenv("WATCHTOP_AUTO_REFRESH", "25")))
    parser.add_argument("--fan-url", default=os.getenv("WATCHTOP_FAN_URL", "http://127.0.0.1:8095"))
    parser.add_argument("--no-host", action="store_true")
    parser.add_argument("--ssh-host", default="")
    parser.add_argument("--ssh-key", default=os.getenv("WATCH_TILES_SSH_KEY", "~/.ssh/roadassist_pi"))
    parser.add_argument("--remote-root", default="/home/archlinux/roadassist-watch-tiles")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.once:
        try:
            if args.ssh_host:
                payload = remote_status(args)
            else:
                payload = collect_status(
                    root=args.root,
                    gateway_url=args.gateway_url,
                    token_file=args.token_file,
                    manifest_url=args.manifest_url,
                    stale_seconds=args.stale_hours * 3600,
                    fan_url=args.fan_url,
                    include_host=not args.no_host,
                )
        except Exception as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    from .app import WatchTopApp
    WatchTopApp(
        root=args.root,
        gateway_url=args.gateway_url,
        token_file=args.token_file,
        manifest_url=args.manifest_url,
        ssh_host=args.ssh_host,
        ssh_key=args.ssh_key,
        remote_root=args.remote_root,
        stale_hours=args.stale_hours,
        tz_offset=args.tz_offset,
        auto_refresh_seconds=args.auto_refresh,
        fan_url=args.fan_url,
    ).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
