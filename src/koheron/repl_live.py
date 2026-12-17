"""Binary status dashboard with a native, line-oriented board terminal."""

from __future__ import annotations

import asyncio
import math
import shlex
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import CompleteEvent, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_completions, has_focus
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import ConditionalKeyBindings, KeyBindings
from prompt_toolkit.layout import Float, FloatContainer, HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import AnyContainer, ConditionalContainer
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.margins import ConditionalMargin, ScrollbarMargin
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import BaseStyle
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea

from .controller import CommandValidationError, KoheronController, StatusCrcError
from .repl import _BoardCompleter
from .repl_edit import digit_places, editable, is_boolean, step_value
from .repl_fields import FieldSelector, StatusFields
from .repl_live_state import _DESCRIPTION_COLUMN, _INTEGER_WIDTH, _VALUE_WIDTH, LiveStatus, _clip

WORKSPACE_COMMANDS = {
    "/commands": "Show workspace commands",
    "/help": "Show workspace commands",
    "/connect": "Return to Connect; optional target: SN<serial> or PORT [MODEL] [BAUDRATE]",
    "/boards": "List open connections",
    "/switch": "Switch to a connected board: ID or SN<serial>",
    "/disconnect": "Close this board; keep other connections",
    "/exit": "Close all connections and exit",
    "/pause": "Pause binary readings; keep the terminal available",
    "/resume": "Resume or retry binary readings",
    "/rate": "Show or set the polling target in Hz (default 20)",
    "/precision": "Show or set decimal places: 6 or 9",
    "/clear": "Clear this board's terminal transcript",
    "/fields": "Choose live readings with a searchable checklist (F4)",
    "/faults": "Show active faults and recent changes with host observation times",
    "/record": "Start a JSONL record: /record [PATH]; /record stop ends it",
    "/edit": "Select an inline digit or toggle a switch: /edit FIELD",
}


def workspace_help() -> str:
    return "Workspace commands (local):\n" + "\n".join(
        f"{name:<13} {description}" for name, description in WORKSPACE_COMMANDS.items()
    ) + "\nNative commands go to the board: tint 2.5, tint."


class _TerminalCompleter(_BoardCompleter):
    def __init__(self, ctl: KoheronController, boards: dict[str, str] | None = None) -> None:
        super().__init__(ctl)
        self.boards = boards or {}

    def get_completions(self, document: Document, complete_event: CompleteEvent) -> Iterable[Completion]:
        if document.text.lstrip().startswith("/"):
            text = document.text_before_cursor.lstrip()
            command, separator, prefix = text.partition(" ")
            candidates = WORKSPACE_COMMANDS if not separator else {}
            if not separator:
                prefix = command
            elif command == "/switch":
                candidates = self.boards
            elif command == "/rate":
                candidates = {rate: f"{rate} Hz target" for rate in ("1", "2", "5", "10", "20")}
            elif command == "/edit":
                candidates = {name: self._label(info) for name, info in self.commands.items()
                              if editable(info)}
            elif command == "/precision":
                candidates = {digits: f"{digits} decimal places" for digits in ("6", "9")}
            for name, description in candidates.items():
                if name.startswith(prefix):
                    yield Completion(name, start_position=-len(prefix), display_meta=description)
            return
        yield from super().get_completions(document, complete_event)


