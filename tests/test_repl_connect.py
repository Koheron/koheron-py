import asyncio
import errno
import io
import json
import struct
import threading

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size
from prompt_toolkit.output.vt100 import Vt100_Output
from serial_support import QuerySerial

import koheron.repl as repl
import koheron.repl_connect as browser
from koheron.controller import DeviceIdentityError, FirmwareIdentificationError, KoheronController
from koheron.controller.status import crc16_ccitt
from koheron.repl_workspace import Discovery, Workspace
from koheron.serial_cli import Controller

pytestmark = pytest.mark.extended


@pytest.fixture
def board(monkeypatch):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    wire = QuerySerial({"IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
                          "help": "lason rw u", "errlist": "ERROR"})
    ctl = KoheronController(transport=wire.transport)
    calls = []

    def connect(*args, **kwargs):
        calls.append((args, kwargs))
        return ctl

    monkeypatch.setattr(repl, "_checked_controller", connect)
    monkeypatch.setattr(browser, "_discover", lambda ports, *args: [
        Controller(ports[0], "CTL200", "00123", "V1.0", 460800),
    ])
    yield ctl, wire, calls
    ctl.close()


@pytest.mark.quick
def test_direct_live_honors_baud_skips_discovery_and_closes(board, monkeypatch):
    ctl, wire, calls = board
    monkeypatch.setattr(browser, "serial_ports", lambda: pytest.fail("Direct live must not scan"))
    monkeypatch.setattr(browser, "run_live", lambda controller, **kwargs: "/exit")
    browser.run_connections(port="/dev/ttyUSB0", baud=460800)
    assert calls == [(("/dev/ttyUSB0",), {"baudrate": 460800, "model": None})]
    assert wire.closed


@pytest.mark.quick
def test_remote_live_opens_real_controller_without_local_probe_and_records(monkeypatch, tmp_path):
    body = struct.pack("<QIBff", 15, 0, 0, 25.0, 0.0)
    payload = body + struct.pack("<H", crc16_ccitt(body))
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "err r x\nlason rw u\ntact r f\nilaser rw f", "errlist": "ERROR",
        "fmtlist": "err I\nlason B\ntact f\nilaser f\ncrc16 H", "stmsk": "f",
        "%": bytes([len(payload)]) + payload,
    })
    calls = []

    def transport(serial, **kwargs):
        calls.append((serial, kwargs))
        return wire.transport

    monkeypatch.setattr("koheron.repl_workspace.ControlServerTransport", transport)
    monkeypatch.setattr(browser, "serial_ports", lambda: pytest.fail("Remote Live must not list local ports"))
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Remote Live must not scan"))
    monkeypatch.setattr(browser, "ConnectionScreen", lambda *args, **kwargs: pytest.fail("Live must open directly"))
    monkeypatch.setattr(repl, "_control_devices", lambda *args: pytest.fail("Known serial must skip picker discovery"))

    def live(controller, *, state, **kwargs):
        assert isinstance(controller, KoheronController)
        assert controller.actual_serial == "00123" and state.recorder is not None
        values, latency = state.read()
        assert values["lason"] == 0 and values["ilaser"] == 0 and values["tact"] == 25
        state.accept(values, latency)
        return "/exit"

    monkeypatch.setattr(browser, "run_live", live)
    record = tmp_path / "remote.jsonl"
    browser.run_connections(server="control:3100", serial="SN00123", model="CTL200", record=record)
    assert calls == [("00123", {"host": "control:3100", "port": 3000})]
    events = [json.loads(line) for line in record.read_text().splitlines()]
    assert events[0]["identity"]["serial"] == "00123" and events[-1]["event"] == "session_end"
    assert wire.closed and wire.sent_lines == ["IDN?", "version", "help", "errlist", "fmtlist", "stmsk", "%"]


@pytest.mark.quick
@pytest.mark.parametrize("serial,model,error,detail", [
    ("999", "CTL200", DeviceIdentityError, "serial"),
    ("00123", "TEC200", FirmwareIdentificationError, "model"),
])
def test_remote_live_closes_mismatched_device_before_view(monkeypatch, serial, model, error, detail):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
                          "help": "lason rw u", "errlist": "ERROR"})
    monkeypatch.setattr("koheron.repl_workspace.ControlServerTransport", lambda *args, **kwargs: wire.transport)
    monkeypatch.setattr(browser, "run_live", lambda *args, **kwargs: pytest.fail("Wrong identity must not open Live"))
    with pytest.raises(error, match=detail):
        browser.run_connections(server="control:3100", serial=serial, model=model)
    assert wire.closed and "%" not in wire.sent_lines


@pytest.mark.quick
def test_remote_picker_prefetches_server_boards_without_local_ports(monkeypatch):
    device = {"serial": "00123", "boardName": "CTL200", "com": {"path": "/dev/ttyUSB0"}}
    calls = []
    monkeypatch.setattr(repl, "_control_devices", lambda host, port: calls.append((host, port)) or [device])
    monkeypatch.setattr(browser, "serial_ports", lambda: pytest.fail("Remote picker must not list local ports"))

    class Screen:
        def __init__(self, workspace, **kwargs):
            assert workspace.discovery.server_only
            assert workspace.discovery.devices == [device]
            entries = browser.build_entries(workspace, [], {})
            assert len(entries) == 1 and entries[0].serial == "00123" and entries[0].port is None

        def run(self):
            return False

    monkeypatch.setattr(browser, "ConnectionScreen", Screen)
    browser.run_connections(server="control:3100")
    assert calls == [("control:3100", 3000)]


