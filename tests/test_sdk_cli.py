import json
import struct

import pytest
import requests

import koheron.koheron as sdk
from koheron.cli import cli


@pytest.fixture
def server(monkeypatch):
    commands = [{
        "class": "Alpha", "id": 2,
        "functions": [{"name": "read", "id": 1, "args": [{"name": "channel", "type": "uint32_t"}],
                       "ret_type": "float"}],
    }]

    def frame(device, command, value):
        payload = value.encode()
        return struct.pack(">IHHI", 0, device, command, len(payload)) + payload

    class Socket:
        def __init__(self):
            self.payload = bytearray(frame(1, 0, "99.0.0") + frame(1, 1, json.dumps(commands)))
            self.sent = []
            self.timeout = None
            self.address = None
            self.closed = False

        def settimeout(self, timeout):
            self.timeout = timeout

        def setsockopt(self, *args):
            pass

        def getsockopt(self, *args):
            return 1

        def connect(self, address):
            self.address = address

        def sendall(self, payload):
            self.sent.append(payload)

        def recv_into(self, view):
            size = min(len(view), len(self.payload), 3)
            view[:size] = self.payload[:size]
            del self.payload[:size]
            return size

        def close(self):
            self.closed = True

    socket = Socket()
    monkeypatch.setattr(sdk.socket, "socket", lambda *args: socket)
    return socket, commands


@pytest.mark.parametrize("options, http_timeout, socket_timeout", [
    ({}, 10.0, None),
    ({"timeout": 0.25}, 0.25, 0.25),
])
def test_connect_timeout_applies_to_http_and_tcp(server, monkeypatch, options, http_timeout, socket_timeout):
    socket, _ = server
    calls = []

    def get(url, timeout):
        calls.append((url, timeout))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"live_instrument":"demo"}'
        return response

    monkeypatch.setattr(sdk.requests, "get", get)
    with sdk.connect("controller", "demo", True, **options) as client:
        assert client.devices_idx == {"Alpha": 2}
        assert socket.timeout == socket_timeout
    assert calls == [
        ("http://controller/api/instruments", http_timeout),
        ("http://controller/api/instruments/run/demo", http_timeout),
    ]
    assert socket.closed


