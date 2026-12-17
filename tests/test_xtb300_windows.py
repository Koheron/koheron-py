"""Windows COM metadata and native HID reports, without opening hardware."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from test_xtb300 import SimulatedDevice, usb_port

from koheron import xtb300
from koheron.controller import SerialAdapterInfo, detect_serial_adapter
from koheron.xtb300 import AdapterError

ADAPTER = SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")


@pytest.fixture
def windows_hid(monkeypatch):
    simulated = SimulatedDevice()
    events = []
    pending = []
    entry = dict(vendor_id=0x04D8, product_id=0x00DD, serial_number="10011",
                 manufacturer_string="Koheron", product_string=ADAPTER.product,
                 interface_number=2, path=b"paired-hid")

    class Device:
        def open_path(self, path):
            assert path == b"paired-hid"
            events.append("open")

        def get_serial_number_string(self):
            return entry["serial_number"]

        def get_manufacturer_string(self):
            return entry["manufacturer_string"]

        def get_product_string(self):
            return entry["product_string"]

        def read(self, size, timeout_ms):
            assert size == 64 and timeout_ms in (50, 2000)
            return list(pending.pop(0)) if pending else []

        def write(self, report):
            assert len(report) == 65 and report[0] == 0
            pending.append(simulated.exchange(report[1:]))
            return len(report)

        def close(self):
            events.append("close")

    entries = [entry]

    def enumerate_hid(vid, pid):
        assert (vid, pid) == (0x04D8, 0x00DD)
        return entries

    hid = SimpleNamespace(enumerate=enumerate_hid, device=Device)
    monkeypatch.setitem(sys.modules, "hid", hid)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        usb_port(device="COM7", product=None, manufacturer="Microsoft")])
    monkeypatch.setattr(xtb300.sys, "platform", "win32")
    return hid, entries, simulated, events, pending


def test_windows_pairs_com_parent_serial_with_branded_hid_metadata(windows_hid):
    assert detect_serial_adapter("COM7") == ADAPTER
    assert windows_hid[3] == []  # No control handle or command reports.


@pytest.mark.parametrize("change", [
    {"serial_number": "other"}, {"manufacturer_string": "Microchip"},
    {"product_string": "MCP2221A"}, {"product_string": None},
])
def test_windows_rejects_unbranded_or_unpaired_hid(windows_hid, change):
    windows_hid[1][0].update(change)
    assert detect_serial_adapter("COM7") is None


def test_windows_duplicate_hid_identity_is_rejected_before_open(windows_hid):
    windows_hid[1].append(dict(windows_hid[1][0]))
    with pytest.raises(ValueError, match="ambiguous"):
        detect_serial_adapter("COM7")
    with pytest.raises(AdapterError, match="uniquely pair"):
        with xtb300.open_xtb300(ADAPTER):
            pytest.fail("Opened duplicate HID")
    assert not windows_hid[3]


def test_windows_native_hid_preserves_report_framing_and_closes(windows_hid):
    with xtb300.open_xtb300(ADAPTER) as bridge:
        assert bridge.runtime_profile() == b"\0\x08\0\0"
    assert windows_hid[3] == ["open", "close"]
    assert windows_hid[2].persistent == [0, 8, 0, 0]


@pytest.mark.parametrize("failure", ["open", "identity", "short-write", "timeout", "short-read", "read", "drain"])
def test_windows_native_hid_failures_close_handle(windows_hid, monkeypatch, failure):
    hid, _, _, events, _ = windows_hid
    if failure == "open":
        def open_path(self, path):
            raise OSError("busy")
        monkeypatch.setattr(hid.device, "open_path", open_path)
    elif failure == "identity":
        monkeypatch.setattr(hid.device, "get_serial_number_string", lambda self: "different")
    elif failure == "short-write":
        monkeypatch.setattr(hid.device, "write", lambda self, report: 64)
    elif failure in ("timeout", "short-read", "read", "drain"):
        def read(self, size, timeout_ms):
            if failure == "drain":
                return [0] * 64
            if timeout_ms == 50:
                return []
            if failure == "read":
                raise OSError("unplugged")
            return [] if failure == "timeout" else [0x61] * 63
        monkeypatch.setattr(hid.device, "read", read)
    with pytest.raises(AdapterError):
        with xtb300.open_xtb300(ADAPTER) as bridge:
            bridge.runtime_profile()
    assert events[-1] == "close"


def test_windows_interruption_still_closes_hid(windows_hid):
    with pytest.raises(KeyboardInterrupt):
        with xtb300.open_xtb300(ADAPTER):
            raise KeyboardInterrupt
    assert windows_hid[3] == ["open", "close"]


def test_windows_missing_optional_dependency_is_actionable(windows_hid, monkeypatch):
    monkeypatch.setitem(sys.modules, "hid", None)
    assert detect_serial_adapter("COM7") is None
    with pytest.raises(AdapterError, match=r"koheron\[xtb300\]"):
        with xtb300.open_xtb300(ADAPTER):
            pytest.fail("HIDAPI missing")


def test_windows_missing_parent_serial_never_guesses_from_one_hid(windows_hid, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        usb_port(device="COM7", product=None, serial_number=None)])
    assert detect_serial_adapter("COM7") is None
    assert windows_hid[3] == []


def test_windows_duplicate_com_parent_serial_is_rejected(windows_hid, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        usb_port(device=port, product=None) for port in ("COM7", "COM8")])
    with pytest.raises(ValueError, match="UART serial is ambiguous"):
        detect_serial_adapter("COM7")
    assert windows_hid[3] == []


def test_windows_duplicate_factory_serials_remain_ordinary_uarts(windows_hid, monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        usb_port(device=port, product=None) for port in ("COM7", "COM8")])
    windows_hid[1][0].update(manufacturer_string="Microchip", product_string="MCP2221A")
    windows_hid[1].append(dict(windows_hid[1][0]))
    assert detect_serial_adapter("COM7") is None
    assert windows_hid[3] == []


def test_windows_enumeration_failure_never_opens_device(windows_hid, monkeypatch):
    def enumerate_hid(vid, pid):
        raise OSError("device enumeration unavailable")
    monkeypatch.setattr(windows_hid[0], "enumerate", enumerate_hid)
    assert detect_serial_adapter("COM7") is None
    with pytest.raises(AdapterError, match="Windows HID access failed"):
        with xtb300.open_xtb300(ADAPTER):
            pytest.fail("Opened HID after enumeration failure")
    assert windows_hid[3] == []
