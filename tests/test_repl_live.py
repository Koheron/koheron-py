import asyncio
import json
import re
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import datetime, timedelta

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import fragment_list_to_text
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.base import Size
from serial_support import QuerySerial

import koheron.repl as repl
import koheron.repl_live as live
from koheron.controller import KoheronController
from koheron.controller.status import crc16_ccitt
from koheron.repl_live_state import _SCROLLBACK_LINES

pytestmark = pytest.mark.extended


@pytest.fixture(autouse=True)
def session_history(monkeypatch):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")


def frame(resistance=9950.5):
    # Two public fields plus an unknown field: the UI must not expose the latter.
    body = struct.pack("<QfBI", 7, resistance, 1, 123)
    payload = body + struct.pack("<H", crc16_ccitt(body))
    return bytes([len(payload)]) + payload


@pytest.fixture
def connected():
    payload = frame()
    crc = struct.unpack("<H", payload[-2:])[0]
    delta = b"\x0a" + struct.pack("<QH", 0, crc)
    uart = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "rtact r f\nlason rw u", "errlist": "ERROR",
        "fmtlist": "rtact f\nlason B\nunknown I\ncrc16 H",
        "stmsk": "7", "%": payload, f"%{crc:04X}": delta,
    })
    ctl = KoheronController(transport=uart.transport)
    uart.sent_lines.clear()
    return ctl, uart


@pytest.mark.quick
def test_live_uses_binary_delta_and_public_metadata_without_writes(connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    assert wire.sent_lines == []
    for _ in range(2):
        state.accept(*state.read())
    assert state.values == {"rtact": 9950.5, "lason": 1}
    assert wire.sent_lines[:3] == ["fmtlist", "stmsk", "%"]
    assert all(command.startswith("%") for command in wire.sent_lines[3:])
    text = "".join(text for _, text in state.rows(110, 20))
    assert "9950.5" in text and "Ω" in text and "unknown" not in text and "crc16" not in text
    assert "\n".join(line for line in text.splitlines() if line).count("rtact") == 1


@pytest.mark.parametrize("product,gain_unit", [("CTL200", "V/°C"), ("HTC200", "A/°C"), ("TEC200", "V/°C")])
def test_live_displays_firmware_specific_units_from_binary_snapshots(product, gain_unit):
    names = ["kprop", "tint", "tder", "itec", "rtact", "tact"]
    body = struct.pack("<Q6f", 63, 0.25, 2.5, 0.125, 0.4, 10000, 25)
    payload = body + struct.pack("<H", crc16_ccitt(body))
    wire = QuerySerial({
        "IDN?": f"Koheron,{product},00123,V1.0", "version": "V1.0",
        "help": "\n".join(f"{name} r f" for name in names), "errlist": "ERROR",
        "fmtlist": "\n".join(f"{name} f" for name in names) + "\ncrc16 H",
        "stmsk": "3f", "%": bytes([len(payload)]) + payload,
    })
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl)
    state.accept(*state.read())
    rows = "".join(text for _, text in state.rows(80, 20)).splitlines()
    for row, name, unit in zip(rows, names, [gain_unit, "s", "s", "A", "Ω", "°C"]):
        assert row.split()[0] == name and row.split()[2] == unit
    assert "Proportional Gain" in rows[0]
    assert "Integral Time" in rows[1]
    assert "Differential Time" in rows[2]
    assert state.values["rtact"] == 10000  # Labels must not rescale the wire values.
    assert wire.sent_lines == ["fmtlist", "stmsk", "%"]


