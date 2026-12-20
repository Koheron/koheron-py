import json
import queue
import sys
import threading
import types

import pytest

from koheron.controller import ControlClient, ControlServerTransport, TransportError, WebSocketIpcClient
from koheron.controller import ipc as ipc_module


class FakeSocket:
    def __init__(self):
        self.messages = queue.Queue()
        self.sent = []
        self.closed = False

    def send(self, value):
        message = json.loads(value)
        self.sent.append(message)
        if message["cmdType"] == "handle":
            data = (
                {"value": "ok"}
                if message["cmdName"] == "serial-port:read-command"
                else {"value": {"activeDevices": []}}
            )
            self.messages.put(json.dumps({"requestId": message["requestId"], "data": data}))

    def recv(self):
        try:
            return self.messages.get(timeout=0.2)
        except queue.Empty as exc:
            raise TimeoutError from exc

    def close(self):
        self.closed = True


def make_client(monkeypatch, socket=None):
    socket = socket or FakeSocket()
    requests = types.SimpleNamespace(get=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")))
    websocket = types.SimpleNamespace(create_connection=lambda *args, **kwargs: socket)
    monkeypatch.setitem(sys.modules, "requests", requests)
    monkeypatch.setitem(sys.modules, "websocket", websocket)
    return WebSocketIpcClient(timeout=1), socket


def test_ipc_invoke_unwraps_value(monkeypatch):
    client, socket = make_client(monkeypatch)
    try:
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
        assert socket.sent[0]["cmdType"] == "handle"
    finally:
        client.close()


@pytest.mark.parametrize("client_type", [WebSocketIpcClient, ControlClient, ControlServerTransport])
def test_strict_discovery_never_connects_to_a_fallback_server(monkeypatch, client_type):
    def offline(*args, **kwargs):
        raise OSError("selected HTTP server is not ready")
    def unexpected(*args, **kwargs):
        pytest.fail("Strict discovery attempted a fallback WebSocket connection")
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=offline))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=unexpected))
    arguments = ("10002",) if client_type is ControlServerTransport else ()
    with pytest.raises((ConnectionError, TransportError)):
        client_type(*arguments, strict_discovery=True)


@pytest.mark.parametrize("value,error", [
    (None, "ASCII query timed out"), ("", None), ("V1.0-rc60", None),
])
def test_native_ascii_reply_preserves_failure_details_and_valid_empty_values(monkeypatch, value, error):
    class NativeSocket(FakeSocket):
        def send(self, text):
            message = json.loads(text)
            self.sent.append(message)
            if message["cmdName"] == "serial-port:read-command":
                data = {"value": value}
                if error:
                    data["error"] = error
            elif message["cmdName"] == "devices:list-all":
                data = {"activeDevices": [{"serial": "1001"}]}
            else:
                data = {"ok": True}
            self.messages.put(json.dumps({"requestId": message["requestId"], "data": data}))

    client, _ = make_client(monkeypatch, NativeSocket())
    transport = ControlServerTransport("1001", ipc=client)
    try:
        if error:
            with pytest.raises(TransportError, match=error):
                transport.query("IDN?")
        else:
            assert transport.query("IDN?") == value
    finally:
        transport.close()


def test_control_client_lists_devices(monkeypatch):
    client, _ = make_client(monkeypatch)
    try:
        assert ControlClient(client).list_devices() == {"activeDevices": []}
    finally:
        client.close()


