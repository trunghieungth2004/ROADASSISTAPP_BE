import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

MASTER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = MASTER_ROOT.parents[1]
if str(MASTER_ROOT) not in sys.path:
    sys.path.insert(0, str(MASTER_ROOT))

from mastertop.app import MasterApp
from mastertop import __main__ as master_main
from radiotop.app import IncidentScreen, RadiotopPane
from routetop.app import RouteScreen, RoutetopPane
from fantop.app import FantopPane, PointForm
from watchtop.app import WatchTopPane
from watchtop.preview import TilePreviewScreen
from tui_common import ConfirmScreen, HelpScreen, ServicePane, TabButton
import routing_common


class DummyPane(ServicePane):
    def __init__(self, tab_id, title):
        super().__init__()
        self.tab_id = tab_id
        self.tab_title = title
        self.activated = 0
        self.deactivated = 0
        self.refreshed = 0

    def compose(self):
        from textual.widgets import Static
        yield Static(self.tab_title, id=f"dummy-{self.tab_id}")

    def refresh_active(self):
        self.refreshed += 1

    def set_active(self, active):
        if active:
            self.activated += 1
        else:
            self.deactivated += 1
        super().set_active(active)


class FakeRadioClient:
    def __init__(self):
        self.closed = False

    def health(self):
        return {
            "sources": [],
            "providers": {},
            "today": {},
            "extractor": {},
            "queue": {},
            "host": {"resources": {}},
            "gazetteer": {"pipeline": "spatialite", "format": "spatialite"},
            "resolver": {"engine": "spatialite"},
        }

    def events(self, after):
        return {"seq": 0, "events": []}

    def incidents(self, after, view="grouped"):
        return {
            "seq": 1,
            "incidents": [{
                "seq": 1,
                "source": "src",
                "type": "ACCIDENT",
                "candidateState": "confirmed",
                "matchedLabel": "Test Rd",
                "segmentStart": "2026-12-19T00:00:00+00:00",
                "confidence": 0.8,
            }],
            "summary": {"confirmed": 1},
        }

    def audit(self):
        return {"available": True, "report": {}}

    def hotspots(self, days=7):
        return {"totals": {}, "roads": []}

    def close(self):
        self.closed = True


class FakeFanClient:
    def status(self):
        return {
            "ok": True,
            "controlMode": "curve",
            "fanDutyPercent": 40.0,
            "tempC": 40.0,
            "rpm": 5000.0,
        }

    def config(self):
        return {
            "mode": "curve",
            "curve": [
                {"temp_c": 25.0, "duty_percent": 30.0},
                {"temp_c": 45.0, "duty_percent": 50.0},
            ],
        }


