import struct

import pytest

import koheron.koheron as sdk
from koheron import Alpha250


class Response:
    def __init__(self, payload=None):
        self.payload = payload
        self.raise_count = 0

    def raise_for_status(self):
        self.raise_count += 1

    def json(self):
        return self.payload


class BufferedSocket:
    def __init__(self, payload=b""):
        self.payload = bytearray(payload)
        self.sent = []

    def recv_into(self, view):
        size = min(len(view), len(self.payload), 2)
        view[:size] = self.payload[:size]
        del self.payload[:size]
        return size

    def sendall(self, payload):
        self.sent.append(bytes(payload))


def test_instrument_status_checks_http_status_and_uses_timeout(monkeypatch):
    response = Response({"instruments": [], "live_instrument": None})
    calls = []
    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)

    assert sdk.instrument_status("controller", timeout=2.5) == response.payload
    assert calls == [("http://controller/api/instruments", {"timeout": 2.5})]
    assert response.raise_count == 1


@pytest.mark.parametrize("keyword", ["filename", "zip_path"])
def test_upload_can_run_archive_and_checks_both_responses(monkeypatch, tmp_path, keyword):
    archive = tmp_path / "example-instrument.zip"
    archive.write_bytes(b"zip")
    upload_response = Response()
    run_response = Response()
    calls = []

    def post(url, **kwargs):
        calls.append(("post", url, kwargs["timeout"], tuple(kwargs["files"])))
        return upload_response

    def get(url, **kwargs):
        calls.append(("get", url, kwargs["timeout"]))
        return run_response

    monkeypatch.setattr(sdk.requests, "post", post)
    monkeypatch.setattr(sdk.requests, "get", get)

    assert sdk.upload_instrument("controller", run=True, timeout=3, **{keyword: archive}) is run_response
    assert calls == [
        ("post", "http://controller/api/instruments/upload", 3, ("example-instrument.zip",)),
        ("get", "http://controller/api/instruments/run/example-instrument", 3),
    ]
    assert upload_response.raise_count == 1
    assert run_response.raise_count == 1


def test_upload_requires_exactly_one_path():
    with pytest.raises(TypeError, match="zip_path"):
        sdk.upload_instrument("controller")
    with pytest.raises(TypeError, match="filename"):
        sdk.upload_instrument("controller", "one.zip", filename="two.zip")


def test_upload_requires_zip_archive(tmp_path):
    archive = tmp_path / "instrument.tar"
    archive.write_bytes(b"archive")

    with pytest.raises(ValueError, match=r"\.zip"):
        sdk.upload_instrument("controller", archive, run=True)


def test_run_instrument_returns_checked_response(monkeypatch):
    response = Response()
    calls = []
    monkeypatch.setattr(
        sdk,
        "instrument_status",
        lambda host, timeout: {"instruments": ["demo"], "live_instrument": "other"},
    )
    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)

    assert sdk.run_instrument("controller", "demo", timeout=4) is response
    assert calls == [("http://controller/api/instruments/run/demo", {"timeout": 4})]
    assert response.raise_count == 1


def test_driver_keywords_follow_signature_order_before_sending(monkeypatch):
    client = object.__new__(sdk.KoheronClient)
    sent = []
    monkeypatch.setattr(client, "get_ids", lambda *args: (1, 2, []))
    monkeypatch.setattr(client, "send_command", lambda *args: sent.append(args))
    board = Alpha250(client)

    board.set_led(value=1)
    board.set_precision_dac(value=500, channel=2)
    with pytest.raises(TypeError):
        board.set_led(0, value=1)
    assert sent == [(1, 2, [], 1), (1, 2, [], 2, 500)]


def test_load_devices_accepts_sparse_ids_and_missing_arguments(monkeypatch):
    client = object.__new__(sdk.KoheronClient)
    sent = []
    monkeypatch.setattr(client, "send_command", lambda *args: sent.append(args))
    monkeypatch.setattr(client, "recv_json", lambda **kwargs: [{
        "class": "SparseDriver", "id": 42,
        "functions": [{"name": "read", "id": 3, "ret_type": "float"}],
    }])

    client.load_devices()

    assert sent == [(1, 1)]
    assert client.get_ids("SparseDriver", "read") == (42, 3, [])


