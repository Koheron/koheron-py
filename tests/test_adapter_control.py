"""Local adapter operations with simulated USB/UART, without physical hardware."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from test_xtb300 import SimulatedDevice, usb_port

from koheron import adapter_control as control
from koheron import xtb300
from koheron.controller import SerialAdapterInfo
from koheron.xtb300 import AdapterError

ADAPTER = SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0")


@pytest.fixture
def local(monkeypatch):
    device = SimulatedDevice()
    device.write_timeout = 2
    events = []
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [usb_port()])
    monkeypatch.setattr("serial.Serial", lambda **_: pytest.fail("Borrowed UART reopened"))
    exchange = device.exchange

    def reports(report):
        result = bytearray(exchange(report))
        if report[0] == 0x51:
            result[4:6] = bytes([1, 1])  # GP1 is the alarm input, read high.
            if hasattr(device, "pin_status"):
                result[6:8] = bytes(device.pin_status)
        return bytes(result)

    @contextmanager
    def bridge(_):
        events.append("open")
        try:
            yield xtb300.Xtb300Controller(reports)
        finally:
            events.append("close")

    monkeypatch.setattr(control, "open_xtb300", bridge)
    adapter = control.LocalXtb300("TEST", expect_adapter=ADAPTER)
    return adapter, device, events


def test_status_reads_identity_profiles_gpio_and_alarm_without_writes(local):
    adapter, device, events = local
    status = adapter.status()
    assert status.adapter == ADAPTER
    assert status.alarm_level == 1
    assert status.gpio_values == (0, 1, 0, 0)
    assert status.gpio_directions == (0, 1, 0, 0)
    assert status.runtime_profile == status.persistent_profile == (0, 8, 0, 0)
    assert not device.serial_writes and not device.states and not device.closed
    assert events == ["open", "close"]
    assert [report[0] for report in device.hid_writes] == [0xB0, 0x61, 0x51]


def test_status_reports_non_gpio_function_and_rejects_invalid_pin_response(local):
    adapter, device, _ = local
    device.pin_status = (0xEE, 0xEF)
    status = adapter.status()
    assert status.gpio_values[2] is None and status.gpio_directions[2] is None
    device.pin_status = (2, 0)
    with pytest.raises(AdapterError, match="GPIO status"):
        adapter.status()
    assert not device.states and not device.serial_writes