class MasterShellTests(unittest.IsolatedAsyncioTestCase):
    async def test_tabs_switch_and_badges(self):
        panes = [
            DummyPane("radio", "Radio"),
            DummyPane("routing", "Routing"),
            DummyPane("fan", "Fan"),
            DummyPane("watch", "Watch tiles"),
        ]
        app = MasterApp(panes)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "radio")
            self.assertEqual(len(app.screen.query(TabButton)), 4)
            app.set_tab_badge("radio", "OK")
            await pilot.pause(0.1)
            bar_text = " ".join(str(button.render()) for button in app.screen.query(TabButton))
            self.assertIn("Radio", bar_text)
            self.assertIn("●", bar_text)
            self.assertNotIn("OK", bar_text)
            await pilot.click("#tab-routing")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "routing")
            await pilot.press("ctrl+1")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "radio")
            await pilot.press("ctrl+2")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "routing")
            self.assertEqual(app.panes_by_id["routing"].activated, 2)
            await pilot.press("ctrl+3")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "fan")
            await pilot.press("ctrl+4")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "watch")
            app.switch_tab("radio")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "radio")

    async def test_real_panes_mount_in_master(self):
        from fantop.app import FantopPane
        from radiotop.app import RadiotopPane
        from routetop.app import RoutetopPane
        from watchtop.app import WatchTopPane
        import routing_common

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with (
            patch.object(routing_common, "status", return_value={"statusCode": 200, "body": {}, "latencyMs": 1}),
            patch.object(routing_common, "host_health", return_value={"statusCode": 200, "body": {}}),
            patch.object(routing_common, "recent_routes", return_value={"routes": []}),
            patch.object(routing_common, "remote_probe", return_value={"data": {}}),
            patch.object(routing_common, "cloud_run", return_value={}),
        ):
            panes = [
                RadiotopPane(FakeRadioClient(), refresh_seconds=999, tz_offset_hours=7),
                RoutetopPane(url="https://valhalla.example", refresh_seconds=999, host_url="http://host/health"),
                FantopPane(FakeFanClient(), refresh_seconds=999),
                WatchTopPane(temp.name, gateway_url="", token_file="", manifest_url="", stale_hours=192.0),
            ]
            app = MasterApp(panes)
            async with app.run_test(size=(140, 50)) as pilot:
                await pilot.pause(0.8)
                self.assertEqual(app.active_tab, "radio")
                self.assertTrue(app.screen.query_one("#incidents-table"))
                app.switch_tab("routing")
                await pilot.pause(0.6)
                self.assertTrue(app.screen.query_one("#routes-table"))
                app.switch_tab("fan")
                await pilot.pause(0.5)
                self.assertEqual(app.screen.query_one("#curve-table").row_count, 2)
                app.switch_tab("watch")
                await pilot.pause(0.3)
                self.assertTrue(app.screen.query_one("#watch-status"))
                self.assertTrue(app.screen.query_one("#watch-resources"))
                self.assertIn("RESOURCES", str(app.screen.query_one("#watch-resources").render()))
                app.switch_tab("radio")
                await pilot.pause(0.4)
                self.assertTrue(app.screen.query_one("#incidents-table"))


