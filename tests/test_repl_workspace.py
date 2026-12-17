import json

import pytest
from serial_support import QuerySerial

import koheron.controller as controller_module
import koheron.repl_workspace as workspace
from koheron.controller import FirmwareIdentificationError, KoheronController
from koheron.serial_cli import Controller


@pytest.fixture
def boards(monkeypatch):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    wires = {}
    controllers = {}
    for serial in ("00123", "00456"):
        wire = QuerySerial({"IDN?": f"Koheron,CTL200,{serial},V1.0", "version": "V1.0",
                              "help": "lason rw u", "errlist": "ERROR"})
        wires[serial] = wire
        controllers[serial] = KoheronController(transport=wire.transport)
        wire.sent_lines.clear()
    opened = []

    def connect(port, **kwargs):
        serial = "00123" if port == "/dev/ttyUSB0" else "00456"
        opened.append(serial)
        return controllers[serial]

    monkeypatch.setattr(controller_module, "KoheronController", connect)
    manager = workspace.Workspace(discovery=workspace.Discovery(scanned=[
        Controller(f"/dev/ttyUSB{i}", "CTL200", serial, "V1", 115200)
        for i, serial in enumerate(controllers)
    ]))
    yield manager, wires, opened
    manager.close()


def test_connect_switch_preserves_per_board_state_and_does_not_reopen(boards, monkeypatch):
    manager, wires, opened = boards
    manager.dispatch("connect SN00123")
    first = manager.boards["1"].status
    first.draft = "lason "
    first.decimals = 9
    first.interval = 0.5
    first.paused = True
    first.append_terminal(">>help\nboard one")
    first.history.append_string("lason 0")
    manager.dispatch("/connect SN00456")
    assert manager.active == "2" and not any(wire.closed for wire in wires.values())
    second = manager.boards["2"].status
    assert second.history.get_strings() == [] and second.terminal_text == "" and second.interval == 0.05
    manager.dispatch("/switch 1")
    assert manager.boards[manager.active].status is first
    assert first.draft == "lason " and first.decimals == 9 and first.paused and first.interval == 0.5
    assert "board one" in first.terminal_text
    manager.dispatch("/connect /dev/ttyUSB1 CTL200")
    assert manager.active == "2"
    manager.dispatch("/connect")
    assert manager.active is None
    manager.dispatch("/switch 1")
    assert opened == ["00123", "00456"]
    assert all(wire.sent_lines == [] for wire in wires.values())


def test_failed_connect_or_switch_preserves_existing_board(boards, monkeypatch):
    manager, wires, _ = boards
    manager.dispatch("connect SN00123")

    def fail(*args, **kwargs):
        raise RuntimeError("port unavailable")

    monkeypatch.setattr(controller_module, "KoheronController", fail)
    with pytest.raises(RuntimeError, match="port unavailable"):
        manager.dispatch("/connect /dev/ttyUSB9")
    with pytest.raises(ValueError, match="No connected board"):
        manager.dispatch("/switch 99")
    assert manager.active == "1" and len(manager.boards) == 1
    assert not wires["00123"].closed


@pytest.mark.parametrize("route", ["command", "direct"])
def test_cached_port_model_mismatch_preserves_active_board_and_connection(boards, route):
    manager, wires, opened = boards
    manager.connect(["SN00123"])
    manager.connect(["SN00456"])

    with pytest.raises(FirmwareIdentificationError, match="Expected.*CTL20.*CTL200"):
        if route == "command":
            manager.dispatch("/connect /dev/ttyUSB0 CTL20")
        else:
            manager.connect_port("/dev/ttyUSB0", model="CTL20")

    assert manager.active == "2" and len(manager.boards) == 2
    assert opened == ["00123", "00456"]
    assert all(not wire.closed and wire.sent_lines == [] for wire in wires.values())

    manager.dispatch("/connect /dev/ttyUSB0 CTL200")
    assert manager.active == "1"
    assert opened == ["00123", "00456"]


@pytest.mark.parametrize("baud", ["0", "-1", "invalid"])
def test_cached_port_still_validates_explicit_baud_without_reopening(boards, baud):
    manager, wires, opened = boards
    manager.connect(["SN00123"])

    with pytest.raises(ValueError, match="baud rate"):
        manager.dispatch(f"/connect /dev/ttyUSB0 CTL200 {baud}")

    assert manager.active == "1" and opened == ["00123"]
    assert not wires["00123"].closed and wires["00123"].sent_lines == []


def test_disconnect_closes_only_active_and_exit_closes_all(boards):
    manager, wires, _ = boards
    manager.dispatch("connect SN00123")
    manager.dispatch("connect SN00456")
    manager.dispatch("/disconnect")
    assert manager.active == "1" and wires["00456"].closed and not wires["00123"].closed
    assert manager.dispatch("/exit")
    manager.close()
    assert all(wire.closed for wire in wires.values())
    assert not manager.boards


def test_each_board_keeps_its_record_until_stop_or_disconnect(boards, tmp_path):
    manager, wires, _ = boards
    manager.dispatch("connect SN00123")
    first = manager.boards["1"].status
    first_path = first.start_recording(tmp_path / "first.jsonl", serial="00123")
    manager.dispatch("connect SN00456")
    second = manager.boards["2"].status
    second_path = second.start_recording(tmp_path / "second.jsonl", serial="00456")
    manager.dispatch("/switch 1")
    assert first.recorder is not None and second.recorder is not None
    manager.dispatch("/switch 2")
    manager.dispatch("/disconnect")
    assert second.recorder is None and wires["00456"].closed
    assert first.recorder is not None and not wires["00123"].closed
    manager.close()
    assert first.recorder is None
    assert [json.loads(line)["event"] for line in first_path.read_text().splitlines()] == [
        "session_start", "session_end",
    ]
    assert [json.loads(line)["event"] for line in second_path.read_text().splitlines()] == [
        "session_start", "session_end",
    ]


