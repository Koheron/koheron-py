import json
import sys

import pytest
from serial_support import QuerySerial, SerialBuffer

import koheron.serial_cli as serial_cli
from koheron.controller import KoheronController, discovery


@pytest.fixture(autouse=True)
def offline_ports(monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [])


def test_read_until_prompt_handles_bytewise_reads():
    serial = SerialBuffer(b"value" + discovery.PROMPT)

    assert discovery._read_until_prompt(serial, timeout=1) == b"value"


def test_read_until_prompt_rejects_timeout_and_oversized_response(monkeypatch):
    clock = iter([0.0, 1.0])
    monkeypatch.setattr(discovery.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError, match="timed out"):
        discovery._read_until_prompt(SerialBuffer(), timeout=0.5)

    monkeypatch.setattr(discovery.time, "monotonic", lambda: 0.0)
    with pytest.raises(ValueError, match="maximum size"):
        discovery._read_until_prompt(SerialBuffer(b"abcd"), timeout=1, max_bytes=3)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_read_until_prompt_rejects_invalid_timeout(timeout):
    with pytest.raises(ValueError, match="finite positive"):
        discovery._read_until_prompt(SerialBuffer(), timeout=timeout)


def test_query_removes_echo_and_validates_response():
    serial = SerialBuffer(b"model\r\nCTL200" + discovery.PROMPT)
    assert discovery._query(serial, "model", timeout=1) == "CTL200"
    assert serial.writes == [b"model\r\n"]
    assert serial.flushed == 1

    with pytest.raises(ValueError, match="invalid response"):
        discovery._query(SerialBuffer(b"model\r\n" + discovery.PROMPT), "model", timeout=1)
    with pytest.raises(UnicodeError):
        discovery._query(SerialBuffer(b"model\r\n\xff" + discovery.PROMPT), "model", timeout=1)


def test_query_ignores_stale_output_until_matching_echo():
    serial = SerialBuffer(
        b"version\r\nV0\r\n>>\r\n" + b">>model\r\nCTL200" + discovery.PROMPT
    )

    assert discovery._query(serial, "model", timeout=1) == "CTL200"


@pytest.mark.parametrize("response", [b"CTL200", b"othermodel\r\nCTL200"])
def test_query_rejects_reply_without_matching_echo(response):
    with pytest.raises(TimeoutError, match="Koheron CLI command echo"):
        discovery._query(SerialBuffer(response + discovery.PROMPT), "model", timeout=0.01)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ("Koheron,CTL200,123,V1.2", ("CTL200", "123", "V1.2")),
        ("koheron, CTL300E, 456, V2.0", ("CTL300E", "456", "V2.0")),
    ],
)
def test_parse_idn(response, expected):
    assert discovery._parse_idn(response) == expected


@pytest.mark.parametrize(
    "response",
    ["", "Other,CTL200,123,V1", "Koheron,CTL200,123", "Koheron,CTL200,,V1"],
)
def test_parse_idn_rejects_invalid_responses(response):
    with pytest.raises(ValueError, match="not a Koheron"):
        discovery._parse_idn(response)


def test_probe_uses_idn_and_closes_port(monkeypatch):
    connection = QuerySerial({"IDN?": "Koheron,CTL200,123,V1.2"})
    options = []
    monkeypatch.setattr(discovery.time, "sleep", lambda delay: None)
    monkeypatch.setattr(
        "serial.Serial",
        lambda **kwargs: options.append(kwargs) or connection,
    )

    controller = discovery._probe("/dev/ttyUSB0", 115200, 0.5)

    assert controller == serial_cli.Controller("/dev/ttyUSB0", "CTL200", "123", "V1.2", 115200)
    assert connection.closed
    assert connection.reset_input_count == 1
    assert connection.reset_output_count == 1
    assert options[0]["timeout"] == 0.1
    if discovery.os.name != "nt":
        assert options[0]["exclusive"] is True


def test_probe_falls_back_to_legacy_queries(monkeypatch):
    connection = QuerySerial(
        {
            "IDN?": "unknown",
            "model": "CTL300E",
            "serial": "456",
            "version": "V2.0",
        }
    )
    monkeypatch.setattr(discovery.time, "sleep", lambda delay: None)
    monkeypatch.setattr("serial.Serial", lambda **kwargs: connection)

    controller = discovery._probe("/dev/ttyUSB1", 460800, 0.5)

    assert controller == serial_cli.Controller("/dev/ttyUSB1", "CTL300E", "456", "V2.0", 460800)
    assert connection.closed
    assert connection.writes == [b"IDN?\r\n", b"model\r\n", b"serial\r\n", b"version\r\n"]


def test_probe_closes_port_when_identification_fails(monkeypatch):
    connection = QuerySerial({})
    monkeypatch.setattr(discovery.time, "sleep", lambda delay: None)
    monkeypatch.setattr("serial.Serial", lambda **kwargs: connection)

    with pytest.raises(ValueError, match="invalid response"):
        discovery._probe("/dev/ttyUSB0", 115200, 0.5)

    assert connection.closed