class MasterInteractionTests(unittest.IsolatedAsyncioTestCase):
    def _panes(self, with_routes=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        route = {
            "id": "r1",
            "lastSeenAt": "2026-12-19T00:00:00+00:00",
            "origin": {"lat": 10.7, "lng": 106.6},
            "destination": {"lat": 10.8, "lng": 106.7},
            "primary": {
                "distanceMeters": 1000,
                "durationSeconds": 60,
                "source": "valhalla",
            },
        }
        routes = [route] if with_routes else []
        patches = [
            patch.object(routing_common, "status", return_value={"statusCode": 200, "body": {}}),
            patch.object(routing_common, "host_health", return_value={"statusCode": 200, "body": {}}),
            patch.object(routing_common, "recent_routes", return_value={"routes": routes}),
            patch.object(routing_common, "remote_probe", return_value={"data": {}}),
            patch.object(routing_common, "cloud_run", return_value={}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return [
            RadiotopPane(FakeRadioClient(), refresh_seconds=999, tz_offset_hours=7),
            RoutetopPane(
                url="https://valhalla.example",
                refresh_seconds=999,
                api_url="https://api.example",
                api_secret="secret",
            ),
            FantopPane(FakeFanClient(), refresh_seconds=999),
            WatchTopPane(
                temp.name,
                gateway_url="",
                manifest_url="",
                token_file="",
                stale_hours=192.0,
                auto_refresh_seconds=999.0,
            ),
        ]

    async def test_focus_open_detail_restore_and_preserve(self):
        app = MasterApp(self._panes())
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(1.0)
            self.assertEqual(app.screen.focused.id, "incidents-table")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, IncidentScreen)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "incidents-table")

            await pilot.press("e")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "events-log")
            app.switch_tab("routing")
            await pilot.pause(0.6)
            self.assertEqual(app.screen.focused.id, "routes-table")
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, RouteScreen)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "routes-table")

            app.switch_tab("radio")
            await pilot.pause(0.5)
            self.assertEqual(app.screen.focused.id, "events-log")
            await pilot.press("i")
            await pilot.pause(0.2)
            self.assertEqual(app.screen.focused.id, "incidents-table")

            app.switch_tab("fan")
            await pilot.pause(0.5)
            self.assertEqual(app.screen.focused.id, "curve-table")
            await pilot.press("down")
            await pilot.pause(0.2)
            table = app.screen.query_one("#curve-table")
            self.assertEqual(table.cursor_row, 1)
            await pilot.press("enter")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, PointForm)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "curve-table")

            app.switch_tab("watch")
            await pilot.pause(0.6)
            self.assertEqual(app.screen.focused.id, "watch-scroll")
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertIsInstance(app.screen, TilePreviewScreen)
            await pilot.press("escape")
            await pilot.pause(0.3)
            self.assertEqual(app.screen.focused.id, "watch-scroll")

            app.switch_tab("radio")
            await pilot.pause(0.4)
            await pilot.press("question_mark")
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, HelpScreen)
            await pilot.press("ctrl+2")
            await pilot.pause(0.2)
            self.assertEqual(app.active_tab, "radio")
            self.assertIsInstance(app.screen, HelpScreen)
            await pilot.press("q")
            await pilot.pause(0.3)
            self.assertNotIsInstance(app.screen, HelpScreen)
            self.assertTrue(app.is_running)

    async def test_tab_cycle_and_modal_guards(self):
        app = MasterApp([
            DummyPane("radio", "Radio"),
            DummyPane("routing", "Routing"),
            DummyPane("fan", "Fan"),
            DummyPane("watch", "Watch tiles"),
        ])
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause(0.3)
            await pilot.press("ctrl+right")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "routing")
            await pilot.press("ctrl+left")
            await pilot.pause(0.3)
            self.assertEqual(app.active_tab, "radio")
            app.push_screen(ConfirmScreen("Proceed?"))
            await pilot.pause(0.3)
            self.assertIsInstance(app.screen, ConfirmScreen)
            await pilot.press("ctrl+2")
            await pilot.pause(0.2)
            self.assertEqual(app.active_tab, "radio")
            self.assertIsInstance(app.screen, ConfirmScreen)
            await pilot.press("q")
            await pilot.pause(0.3)
            self.assertNotIsInstance(app.screen, ConfirmScreen)
            self.assertTrue(app.is_running)
            await pilot.press("q")
            await pilot.pause(0.1)
            self.assertFalse(app.is_running)

    async def test_tab_badges_symbols_and_responsive_widths(self):
        for width, height in ((60, 24), (80, 30), (120, 40)):
            app = MasterApp([
                DummyPane("radio", "Radio"),
                DummyPane("routing", "Routing"),
                DummyPane("fan", "Fan"),
                DummyPane("watch", "Watch tiles"),
            ])
            async with app.run_test(size=(width, height)) as pilot:
                await pilot.pause(0.3)
                initial = " ".join(
                    str(button.render()) for button in app.screen.query(TabButton)
                )
                self.assertIn("…", initial)
                app.set_tab_badge("radio", "OK")
                app.set_tab_badge("routing", "WARN")
                app.set_tab_badge("fan", "STALE")
                app.set_tab_badge("watch", "ERR")
                await pilot.pause(0.2)
                buttons = list(app.screen.query(TabButton))
                text = " ".join(str(button.render()) for button in buttons)
                self.assertIn("1 Radio", text)
                self.assertNotIn("^1", text)
                self.assertIn("●", text)
                self.assertIn("▲", text)
                self.assertIn("✕", text)
                self.assertNotIn("OK", text)
                self.assertNotIn("WARN", text)
                self.assertNotIn("STALE", text)
                self.assertNotIn("ERR", text)
                for button in buttons:
                    self.assertGreater(button.region.width, 0)
                    self.assertLessEqual(button.region.right, width)
                hints = str(app.screen.query_one("#master-hints").render())
                self.assertIn("Ctrl+1-4", hints)
                self.assertNotIn("^1", hints)
                self.assertEqual(list(app.screen.query("#master-header")), [])

    async def test_empty_route_state_explains_next_step(self):
        panes = self._panes(with_routes=False)
        app = MasterApp(panes)
        async with app.run_test(size=(140, 50)) as pilot:
            await pilot.pause(0.8)
            app.switch_tab("routing")
            await pilot.pause(0.6)
            header = str(app.screen.query_one("#routes-header").render())
            self.assertIn("no recent route requests yet", header)
            app.switch_tab("radio")
            await pilot.pause(0.5)
            radio_header = str(app.screen.query_one("#incidents-header").render())
            self.assertNotIn("no incidents", radio_header)