@pytest.mark.quick
def test_remote_refresh_does_not_probe_local_ports(monkeypatch):
    device = {"serial": "00123", "boardName": "CTL200", "com": {"path": "/dev/ttyUSB0"}}
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [device])
    monkeypatch.setattr(browser, "serial_ports", lambda: pytest.fail("Remote refresh must not list local ports"))
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Remote refresh must not probe local ports"))
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        manager = Workspace(discovery=Discovery(server_host="control:3100", server_only=True))
        screen = browser.ConnectionScreen(manager)
        screen.refresh(probe=True)
        assert screen.ports == [] and manager.discovery.devices == [device]


def test_direct_live_record_starts_before_view_and_closes_with_connection(board, monkeypatch, tmp_path):
    _, wire, _ = board
    path = tmp_path / "direct.jsonl"

    def live(controller, *, state, **kwargs):
        assert state.recorder is not None
        state.accept({"lason": 1}, 0.002)
        return "/exit"

    monkeypatch.setattr(browser, "run_live", live)
    browser.run_connections(port="/dev/ttyUSB0", record=path)
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["event"] for event in events] == ["session_start", "status", "session_end"]
    assert events[0]["target"] == "/dev/ttyUSB0" and events[0]["identity"]["firmware_version"] == "V1.0"
    assert events[1]["values"] == {"lason": 1}
    assert wire.closed


def test_direct_live_refuses_existing_record_and_closes_connection(board, tmp_path):
    _, wire, _ = board
    path = tmp_path / "existing.jsonl"
    path.write_text("prior record\n")
    with pytest.raises(ValueError, match="already exists"):
        browser.run_connections(port="/dev/ttyUSB0", record=path)
    assert path.read_text() == "prior record\n" and wire.closed


def test_live_escape_connect_and_switch_keep_session_state(board, monkeypatch):
    ctl, wire, calls = board
    visits = []
    screens = []

    def live(controller, *, state, **kwargs):
        visits.append(state)
        if len(visits) == 1:
            state.draft = "lason "
            return None
        if len(visits) == 2:
            assert state.draft == "lason "
            return "/connect"
        return "/exit"

    class Screen:
        def __init__(self, workspace, **kwargs):
            assert kwargs["selected_board"] == "1"
            self.workspace = workspace

        def run(self):
            screens.append(self.workspace)
            assert not wire.closed
            self.workspace.active = "1"
            return True

    monkeypatch.setattr(browser, "ConnectionScreen", Screen)
    monkeypatch.setattr(browser, "run_live", live)
    browser.run_connections(port="/dev/ttyUSB0")
    assert len(screens) == 2 and len(calls) == 1
    assert visits[0] is visits[1] is visits[2] and wire.closed


def test_failed_live_returns_to_browser_and_closes(board, monkeypatch, tmp_path):
    ctl, wire, calls = board
    path = tmp_path / "render-error.jsonl"

    def fail(*args, **kwargs):
        raise RuntimeError("render failed")

    class Screen:
        def __init__(self, workspace, *, message, message_failed, selected_board, selected_port):
            assert message == "render failed" and message_failed and selected_board == "1"
            assert selected_port is None

        def run(self):
            return False

    monkeypatch.setattr(browser, "run_live", fail)
    monkeypatch.setattr(browser, "ConnectionScreen", Screen)
    browser.run_connections(port="/dev/ttyUSB0", record=path)
    assert wire.closed
    assert any(event["event"] == "error" and event["source"] == "live" and event["message"] == "render failed"
               for event in (json.loads(line) for line in path.read_text().splitlines()))


@pytest.mark.quick
def test_discovery_skips_open_ports_and_never_scans_empty_selection(board, monkeypatch):
    ctl, wire, calls = board
    workspace = Workspace()
    workspace.connect_port("/dev/ttyUSB0")
    monkeypatch.setattr(browser, "serial_ports", lambda: [("/dev/ttyUSB0", "Open"), ("/dev/ttyUSB1", "New")])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])
    scans = []

    def discover(ports, rates, timeout):
        scans.append((ports, rates))
        return [Controller(ports[0], "CTL300", "456", "V1", 460800)]

    monkeypatch.setattr(browser, "_discover", discover)
    screen = browser.ConnectionScreen(workspace)
    screen.refresh(probe=True)
    screen.rebuild()
    assert scans == [(("/dev/ttyUSB1",), (115200, 460800))]
    assert len(screen.entries) == 2
    assert screen.entries[0].key == "1" and screen.entries[1].serial == "456"
    monkeypatch.setattr(browser, "serial_ports", lambda: [])
    screen.refresh(probe=True)
    assert len(scans) == 1
    workspace.close()


async def wait_until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 4)