@pytest.mark.parametrize("firmware", ["V0.19", "V1.0"])
@pytest.mark.parametrize("route,device_baud,legacy", [
    ("serial", 460800, False),
    ("control", 460800, False),
    ("control_port", 460800, False),
    ("control_port", 460800.0, False),
    ("control_port", 460800, True),
    ("control_port", 460800.0, True),
    ("fallback", 460800, False),
])
def test_cached_discovery_connects_with_identity_check_and_closes(monkeypatch, firmware, route, device_baud, legacy):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    wire = QuerySerial({"IDN?": f"Koheron,CTL200,00123,{firmware}", "version": firmware,
                          "help": "lason rw u", "errlist": "ERROR"})
    calls = []
    server_calls = []

    def connect(*args, **kwargs):
        calls.append((args, kwargs))
        if route == "fallback" and "transport" not in kwargs:
            raise OSError("Port busy")
        return KoheronController(transport=wire.transport)

    def server(serial, **kwargs):
        server_calls.append((serial, kwargs))
        return wire.transport

    monkeypatch.setattr(controller_module, "KoheronController", connect)
    monkeypatch.setattr(workspace, "ControlServerTransport", server)
    device = {"serial": "00123", "boardName": "CTL200",
              "com": {"path": "/dev/ttyUSB0", "baudRate": device_baud}
              if route == "control_port" else {}}
    if legacy:
        device = {"serial": "00123", "board_name": "CTL200", "board_type": "CTL200",
                  "com": "/dev/ttyUSB0" if route == "control_port" else "", "baudRate": device_baud}
    discovery = workspace.Discovery(
        scanned=[] if route in {"control", "control_port"} else [
            Controller("/dev/ttyUSB0", "CTL200", "00123", firmware, 460800),
        ],
        devices=[] if route == "serial" else [device],
        server_host="controller", server_port=3010,
    )
    manager = workspace.Workspace(discovery=discovery)
    try:
        manager.connect(["SN00123"])
        assert manager.active == "1"
        assert manager.boards["1"].serial == "00123"
        assert len(calls) == (2 if route == "fallback" else 1)
        if route != "control":
            assert calls[0] == (("/dev/ttyUSB0",), {"baudrate": 460800, "model": "CTL200"})
        expected_server = [] if route in {"serial", "control_port"} else [
            ("00123", {"host": "controller", "port": 3010}),
        ]
        assert server_calls == expected_server
        assert set(wire.sent_lines) <= {"IDN?", "version", "help", "errlist"}
    finally:
        manager.close()
    assert wire.closed


@pytest.mark.parametrize("via_server", [False, True])
def test_serial_mismatch_closes_new_connection_without_fallback(monkeypatch, via_server):
    from koheron.controller import DeviceIdentityError

    wire = QuerySerial({"IDN?": "Koheron,CTL200,999,V0.19", "version": "V0.19"})
    monkeypatch.setattr(controller_module, "KoheronController",
                        lambda *args, **kwargs: KoheronController(transport=wire.transport))
    server_calls = []

    def server(*args, **kwargs):
        server_calls.append(args)
        return wire.transport

    monkeypatch.setattr(workspace, "ControlServerTransport", server)
    manager = workspace.Workspace(discovery=workspace.Discovery(
        scanned=[] if via_server else [Controller("/dev/ttyUSB0", "CTL200", "00123", "V0.19", 115200)],
        devices=[{"serial": "00123", "boardName": "CTL200"}],
    ))
    with pytest.raises(DeviceIdentityError):
        manager.connect(["SN00123"])
    assert not manager.boards and manager.active is None
    assert wire.closed and len(server_calls) == int(via_server)
    assert wire.sent_lines == ["IDN?", "version"]


def test_connect_without_target_returns_to_browser_without_discovery(boards, monkeypatch):
    manager, wires, opened = boards
    manager.connect(["SN00123"])

    def unexpected(*args, **kwargs):
        pytest.fail("Opening Connect must not discover or connect")

    monkeypatch.setattr("koheron.repl._control_devices", unexpected)
    monkeypatch.setattr("koheron.serial_cli._discover", unexpected)
    monkeypatch.setattr(controller_module, "KoheronController", unexpected)
    manager.dispatch("/connect")
    assert manager.active is None and len(manager.boards) == 1
    assert opened == ["00123"] and not wires["00123"].closed
    with pytest.raises(ValueError, match="Use Connect and Scan"):
        manager.connect(["SNunknown"])
    assert len(manager.boards) == 1


def test_forget_port_discovery_removes_programmed_identity_and_keeps_other_boards():
    manager = workspace.Workspace(discovery=workspace.Discovery(
        scanned=[
            Controller("/dev/ttyUSB0", "CTL200", "00123", "V1", 115200),
            Controller("/dev/ttyUSB1", "CTL200", "00123", "V1", 460800),
            Controller("/dev/ttyUSB2", "CTL300", "00456", "V1", 115200),
        ],
        devices=[
            {"serial": "00123", "com": {"path": "/dev/ttyUSB0"}},
            {"serial": "00123", "boardName": "CTL200"},
            {"serial": "00456", "com": {"path": "/dev/ttyUSB2"}},
        ],
    ))

    manager.forget_port_discovery("/dev/ttyUSB0")

    assert [item.port for item in manager.discovery.scanned] == ["/dev/ttyUSB2"]
    assert [item["serial"] for item in manager.discovery.devices] == ["00456"]
