from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class DialogScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    def __init__(
        self,
        *,
        screen_class: str = "dialog",
        hint: str = "Esc / q close    arrows / page keys scroll",
    ):
        super().__init__()
        self.screen_class = screen_class
        self.hint = hint

    def render_header(self):
        return Text("")

    def compose_body(self) -> ComposeResult:
        yield Static("", classes="dialog-content")

    def compose(self) -> ComposeResult:
        with Vertical(classes=self.screen_class, id="dialog"):
            yield Static(self.render_header(), id="dialog-header", classes="dialog-header")
            with VerticalScroll(id="dialog-body", classes="dialog-body"):
                yield from self.compose_body()
            yield Static(self.hint, id="dialog-hint", classes="dialog-hint")

    def on_mount(self) -> None:
        self.add_class("dialog-screen")
        self.query_one("#dialog-body", VerticalScroll).focus()

    def action_close(self) -> None:
        self.dismiss(None)


class HelpScreen(DialogScreen):
    def __init__(self, title: str, body: str):
        super().__init__()
        self.title_text = title
        self.body = body

    def render_header(self):
        return Text.assemble(
            (" HELP ", "bold reverse"),
            ("  ", ""),
            (self.title_text, "bold"),
        )

    def compose_body(self) -> ComposeResult:
        yield Static(self.body, classes="dialog-content")


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("y", "confirm", "Yes"),
        Binding("n", "cancel", "No"),
        Binding("q", "cancel", "No", show=False),
        Binding("escape", "cancel", "No"),
    ]

    def __init__(self, message: str):
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="confirm-dialog", id="dialog"):
            yield Static(self.message)
            with Horizontal(classes="confirm-buttons", id="buttons"):
                yield Button("Yes (y)", variant="warning", id="yes")
                yield Button("No (n)", variant="default", id="no")

    def on_mount(self) -> None:
        self.add_class("confirm-screen")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)