@pytest.mark.parametrize("command", ["devices", "commands"])
def test_json_discovery_uses_real_sdk_and_captures_version_notice(runner, server, command):
    socket, commands = server
    result = runner.invoke(cli, ["--host", "controller", command, "--timeout", "0.25", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["ok"] is True
    assert document["host"] == "controller"
    expected = {"devices": [{"name": "Alpha", "id": 2}]} if command == "devices" else {"commands": commands}
    assert document["result"] == expected
    assert "incompatible" in document["messages"][0]
    assert socket.timeout == 0.25
    assert socket.address == ("controller", 36000)
    assert socket.closed


@pytest.mark.parametrize("command", ["devices", "commands"])
def test_discovery_accepts_sparse_driver_id_and_missing_args(runner, server, command):
    socket, commands = server
    commands[0]["id"] = 42
    commands[0]["functions"][0].pop("args")
    version = b"99.0.0"
    metadata = json.dumps(commands).encode()
    socket.payload = bytearray(
        struct.pack(">IHHI", 0, 1, 0, len(version)) + version
        + struct.pack(">IHHI", 0, 1, 1, len(metadata)) + metadata
    )

    result = runner.invoke(cli, ["--host", "controller", command, "--json"])

    assert result.exit_code == 0, result.output
    expected = {"devices": [{"name": "Alpha", "id": 42}]} if command == "devices" else {"commands": commands}
    assert json.loads(result.stdout)["result"] == expected
    assert socket.closed


def test_human_commands_show_signature_with_diagnostics_on_stderr(runner, server):
    result = runner.invoke(cli, ["--host", "controller", "commands", "--device", "Alpha"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "Alpha (ID 2)\n  read(uint32_t channel) -> float\n"
    assert "incompatible" in result.stderr


def test_unknown_device_is_actionable_and_closes(runner, server):
    socket, _ = server
    result = runner.invoke(cli, ["--host", "controller", "commands", "--device", "Absent", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    document = json.loads(result.stderr)
    assert document["error"]["code"] == "usage_error"
    assert "available: Alpha" in document["error"]["message"]
    assert "incompatible" in document["messages"][0]
    assert socket.closed


@pytest.mark.parametrize("failure,code,exit_code", [
    (TimeoutError("response timed out"), "timeout", 3),
    (ConnectionRefusedError("connection refused"), "connection_error", 1),
    (KeyboardInterrupt(), "interrupted", 130),
])
def test_network_failures_close_socket_and_emit_one_error(runner, server, monkeypatch, failure, code, exit_code):
    socket, _ = server

    def fail(view):
        raise failure

    monkeypatch.setattr(socket, "recv_into", fail)
    result = runner.invoke(cli, ["--host", "controller", "devices", "--json"])

    assert result.exit_code == exit_code, result.output
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == code
    assert socket.closed


def test_wrapped_connect_timeout_keeps_timeout_exit_code(runner, server, monkeypatch):
    socket, _ = server

    def fail(address):
        raise TimeoutError("connection timed out")

    monkeypatch.setattr(socket, "connect", fail)
    result = runner.invoke(cli, ["--host", "controller", "devices", "--json"])

    assert result.exit_code == 3
    assert json.loads(result.stderr)["error"]["code"] == "timeout"
    assert socket.closed


def test_malformed_server_json_is_reported_as_protocol_error(runner, server):
    socket, _ = server
    version = sdk.__version__.encode()
    socket.payload = bytearray(
        struct.pack(">IHHI", 0, 1, 0, len(version)) + version
        + struct.pack(">IHHI", 0, 1, 1, 1) + b"{"
    )
    result = runner.invoke(cli, ["--host", "controller", "devices", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "protocol_error"
    assert socket.closed


@pytest.mark.parametrize("arguments", [
    ["devices", "--timeout", "0"], ["commands", "--timeout", "nan"],
    ["run", "demo", "--timeout", "inf"], ["run", "demo", "--bad-option"],
    ["upload", "/nonexistent-koheron-test/demo.zip"],
])
def test_invalid_options_fail_without_network(runner, server, arguments):
    socket, _ = server
    result = runner.invoke(cli, ["--host", "controller", *arguments, "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "usage_error"
    assert socket.address is None


@pytest.mark.parametrize("command", ["devices", "commands", "run"])
def test_missing_host_is_a_usage_error(runner, server, command):
    socket, _ = server
    result = runner.invoke(cli, [command, "--json"], env={"HOST": ""})

    assert result.exit_code == 2
    assert "--host" in json.loads(result.stderr)["error"]["message"]
    assert socket.address is None


@pytest.mark.parametrize("command", ["run", "upload"])
@pytest.mark.parametrize("failure,code,exit_code", [
    (requests.Timeout("HTTP request timed out"), "timeout", 3),
    (requests.HTTPError("HTTP 503"), "http_error", 1),
])
def test_http_mutations_are_not_retried(runner, monkeypatch, tmp_path, command, failure, code, exit_code):
    calls = []

    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        raise failure

    if command == "run":
        monkeypatch.setattr(sdk, "run_instrument", fail)
        arguments = ["run", "demo"]
    else:
        archive = tmp_path / "demo.zip"
        archive.write_bytes(b"zip")
        monkeypatch.setattr(sdk, "upload_instrument", fail)
        arguments = ["upload", str(archive)]
    result = runner.invoke(cli, ["--host", "controller", *arguments, "--timeout", "2.5", "--json"])

    assert result.exit_code == exit_code, result.output
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == code
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == 2.5


def test_run_missing_instrument_preserves_sdk_diagnostics_as_json(runner, monkeypatch):
    monkeypatch.setattr(sdk, "instrument_status", lambda *args, **kwargs: {
        "instruments": ["available"], "live_instrument": "available",
    })
    result = runner.invoke(cli, ["--host", "controller", "run", "absent", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    document = json.loads(result.stderr)
    assert document["error"]["code"] == "invalid_value"
    assert "- available" in document["messages"]


@pytest.mark.parametrize("restart", [True, False])
def test_run_uses_real_sdk_and_reports_whether_it_restarted_the_instrument(runner, monkeypatch, restart):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"instruments": ["demo"], "live_instrument": "demo"}

    def get(url, **kwargs):
        calls.append((url, kwargs["timeout"]))
        return Response()

    monkeypatch.setattr(sdk.requests, "get", get)
    result = runner.invoke(cli, ["--host", "controller", "run", "demo", "--timeout", "2.5", "--json",
                                 *(["--restart"] if restart else [])])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["result"] == {
        "instrument": "demo", "restart_requested": restart, "changed": restart,
    }
    expected = [("http://controller/api/instruments", 2.5)]
    if restart:
        expected.append(("http://controller/api/instruments/run/demo", 2.5))
    assert calls == expected


def test_upload_json_uses_real_sdk_and_reports_run_request(runner, monkeypatch, tmp_path):
    archive = tmp_path / "demo.zip"
    archive.write_bytes(b"zip")
    calls = []

    class Response:
        def raise_for_status(self):
            pass

    def post(url, **kwargs):
        calls.append(("POST", url, kwargs["timeout"]))
        return Response()

    def get(url, **kwargs):
        calls.append(("GET", url, kwargs["timeout"]))
        return Response()

    monkeypatch.setattr(sdk.requests, "post", post)
    monkeypatch.setattr(sdk.requests, "get", get)
    result = runner.invoke(cli, ["--host", "controller", "upload", str(archive), "--run", "--timeout", "5", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert json.loads(result.stdout)["result"] == {"archive": str(archive), "run_requested": True}
    assert calls == [
        ("POST", "http://controller/api/instruments/upload", 5.0),
        ("GET", "http://controller/api/instruments/run/demo", 5.0),
    ]


def test_deployment_commands_are_visible_in_main_help(runner):
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "  upload " in result.stdout and "  run " in result.stdout


@pytest.mark.parametrize("restart", [False, True])
def test_run_without_active_instrument_reports_error_without_deploying(runner, monkeypatch, restart):
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"instruments": ["fft"], "live_instrument": None}

    monkeypatch.setattr(sdk.requests, "get", lambda url, **kwargs: calls.append(url) or Response())
    result = runner.invoke(cli, ["--host", "controller", "run", "--json", *(["--restart"] if restart else [])])
    assert result.exit_code == 2
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "invalid_value"
    assert "No instrument is running" in error["message"]
    assert calls == ["http://controller/api/instruments"]