class MasterCliTests(unittest.TestCase):
    def test_grouped_parser_and_removed_duplicates(self):
        parser = master_main.build_parser()
        help_text = parser.format_help()
        for title in ("Global", "Pi connection", "Radio", "Routing", "Fan", "Watch tiles"):
            self.assertIn(title, help_text)
        for flag in (
            "--tz-offset",
            "--ssh-host",
            "--ssh-key",
            "--watch-root",
            "--watch-refresh",
        ):
            self.assertIn(flag, help_text)
        for old_flag in (
            "--radio-tz-offset",
            "--routing-tz-offset",
            "--watch-tz-offset",
            "--routing-ssh-host",
            "--routing-ssh-key",
            "--watch-ssh-host",
            "--watch-ssh-key",
            "--watch-remote-root",
            "--watch-auto-refresh",
            "--watch-fan-url",
        ):
            self.assertNotIn(old_flag, help_text)
        args = parser.parse_args([
            "--tz-offset", "9.5",
            "--ssh-host", "pi@example",
            "--ssh-key", "/tmp/pi_key",
            "--watch-root", "/watch/root",
            "--watch-refresh", "42",
            "--fan-url", "http://fan.test",
        ])
        self.assertEqual(args.tz_offset, 9.5)
        self.assertEqual(args.ssh_host, "pi@example")
        self.assertEqual(args.ssh_key, "/tmp/pi_key")
        self.assertEqual(args.watch_root, "/watch/root")
        self.assertEqual(args.watch_refresh, 42.0)
        self.assertEqual(args.fan_url, "http://fan.test")
        self.assertFalse(hasattr(args, "radio_tz_offset"))
        self.assertFalse(hasattr(args, "watch_ssh_host"))
        import io
        from contextlib import redirect_stderr

        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["--routing-tz-offset", "7"])

    def test_shared_options_map_to_all_panes(self):
        args = master_main.build_parser().parse_args([
            "--tz-offset", "9.5",
            "--ssh-host", "pi@example",
            "--ssh-key", "/tmp/pi_key",
            "--watch-root", "/watch/root",
            "--watch-refresh", "42",
            "--fan-url", "http://fan.test",
        ])
        radio_client = SimpleNamespace(close=lambda: None)
        with (
            patch.object(master_main, "load_secret", return_value=""),
            patch.object(master_main, "load_routing_secret", return_value="routing-secret"),
            patch.object(master_main, "RadioClient", return_value=radio_client),
            patch.object(master_main, "RadiotopPane") as radio_pane,
            patch.object(master_main, "RoutetopPane") as routing_pane,
            patch.object(master_main, "FanClient", return_value=SimpleNamespace()),
            patch.object(master_main, "FantopPane") as fan_pane,
            patch.object(master_main, "WatchTopPane") as watch_pane,
        ):
            client, panes = master_main.build_panes(args)
        self.assertIs(client, radio_client)
        self.assertEqual(len(panes), 4)
        self.assertEqual(radio_pane.call_args.kwargs["tz_offset_hours"], 9.5)
        self.assertEqual(radio_pane.call_args.kwargs["fan_url"], "http://fan.test")
        routing_kwargs = routing_pane.call_args.kwargs
        self.assertEqual(routing_kwargs["tz_offset"], 9.5)
        self.assertEqual(routing_kwargs["ssh_host"], "pi@example")
        self.assertEqual(routing_kwargs["ssh_key"], "/tmp/pi_key")
        self.assertEqual(routing_kwargs["fan_url"], "http://fan.test")
        watch_args = watch_pane.call_args.args
        watch_kwargs = watch_pane.call_args.kwargs
        self.assertEqual(watch_args[0], "/watch/root")
        self.assertEqual(watch_kwargs["remote_root"], "/watch/root")
        self.assertEqual(watch_kwargs["ssh_host"], "pi@example")
        self.assertEqual(watch_kwargs["ssh_key"], "/tmp/pi_key")
        self.assertEqual(watch_kwargs["tz_offset"], 9.5)
        self.assertEqual(watch_kwargs["auto_refresh_seconds"], 42.0)
        self.assertEqual(watch_kwargs["fan_url"], "http://fan.test")
        self.assertTrue(watch_kwargs["local_fan_fetch"])
        self.assertEqual(fan_pane.call_count, 1)

    def test_collect_once_remote_watch_uses_shared_ssh_and_fan_url(self):
        args = master_main.build_parser().parse_args([
            "--radio-url", "http://radio.test",
            "--routing-url", "http://routing.test",
            "--fan-url", "http://fan.test",
            "--watch-root", "/watch/root",
            "--ssh-host", "pi@example",
            "--ssh-key", "/tmp/pi_key",
        ])
        class Client:
            def __init__(self, *a, **k):
                pass
            def health(self):
                return {"ok": True}
            def close(self):
                pass
        remote_payload = {"badge": "OK", "host": {"resources": {"platform": "pi"}}}
        attached = {"badge": "OK", "host": {"resources": {"platform": "pi"}, "fan": {"ok": True}}}
        with (
            patch.object(master_main, "RadioClient", Client),
            patch.object(master_main, "load_secret", return_value="secret"),
            patch.object(master_main.routing_common, "status", return_value={"statusCode": 200}),
            patch.object(master_main.routing_common, "valhalla_url", return_value="http://routing"),
            patch.object(master_main, "FanClient", lambda *a, **k: SimpleNamespace(status=lambda: {"ok": True}, config=lambda: {"mode": "curve"})),
            patch.object(master_main, "remote_watch_status", return_value=remote_payload) as remote_call,
            patch.object(master_main, "attach_fan_status", return_value=attached) as attach_call,
        ):
            payload = master_main.collect_once(args)
        self.assertEqual(payload["watch"], attached)
        watch_args = remote_call.call_args.args[0]
        self.assertEqual(watch_args.ssh_host, "pi@example")
        self.assertEqual(watch_args.ssh_key, "/tmp/pi_key")
        self.assertEqual(watch_args.root, "/watch/root")
        self.assertEqual(watch_args.remote_root, "/watch/root")
        self.assertEqual(watch_args.fan_url, "")
        attach_call.assert_called_once_with(remote_payload, "http://fan.test")