@pytest.mark.parametrize("size", [Size(rows=30, columns=110), Size(rows=24, columns=48)])
def test_keyboard_select_port_edit_baud_and_open_live(board, monkeypatch, size):
    ctl, wire, calls = board
    monkeypatch.setattr(browser, "serial_ports", lambda: [("/dev/ttyUSB0", "USB serial")])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])

    class Output(DummyOutput):
        def get_size(self):
            return size

    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=lambda: screen.start(screen.refresh, "Loading")))
            await wait_until(lambda: screen.entries and not screen.busy)
            pipe.send_text("\x1b[17~\t")  # Open settings and Tab before the next redraw.
            await wait_until(lambda: screen.app.layout.current_control == screen.baud.control)
            pipe.send_text("\x01460800\x0b\r")  # Home, new baud, kill old suffix, Enter.
            assert await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    assert calls == [(("/dev/ttyUSB0",), {"baudrate": 460800, "model": None})]
    assert workspace.active == "1"
    workspace.close()
    assert wire.closed


def test_quit_during_connect_waits_then_closes_new_connection(board):
    ctl, wire, calls = board
    started = threading.Event()
    release = threading.Event()
    workspace = Workspace()

    def connect():
        started.set()
        assert release.wait(4)
        workspace.connect_port("/dev/ttyUSB0")

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(
                pre_run=lambda: screen.start(connect, "Connecting", open_live=True)))
            try:
                await wait_until(started.is_set)
                pipe.send_text("\x03")
                await wait_until(screen.stopping.is_set)
                assert not running.done()
                release.set()
                assert not await asyncio.wait_for(running, 4)
            finally:
                release.set()

        asyncio.run(exercise())
    workspace.close()
    assert wire.closed


def test_invalid_manual_connection_does_not_open_port(board):
    _, _, calls = board
    screen = browser.ConnectionScreen(Workspace())
    screen.port.text = "/dev/ttyUSB0"
    screen.baud.text = "0"
    screen.open_port()
    assert "positive integer" in screen.message and not calls


def test_failed_connection_stays_in_browser_then_retry_succeeds(board):
    _, wire, calls = board
    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(workspace)

        def fail():
            raise OSError("port is busy")

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(
                pre_run=lambda: screen.start(fail, "Connecting", open_live=True)))
            await wait_until(lambda: "port is busy" in screen.message)
            assert not running.done() and workspace.active is None
            screen.port.text = "/dev/ttyUSB0"
            screen.manual_visible = True
            screen.app.layout.focus(screen.baud)
            pipe.send_text("\x1b[B\x1b[B\r")  # Choose 460800, connect.
            assert await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    assert calls[0][1]["baudrate"] == 460800
    workspace.close()
    assert wire.closed


def test_refresh_preserves_selected_board_and_deduplicates_control(board, monkeypatch):
    ctl, wire, calls = board
    workspace = Workspace()
    workspace.discovery.scanned = [Controller("/dev/ttyUSB1", "CTL200", "00123", "V1", 460800)]
    workspace.discovery.devices = [{"serial": "00123", "model": "CTL200", "com": {"path": "/dev/ttyUSB1"}}]
    screen = browser.ConnectionScreen(workspace)
    assert len(screen.entries) == 1
    workspace.discovery.scanned.insert(0, Controller("/dev/ttyUSB0", "CTL200", "00456", "V1", 115200))
    screen.rebuild()
    assert len(screen.entries) == 2 and screen.selected == 1
    assert screen.entries[screen.selected].serial == "00123"


def test_mouse_selects_port_and_right_click_does_not_connect(board, monkeypatch):
    _, wire, calls = board
    monkeypatch.setattr(browser, "serial_ports", lambda: [("/dev/ttyUSB0", "USB serial")])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=30, columns=110)

    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=lambda: screen.start(screen.refresh, "Loading")))
            await wait_until(lambda: screen.entries and not screen.busy)
            await asyncio.sleep(0.05)  # Let the rendered hit regions catch up with discovery.
            pipe.send_text("\x1b[<2;5;6M\x1b[<2;5;6m")
            await asyncio.sleep(0.05)
            assert screen.port.text == "" and not calls
            pipe.send_text("\x1b[<0;5;6M\x1b[<0;5;6m")
            await asyncio.sleep(0.05)
            assert screen.app.layout.current_control == screen.control and not calls
            pipe.send_text("\r")
            assert await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    assert calls[0][1]["baudrate"] == 460800
    workspace.close()
    assert wire.closed


@pytest.mark.parametrize("action", ["enter", "button"])
def test_explicit_scan_discovers_baud_then_enter_opens_selected_board(board, monkeypatch, action):
    _, wire, calls = board
    monkeypatch.setattr(browser, "serial_ports", lambda: [("/dev/ttyUSB0", "USB serial")])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])
    probes = []

    def discover(ports, rates, timeout):
        probes.append((ports, rates))
        return [Controller(ports[0], "CTL200", "00123", "V1.0", 460800)]

    monkeypatch.setattr(browser, "_discover", discover)
    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
            await wait_until(lambda: screen.entries and not screen.busy)
            assert not probes and not calls and screen.entries[0].status == "Not scanned"
            pipe.send_text("\x1b[15~")  # F5 explicitly starts discovery.
            await wait_until(lambda: bool(probes) and not screen.busy)
            assert screen.entries[0].serial == "00123" and screen.entries[0].baud == "460800"
            assert not screen.manual_visible
            if action == "enter":
                pipe.send_text("\r")
            else:
                await asyncio.sleep(0.05)
                rendered = screen.app.renderer._last_screen
                for y, cells in rendered.data_buffer.items():
                    line = "".join(cells[x].char for x in range(screen.app.output.get_size().columns))
                    if "Connect" in line and "Options…" in line:
                        x = line.index("Connect") + 1
                        pipe.send_text(f"\x1b[<0;{x};{y + 1}M\x1b[<0;{x};{y + 1}m")
                        break
                else:
                    pytest.fail("No visible Connect button")
            assert await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    assert probes == [(("/dev/ttyUSB0",), (115200, 460800))]
    assert calls == [(("/dev/ttyUSB0",), {"baudrate": 460800, "model": "CTL200", "expected_serial": "00123"})]
    workspace.close()
    assert wire.closed


