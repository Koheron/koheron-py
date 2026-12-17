"""Full-screen board browser and direct entry to live workspaces."""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import ConditionalContainer, DynamicContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ConditionalMargin, ScrollbarMargin
from prompt_toolkit.layout.processors import AfterInput, ConditionalProcessor
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import Box, Button, Frame, Label, TextArea

from . import repl
from .repl_connect_entries import Entry, build_entries
from .repl_live import run_live
from .repl_workspace import Workspace
from .serial_cli import DEFAULT_BAUDRATES, Controller, _discover, _PortAccessError


def serial_ports() -> list[tuple[str, str]]:
    from serial.tools.list_ports import comports

    return sorted((item.device, item.description or "Serial port") for item in comports() if item.device)


class ConnectionScreen:
    """Discovery and connection run off the UI thread, one operation at a time."""

    def __init__(self, workspace: Workspace, *, message: str = "", message_failed: bool = True,
                 selected_board: str | None = None, selected_port: str | None = None) -> None:
        self.workspace = workspace
        self.ports: list[tuple[str, str]] = []
        self.entries: list[Entry] = []
        self.selected = 0
        self.selected_board = selected_board
        self.selected_port = selected_port
        self.options_port: str | None = None
        self.port_states: dict[str, str] = {}
        self.port_errors: dict[str, str] = {}
        self.notice = message
        self.notice_failed = bool(message) and message_failed
        self.failed = self.notice_failed
        self.message = message or "Select a port to connect. Options holds port and baud settings."
        self.busy = False
        self.scanning = False
        self.cancel_scan = Event()
        self.pending: tuple[Callable[[], None], str] | None = None
        self.manual_visible = False
        self.stopping = Event()
        self.port = TextArea(height=1, multiline=False, prompt="Port  ", style="class:composer",
                             focus_on_click=True)
        self.baud = TextArea(height=1, multiline=False, text="auto", prompt="Baud  ", style="class:composer",
                             focus_on_click=True)
        self.port.control.input_processors.append(ConditionalProcessor(
            AfterInput([("class:hint", "/dev/ttyUSB0 or COM3")]), Condition(lambda: not self.port.text),
        ))
        self.control = FormattedTextControl(
            self.rows, focusable=True, show_cursor=False,
            get_cursor_position=lambda: Point(0, self.selected),
        )
        keys = KeyBindings()
        available = Condition(lambda: not self.busy or self.scanning)
        in_list = Condition(lambda: self.app.layout.current_control == self.control)

        @keys.add("up", filter=available & in_list)
        def up(event: Any) -> None:
            self.select(self.selected - 1)

        @keys.add("down", filter=available & in_list)
        def down(event: Any) -> None:
            self.select(self.selected + 1)

        @keys.add("enter", filter=available & in_list)
        def enter(event: Any) -> None:
            self.open_selected()

        in_field = Condition(lambda: self.app.layout.current_control in (self.port.control, self.baud.control))

        @keys.add("enter", filter=available & in_field)
        def enter_field(event: Any) -> None:
            self.open_port()

        @keys.add("up", filter=available & Condition(lambda: self.app.layout.current_control == self.baud.control))
        @keys.add("down", filter=available & Condition(lambda: self.app.layout.current_control == self.baud.control))
        def choose_baud(event: Any) -> None:
            rates = ["auto", "115200", "460800"]
            index = rates.index(self.baud.text) if self.baud.text in rates else 0
            direction = -1 if event.key_sequence[-1].key == Keys.Up else 1
            self.baud.text = rates[(index + direction) % len(rates)]

        @keys.add("pageup", filter=available & in_list)
        @keys.add("pagedown", filter=available & in_list)
        def page(event: Any) -> None:
            direction = -1 if event.key_sequence[-1].key == Keys.PageUp else 1
            step = table_height().preferred or 1
            self.select(self.selected + direction * step)

        @keys.add("home", filter=available & in_list)
        def first_board(event: Any) -> None:
            self.select(0)

        @keys.add("end", filter=available & in_list)
        def last_board(event: Any) -> None:
            self.select(len(self.entries) - 1)

        @keys.add("tab")
        def next_field(event: Any) -> None:
            move_focus(1)

        @keys.add("s-tab")
        def previous_field(event: Any) -> None:
            move_focus(-1)

        @keys.add("f4", filter=Condition(lambda: not self.busy))
        def refresh_ports(event: Any) -> None:
            self.load()

        @keys.add("f5", filter=available)
        def scan_ports(event: Any) -> None:
            self.scan(force=True)

        @keys.add("f6", filter=available)
        def manual_key(event: Any) -> None:
            self.show_manual()

        @keys.add("escape")
        def escape(event: Any) -> None:
            if self.manual_visible and not self.busy:
                self.manual_visible = False
                self.app.layout.focus(self.control)
                self.failed = False
                self.message = ""
            else:
                self.quit()

        @keys.add("c-c")
        @keys.add("c-d")
        def quit_screen(event: Any) -> None:
            self.quit()

        def width() -> int:
            return max(20, get_app().output.get_size().columns - 2)

        manual_wide = VSplit([self.port, self.baud], padding=2)
        manual_narrow = HSplit([self.port, self.baud], width=lambda: width() - 4)
        manual = DynamicContainer(lambda: manual_wide if width() >= 70 else manual_narrow)
        self.baud.window.width = 16
        self.connect_button = Button("Connect", handler=self.open_current, width=13)
        self.options_button = Button("Options…", handler=self.toggle_options, width=14)
        actions = [self.connect_button, self.options_button]
        refresh_button = Button("Refresh F4", handler=self.load, width=14)
        self.scan_button = Button("Scan F5", handler=lambda: self.scan(force=True), width=14)
        utilities = [refresh_button, self.scan_button]
        self.utility_controls = [button.control for button in utilities]
        options_visible = Condition(lambda: self.manual_visible or self.scanning)
        toolbar = VSplit([*actions, Window()], padding=1, height=1)

        def move_focus(direction: int) -> None:
            # The form can open between redraws; use current state for focus.
            controls = [self.control, *(button.control for button in actions)]
            if self.manual_visible:
                controls = [self.control, self.port.control, self.baud.control, *controls[1:]]
            if options_visible():
                controls.extend(button.control for button in utilities)
            current = self.app.layout.current_control
            index = controls.index(current) if current in controls else 0
            self.app.layout.focus(controls[(index + direction) % len(controls)])

        def table_height() -> Dimension:
            # Reserve space for the selected-port detail, controls and footer.
            # Long lists scroll instead of crowding these widgets on short terminals.
            reserved = 22 if self.manual_visible else 20 if self.scanning else 18
            rows = max(1, min(12, get_app().output.get_size().rows - reserved))
            return Dimension.exact(min(rows, max(2, len(self.entries))))

        body = HSplit([
            Label([("class:brand", "Koheron"), ("class:hint", "  /  Connect")]),
            Label(self.summary, style="class:hint"),
            Window(height=1),
            Window(FormattedTextControl(self.table_header), height=1),
            Window(height=1, char="─", style="class:connect-border"),
            Window(self.control, wrap_lines=False, style="class:connect-text", height=table_height,
                   right_margins=[ConditionalMargin(ScrollbarMargin(),
                                  filter=Condition(lambda: len(self.entries) > (table_height().preferred or 1)))]),
            Window(height=1),
            toolbar,
            ConditionalContainer(
                Window(FormattedTextControl(self.selection_detail), height=2, wrap_lines=True),
                filter=Condition(lambda: not self.manual_visible and bool(self.selection_detail())),
            ),
            ConditionalContainer(
                Frame(Box(HSplit([
                    ConditionalContainer(manual, filter=Condition(lambda: self.manual_visible)),
                    VSplit([*utilities, Window()], padding=1, height=1),
                ]), padding=1, padding_top=0, padding_bottom=0),
                      title="Options", style="class:connect-frame"),
                filter=options_visible,
            ),
            Window(FormattedTextControl(lambda: [
                ("class:live-error" if self.failed else "class:hint", self.message),
            ]), height=2, wrap_lines=True),
            Window(),
            Window(height=1, char="─", style="class:connect-border"),
            Label(self.footer, style="class:hint"),
        ], width=width)
        self.app: Application[bool | str] = Application(
            layout=Layout(Box(body, padding=1), focused_element=self.control), key_bindings=keys,
            full_screen=True, mouse_support=True, style=repl._prompt_style(),
            color_depth=repl._prompt_color_depth(), before_render=self.update_controls,
        )
        self.rebuild()

    def update_controls(self, app: Application[bool | str]) -> None:
        if self.manual_visible:
            resume = any(self.port.text.strip() in board.aliases for board in self.workspace.boards.values())
        else:
            resume = bool(self.entries and self.entries[self.selected].key)
        self.connect_button.text = "Resume" if resume else "Connect"

    def footer(self) -> str:
        if self.stopping.is_set():
            return "Closing after the current operation…"
        if self.busy and not self.scanning:
            return "Esc Quit after current operation"
        current = self.app.layout.current_control
        if current == self.control:
            action = "Resume" if self.entries and self.entries[self.selected].key else "Connect"
            if not self.entries:
                action = "Options"
            navigation = "↑↓ Select"
        elif current == self.baud.control:
            action, navigation = self.connect_button.text, "↑↓ Baud · Tab Move"
        elif current == self.options_button.control:
            action, navigation = "Close options" if self.manual_visible else "Options", "Tab Move"
        elif current == self.scan_button.control:
            action, navigation = "Stop scan" if self.scanning else "Scan", "Tab Move"
        elif current in self.utility_controls:
            action, navigation = "Refresh", "Tab Move"
        else:
            action, navigation = self.connect_button.text, "Tab Move"
        escape = "Back" if self.manual_visible and not self.busy else "Quit"
        return f"{navigation} · Enter {action} · Esc {escape}"

    def select(self, index: int) -> None:
        self.selected = max(0, min(max(0, len(self.entries) - 1), index))
        if self.manual_visible:
            self.prepare_options()

    def prepare_options(self) -> None:
        entry = self.entries[self.selected] if self.entries else None
        port = entry.port if entry else None
        if port != self.options_port:
            self.options_port = port
            self.port.text = port or ""
            self.baud.text = entry.baud if entry and entry.baud != "—" else "auto"

    def summary(self) -> str:
        ports, sessions = len(self.ports), len(self.workspace.boards)
        return (f"{ports} serial port{'s' if ports != 1 else ''} · "
                f"{sessions} open session{'s' if sessions != 1 else ''}")

    def open_current(self) -> None:
        if self.manual_visible:
            self.open_port()
        else:
            self.open_selected()

    def toggle_options(self) -> None:
        if self.busy and not self.scanning:
            return
        if self.manual_visible:
            self.manual_visible = False
            self.app.layout.focus(self.control)
            if not self.failed and not self.busy:
                self.message = ""
        else:
            self.show_manual()

    def show_manual(self) -> None:
        self.manual_visible = True
        self.prepare_options()
        self.app.layout.focus(self.port)
        self.message = "Auto baud: tries 115200, then 460800."

    def rebuild(self) -> None:
        previous = self.entries[self.selected] if self.entries else None
        entries = build_entries(self.workspace, self.ports, self.port_states)
        port_match = next((index for index, entry in enumerate(entries)
                           if self.selected_port and entry.port == self.selected_port), None)
        if port_match is not None:
            self.selected = port_match
            self.selected_port = None
        elif previous is not None:
            # A board may have several port aliases. Preserve the actual row first.
            for attribute in ("port", "key", "serial"):
                value = getattr(previous, attribute)
                match = next((index for index, entry in enumerate(entries)
                              if value and getattr(entry, attribute) == value), None)
                if match is not None:
                    self.selected = match
                    break
        elif self.selected_board:
            self.selected = next((index for index, entry in enumerate(entries)
                                  if entry.key == self.selected_board), 0)
        self.entries = entries
        self.selected = min(self.selected, max(0, len(entries) - 1))

    @staticmethod
    def fit(text: str, width: int) -> str:
        width = max(0, width)
        if get_cwidth(text) > width:
            while text and get_cwidth(text) > width - 1:
                text = text[:-1]
            text = text + "…" if width else ""
        return text + " " * max(0, width - get_cwidth(text))

    def columns(self) -> tuple[int, int, int, int]:
        width = max(1, self.app.output.get_size().columns - 3)  # Padding and scrollbar.
        port = min(max(12, max((get_cwidth(e.title) for e in self.entries), default=12)), 28)
        baud = 8 if width >= 65 and any(e.baud != "—" for e in self.entries) else 0
        status = 12 if any(e.status != "Not scanned" for e in self.entries) else 0
        port = min(port, max(8, width // 3))
        board = max(0, width - 3 - port - status - 4 - (baud + 2 if baud else 0))
        return port, board, baud, status

    def table_header(self) -> StyleAndTextTuples:
        port, board, baud, status = self.columns()
        text = "   " + self.fit("PORT", port) + "  " + self.fit("BOARD", board) + "  "
        if baud:
            text += self.fit("BAUD", baud) + "  "
        status_label = "STATUS" if any(e.status != "Not scanned" for e in self.entries) else ""
        return [("class:hint", text + self.fit(status_label, status))]

    def selection_detail(self) -> StyleAndTextTuples:
        if not self.entries:
            return [("class:hint", "Plug in a board, then refresh the list in Options.")]
        entry = self.entries[self.selected]
        if entry.port and not entry.serial and not entry.key:
            error = self.port_errors.get(entry.port)
            if error:
                return [("class:live-error", error)]
        port_width, board_width, baud_width, _ = self.columns()
        if (get_cwidth(entry.title) <= port_width and get_cwidth(entry.board) <= board_width
                and (entry.baud == "—" or baud_width)):
            return []
        description = next((d for p, d in self.ports if p == entry.port), "")
        detail = f"{entry.title} · {entry.board}"
        if entry.baud != "—":
            detail += f" · {entry.baud} baud"
        if description and description != entry.board:
            detail += f" · {description}"
        return [("class:hint", detail)]

    def rows(self) -> StyleAndTextTuples:
        if not self.entries:
            return [("class:hint", "   No serial ports found.")]
        result: StyleAndTextTuples = []
        port_width, board_width, baud_width, status_width = self.columns()
        for index, entry in enumerate(self.entries):
            selected = index == self.selected
            style = "class:field-selected" if selected else ("class:live-row-alt" if index % 2 else "")

            def click(event: MouseEvent, index: int = index) -> Any:
                if (event.event_type == MouseEventType.MOUSE_UP
                        and event.button == MouseButton.LEFT and (not self.busy or self.scanning)):
                    self.select(index)
                    self.app.layout.focus(self.control)
                    return None
                return NotImplemented

            result.append((style + " class:status-accent" if selected else style,
                           f" {'›' if selected else ' '} ", click))
            result.append((style, self.fit(entry.title, port_width) + "  " +
                           self.fit(entry.board, board_width) + "  ", click))
            if baud_width:
                result.append((style, self.fit(entry.baud, baud_width) + "  ", click))
            result.append((style, self.fit("" if entry.status == "Not scanned" else entry.status, status_width), click))
            if index < len(self.entries) - 1:
                result.append(("", "\n"))
        return result

    def refresh(
        self, *, probe: bool = False, force: bool = False,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.ports = [] if self.workspace.discovery.server_only else serial_ports()
        discovery = self.workspace.discovery
        paths = {port for port, _ in self.ports}
        discovery.scanned = [item for item in discovery.scanned if item.port in paths]
        self.port_states = {port: state for port, state in self.port_states.items() if port in paths}
        self.port_errors = {port: error for port, error in self.port_errors.items() if port in paths}
        if progress:
            progress("Looking for boards…")
        if not probe:
            return
        discovery.devices = repl._control_devices(
            discovery.server_host, discovery.server_port,
        )
        occupied = {alias for board in self.workspace.boards.values() for alias in board.aliases}
        known = {item.port for item in discovery.scanned}
        for port, _ in self.ports:
            if port not in occupied and (force or port not in known):
                self.port_errors.pop(port, None)
                self.port_states[port] = "Waiting"
        for port, _ in self.ports:
            if self.stopping.is_set() or self.cancel_scan.is_set():
                break
            if port in occupied or (port in known and not force):
                continue
            self.port_states[port] = "Checking"
            if progress:
                progress(f"Checking {port} · 115200 / 460800 baud…")
            self._identify_port(port)
            if progress:
                progress(f"Found {len(discovery.scanned)} board(s) · checking remaining ports…")

    def _identify_port(self, port: str) -> Controller | None:
        """Keep the row and its recovery advice current when retrying a scan result."""
        discovery = self.workspace.discovery
        self.port_errors.pop(port, None)
        try:
            found = _discover((port,), DEFAULT_BAUDRATES, 0.5)
            self.port_states[port] = "Ready" if found else "Unidentified"
        except _PortAccessError as exc:
            found = []
            self.port_states[port] = exc.status
            self.port_errors[port] = str(exc)
        discovery.scanned = [item for item in discovery.scanned if item.port != port] + found
        return found[0] if found else None

    def scan(self, *, force: bool = False) -> None:
        if self.scanning:
            self.cancel_scan.set()
            self.message = "Stopping discovery after the current port check…"
            return
        if self.busy:
            return
        self.scanning = True
        self.scan_button.text = "Stop F5"
        self.cancel_scan.clear()
        loop = asyncio.get_running_loop()

        def publish(message: str) -> None:
            if not self.scanning or self.stopping.is_set() or self.cancel_scan.is_set():
                return
            self.rebuild()
            self.message = message
            self.app.invalidate()

        def progress(message: str) -> None:
            loop.call_soon_threadsafe(publish, message)

        self.start(lambda: self.refresh(probe=True, force=force, progress=progress), "Looking for boards…")

    def connect(self, operation: Callable[[], None], message: str) -> None:
        if self.scanning:
            self.pending = (operation, message)
            self.cancel_scan.set()
            self.message = message + " Finishing the current port check…"
        else:
            self.start(operation, message, open_live=True)

    def start(self, operation: Callable[[], None], message: str, *, open_live: bool = False) -> None:
        if self.busy or self.stopping.is_set():
            return
        self.busy = True
        self.failed = False
        self.message = message

        async def work() -> None:
            try:
                await asyncio.to_thread(operation)
                self.rebuild()
                if not self.entries and self.app.layout.current_control == self.control:
                    self.show_manual()
                self.failed = self.notice_failed
                hint = "" if self.entries else "Enter a port and baud rate, then press Enter."
                if any(entry.port in self.port_errors and not entry.serial for entry in self.entries):
                    hint = "Select an unavailable port for details. Press Enter to retry."
                elif any(entry.status == "Unidentified" for entry in self.entries):
                    identified = any(entry.serial or entry.key for entry in self.entries)
                    hint = ("Some ports were not identified." if identified else "No boards identified.")
                    hint += "\nCheck baud in Options or close serial apps."
                if self.scanning and self.cancel_scan.is_set():
                    hint = "Discovery stopped · Scan to check remaining ports"
                self.message = self.notice or hint
                self.notice = ""
                self.notice_failed = False
                if open_live and not self.stopping.is_set():
                    self.app.exit(result=True)
            except Exception as exc:
                self.failed = True
                self.message = f"Unable to connect: {exc}" if open_live else f"Discovery failed: {exc}"
            finally:
                self.port_states = {port: "Not scanned" if state == "Waiting" else state
                                    for port, state in self.port_states.items()}
                self.rebuild()
                self.busy = False
                self.scanning = False
                self.scan_button.text = "Scan F5"
                if not self.manual_visible and self.app.layout.current_control in self.utility_controls:
                    self.app.layout.focus(self.control)
                if self.stopping.is_set():
                    self.app.exit(result=False)
                elif self.pending is not None:
                    pending_operation, pending_message = self.pending
                    self.pending = None
                    self.start(pending_operation, pending_message, open_live=True)
                self.app.invalidate()

        self.app.create_background_task(work())

    def open_selected(self) -> None:
        if self.busy and not self.scanning:
            return
        if not self.entries:
            self.show_manual()
            return
        entry = self.entries[self.selected]
        if entry.key:
            def resume() -> None:
                self.workspace.active = entry.key
            self.connect(resume, f"Opening {entry.title}…")
        elif entry.serial:
            self.connect(lambda: self.workspace.connect([f"SN{entry.serial}"]),
                         f"Connecting to {entry.title}…")
        elif entry.port:
            self.connect(lambda: self.connect_auto(entry.port or ""), f"Connecting to {entry.port}…")

    def connect_auto(self, port: str) -> None:
        for key, board in self.workspace.boards.items():
            if port in board.aliases:
                self.workspace.active = key
                return
        found = next((item for item in self.workspace.discovery.scanned if item.port == port), None)
        if found is None:
            found = self._identify_port(port)
            if found is None:
                if port in self.port_errors:
                    raise OSError(self.port_errors[port])
                rates = " or ".join(map(str, DEFAULT_BAUDRATES))
                raise ValueError(f"No valid reply from {port} at {rates} baud. "
                                 "Check the cable or set the baud rate in Options.")
        self.workspace.connect([f"SN{repl._serial(found.serial_number)}"])

    def open_port(self) -> None:
        if self.busy and not self.scanning:
            return
        port = self.port.text.strip()
        if not repl._is_direct_port(port):
            self.failed = True
            self.message = "Enter a serial port such as /dev/ttyUSB0 or COM3."
            self.app.layout.focus(self.port)
            return
        try:
            baud = None if self.baud.text.strip().lower() == "auto" else repl._baudrate(self.baud.text.strip())
        except ValueError as exc:
            self.failed = True
            self.message = str(exc)
            self.app.layout.focus(self.baud)
            return
        if baud is None:
            self.connect(lambda: self.connect_auto(port), f"Connecting to {port}…")
        else:
            self.connect(lambda: self.workspace.connect_port(port, baud), f"Connecting to {port}…")

    def quit(self) -> None:
        self.stopping.set()
        self.cancel_scan.set()
        if self.busy:
            self.message = "Closing · waiting for the current port operation…"
        else:
            self.app.exit(result=False)

    def load(self) -> None:
        """List OS ports and cached sessions without opening ports or querying Control."""
        self.start(self.refresh, "Listing serial ports…")

    def run(self) -> bool:
        return self.app.run(pre_run=self.load)


def run_connections(*, port: str | None = None, baud: int = 115200, model: str | None = None,
                    record: Path | None = None, server: str | None = None, serial: str | None = None) -> None:
    """Own every connection until the user exits the browser or workspace."""
    if serial is not None and server is None:
        raise ValueError("A board serial number requires a Control server")
    if port is not None and server is not None:
        raise ValueError("Choose a serial port or a Control server")
    if record is not None and port is None and serial is None:
        raise ValueError("A record path requires a port or a Control server with a serial number")
    workspace = Workspace()
    if server is not None:
        workspace.discovery.server_host = server
        workspace.discovery.server_only = True
    message = ""
    message_failed = True
    selected_board: str | None = None
    selected_port: str | None = None
    try:
        if port is not None:
            workspace.connect_port(port, baud, model)
        elif serial is not None:
            workspace.connect_server(serial, model)
        elif server is not None:
            workspace.discovery.devices = repl._control_devices(server, workspace.discovery.server_port)
            message = f"Control {server} · choose a board or Scan to refresh."
            message_failed = False
        if record is not None and workspace.active is not None:
            board = workspace.boards[workspace.active]
            board.status.start_recording(record, serial=board.serial, target=board.target)
        while True:
            if workspace.active is None:
                screen = ConnectionScreen(workspace, message=message, message_failed=message_failed,
                                          selected_board=selected_board, selected_port=selected_port)
                action = screen.run()
                if not action:
                    break
                message = ""
                message_failed = True
                selected_port = None
            key = workspace.active
            if key is None:
                continue
            selected_board = key
            board = workspace.boards[key]
            try:
                line = run_live(board.status.controller, state=board.status, serial=board.serial,
                                boards=workspace.labels(), active_board=key,
                                target=board.target,
                                style=repl._prompt_style(), color_depth=repl._prompt_color_depth())
                if line is None or shlex.split(line) == ["/connect"]:
                    workspace.active = None
                elif workspace.dispatch(line):
                    break
            except (KeyboardInterrupt, EOFError):
                workspace.active = None
            except Exception as exc:
                board.status.record_event("error", source="live", message=str(exc))
                workspace.active = None
                message = str(exc)
                message_failed = True
    finally:
        workspace.close()
