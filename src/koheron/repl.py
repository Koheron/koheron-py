"""Shared styling, history, completion, and connection helpers for Connect and Live."""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory, History, InMemoryHistory
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style

from .controller import CommandInfo, KoheronController
from .repl_edit import is_boolean

RESET = "\033[0m"
# Colors sampled from the reference terminal screenshots.
ACCENT = "#6193e4"
MUTED = "#a6a6a6"
INPUT_BACKGROUND = "#48273e"
SELECTED_BACKGROUND = "#513147"
WARNING = "#f9ca89"
CONTROL_TIMEOUT = 1.0
WINDOWS_SERIAL_PORT = re.compile(r"^(?:\\\\\.\\)?COM[1-9]\d*$", re.IGNORECASE)

_NEUTRAL_STYLES = {
    "connect-text": "fg:default",
    "connect-border": "",
    "connect-frame frame.label": "bold",
    "connect-frame frame.border": "",
    "status-accent": "",
    "composer": "",
    "placeholder": "dim",
    "selection": "reverse bold",
    "hint": "dim",
    "heading": "bold",
    "brand": "bold",
    "value": "bold",
    "live-error": "bold",
    "live-row-alt": "",
    "live-border": "",
    "live-terminal": "",
    "live-terminal-border": "",
    "dialog": "bg:default fg:default",
    "dialog.body": "bg:default fg:default",
    "dialog frame.label": "fg:default bold",
    "dialog.body text-area": "bg:default fg:default",
    "dialog.body text-area last-line": "nounderline",
    "button.focused": "reverse bold",
    "field-selected": "reverse",
    "live-toggle-on": "reverse bold",
    "live-toggle-off": "bold",
    "live-digit": "reverse bold",
    "completion-menu.completion": "bg:default fg:default",
    "completion-menu.completion.current": "bg:default fg:default reverse bold",
    "completion-menu.meta.completion": "bg:default fg:default dim",
    "completion-menu.meta.completion.current": "bg:default fg:default reverse nodim",
    "scrollbar.background": "bg:default",
    "scrollbar.button": "reverse",
}
PROMPT_STYLE = Style.from_dict({
    **_NEUTRAL_STYLES,
    "connect-text": "#ffffff",
    "connect-border": "#76566b",
    "connect-frame frame.label": "#ffffff bold",
    "connect-frame frame.border": "#76566b",
    "composer": f"bg:{INPUT_BACKGROUND} #ffffff",
    "placeholder": f"{MUTED} nodim",
    "hint": f"{MUTED} nodim",
    "status-accent": ACCENT,
    "live-error": "ansired bold",
    "live-row-alt": "bg:#3b172f",
    "live-border": "#76566b",
    "live-terminal": "bg:#39142e",
    "live-terminal-border": "#a48698",
    "dialog": "bg:#39142e #ffffff",
    "dialog.body": "bg:#39142e #ffffff",
    "dialog frame.label": "#ffffff bold",
    "dialog.body text-area": f"bg:{INPUT_BACKGROUND} #ffffff",
    "dialog.body text-area last-line": "nounderline",
    "button.focused": f"bg:{SELECTED_BACKGROUND} #ffffff bold noreverse",
    "field-selected": f"bg:{SELECTED_BACKGROUND} #ffffff noreverse",
    "live-toggle-on": "bg:#355887 #ffffff bold noreverse",
    "live-toggle-off": "bg:#513147 #ddd0da bold",
    "live-digit": f"bg:{ACCENT} #300a24 bold noreverse",
    "selection": f"bg:{SELECTED_BACKGROUND} {ACCENT} bold noreverse",
    "completion-menu.completion.current": f"bg:{SELECTED_BACKGROUND} {ACCENT} bold noreverse",
    "completion-menu.meta.completion": f"bg:default {MUTED} nodim",
    "completion-menu.meta.completion.current": f"bg:{SELECTED_BACKGROUND} #ffffff nodim noreverse",
    "scrollbar.button": f"bg:{MUTED} fg:default noreverse",
})
PLAIN_PROMPT_STYLE = Style.from_dict(_NEUTRAL_STYLES)


def _prompt_style() -> Style:
    return PLAIN_PROMPT_STYLE if os.environ.get("NO_COLOR") else PROMPT_STYLE


def _prompt_color_depth() -> ColorDepth | None:
    override = ColorDepth.from_env()
    if override is not None:
        return override
    if os.environ.get("COLORTERM", "").lower() in {"truecolor", "24bit"}:
        return ColorDepth.TRUE_COLOR
    return None


def _color(code: str, value: object) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return str(value)
    if code.startswith("#"):
        red, green, blue = (int(code[index:index + 2], 16) for index in (1, 3, 5))
        code = f"\033[38;2;{red};{green};{blue}m"
    return f"{code}{value}{RESET}"


def _history_path(scope: str | None = None) -> Path | None:
    override = os.environ.get("KOHERON_REPL_HISTORY")
    if override is not None:
        path = Path(override).expanduser() if override else None
    else:
        if sys.platform == "win32":
            root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        else:
            root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        path = root / "koheron" / "repl_history"
    return path.with_name(f"{path.name}.{scope}") if path is not None and scope is not None else path


