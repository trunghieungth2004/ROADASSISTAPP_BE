import argparse
import json
import os
import sys
from datetime import datetime

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, RichLog, Static

TOOLS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import routing_common


def tiles_age(value) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    moment = datetime.fromtimestamp(value)
    seconds = max(0, int((datetime.now() - moment).total_seconds()))
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def overview_text(data: dict) -> Text:
    status = data.get("status") or {}
    body = status.get("body") if isinstance(status.get("body"), dict) else {}
    cloud = data.get("cloud") or {}
    smoke = data.get("smoke") or {}
    smoke_body = smoke.get("body") if isinstance(smoke.get("body"), dict) else {}
    trip = smoke_body.get("trip") if isinstance(smoke_body, dict) else {}
    summary = trip.get("summary") if isinstance(trip, dict) else {}
    ok = status.get("statusCode") == 200
    lines = [
        ("ROUTING", "bold reverse"),
        ("  ", ""),
        (str(data.get("url") or "-"), "bold"),
        ("\n\nstatus   ", "dim"),
        (
            f"{status.get('statusCode')} in {status.get('latencyMs')}ms",
            "bold green" if ok else "bold red",
        ),
        ("  version ", "dim"),
        (str(body.get("version") or "-"), ""),
        ("  tiles ", "dim"),
        (tiles_age(body.get("tileset_last_modified")), ""),
    ]
    if cloud.get("available"):
        lines.extend([
            ("\nrevision ", "dim"),
            (str(cloud.get("revision") or "-"), ""),
            ("  url ", "dim"),
            (str(cloud.get("url") or "-"), ""),
            ("\nimage    ", "dim"),
            (str(cloud.get("image") or "-")[:100], ""),
            ("\ninstances", "dim"),
            (
                f" min {cloud.get('minInstances')} max {cloud.get('maxInstances')}",
                "",
            ),
        ])
    elif cloud:
        lines.extend([
            ("\ncloud    ", "dim"),
            (str(cloud.get("error") or "unavailable"), "yellow"),
        ])
    if smoke:
        lines.extend([
            ("\n\nsmoke    ", "dim"),
            (
                f"{smoke.get('statusCode')} in {smoke.get('latencyMs')}ms",
                "bold green" if smoke.get("statusCode") == 200 else "bold red",
            ),
            ("  trip ", "dim"),
            (str(trip.get("status")), ""),
            ("  distance ", "dim"),
            (str(summary.get("length") if isinstance(summary, dict) else "-"), ""),
            ("  duration ", "dim"),
            (str(summary.get("time") if isinstance(summary, dict) else "-"), ""),
        ])
    error = status.get("error") or smoke.get("error")
    if error:
        lines.extend([("\n\nerror    ", "dim"), (str(error), "bold red")])
    return Text.assemble(*lines)


class RoutetopApp(App[None]):
    TITLE = "routetop"
    CSS = """
    Screen {
        layout: vertical;
    }
    #overview {
        height: auto;
        padding: 1 2;
    }
    #logs {
        height: 1fr;
        border: solid $primary;
    }
    """
    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("s", "smoke", "Smoke"),
        Binding("l", "logs", "Logs"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        url: str = "",
        refresh_seconds: int = 30,
        cloud: bool = False,
    ):
        super().__init__()
        self.url = url
        self.refresh_seconds = refresh_seconds
        self.cloud = cloud
        self.status = {}
        self.cloud_info = {}
        self.smoke = {}

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="overview")
        yield RichLog(id="logs", markup=False, wrap=True)
        yield Footer()

    def on_mount(self) -> None:
        self.refresh_data()
        self.set_interval(self.refresh_seconds, self.refresh_data)

    def update_view(self) -> None:
        self.query_one("#overview", Static).update(overview_text({
            "url": self.url or routing_common.valhalla_url(),
            "status": self.status,
            "cloud": self.cloud_info,
            "smoke": self.smoke,
        }))

    @work(thread=True, exclusive=True, group="status")
    def refresh_data(self) -> None:
        self.status = routing_common.status(self.url)
        self.cloud_info = routing_common.cloud_run() if self.cloud else {}
        self.call_from_thread(self.update_view)

    @work(thread=True, exclusive=True, group="smoke")
    def run_smoke(self) -> None:
        self.smoke = routing_common.smoke(self.url)
        self.call_from_thread(self.update_view)

    @work(thread=True, exclusive=True, group="logs")
    def load_logs(self) -> None:
        result = routing_common.cloud_logs(80)
        text = result.get("text") or result.get("error") or "no logs"
        self.call_from_thread(self.query_one("#logs", RichLog).write, text)

    def action_refresh(self) -> None:
        self.refresh_data()

    def action_smoke(self) -> None:
        self.run_smoke()

    def action_logs(self) -> None:
        self.load_logs()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="")
    parser.add_argument("--refresh", type=int, default=30)
    parser.add_argument("--cloud", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.once:
        data = {
            "url": args.url or routing_common.valhalla_url(),
            "status": routing_common.status(args.url),
            "cloud": routing_common.cloud_run() if args.cloud else {},
        }
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    RoutetopApp(
        url=args.url,
        refresh_seconds=max(5, args.refresh),
        cloud=args.cloud,
    ).run()


if __name__ == "__main__":
    main()