async def _poll(
    app: Application[None], state: LiveStatus, executor: ThreadPoolExecutor, interval: float, wake: asyncio.Event,
) -> None:
    state.interval = interval

    def read_status() -> tuple[dict[str, Any], float, bool]:
        started = time.monotonic()
        try:
            values, latency = state.read()
            return values, latency, False
        except StatusCrcError:
            # delta_status() discards its cache on a CRC failure. One fresh
            # snapshot can recover a damaged frame without stopping Live.
            values, _ = state.read()
            return values, time.monotonic() - started, True

    while True:
        if state.pending_operation is not None:
            operation, done = state.pending_operation
            state.pending_operation = None
            state.command_running = True
            result, error = None, None
            try:
                result = await asyncio.get_running_loop().run_in_executor(executor, operation)
            except Exception as exc:
                error = exc
            finally:
                state.command_running = False
            done(result, error)
            app.invalidate()
            if state.return_after_command:
                app.exit()
                return
        if state.paused or state.editing_fields or not state.binary_supported:
            state.close_readings()
            await wake.wait()
            wake.clear()
            continue
        started = time.monotonic()
        try:
            values, latency, recovered = await asyncio.get_running_loop().run_in_executor(executor, read_status)
            if recovered:
                state.crc_recoveries += 1
                state.record_event("error", source="status", message="CRC mismatch recovered by fresh snapshot",
                                   recovered=True)
            state.accept(values, latency, crc_recovered=recovered)
        except Exception as exc:
            state.error = str(exc)
            if not state.shared_acquisition:
                state.paused = True
            state.record_event("error", source="status", message=str(exc))
        app.invalidate()
        # One request at a time; slow replies never create a polling backlog.
        try:
            await asyncio.wait_for(wake.wait(), timeout=max(0.005, state.interval - (time.monotonic() - started)))
            wake.clear()
        except asyncio.TimeoutError:
            pass