def test_live_faults_name_bit_transitions_from_binary_status_without_extra_queries(tmp_path):
    def snapshot(err):
        body = struct.pack("<QfI", 3, 25.0, err)
        payload = body + struct.pack("<H", crc16_ccitt(body))
        return bytes([len(payload)]) + payload

    def delta(err):
        body = struct.pack("<QI", 2, err)
        canonical = struct.pack("<QfI", 3, 25.0, err)
        payload = body + struct.pack("<H", crc16_ccitt(canonical))
        return bytes([len(payload)]) + payload

    first = snapshot(1)
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "rtact r f\nerr r x", "errlist": "LASER_OVERTEMPERATURE\nINTERLOCK_TRIGGERED",
        "fmtlist": "rtact f\nerr I\ncrc16 H", "stmsk": "3", "%": first,
    })
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl)
    record_path = tmp_path / "faults.jsonl"
    state.start_recording(record_path, serial="00123", target="/dev/ttyUSB0")
    when = datetime(2026, 10, 11, 14, 3, 21)

    state.accept(*state.read(), observed_at=when)
    assert [(event.change, event.name) for event in state.fault_history] == [
        ("SEEN", "LASER_OVERTEMPERATURE"),
    ]
    assert "2026-10-11 14:03:21" in fragment_list_to_text(state.fault_rows(100, 2))

    previous_crc = struct.unpack("<H", first[-2:])[0]
    for offset, mask in enumerate((3, 3, 2, 3), start=1):
        reply = delta(mask) if mask != 3 or offset != 2 else struct.pack(
            "<BQH", 10, 0, previous_crc,
        )
        wire.replies[f"%{previous_crc:04X}"] = reply
        state.accept(*state.read(), observed_at=when + timedelta(seconds=offset))
        previous_crc = struct.unpack("<H", reply[-2:])[0]
        if offset == 3:
            visible = fragment_list_to_text(state.fault_rows(110, 2))
            assert "INTERLOCK_TRIGGERED" in visible
            assert "CLEARED LASER_OVERTEMPERATURE" in visible

    assert [(event.change, event.name) for event in state.fault_history] == [
        ("SEEN", "LASER_OVERTEMPERATURE"),
        ("RAISED", "INTERLOCK_TRIGGERED"),
        ("CLEARED", "LASER_OVERTEMPERATURE"),
        ("RAISED", "LASER_OVERTEMPERATURE"),
    ]
    assert set(state.active_faults) == {0, 1}
    assert "2026-10-11 14:03:25  RAISED" in state.fault_history_text()
    narrow = fragment_list_to_text(state.fault_rows(48, 1))
    assert "14:03:25" in narrow and "LASER_OVERTEMPERATURE" in narrow
    assert state.stop_recording() == record_path
    events = [json.loads(line) for line in record_path.read_text().splitlines()]
    assert [event["event"] for event in events] == [
        "session_start", "status", "fault", "status", "fault", "status", "status",
        "fault", "status", "fault", "session_end",
    ]
    assert events[0]["identity"] == {"model": "CTL200", "serial": "00123", "firmware_version": "V1.0"}
    assert [event["values"]["err"] for event in events if event["event"] == "status"] == [1, 3, 3, 2, 3]
    assert [(event["change"], event["name"]) for event in events if event["event"] == "fault"] == [
        ("SEEN", "LASER_OVERTEMPERATURE"), ("RAISED", "INTERLOCK_TRIGGERED"),
        ("CLEARED", "LASER_OVERTEMPERATURE"), ("RAISED", "LASER_OVERTEMPERATURE"),
    ]
    assert all(line in {"fmtlist", "stmsk"} or line.startswith("%") for line in wire.sent_lines)


def test_fault_tracking_gap_does_not_report_a_false_clear_or_raise():
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "rtact r f\nerr r x", "errlist": "LASER_OVERTEMPERATURE",
    })
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl)
    when = datetime(2026, 10, 11, 14, 3, 21)

    state.accept({"rtact": 25.0, "err": 1}, 0.001, observed_at=when)
    state.accept({"rtact": 25.0}, 0.001, observed_at=when + timedelta(seconds=1))
    assert state.fault_mask is None and not state.active_faults
    assert [event.change for event in state.fault_history] == ["SEEN"]
    assert state.fault_summary() == "add err with F4"

    state.accept({"rtact": 25.0, "err": 1 | (1 << 5)}, 0.001, observed_at=when + timedelta(seconds=2))
    assert [event.change for event in state.fault_history] == ["SEEN", "SEEN", "SEEN"]
    assert "Unknown fault bit 5" in state.fault_history_text()
    assert wire.sent_lines == []


def test_poll_recovers_one_corrupt_delta_from_a_fresh_snapshot(connected, tmp_path):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    path = state.start_recording(tmp_path / "crc-recovered.jsonl", serial="00123")

    async def exercise():
        ready = asyncio.Event()
        wake = asyncio.Event()

        class App:
            def invalidate(self):
                ready.set()

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = asyncio.create_task(live._poll(App(), state, executor, 0.05, wake))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                assert state.samples == 1
                crc = struct.unpack("<H", frame()[-2:])[0]
                wire.replies[f"%{crc:04X}"] = b"\x0a" + struct.pack("<QH", 0, crc ^ 1)
                ready.clear()
                await asyncio.wait_for(ready.wait(), 2)
                assert state.samples == 2 and not state.paused and not state.error
                assert state.crc_recoveries == 1
                assert wire.sent_lines[-2:] == [f"%{crc:04X}", "%"]
                assert state.values["rtact"] == 9950.5
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    asyncio.run(exercise())
    state.stop_recording()
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["crc_recovered"] for event in events if event["event"] == "status"] == [False, True]
    assert any(event["event"] == "error" and "CRC mismatch recovered" in event["message"]
               for event in events)