def test_ipc_subscriptions_receive_events(monkeypatch):
    client, socket = make_client(monkeypatch)
    received = []
    client.subscribe("devices:changed", received.append)
    socket.messages.put(json.dumps({"cmdName": "devices:changed", "cmdType": "send", "data": {"serial": "1234"}}))
    try:
        for _ in range(20):
            if received:
                break
            import time
            time.sleep(0.01)
        assert received == [{"serial": "1234"}]
    finally:
        client.close()


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("early_status", [False, True])
def test_status_subscription_restores_binding_and_acquisition_after_reconnect(monkeypatch, automatic, early_status):
    import time
    from pathlib import Path

    fixture = json.loads((Path(__file__).parent / "fixtures/statusConfig.json").read_text())
    opened = []

    class StatusSocket(FakeSocket):
        def send(self, text):
            message = json.loads(text)
            self.sent.append(message)
            eager = early_status and self is not opened[0]
            if message["cmdName"] == "ws:client-id" and eager:
                self.messages.put(json.dumps({"cmdName": "status-config:schema", "cmdType": "send",
                                              "data": fixture["schema"]}))
                self.messages.put(bytes.fromhex(fixture["vectors"][0]["hex"]))
            if message["cmdName"] == "serial-port:start-stscfg-acquisition":
                assert self.sent[0]["cmdName"] == "ws:client-id"
                raw = bytearray.fromhex(fixture["vectors"][0]["hex"])
                if eager:
                    raw[8:12] = (1).to_bytes(4, "little")
                else:
                    self.messages.put(json.dumps({"cmdName": "status-config:schema", "cmdType": "send",
                                                  "data": fixture["schema"]}))
                self.messages.put(bytes(raw))
            if message["cmdType"] == "handle":
                self.messages.put(json.dumps({"requestId": message["requestId"], "data": {"ok": True}}))

        def recv(self):
            value = super().recv()
            if isinstance(value, Exception):
                raise value
            return value

    endpoints = []

    def connect(url, **kwargs):
        endpoints.append(url)
        socket = StatusSocket()
        opened.append(socket)
        return socket

    def discover(url, *, timeout):
        port = 9000 + len(opened)
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"wsPort": port})

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=discover))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=connect))
    received = []
    with ControlClient(board_serial_number="10006", timeout=.5) as client:
        stop = client.subscribe_status(received.append)
        deadline = time.monotonic() + 2
        while len(received) < 1 and time.monotonic() < deadline:
            time.sleep(.005)
        assert len(received) == 1
        if automatic:
            opened[0].messages.put(ConnectionError("disconnected"))
        else:
            client.ipc.reconnect()
        while len(received) < 2 and time.monotonic() < deadline:
            time.sleep(.005)
        assert len(received) == 2
        assert [message["cmdName"] for message in opened[1].sent] == [
            "ws:client-id", "serial-port:start-stscfg-acquisition",
        ]
        assert opened[1].sent[0]["data"] == {"boardSerialNumber": "10006"}
        stop()
        client.ipc.reconnect()
        assert endpoints == [f"ws://localhost:{port}" for port in (9000, 9001, 9002)]
        assert [message["cmdName"] for message in opened[2].sent] == ["ws:client-id"]


@pytest.mark.parametrize("host,port,http_endpoint,endpoint", [
    ("control", 3010, "http://control:3010/wsport", "ws://control:9123"),
    ("control:3010", 3000, "http://control:3010/wsport", "ws://control:9123"),
    ("[::1]:3010", 3000, "http://[::1]:3010/wsport", "ws://[::1]:9123"),
    ("[::1]", 3000, None, "ws://[::1]:8080"),
])
@pytest.mark.parametrize("client_type", [ControlClient, ControlServerTransport])
def test_control_connections_accept_host_and_port_forms(monkeypatch, host, port, http_endpoint, endpoint, client_type):
    class DeviceSocket(FakeSocket):
        def send(self, value):
            message = json.loads(value)
            if message["cmdName"] == "devices:list-all":
                self.sent.append(message)
                self.messages.put(json.dumps({"requestId": message["requestId"], "data": {
                    "activeDevices": [{"serial": "00123"}], "inactiveDevices": [],
                }}))
            else:
                super().send(value)

    socket = DeviceSocket()
    endpoints = []
    queries = []

    def get(url, *, timeout):
        queries.append((url, timeout))
        if http_endpoint is None:
            raise OSError("offline")
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"wsPort": 9123})

    requests = types.SimpleNamespace(get=get)
    websocket = types.SimpleNamespace(create_connection=lambda url, **kwargs: endpoints.append(url) or socket)
    monkeypatch.setitem(sys.modules, "requests", requests)
    monkeypatch.setitem(sys.modules, "websocket", websocket)

    if client_type is ControlClient:
        with ControlClient(host=host, http_port=port, timeout=1) as client:
            assert client.list_devices()["activeDevices"] == [{"serial": "00123"}]
    else:
        transport = ControlServerTransport("SN00123", host=host, port=port, timeout=1)
        try:
            assert transport.query("rtact") == "ok"
            assert socket.sent[-1]["data"] == {"boardSerialNumber": "00123", "command": "rtact"}
        finally:
            transport.close()
    assert endpoints == [endpoint]
    if http_endpoint is not None:
        assert queries == [(http_endpoint, 1)]
    assert socket.closed


