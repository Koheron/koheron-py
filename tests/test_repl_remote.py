import asyncio
import copy
import json
import queue
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

import pytest

from koheron.controller import ControlServerTransport, KoheronController
from koheron.repl_live_state import LiveStatus


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setenv("KOHERON_REPL_HISTORY", "")
    fixture = json.loads((Path(__file__).parent / "fixtures/statusConfig.json").read_text())
    schema = copy.deepcopy(fixture["schema"])
    schema["status"][2]["key"] = "lason"
    schema["status"][1]["key"] = "unlisted"

    class Socket:
        def __init__(self):
            self.messages = queue.Queue()
            self.commands = []
            self.events = []
            self.stopped = threading.Event()

        def send(self, text):
            message = json.loads(text)
            name, data = message["cmdName"], message.get("data")
            if name == "serial-port:read-command":
                command = data["command"]
                self.commands.append(command)
                replies = {"IDN?": "Koheron,CTL200,10006,V1.0", "version": "V1.0",
                           "help": "tboard r f\ntms r u\nlason rw u\ntset rw f\nerr r x",
                           "errlist": "FAULT", "tset": "25"}
                value = {"value": replies[command]}
            elif name == "devices:list-all":
                value = {"activeDevices": [{"serial": "10006"}]}
            else:
                value = {"ok": True}
            if message["cmdType"] == "handle":
                self.messages.put(json.dumps({"requestId": message["requestId"], "data": value}))
            else:
                self.events.append(name)
                if name == "serial-port:stop-stscfg-acquisition":
                    self.stopped.set()
                if name == "serial-port:start-stscfg-acquisition":
                    self.messages.put(json.dumps({"cmdName": "status-config:schema", "cmdType": "send",
                                                  "data": schema}))
                    self.sample(0)

        def sample(self, index):
            self.messages.put(bytes.fromhex(fixture["vectors"][index]["hex"]))

        def recv(self):
            try:
                return self.messages.get(timeout=.1)
            except queue.Empty:
                raise TimeoutError

        def close(self):
            pass

    socket = Socket()
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(
        get=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    ))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=lambda *a, **k: socket))
    with KoheronController(transport=ControlServerTransport("10006", timeout=.5)) as controller:
        state = LiveStatus(controller)
        try:
            yield state, socket
        finally:
            state.close_readings()


def test_remote_live_uses_real_kcs1_decoder_records_and_keeps_terminal_rpc(remote, tmp_path):
    state, socket = remote
    state.start_recording(tmp_path / "remote.jsonl")
    state.accept(*state.read())
    assert state.values == {"tboard": 20.5, "lason": None, "tset": 25.0, "err": 0}
    assert "unlisted" not in state.metadata
    assert "Unavailable" in state.formatted_value("lason")
    assert state.controller.command("tset") == "25"
    state.close_readings()
    state.stop_recording()
    events = [json.loads(line) for line in (tmp_path / "remote.jsonl").read_text().splitlines()]
    assert next(event for event in events if event["event"] == "status")["source"] == "subscription"
    assert socket.events == ["serial-port:start-stscfg-acquisition", "serial-port:stop-stscfg-acquisition"]
    assert socket.commands == ["IDN?", "version", "help", "errlist", "tset"]


def test_remote_live_rejects_stale_sample_and_recovers_without_restarting_subscription(remote):
    state, socket = remote
    state.read()
    socket.sample(1)
    with pytest.raises(ValueError, match="binary-crc-mismatch"):
        state.read()
    socket.sample(2)
    values, _ = state.read()
    assert values["tboard"] == 21 and values["err"] == 1 << 31
    assert socket.events == ["serial-port:start-stscfg-acquisition"]


