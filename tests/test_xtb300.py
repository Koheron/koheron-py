"""Exercise USB discovery and HID status reports without hardware."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from serial_support import QuerySerial

from koheron import xtb300
from koheron.controller import KoheronController, SerialAdapterInfo, detect_serial_adapter


def usb_port(**changes):
    return SimpleNamespace(**(dict(device="TEST", vid=0x04D8, pid=0x00DD, manufacturer="Koheron",
                                   product="XTB300-0 V1.0.0", serial_number="10011") | changes))


@pytest.mark.parametrize("changes", [
    {"vid": 1}, {"pid": 1}, {"manufacturer": "Microchip"}, {"product": "MCP2221A"},
    {"serial_number": None}, {"product": "XTB300"},
])
def test_factory_or_unidentified_bridges_never_get_capabilities(monkeypatch, changes):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [usb_port(**changes)])
    assert detect_serial_adapter("TEST") is None


def test_detection_handles_symlink_and_separates_adapter_serial(tmp_path, monkeypatch):
    target = tmp_path / "uart"
    target.touch()
    alias = tmp_path / "by-id"
    alias.symlink_to(target)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [usb_port(device=str(target))])
    adapter = detect_serial_adapter(str(alias))
    assert adapter == SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")
    assert adapter.supports_status
    assert not replace(adapter, product="XTB300-1 V1.0.0").supports_status


def test_duplicate_uart_serial_is_rejected(monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [usb_port(), usb_port(device="OTHER")])
    with pytest.raises(ValueError, match="ambiguous"):
        detect_serial_adapter("TEST")


def test_duplicate_factory_serials_remain_ordinary_uart_adapters(monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [
        usb_port(device=device, manufacturer="Microchip", product="MCP2221A") for device in ("TEST", "OTHER")])
    assert detect_serial_adapter("TEST") is None


class SimulatedDevice:
    def __init__(self):
        self.profile = [0, 8, 0, 0]
        self.persistent = [0, 8, 0, 0]
        self.hid_writes = []
        self.states = []
        self.buffer = bytearray()
        self.serial_writes = []
        self.baudrate = 115200
        self.timeout = 0.1
        self.port = "TEST"
        self.closed = False

    def exchange(self, report):
        self.hid_writes.append(report)
        response = bytearray(64)
        response[0] = report[0]
        if report[0] == 0xB0:
            assert report[1] == 1  # No persistent writes or other flash access.
            response[2] = 4
            response[4:8] = bytes(self.persistent)
        elif report[0] == 0x61:
            response[3] = 4
            response[22:26] = bytes(self.profile)
        elif report[0] == 0x51:
            for pin in (0, 2, 3):
                response[2 + pin * 2] = self.profile[pin] >> 4
        else:
            raise AssertionError(f"Unexpected HID command: {report.hex()}")
        return bytes(response)


def test_controller_property_keeps_usb_identity_separate(monkeypatch):
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [usb_port()])

    wire = QuerySerial({
        "IDN?": "Koheron,CTL300P,10002,V0.9.0", "version": "V0.9.0",
    })
    controller = KoheronController(transport=wire.transport)
    # A remote/custom transport does not inherit capabilities of a local UART.
    assert controller.serial_adapter is None
    controller._serial_port = "TEST"
    assert controller.serial_adapter.serial == "10011" and controller.actual_serial == "10002"
    controller.close()


@pytest.mark.parametrize("bad", [b"", bytes(64), bytes([0x61, 1]) + bytes(62)])
def test_bad_hid_responses_are_rejected(bad):
    bridge = xtb300.Xtb300Controller(lambda _: bad)
    with pytest.raises(xtb300.AdapterError, match="HID response"):
        bridge.runtime_profile()


@pytest.mark.parametrize("failure", [None, "claim", "drain", "short-write", "operation"])
def test_usb_backend_claims_only_hid_and_restores_kernel_driver(monkeypatch, failure):
    import usb.core
    import usb.util

    events = []
    device = SimulatedDevice()
    pending = []

    class Endpoint:
        bmAttributes = 3
        wMaxPacketSize = 64

        def __init__(self, address):
            self.bEndpointAddress = address

        def write(self, report, timeout):
            events.append("write")
            pending.append(device.exchange(report))
            return 63 if failure == "short-write" else 64

        def read(self, size, timeout):
            if timeout == 50:
                events.append("drain")
                if failure == "drain":
                    return bytes(64)
                raise usb.core.USBTimeoutError("idle")
            return pending.pop(0)

    class Interface(list):
        bInterfaceClass = 3
        bAlternateSetting = 0
        bInterfaceNumber = 2

    class UsbDevice:
        bus, address = 1, 2
        serial_number = "10011"
        manufacturer = "Koheron"
        product = "XTB300-0 V1.0.0"

        def get_active_configuration(self):
            return [Interface([Endpoint(0x83), Endpoint(0x03)])]

        def is_kernel_driver_active(self, number):
            assert number == 2
            return True

        def detach_kernel_driver(self, number):
            events.append(("detach", number))

        def attach_kernel_driver(self, number):
            events.append(("attach", number))

    usb_device = UsbDevice()
    monkeypatch.setattr(xtb300, "_linux_adapter_locations", lambda _: {(1, 2)})
    monkeypatch.setattr(usb.core, "find", lambda **_: [usb_device])
    monkeypatch.setattr(xtb300.sys, "platform", "linux")

    def claim(device, number):
        events.append(("claim", number))
        if failure == "claim":
            raise usb.core.USBError("busy")

    monkeypatch.setattr(usb.util, "claim_interface", claim)
    monkeypatch.setattr(usb.util, "release_interface", lambda d, n: events.append(("release", n)))
    monkeypatch.setattr(usb.util, "dispose_resources", lambda d: events.append("dispose"))
    error = None
    try:
        with xtb300.open_xtb300(SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")) as bridge:
            bridge.runtime_profile()
            if failure == "operation":
                raise KeyboardInterrupt
    except (xtb300.AdapterError, KeyboardInterrupt) as exc:
        error = exc
    assert (error is not None) == (failure is not None)
    assert events[:2] == [("detach", 2), ("claim", 2)]
    assert events[-2:] == [("attach", 2), "dispose"]
    assert (("release", 2) in events) == (failure != "claim")
    assert not device.states


def test_hid_pairing_rejects_duplicate_or_mismatched_usb_identity(monkeypatch):
    import usb.core
    import usb.util

    monkeypatch.setattr(xtb300.sys, "platform", "linux")
    adapter = SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")
    monkeypatch.setattr(xtb300, "_linux_adapter_locations", lambda _: {(1, 2)})
    device = SimpleNamespace(bus=1, address=2, serial_number="10011", manufacturer="Koheron", product=adapter.product)
    disposed = []
    monkeypatch.setattr(usb.util, "dispose_resources", lambda d: disposed.append(d))
    for matches in ([], [device, device], [SimpleNamespace(**(vars(device) | {"serial_number": "other"}))]):
        monkeypatch.setattr(usb.core, "find", lambda **_: matches)
        with pytest.raises(xtb300.AdapterError, match="uniquely pair"):
            with xtb300.open_xtb300(adapter):
                pytest.fail("Ambiguous adapter opened")
    assert len(disposed) == 3


def test_linux_hid_discovery_does_not_open_another_adapter(tmp_path, monkeypatch):
    import usb.core
    import usb.util

    adapter = SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")
    for index, serial in enumerate(("10011", "10012", "10013"), 2):
        directory = tmp_path / f"1-{index}"
        directory.mkdir()
        fields = dict(idVendor="04d8", idProduct="00dd", serial=serial,
                      manufacturer="Koheron", product=adapter.product, busnum="1", devnum=str(index))
        for name, value in fields.items():
            (directory / name).write_text(value + "\n")
    locations = xtb300._linux_adapter_locations(adapter, tmp_path)
    assert locations == {(1, 2)}
    monkeypatch.setattr(xtb300, "_linux_adapter_locations", lambda _: locations)
    monkeypatch.setattr(xtb300.sys, "platform", "linux")

    class OtherAdapter:
        bus, address = 1, 3

        @property
        def serial_number(self):
            pytest.fail("Discovery opened an unrelated adapter's USB descriptors")

    def selected_opened():
        raise RuntimeError("selected adapter opened")

    selected = SimpleNamespace(bus=1, address=2, serial_number=adapter.serial,
        manufacturer="Koheron", product=adapter.product, get_active_configuration=selected_opened)
    other = OtherAdapter()
    monkeypatch.setattr(usb.core, "find", lambda **_: [other, selected])
    disposed = []
    monkeypatch.setattr(usb.util, "dispose_resources", lambda d: disposed.append(d))
    with pytest.raises(RuntimeError, match="selected adapter opened"):
        with xtb300.open_xtb300(adapter):
            pytest.fail("The simulated selected device must stop before HID access")
    assert disposed == [other, selected]
