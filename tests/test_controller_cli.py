import errno
import json
from dataclasses import FrozenInstanceError

import pytest
from serial_support import QuerySerial

import koheron.controller_cli as controller_cli
from koheron.cli import cli
from koheron.controller import (
    KoheronController,
    TransportError,
    UnknownCommandError,
)


@pytest.fixture(params=["v0", "v1"])
def connection(monkeypatch, request):
    version = request.param + ".19"
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200-2-B-400,12345,{version}",
        "version": version,
        "help": (
            "rtact r f\nrtset rw f\nilmax rw f\nlason rw u\nbrate rw u\nerr r x\n"
            "save w\nexample rw\nuserdata r s"
        ),
        "errlist": "ERROR",
        "rtact": "9950.5",
        "rtset": "10000.0",
        "err": "A",
        "lason": "1",
        "userdata": "Test bench A",
    })
    calls = []

    def connect(port, **kwargs):
        calls.append({"port": port, **kwargs})
        return KoheronController(transport=uart.transport, **kwargs)

    monkeypatch.setattr(controller_cli, "KoheronController", connect)
    return uart, calls, version


def invoke(runner, args):
    return runner.invoke(cli, ["controller", "--port", "TEST", *args])


def test_describe_uses_connected_public_metadata(runner, connection):
    uart, calls, version = connection
    result = invoke(runner, ["describe", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["ok"] is True
    assert document["device"] == {"port": "TEST", "model": "CTL200-2-B-400", "firmware": version, "serial": "12345"}
    commands = {info["command"]: info for info in document["result"]["commands"]}
    assert "example" not in commands
    assert commands["rtact"]["access"] == "R"
    assert commands["rtact"]["unit"] == "Ω"
    assert commands["rtact"]["description"]
    assert commands["rtact"]["operations"] == ["get"]
    assert commands["rtset"]["operations"] == ["get", "set"]
    assert commands["rtset"]["min"] == "rtmin"
    assert commands["save"]["operations"] == []
    assert calls == [{"port": "TEST", "baudrate": 115200, "timeout": 1.0, "model": None, "firmware": "any"}]
    assert set(uart.sent_lines) <= {"IDN?", "version", "help", "errlist"}
    assert uart.closed


def test_describe_one_command_in_human_output(runner, connection):
    uart, _, version = connection
    result = invoke(runner, ["describe", "rtset"])

    assert result.exit_code == 0, result.output
    assert "rtset (R/W, format f)" in result.stdout
    assert "min: rtmin; max: rtmax" in result.stdout
    assert "[Ω]" in result.stdout
    assert "lason" not in result.stdout
    assert uart.closed


def test_describe_all_commands_is_a_compact_table(runner, connection):
    result = invoke(runner, ["describe"])

    assert result.exit_code == 0, result.output
    assert "Python operations" in result.stdout.splitlines()[0]
    assert "describe COMMAND" in result.stdout
    assert "rtact" in result.stdout
    assert "example" not in result.stdout


@pytest.mark.parametrize("args", [
    ["--timeout", "nan", "describe", "rtact"],
    ["--timeout", "inf", "describe", "rtact"],
    ["--timeout", "0", "describe", "rtact"],
    ["--baudrate", "0", "describe", "rtact"],
    ["--firmware", "v9", "describe", "rtact"],
    ["unknown"], ["describe", "rtact", "--unknown"],
])
def test_usage_failures_are_json_without_connecting(runner, connection, args):
    _, calls, _ = connection
    result = invoke(runner, [*args, "--json"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"
    assert calls == []


def test_missing_port_json_error(runner):
    result = runner.invoke(cli, ["controller", "describe", "rtact", "--json"])

    assert result.exit_code == 2
    assert "--port" in json.loads(result.stderr)["error"]["message"]


@pytest.mark.parametrize("args", [
    ["--help"], ["describe", "--help"],
])
def test_help_needs_no_connection_options(runner, args):
    result = runner.invoke(cli, ["controller", *args])
    assert result.exit_code == 0
    assert "Usage:" in result.stdout


@pytest.mark.parametrize("as_json", [True, False])
def test_connection_failure_is_actionable_without_traceback(runner, monkeypatch, as_json):
    def connect(*args, **kwargs):
        raise PermissionError("Permission denied opening TEST")

    monkeypatch.setattr(controller_cli, "KoheronController", connect)
    result = invoke(runner, ["describe", "rtact", *(["--json"] if as_json else [])])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Permission denied opening TEST" in result.stderr
    assert "Traceback" not in result.stderr
    if as_json:
        assert json.loads(result.stderr)["error"]["code"] == "connection_error"


def test_firmware_mismatch_closes_connection(runner, connection):
    uart, _, _ = connection
    result = invoke(runner, ["--model", "TEC200", "describe", "rtact", "--json"])

    assert result.exit_code == 1
    assert json.loads(result.stderr)["error"]["code"] == "firmware_error"
    assert "rtact" not in uart.sent_lines
    assert uart.closed


@pytest.mark.parametrize("args", [["describe", "rtact"], ["describe"]])
def test_close_failure_does_not_emit_success(runner, connection, monkeypatch, args):
    uart, _, _ = connection

    def fail_close():
        raise TransportError("Unable to close serial connection")

    monkeypatch.setattr(uart, "close", fail_close)
    result = invoke(runner, [*args, "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "transport_error"


def test_public_command_info_is_immutable_and_uses_live_access(connection):
    uart, _, version = connection
    with KoheronController(transport=uart.transport) as ctl:
        sent_before = list(uart.sent_lines)
        info = ctl.command_info("rtact")
        assert info.format == "f"
        assert info.readable and not info.writable
        assert info.unit == "Ω"
        if version.startswith("v1"):
            with pytest.raises(UnknownCommandError):
                ctl.command_info("tboard")  # packaged, but absent from live help
        with pytest.raises(FrozenInstanceError):
            info.unit = "wrong"
        assert uart.sent_lines == sent_before


@pytest.mark.parametrize("expected,exit_code", [("00123", 0), ("123", 1), ("00124", 1)])
def test_serial_guard_checks_exact_identity_before_inspection(runner, connection, expected, exit_code):
    uart, _, version = connection
    uart.replies["IDN?"] = f"Koheron,CTL200-2-B-400,00123,{version}"
    result = invoke(runner, ["--expect-serial", expected, "describe", "lason", "--json"])

    assert result.exit_code == exit_code, result.output
    document = json.loads(result.stdout if exit_code == 0 else result.stderr)
    assert document["device"]["serial"] == "00123"
    if exit_code:
        assert document["error"]["code"] == "identity_mismatch"
        assert "lason 1" not in uart.sent_lines
    else:
        assert document["result"]["commands"][0]["command"] == "lason"
    assert "serial" not in uart.sent_lines
    assert uart.closed


@pytest.mark.parametrize("expected", ["", "123 45", "123\n"])
def test_invalid_serial_guard_does_not_connect(runner, connection, expected):
    _, calls, _ = connection
    result = invoke(runner, ["--expect-serial", expected, "describe", "lason", "--json"])
    assert result.exit_code == 2
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"
    assert calls == []


@pytest.mark.parametrize(("code", "detail", "hint"), [
    (errno.EACCES, "denied", "permission"),
    (errno.EAGAIN, "locked", "Close the other serial session"),
    (errno.ENOENT, "missing", "Reconnect"),
    (None, "could not open port 'TEST': PermissionError(13, 'Access is denied.')", "Close any other"),
    (None, "could not open port 'TEST': FileNotFoundError(2, 'missing')", "Reconnect"),
    (errno.EIO, "original I/O error", "original I/O error"),
])
def test_serial_open_errors_preserve_cli_contract(runner, monkeypatch, code, detail, hint):
    import serial

    def fail(**options):
        raise serial.SerialException(detail) if code is None else serial.SerialException(code, detail)

    monkeypatch.setattr(serial, "Serial", fail)
    result = invoke(runner, ["describe", "--json"])
    assert result.exit_code == 1 and not result.stdout
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "connection_error"
    assert hint.lower() in error["message"].lower()