@pytest.mark.parametrize(
    ("client_version", "server_version", "notice"),
    [
        ("1.9.0", "1.10.0", "upgrade"),
        ("1.10.0", "1.9.0", None),
        ("1.10.0", "1.10.1", None),
        ("1.10.0", "2.0.0", "upgrade"),
        ("2.0.0", "1.10.0", "older"),
        ("1.0.0", "0.24.0", "older"),
    ],
)
def test_koheron_client_checks_numeric_version_components(monkeypatch, capsys, client_version, server_version, notice):
    client = object.__new__(sdk.KoheronClient)
    sent = []
    monkeypatch.setattr(client, "send_command", lambda *args: sent.append(args))
    monkeypatch.setattr(client, "recv_string", lambda **kwargs: server_version)
    monkeypatch.setattr(sdk, "__version__", client_version)

    client.check_version()

    assert sent == [(1, 0)]
    output = capsys.readouterr().out
    if notice is None:
        assert not output
    else:
        assert "incompatible" in output and client_version in output and server_version in output
        assert ("pip install" in output) == (notice == "upgrade")


@pytest.mark.parametrize("connection", [
    {"host": "controller"},
    pytest.param({"unixsock": "/tmp/koheron-test.sock"}, marks=pytest.mark.skipif(
        not hasattr(sdk.socket, "AF_UNIX"), reason="Python has no Unix socket support")),
])
@pytest.mark.parametrize("failure,timeout", [
    (None, None), (None, 0.25), ("connect", 0.25),
    ("connect_interrupt", 0.25), ("handshake", 0.25), ("interrupt", 0.25),
])
def test_socket_connection_setup_and_failure_cleanup(monkeypatch, connection, failure, timeout):
    events = []

    class Socket:
        closed = False

        def settimeout(self, timeout):
            events.append(("timeout", timeout))

        def setsockopt(self, *args):
            events.append(("option", args))

        def getsockopt(self, *args):
            return 1

        def connect(self, address):
            events.append(("connect", address))
            if failure == "connect":
                raise TimeoutError("connect timed out")
            if failure == "connect_interrupt":
                raise KeyboardInterrupt

        def close(self):
            self.closed = True

    def handshake(client):
        events.append(("handshake", None))
        if failure == "handshake":
            raise TimeoutError("handshake timed out")
        if failure == "interrupt":
            raise KeyboardInterrupt

    socket = Socket()
    monkeypatch.setattr(sdk.socket, "socket", lambda *args: events.append(("socket", args)) or socket)
    monkeypatch.setattr(sdk.KoheronClient, "check_version", handshake)
    monkeypatch.setattr(sdk.KoheronClient, "load_devices", lambda self: events.append(("devices", None)))

    if failure:
        expected = {
            "connect": sdk.ConnectionError, "handshake": TimeoutError,
            "interrupt": KeyboardInterrupt, "connect_interrupt": KeyboardInterrupt,
        }[failure]
        with pytest.raises(expected) as caught:
            sdk.KoheronClient(**connection, timeout=timeout)
        if failure == "connect":
            assert isinstance(caught.value.__cause__, TimeoutError)
            assert str(caught.value) == (
                "Failed to connect to controller:36000 : connect timed out" if "host" in connection else
                "Failed to connect to unix socket address /tmp/koheron-test.sock"
            )
        assert socket.closed
    else:
        with sdk.KoheronClient(**connection, timeout=timeout) as client:
            assert client.is_connected
            assert not socket.closed
        assert socket.closed
        assert client.sock is None and not client.is_connected
        client.close()
    expected_setup = [("socket", (
        sdk.socket.AF_INET if "host" in connection else sdk.socket.AF_UNIX, sdk.socket.SOCK_STREAM,
    ))]
    if timeout is not None:
        expected_setup.append(("timeout", timeout))
    if "host" in connection:
        expected_setup += [
            ("option", (sdk.socket.SOL_SOCKET, sdk.socket.SO_RCVBUF, 4 * 1024 * 1024)),
            ("option", (sdk.socket.IPPROTO_TCP, sdk.socket.TCP_NODELAY, 1)),
        ]
    expected_setup.append(("connect", connection.get("unixsock", ("controller", 36000))))
    if failure not in {"connect", "connect_interrupt"}:
        expected_setup.append(("handshake", None))
    if failure is None:
        expected_setup.append(("devices", None))
    assert events == expected_setup


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_invalid_socket_timeout_fails_before_opening_socket(monkeypatch, timeout):
    def unexpected_socket(*args):
        raise AssertionError("must validate before opening a socket")

    monkeypatch.setattr(sdk.socket, "socket", unexpected_socket)
    with pytest.raises(ValueError, match="finite positive"):
        sdk.KoheronClient("controller", timeout=timeout)
    monkeypatch.setattr(sdk.requests, "get", lambda *a, **kw: pytest.fail("unexpected HTTP request"))
    with pytest.raises(ValueError, match="finite positive"):
        sdk.connect("controller", restart=True, timeout=timeout)


