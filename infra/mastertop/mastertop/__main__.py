import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import paths as _paths

import routing_common
from fantop.app import DEFAULT_URL as FAN_DEFAULT_URL, FanClient, FanError, FantopPane
from radiotop.app import RadiotopPane
from radiotop.client import DEFAULT_URL as RADIO_DEFAULT_URL, RadioClient, RadioError, load_secret
from routetop.app import RoutetopPane
from watchtop.app import WatchTopPane
from watchtop.status import (
    attach_fan_status,
    collect_status as collect_watch_status,
    remote_status as remote_watch_status,
)

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ROUTING_API_URL = "https://api-pgjgmzblba-as.a.run.app"


def load_routing_secret(path: str) -> str:
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        value = doc.get("secret") or doc.get("token") or ""
        return value if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mastertop",
        description="Unified RoadAssist Pi dashboard (Radio, Routing, Fan, Watch tiles).",
    )
    global_group = parser.add_argument_group("Global")
    global_group.add_argument(
        "--tz-offset",
        type=float,
        default=float(os.getenv("MASTER_TZ_OFFSET", "7")),
        help="Display timezone offset in hours for all tabs (default: 7)",
    )
    global_group.add_argument("--once", action="store_true", help="Print aggregate JSON snapshot and exit")

    pi_group = parser.add_argument_group("Pi connection")
    pi_group.add_argument(
        "--ssh-host",
        default=os.getenv("MASTER_SSH_HOST", ""),
        help="Shared Pi SSH target for Routing probes and Watch status/tiles",
    )
    pi_group.add_argument(
        "--ssh-key",
        default=os.getenv("MASTER_SSH_KEY", os.getenv("WATCH_TILES_SSH_KEY", "~/.ssh/roadassist_pi")),
        help="Shared SSH private key path",
    )

    radio_group = parser.add_argument_group("Radio")
    radio_group.add_argument("--radio-url", default=os.getenv("RADIO_API_URL", "http://127.0.0.1:18090"))
    radio_group.add_argument("--radio-refresh", type=float, default=5.0)
    radio_group.add_argument("--radio-env-file", default=None)
    radio_group.add_argument("--radio-secret", default=None)

    routing_group = parser.add_argument_group("Routing")
    routing_group.add_argument("--routing-url", default=os.getenv("ROUTING_URL", "http://127.0.0.1:18002"))
    routing_group.add_argument("--routing-refresh", type=int, default=30)
    routing_group.add_argument("--routing-cloud", action="store_true")
    routing_group.add_argument("--routing-host-url", default="")
    routing_group.add_argument("--routing-api-url", default=os.getenv("ROUTING_API_URL", DEFAULT_ROUTING_API_URL))
    routing_group.add_argument("--routing-api-secret", default="")
    routing_group.add_argument("--routing-api-secret-file", default="")

    fan_group = parser.add_argument_group("Fan")
    fan_group.add_argument("--fan-url", default=os.getenv("FAN_CONTROL_URL", "http://127.0.0.1:18092"))
    fan_group.add_argument("--fan-token", default=os.getenv("FAN_CONTROL_TOKEN", ""))
    fan_group.add_argument("--fan-refresh", type=float, default=2.0)

    watch_group = parser.add_argument_group("Watch tiles")
    watch_group.add_argument(
        "--watch-root",
        default=os.getenv("MASTER_WATCH_ROOT", os.getenv("WATCH_TILES_ROOT", "/home/archlinux/roadassist-watch-tiles")),
        help="Watch tiles root on the Pi/local host",
    )
    watch_group.add_argument(
        "--watch-gateway-url",
        default=os.getenv("WATCH_TILES_GATEWAY_URL", "http://127.0.0.1:8080/watch-tiles/current"),
    )
    watch_group.add_argument("--watch-token-file", default=os.getenv("WATCH_TILES_TOKEN_FILE", ""))
    watch_group.add_argument("--watch-manifest-url", default=os.getenv("WATCH_TILES_MANIFEST_URL", ""))
    watch_group.add_argument(
        "--watch-stale-hours",
        type=float,
        default=float(os.getenv("WATCHTOP_STALE_HOURS", "192")),
    )
    watch_group.add_argument(
        "--watch-refresh",
        type=float,
        default=float(os.getenv("MASTER_WATCH_REFRESH", os.getenv("WATCHTOP_AUTO_REFRESH", "25"))),
        help="Watch tab auto-refresh interval in seconds (default: 25)",
    )
    return parser

