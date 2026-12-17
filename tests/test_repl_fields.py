import asyncio
import json
import struct
import threading

import pytest
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size
from serial_support import QuerySerial

import koheron.repl_live as live
from koheron.controller import KoheronController, TransportTimeoutError, UnsupportedFeatureError
from koheron.controller.status import crc16_ccitt
from koheron.repl_fields import StatusFields

pytestmark = pytest.mark.extended

FIELDS = [("unknown", "I", 42), ("rtact", "f", 9950.5), ("lason", "B", 1), ("tint", "f", 2.5)]


class MaskSerial(QuerySerial):
    def __init__(self):
        super().__init__({
            "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
            "help": "rtact r f\nlason rw u\ntint rw f", "errlist": "ERROR",
            "fmtlist": "\n".join(f"{name} {code}" for name, code, _ in FIELDS) + "\ncrc16 H",
        })
        self.mask = 7
        self.values = {name: value for name, _, value in FIELDS}
        self.write_failure = ""

    def reply(self, line):
        if line == "stmsk":
            return f"{self.mask:X}"
        if line.startswith("stmsk "):
            if self.write_failure != "reject":
                self.mask = int(line.split()[1], 16)
            if self.write_failure == "timeout":
                raise TransportTimeoutError("Lost reply")
            return ""
        if line.startswith(("lason ", "tint ")):
            name, value = line.split()
            self.values[name] = int(value) if name == "lason" else float(value)
            if self.write_failure == "timeout":
                raise TransportTimeoutError("Lost reply")
            return ""
        if not line.startswith("%"):
            return super().reply(line)
        body = struct.pack("<Q", self.mask) + b"".join(
            struct.pack("<" + code, self.values[name]) for index, (name, code, _) in enumerate(FIELDS)
            if self.mask & (1 << index)
        )
        return bytes([len(body) + 2]) + body + struct.pack("<H", crc16_ccitt(body))


@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    wire = MaskSerial()
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    yield ctl, wire, live.LiveStatus(ctl)
    ctl.close()


@pytest.mark.quick
def test_field_selection_uses_firmware_bit_order_and_preserves_unexposed_fields(connected):
    ctl, wire, state = connected
    model = StatusFields.read(ctl, state.metadata)
    assert list(model.choices) == ["rtact", "lason", "tint"]
    assert model.selected == {"rtact", "lason"}
    assert wire.sent_lines == ["fmtlist", "stmsk"]
    state.accept(*state.read())
    assert set(state.values) == {"rtact", "lason"}
    assert model.apply(ctl, {"tint"}) == 9  # Unknown bit 0 is retained, tint is bit 3.
    assert ctl._delta_metadata is None and ctl._delta_crc is None
    state.accept(*state.read())
    assert state.values == {"tint": 2.5}
    assert wire.sent_lines[-3:] == ["fmtlist", "stmsk", "%"]
    assert [line for line in wire.sent_lines if line.startswith("stmsk ")] == ["stmsk 9"]


def test_selection_merges_fresh_unexposed_bits_and_skips_unchanged_write(connected):
    ctl, wire, state = connected
    model = StatusFields.read(ctl, state.metadata)
    wire.mask = 6  # External client disabled the unexposed bit while editing.
    assert model.apply(ctl, {"tint"}) == 8
    wire.sent_lines.clear()
    assert model.apply(ctl, {"tint"}) == 8
    assert wire.sent_lines == ["fmtlist", "stmsk"]


@pytest.mark.parametrize("selection", [set(), {"unknown"}, {"not-a-field"}])
def test_empty_or_nonpublic_selection_never_writes(connected, selection):
    ctl, wire, state = connected
    model = StatusFields.read(ctl, state.metadata)
    wire.sent_lines.clear()
    with pytest.raises(ValueError, match="Select at least one"):
        model.apply(ctl, selection)
    assert wire.sent_lines == []


def test_schema_change_aborts_without_writing(connected):
    ctl, wire, state = connected
    model = StatusFields.read(ctl, state.metadata)
    wire.replies["fmtlist"] = "rtact f\ncrc16 H"
    wire.sent_lines.clear()
    with pytest.raises(ValueError, match="field list changed"):
        model.apply(ctl, {"rtact"})
    assert wire.sent_lines == ["fmtlist"]


