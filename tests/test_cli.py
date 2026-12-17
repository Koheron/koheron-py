import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from koheron import __version__
from koheron.cli import cli
from koheron.serial_cli import Controller


def test_no_arguments_without_terminal_shows_help(monkeypatch):
    def unexpected_repl():
        raise AssertionError("Noninteractive CLI must not start the REPL")

    monkeypatch.setattr("koheron.cli.run_connections", unexpected_repl)
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == 0
    assert "Usage:" in result.stdout
    assert "controller" in result.stdout
    assert "connect" in result.stdout
    assert "docs" in result.stdout


def test_terminal_default_and_explicit_connect(monkeypatch):
    module = importlib.import_module("koheron.cli")
    calls = []
    monkeypatch.setattr(module, "run_connections", lambda: calls.append("connect"))
    tty = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(module, "sys", SimpleNamespace(stdin=tty, stdout=tty))

    assert CliRunner().invoke(cli, []).exit_code == 0
    assert CliRunner().invoke(cli, ["connect"]).exit_code == 0
    assert calls == ["connect", "connect"]


def test_host_without_subcommand_shows_help():
    result = CliRunner().invoke(cli, ["--host", "192.0.2.1"])

    assert result.exit_code == 0
    assert "Usage:" in result.output
    assert "Serial boards:" in result.output and "FPGA instruments:" in result.output


def test_scan_lists_serial_ports(monkeypatch):
    controllers = [
        Controller("/dev/ttyUSB0", "CTL200", "123", "V0.3", 115200),
        Controller("/dev/ttyUSB1", "CTL300E", "456", "V1.0", 460800),
    ]
    monkeypatch.setattr("koheron.serial_cli._discover", lambda ports, baudrates, timeout: controllers)

    result = CliRunner().invoke(cli, ["scan"])

    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "/dev/ttyUSB0: Koheron CTL200, serial=123, firmware=V0.3, baudrate=115200",
        "/dev/ttyUSB1: Koheron CTL300E, serial=456, firmware=V1.0, baudrate=460800",
    ]


def test_scan_reports_no_serial_ports(monkeypatch):
    monkeypatch.setattr("koheron.serial_cli._discover", lambda ports, baudrates, timeout: [])

    result = CliRunner().invoke(cli, ["scan"])

    assert result.exit_code == 0
    assert result.output == "No Koheron controllers found.\n"


@pytest.mark.parametrize("argument", ["version", "--version"])
def test_version_command(argument):
    result = CliRunner().invoke(cli, [argument])

    assert result.exit_code == 0
    assert result.output.strip() == __version__


def test_live_and_connect_entry_points(monkeypatch):
    calls = []
    monkeypatch.setattr("koheron.cli.run_connections", lambda **kwargs: calls.append(kwargs))
    runner = CliRunner()
    for option in ("--port", "-port", "-p"):
        result = runner.invoke(cli, ["live", option, "/dev/ttyUSB0", "--baud", "460800"])
        assert result.exit_code == 0, result.output
    assert calls == [{"port": "/dev/ttyUSB0", "baud": 460800, "model": None}] * 3
    assert runner.invoke(cli, ["connect"]).exit_code == 0
    assert calls[-1] == {}
    assert runner.invoke(cli, ["live"]).exit_code == 2
    assert runner.invoke(cli, ["live", "--port", "COM3", "--baud", "0"]).exit_code == 2
    assert len(calls) == 4


def test_live_record_option_forwards_the_chosen_file(monkeypatch):
    calls = []
    monkeypatch.setattr("koheron.cli.run_connections", lambda **kwargs: calls.append(kwargs))
    result = CliRunner().invoke(cli, ["live", "--port", "/dev/ttyUSB0", "--record", "run.jsonl"])
    assert result.exit_code == 0, result.output
    assert calls == [{"port": "/dev/ttyUSB0", "baud": 115200, "model": None,
                      "record": Path("run.jsonl")}]