def test_open_during_scan_stops_remaining_ports_and_never_overlaps_probe(board, monkeypatch):
    _, wire, calls = board
    entered = threading.Event()
    release = threading.Event()
    probes = []
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(3)])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])

    def discover(ports, rates, timeout):
        probes.append(ports[0])
        if ports[0].endswith("1"):
            entered.set()
            assert release.wait(4)
            return []
        return [Controller(ports[0], "CTL200", "00123", "V1.0", 460800)]

    monkeypatch.setattr(browser, "_discover", discover)
    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.scan))
            try:
                await wait_until(lambda: entered.is_set() and screen.entries[0].serial == "00123")
                pipe.send_text("\r")
                await wait_until(screen.cancel_scan.is_set)
                assert not calls and not running.done()
                release.set()
                assert await asyncio.wait_for(running, 4)
            finally:
                release.set()

        asyncio.run(exercise())
    assert probes == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert len(calls) == 1 and calls[0][1]["baudrate"] == 460800
    workspace.close()
    assert wire.closed


def test_identification_preserves_selected_port_when_rows_reorder():
    workspace = Workspace()
    screen = browser.ConnectionScreen(workspace)
    screen.ports = [("/dev/ttyUSB0", "Unknown"), ("/dev/ttyUSB1", "USB serial")]
    screen.rebuild()
    screen.selected = 1
    workspace.discovery.scanned = [Controller("/dev/ttyUSB1", "CTL200", "00123", "V1.0", 460800)]
    screen.rebuild()
    assert screen.entries[screen.selected].port == "/dev/ttyUSB1"


def test_connect_screen_uses_real_discovery_and_controller_initialization(monkeypatch):
    import serial

    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    monkeypatch.setattr(browser, "serial_ports", lambda: [("/dev/ttyUSB0", "USB serial")])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])
    opened = []

    class Serial:
        def __init__(self, **options):
            self.options = options
            self.data = bytearray()
            self.closed = False
            self.writes = []
            opened.append(self)

        def write(self, payload):
            command = payload.decode().strip()
            self.writes.append(command)
            replies = {"IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
                       "help": "lason rw u", "errlist": "ERROR", "lason": "0"}
            reply = replies.get(command, "") if self.options["baudrate"] == 460800 else ""
            self.data.extend(payload + reply.encode() + b"\r\n>>")

        def read(self, size):
            data = bytes(self.data[:size])
            del self.data[:size]
            return data

        def flush(self):
            pass

        def reset_input_buffer(self):
            self.data.clear()

        def reset_output_buffer(self):
            pass

        def close(self):
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(serial, "Serial", Serial)
    workspace = Workspace()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(workspace)

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.scan))
            await wait_until(lambda: screen.entries and not screen.busy)
            assert screen.entries[0].serial == "00123"
            pipe.send_text("\r")
            assert await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    try:
        assert [port.options["baudrate"] for port in opened] == [115200, 460800, 460800]
        assert all(port.closed for port in opened[:2]) and not opened[2].closed
        ctl = workspace.boards["1"].status.controller
        assert ctl.actual_serial == "00123" and ctl.get_int("lason") == 0
        assert "help" in opened[2].writes and "lason" in opened[2].writes
    finally:
        workspace.close()
    assert all(port.closed for port in opened)


def test_manual_settings_fit_short_terminal_and_escape_returns_to_list(board):
    _, _, calls = board

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=20, columns=48)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
        screen = browser.ConnectionScreen(Workspace())

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.show_manual))
            await wait_until(lambda: screen.app.renderer._last_screen is not None)
            rendered = screen.app.renderer._last_screen
            text = "\n".join("".join(cells[x].char for x in range(48))
                             for cells in rendered.data_buffer.values())
            assert "Window too small" not in text and "Baud  auto" in text
            pipe.send_text("\x1b")
            await wait_until(lambda: not screen.manual_visible)
            assert not running.done() and screen.app.layout.current_control == screen.control
            pipe.send_text("\x1b")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())
    assert not calls


def rendered_lines(screen):
    rendered = screen.app.renderer._last_screen
    columns = screen.app.output.get_size().columns
    return ["".join(cells[x].char for x in range(columns)) for cells in rendered.data_buffer.values()]


