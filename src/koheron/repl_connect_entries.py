"""Project cached discovery and open sessions into Connect rows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from . import repl
from .repl_workspace import Workspace
from .serial_cli import Controller


@dataclass(frozen=True)
class Entry:
    title: str
    key: str | None = None
    serial: str | None = None
    port: str | None = None
    board: str = ""
    baud: str = "—"
    status: str = "Not scanned"


def build_entries(workspace: Workspace, ports: list[tuple[str, str]], port_states: Mapping[str, str]) -> list[Entry]:
    """Prefer connected, then identified, then unscanned rows for each port."""
    entries: list[Entry] = []
    listed_ports = {port for port, _ in ports}
    scanned_by_port: dict[str, Controller] = {}
    for item in workspace.discovery.scanned:
        scanned_by_port.setdefault(item.port, item)

    represented_ports: set[str] = set()
    for key, board in workspace.boards.items():
        aliases = sorted(alias for alias in board.aliases if repl._is_direct_port(alias))
        board_ports: list[str | None] = [alias for alias in aliases if alias in listed_ports]
        if not board_ports:
            board_ports = [aliases[0] if aliases else None]
        for port in board_ports:
            detected = scanned_by_port.get(port) if port is not None else None
            entries.append(Entry(port or "Control", key=key, serial=board.serial, port=port,
                                 board=board.label, baud=str(detected.baudrate) if detected else "—",
                                 status="Connected"))
            if port is not None:
                represented_ports.add(port)

    seen_serials = {board.serial for board in workspace.boards.values()}
    seen_ports = {alias for board in workspace.boards.values() for alias in board.aliases}
    for item in workspace.discovery.scanned:
        serial = repl._serial(item.serial_number)
        seen_ports.add(item.port)
        if item.port not in represented_ports:
            entries.append(Entry(item.port, serial=serial, port=item.port, board=f"{item.model} SN{serial}",
                                 baud=str(item.baudrate), status=port_states.get(item.port, "Ready")))
            represented_ports.add(item.port)
            seen_serials.add(serial)

    for device in workspace.discovery.devices:
        serial = repl._serial(device.get("serial", ""))
        if serial and serial not in seen_serials:
            path, _ = repl._device_connection(device)
            port = path if repl._is_direct_port(path) and not workspace.discovery.server_only else None
            if port and port in seen_ports:
                continue
            entries.append(Entry(port or "Control", serial=serial, port=port,
                                 board=f"{repl._device_name(device)} SN{serial}", status="Control"))
            seen_serials.add(serial)
            seen_ports.add(path)

    entries.extend(Entry(port, port=port, board=description,
                         status=port_states.get(port, "Not scanned"))
                   for port, description in ports if port not in seen_ports)

    def order(entry: Entry) -> tuple[int, str]:
        if entry.key:
            priority = 0
        elif entry.serial:
            priority = 1
        elif entry.port is None:
            priority = 4
        elif entry.port.startswith("/dev/ttyS"):
            priority = 3
        else:
            priority = 2
        return priority, entry.port or entry.title

    entries.sort(key=order)
    return entries
