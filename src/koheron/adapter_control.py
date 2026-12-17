"""Local XTB300 control and transport-independent adapter types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .controller.serial_adapter import SerialAdapterInfo, detect_serial_adapter
from .xtb300 import AdapterError, open_xtb300


@dataclass(frozen=True)
class Xtb300Status:
    adapter: SerialAdapterInfo
    persistent_profile: tuple[int, ...]
    runtime_profile: tuple[int, ...]
    gpio_values: tuple[int | None, ...]
    gpio_directions: tuple[int | None, ...]

    @property
    def alarm_level(self) -> int | None:
        """Raw GP1 level, without interpreting board-specific alarm polarity."""
        return self.gpio_values[1]


class Xtb300Adapter(Protocol):
    def status(self) -> Xtb300Status: ...


class LocalXtb300:
    """Read adapter status with exclusive access to the selected UART and HID."""

    def __init__(self, port: str, *, expect_adapter: SerialAdapterInfo) -> None:
        if not expect_adapter.supports_status:
            raise ValueError("A supported XTB300 identity is required")
        self.port, self.adapter = port, expect_adapter

    def _check_pairing(self) -> None:
        if detect_serial_adapter(self.port) != self.adapter:
            raise AdapterError("Selected UART is no longer paired with the expected XTB300")

    def status(self) -> Xtb300Status:
        """Read HID state without UART commands, GPIO writes or persistent writes."""
        self._check_pairing()
        with open_xtb300(self.adapter) as bridge:
            self._check_pairing()
            persistent, runtime = bridge.persistent_profile(), bridge.runtime_profile()
            pins = bridge.command([0x51])
            pairs = list(zip(pins[2:10:2], pins[3:10:2]))
            if any(pair not in ((0, 0), (1, 0), (0, 1), (1, 1), (0xEE, 0xEF)) for pair in pairs):
                raise AdapterError("Invalid XTB300 GPIO status")
            values = tuple(value if value in (0, 1) else None for value, _ in pairs)
            directions = tuple(value if value in (0, 1) else None for _, value in pairs)
            return Xtb300Status(self.adapter, tuple(persistent), tuple(runtime), values, directions)