@pytest.mark.parametrize("columns", [48, 80, 110])
def test_port_table_keeps_identity_and_status_visible(columns):
    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=20, columns=columns)

    workspace = Workspace()
    workspace.discovery.scanned = [Controller("/dev/ttyUSB0", "CTL200", "00123", "V1", 460800)]
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
        screen = browser.ConnectionScreen(workspace)
        screen.ports = [("/dev/ttyUSB0", "USB serial"), ("/dev/ttyUSB1", "USB serial")]
        screen.port_states["/dev/ttyUSB1"] = "Unidentified"
        screen.rebuild()

        async def exercise():
            running = asyncio.create_task(screen.app.run_async())
            await wait_until(lambda: screen.app.renderer._last_screen is not None)
            lines = rendered_lines(screen)
            ready = next(line for line in lines if "Ready" in line)
            unknown = next(line for line in lines if "Unidentified" in line)
            assert "/dev/ttyUSB0" in ready and "CTL200 SN00123" in ready
            assert "/dev/ttyUSB1" in unknown and ready.index("Ready") == unknown.index("Unidentified")
            if columns >= 80:
                assert "460800" in ready
            else:
                assert "460800 baud" in "\n".join(lines)
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_scan_can_be_stopped_and_unidentified_ports_remain_visible(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    probes = []
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(3)])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])

    def discover(ports, rates, timeout):
        probes.append(ports[0])
        if len(probes) == 2:
            entered.set()
            assert release.wait(4)
        return []

    monkeypatch.setattr(browser, "_discover", discover)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(Workspace())

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.scan))
            try:
                await wait_until(lambda: entered.is_set() and len(screen.entries) == 3)
                await wait_until(lambda: screen.app.renderer._last_screen is not None
                                 and all(label in "\n".join(rendered_lines(screen))
                                         for label in ("Checking", "Unidentified", "Waiting", "Stop F5")))
                text = "\n".join(rendered_lines(screen))
                assert "Unidentified" in text and "Waiting" in text and "Stop F5" in text
                screen.app.layout.focus(screen.scan_button)
                pipe.send_text("\x1b[15~")
                await wait_until(screen.cancel_scan.is_set)
                release.set()
                await wait_until(lambda: not screen.busy)
                assert len(screen.entries) == 3 and len(probes) == 2
                assert "Discovery stopped" in screen.message and not running.done()
                assert screen.app.layout.current_control == screen.control
                pipe.send_text("\x03")
                assert not await asyncio.wait_for(running, 4)
            finally:
                release.set()

        asyncio.run(exercise())


def test_long_port_list_scrolls_and_resizes_without_losing_selection():
    class Output(DummyOutput):
        size = Size(rows=30, columns=110)

        def get_size(self):
            return self.size

    output = Output()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        screen = browser.ConnectionScreen(Workspace())
        screen.ports = [(f"/dev/ttyUSB{i:02}", "USB serial") for i in range(30)]
        screen.rebuild()

        async def exercise():
            running = asyncio.create_task(screen.app.run_async())
            await wait_until(lambda: screen.app.renderer._last_screen is not None)
            pipe.send_text("\x1b[F")  # End: scroll to the last port.
            await wait_until(lambda: screen.selected == 29 and "/dev/ttyUSB29" in "\n".join(rendered_lines(screen)))
            output.size = Size(rows=20, columns=48)
            screen.app._on_resize()
            pipe.send_text("\x1b[17~\t")  # Manual form and focus survive resize.
            await wait_until(lambda: screen.app.layout.current_control == screen.baud.control)
            await asyncio.sleep(0.05)
            text = "\n".join(rendered_lines(screen))
            assert "Window too small" not in text and "Baud  auto" in text
            assert screen.port.text == "/dev/ttyUSB29" and screen.selected == 29
            pipe.send_text("\x1b")
            await wait_until(lambda: not screen.manual_visible)
            pipe.send_text("\x1b[5~")  # Page Up.
            await wait_until(lambda: screen.selected < 29)
            pipe.send_text("\x1b[H")
            await wait_until(lambda: screen.selected == 0)
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_each_port_stays_visible_when_discovery_reports_shared_identity(board):
    workspace = Workspace()
    workspace.discovery.scanned = [Controller(f"/dev/ttyUSB{i}", "CTL200", "00123", "V1", 460800)
                                   for i in range(2)]
    screen = browser.ConnectionScreen(workspace)
    screen.ports = [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)]
    screen.rebuild()
    assert [entry.port for entry in screen.entries] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    workspace.connect_port("/dev/ttyUSB0", 460800)
    screen.rebuild()
    try:
        assert [entry.port for entry in screen.entries] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
        assert all(entry.key == "1" and entry.status == "Connected" for entry in screen.entries)
    finally:
        workspace.close()


@pytest.mark.parametrize("connected", [False, True])
def test_opening_and_returning_to_browser_never_starts_discovery(board, monkeypatch, connected):
    _, wire, calls = board
    workspace = Workspace()
    if connected:
        workspace.connect_port("/dev/ttyUSB0", 460800)
        workspace.active = None
    expected_calls = list(calls)
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)])
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Opening the browser must not probe ports"))
    monkeypatch.setattr(repl, "_control_devices", lambda *args: pytest.fail("Control discovery must be explicit"))
    try:
        for _ in range(2):
            with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
                screen = browser.ConnectionScreen(workspace)

                async def exercise():
                    running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
                    await wait_until(lambda: len(screen.entries) == 2 and not screen.busy)
                    assert screen.entries[1].status == "Not scanned"
                    assert screen.entries[0].status == ("Connected" if connected else "Not scanned")
                    await asyncio.sleep(0.05)
                    assert calls == expected_calls and not wire.closed
                    pipe.send_text("\x03")
                    assert not await asyncio.wait_for(running, 4)

                asyncio.run(exercise())
    finally:
        workspace.close()


