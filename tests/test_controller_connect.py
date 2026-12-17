import errno
from types import SimpleNamespace

import pytest
from serial_support import QuerySerial

from koheron.controller import (
    DeviceIdentityError,
    FirmwareIdentificationError,
    KoheronController,
    discovery,
)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected enumeration or connection")

    monkeypatch.setattr("serial.Serial", unexpected)
    monkeypatch.setattr("serial.tools.list_ports.comports", unexpected)
    monkeypatch.setattr("koheron.controller.transport.WebSocketIpcClient", unexpected)


@pytest.fixture
def local(monkeypatch):
    attempts = []
    opened = []
    serials = {"COM2": "123", "COM3": "00123"}
    wire = QuerySerial({"IDN?": "Koheron,CTL200,00123,V0.19", "version": "V0.19", "rtact": "9995"})

    def probe(port, baudrate, timeout):
        attempts.append((port, baudrate))
        if port == "COM1":
            raise OSError(errno.EBUSY, "busy")
        if port == "COM3" and baudrate == 115200:
            raise TimeoutError()
        return discovery.Controller(port, "CTL200", serials[port], "V0.19", baudrate)

    def connect(port, baudrate, timeout):
        opened.append((port, baudrate, timeout))
        return wire

    monkeypatch.setattr(discovery, "_probe", probe)
    monkeypatch.setattr("serial.Serial", connect)
    return attempts, opened, serials, wire


def test_serial_search_uses_detected_rate_and_checks_open_identity(local, monkeypatch):
    attempts, opened, _, wire = local
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        SimpleNamespace(device=port) for port in ("COM3", "COM2", "COM1", "COM3")
    ])
    with KoheronController.connect(serial="sn00123", model="CTL200", firmware="v0", timeout=2) as ctl:
        assert ctl.actual_serial == "00123" and ctl.get("rtact") == 9995
    assert attempts == [("COM1", 115200), ("COM1", 460800), ("COM2", 115200), ("COM3", 115200), ("COM3", 460800)]
    assert opened == [("COM3", 460800, 2)] and wire.closed
    assert wire.sent_lines == ["IDN?", "version", "rtact"]


def test_port_subset_and_integer_serial(local):
    attempts, opened, _, wire = local
    wire.replies["IDN?"] = "Koheron,CTL200,123,V0.19"
    with KoheronController.connect(123, ports=["COM2", "COM2"]) as ctl:
        assert ctl.actual_serial == "123"
    assert attempts == [("COM2", 115200)] and opened == [("COM2", 115200, 1.0)]


def test_duplicate_serial_does_not_open_either_port(local):
    _, opened, serials, _ = local
    serials["COM2"] = "00123"
    with pytest.raises(DeviceIdentityError, match="Multiple ports.*COM2, COM3"):
        KoheronController.connect("00123", ports=["COM2", "COM3"])
    assert not opened


@pytest.mark.parametrize(("ports", "hint"), [(["COM1"], "busy"), (["COM2"], "No board reported SN00123")])
def test_missing_serial_with_access_diagnostics(local, ports, hint):
    _, opened, _, _ = local
    with pytest.raises(DeviceIdentityError, match=hint):
        KoheronController.connect("00123", ports=ports)
    assert not opened


@pytest.mark.parametrize(("options", "error"), [
    ({}, DeviceIdentityError), ({"model": "TEC200"}, FirmwareIdentificationError),
    ({"firmware": "v1"}, FirmwareIdentificationError),
])
def test_changed_board_or_wrong_requirements_close_connection(local, options, error):
    _, _, _, wire = local
    wire.replies["IDN?"] = "Koheron,CTL200,987,V0.19"
    with pytest.raises(error):
        KoheronController.connect("00123", ports=["COM3"], **options)
    expected = ["IDN?"] if "model" in options else ["IDN?", "version"]
    assert wire.closed and wire.sent_lines == expected


@pytest.mark.parametrize("options", [
    {"serial": ""}, {"serial": "SN"}, {"serial": "1 2"}, {"serial": True}, {"serial": -1},
    {"ports": []}, {"ports": "COM3"}, {"ports": [""]}, {"timeout": float("nan")},
    {"firmware": "v3"}, {"server": " "}, {"server": "localhost", "ports": ["COM1"]},
])
def test_invalid_search_never_probes(options):
    with pytest.raises(ValueError):
        KoheronController.connect(**{"serial": 123, **options})