class MasterOnceTests(unittest.TestCase):
    def test_collect_once_aggregates_services(self):
        args = master_main.build_parser().parse_args([
            "--radio-url", "http://radio.test",
            "--routing-url", "http://routing.test",
            "--fan-url", "http://fan.test",
            "--watch-root", "/missing",
        ])
        class Client:
            def __init__(self, *a, **k):
                self.closed = False
            def health(self):
                return {"ok": True}
            def close(self):
                self.closed = True
        with (
            patch.object(master_main, "RadioClient", Client),
            patch.object(master_main, "load_secret", return_value="secret"),
            patch.object(master_main.routing_common, "status", return_value={"statusCode": 200}),
            patch.object(master_main.routing_common, "valhalla_url", return_value="http://routing"),
            patch.object(master_main, "FanClient", lambda *a, **k: SimpleNamespace(status=lambda: {"ok": True}, config=lambda: {"mode": "curve"})),
            patch.object(master_main, "collect_watch_status", return_value={"badge": "OK"}),
        ):
            payload = master_main.collect_once(args)
        self.assertEqual(payload["radio"]["health"], {"ok": True})
        self.assertEqual(payload["routing"]["status"], {"statusCode": 200})
        self.assertEqual(payload["fan"]["status"], {"ok": True})
        self.assertEqual(payload["watch"]["badge"], "OK")


if __name__ == "__main__":
    unittest.main()