def test_discover_retries_baudrates_and_deduplicates_ports(monkeypatch):
    class Port:
        def __init__(self, device):
            self.device = device

    monkeypatch.setattr(
        "serial.tools.list_ports.comports",
        lambda: [Port("/dev/ttyUSB1"), Port("/dev/ttyUSB0"), Port("/dev/ttyUSB0")],
    )
    attempts = []

    def probe(port, baudrate, timeout):
        attempts.append((port, baudrate, timeout))
        if port == "/dev/ttyUSB0" and baudrate == 115200:
            raise TimeoutError
        return serial_cli.Controller(port, "CTL200", port[-1], "V1", baudrate)

    monkeypatch.setattr(discovery, "_probe", probe)

    controllers = serial_cli._discover((), (115200, 115200, 460800), 0.25)

    assert [controller.port for controller in controllers] == ["/dev/ttyUSB0", "/dev/ttyUSB1"]
    assert attempts == [
        ("/dev/ttyUSB0", 115200, 0.25),
        ("/dev/ttyUSB0", 460800, 0.25),
        ("/dev/ttyUSB1", 115200, 0.25),
    ]


def test_explicit_scan_reports_port_access_failure(monkeypatch, runner):
    def deny(port, baudrate, timeout):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(discovery, "_probe", deny)
    result = runner.invoke(serial_cli.scan, ["--port", "TEST", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "connection_error"
    expected = "Access denied to TEST" if sys.platform == "win32" else "Permission denied for TEST"
    assert expected in error["message"]


def test_explicit_scan_does_not_hide_one_access_failure_behind_another_success(monkeypatch, runner):
    attempts = []

    def probe(port, baudrate, timeout):
        attempts.append(port)
        if port == "DENIED":
            raise PermissionError("Permission denied")
        return serial_cli.Controller(port, "CTL200", "123", "V1", baudrate)

    monkeypatch.setattr(discovery, "_probe", probe)
    result = runner.invoke(serial_cli.scan, ["--port", "DENIED", "--port", "GOOD", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "DENIED" in json.loads(result.stderr)["error"]["message"]
    assert "GOOD" in attempts


def test_explicit_scan_still_skips_unidentifiable_port(monkeypatch, runner):
    def unidentified(port, baudrate, timeout):
        raise TimeoutError("No Koheron reply")

    monkeypatch.setattr(discovery, "_probe", unidentified)
    result = runner.invoke(serial_cli.scan, ["--port", "TEST", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_explicit_scan_accepts_later_baud_after_access_error(monkeypatch, runner):
    def probe(port, baudrate, timeout):
        if baudrate == 115200:
            raise OSError("Transient read failure")
        return serial_cli.Controller(port, "CTL200", "123", "V1", baudrate)

    monkeypatch.setattr(discovery, "_probe", probe)
    result = runner.invoke(serial_cli.scan, ["--port", "TEST", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)[0]["baudrate"] == 460800


def test_automatic_scan_skips_inaccessible_port(monkeypatch, runner):
    class Port:
        device = "TEST"

    def deny(port, baudrate, timeout):
        raise PermissionError("denied")

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [Port()])
    monkeypatch.setattr(discovery, "_probe", deny)
    result = runner.invoke(serial_cli.scan, ["--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_scan_json_output(monkeypatch, runner):
    controller = serial_cli.Controller("COM3", "CTL200", "123", "V1", 115200)
    monkeypatch.setattr(serial_cli, "_discover", lambda ports, baudrates, timeout: [controller])

    result = runner.invoke(serial_cli.scan, ["--json"])

    assert result.exit_code == 0
    assert json.loads(result.output) == [
        {
            "port": "COM3",
            "model": "CTL200",
            "serial_number": "123",
            "firmware": "V1",
            "baudrate": 115200,
        }
    ]


@pytest.mark.parametrize("args", [["--timeout", "nan"], ["--timeout", "0"], ["--baudrate", "0"]])
def test_scan_rejects_invalid_options(runner, args):
    result = runner.invoke(serial_cli.scan, args)

    assert result.exit_code == 2
    assert "must be positive" in result.output


@pytest.mark.parametrize("args", [
    ["--timeout", "nan"],
    ["--baudrate", "oops"],
])
def test_scan_json_reports_option_errors_on_stderr(runner, args):
    result = runner.invoke(serial_cli.scan, [*args, "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    error = json.loads(result.stderr)
    assert error["schema_version"] == 1
    assert error["ok"] is False
    assert error["error"]["code"] == "usage_error"


def test_scan_json_reports_port_listing_failure_on_stderr(runner, monkeypatch):
    def fail(*args):
        raise PermissionError("Cannot list serial ports")

    monkeypatch.setattr(serial_cli, "_discover", fail)
    result = runner.invoke(serial_cli.scan, ["--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"] == {
        "code": "connection_error", "message": "Cannot list serial ports",
    }


def test_connect_reopens_identified_port_and_reads_legacy_board(monkeypatch):
    replies = {"IDN?": "Koheron,CTL200,0042,V0.19", "version": "V0.19", "rtact": "9995.5"}
    probe = QuerySerial(replies)
    session = QuerySerial(replies)

    def open_serial(port, baudrate, **kwargs):
        assert (port, baudrate) == ("COM7", 115200)
        return session if probe.closed else probe

    monkeypatch.setattr("serial.Serial", open_serial)
    monkeypatch.setattr(discovery.time, "sleep", lambda delay: None)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: pytest.fail("Only COM7 was requested"))
    with KoheronController.connect("SN0042", ports=["COM7"], model="CTL200") as ctl:
        assert probe.closed and not session.closed
        assert ctl.get("rtact") == 9995.5
    assert session.closed and probe.writes == [b"IDN?\r\n"]
    assert session.writes == [b"IDN?\r\n", b"version\r\n", b"rtact\r\n"]