def run_live(
    controller: KoheronController, *, interval: float | None = None, serial: str | None = None,
    style: BaseStyle, color_depth: ColorDepth | None = None, state: LiveStatus | None = None,
    boards: dict[str, str] | None = None, active_board: str | None = None, target: str | None = None,
) -> str | None:
    interval = interval if interval is not None else state.interval if state is not None else 0.05
    if not math.isfinite(interval) or not 0.05 <= interval <= 60:
        raise ValueError("interval must be between 0.05 and 60 seconds")
    state = state if state is not None else LiveStatus(controller)
    state.interval = interval
    state.return_after_command = False
    action: str | None = None
    bindings = KeyBindings()
    wake = asyncio.Event()

    def close() -> None:
        if state.busy:
            state.return_after_command = True
        else:
            app.exit()

    def submit(buffer: Buffer) -> bool:
        if selector.open:
            return True
        line = buffer.text.strip()
        if state.busy:
            # Keep the next draft, but never queue repeated Enter presses as writes.
            return True
        state.append_terminal(">>" + line)
        if not line:
            return False
        if line.startswith("/"):
            nonlocal action
            try:
                parts = shlex.split(line)
                command, args = parts[0], parts[1:]
                if command != "/record":
                    state.record_event("action", source="workspace", line=line)
                if command not in WORKSPACE_COMMANDS:
                    raise ValueError("Unknown workspace command. Use /commands; native commands have no slash.")
                if command in {"/connect", "/switch", "/disconnect", "/exit"}:
                    if command == "/switch" and len(args) != 1:
                        raise ValueError("usage: /switch ID or SN<serial>")
                    if command in {"/disconnect", "/exit"} and args:
                        raise ValueError(f"usage: {command}")
                    action = line
                    close()
                elif command == "/edit":
                    if len(args) != 1:
                        raise ValueError("usage: /edit FIELD")
                    activate_value(args[0])
                elif command == "/record":
                    if len(args) > 1:
                        raise ValueError("usage: /record [PATH | stop]")
                    if args == ["stop"]:
                        was_recording = state.recorder is not None
                        path = state.stop_recording()
                        if path is not None:
                            state.append_terminal(f"Recording saved: {path}")
                        elif not was_recording:
                            state.append_terminal("No recording is active.")
                    elif state.recorder is not None:
                        state.append_terminal(f"Recording: {state.recorder.path} · /record stop to finish")
                    else:
                        path = state.start_recording(args[0] if args else None, serial=serial, target=target)
                        state.append_terminal(f"Recording: {path} · /record stop to finish")
                elif command in {"/rate", "/precision"}:
                    if len(args) > 1:
                        raise ValueError(f"usage: {command} [NUMBER]")
                    if command == "/rate":
                        rate = float(args[0]) if args else 1 / state.interval
                        if not math.isfinite(rate) or not 1 / 60 <= rate <= 20:
                            raise ValueError("rate must be between 0.016667 and 20 Hz")
                        state.interval = 1 / rate
                        state.append_terminal(f"Polling target: {rate:g} Hz")
                    else:
                        decimals = int(args[0]) if args else state.decimals
                        if decimals not in {6, 9}:
                            raise ValueError("precision must be 6 or 9 decimal places")
                        state.decimals = decimals
                        state.scientific_fields.clear()
                        state.append_terminal(f"Display: {decimals} decimal places (not sensor accuracy)")
                else:
                    if args:
                        raise ValueError(f"usage: {command}")
                    if command in {"/commands", "/help"}:
                        state.append_terminal(workspace_help())
                    elif command == "/boards":
                        state.append_terminal("\n".join(
                            f"{'●' if key == active_board else '○'} {key}  {label}"
                            for key, label in (boards or {}).items()
                        ) or "This board is connected.")
                    elif command == "/fields":
                        open_fields()
                    elif command == "/faults":
                        state.append_terminal(state.fault_history_text())
                    elif command == "/clear":
                        state.terminal_lines.clear()
                        state.terminal_text = ""
                    else:
                        state.paused = command == "/pause"
                wake.set()
            except (OSError, ValueError) as exc:
                state.append_terminal(str(exc))
                state.record_event("error", source="workspace", line=line, message=str(exc))
            return False
        command_id = state.record_command("terminal", line=line)

        def done(result: Any, error: Exception | None) -> None:
            if error is None:
                state.record_event("reply", command_id=command_id, source="terminal", text=result)
                output = result
            else:
                state.record_event("error", command_id=command_id, source="terminal", message=str(error),
                                   effect="unknown")
                output = f"[Transport error: {error}]\n[Command not retried; its effect may be unknown.]"
            if output:
                state.append_terminal(output)

        state.pending_operation = lambda: controller._controller.command(line), done
        wake.set()
        return False

    def terminal_height() -> int:
        return max(3, get_app().output.get_size().rows // 3 - 4)

    def content_width() -> int:
        return max(1, get_app().output.get_size().columns - 2)

    def output_height() -> int:
        width = max(1, content_width() - 1)
        lines = sum(max(1, math.ceil(get_cwidth(line) / width)) for line in state.terminal_lines)
        return min(lines, terminal_height() - 2)

    def prompt() -> FormattedText:
        return FormattedText([("class:status-accent", "  " if state.busy else "  >>")])

    command_line = TextArea(
        height=1, multiline=False, wrap_lines=False, prompt=prompt,
        read_only=Condition(lambda: selector.open),
        history=state.history, text=state.draft,
        completer=_TerminalCompleter(controller, boards), complete_while_typing=False, accept_handler=submit,
        name="live-command",
    )
    output = TextArea(
        height=output_height, dont_extend_height=True, read_only=True, wrap_lines=True, name="live-output",
    )
    output.window.right_margins = [ConditionalMargin(ScrollbarMargin(), filter=has_focus(output))]
    output.window.always_hide_cursor = Condition(lambda: True)
    input_focused = has_focus(command_line)

    @bindings.add("tab", filter=input_focused)
    def complete_command(event: Any) -> None:
        buffer = event.current_buffer
        if buffer.complete_state:
            buffer.complete_next()
        else:
            buffer.start_completion(insert_common_part=True)

    @bindings.add("s-tab", filter=input_focused)
    def complete_previous(event: Any) -> None:
        event.current_buffer.complete_previous()

    def focus_input() -> None:
        state.edit_name = None
        output.buffer.cursor_position = len(output.text)
        app.layout.focus(command_line)

    def queue_value(name: str, value: object) -> None:
        state.control_pending = name
        state.control_message = f"Applying {name}…"
        command_id = state.record_command("control", name=name, value=value)

        def operation() -> tuple[dict[str, Any], float]:
            controller.set(name, value)
            return state.read(fresh=True)

        def done(result: Any, error: Exception | None) -> None:
            state.control_pending = None
            if error is not None:
                state.control_message = f"{name}: {error} · Not retried; effect may be unknown."
                state.error = state.control_message
                state.paused = True
                state.record_event("error", source="control", command_id=command_id, name=name,
                                   message=str(error), effect="unknown")
                return
            state.record_event("result", source="control", command_id=command_id, ok=True)
            state.accept(*result, source="readback")
            state.control_message = ""

        state.pending_operation = operation, done
        wake.set()

    def activate_value(name: str, place: int | None = None) -> None:
        if state.busy or selector.open:
            return
        info = state.metadata.get(name)
        value = state.values.get(name)
        if info is None or not editable(info) or not isinstance(value, (int, float)):
            state.control_message = f"{name} is not an editable live field. Use F4 to choose readings."
            return
        if state.error or not math.isfinite(value):
            state.control_message = "Readings are stale or unavailable. Press F5 before editing."
            return
        state.control_message = ""
        if is_boolean(info):
            queue_value(name, not bool(value))
        else:
            formatted = state.formatted_value(name)
            places = digit_places(formatted)
            if not places:
                return
            state.edit_exponent = int(formatted.partition("e")[2]) if "e" in formatted else None
            state.edit_name = name
            state.edit_place = min(places.values(), key=lambda candidate: abs(candidate - (place or 0)))
            names = list(state.values)
            index = names.index(name)
            if index < state.offset or index >= state.offset + table_height():
                state.offset = index
            app.layout.focus(readings)

    readings = FormattedTextControl(
        lambda: state.rows(content_width(), table_height(), activate_value), focusable=True,
    )
    inline_focused = has_focus(readings)

    @bindings.add("left", filter=inline_focused)
    @bindings.add("right", filter=inline_focused)
    def select_digit(event: Any) -> None:
        name = state.edit_name
        if name not in state.values:
            return
        places = list(digit_places(state.formatted_value(name)).values())
        if not places:
            return
        index = min(range(len(places)), key=lambda i: abs(places[i] - state.edit_place))
        step = -1 if event.key_sequence[-1].key == "left" else 1
        state.edit_place = places[min(max(0, index + step), len(places) - 1)]

    @bindings.add("up", filter=inline_focused)
    @bindings.add("down", filter=inline_focused)
    def change_digit(event: Any) -> None:
        name = state.edit_name
        if name not in state.values or state.busy or state.error:
            return
        direction = 1 if event.key_sequence[-1].key == "up" else -1
        try:
            value = step_value(state.formatted_value(name), state.edit_place, direction)
            controller._format_value(state.metadata[name], value)
        except (ValueError, CommandValidationError) as exc:
            state.control_message = str(exc)
            return
        queue_value(name, value)

    @bindings.add("enter", filter=inline_focused)
    @bindings.add("tab", filter=inline_focused)
    @bindings.add("s-tab", filter=inline_focused)
    def finish_inline(event: Any) -> None:
        focus_input()

    def cancel_fields() -> None:
        if selector.busy:
            return
        selector.open = False
        state.editing_fields = False
        focus_input()
        wake.set()

    def apply_fields() -> None:
        if selector.busy or selector.model is None:
            return
        if not selector.selected:
            selector.message = "Select at least one field before applying."
            return
        model, selected = selector.model, set(selector.selected)
        command_id = state.record_command("fields", selected=sorted(selected))
        resume = not state.paused or bool(state.error)
        selector.busy = True
        selector.message = "Applying mask and reading a fresh snapshot…"

        def operation() -> tuple[int, tuple[dict[str, Any], float]]:
            mask = model.apply(controller, selected)
            return mask, state.read()

        def done(result: Any, error: Exception | None) -> None:
            selector.busy = False
            if error is not None:
                selector.model = None  # Reopen to read the actual mask before another attempt.
                selector.message = str(error)
                state.error = str(error)
                state.paused = True
                state.append_terminal(f"Fields: {error}")
                state.record_event("error", source="fields", command_id=command_id, message=str(error),
                                   effect="unknown")
                return
            mask, snapshot = result
            state.record_event("result", source="fields", command_id=command_id, ok=True, mask=mask)
            state.accept(*snapshot, source="readback")
            state.offset = 0
            state.paused = not resume
            state.append_terminal(f"Live fields updated · stmsk {mask:X} · {len(selected)} selected")
            cancel_fields()

        state.pending_operation = operation, done
        wake.set()

    selector: FieldSelector = FieldSelector(apply_fields, cancel_fields)

    def open_fields() -> None:
        if not state.binary_supported:
            state.append_terminal("Live field selection requires V1 binary status.")
            return
        if state.busy:
            state.append_terminal("Wait for the current board command to finish, then press F4.")
            return
        selector.open = True
        selector.busy = True
        selector.model = None
        selector.selected.clear()
        selector.message = "Reading the board's available fields and current mask…"
        state.editing_fields = True
        app.layout.focus(selector.search)

        def done(result: Any, error: Exception | None) -> None:
            selector.busy = False
            if error is not None:
                selector.message = str(error)
            else:
                selector.load(result)
                app.layout.focus(selector.control)

        state.pending_operation = lambda: StatusFields.read(controller, state.metadata), done
        wake.set()

    @bindings.add("f4")
    def configure_fields(event: Any) -> None:
        open_fields()

    @bindings.add("enter", filter=input_focused & has_completions)
    def accept_completion(event: Any) -> None:
        event.current_buffer.complete_state = None

    @bindings.add("escape")
    def escape(event: Any) -> None:
        if inline_focused():
            focus_input()
        elif event.current_buffer.complete_state:
            event.current_buffer.cancel_completion()
        elif not input_focused():
            focus_input()
        else:
            close()

    @bindings.add("c-c")
    def cancel(event: Any) -> None:
        if inline_focused():
            focus_input()
        elif command_line.text:
            command_line.buffer.reset()
            focus_input()
        else:
            close()

    @bindings.add("c-d", filter=input_focused & Condition(lambda: not command_line.text))
    def eof(event: Any) -> None:
        close()

    @bindings.add("f2")
    def pause(event: Any) -> None:
        state.paused = not state.paused
        state.record_event("action", source="key", key="F2", paused=state.paused)
        wake.set()

    @bindings.add("f5")
    def retry(event: Any) -> None:
        state.paused = False
        state.record_event("action", source="key", key="F5", paused=False)
        wake.set()

    @bindings.add("f3")
    def precision(event: Any) -> None:
        state.decimals = 9 if state.decimals == 6 else 6
        state.scientific_fields.clear()
        state.record_event("action", source="key", key="F3", decimals=state.decimals)

    @bindings.add("f6")
    def focus_output(event: Any) -> None:
        if not input_focused():
            focus_input()
        elif state.terminal_text:
            event.app.layout.focus(output)

    @bindings.add("pageup", filter=input_focused)
    def scrollback(event: Any) -> None:
        if state.terminal_text:
            event.app.layout.focus(output)
            output.buffer.cursor_up(count=max(1, output_height() - 1))

    @bindings.add("escape", "down")
    @bindings.add("escape", "pagedown")
    def down(event: Any) -> None:
        if inline_focused():
            focus_input()
        state.offset += max(1, table_height() - 1) if event.key_sequence[-1].key == "pagedown" else 1

    @bindings.add("escape", "up")
    @bindings.add("escape", "pageup")
    def up(event: Any) -> None:
        if inline_focused():
            focus_input()
        step = max(1, table_height() - 1) if event.key_sequence[-1].key == "pageup" else 1
        state.offset = max(0, state.offset - step)

    def fault_height() -> int:
        return 1 if app.output.get_size().rows < 26 else 2

    def table_height() -> int:
        fault_space = fault_height() + 2 if state.binary_supported else 0
        return max(1, app.output.get_size().rows - 11 - terminal_height() - fault_space)

    def header() -> FormattedText:
        columns = app.output.get_size().columns
        identity = controller.actual_model + (f" SN{serial}" if serial is not None else "")
        if active_board:
            identity = f"[{active_board}] " + identity
        details = f"  Binary delta · {1 / state.interval:g} Hz target · {state.samples:8d} samples"
        if not state.binary_supported:
            details = "  Native terminal · V0 firmware"
        if state.recorder is not None:
            details = "  ● REC · " + details.lstrip()
        if boards and len(boards) > 1:
            details += f" · {len(boards)} boards"
        if columns >= 100 and state.binary_supported:
            metric = "wait" if state.shared_acquisition else "read"
            details += f" · {state.latency * 1000:7.1f} ms/{metric}"
        return FormattedText([
            ("class:heading", "  Live view"),
            ("class:status-accent", "  " + _clip(identity, max(1, columns - 13)) + "\n"),
            ("class:hint", _clip(details, columns) + "\n"),
        ])

    def headings() -> str:
        columns = content_width()
        line = f"  {'FIELD':<12} {'VALUE':>{_INTEGER_WIDTH}}{'':{_VALUE_WIDTH - _INTEGER_WIDTH}} {'UNIT':<6}"
        if columns >= _DESCRIPTION_COLUMN + 16:
            line += "  DESCRIPTION"
        return _clip(line, columns)

    def reading_status() -> FormattedText:
        columns = content_width()
        status = "STALE" if state.error else "PAUSED" if state.paused else "LIVE"
        if state.editing_fields:
            status = "EDITING"
        if not state.binary_supported:
            status = "TERMINAL"
        age = "no samples yet" if state.updated is None else f"last sample {time.monotonic() - state.updated:7.1f}s ago"
        last = min(len(state.values), state.offset + table_height())
        first = state.offset + 1 if state.values else 0
        message = state.error or state.control_message or f"{age} · {first}–{last}/{len(state.values)} fields"
        if state.crc_recoveries and not state.error:
            message += f" · CRC recovered {state.crc_recoveries}×"
        return FormattedText([
            ("class:live-error" if state.error else "class:heading", f"  {status}  "),
            ("class:hint", _clip(message, max(1, columns - len(status) - 4))),
        ])

    def shortcuts() -> FormattedText:
        columns = app.output.get_size().columns
        keys = "  Esc connect · F4 fields · F2 pause · PgUp scrollback · /commands"
        if columns < 70:
            keys = "  Esc connect · F4 fields · /commands"
        if not input_focused():
            keys = "  ↑↓ / PgUp/PgDn scroll · F6 or Esc returns to >>"
        if selector.open:
            keys = "  Live fields · Space toggle · Ctrl+S apply · Esc cancel"
        elif inline_focused():
            keys = "  ←→ digit · ↑↓ applies immediately · Esc or Enter returns to terminal"
            if columns < 70:
                keys = "  ←→ digit · ↑↓ applies · Esc terminal"
        return FormattedText([("class:hint", _clip(keys, columns))])

    def panel(title: str, body: AnyContainer, *, terminal: bool = False,
              detail: Callable[[], str] | None = None) -> HSplit:
        border = "class:live-terminal-border" if terminal else "class:live-border"

        def top() -> FormattedText:
            width = get_app().output.get_size().columns
            subtitle = detail() if detail is not None else f"F4 fields · {state.decimals} decimals · F3"
            if terminal:
                subtitle = "Board commands · /commands for workspace" if input_focused() else "Scrollback · F6 to type"
                if inline_focused():
                    subtitle = "Esc returns to terminal"
                elif selector.open:
                    subtitle = "Field selection · Esc to return"
                if state.busy:
                    subtitle = "Waiting for board reply"
                if state.return_after_command:
                    subtitle = "Finishing command…"
            label = _clip(title, max(1, width - 6))
            subtitle = _clip(subtitle, max(0, width - get_cwidth(label) - 12))
            tail = f" {subtitle} " if subtitle else ""
            rule = "─" * max(0, width - get_cwidth(label) - get_cwidth(tail) - 5)
            return FormattedText([
                (border, "╭─ "), ("class:heading", label), (border, " " + rule),
                ("class:hint", tail), (border, "╮"),
            ])

        return HSplit([
            Window(FormattedTextControl(top), height=1, always_hide_cursor=True),
            VSplit([Window(width=1, char="│", style=border), body,
                    Window(width=1, char="│", style=border)]),
            VSplit([Window(width=1, char="╰", style=border), Window(char="─", style=border),
                    Window(width=1, char="╯", style=border)], height=1),
        ], style="class:live-terminal" if terminal else "")

    def update_output(app: Application[None]) -> None:
        if selector.open and not app.layout.has_focus(selector.dialog):
            app.layout.focus(selector.search if selector.busy else selector.control)
        elif state.edit_name is not None:
            if not inline_focused():
                state.edit_name = None
            elif state.edit_name not in state.values:
                focus_input()
            else:
                index = list(state.values).index(state.edit_name)
                state.offset = min(state.offset, index)
                state.offset = max(state.offset, index - table_height() + 1)
        if output.text != state.terminal_text:
            position = len(state.terminal_text) if input_focused() else min(
                output.buffer.cursor_position, len(state.terminal_text),
            )
            output.buffer.set_document(Document(state.terminal_text, position), bypass_readonly=True)

    app: Application[None] = Application(
        layout=Layout(FloatContainer(HSplit([
            Window(FormattedTextControl(header), height=2, always_hide_cursor=True),
            panel("Readings", HSplit([
                Window(FormattedTextControl(headings), height=1, style="class:hint"),
                Window(readings, wrap_lines=False, always_hide_cursor=True),
                Window(FormattedTextControl(reading_status), height=1),
            ])),
            ConditionalContainer(panel("Faults", Window(FormattedTextControl(
                lambda: state.fault_rows(content_width(), fault_height())),
                height=fault_height, wrap_lines=False, always_hide_cursor=True,
            ), detail=state.fault_summary), filter=Condition(lambda: state.binary_supported)),
            Window(height=1),
            panel("Terminal", HSplit([output, command_line, Window(), Window(height=1)],
                                     height=terminal_height), terminal=True),
            Window(height=1),
            Window(FormattedTextControl(shortcuts), height=1),
        ]), floats=[
            Float(xcursor=True, ycursor=True, content=CompletionsMenu(max_height=6)),
            Float(content=ConditionalContainer(selector.dialog, filter=Condition(lambda: selector.open))),
        ]),
                      focused_element=command_line),
        key_bindings=ConditionalKeyBindings(bindings, filter=Condition(lambda: not selector.open)),
        style=style, color_depth=color_depth,
        full_screen=True, refresh_interval=0.1, mouse_support=True,
        before_render=update_output,
    )
    # Wait for an in-flight read before returning the serial connection to the REPL.
    try:
        state.record_event("view_enter")
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="koheron-live") as executor:
            app.run(pre_run=lambda: app.create_background_task(_poll(app, state, executor, interval, wake)))
    finally:
        state.close_readings()
        state.record_event("view_leave")
        state.editing_fields = False
        state.edit_name = None
        state.control_pending = None
        state.mouse_press = None
        state.pending_operation = None
        state.draft = command_line.text
    return action