@pytest.mark.parametrize("columns,action", [(48, "keyboard"), (80, "mouse")])
def test_passive_refresh_updates_ports_preserving_selection_sessions_and_form(board, monkeypatch, columns, action):
    _, wire, calls = board
    workspace = Workspace()
    workspace.connect_port("/dev/ttyUSB0", 460800)
    workspace.active = None
    workspace.discovery.scanned = [Controller("/dev/ttyUSB1", "CTL200", "00456", "V1", 115200)]
    ports = [("/dev/ttyUSB0", "Open board"), ("/dev/ttyUSB1", "Second board")]
    monkeypatch.setattr(browser, "serial_ports", lambda: list(ports))
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Refresh must not probe ports"))
    monkeypatch.setattr(repl, "_control_devices", lambda *args: pytest.fail("Refresh must not query Control"))

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=20, columns=columns)

    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
            screen = browser.ConnectionScreen(workspace)

            async def exercise():
                running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
                await wait_until(lambda: screen.app.renderer._last_screen is not None
                                 and len(screen.entries) == 2 and not screen.busy)
                pipe.send_text("\x1b[B")
                await wait_until(lambda: screen.selected == 1)
                ports.append(("/dev/ttyUSB2", "New board"))
                if action == "keyboard":
                    pipe.send_text("\x1bOS")  # F4: only refresh the OS port list.
                else:
                    pipe.send_text("\x1b[17~")
                    await wait_until(lambda: screen.manual_visible and screen.app.renderer._last_screen is not None
                                     and "Refresh F4" in "\n".join(rendered_lines(screen)))
                    rendered = screen.app.renderer._last_screen
                    for y, cells in rendered.data_buffer.items():
                        line = "".join(cells[x].char for x in range(columns))
                        if "Refresh F4" in line:
                            x = line.index("Refresh F4") + 1
                            pipe.send_text(f"\x1b[<0;{x};{y + 1}M\x1b[<0;{x};{y + 1}m")
                            break
                    else:
                        pytest.fail("No visible Refresh button")
                await wait_until(lambda: len(screen.entries) == 3 and not screen.busy)
                assert screen.entries[screen.selected].port == "/dev/ttyUSB1"
                assert screen.entries[1].serial == "00456" and screen.entries[2].status == "Not scanned"
                assert screen.entries[0].key == "1" and len(calls) == 1 and not wire.closed
                screen.show_manual()
                screen.baud.text = "230400"
                screen.app.layout.focus(screen.baud)
                ports.remove(ports[1])
                pipe.send_text("\x1bOS")
                await wait_until(lambda: len(screen.entries) == 2 and not screen.busy)
                assert screen.port.text == "/dev/ttyUSB1" and screen.baud.text == "230400"
                assert screen.app.layout.current_control == screen.baud.control
                assert not workspace.discovery.scanned
                pipe.send_text("\x03")
                assert not await asyncio.wait_for(running, 4)

            asyncio.run(exercise())
    finally:
        workspace.close()


@pytest.mark.parametrize("columns", [48, 80])
def test_simple_connect_screen_hides_utilities_and_connects_with_options(board, monkeypatch, columns):
    _, _, calls = board
    workspace = Workspace()
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)])
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Explicit baud must not probe"))
    monkeypatch.setattr(repl, "_control_devices", lambda *args: pytest.fail("Control lookup must be explicit"))

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=20, columns=columns)

    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
            screen = browser.ConnectionScreen(workspace)

            def click_button(label):
                rendered = screen.app.renderer._last_screen
                for y, cells in rendered.data_buffer.items():
                    line = "".join(cells[x].char for x in range(columns))
                    if label in line and "<" in line:
                        x = line.index(label) + 1
                        pipe.send_text(f"\x1b[<0;{x};{y + 1}M\x1b[<0;{x};{y + 1}m")
                        return
                pytest.fail(f"No visible {label} button")

            async def exercise():
                running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
                await wait_until(lambda: len(screen.entries) == 2 and not screen.busy
                                 and screen.app.renderer._last_screen is not None)
                text = "\n".join(rendered_lines(screen))
                assert "Connect" in text and "Options…" in text
                assert "Refresh F4" not in text and "Scan F5" not in text
                assert "Not scanned" not in text and "BAUD" not in text
                assert not calls
                click_button("Options…")
                await wait_until(lambda: screen.manual_visible and "Refresh F4" in "\n".join(rendered_lines(screen)))
                pipe.send_text("\x01/dev/ttyUSB1\x0b\t\x01460800\x0b")
                await wait_until(lambda: screen.port.text == "/dev/ttyUSB1" and screen.baud.text == "460800")
                assert not calls
                click_button("Connect")
                assert await asyncio.wait_for(running, 4)

            asyncio.run(exercise())
        assert calls == [(("/dev/ttyUSB1",), {"baudrate": 460800, "model": None})]
        assert workspace.active == "1"
    finally:
        workspace.close()


