"""Append-only JSON Lines records for interactive board sessions."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from .version import __version__


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


def default_record_path(model: str, serial: str | None) -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    identity = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{model}-SN{serial}" if serial else model)[:48]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    return root / "koheron" / "sessions" / f"{stamp}-{identity}-{uuid.uuid4().hex[:6]}.jsonl"


class SessionRecorder:
    """Write each accepted event immediately; never replace an existing record."""

    def __init__(self, path: Path, *, model: str, serial: str | None, firmware_version: str,
                 target: str | None = None) -> None:
        self.path = path.expanduser().absolute()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            self._stream: TextIO = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(descriptor)
            raise
        self._next_command_id = 1
        try:
            self.write("session_start", schema_version=1, library_version=__version__, identity={
                "model": model, "serial": serial, "firmware_version": firmware_version,
            }, target=target)
        except BaseException:
            self._stream.close()
            raise

    def write(self, event: str, **fields: Any) -> None:
        record = {"time": _timestamp(), "event": event, **_json_value(fields)}
        self._stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        self._stream.flush()

    def command(self, source: str, **fields: Any) -> int:
        command_id = self._next_command_id
        self._next_command_id += 1
        self.write("command", command_id=command_id, source=source, **fields)
        return command_id

    def close(self) -> None:
        if not self._stream.closed:
            try:
                self.write("session_end")
            finally:
                self._stream.close()

    def abort(self) -> None:
        """Stop after a write failure without appending to a possibly partial line."""
        self._stream.close()