def test_reader_callback_cannot_send_a_synchronous_request(monkeypatch):
    client, socket = make_client(monkeypatch)
    errors = []
    done = threading.Event()

    def callback(data):
        try:
            client.invoke("devices:list-all")
        except Exception as error:
            errors.append(error)
        finally:
            done.set()

    try:
        client.subscribe("devices:changed", callback)
        socket.messages.put(json.dumps({"cmdName": "devices:changed", "cmdType": "send"}))
        assert done.wait(2)
        assert not socket.sent
        assert isinstance(errors[0], RuntimeError)
        assert "receive thread" in str(errors[0])
        assert client.invoke("devices:list-all") == {"activeDevices": []}
    finally:
        client.close()


def test_ipc_callback_failure_does_not_stop_other_callbacks(monkeypatch, caplog):
    client, socket = make_client(monkeypatch)
    received = []

    def failing_callback(data):
        raise RuntimeError("callback failure")

    client.subscribe("devices:changed", failing_callback)
    client.subscribe("devices:changed", received.append)
    socket.messages.put(json.dumps({"cmdName": "devices:changed", "cmdType": "send", "data": {"serial": "1234"}}))
    try:
        for _ in range(20):
            if received:
                break
            import time
            time.sleep(0.01)
        assert received == [{"serial": "1234"}]
        assert "devices:changed" in caplog.text
        assert "callback failure" in caplog.text
    finally:
        client.close()


def test_explicit_reconnect_keeps_new_requests_alive_when_old_receive_fails(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    sent = threading.Event()

    class OldSocket(FakeSocket):
        def recv(self):
            entered.set()
            assert release.wait(2)
            raise ConnectionError("old connection closed")

    class NewSocket(FakeSocket):
        def send(self, value):
            super().send(value)
            sent.set()

    old, new = OldSocket(), NewSocket()
    opened = []

    def connect(*args, **kwargs):
        socket = old if not opened else new
        opened.append(socket)
        return socket

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(
        get=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    ))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=connect))
    client = WebSocketIpcClient(timeout=1)
    result = []

    def invoke():
        try:
            result.append(client.invoke("serial-port:read-command", {"command": "tact"}))
        except Exception as error:
            result.append(error)

    worker = threading.Thread(target=invoke)
    try:
        assert entered.wait(1)
        client.reconnect()
        worker.start()
        assert sent.wait(1)
        release.set()
        worker.join(2)
        assert not worker.is_alive()
        assert result == ["ok"]
        assert opened == [old, new]
        assert old.closed and not new.closed
    finally:
        release.set()
        if worker.ident is not None:
            worker.join(2)
        client.close()


def test_ipc_failed_send_removes_pending_request(monkeypatch):
    client, socket = make_client(monkeypatch)

    def fail_send(value):
        raise OSError("send failed")

    socket.send = fail_send
    try:
        with pytest.raises(OSError, match="send failed"):
            client.invoke("devices:list-all")
        assert not client._pending
    finally:
        client.close()


def test_closed_ipc_client_does_not_send_or_reconnect(monkeypatch):
    client, socket = make_client(monkeypatch)
    client.close()
    with pytest.raises(ConnectionError, match="closed"):
        client.invoke("devices:list-all")
    with pytest.raises(ConnectionError, match="closed"):
        client.send("devices:changed")
    with pytest.raises(ConnectionError, match="closed"):
        client.reconnect()
    assert not socket.sent and not client._pending


def test_failed_reconnect_preserves_original_connection(monkeypatch):
    client, socket = make_client(monkeypatch)

    def fail_connect(*args, **kwargs):
        raise OSError("replacement unavailable")

    monkeypatch.setattr(client._websocket, "create_connection", fail_connect)
    try:
        with pytest.raises(OSError, match="replacement unavailable"):
            client.reconnect()
        assert not socket.closed
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
    finally:
        client.close()


