from textual.binding import Binding

from . import paths as _paths
from tui_common import MasterShellApp


class MasterApp(MasterShellApp):
    BINDINGS = MasterShellApp.BINDINGS + [
        Binding("ctrl+1", "tab_radio", "Radio", show=False),
        Binding("ctrl+2", "tab_routing", "Routing", show=False),
        Binding("ctrl+3", "tab_fan", "Fan", show=False),
        Binding("ctrl+4", "tab_watch", "Watch tiles", show=False),
        Binding("ctrl+left", "previous_tab", "Previous tab", show=False),
        Binding("ctrl+right", "next_tab", "Next tab", show=False),
    ]

    def __init__(self, panes):
        super().__init__(panes, title="roadassist-top")

    def action_tab_radio(self) -> None:
        self.switch_tab("radio")

    def action_tab_routing(self) -> None:
        self.switch_tab("routing")

    def action_tab_fan(self) -> None:
        self.switch_tab("fan")

    def action_tab_watch(self) -> None:
        self.switch_tab("watch")
