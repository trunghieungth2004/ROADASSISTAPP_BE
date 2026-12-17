import argparse
import json
import os

from .client import DEFAULT_URL, RadioClient, load_secret


def main() -> None:
    parser = argparse.ArgumentParser(prog="radiotop")
    parser.add_argument("--url", default=os.getenv("RADIO_API_URL", DEFAULT_URL))
    parser.add_argument("--refresh", type=float, default=5.0)
    parser.add_argument(
        "--tz-offset",
        type=float,
        default=float(os.getenv("RADIOTOP_TZ_OFFSET", "0")),
    )
    parser.add_argument("--env-file", default=None)
    parser.add_argument("--secret", default=None)
    parser.add_argument("--fan-url", default=os.getenv("FAN_CONTROL_URL", ""))
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    secret = load_secret(args.env_file, args.secret)
    client = RadioClient(args.url, secret)
    try:
        if args.once:
            print(json.dumps(client.health(), ensure_ascii=False, indent=2))
            return
        from .app import RadiotopApp
        RadiotopApp(
            client,
            args.refresh,
            args.tz_offset,
            args.fan_url,
        ).run()
    finally:
        client.close()


if __name__ == "__main__":
    main()