def test_close_during_reconnect_closes_the_replacement(monkeypatch):
    client, old = make_client(monkeypatch)
    new = FakeSocket()
    connecting = threading.Event()
    release = threading.Event()
    errors = []

    def connect(*args, **kwargs):
        connecting.set()
        assert release.wait(2)
        return new

    monkeypatch.setattr(client._websocket, "create_connection", connect)

    def reconnect():
        try:
            client.reconnect()
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=reconnect)
    closer = threading.Thread(target=client.close)
    try:
        worker.start()
        assert connecting.wait(1)
        closer.start()
        assert client._closed.wait(1)
        release.set()
        worker.join(2)
        closer.join(2)
        assert not worker.is_alive() and not closer.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], ConnectionError)
        assert new.closed and old.closed
        assert not client._reader.is_alive()
    finally:
        release.set()
        worker.join(2)
        if closer.ident is not None:
            closer.join(2)
        client.close()


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit])
def test_interrupted_ipc_wait_removes_pending_request_and_next_call_recovers(monkeypatch, error_type):
    client, socket = make_client(monkeypatch)
    pending_type = ipc_module._PendingRequest

    def interrupted_request(event):
        request = pending_type(event)

        def wait(timeout):
            raise error_type("request interrupted")

        request.event.wait = wait
        return request

    try:
        with monkeypatch.context() as patch:
            patch.setattr(ipc_module, "_PendingRequest", interrupted_request)
            with pytest.raises(error_type, match="request interrupted"):
                client.invoke("serial-port:read-command", {"command": "tact"})
        assert not client._pending
        assert len(socket.sent) == 1
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
        assert len(socket.sent) == 2
    finally:
        client.close()


@pytest.mark.parametrize("message", [
    None, [], "invalid", True, {"requestId": []}, {"requestId": {}}, {"requestId": True},
    {"cmdType": "send", "cmdName": []},
])
def test_malformed_ipc_message_recovers_without_killing_reader(monkeypatch, message):
    class BlockingSocket(FakeSocket):
        def recv(self):
            return self.messages.get()

        def close(self):
            super().close()
            self.messages.put("")

    old, new = BlockingSocket(), BlockingSocket()
    opened = []
    replaced = threading.Event()

    def connect(*args, **kwargs):
        socket = old if not opened else new
        opened.append(socket)
        if socket is new:
            replaced.set()
        return socket

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(
        get=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    ))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=connect))
    client = WebSocketIpcClient(timeout=1)
    try:
        old.messages.put(json.dumps(message))
        assert replaced.wait(1)
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
        assert client._reader.is_alive()
        assert old.closed and not new.closed
        assert not client._pending
    finally:
        client.close()


@pytest.mark.parametrize("owns_ipc", [True, False])
@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
def test_failed_control_registration_closes_only_owned_ipc(monkeypatch, owns_ipc, error_type):
    client, socket = make_client(monkeypatch)

    def fail_registration(command, data=None):
        raise error_type("registration failed")

    monkeypatch.setattr(client, "invoke", fail_registration)
    monkeypatch.setattr(ipc_module, "WebSocketIpcClient", lambda *args, **kwargs: client)
    try:
        with pytest.raises(error_type, match="registration failed"):
            ControlClient(None if owns_ipc else client)
        assert socket.closed == owns_ipc
        assert client._reader.is_alive() != owns_ipc
    finally:
        client.close()


def test_control_registration_preserves_original_error_when_cleanup_fails(monkeypatch):
    client, _ = make_client(monkeypatch)
    original_close = client.close

    def fail_registration(command, data=None):
        raise RuntimeError("registration failed")

    def fail_close():
        raise OSError("cleanup failed")

    monkeypatch.setattr(client, "invoke", fail_registration)
    monkeypatch.setattr(client, "close", fail_close)
    monkeypatch.setattr(ipc_module, "WebSocketIpcClient", lambda *args, **kwargs: client)
    try:
        with pytest.raises(RuntimeError, match="registration failed"):
            ControlClient()
    finally:
        original_close()


@pytest.mark.parametrize("request_id", [[], {}, True])
def test_malformed_response_fails_pending_request_once_and_next_call_recovers(monkeypatch, request_id):
    class MalformedSocket(FakeSocket):
        def send(self, value):
            request = json.loads(value)
            self.sent.append(request)
            self.messages.put(json.dumps({"requestId": request_id, "data": "wrong reply"}))

    old, new = MalformedSocket(), FakeSocket()
    opened = []

    def connect(*args, **kwargs):
        socket = old if not opened else new
        opened.append(socket)
        return socket

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(
        get=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
    ))
    monkeypatch.setitem(sys.modules, "websocket", types.SimpleNamespace(create_connection=connect))
    client = WebSocketIpcClient(timeout=1)
    try:
        with pytest.raises(ConnectionError, match="connection lost"):
            client.invoke("serial-port:read-command", {"command": "tact"})
        assert len(old.sent) == 1 and not new.sent
        assert not client._pending
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
    finally:
        client.close()