def test_live_remote_connection_and_recording_options(monkeypatch):
    calls = []
    monkeypatch.setattr("koheron.cli.run_connections", lambda **kwargs: calls.append(kwargs))
    result = CliRunner().invoke(cli, ["live", "--server", "192.0.2.2:3100", "--serial", "1001",
                                     "--model", "CTL200", "--record", "remote.jsonl"])
    assert result.exit_code == 0, result.output
    assert calls == [{"port": None, "baud": 115200, "model": "CTL200", "server": "192.0.2.2:3100",
                      "serial": "1001", "record": Path("remote.jsonl")}]


@pytest.mark.parametrize("args", [
    ["live", "--server", "host:3100"],
    ["live", "--serial", "1001"],
    ["live", "--port", "COM3", "--server", "host", "--serial", "1001"],
    ["live", "--server", "host", "--serial", "1001", "--baud", "460800"],
    ["live", "--server", " ", "--serial", "1001"],
    ["live", "--server", "host", "--serial", "SN"],
    ["connect", "--serial", "1001"],
])
def test_invalid_remote_connection_options_do_not_open_connections(monkeypatch, args):
    monkeypatch.setattr("koheron.cli.run_connections", lambda **kwargs: pytest.fail("Invalid options must not connect"))
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 2, result.output


def test_connect_can_choose_or_open_a_remote_board(monkeypatch):
    calls = []
    monkeypatch.setattr("koheron.cli.run_connections", lambda **kwargs: calls.append(kwargs))
    runner = CliRunner()
    assert runner.invoke(cli, ["connect", "--server", "host:3100"]).exit_code == 0
    assert runner.invoke(cli, ["connect", "--server", "host:3100", "--serial", "SN1001"]).exit_code == 0
    assert calls == [{"server": "host:3100"}, {"server": "host:3100", "serial": "1001"}]


def test_live_reports_connection_failure(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("Port is busy")

    monkeypatch.setattr("koheron.repl_connect.run_connections", fail)
    module = importlib.import_module("koheron.cli")
    tty = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(module, "sys", SimpleNamespace(stdin=tty, stdout=tty))
    result = CliRunner().invoke(cli, ["live", "--port", "/dev/ttyUSB0"])
    assert result.exit_code == 1
    assert "Error: Port is busy" in result.output


def test_redirected_interactive_commands_fail_before_opening_a_board(monkeypatch):
    module = importlib.import_module("koheron.cli")

    def unexpected(**kwargs):
        raise AssertionError("Redirected commands must not open a board")

    monkeypatch.setattr("koheron.repl_connect.run_connections", unexpected)
    for stdin_tty, stdout_tty in ((False, False), (False, True), (True, False)):
        monkeypatch.setattr(module, "sys", SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: stdin_tty), stdout=SimpleNamespace(isatty=lambda: stdout_tty),
        ))
        for args in (["connect"], ["live", "--port", "COM3"]):
            result = CliRunner().invoke(cli, args)
            assert result.exit_code == 1, result.output
            assert result.stdout == ""
            assert "interactive terminal" in result.stderr and "koheron docs" in result.stderr


def test_bare_terminal_reports_startup_failure_cleanly(monkeypatch):
    module = importlib.import_module("koheron.cli")
    tty = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(module, "sys", SimpleNamespace(stdin=tty, stdout=tty))

    def fail(**kwargs):
        raise OSError("Terminal unavailable")

    monkeypatch.setattr("koheron.repl_connect.run_connections", fail)
    result = CliRunner().invoke(cli, [])
    assert result.exit_code == 1
    assert result.stderr == "Error: Terminal unavailable\n"


def test_offline_commands_do_not_import_terminal_ui():
    import subprocess
    import sys

    script = """
import sys
from click.testing import CliRunner
from koheron.cli import cli
for args in (['--help'], ['version'], ['--version'], ['docs'], ['schema', '--json']):
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
assert 'koheron.repl_connect' not in sys.modules
assert 'prompt_toolkit' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True, timeout=10)
