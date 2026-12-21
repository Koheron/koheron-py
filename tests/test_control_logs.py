"""Offline diagnostic commands against local log fixtures."""
import json
from pathlib import Path

import pytest
from jsonschema import validate

from koheron import control_logs
from koheron.cli import cli
from koheron.cli_contracts import CONTRACTS


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline diagnostics must not access the network or serial devices")

    for target in ("socket.socket", "serial.Serial", "koheron.serial_cli._discover"):
        monkeypatch.setattr(target, forbidden)
    monkeypatch.setattr(control_logs, "default_dirs", lambda: [tmp_path])
    monkeypatch.setattr(control_logs, "installed_version", lambda: "5.3.1")


def report(runner, command, *args):
    result = runner.invoke(cli, ["control", command, *args, "--json"])
    assert result.exit_code == 0, result.output
    assert not result.stderr
    data = json.loads(result.stdout)
    assert data["ok"] and data["schema_version"] == 1
    validate(data["result"], CONTRACTS[("control", command)]["result_schema"])
    return data["result"]


def test_identify_legacy_failure_and_distinguish_installed_version(tmp_path, runner):
    (tmp_path / "main-2026-12-20.log").write_text(
        "[2026-12-20T14:32:10.000Z] [Main]     HttpServer: Add location /log/console/error\n"
    )
    log = tmp_path / "main-2026-12-21.1.log"
    log.write_text(
        '[2026-12-21T14:32:10.000Z] [Main]     Current version: 5.3.0, Available version: 5.3.1\n'
        '[2026-12-21T14:32:11.000Z] [Main]     [SerialService] Error list [\n'
        '    "description": "STATUS_DESCRIPTION"\n'
        '[2026-12-21T14:33:15.993Z] [Main]     Update firmware to V1.2 for CTL200 SN42 @ COM1\n'
        '[2026-12-21T14:33:16.591Z] [Main]     [CM3SerialDownload] Device data: {"name":"TestChip","memorySize":256}\n'
        '[2026-12-21T14:33:16.600Z] [Main]     Firmware upload failed Unexpected ROM bootloader identity\n'
    )
    summary = report(runner, "diagnose")
    assert summary["installed_version"] == "5.3.1"
    event, = summary["events"]
    assert event["level"] is None and event["version"] == "5.3.0"
    assert event["line"] == 6 and Path(event["file"]) == log
    assert event["upload"]["serial"] == "42" and event["upload"]["target"] == "V1.2"
    assert "256 KiB before erase" in event["advice"]
    matched, = report(runner, "logs", "--errors", "--contains", "BOOTLOADER", "--context", "1")["events"]
    assert [entry["line"] for entry in matched["context"]] == [5]
    with log.open("a") as stream:
        stream.write(
            '[2026-12-21T14:33:19.000Z] [Main]     Firmware upload failed Unexpected ROM bootloader identity\n'
        )
    assert "256 KiB" not in report(runner, "diagnose", "--limit", "1")["events"][0]["advice"]


def test_structured_events_and_rotated_files(tmp_path, runner):
    folder = tmp_path / "export"
    folder.mkdir()
    (folder / "main-2026-12-21.log").write_text(
        '[2026-12-21T14:35:10.000Z] [info] [electron 5.3.1 pid=8] [Main]     Error dictionary loaded\n'
        '[2026-12-21T14:35:11.000Z] [error] [electron 5.3.1 pid=8] [Main]     [FirmwareUpload] '
        '{"session":2,"serial":"42","event":"failed","reason":"ROM mismatch"}\n'
    )
    (folder / "main-2026-12-21.1.log").write_text(
        '[2026-12-21T14:34:10.000Z] [warning] [node unknown pid=7] [Renderer] EBUSY\n'
    )
    args = ["--dir", str(folder)]
    assert [e["level"] for e in report(runner, "logs", *args)["events"]] == ["warning", "info", "error"]
    warning, failure = report(runner, "diagnose", *args)["events"]
    assert "owns the port" in warning["advice"]
    assert failure["pid"] == 8 and failure["upload"]["session"] == 2
    assert report(runner, "logs", *args, "--errors", "--limit", "1")["events"][0]["level"] == "error"
    assert not report(runner, "logs", *args, "--errors", "--contains", "dictionary")["events"]


def test_empty_logs_and_invalid_option(runner):
    assert report(runner, "diagnose")["files"] == 0
    assert "No main-" in runner.invoke(cli, ["control", "logs"]).stdout
    result = runner.invoke(cli, ["control", "logs", "--json", "--context", "-1"])
    assert result.exit_code == 2 and not result.stdout
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"


def test_incomplete_event_and_terminal_control_characters(runner, tmp_path):
    (tmp_path / "main-test.log").write_bytes(
        b'[2026-12-21T14:35:11.000Z] [error] [node 5.3.1 pid=8] [Main]     [FirmwareUpload] {"bad":\x1b[2J\xff'
    )
    assert report(runner, "diagnose")["events"][0]["upload"] == {}
    result = runner.invoke(cli, ["control", "logs"], color=True)
    assert result.exit_code == 0 and "\x1b" not in result.stdout


def test_summary_omits_only_duplicate_notifications(tmp_path, runner):
    messages = [
        "[Main]     fetch failed for remote",
        "[Main]     [Notifications] Queued toast until device manager is ready: fetch failed for remote",
        "[Main]     [Notifications] Sending queued toast to device manager: fetch failed for remote",
        "[Renderer] Notification toast received fetch failed for remote",
        "[Main]     fetch failed for remote",
        "[Renderer] Notification toast received fetch failed for another server",
    ]
    (tmp_path / "main-test.log").write_text("".join(
        f"[2026-12-21T14:35:10.00{i}Z] {message}\n" for i, message in enumerate(messages)
    ))
    summary = report(runner, "diagnose")["events"]
    assert [entry["line"] for entry in summary] == [1, 5, 6]
    assert [entry["line"] for entry in summary[1]["context"]] == [1]
    assert len(report(runner, "logs", "--errors")["events"]) == 6


@pytest.mark.parametrize(("cause", "advice"), [
    ("ENOTFOUND", "Name resolution"),
    ("EAI_AGAIN", "Name resolution"),
    ("ECONNREFUSED", "refused"),
    ("ETIMEDOUT", "timed out"),
    ("UND_ERR_CONNECT_TIMEOUT", "timed out"),
    ("cleanup could not be verified | caused by Error: EACCES", "device state is uncertain"),
])
def test_explain_nested_failures(tmp_path, runner, cause, advice):
    (tmp_path / "main-test.log").write_text(
        f"[2026-12-21T14:35:10.000Z] [error] [node 5.3.1 pid=1] [Main]     Failed | caused by Error: {cause}\n"
    )
    event, = report(runner, "diagnose")["events"]
    assert advice in event["advice"]