@pytest.mark.parametrize("failure", ["timeout", "reject"])
def test_failed_write_is_not_retried_and_invalidates_delta_cache(connected, failure):
    ctl, wire, state = connected
    state.accept(*state.read())
    model = StatusFields.read(ctl, state.metadata)
    wire.write_failure = failure
    with pytest.raises(RuntimeError, match="not retried"):
        model.apply(ctl, {"tint"})
    assert [line for line in wire.sent_lines if line.startswith("stmsk ")] == ["stmsk 9"]
    assert ctl._delta_metadata is None and ctl._delta_cache is None and ctl._delta_crc is None
    assert wire.mask == (9 if failure == "timeout" else 7)


def test_zero_mask_can_be_repaired_and_v0_does_not_probe(connected):
    ctl, wire, state = connected
    wire.mask = 0
    model = StatusFields.read(ctl, state.metadata)
    assert model.selected == set()
    assert model.apply(ctl, {"rtact"}) == 2
    wire0 = QuerySerial({"IDN?": "Koheron,CTL200,00123,V0.19", "version": "V0.19"})
    with KoheronController(transport=wire0.transport) as ctl0:
        wire0.sent_lines.clear()
        with pytest.raises(UnsupportedFeatureError, match="V1"):
            StatusFields.read(ctl0, {})
        assert wire0.sent_lines == []


async def wait_until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 4)


@pytest.mark.parametrize("size", [Size(rows=30, columns=110), Size(rows=24, columns=48)])
@pytest.mark.parametrize("redraw_interval", [0, 0.2])
def test_keyboard_filter_toggle_apply_and_cancel(live_session, monkeypatch, connected, size, redraw_interval):
    ctl, wire, state = connected
    state.paused = True
    state.draft = "tint "
    selectors = []
    original_selector = live.FieldSelector

    def make_selector(*args):
        result = original_selector(*args)
        selectors.append(result)
        return result

    class Output(DummyOutput):
        def get_size(self):
            return size

    monkeypatch.setattr(live, "FieldSelector", make_selector)

    async def exercise(pipe, app):
        selector = selectors[0]
        pipe.send_text("\x1bOS")  # F4 retains the terminal draft.
        await wait_until(lambda: selector.model is not None and not selector.busy)
        assert state.editing_fields and selector.selected == {"rtact", "lason"}
        assert "unknown" not in selector.visible()
        await mouse_click(pipe, app, "rtact", checkbox=True)  # Checklist also supports the mouse.
        await wait_until(lambda: selector.selected == {"lason"})
        pipe.send_text("\x1b")  # Cancel: no mask write.
        await wait_until(lambda: not selector.open)
        assert app.current_buffer.text == "tint " and wire.mask == 7
        assert not any(line.startswith("stmsk ") for line in wire.sent_lines)
        # Reopen after the closed dialog has actually left the screen.
        await wait_until(lambda: selector.window not in app.layout.visible_windows)
        pipe.send_text("\x03/fields\r")
        await wait_until(lambda: selector.open and selector.model is not None and not selector.busy)
        # Tab cycles through All / None / Apply / Cancel and then the search input.
        pipe.send_text("\t\t\t\t\t")
        await wait_until(lambda: app.current_buffer.name == "status-field-search")
        pipe.send_text("\x1b[Z")  # Shift-Tab wraps back to Cancel.
        await wait_until(lambda: app.layout.current_control != selector.search.control)
        pipe.send_text("\t")
        await wait_until(lambda: app.layout.current_control == selector.search.control)
        pipe.send_text("integral")
        await wait_until(lambda: selector.visible() == ["tint"])
        pipe.send_text("\x1b[B ")
        await wait_until(lambda: "tint" in selector.selected)
        assert selector.selected == {"rtact", "lason", "tint"}  # Other choices survive filtering.
        pipe.send_text("\x13")  # Ctrl+S applies once and refreshes even while paused.
        await wait_until(lambda: not selector.open)
        assert state.paused and state.values["tint"] == 2.5 and not state.editing_fields
        assert wire.mask == 15
        assert [line for line in wire.sent_lines if line.startswith("stmsk ")] == ["stmsk F"]
        assert "Live fields updated" in state.terminal_text
        pipe.send_text("\x04")

    live_session(ctl, exercise, output=Output(), app_options={'min_redraw_interval': redraw_interval}, state=state)


