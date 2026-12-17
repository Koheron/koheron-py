"""Board state, fault tracking, and fixed-width Live presentation."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth

from .controller import ControlServerTransport, KoheronController
from .controller.api import CommandInfo
from .controller.error_codes import _fault_bits
from .controller.firmware import FirmwareInfo
from .repl import _history
from .repl_edit import digit_places, editable, is_boolean
from .repl_record import SessionRecorder, default_record_path
from .repl_remote import RemoteStatus

_INTEGER_WIDTH = 7
_FRACTION_WIDTH = 9
_VALUE_WIDTH = _INTEGER_WIDTH + 1 + _FRACTION_WIDTH + 5  # Room for an exponent.
_DESCRIPTION_COLUMN = 2 + 12 + 1 + _VALUE_WIDTH + 1 + 6 + 2
_SCROLLBACK_LINES = 2000
_FAULT_HISTORY_LIMIT = 64


def _clip(text: str, width: int) -> str:
    if get_cwidth(text) <= width:
        return text
    if width <= 0:
        return ""
    result: list[str] = []
    used = 0
    for char in text:
        char_width = get_cwidth(char)
        if used + char_width >= width:
            break
        result.append(char)
        used += char_width
    return "".join(result) + "…"


def _needs_scientific(value: float, decimals: int) -> bool:
    if not math.isfinite(value) or value == 0:
        return False
    fixed = f"{value:.{decimals}f}"
    return len(fixed.partition(".")[0]) > _INTEGER_WIDTH or float(fixed) == 0


def _number(value: float, decimals: int, *, scientific: bool) -> str:
    """Keep the decimal point and units fixed for either explicit display format."""
    if not math.isfinite(value):
        return "Unavailable".ljust(_VALUE_WIDTH)
    value = value or 0.0  # Avoid flickering between positive and negative zero.
    if scientific:
        mantissa, exponent = f"{value:.{decimals}e}".split("e")
        integer, fraction = mantissa.split(".")
        fractional_text = f"{fraction}e{exponent}"
    else:
        integer, fractional_text = f"{value:.{decimals}f}".split(".")
    return f"{integer:>{_INTEGER_WIDTH}}.{fractional_text:<{_VALUE_WIDTH - _INTEGER_WIDTH - 1}}"


@dataclass(frozen=True)
class FaultEvent:
    bit: int
    name: str
    change: str
    observed_at: datetime

    def line(self, *, compact: bool = False) -> str:
        stamp = self.observed_at.strftime("%H:%M:%S" if compact else "%Y-%m-%d %H:%M:%S")
        return f"{stamp}  {self.change:<7} {self.name}"


@dataclass
class LiveStatus:
    controller: KoheronController
    metadata: dict[str, CommandInfo] = field(init=False)
    values: dict[str, Any] = field(default_factory=dict)
    fault_mask: int | None = None
    active_faults: dict[int, FaultEvent] = field(default_factory=dict)
    fault_history: deque[FaultEvent] = field(default_factory=lambda: deque(maxlen=_FAULT_HISTORY_LIMIT))
    samples: int = 0
    crc_recoveries: int = 0
    updated: float | None = None
    latency: float = 0
    error: str = ""
    paused: bool = False
    offset: int = 0
    decimals: int = 6
    scientific_fields: set[str] = field(default_factory=set)
    command_running: bool = False
    recorder: SessionRecorder | None = None
    terminal_lines: deque[str] = field(default_factory=lambda: deque(maxlen=_SCROLLBACK_LINES))
    terminal_text: str = ""
    return_after_command: bool = False
    interval: float = 0.05
    draft: str = ""
    history: History = field(default_factory=lambda: _history("terminal"))
    binary_supported: bool = field(init=False)
    editing_fields: bool = False
    edit_name: str | None = None
    edit_place: int = 0
    edit_exponent: int | None = None
    control_pending: str | None = None
    control_message: str = ""
    mouse_press: tuple[str, int, int] | None = None
    pending_operation: tuple[Callable[[], Any], Callable[[Any, Exception | None], None]] | None = None
    _remote: RemoteStatus | None = field(default=None, init=False, repr=False)

    @property
    def busy(self) -> bool:
        return self.command_running or self.pending_operation is not None

    def __post_init__(self) -> None:
        version = FirmwareInfo(None, self.controller.actual_model, "", self.controller.actual_version).major_version
        self.binary_supported = version is not None and version >= 1
        self.metadata = {name: self.controller.command_info(name) for name in self.controller.commands()}
        if self.shared_acquisition:
            self.binary_supported = True

    @property
    def shared_acquisition(self) -> bool:
        return isinstance(self.controller._transport, ControlServerTransport)

    def close_readings(self) -> None:
        remote, self._remote = self._remote, None
        if remote is not None:
            try:
                remote.close()
            except Exception as exc:
                self.error = f"Control status cleanup failed: {exc}"
                self.record_event("error", source="subscription", message=self.error)

    def read(self, *, fresh: bool = False) -> tuple[dict[str, Any], float]:
        started = time.monotonic()
        transport = self.controller._transport
        if isinstance(transport, ControlServerTransport):
            if self._remote is None:
                self._remote = RemoteStatus(transport, self.metadata)
            return self._remote.read(fresh=fresh), time.monotonic() - started
        snapshot: Any = self.controller.delta_status()
        values = {name: value for name, value in snapshot._asdict().items()
                  if name != "crc16" and name in self.metadata and self.metadata[name].readable}
        if not values:
            raise ValueError("No public fields in the current status mask. Press F4 or use /fields to choose readings.")
        return values, time.monotonic() - started

    def _fault_name(self, bit: int) -> str:
        return self.controller.error_names.get(bit, f"Unknown fault bit {bit}")

    def _observe_faults(self, values: dict[str, Any], observed_at: datetime | None) -> list[FaultEvent]:
        mask = values.get("err")
        if not isinstance(mask, int) or isinstance(mask, bool) or mask < 0:
            # A missing field means the status mask changed, not that faults cleared.
            self.fault_mask = None
            self.active_faults.clear()
            return []
        previous = self.fault_mask
        raised = mask if previous is None else mask & ~previous
        cleared = 0 if previous is None else previous & ~mask
        if not (raised or cleared):
            self.fault_mask = mask
            return []
        event_time = observed_at or datetime.now().astimezone()
        changes: list[FaultEvent] = []
        for bit in _fault_bits(raised):
            event = FaultEvent(bit, self._fault_name(bit), "SEEN" if previous is None else "RAISED", event_time)
            self.active_faults[bit] = event
            self.fault_history.append(event)
            changes.append(event)
        for bit in _fault_bits(cleared):
            event = FaultEvent(bit, self._fault_name(bit), "CLEARED", event_time)
            self.active_faults.pop(bit, None)
            self.fault_history.append(event)
            changes.append(event)
        self.fault_mask = mask
        return changes

    def accept(self, values: dict[str, Any], latency: float, *, observed_at: datetime | None = None,
               source: str = "poll", crc_recovered: bool = False) -> None:
        faults = self._observe_faults(values, observed_at)
        self.values = values
        self.samples += 1
        self.updated = time.monotonic()
        self.latency = latency
        if self.error:
            self.control_message = ""
        self.error = ""
        if source == "poll" and self.shared_acquisition:
            source = "subscription"
        self.record_event("status", source=source, values=values, latency_s=latency,
                          crc_recovered=crc_recovered)
        for event in faults:
            self.record_event("fault", bit=event.bit, name=event.name, change=event.change,
                              observed_at=event.observed_at.isoformat())

    def start_recording(self, path: str | Path | None = None, *, serial: str | None = None,
                        target: str | None = None) -> Path:
        if self.recorder is not None:
            raise ValueError(f"Already recording to {self.recorder.path}. Use /record stop first.")
        path = Path(path) if path is not None else default_record_path(self.controller.actual_model, serial)
        try:
            self.recorder = SessionRecorder(path, model=self.controller.actual_model, serial=serial,
                                            firmware_version=self.controller.actual_version, target=target)
        except FileExistsError as exc:
            raise ValueError(f"Record already exists: {path}. Choose a new path.") from exc
        return self.recorder.path

    def stop_recording(self) -> Path | None:
        recorder, self.recorder = self.recorder, None
        if recorder is None:
            return None
        try:
            recorder.close()
        except OSError as exc:
            self.append_terminal(f"Recording ended with a file error: {exc}")
            return None
        return recorder.path

    def _record_failed(self, recorder: SessionRecorder, error: Exception) -> None:
        self.recorder = None
        try:
            recorder.abort()
        except OSError:
            pass
        self.append_terminal(f"Recording stopped after a file error: {error}")

    def record_event(self, event: str, **fields: Any) -> None:
        recorder = self.recorder
        if recorder is None:
            return
        try:
            recorder.write(event, **fields)
        except (OSError, TypeError, ValueError) as exc:
            self._record_failed(recorder, exc)

    def record_command(self, source: str, **fields: Any) -> int | None:
        recorder = self.recorder
        if recorder is None:
            return None
        try:
            return recorder.command(source, **fields)
        except (OSError, TypeError, ValueError) as exc:
            self._record_failed(recorder, exc)
            return None

    def fault_summary(self) -> str:
        if not self.binary_supported:
            return "V0 · use native err"
        if self.fault_mask is None:
            if not self.values:
                return "waiting for status"
            return "add err with F4" if "err" in self.metadata else "err unavailable"
        state = "last known" if self.error or self.paused else "active"
        return f"{len(self.active_faults)} {state} · /faults history · host time"

    def _fault_tracking_hint(self) -> str:
        if not self.values:
            return "Waiting for the first status snapshot."
        if "err" not in self.metadata:
            return "This firmware does not expose err in live status."
        return "Select err with F4 to watch faults."

    def fault_rows(self, columns: int, height: int) -> FormattedText:
        if not self.binary_supported:
            return FormattedText([("class:hint", "  Use the native err command on V0 firmware.")])
        active = sorted(self.active_faults.values(), key=lambda event: event.observed_at, reverse=True)
        recent = [event for event in reversed(self.fault_history)
                  if self.active_faults.get(event.bit) is not event]
        events = (active + recent)[:max(1, height)]
        if not events:
            message = self._fault_tracking_hint() if self.fault_mask is None else "No faults observed."
            return FormattedText([("class:hint", "  " + _clip(message, max(1, columns - 2)))])
        fragments: list[tuple[str, str]] = []
        for event in events:
            active_now = self.fault_mask is not None and self.active_faults.get(event.bit) is event
            style = "class:live-error" if active_now and not self.error and not self.paused else "class:hint"
            marker = "●" if active_now else "○"
            fragments.append((style, _clip(f"  {marker} {event.line(compact=columns < 70)}", columns) + "\n"))
        return FormattedText(fragments)

    def fault_history_text(self) -> str:
        if not self.binary_supported:
            return "V0 firmware: use the native err command to read the current fault mask."
        if not self.fault_history:
            return (self._fault_tracking_hint() if self.fault_mask is None
                    else "No faults observed in this session.")
        if self.fault_mask is None:
            lines = ["Fault observations (host local time; tracking unavailable):",
                     "err is not in the current status snapshot."]
        else:
            qualifier = "last observed active" if self.error or self.paused else "active"
            lines = [f"Fault observations (host local time; {len(self.active_faults)} {qualifier}):"]
        lines.extend("  " + event.line() for event in reversed(self.fault_history))
        return "\n".join(lines)

    def append_terminal(self, text: str) -> None:
        self.terminal_lines.extend("  " + line for line in text.replace("\r\n", "\n").split("\n"))
        self.terminal_text = "\n".join(self.terminal_lines)

    def formatted_value(self, name: str) -> str:
        info, value = self.metadata[name], self.values[name]
        if value is None:
            return "Unavailable".ljust(_VALUE_WIDTH)
        if is_boolean(info):
            text = ("[ ON ▣]" if value else "[▣ OFF]") if editable(info) else ("● ON " if value else "○ OFF")
            if self.control_pending == name:
                text = "[  …  ]"
        elif info.format == "x" and isinstance(value, int):
            text = f"0x{value:X}"
        elif isinstance(value, float):
            if _needs_scientific(value, self.decimals):
                self.scientific_fields.add(name)
            text = _number(value, self.decimals, scientific=name in self.scientific_fields)
            if self.edit_name == name:
                mantissa, marker, exponent = text.partition("e")
                if marker:
                    if value != 0 or self.edit_exponent is None:
                        self.edit_exponent = int(exponent)
                    exponent = f"{self.edit_exponent:+03d}"
                whole, dot, fraction = mantissa.partition(".")
                digits = max(1, self.edit_place - ((self.edit_exponent or 0) if marker else 0) + 1)
                sign = "-" if whole.strip().startswith("-") else ""
                whole = sign + whole.strip().lstrip("-").zfill(min(digits, _INTEGER_WIDTH - len(sign)))
                text = (whole.rjust(_INTEGER_WIDTH) + dot + fraction.rstrip() + marker + exponent).ljust(_VALUE_WIDTH)
            return text
        else:
            text = str(value)
            if self.edit_name == name:
                sign = "-" if value < 0 else ""
                text = sign + text.lstrip("-").zfill(max(1, self.edit_place + 1))
        return _clip(text, _VALUE_WIDTH).rjust(_INTEGER_WIDTH).ljust(_VALUE_WIDTH)

    def rows(self, columns: int, height: int,
             activate: Callable[[str, int | None], None] | None = None) -> FormattedText:
        if not self.values:
            message = "Waiting for the first binary snapshot…" if self.binary_supported else (
                "Binary readings require V1 firmware. The native terminal is available below."
            )
            return FormattedText([("class:hint", "  " + _clip(message, max(1, columns - 2)))])
        names = list(self.values)
        count = max(1, height)
        self.offset = min(max(0, self.offset), max(0, len(names) - count))
        fragments: list[Any] = []
        for index, name in enumerate(names[self.offset:self.offset + count], start=self.offset):
            info, value = self.metadata[name], self.values[name]
            formatted = self.formatted_value(name)
            style = "class:live-error" if name == "err" and value else "class:value"
            if is_boolean(info):
                style = ("class:live-toggle-on" if value else "class:live-toggle-off") if editable(info) else (
                    "class:status-accent" if value else "class:hint"
                )
                if self.control_pending == name:
                    style = "class:live-toggle-off"
            if isinstance(value, float) and not math.isfinite(value):
                style = "class:live-error"
            if self.error:
                style = "class:hint"
            interactive = activate is not None and editable(info) and isinstance(value, (int, float))
            marker = "›" if interactive else " "
            prefix = f"{marker} {_clip(name, 12):<12} "
            remaining = max(1, columns - get_cwidth(prefix))
            value_text = f"{formatted} {info.unit or '':<6}"
            background = "class:live-row-alt " if index % 2 else ""
            places = digit_places(formatted) if not is_boolean(info) else {}
            selected_column = None
            if self.edit_name == name and places:
                selected_column = min(places, key=lambda column: abs(places[column] - self.edit_place))
                self.edit_place = places[selected_column]

            def click(event: MouseEvent, field_name: str = name,
                      value_start: int = len(prefix), digits: dict[int, int] = places) -> None:
                if event.button != MouseButton.LEFT:
                    return
                position = (field_name, event.position.x, event.position.y)
                if event.event_type == MouseEventType.MOUSE_DOWN:
                    self.mouse_press = position
                elif event.event_type == MouseEventType.MOUSE_UP:
                    pressed, self.mouse_press = self.mouse_press, None
                    if pressed == position and activate is not None:
                        column = event.position.x - value_start
                        place = digits[min(digits, key=lambda index: abs(index - column))] if digits else None
                        # A click on the field name selects the units digit.
                        activate(field_name, place if column >= 0 else None)

            fragments.append((background.strip(), prefix, click) if interactive else (background.strip(), prefix))
            visible_value = _clip(value_text, remaining)
            for column, char in enumerate(visible_value):
                token = style if column < len(formatted.rstrip()) else ""
                if self.error:
                    token = "class:hint"
                if column == selected_column:
                    fragments.append(("[SetCursorPosition]", ""))
                    token = "class:live-digit"
                token = (background + token).strip()
                piece = (token, char, click) if interactive and column < _VALUE_WIDTH else (token, char)
                # Keep ordinary values in one span; only split around the selected digit/button.
                previous = fragments[-1]
                if (len(previous) == len(piece) and previous[0] == piece[0]
                        and (len(piece) == 2 or previous[2] is piece[2])):
                    fragments[-1] = (token, previous[1] + char, *piece[2:])
                else:
                    fragments.append(piece)
            used = len(prefix) + get_cwidth(visible_value)
            if columns >= _DESCRIPTION_COLUMN + 16:
                description = "  " + _clip(info.description or "", columns - _DESCRIPTION_COLUMN)
                fragments.append((background + "class:hint", description))
                used += get_cwidth(description)
            fragments.append((background.strip(), " " * max(0, columns - used)))
            fragments.append(("", "\n"))
        return FormattedText(fragments)
