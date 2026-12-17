"""USB adapter identity and capabilities, independent of controller identity."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import Any

XTB300_VID = 0x04D8
XTB300_PID = 0x00DD


def _branded_xtb300(manufacturer: Any, product: Any) -> bool:
    return (manufacturer == "Koheron" and isinstance(product, str)
            and re.fullmatch(r"XTB300-\d+ V\d+\.\d+\.\d+", product) is not None)


@dataclass(frozen=True)
class SerialAdapterInfo:
    model: str
    serial: str
    product: str

    @property
    def supports_status(self) -> bool:
        """Whether the adapter supports GPIO status reads."""
        return self.model == "XTB300" and self.product == "XTB300-0 V1.0.0" and bool(self.serial)


def detect_serial_adapter(port: str) -> SerialAdapterInfo | None:
    """Inspect USB identity without UART traffic or HID command reports.

    Factory MCP2221A descriptors never grant XTB300 capabilities.
    """
    from serial.tools import list_ports

    ports: list[Any] = list(list_ports.comports())
    matches = [item for item in ports if os.path.realpath(item.device) == os.path.realpath(port)]
    if len(matches) != 1:
        return None
    item = matches[0]
    serial_number = getattr(item, "serial_number", None)
    product = getattr(item, "product", None)
    manufacturer = getattr(item, "manufacturer", None)
    if (getattr(item, "vid", None) != XTB300_VID or getattr(item, "pid", None) != XTB300_PID
            or not isinstance(serial_number, str) or not serial_number):
        return None
    # pySerial's Windows backend obtains the serial from the USB parent, but
    # leaves product unset and reports the driver registry manufacturer. Use
    # HID enumeration to complete the USB identity without command reports.
    if sys.platform == "win32" and product is None:
        try:
            import hid
        except ImportError:
            return None
        try:
            paired = [entry for entry in hid.enumerate(XTB300_VID, XTB300_PID)
                      if entry.get("serial_number") == serial_number]
        except OSError:
            return None
        if not any(_branded_xtb300(entry.get("manufacturer_string"), entry.get("product_string"))
                   for entry in paired):
            return None
        if len(paired) > 1:
            raise ValueError("XTB300 HID serial is ambiguous")
        manufacturer, product = paired[0].get("manufacturer_string"), paired[0].get("product_string")
    if not isinstance(product, str) or not _branded_xtb300(manufacturer, product):
        return None
    if sum(getattr(candidate, "vid", None) == XTB300_VID and getattr(candidate, "pid", None) == XTB300_PID
           and getattr(candidate, "serial_number", None) == serial_number for candidate in ports) != 1:
        raise ValueError("XTB300 UART serial is ambiguous")
    return SerialAdapterInfo("XTB300", serial_number, product)