def test_open_selector_waits_for_inflight_binary_read(live_session, monkeypatch, connected):
    ctl, wire, state = connected
    entered, release = threading.Event(), threading.Event()
    original = wire.transport.query_binary_delta

    def read(line, max_payload_size):
        entered.set()
        assert release.wait(4)
        return original(line, max_payload_size)

    monkeypatch.setattr(wire.transport, "query_binary_delta", read)

    async def exercise(pipe, app):
        try:
            await wait_until(entered.is_set)
            before = list(wire.sent_lines)
            pipe.send_text("\x1bOS")
            await wait_until(lambda: state.pending_operation is not None)
            assert wire.sent_lines == before  # No overlapping ASCII queries.
            release.set()
            await wait_until(lambda: not state.busy)
            state.paused = True
            pipe.send_text("\x1b")
            await wait_until(lambda: not state.editing_fields)
            pipe.send_text("\x04")
        finally:
            release.set()

    live_session(ctl, exercise, state=state)
    assert not any(line.startswith("stmsk ") for line in wire.sent_lines)


class LiveOutput(DummyOutput):
    def get_size(self):
        return Size(rows=30, columns=110)


async def mouse_click(pipe, app, field, *, button=0, drag=0, checkbox=False, column=22):
    def position():
        screen = app.renderer._last_screen
        if screen is None:
            return None
        for y, cells in screen.data_buffer.items():
            text = "".join(cells[x].char for x in range(app.output.get_size().columns))
            if f" {field} " in text and (not checkbox or "[✓]" in text or "[ ]" in text):
                x = text.index("[") + 2 if checkbox else column
                return x, y + 1
        return None

    # Model readiness can precede the redraw that installs mouse hit regions.
    await wait_until(lambda: position() is not None)
    x, y = position()
    pipe.send_text(f"\x1b[<{button};{x};{y}M\x1b[<{button};{x + drag};{y}m")


@pytest.mark.parametrize("failure", [False, True])
def test_mouse_boolean_toggle_is_single_shot_and_ignores_readonly_or_drag(live_session, connected, failure, tmp_path):
    ctl, wire, state = connected
    state.accept(*state.read())
    state.paused = True
    wire.sent_lines.clear()
    record_path = tmp_path / "switch.jsonl"
    state.start_recording(record_path, serial="00123")
    wire.write_failure = "timeout" if failure else ""

    async def exercise(pipe, app):
        await wait_until(lambda: app.renderer._last_screen is not None)
        await mouse_click(pipe, app, "rtact")
        await mouse_click(pipe, app, "lason", button=2)
        await mouse_click(pipe, app, "lason", drag=2)
        await asyncio.sleep(0.1)
        assert wire.sent_lines == []
        await mouse_click(pipe, app, "lason")
        await wait_until(lambda: "lason 0" in wire.sent_lines)
        await wait_until(lambda: not state.command_running)
        assert wire.sent_lines.count("lason 0") == 1
        if failure:
            assert state.error and "Not retried" in state.control_message and state.paused
            await mouse_click(pipe, app, "lason")
            await asyncio.sleep(0.1)
            assert wire.sent_lines.count("lason 0") == 1
        else:
            assert state.values["lason"] == 0 and not state.error
            assert state.terminal_text == ""
        assert state.terminal_text == ""  # Switch actions never write to the board terminal.
        pipe.send_text("\x04")

    live_session(ctl, exercise, output=LiveOutput(), state=state)
    state.stop_recording()
    events = [json.loads(line) for line in record_path.read_text().splitlines()]
    commands = [event for event in events if event["event"] == "command"]
    assert len(commands) == 1 and commands[0]["source"] == "control"
    assert commands[0]["name"] == "lason" and commands[0]["value"] is False
    if failure:
        assert any(event["event"] == "error" and event["source"] == "control" for event in events)
    else:
        assert any(event["event"] == "result" and event["command_id"] == commands[0]["command_id"]
                   for event in events)
        assert any(event["event"] == "status" and event["source"] == "readback" for event in events)