def test_poll_pauses_marks_repeated_crc_failures_stale_and_recovers(connected, tmp_path):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    path = state.start_recording(tmp_path / "crc-failed.jsonl", serial="00123")

    async def exercise():
        ready = asyncio.Event()
        wake = asyncio.Event()

        class App:
            def invalidate(self):
                ready.set()

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = asyncio.create_task(live._poll(App(), state, executor, 0.05, wake))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                state.paused = True
                wake.set()
                count = len(wire.sent_lines)
                await asyncio.sleep(0.15)
                assert len(wire.sent_lines) == count
                assert state.samples == 1

                crc = struct.unpack("<H", frame()[-2:])[0]
                wire.replies[f"%{crc:04X}"] = b"\x0a" + struct.pack("<QH", 0, crc ^ 1)
                bad_snapshot = bytearray(frame())
                bad_snapshot[-1] ^= 1
                wire.replies["%"] = bytes(bad_snapshot)
                ready.clear()
                state.paused = False
                wake.set()
                await asyncio.wait_for(ready.wait(), 2)
                assert state.paused and "CRC" in state.error
                assert state.samples == 1 and state.crc_recoveries == 0
                assert state.values["rtact"] == 9950.5
                assert wire.sent_lines[-2:] == [f"%{crc:04X}", "%"]
                assert all(style != "class:value" for style, _ in state.rows(80, 10))
                count = len(wire.sent_lines)
                await asyncio.sleep(0.15)
                assert len(wire.sent_lines) == count

                ready.clear()
                wire.replies["%"] = frame()
                state.paused = False
                wake.set()
                await asyncio.wait_for(ready.wait(), 2)
                assert not state.error and state.samples == 2
                assert wire.sent_lines[-1] == "%"
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    asyncio.run(exercise())
    state.stop_recording()
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert len([event for event in events if event["event"] == "status"]) == 2
    assert any(event["event"] == "error" and event["source"] == "status" and "CRC" in event["message"]
               for event in events)


def test_poll_wait_accounts_for_time_spent_reading(monkeypatch, connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    read = state.read

    def slow_read():
        time.sleep(0.02)
        return read()

    state.read = slow_read
    waits = []

    class StopPolling(Exception):
        pass

    async def capture_wait(awaitable, timeout):
        awaitable.close()
        waits.append(timeout)
        raise StopPolling

    monkeypatch.setattr(live.asyncio, "wait_for", capture_wait)

    class App:
        def invalidate(self):
            pass

    async def exercise():
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(StopPolling):
                await live._poll(App(), state, executor, 0.05, asyncio.Event())

    asyncio.run(exercise())
    assert state.samples == 1
    assert len(waits) == 1 and 0 < waits[0] < 0.045


def test_live_application_quits_and_leaves_connection_open(live_session, connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    async def exercise(pipe, app):
        await wait_for_condition(lambda: state.samples >= 2)
        pipe.send_text("\x04")

    live_session(ctl, exercise, interval=0.05, serial="00123", state=state)
    assert state.samples >= 2
    assert not wire.closed
    assert wire.sent_lines[:3] == ["fmtlist", "stmsk", "%"]


def test_fault_panel_renders_names_and_observation_time(live_session):
    wire = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "err r x", "errlist": "LASER_OVERTEMPERATURE\nINTERLOCK_TRIGGERED",
    })
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl, paused=True)
    state.accept({"err": 1}, 0.001, observed_at=datetime(2026, 10, 11, 14, 3, 21))
    state.accept({"err": 3}, 0.001, observed_at=datetime(2026, 10, 11, 14, 3, 22))

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=30, columns=110)

    async def exercise(pipe, app):
        await wait_for_condition(lambda: app.renderer._last_screen is not None)
        screen = app.renderer._last_screen
        rows = ["".join(screen.data_buffer[y][x].char for x in range(110)) for y in range(30)]
        assert any("Faults" in row for row in rows)
        assert any("2026-10-11 14:03:21" in row and "LASER_OVERTEMPERATURE" in row for row in rows)
        assert any("2026-10-11 14:03:22" in row and "INTERLOCK_TRIGGERED" in row for row in rows)
        app.exit()

    live_session(ctl, exercise, output=Output(), state=state)
    assert wire.sent_lines == []