def collect_once(args) -> dict:
    radio_secret = load_secret(args.radio_env_file, args.radio_secret)
    radio_client = RadioClient(args.radio_url, radio_secret)
    try:
        radio = {"health": radio_client.health(), "error": None}
    except RadioError as error:
        radio = {"health": {}, "error": str(error)}
    finally:
        radio_client.close()

    routing_secret = args.routing_api_secret or load_routing_secret(args.routing_api_secret_file)
    routing = {
        "url": args.routing_url or routing_common.valhalla_url(),
        "status": None,
        "host": {},
        "routes": {},
        "remote": {},
        "cloud": {},
        "error": None,
    }
    tasks = {
        "status": lambda: routing_common.status(args.routing_url),
        "host": (lambda: routing_common.host_health(args.routing_host_url)) if args.routing_host_url else None,
        "routes": (lambda: routing_common.recent_routes(args.routing_api_url, routing_secret)) if args.routing_api_url and routing_secret else None,
        "remote": (lambda: routing_common.remote_probe(args.ssh_host, args.ssh_key)) if args.ssh_host else None,
        "cloud": routing_common.cloud_run if args.routing_cloud else None,
    }
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            name: pool.submit(task)
            for name, task in tasks.items()
            if task is not None
        }
        for name, future in futures.items():
            try:
                routing[name] = future.result()
            except Exception as error:
                if name == "status":
                    routing["status"] = {"statusCode": None, "error": str(error)}
                routing["error"] = routing["error"] or str(error)
    if routing["status"] is None:
        routing["status"] = {}

    fan_client = FanClient(args.fan_url, token=args.fan_token)
    try:
        fan = {
            "status": fan_client.status(),
            "config": fan_client.config(),
            "error": None,
        }
    except FanError as error:
        fan = {"status": {}, "config": {}, "error": str(error)}

    watch_args = SimpleNamespace(
        root=args.watch_root,
        gateway_url=args.watch_gateway_url,
        token_file=args.watch_token_file,
        manifest_url=args.watch_manifest_url,
        stale_hours=args.watch_stale_hours,
        ssh_host=args.ssh_host,
        ssh_key=args.ssh_key,
        remote_root=args.watch_root,
        remote_script=f"{args.watch_root}/tools/watchtop/watchtop/status.py",
        fan_url="" if args.ssh_host else args.fan_url,
    )
    try:
        if args.ssh_host:
            watch = remote_watch_status(watch_args)
            watch = attach_fan_status(watch, args.fan_url)
        else:
            watch = collect_watch_status(
                root=args.watch_root,
                gateway_url=args.watch_gateway_url,
                token_file=args.watch_token_file,
                manifest_url=args.watch_manifest_url,
                stale_seconds=args.watch_stale_hours * 3600,
                fan_url=args.fan_url,
            )
    except Exception as error:
        watch = {"badge": "ERROR", "error": str(error)}

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "radio": radio,
        "routing": routing,
        "fan": fan,
        "watch": watch,
    }


def build_panes(args):
    radio_secret = load_secret(args.radio_env_file, args.radio_secret)
    radio_client = RadioClient(args.radio_url, radio_secret)
    radio_pane = RadiotopPane(
        radio_client,
        refresh_seconds=args.radio_refresh,
        tz_offset_hours=args.tz_offset,
        fan_url=args.fan_url,
    )
    routing_secret = args.routing_api_secret or load_routing_secret(args.routing_api_secret_file)
    routing_pane = RoutetopPane(
        url=args.routing_url,
        refresh_seconds=max(5, args.routing_refresh),
        cloud=args.routing_cloud,
        host_url=args.routing_host_url,
        ssh_host=args.ssh_host,
        ssh_key=args.ssh_key,
        api_url=args.routing_api_url,
        api_secret=routing_secret,
        tz_offset=args.tz_offset,
        fan_url=args.fan_url,
    )
    fan_client = FanClient(args.fan_url, token=args.fan_token)
    fan_pane = FantopPane(
        fan_client,
        refresh_seconds=args.fan_refresh,
    )
    watch_pane = WatchTopPane(
        args.watch_root,
        gateway_url=args.watch_gateway_url,
        token_file=args.watch_token_file,
        manifest_url=args.watch_manifest_url,
        ssh_host=args.ssh_host,
        ssh_key=args.ssh_key,
        remote_root=args.watch_root,
        stale_hours=args.watch_stale_hours,
        tz_offset=args.tz_offset,
        auto_refresh_seconds=args.watch_refresh,
        fan_url=args.fan_url,
        local_fan_fetch=True,
    )
    return radio_client, [radio_pane, routing_pane, fan_pane, watch_pane]


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.once:
        try:
            payload = collect_once(args)
        except Exception as error:
            print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    from .app import MasterApp

    radio_client, panes = build_panes(args)
    try:
        MasterApp(panes).run()
    finally:
        try:
            radio_client.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