class _ReplHistory(FileHistory):
    """Keep the prompt usable if history storage becomes unavailable."""

    def __init__(self, filename: Path) -> None:
        super().__init__(filename)
        self._failed = False

    def _disable(self, error: OSError) -> None:
        if not self._failed:
            print(_color(WARNING, f"History unavailable; using session history: {error}"))
        self._failed = True

    def load_history_strings(self) -> Iterable[str]:
        try:
            yield from super().load_history_strings()
        except OSError as exc:
            self._disable(exc)

    def store_string(self, string: str) -> None:
        if not self._failed:
            try:
                super().store_string(string)
            except OSError as exc:
                self._disable(exc)


def _history(scope: str | None = None) -> History:
    path = _history_path(scope)
    if path is None:
        return InMemoryHistory()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        os.close(descriptor)
    except OSError as exc:
        print(_color(WARNING, f"History unavailable; using session history: {exc}"))
        return InMemoryHistory()
    return _ReplHistory(path)


class _BoardCompleter(Completer):
    """Complete from the current public metadata without issuing queries."""

    def __init__(self, ctl: KoheronController) -> None:
        self.commands = {name: ctl.command_info(name) for name in ctl.commands()}
        self.booleans = {name for name, info in self.commands.items() if is_boolean(info)}

    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterable[Completion]:
        text = document.text_before_cursor
        match = re.search(r"\S*$", text)
        prefix = match.group() if match is not None else ""
        preceding = text[:len(text) - len(prefix)].split()
        candidates: dict[str, str] = {}
        if not preceding:
            candidates.update({name: self._label(info) for name, info in self.commands.items()})
        else:
            name = preceding[0]
            info = self.commands.get(name)
            if info and len(preceding) == 1 and name in self.booleans and info.readable and info.writable:
                candidates.update({value: "Boolean value" for value in ("0", "1")})
        suffix_match = re.match(r"\S*", document.text_after_cursor)
        suffix = suffix_match.group() if suffix_match is not None else ""
        for name, label in sorted(candidates.items()):
            if name.startswith(prefix) and (not suffix or name.endswith(suffix)):
                replacement = name[:-len(suffix)] if suffix else name
                yield Completion(replacement, start_position=-len(prefix), display=name, display_meta=label)

    @staticmethod
    def _label(info: CommandInfo) -> str:
        description = info.description or info.command
        if info.unit:
            description += f" [{info.unit}]"
        return description


def _serial(value: object) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    return value[2:] if value[:2].casefold() == "sn" else value


def _is_direct_port(value: str) -> bool:
    return value.startswith("/") or WINDOWS_SERIAL_PORT.fullmatch(value) is not None


def _device_name(device: dict) -> str:
    return str(device.get("boardName") or device.get("board_name")
               or device.get("boardType") or device.get("board_type") or "Unknown board")


def _device_connection(device: dict) -> tuple[str, object | None]:
    connection = device.get("com") or {}
    legacy_path = connection if isinstance(connection, str) else None
    if not isinstance(connection, dict):
        connection = {}
    path = legacy_path or connection.get("path") or connection.get("kind") or "Control server"
    baudrate = (
        device.get("baudRate")
        or device.get("baudrate")
        or connection.get("baudRate")
        or connection.get("baudrate")
    )
    # JSON producers may encode an integer baud rate as a floating-point number.
    if isinstance(baudrate, float) and baudrate.is_integer():
        baudrate = int(baudrate)
    return str(path), baudrate


def _baudrate(value: object | None, default: int = 115200) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("baud rate must be a positive integer")
    try:
        baudrate = int(value)
    except ValueError as exc:
        raise ValueError("baud rate must be a positive integer") from exc
    if baudrate <= 0:
        raise ValueError("baud rate must be a positive integer")
    return baudrate


def _all_devices(payload: dict) -> list[dict]:
    devices: list[dict] = []
    seen: set[str] = set()
    for key in ("activeDevices", "inactiveDevices"):
        values = payload.get(key)
        if not isinstance(values, list):
            continue
        for device in values:
            if not isinstance(device, dict):
                continue
            serial = _serial(device.get("serial"))
            identity = serial or repr(sorted(device.items()))
            if identity not in seen:
                devices.append(device)
                seen.add(identity)
    return devices


def _control_devices(host: str, port: int) -> list[dict]:
    from .controller import ControlClient

    try:
        with ControlClient(host=host, http_port=port, timeout=CONTROL_TIMEOUT) as client:
            payload = client.list_devices()
    except Exception:
        return []
    return _all_devices(payload)


def _close_controller(controller: Any) -> None:
    try:
        controller.close()
    except Exception as exc:
        print(_color(WARNING, f"Warning: unable to close the controller cleanly: {exc}"))


def _checked_controller(*args: Any, expected_serial: str | None = None, **kwargs: Any) -> KoheronController:
    from .controller import KoheronController

    ctl = KoheronController(*args, **kwargs)
    try:
        if expected_serial is not None:
            ctl.require_serial(expected_serial)
    except BaseException:
        _close_controller(ctl)
        raise
    return ctl


def _parse_input(line: str) -> list[str]:
    try:
        return shlex.split(line)
    except ValueError as exc:
        raise ValueError(f"{exc}. Close matching quotes and use two backslashes for a literal backslash.") from exc
