import os

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.output import ColorDepth
from serial_support import QuerySerial

import koheron.repl as repl
from koheron.controller import (
    KoheronController,
)
from koheron.repl import _all_devices, _baudrate, _is_direct_port, _serial

pytestmark = pytest.mark.extended


@pytest.mark.quick
@pytest.mark.parametrize("terminal,override,no_color,expected", [
    ("truecolor", "", "", ColorDepth.TRUE_COLOR),
    ("24bit", "", "", ColorDepth.TRUE_COLOR),
    ("", "", "", None),
    ("truecolor", "DEPTH_8_BIT", "", ColorDepth.DEPTH_8_BIT),
    ("truecolor", "", "1", ColorDepth.DEPTH_1_BIT),
])
def test_prompt_color_depth_respects_terminal_and_overrides(monkeypatch, terminal, override, no_color, expected):
    monkeypatch.setenv("COLORTERM", terminal)
    monkeypatch.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", override)
    monkeypatch.setenv("NO_COLOR", no_color)
    assert repl._prompt_color_depth() == expected


@pytest.fixture(autouse=True)
def isolated_history(monkeypatch, tmp_path):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", str(tmp_path / "history"))


@pytest.mark.parametrize("value", ["/dev/ttyUSB0", "COM1", "com23", r"\\.\COM12"])
def test_direct_serial_port_forms(value):
    assert _is_direct_port(value)


@pytest.mark.parametrize("value", ["SN1234", "sn1234", "1234"])
def test_serial_normalization(value):
    assert _serial(value) == "1234"


def test_missing_serial_is_empty():
    assert _serial(None) == ""


def test_control_devices_are_validated_and_deduplicated():
    active = {"serial": "123", "boardName": "CTL200"}
    inactive_duplicate = {"serial": "123", "boardName": "CTL200 old"}
    assert _all_devices(
        {
            "activeDevices": [active, "invalid"],
            "inactiveDevices": [inactive_duplicate],
        }
    ) == [active]


@pytest.mark.quick
@pytest.mark.parametrize("device,expected", [
    ({"board_name": "DRV700-600-0", "board_type": "DRV700"}, "DRV700-600-0"),
    ({"board_type": "TEC200"}, "TEC200"),
    ({"boardName": "HTC200", "board_name": "legacy"}, "HTC200"),
])
def test_control_device_name_accepts_legacy_discovery_fields(device, expected):
    assert repl._device_name(device) == expected


@pytest.mark.quick
@pytest.mark.parametrize("port", ["/dev/ttyUSB0", "COM3"])
def test_control_discovery_accepts_legacy_string_connection(port):
    assert repl._device_connection({"com": port, "baudRate": 115200}) == (port, 115200)


@pytest.mark.parametrize("value", [115200, "460800"])
def test_baudrate_accepts_positive_integers(value):
    assert _baudrate(value) == int(value)


@pytest.mark.parametrize("value", [True, 0, -1, "fast", {}, 1.5])
def test_baudrate_rejects_invalid_values(value):
    with pytest.raises(ValueError, match="positive integer"):
        _baudrate(value)


def test_baudrate_uses_default_for_missing_value():
    assert _baudrate(None) == 115200


@pytest.mark.quick
@pytest.mark.parametrize("key", ["baudRate", "baudrate", "connection"])
def test_control_discovery_accepts_integral_json_baudrate(key):
    device = {"com": {"path": "/dev/ttyUSB0"}}
    if key == "connection":
        device["com"]["baudRate"] = 115200.0
    else:
        device[key] = 115200.0
    path, baud = repl._device_connection(device)
    assert path == "/dev/ttyUSB0"
    assert _baudrate(baud) == 115200


@pytest.mark.quick
@pytest.mark.parametrize("value", [115200.5, float("nan"), float("inf"), True])
def test_control_discovery_rejects_invalid_numeric_baudrate(value):
    _, baud = repl._device_connection({"baudRate": value})
    with pytest.raises(ValueError, match="positive integer"):
        _baudrate(baud)


@pytest.fixture(params=["v0", "v1"])
def connected(request):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200,00123,{request.param}.19",
        "version": f"{request.param}.19",
        "help": "rtact r f\nrtset rw f\nlason rw u\nbrate rw u\nerr r x\nexample rw",
        "errlist": "ERROR",
        "rtact": "9950.5", "rtset": "10000", "lason": "0", "err": "A",
    })
    with KoheronController(transport=uart.transport) as ctl:
        uart.sent_lines.clear()
        yield ctl, uart


def completions(ctl, text, cursor=None):
    document = Document(text, cursor_position=cursor)
    return list(repl._BoardCompleter(ctl).get_completions(document, CompleteEvent(completion_requested=True)))


def test_board_completion_uses_public_metadata_without_queries(connected):
    ctl, uart = connected
    candidates = completions(ctl, "")
    names = {item.text for item in candidates}
    assert {"rtact", "rtset", "lason"} <= names
    assert "example" not in names
    assert not any(name.startswith("/") for name in names)
    assert "Ω" in next(item for item in candidates if item.text == "rtact").display_meta_text
    assert uart.sent_lines == []


def test_board_completion_handles_values_options_and_cursor(connected):
    ctl, uart = connected
    assert {item.text for item in completions(ctl, "lason ")} == {"0", "1"}
    assert completions(ctl, "/set lason ") == []
    candidate = completions(ctl, "rtact", len("rt"))[0]
    assert candidate.text == "rt"
    assert candidate.start_position == -2
    assert uart.sent_lines == []


def test_history_survives_sessions_and_uses_private_permissions(tmp_path):
    first = repl._history()
    first.append_string("scan")
    first.append_string("rtact")
    second = repl._history()
    assert list(second.load_history_strings()) == ["rtact", "scan"]
    if os.name == "posix":
        assert (tmp_path / "history").stat().st_mode & 0o777 == 0o600


def test_history_can_be_disabled_or_relocated(monkeypatch, tmp_path):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    assert isinstance(repl._history(), InMemoryHistory)
    assert not (tmp_path / "history").exists()
    monkeypatch.delenv("KOHERON_REPL_HISTORY")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))
    assert repl._history_path() == tmp_path / "state" / "koheron" / "repl_history"


def test_history_falls_back_when_directory_is_unavailable(monkeypatch, tmp_path, capsys):
    parent = tmp_path / "file"
    parent.write_text("not a directory")
    monkeypatch.setenv("KOHERON_REPL_HISTORY", str(parent / "history"))
    history = repl._history()
    history.append_string("scan")
    assert isinstance(history, InMemoryHistory)
    assert history.get_strings() == ["scan"]
    assert "using session history" in capsys.readouterr().out


@pytest.mark.parametrize("operation", ["load", "store"])
def test_history_failures_after_startup_preserve_session_history(monkeypatch, capsys, operation):
    history = repl._history()

    def fail(*args):
        raise OSError("storage offline")

    if operation == "load":
        monkeypatch.setattr(FileHistory, "load_history_strings", fail)
        assert list(history.load_history_strings()) == []
    else:
        monkeypatch.setattr(FileHistory, "store_string", fail)
    history.append_string("scan")
    history.append_string("list")
    assert history.get_strings() == ["scan", "list"]
    assert capsys.readouterr().out.count("using session history") == 1