def test_ipc_response_accepts_integral_json_request_id(monkeypatch):
    client, socket = make_client(monkeypatch)

    def send(value):
        request = json.loads(value)
        socket.messages.put(json.dumps({"requestId": float(request["requestId"]), "data": "ok"}))

    socket.send = send
    try:
        assert client.invoke("serial-port:read-command", {"command": "tact"}) == "ok"
    finally:
        client.close()


def test_receive_timeout_preserves_connection_and_pending_request(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    sent = threading.Event()

    class TimeoutSocket(FakeSocket):
        def recv(self):
            if not entered.is_set():
                entered.set()
                assert release.wait(2)
                raise TimeoutError("idle receive deadline")
            return super().recv()

        def send(self, value):
            super().send(value)
            sent.set()

    client, socket = make_client(monkeypatch, TimeoutSocket())
    result = []

    def invoke():
        try:
            result.append(client.invoke("serial-port:read-command", {"command": "tact"}))
        except Exception as error:
            result.append(error)

    worker = threading.Thread(target=invoke)
    try:
        assert entered.wait(1)
        worker.start()
        assert sent.wait(1)
        release.set()
        worker.join(2)
        assert not worker.is_alive()
        assert result == ["ok"]
        assert not socket.closed and not client._pending
    finally:
        release.set()
        if worker.ident is not None:
            worker.join(2)
        client.close()


@pytest.mark.parametrize("disruption", ["reconnect", "duplicate"])
def test_completed_reply_is_not_overwritten_before_caller_resumes(monkeypatch, disruption):
    acknowledged = threading.Event()
    release = threading.Event()
    duplicate_consumed = threading.Event()

    class DuplicateSocket(FakeSocket):
        def send(self, value):
            request = json.loads(value)
            self.sent.append(request)
            self.messages.put(json.dumps({"requestId": request["requestId"], "data": "first"}))
            if disruption == "duplicate":
                self.messages.put(json.dumps({"requestId": request["requestId"], "data": "duplicate"}))
                self.messages.put("barrier")

        def recv(self):
            value = super().recv()
            if value == "barrier":
                duplicate_consumed.set()
                return json.dumps({"requestId": 0})
            return value

    client, socket = make_client(monkeypatch, DuplicateSocket())
    pending_type = ipc_module._PendingRequest
    result = []

    def held_request(event):
        request = pending_type(event)
        original_wait = event.wait

        def wait(timeout):
            ready = original_wait(timeout)
            if ready:
                acknowledged.set()
                assert release.wait(2)
            return ready

        event.wait = wait
        return request

    def invoke():
        try:
            result.append(client.invoke("serial-port:read-command", {"command": "tact"}))
        except Exception as error:
            result.append(error)

    worker = threading.Thread(target=invoke)
    monkeypatch.setattr(ipc_module, "_PendingRequest", held_request)
    try:
        worker.start()
        assert acknowledged.wait(1)
        if disruption == "reconnect":
            monkeypatch.setattr(client._websocket, "create_connection", lambda *args, **kwargs: FakeSocket())
            client.reconnect()
        else:
            assert duplicate_consumed.wait(1)
        release.set()
        worker.join(2)
        assert not worker.is_alive()
        assert result == ["first"]
        assert len(socket.sent) == 1 and not client._pending
    finally:
        release.set()
        worker.join(2)
        client.close()


def test_event_callback_can_close_client_without_joining_itself(monkeypatch):
    client, socket = make_client(monkeypatch)
    closed = threading.Event()

    def close(data):
        client.close()
        closed.set()

    client.subscribe("devices:changed", close)
    socket.messages.put(json.dumps({"cmdName": "devices:changed", "cmdType": "send", "data": {}}))
    try:
        assert closed.wait(1)
        client._reader.join(1)
        assert socket.closed and not client._reader.is_alive()
    finally:
        client.close()


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_reader_start_failure_closes_socket_and_preserves_error(monkeypatch, error_type, cleanup_fails):
    class Socket(FakeSocket):
        def close(self):
            super().close()
            if cleanup_fails:
                raise OSError("cleanup failed")

    socket = Socket()

    def fail_start(self):
        raise error_type("reader start failed")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    with pytest.raises(error_type, match="reader start failed"):
        make_client(monkeypatch, socket)
    assert socket.closed