def test_command_frames_preserve_empty_argument_compatibility():
    assert sdk.make_command(1, 2) == bytearray(struct.pack(">IHHQ", 0, 1, 2, 0))
    assert sdk.make_command(1, 2, []) == bytearray(struct.pack(">IHH", 0, 1, 2))


def test_send_command_without_arguments_sends_only_header():
    socket = BufferedSocket()
    client = object.__new__(sdk.KoheronClient)
    client.sock = socket

    client.send_command(1, 2)
    client.send_command(1, 3)

    assert socket.sent == [
        struct.pack(">IHH", 0, 1, 2),
        struct.pack(">IHH", 0, 1, 3),
    ]


def test_recv_all_handles_partial_reads_and_closed_socket():
    client = object.__new__(sdk.KoheronClient)
    client.sock = BufferedSocket(b"abcdef")
    assert client.recv_all(6) == b"abcdef"

    with pytest.raises(sdk.ConnectionError, match="connection broken"):
        client.recv_all(1)

    client.sock = None
    with pytest.raises(sdk.ConnectionError, match="closed"):
        client.recv_all(1)


def test_dynamic_payload_rejects_invalid_reserved_header():
    header = struct.pack(">IHHI", 1, 2, 3, 0)
    client = object.__new__(sdk.KoheronClient)
    client.sock = BufferedSocket(header)

    with pytest.raises(sdk.ConnectionError, match="Invalid protocol header"):
        client.recv_dynamic_payload()


@pytest.mark.parametrize("name,encoded", [
    ("fft #1", "fft%20%231"), ("a/b?c%", "a%2Fb%3Fc%25"), ("温度", "%E6%B8%A9%E5%BA%A6"),
])
def test_run_instrument_encodes_name_as_one_url_segment(monkeypatch, name, encoded):
    response = Response()
    calls = []
    monkeypatch.setattr(sdk, "instrument_status", lambda *args, **kwargs: {
        "instruments": [name], "live_instrument": None,
    })
    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)
    assert sdk.run_instrument("controller", name, timeout=2) is response
    assert calls == [(f"http://controller/api/instruments/run/{encoded}", {"timeout": 2})]


def test_upload_run_encodes_archive_basename(monkeypatch, tmp_path):
    archive = tmp_path / "fft #1.zip"
    archive.write_bytes(b"zip")
    response = Response()
    calls = []
    monkeypatch.setattr(sdk.requests, "post", lambda *args, **kwargs: response)
    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append((url, kwargs)) or response)
    assert sdk.upload_instrument("controller", archive, run=True, timeout=2) is response
    assert calls == [("http://controller/api/instruments/run/fft%20%231", {"timeout": 2})]


@pytest.mark.parametrize("restart", [False, True])
def test_run_without_name_or_active_instrument_never_sends_run_request(monkeypatch, restart):
    calls = []
    response = Response({"instruments": ["fft"], "live_instrument": None})
    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append(url) or response)
    with pytest.raises(ValueError, match="No instrument is running; specify an instrument name"):
        sdk.run_instrument("controller", restart=restart)
    assert calls == ["http://controller/api/instruments"]


def test_unavailable_unix_sockets_report_tcp_alternative(monkeypatch):
    monkeypatch.delattr(sdk.socket, "AF_UNIX", raising=False)
    monkeypatch.setattr(sdk.socket, "socket", lambda *args: pytest.fail("Socket was opened"))
    with pytest.raises(ValueError, match="Unix sockets are unavailable.*use host for TCP"):
        sdk.KoheronClient(unixsock="unused.sock")


def test_controller_import_defers_sdk_and_preserves_package_exports():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", """
import sys
import koheron
from koheron import KoheronController
from koheron.controller import KoheronController as Controller

assert KoheronController is Controller
assert set(koheron.__all__) <= set(dir(koheron))
assert not {"numpy", "requests", "koheron.alpha250", "koheron.koheron"}.intersection(sys.modules)
assert not hasattr(koheron, "missing_export")

from koheron import *
for name in koheron.__all__:
    if name not in ("KoheronController", "__version__"):
        module = koheron.alpha250 if name == "Alpha250" else koheron.koheron
        assert globals()[name] is getattr(module, name) is getattr(koheron, name)
"""], check=True)