def test_leaving_live_waits_for_the_inflight_read(live_session, monkeypatch, connected):
    ctl, wire = connected
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    read = live.LiveStatus.read

    def delayed_read(state):
        entered.set()
        assert release.wait(2)
        result = read(state)
        finished.set()
        return result

    monkeypatch.setattr(live.LiveStatus, "read", delayed_read)

    async def exercise(pipe, app):
        await wait_for_condition(entered.is_set)
        pipe.send_text("\x04")
        threading.Timer(0.2, release.set).start()

    live_session(ctl, exercise)
    assert finished.is_set()
    assert not wire.closed


@pytest.mark.parametrize("interval", [0, -1, 0.01, 61, float("inf"), float("nan")])
def test_invalid_poll_interval_does_not_query(connected, interval):
    ctl, wire = connected
    with pytest.raises(ValueError, match="interval"):
        live.run_live(ctl, interval=interval, style=repl._prompt_style())
    assert wire.sent_lines == []


@pytest.mark.quick
def test_v0_opens_native_terminal_without_binary_probe(live_session):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,00123,V0.19", "version": "V0.19", "help": "rtact r f"})
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl)
    assert not state.binary_supported
    assert "native terminal" in fragment_list_to_text(state.rows(110, 10))
    assert "native err" in state.fault_summary()
    assert "native err" in fragment_list_to_text(state.fault_rows(110, 2))

    async def exercise(pipe, app):
        pipe.send_text("/exit\r")

    assert live_session(ctl, exercise, state=state) == "/exit"
    assert wire.sent_lines == []


def test_v0_terminal_records_commands_without_binary_polling(live_session, tmp_path):
    wire = QuerySerial({"IDN?": "Koheron,CTL200,00123,V0.19", "version": "V0.19",
                          "rtact": "9950.5"})
    ctl = KoheronController(transport=wire.transport)
    wire.sent_lines.clear()
    state = live.LiveStatus(ctl)
    path = state.start_recording(tmp_path / "v0.jsonl", serial="00123")

    async def exercise(pipe, app):
        pipe.send_text("rtact\r")
        await wait_for_condition(lambda: "9950.5" in state.terminal_text)
        pipe.send_text("/exit\r")

    assert live_session(ctl, exercise, state=state) == "/exit"
    state.stop_recording()
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["event"] for event in events] == [
        "session_start", "view_enter", "command", "reply", "action", "view_leave", "session_end",
    ]
    assert events[2]["line"] == "rtact" and events[3]["text"] == "9950.5"
    assert wire.sent_lines == ["rtact"]