def test_returning_selects_last_board_and_resume_does_not_reconnect(board, monkeypatch):
    _, first_wire, _ = board
    workspace = Workspace()
    workspace.connect_port("/dev/ttyUSB0", 460800)
    second_wire = QuerySerial({"IDN?": "Koheron,CTL200,00456,V1.0", "version": "V1.0",
                                 "help": "lason rw u", "errlist": "ERROR"})
    second = KoheronController(transport=second_wire.transport)
    monkeypatch.setattr(repl, "_checked_controller", lambda *args, **kwargs: second)
    workspace.connect_port("/dev/ttyUSB1", 115200)
    workspace.active = None
    workspace.boards["2"].status.draft = "tint "
    monkeypatch.setattr(repl, "_checked_controller", lambda *args, **kwargs: pytest.fail("Must reuse session"))
    monkeypatch.setattr(browser, "_discover", lambda *args: pytest.fail("Resume must not probe"))
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)])
    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            screen = browser.ConnectionScreen(workspace, selected_board="2")

            async def exercise():
                running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
                await wait_until(lambda: screen.app.renderer._last_screen is not None and not screen.busy)
                assert screen.entries[screen.selected].port == "/dev/ttyUSB1"
                assert "Resume" in "\n".join(rendered_lines(screen))
                pipe.send_text("\r")
                assert await asyncio.wait_for(running, 4)

            asyncio.run(exercise())
        assert workspace.active == "2" and workspace.boards["2"].status.draft == "tint "
        assert not first_wire.closed and not second_wire.closed
    finally:
        workspace.close()


def test_options_preserve_draft_and_follow_explicit_row_selection(board, monkeypatch):
    _, _, calls = board
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)])
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(Workspace())

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.load))
            await wait_until(lambda: screen.entries and not screen.busy)
            pipe.send_text("\x1b[17~\x01/dev/ttyACM7\x0b\t\x01230400\x0b")
            await wait_until(lambda: screen.port.text == "/dev/ttyACM7" and screen.baud.text == "230400")
            pipe.send_text("\x1b")
            await wait_until(lambda: not screen.manual_visible)
            pipe.send_text("\x1b[17~")
            await wait_until(lambda: screen.manual_visible)
            assert screen.port.text == "/dev/ttyACM7" and screen.baud.text == "230400"
            pipe.send_text("\x1b[Z\x1b[B")  # Back to the list, then select the other port.
            await wait_until(lambda: screen.selected == 1)
            assert screen.port.text == "/dev/ttyUSB1" and screen.baud.text == "auto"
            pipe.send_text("\x1b[17~\t\t")
            await wait_until(lambda: screen.app.layout.current_control == screen.connect_button.control)
            assert not calls  # Navigation never starts discovery or opens a connection.
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_invalid_options_focus_the_field_to_correct_without_opening_port(board):
    _, _, calls = board
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(Workspace())

        async def exercise():
            running = asyncio.create_task(screen.app.run_async(pre_run=screen.show_manual))
            await wait_until(lambda: screen.app.renderer._last_screen is not None)
            pipe.send_text("invalid\r")
            await wait_until(lambda: screen.failed)
            assert screen.app.layout.current_control == screen.port.control and not calls
            pipe.send_text("\x01/dev/ttyUSB0\x0b\t\x01\x0b")  # Clear baud.
            await wait_until(lambda: screen.baud.text == "")
            pipe.send_text("0\t\r")  # Activate Connect with invalid baud.
            await wait_until(lambda: "positive integer" in screen.message)
            assert screen.app.layout.current_control == screen.baud.control and not calls
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_refresh_preserves_selected_port_when_connected_aliases_share_identity(board):
    workspace = Workspace()
    workspace.discovery.scanned = [Controller(f"/dev/ttyUSB{i}", "CTL200", "00123", "V1", 460800)
                                   for i in range(2)]
    workspace.connect_port("/dev/ttyUSB0", 460800)
    screen = browser.ConnectionScreen(workspace)
    screen.ports = [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)]
    screen.rebuild()
    screen.select(1)
    screen.rebuild()
    try:
        assert screen.entries[screen.selected].port == "/dev/ttyUSB1"
    finally:
        workspace.close()


def test_connect_lists_usb_ports_before_builtin_serial_ports_without_probing():
    workspace = Workspace()
    screen = browser.ConnectionScreen(workspace)
    screen.ports = [(f"/dev/ttyS{i}", "n/a") for i in range(32)] + [
        ("/dev/ttyUSB0", "USB serial"), ("/dev/ttyUSB1", "USB serial"),
    ]
    screen.rebuild()
    assert [entry.port for entry in screen.entries[:2]] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert screen.entries[screen.selected].port == "/dev/ttyUSB0"
    assert len(screen.entries) == 34
    assert all(entry.status == "Not scanned" for entry in screen.entries)

    screen.select(1)
    workspace.discovery.scanned = [Controller("/dev/ttyS7", "CTL200", "00123", "V1", 460800)]
    screen.rebuild()
    assert screen.entries[0].port == "/dev/ttyS7"
    assert screen.entries[screen.selected].port == "/dev/ttyUSB1"