@pytest.mark.parametrize("pause_during_read", [False, True])
def test_remote_live_read_failure_preserves_explicit_pause(remote, pause_during_read):
    from koheron.repl_live import _poll

    state, socket = remote
    state.read()

    async def exercise():
        reading, failed, recovered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        wake = asyncio.Event()
        loop = asyncio.get_running_loop()
        original_wait = state._remote._condition.wait_for

        def wait(predicate, timeout):
            loop.call_soon_threadsafe(reading.set)
            return original_wait(predicate, timeout)

        state._remote._condition.wait_for = wait

        class App:
            def invalidate(self):
                if state.error:
                    failed.set()
                elif state.samples:
                    recovered.set()

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = asyncio.create_task(_poll(App(), state, executor, .05, wake))
            try:
                await asyncio.wait_for(reading.wait(), 2)
                state.paused = pause_during_read
                if pause_during_read:
                    wake.set()
                socket.sample(1)
                await asyncio.wait_for(failed.wait(), 2)
                assert "binary-crc-mismatch" in state.error
                assert state.paused is pause_during_read
                if pause_during_read:
                    assert await asyncio.to_thread(socket.stopped.wait, 2)
                    assert state._remote is None
                    assert socket.events == [
                        "serial-port:start-stscfg-acquisition", "serial-port:stop-stscfg-acquisition",
                    ]
                else:
                    socket.sample(2)
                    await asyncio.wait_for(recovered.wait(), 2)
                    assert state.values["tboard"] == 21
                    assert socket.events == ["serial-port:start-stscfg-acquisition"]
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                state.close_readings()

    asyncio.run(exercise())


def test_transport_owns_one_subscription_and_releases_it_when_closed(remote):
    state, socket = remote
    state.read()
    with pytest.raises(RuntimeError, match="already active"):
        state.controller._transport.subscribe_status(lambda sample: None)
    state.controller.close()
    state.close_readings()
    assert socket.events == ["serial-port:start-stscfg-acquisition", "serial-port:stop-stscfg-acquisition"]


def test_remote_live_pause_resume_and_fresh_readback(remote):
    state, socket = remote
    state.read()
    state.close_readings()
    state.read()  # New schema resets sequence after resuming.
    assert socket.events.count("serial-port:start-stscfg-acquisition") == 2
    assert socket.events.count("serial-port:stop-stscfg-acquisition") == 1
    waiting = threading.Event()
    result = []
    original_wait = state._remote._condition.wait_for

    def wait(predicate, timeout):
        waiting.set()
        return original_wait(predicate, timeout)

    state._remote._condition.wait_for = wait

    def readback():
        result.append(state.read(fresh=True)[0])

    worker = threading.Thread(target=readback)
    worker.start()
    assert waiting.wait(1)
    socket.sample(2)
    worker.join(2)
    assert not worker.is_alive() and result[0]["tboard"] == 21


def test_remote_live_ui_keeps_terminal_commands_and_releases_acquisition(remote):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from prompt_toolkit.styles import Style

    from koheron.repl_live import run_live

    state, socket = remote
    failures = []
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        def interact():
            try:
                deadline = time.monotonic() + 5
                while state.samples == 0 and time.monotonic() < deadline:
                    time.sleep(.01)
                assert state.samples > 0
                socket.sample(1)
                while not state.error and time.monotonic() < deadline:
                    time.sleep(.01)
                assert state.error == "binary-crc-mismatch" and not state.paused
                socket.sample(2)
                while state.values.get("tboard") != 21 and time.monotonic() < deadline:
                    time.sleep(.01)
                assert state.values["tboard"] == 21 and not state.error
                assert socket.events == ["serial-port:start-stscfg-acquisition"]
                pipe.send_text("tset\r")
                while "25" not in state.terminal_text and time.monotonic() < deadline:
                    time.sleep(.01)
                assert "25" in state.terminal_text
                pipe.send_text("/exit\r")
            except BaseException as exc:
                failures.append(exc)
                pipe.send_text("\x03")

        worker = threading.Thread(target=interact)
        worker.start()
        action = run_live(state.controller, state=state, serial="10006", style=Style.from_dict({}))
        worker.join(6)
    assert not worker.is_alive() and not failures
    assert action == "/exit" and state._remote is None
    assert "tset" in socket.commands
    assert not any(command.startswith("%") for command in socket.commands)
    assert socket.events == ["serial-port:start-stscfg-acquisition", "serial-port:stop-stscfg-acquisition"]