def test_narrow_scrolling_and_invalid_readings(connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    state.accept(*state.read())
    state.offset = 99
    assert "lason" in "".join(text for _, text in state.rows(32, 1))
    assert state.offset == 1
    state.accept({"rtact": float("nan")}, 0.01)
    assert any(style == "class:live-error" and "Unavailable" in text for style, text in state.rows(80, 10))


@pytest.mark.quick
def test_live_decimal_and_unit_positions_stay_fixed_across_updates(connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    lines = []
    for value in (9999.999, 10000.0, 0.0, -0.0, -10.1, 9.99, 1.234567, 0.1234567):
        state.accept({"rtact": value}, 0.001)
        lines.append("".join(text for _, text in state.rows(100, 10)).splitlines()[0])
        assert state.values["rtact"] == value
    assert len({line.index(".") for line in lines}) == 1
    assert len({line.index("Ω") for line in lines}) == 1
    assert "10000.000000" in lines[1]
    assert lines[2] == lines[3]
    assert "Sensor resistance" in lines[0]
    assert "1.234567" in lines[6]
    assert "0.123457" in lines[7]


@pytest.mark.parametrize("decimals", [6, 9])
def test_live_decimal_places_are_explicit_and_not_magnitude_dependent(connected, decimals):
    ctl, _ = connected
    state = live.LiveStatus(ctl, decimals=decimals)
    for value in (0.00009999, 0.00010001, 9.99999, 10.0, 9999.999, 10000.0):
        state.accept({"rtact": value}, 0.001)
        row = "".join(text for _, text in state.rows(100, 10))
        reading = row.split()[1]
        assert "e" not in reading
        assert len(reading.split(".")[1]) == decimals
        assert reading == f"{value:.{decimals}f}"


@pytest.mark.parametrize("decimals", [6, 9])
def test_scientific_fields_do_not_flip_back_or_lose_tiny_values(connected, decimals):
    ctl, _ = connected
    state = live.LiveStatus(ctl, decimals=decimals)
    positions = []
    for value in (1e-12, 0.00010001, 0.0, -0.00009999, 1e100):
        state.accept({"rtact": value}, 0.001)
        row = "".join(text for _, text in state.rows(100, 10))
        assert f"{value:.{decimals}e}" in row
        positions.append((row.index("."), row.index("Ω")))
        assert state.values["rtact"] == value
    assert len(set(positions)) == 1


@pytest.mark.parametrize("value,expected", [(1e-8, "1.000000e-08"), (1e100, "1.000000e+100"),
                                           (-1e100, "-1.000000e+100")])
def test_extreme_live_values_do_not_disappear_or_shift_units(connected, value, expected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    positions = []
    for sample in (1.0, value):
        state.accept({"rtact": sample}, 0.001)
        line = "".join(text for _, text in state.rows(80, 10))
        positions.append((line.index("."), line.index("Ω")))
    assert expected in line
    assert positions[0] == positions[1]


@pytest.mark.parametrize("columns", [48, 110])
def test_row_shading_spans_width_and_stays_with_field_when_scrolling(connected, columns):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    state.accept(*state.read())
    fragments = state.rows(columns, 2)
    shaded = [(style, text) for style, text in fragments if "live-row-alt" in style]
    assert len("".join(text for _, text in shaded)) == columns
    assert "lason" in "".join(text for _, text in shaded)
    state.offset = 1
    scrolled = state.rows(columns, 1)
    assert [(style, text) for style, text in scrolled if text != "\n"] == shaded


@pytest.mark.parametrize("line,reply", [
    ("lason 0", ""),
    ("rtact", "9950.5"),
    ("help", "Command   Access\nrtact     R\nlason     R/W"),
    ("unknown-command", "unknown command!"),
])
@pytest.mark.quick
def test_terminal_sends_native_input_once_and_preserves_board_reply(live_session, connected, line, reply, capsys):
    ctl, wire = connected
    state = live.LiveStatus(ctl, paused=True)
    wire.replies[line] = reply

    async def exercise(pipe, app):
        pipe.send_text(line + "\r")
        await wait_for_condition(lambda: wire.sent_lines == [line] and not state.busy)
        expected = [">>" + line, *reply.splitlines()]
        assert state.terminal_text == "\n".join("  " + part for part in expected)
        pipe.send_text("\x04")

    live_session(ctl, exercise, state=state)
    assert wire.sent_lines == [line] and not wire.closed
    assert capsys.readouterr().out == ""


def test_record_command_captures_native_reply_and_transport_error_without_extra_requests(live_session,
        monkeypatch, connected, tmp_path):
    from koheron.controller import TransportTimeoutError

    ctl, wire = connected
    state = live.LiveStatus(ctl, paused=True)
    path = tmp_path / "session record.jsonl"
    wire.replies["lason"] = "1"
    original = wire.transport.query

    def query(line):
        if line == "lason 0":
            wire.sent_lines.append(line)
            raise TransportTimeoutError("reply timed out")
        return original(line)

    monkeypatch.setattr(wire.transport, "query", query)

    async def exercise(pipe, app):
        pipe.send_text(f'/record "{path}"\r')
        await wait_for_condition(lambda: state.recorder is not None)
        assert wire.sent_lines == []
        pipe.send_text("lason\r")
        await wait_for_condition(lambda: "  >>lason\n  1" in state.terminal_text)
        pipe.send_text("lason 0\r")
        await wait_for_condition(lambda: "Transport error: reply timed out" in state.terminal_text)
        assert "not retried" in state.terminal_text and "may be unknown" in state.terminal_text
        pipe.send_text("/record stop\r")
        await wait_for_condition(lambda: state.recorder is None)
        pipe.send_text(f'/record "{path}"\r')
        await wait_for_condition(lambda: "Record already exists" in state.terminal_text)
        pipe.send_text("\x04")

    live_session(ctl, exercise, state=state, serial="00123")

    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["event"] for event in events] == [
        "session_start", "command", "reply", "command", "error", "session_end",
    ]
    assert events[1]["line"] == "lason" and events[2]["text"] == "1"
    assert events[1]["command_id"] == events[2]["command_id"] == 1
    assert events[3]["line"] == "lason 0" and events[4]["message"] == "reply timed out"
    assert events[3]["command_id"] == events[4]["command_id"] == 2
    assert events[4]["effect"] == "unknown"
    assert wire.sent_lines == ["lason", "lason 0"] and not wire.closed


def test_record_write_failure_stops_recording_without_stopping_live(connected, tmp_path):
    ctl, wire = connected
    state = live.LiveStatus(ctl)

    class BrokenRecorder:
        path = tmp_path / "broken.jsonl"
        closed = False

        def write(self, *args, **kwargs):
            raise OSError("disk full")

        def abort(self):
            self.closed = True

    recorder = BrokenRecorder()
    state.recorder = recorder
    state.accept({"rtact": 25.0}, 0.002)
    assert state.recorder is None and recorder.closed
    assert "Recording stopped after a file error: disk full" in state.terminal_text
    assert state.values == {"rtact": 25.0} and not state.paused and not state.error
    assert wire.sent_lines == []


def test_record_close_failure_is_reported_without_claiming_a_saved_file(connected, tmp_path):
    ctl, _ = connected
    state = live.LiveStatus(ctl)

    class BrokenRecorder:
        path = tmp_path / "broken.jsonl"

        def close(self):
            raise OSError("disk full")

    state.recorder = BrokenRecorder()
    assert state.stop_recording() is None
    assert state.recorder is None
    assert "Recording ended with a file error: disk full" in state.terminal_text


def test_default_record_path_is_reported_and_contains_board_identity(connected, monkeypatch, tmp_path):
    ctl, wire = connected
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    state = live.LiveStatus(ctl)
    path = state.start_recording(serial="00123", target="/dev/ttyUSB0")
    assert path.parent == tmp_path / "koheron" / "sessions"
    assert state.recorder is not None and state.recorder.path == path
    assert state.stop_recording() == path
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [event["event"] for event in events] == ["session_start", "session_end"]
    assert events[0]["identity"]["serial"] == "00123" and events[0]["target"] == "/dev/ttyUSB0"
    assert wire.sent_lines == []


def test_terminal_completion_is_local_and_uses_native_syntax(connected):
    ctl, wire = connected
    completer = live._TerminalCompleter(ctl, {"1": "CTL200 SN00123", "2": "CTL200 SN00456"})
    names = {c.text for c in completer.get_completions(Document(""), CompleteEvent())}
    assert {"lason", "rtact"} <= names
    assert not any(name.startswith("/") for name in names)
    assert list(completer.get_completions(Document("/set "), CompleteEvent())) == []
    assert [c.text for c in completer.get_completions(Document("la"), CompleteEvent())] == ["lason"]
    assert [c.text for c in completer.get_completions(Document("/switch "), CompleteEvent())] == ["1", "2"]
    assert [c.text for c in completer.get_completions(Document("/comm"), CompleteEvent())] == ["/commands"]
    assert wire.sent_lines == []


def test_terminal_retains_multiline_scrollback_with_bounded_memory(connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    for text in (">>tint 2.5", ">>tint", "2.5", ">>help", "First line\r\n  Indented\r\n\r\nLast line"):
        state.append_terminal(text)
    assert state.terminal_text == (
        "  >>tint 2.5\n  >>tint\n  2.5\n  >>help\n  First line\n    Indented\n  \n  Last line"
    )
    state.append_terminal("\n".join(str(i) for i in range(_SCROLLBACK_LINES + 5)))
    assert len(state.terminal_lines) == _SCROLLBACK_LINES
    assert state.terminal_text.startswith("  5\n")
    assert state.terminal_text.endswith(f"  {_SCROLLBACK_LINES + 4}")


async def wait_for_condition(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(wait(), 3)


def test_live_command_during_read_is_serialized_and_new_value_is_displayed(live_session, monkeypatch, connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    entered, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    original = wire.reply
    old_crc = struct.unpack("<H", frame()[-2:])[0]
    new_body = struct.pack("<QfBI", 7, 9950.5, 0, 123)
    new_crc = crc16_ccitt(new_body)
    wire.replies.update({"lason 0": "", "lason": "0"})

    def query(line):
        assert lock.acquire(blocking=False), "Serial transactions overlapped"
        try:
            if line == "%" and not entered.is_set():
                entered.set()
                assert release.wait(3)
            if line == "lason 0":
                wire.replies[f"%{old_crc:04X}"] = struct.pack("<BQBH", 11, 2, 0, new_crc)
                wire.replies[f"%{new_crc:04X}"] = struct.pack("<BQH", 10, 0, new_crc)
            return original(line)
        finally:
            lock.release()

    monkeypatch.setattr(wire, "reply", query)

    async def exercise(pipe, app):
        try:
            await wait_for_condition(entered.is_set)
            pipe.send_text("lason 0\r")
            await wait_for_condition(lambda: state.pending_operation is not None)
            assert "lason 0" not in wire.sent_lines
            release.set()
            await wait_for_condition(lambda: state.values.get("lason") == 0)
            assert state.terminal_text == "  >>lason 0"
            index = wire.sent_lines.index("lason 0")
            assert wire.sent_lines[index:index + 2] == ["lason 0", f"%{old_crc:04X}"]
            assert "lason" not in wire.sent_lines
            assert wire.sent_lines.count("lason 0") == 1
            # Normal characters and spaces are editable, not dashboard shortcuts.
            pipe.send_text("p q r")
            await wait_for_condition(lambda: app.current_buffer.text == "p q r")
            assert not state.paused
            pipe.send_text("\x03")
            await wait_for_condition(lambda: not app.current_buffer.text)
            pipe.send_text("\x04")
        finally:
            release.set()

    live_session(ctl, exercise, interval=0.05, state=state)
    assert not wire.closed


def test_live_keeps_draft_and_finishes_submitted_write_before_exit(live_session, monkeypatch, connected, capsys):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    state.paused = True
    entered, release = threading.Event(), threading.Event()
    original = wire.transport.query

    def query(line):
        if line == "lason 0":
            entered.set()
            assert release.wait(3)
        return original(line)

    monkeypatch.setattr(wire.transport, "query", query)

    async def exercise(pipe, app):
        try:
            pipe.send_text("lason 0\r")
            await wait_for_condition(entered.is_set)
            pipe.send_text("lason 1\r\r")
            await wait_for_condition(lambda: app.current_buffer.text == "lason 1")
            assert wire.sent_lines == []
            pipe.send_text("\x03\x04")
            await wait_for_condition(lambda: state.return_after_command)
            assert not app.is_done
            release.set()
        finally:
            release.set()

    live_session(ctl, exercise, state=state)
    assert wire.sent_lines == ["lason 0"] and not wire.closed
    assert state.paused
    assert state.terminal_text == "  >>lason 0"
    assert capsys.readouterr().out == ""


def test_live_completion_history_and_output_focus_do_not_send_extra_commands(live_session, connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl)
    state.paused = True
    wire.replies["lason"] = "1"
    wire.replies["help"] = "\n".join(f"Command {i}" for i in range(40))

    async def exercise(pipe, app):
        pipe.send_text("\r")
        await wait_for_condition(lambda: state.terminal_text == "  >>")
        assert wire.sent_lines == []
        pipe.send_text("\x1bOR")  # F3 changes display precision without serial traffic.
        await wait_for_condition(lambda: state.decimals == 9)
        assert wire.sent_lines == []
        state.scientific_fields.add("rtact")
        pipe.send_text("\x1bOR")
        await wait_for_condition(lambda: state.decimals == 6)
        assert not state.scientific_fields and wire.sent_lines == []
        pipe.send_text("\t")
        await wait_for_condition(lambda: app.current_buffer.complete_state is not None)
        pipe.send_text("\r")
        await wait_for_condition(lambda: app.current_buffer.complete_state is None)
        assert wire.sent_lines == []
        pipe.send_text("\x03la\t")
        await wait_for_condition(lambda: app.current_buffer.text == "lason")
        pipe.send_text("\r")
        await wait_for_condition(lambda: "  >>lason\n  1" in state.terminal_text)
        pipe.send_text("\x1b[A")
        await wait_for_condition(lambda: app.current_buffer.text == "lason")
        pipe.send_text("\x03help\r")
        await wait_for_condition(lambda: "Command 39" in state.terminal_text)
        pipe.send_text("\x1b[5~")  # Page Up enters terminal scrollback.
        await wait_for_condition(lambda: app.current_buffer.name == "live-output")
        position = app.current_buffer.document.cursor_position_row
        pipe.send_text("\x1b[A")
        await wait_for_condition(lambda: app.current_buffer.document.cursor_position_row < position)
        pipe.send_text("\x1b[17~")
        await wait_for_condition(lambda: app.current_buffer.name == "live-command")
        assert wire.sent_lines == ["lason", "help"] and state.paused
        assert "  >>lason\n  1\n  >>help" in state.terminal_text
        pipe.send_text("\x04")

    live_session(ctl, exercise, state=state)
    assert not wire.closed


def test_native_terminal_resize_keeps_reported_fields_visible(live_session, connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    state.paused = True
    state.metadata = {f"field{i:02}": ctl.command_info("rtact") for i in range(30)}
    state.accept(dict.fromkeys(state.metadata, 1.25), 0.001)
    state.append_terminal("\n".join(f">>command {i}" for i in range(30)))
    sizes = [Size(rows=30, columns=110), Size(rows=24, columns=48), Size(rows=40, columns=110)]
    size = sizes[0]

    class Output(DummyOutput):
        def get_size(self):
            return size

    async def exercise(pipe, app):
        nonlocal size
        rendered = asyncio.Event()
        app.after_render += lambda app: rendered.set()
        for size in sizes:
            rendered.clear()
            app.invalidate()
            await asyncio.wait_for(rendered.wait(), 3)
            lines = []
            for window in app.layout.find_all_windows():
                info = window.render_info
                if info:
                    lines.extend(fragment_list_to_text(info.ui_content.get_line(i)) for i in info.displayed_lines)
            visible = [line for line in lines if re.match(r"  field\d+", line)]
            footer = next(line for line in lines if re.search(r"1–\d+/30", line))
            last = int(re.search(r"1–(\d+)/30", footer).group(1))
            assert len(visible) == last
            assert visible[-1].startswith(f"  field{last - 1:02}")
            screen = app.renderer._last_screen
            cursor = screen.get_cursor_position(app.layout.current_window)
            # A full transcript leaves padding, its border, then a gutter before the shortcuts.
            assert cursor.y == size.rows - 5
            assert all(screen.data_buffer[cursor.y + 1][x].char == " " for x in range(1, size.columns - 1))
            assert screen.data_buffer[cursor.y + 2][0].char == "╰"
            assert all(screen.data_buffer[cursor.y + 3][x].char == " " for x in range(size.columns))
        app.exit()

    live_session(ctl, exercise, output=Output(), state=state)


@pytest.mark.quick
def test_slash_commands_stay_local_and_update_workspace(live_session, connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl, paused=True)

    async def exercise(pipe, app):
        for command, expected in [
            ("/commands", "Native commands go to the board"),
            ("/faults", "Waiting for the first status snapshot"),
            ("/boards", "2  CTL200 SN00456"),
            ("/rate 5", "Polling target: 5 Hz"),
            ("/rate nan", "rate must be"),
            ("/precision 9", "Display: 9 decimal places"),
            ("/precision 3", "precision must be 6 or 9"),
            ("/set lason 0", "Unknown workspace command"),
            ("/get rtact", "Unknown workspace command"),
            ("/typo", "Unknown workspace command"),
            ("/switch", "usage: /switch"),
        ]:
            pipe.send_text(command + "\r")
            await wait_for_condition(lambda: expected in state.terminal_text)
        assert state.interval == 0.2 and state.decimals == 9 and wire.sent_lines == []
        pipe.send_text("/clear\r")
        await wait_for_condition(lambda: state.terminal_text == "")
        pipe.send_text("/switch 2\r")

    action = live_session(ctl, exercise, state=state, active_board="1",
                           boards={"1": "CTL200 SN00123", "2": "CTL200 SN00456"})
    assert action == "/switch 2" and state.draft == "" and wire.sent_lines == []


def test_boolean_indicators_keep_units_and_descriptions_fixed(connected):
    ctl, _ = connected
    state = live.LiveStatus(ctl)
    state.values = {"lason": 1}
    on = fragment_list_to_text(state.rows(110, 10))
    state.values = {"lason": 0}
    off = fragment_list_to_text(state.rows(110, 10))
    assert "[ ON ▣]" in on and "[▣ OFF]" in off
    assert on.index("[") == off.index("[")
    assert len(on) == len(off)
    assert on[22:] == off[22:]


def test_live_restores_and_retains_unsubmitted_draft(live_session, connected):
    ctl, wire = connected
    state = live.LiveStatus(ctl, paused=True, draft="lason ")

    async def exercise(pipe, app):
        assert app.current_buffer.text == "lason "
        app.exit()

    assert live_session(ctl, exercise, state=state) is None
    assert state.draft == "lason " and wire.sent_lines == []