@pytest.mark.parametrize("size", [Size(rows=30, columns=110), Size(rows=24, columns=48)])
def test_numeric_edits_are_in_place_and_apply_immediately(live_session, connected, size):
    ctl, wire, state = connected
    wire.mask = 15
    state.accept(*state.read())
    state.paused = True
    state.draft = "lason "
    wire.sent_lines.clear()

    class Output(DummyOutput):
        def get_size(self):
            return size

    async def exercise(pipe, app):
        await wait_until(lambda: app.renderer._last_screen is not None)
        await mouse_click(pipe, app, "tint", column=25)  # Click the tenths digit directly.
        await wait_until(lambda: state.edit_name == "tint")
        assert state.edit_place == -1 and wire.sent_lines == []
        assert app.layout.current_control.__class__.__name__ == "FormattedTextControl"
        pipe.send_text("\x1b[A")
        await wait_until(lambda: "tint 2.600000" in wire.sent_lines and not state.command_running)
        assert state.values["tint"] == pytest.approx(2.6) and state.edit_name == "tint"
        assert state.edit_place == -1 and state.terminal_text == ""
        pipe.send_text("\x1b[C\x1b[B")  # Hundredths: step down, applied without Enter.
        await wait_until(lambda: "tint 2.590000" in wire.sent_lines and not state.command_running)
        assert state.edit_place == -2 and state.values["tint"] == pytest.approx(2.59)
        pipe.send_text("\x1b")
        await wait_until(lambda: app.current_buffer.name == "live-command")
        assert state.edit_name is None and app.current_buffer.text == "lason "
        assert state.values["tint"] == pytest.approx(2.59)  # Esc leaves; it does not revert a sent step.
        assert state.terminal_text == ""
        pipe.send_text("\x03\x04")

    live_session(ctl, exercise, output=Output(), state=state)


def test_inline_limits_busy_writes_and_readings_keep_running(live_session, monkeypatch, connected):
    ctl, wire, state = connected
    wire.mask = 15
    wire.values["tint"] = 0.0
    state.accept(*state.read())
    entered, release = threading.Event(), threading.Event()
    original = wire.transport.query

    def query(line):
        if line.startswith("tint "):
            entered.set()
            assert release.wait(4)
        return original(line)

    monkeypatch.setattr(wire.transport, "query", query)
    wire.sent_lines.clear()

    async def exercise(pipe, app):
        try:
            await wait_until(lambda: app.renderer._last_screen is not None)
            await mouse_click(pipe, app, "tint", column=25)
            await wait_until(lambda: state.edit_name == "tint")
            samples = state.samples
            await wait_until(lambda: state.samples > samples)  # Selection does not pause live readings.
            pipe.send_text("\x1b[B")
            await wait_until(lambda: "minimum" in state.control_message)
            assert not any(line.startswith("tint ") for line in wire.sent_lines)
            pipe.send_text("\x1b[A")
            await wait_until(entered.is_set)
            pipe.send_text("\x1b[A\x1b[A")
            await asyncio.sleep(0.1)
            assert state.control_pending == "tint"
            release.set()
            await wait_until(lambda: state.control_pending is None)
            assert [line for line in wire.sent_lines if line.startswith("tint ")] == ["tint 0.100000"]
            assert state.terminal_text == ""
            pipe.send_text("\t\x04")
        finally:
            release.set()

    live_session(ctl, exercise, output=LiveOutput(), state=state)


@pytest.mark.parametrize("before,after,place", [(9.99, 10.0, -2), (100.0, 0.0, 2), (1.25e-8, 0.0, -9)])
def test_inline_selection_survives_carry_and_zero_with_aligned_units(connected, before, after, place):
    _, _, state = connected
    state.values = {"tint": before}
    state.edit_name = "tint"
    state.edit_place = place
    first = "".join(text for _, text in state.rows(110, 10))
    state.values = {"tint": after}
    second = "".join(text for _, text in state.rows(110, 10))
    assert state.edit_place == place
    assert first.index(".") == second.index(".")
    assert first.index(" s ") == second.index(" s ")
    assert any(style == "class:live-digit" for style, _ in state.rows(110, 10))
