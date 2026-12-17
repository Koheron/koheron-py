import errno
import json
from types import SimpleNamespace

import pytest
import serial
from serial_support import QuerySerial

from koheron.cli import cli


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected discovery or connection")

    for target in ("serial.Serial", "serial.tools.list_ports.comports", "koheron.controller.ipc.WebSocketIpcClient"):
        monkeypatch.setattr(target, unexpected)


def report(runner, *args):
    result = runner.invoke(cli, ["doctor", *args, "--json"])
    assert result.exit_code == 0, result.output
    assert not result.stderr
    return json.loads(result.stdout)["result"]["checks"]


def test_local_report_never_opens_ports(runner, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        SimpleNamespace(device="COM3", serial_number="secret"), SimpleNamespace(device="COM1"),
    ])
    monkeypatch.setattr("koheron.doctor_cli.os.access", lambda path, mode: path == "COM3")
    result = runner.invoke(cli, ["doctor"])
    assert result.exit_code == 0
    assert "Python" in result.stdout and "pySerial" in result.stdout
    assert "secret" not in result.stdout
    assert result.stdout.index("COM1") < result.stdout.index("COM3")
    assert "Port was not opened" in result.stdout


def test_local_report_groups_ttys_only_in_text(runner, monkeypatch):
    ports = [f"/dev/ttyS{i}" for i in range(32)] + ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [SimpleNamespace(device=p) for p in ports])
    monkeypatch.setattr("koheron.doctor_cli.os.access", lambda path, mode: path != "/dev/ttyS3")
    result = runner.invoke(cli, ["doctor"])
    assert result.exit_code == 0
    assert "/dev/ttyUSB0" in result.stdout and "/dev/ttyUSB1" in result.stdout
    assert "/dev/ttyS*  32 visible · 1 without read/write access" in result.stdout
    assert "/dev/ttyS0" not in result.stdout
    assert "koheron connect" in result.stdout
    assert [check["name"] for check in report(runner)[3:]] == sorted(ports)


def test_missing_ports_and_enumeration_failure(runner, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [])
    assert report(runner)[-1]["status"] == "warning"

    def denied():
        raise PermissionError("private path")

    monkeypatch.setattr("serial.tools.list_ports.comports", denied)
    checks = report(runner)
    assert checks[-1]["status"] == "error" and "private path" not in str(checks)


@pytest.mark.parametrize("args", [
    ["--port", "COM1", "--server", "localhost"], ["--baud", "9600"], ["--server", " "],
    ["--port", ""], ["--port", "COM1", "--baud", "0"],
])
def test_bad_options_do_not_connect(runner, args):
    result = runner.invoke(cli, ["doctor", *args, "--json"])
    assert result.exit_code == 2 and not result.stdout
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"


@pytest.mark.parametrize(("mask", "status", "text"), [
    ("0", "ok", "No flags"), ("5", "error", "OVERHEAT, Unknown bit 2"),
    ("-1", "error", "Invalid"), (None, "info", "No readable"),
])
def test_board_report_reads_only_identity_metadata_and_faults(runner, monkeypatch, mask, status, text):
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200,009123,V1.1", "version": "V1.1",
        "help": "rtact r f" if mask is None else "err r x\nerrclr w x",
        "errlist": "OVERHEAT", "err": mask or "",
    })

    def connect(port, baudrate, timeout):
        assert (port, baudrate) == ("COM5", 460800)
        return wire

    monkeypatch.setattr("serial.Serial", connect)
    checks = report(runner, "--port", "COM5", "--baud", "460800")
    assert "009123" not in str(checks) and "CTL200" in str(checks) and "V1.1" in str(checks)
    assert checks[-1]["status"] == status and text in checks[-1]["detail"]
    assert wire.closed
    assert wire.sent_lines == ["IDN?", "version", "help", "errlist"] + ([] if mask is None else ["err"])


def test_port_failure_preserves_report(runner, monkeypatch):
    def busy(**options):
        raise serial.SerialException(errno.EBUSY, "busy")

    monkeypatch.setattr(serial, "Serial", busy)
    checks = report(runner, "--port", "COM3")
    assert checks[0]["name"] == "Koheron"
    assert checks[-1]["status"] == "error" and "Close" in checks[-1]["detail"]


def test_server_reports_counts_without_scanning_or_exposing_identifiers(runner, monkeypatch):
    calls = []

    class Ipc:
        def __init__(self, host, port, timeout, *, strict_discovery):
            assert host == "private:3123" and strict_discovery

        def invoke(self, command, data=None):
            calls.append(command)
            return {"activeDevices": [{"serial": "98765"}], "inactiveDevices": []}

        def close(self):
            calls.append("close")

    monkeypatch.setattr("koheron.controller.ipc.WebSocketIpcClient", Ipc)
    checks = report(runner, "--server", "private:3123")
    assert calls == ["ws:client-id", "devices:list-all", "close"]
    assert "1 active, 0 inactive" in checks[-1]["detail"]
    assert "98765" not in str(checks) and "private" not in str(checks)


def test_unreachable_control_returns_recovery_advice(runner, monkeypatch):
    def refuse(*args, **kwargs):
        raise ConnectionError("private network address")

    monkeypatch.setattr("koheron.controller.ipc.WebSocketIpcClient", refuse)
    checks = report(runner, "--server", "private")
    assert "private" not in str(checks)
    assert checks[-1]["status"] == "error" and "IPC" in checks[-1]["detail"]


def test_legacy_board_decodes_hex_mask_and_omits_usb_identifier(runner, monkeypatch):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,009123,V0.19", "version": "V0.19", "err": "80"})
    monkeypatch.setattr("serial.Serial", lambda *args, **kwargs: wire)
    checks = report(runner, "--port", "/dev/serial/by-id/usb-private")
    assert "private" not in str(checks)
    assert "0x80 · Interlock triggered" in checks[-1]["detail"]
    assert wire.sent_lines == ["IDN?", "version", "err"] and wire.closed


def test_unrecognized_port_error_does_not_expose_paths(runner, monkeypatch):
    def fail(**options):
        raise serial.SerialException(f"Cannot open {options['port']}")

    monkeypatch.setattr(serial, "Serial", fail)
    checks = report(runner, "--port", "/dev/serial/by-id/usb-private")
    assert checks[-1]["status"] == "error" and "private" not in str(checks)


def test_timed_out_board_is_closed_and_suggests_baud(runner, monkeypatch):
    wire = QuerySerial({"IDN?": None, "version": None})
    monkeypatch.setattr("serial.Serial", lambda *args, **kwargs: wire)
    checks = report(runner, "--port", "COM1")
    assert checks[-1]["status"] == "error" and "--baud" in checks[-1]["detail"]
    assert wire.closed


def test_unknown_product_does_not_read_faults(runner, monkeypatch):
    wire = QuerySerial({"IDN?": "Koheron,UNKNOWN,98765,V0.19", "version": "V0.19"})
    monkeypatch.setattr("serial.Serial", lambda *args, **kwargs: wire)
    checks = report(runner, "--port", "COM1")
    assert checks[-1]["status"] == "error" and "firmware" in checks[-1]["detail"]
    assert wire.sent_lines == ["IDN?", "version"] and wire.closed
