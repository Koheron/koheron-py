import json
import os
import re
from datetime import datetime

import pytest

from koheron.repl_record import SessionRecorder, default_record_path


def records(path):
    return [json.loads(line, parse_constant=lambda value: pytest.fail(f"invalid JSON constant: {value}"))
            for line in path.read_text(encoding="utf-8").splitlines()]


def test_record_is_timestamped_append_only_json_lines_and_never_overwrites(tmp_path):
    path = tmp_path / "runs" / "session.jsonl"
    writer = SessionRecorder(path, model="CTL200", serial="00123", firmware_version="V1.0",
                             target="/dev/ttyUSB0")
    writer.write("status", values={"rtact": 25.0, "missing": float("nan"),
                                   "limit": float("inf"), "negative": -float("inf")})
    command_id = writer.command("terminal", line="tint")
    writer.write("reply", command_id=command_id, source="terminal", text="2.5")
    writer.write("error", source="status", message="reply timed out")
    assert len(records(path)) == 5  # Each event is visible before close.
    writer.close()

    events = records(path)
    assert [event["event"] for event in events] == [
        "session_start", "status", "command", "reply", "error", "session_end",
    ]
    assert events[0]["identity"] == {"model": "CTL200", "serial": "00123", "firmware_version": "V1.0"}
    assert events[0]["schema_version"] == 1 and events[0]["library_version"]
    assert events[0]["target"] == "/dev/ttyUSB0"
    assert events[1]["values"] == {"rtact": 25.0, "missing": "NaN", "limit": "Infinity",
                                    "negative": "-Infinity"}
    assert events[2]["command_id"] == events[3]["command_id"] == 1
    assert all(datetime.fromisoformat(event["time"].replace("Z", "+00:00")).tzinfo is not None
               for event in events)
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        SessionRecorder(path, model="CTL200", serial=None, firmware_version="V0.19")
    assert path.read_bytes() == original


def test_default_path_uses_private_state_directory_and_timestamp(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = default_record_path("CTL200", "00123")
    assert path.parent == tmp_path / "koheron" / "sessions"
    assert re.fullmatch(r"\d{8}T\d{6}\.\d{6}Z-CTL200-SN00123-[0-9a-f]{6}\.jsonl", path.name)
    assert path != default_record_path("CTL200", "00123")