def test_long_port_list_fits_48_by_24():
    output_text = io.StringIO()
    output = Vt100_Output(output_text, lambda: Size(rows=24, columns=48), term="xterm-256color")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        screen = browser.ConnectionScreen(Workspace())
        screen.ports = [(f"/dev/ttyS{i}", "n/a") for i in range(32)] + [
            ("/dev/ttyUSB0", "FT232R USB UART - FT232R USB UART"),
            ("/dev/ttyUSB1", "FT231X USB UART - FT231X USB UART"),
        ]
        screen.rebuild()

        async def exercise():
            running = asyncio.create_task(screen.app.run_async())
            await wait_until(lambda: "/dev/ttyUSB0" in output_text.getvalue()
                             or "Window too small" in output_text.getvalue())
            output = output_text.getvalue()
            assert "Window too small" not in output
            assert "/dev/ttyUSB0" in output
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_footer_follows_focused_action_and_selected_board(board):
    manager = Workspace()
    manager.connect_port("/dev/ttyUSB0")
    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            screen = browser.ConnectionScreen(manager)
            screen.show_manual()
            screen.port.text = "/dev/ttyUSB9"
            screen.update_controls(screen.app)
            assert screen.connect_button.text == "Connect"
            assert "Enter Connect" in screen.footer()
            screen.app.layout.focus(screen.control)
            assert "Enter Resume" in screen.footer()  # Enter on the list resumes the selected board.
            screen.app.layout.focus(screen.options_button.control)
            assert "Enter Close options" in screen.footer()
            screen.app.layout.focus(screen.scan_button.control)
            assert "Enter Scan" in screen.footer()
            screen.scanning = True
            assert "Enter Stop scan" in screen.footer()
    finally:
        manager.close()


@pytest.mark.parametrize("delay_progress", [False, True])
def test_partial_scan_reports_unidentified_ports_without_discarding_successes(board, monkeypatch, delay_progress):
    monkeypatch.setattr(browser, "serial_ports", lambda: [(f"/dev/ttyUSB{i}", "USB serial") for i in range(2)])
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])
    monkeypatch.setattr(browser, "_discover", lambda ports, *args: [
        Controller(ports[0], "CTL200", "00123", "V1", 460800),
    ] if ports[0] == "/dev/ttyUSB0" else [])
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        screen = browser.ConnectionScreen(Workspace())

        async def exercise():
            delayed = []
            loop = asyncio.get_running_loop()
            schedule = loop.call_soon_threadsafe

            def schedule_progress(callback, *args, **kwargs):
                if delay_progress and callback.__name__ == "publish":
                    delayed.append((callback, args))
                    return None
                return schedule(callback, *args, **kwargs)

            monkeypatch.setattr(loop, "call_soon_threadsafe", schedule_progress)
            running = asyncio.create_task(screen.app.run_async(pre_run=lambda: screen.scan(force=True)))
            await wait_until(lambda: screen.entries and not screen.busy)
            if delay_progress:
                assert delayed
                for callback, args in delayed:
                    callback(*args)
            assert screen.entries[0].status == "Ready"
            assert screen.entries[1].status == "Unidentified"
            assert screen.message.startswith("Some ports were not identified.")
            pipe.send_text("\x03")
            assert not await asyncio.wait_for(running, 4)

        asyncio.run(exercise())


def test_scan_shows_access_details_without_hiding_other_boards(monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [])
    ports = [("COM1", "USB"), ("COM2", "USB"), ("COM3", "USB"), ("COM4", "USB")]
    errors = {"COM1": OSError(errno.EBUSY, "busy"), "COM2": PermissionError(), "COM3": FileNotFoundError()}
    attempts = []

    def probe(port, baudrate, timeout):
        attempts.append(port)
        if port in errors:
            raise errors[port]
        return Controller(port, "CTL200", port[-1], "V1", baudrate)

    monkeypatch.setattr(browser, "serial_ports", lambda: ports)
    monkeypatch.setattr(repl, "_control_devices", lambda *args: [])
    monkeypatch.setattr("koheron.controller.discovery._probe", probe)
    screen = browser.ConnectionScreen(Workspace())
    screen.refresh(probe=True)
    screen.rebuild()
    assert {row.port: row.status for row in screen.entries} == {
        "COM1": "Busy", "COM2": "Denied", "COM3": "Missing", "COM4": "Ready",
    }
    count = len(attempts)
    for port, advice in [("COM1", "Close"), ("COM2", "denied"), ("COM3", "Reconnect")]:
        screen.select(next(i for i, row in enumerate(screen.entries) if row.port == port))
        assert advice in screen.selection_detail()[0][1]
    assert len(attempts) == count
    with pytest.raises(OSError, match="COM1 is busy"):
        screen.connect_auto("COM1")
    del errors["COM1"]
    monkeypatch.setattr(screen.workspace, "connect", lambda args: None)
    screen.connect_auto("COM1")
    assert screen.port_states["COM1"] == "Ready" and "COM1" not in screen.port_errors
    errors.clear()
    screen.refresh(probe=True, force=True)
    screen.rebuild()
    assert all(row.status == "Ready" for row in screen.entries)
    assert not screen.port_errors


def test_auto_baud_reports_attempted_rates_on_timeout(monkeypatch):
    def timeout(port, baudrate, timeout):
        raise TimeoutError()

    monkeypatch.setattr("koheron.controller.discovery._probe", timeout)
    screen = browser.ConnectionScreen(Workspace())
    with pytest.raises(ValueError, match="COM1 at 115200 or 460800 baud"):
        screen.connect_auto("COM1")
