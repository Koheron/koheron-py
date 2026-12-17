"""XTB300 MCP2221A HID status reads."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .controller.serial_adapter import XTB300_PID, XTB300_VID, SerialAdapterInfo


class AdapterError(Exception):
    """USB adapter communication or identity check failed."""


class Xtb300Controller:
    def __init__(self, exchange: Callable[[bytes], bytes]) -> None:
        self._exchange = exchange

    def command(self, payload: list[int]) -> bytes:
        report = bytes(payload).ljust(64, b"\0")
        if len(report) != 64:
            raise AdapterError("XTB300 HID command must fit in 64 bytes")
        response = bytes(self._exchange(report))
        if len(response) != 64 or response[0] != report[0] or response[1] != 0:
            raise AdapterError("Invalid or timed-out XTB300 HID response")
        return response

    def persistent_profile(self) -> bytes:
        response = self.command([0xB0, 1])
        if response[2] != 4:
            raise AdapterError("Invalid XTB300 persistent GPIO profile")
        return response[4:8]

    def runtime_profile(self) -> bytes:
        response = self.command([0x61])
        if response[3] != 4:
            raise AdapterError("Invalid XTB300 runtime GPIO profile")
        return response[22:26]


def _linux_adapter_locations(
    adapter: SerialAdapterInfo, sysfs: Path = Path("/sys/bus/usb/devices"),
) -> set[tuple[int, int]]:
    """Select from kernel metadata without opening other adapters' USB handles."""
    locations = set()
    for entry in sysfs.iterdir():
        try:
            if (int((entry / "idVendor").read_text().strip(), 16) == XTB300_VID
                    and int((entry / "idProduct").read_text().strip(), 16) == XTB300_PID
                    and (entry / "serial").read_text().strip() == adapter.serial
                    and (entry / "manufacturer").read_text().strip() == "Koheron"
                    and (entry / "product").read_text().strip() == adapter.product):
                locations.add((int((entry / "busnum").read_text()),
                               int((entry / "devnum").read_text())))
        except (OSError, ValueError):
            continue  # An interface directory, unrelated device, or USB removal.
    return locations


@contextmanager
def open_xtb300(adapter: SerialAdapterInfo) -> Iterator[Xtb300Controller]:
    """Open paired HID, preserving CDC and the operating system's drivers."""
    if not adapter.supports_status:
        raise AdapterError(f"Unsupported XTB300 GPIO profile: {adapter.product}")
    if sys.platform == "win32":
        with _open_windows_hid(adapter) as bridge:
            yield bridge
        return
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise AdapterError("XTB300 control requires 'pip install koheron[xtb300]' and libusb-1.0") from exc

    devices: list[Any] = []
    device: Any = None
    detached = claimed = False
    interface_number = 0
    try:
        locations = _linux_adapter_locations(adapter) if sys.platform.startswith("linux") else None
        devices = list(usb.core.find(find_all=True, idVendor=XTB300_VID, idProduct=XTB300_PID))
        matches = [item for item in devices
                   if (locations is None or (item.bus, item.address) in locations)
                   and item.serial_number == adapter.serial
                   and item.manufacturer == "Koheron" and item.product == adapter.product]
        if len(matches) != 1:
            raise AdapterError("Cannot uniquely pair the selected XTB300 UART and HID")
        device = matches[0]
        for item in devices:
            if item is not device:
                usb.util.dispose_resources(item)
        devices = [device]
        # set_configuration() can reset the CDC UART, so use the active configuration.
        interfaces = [item for item in device.get_active_configuration()
                      if item.bInterfaceClass == 3 and item.bAlternateSetting == 0]
        if len(interfaces) != 1:
            raise AdapterError("Expected one XTB300 HID interface")
        interface = interfaces[0]
        interface_number = interface.bInterfaceNumber
        endpoints = list(interface)
        incoming = [item for item in endpoints if item.bEndpointAddress & 0x80]
        outgoing = [item for item in endpoints if not item.bEndpointAddress & 0x80]
        if (len(incoming) != 1 or len(outgoing) != 1
                or any(item.bmAttributes & 3 != 3 or item.wMaxPacketSize != 64 for item in endpoints)):
            raise AdapterError("Unexpected XTB300 HID interrupt endpoints")
        if sys.platform.startswith("linux") and device.is_kernel_driver_active(interface_number):
            device.detach_kernel_driver(interface_number)
            detached = True
        usb.util.claim_interface(device, interface_number)
        claimed = True
        for _ in range(16):
            try:
                incoming[0].read(64, timeout=50)
            except usb.core.USBTimeoutError:
                break
        else:
            raise AdapterError("XTB300 HID input did not become idle")

        def exchange(report: bytes) -> bytes:
            if outgoing[0].write(report, timeout=2000) != 64:
                raise AdapterError("Incomplete XTB300 HID write")
            return bytes(incoming[0].read(64, timeout=2000))

        yield Xtb300Controller(exchange)
    except usb.core.USBError as exc:
        raise AdapterError(f"XTB300 USB access failed (check libusb/udev permissions): {exc}") from exc
    finally:
        try:
            if claimed:
                usb.util.release_interface(device, interface_number)
        finally:
            try:
                if detached:
                    device.attach_kernel_driver(interface_number)
            finally:
                for item in devices:
                    usb.util.dispose_resources(item)


@contextmanager
def _open_windows_hid(adapter: SerialAdapterInfo) -> Iterator[Xtb300Controller]:
    """Use native Windows HID through HIDAPI; no USB driver replacement."""
    try:
        import hid
    except ImportError as exc:
        raise AdapterError("Windows XTB300 control requires 'pip install koheron[xtb300]'") from exc
    device: Any = None
    try:
        paired = [entry for entry in hid.enumerate(XTB300_VID, XTB300_PID)
                  if entry.get("serial_number") == adapter.serial]
        if (len(paired) != 1 or paired[0].get("manufacturer_string") != "Koheron"
                or paired[0].get("product_string") != adapter.product):
            raise AdapterError("Cannot uniquely pair the selected XTB300 UART and HID")
        device = hid.device()
        device.open_path(paired[0]["path"])
        if (device.get_serial_number_string() != adapter.serial
                or device.get_manufacturer_string() != "Koheron"
                or device.get_product_string() != adapter.product):
            raise AdapterError("Opened XTB300 HID identity changed")
        for _ in range(16):
            if not device.read(64, 50):
                break
        else:
            raise AdapterError("XTB300 HID input did not become idle")

        def exchange(report: bytes) -> bytes:
            # HIDAPI requires an initial report ID, even for unnumbered reports.
            if device.write(b"\0" + report) != 65:
                raise AdapterError("Incomplete XTB300 HID write")
            return bytes(device.read(64, 2000))

        yield Xtb300Controller(exchange)
    except OSError as exc:
        raise AdapterError(f"XTB300 Windows HID access failed: {exc}") from exc
    finally:
        if device is not None:
            device.close()
