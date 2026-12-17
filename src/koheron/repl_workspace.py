"""Connection lifecycle for the live board workspace."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from . import repl
from .controller import ControlServerTransport, DeviceIdentityError, KoheronController
from .controller.firmware import _check_model
from .repl_live_state import LiveStatus
from .serial_cli import Controller


@dataclass
class Discovery:
    scanned: list[Controller] = field(default_factory=list)
    devices: list[dict] = field(default_factory=list)
    server_host: str = "localhost"
    server_port: int = 3000
    server_only: bool = False


@dataclass
class Board:
    status: LiveStatus
    serial: str | None
    aliases: set[str] = field(default_factory=set)
    target: str | None = None

    @property
    def label(self) -> str:
        return self.status.controller.actual_model + (f" SN{self.serial}" if self.serial else "")


@dataclass
class Workspace:
    discovery: Discovery = field(default_factory=Discovery)
    boards: dict[str, Board] = field(default_factory=dict)
    active: str | None = None
    next_id: int = 1

    def labels(self) -> dict[str, str]:
        return {key: board.label for key, board in self.boards.items()}

    def forget_port_discovery(self, port: str) -> None:
        """Discard identities that may have changed after programming this port."""
        serials = {repl._serial(item.serial_number) for item in self.discovery.scanned
                   if item.port == port}
        serials.update(repl._serial(item.get("serial")) for item in self.discovery.devices
                       if repl._device_connection(item)[0] == port)
        serials.discard("")
        self.discovery.scanned = [item for item in self.discovery.scanned
                                  if item.port != port and repl._serial(item.serial_number) not in serials]
        self.discovery.devices = [item for item in self.discovery.devices
                                  if repl._device_connection(item)[0] != port
                                  and repl._serial(item.get("serial")) not in serials]

    def select(self, target: str) -> str:
        if target in self.boards:
            return target
        for key, board in self.boards.items():
            if target in board.aliases or (board.serial and repl._serial(target) == board.serial):
                return key
        raise ValueError(f"No connected board {target}. Use /boards or /connect.")

    def connect(self, args: list[str]) -> None:
        """Connect an explicit target using cached discovery; never start a scan."""
        if not args:
            self.active = None
            return
        target = args[0]
        direct_port = repl._is_direct_port(target)
        if len(args) > (3 if direct_port else 1):
            raise ValueError("usage: /connect [SN<serial> | PORT [MODEL] [BAUDRATE]]")
        if direct_port:
            self.connect_port(target, repl._baudrate(args[2]) if len(args) > 2 else 115200,
                              args[1] if len(args) > 1 else None)
            return
        existing = next((key for key, board in self.boards.items()
                         if target in board.aliases or (board.serial and repl._serial(target) == board.serial)), None)
        if existing is not None:
            self.active = existing
            return
        serial = repl._serial(target)
        discovery = self.discovery
        direct = next((item for item in discovery.scanned if repl._serial(item.serial_number) == serial), None)
        device = next((item for item in discovery.devices if repl._serial(item.get("serial")) == serial), None)
        if direct is None and device is not None:
            path, baud = repl._device_connection(device)
            if repl._is_direct_port(path):
                direct = Controller(path, repl._device_name(device), serial,
                                    str(device.get("fwVersion", "unknown")), repl._baudrate(baud))
        if direct is None and device is None:
            raise ValueError(f"Unknown device SN{serial}. Use Connect and Scan to discover boards.")

        def via_server() -> KoheronController:
            return self._open_server(serial)

        if direct is None or discovery.server_only:
            ctl = via_server()
        else:
            try:
                ctl = repl._checked_controller(direct.port, baudrate=direct.baudrate,
                                              model=direct.model, expected_serial=serial)
            except DeviceIdentityError:
                raise
            except Exception as direct_error:
                if device is None:
                    raise
                try:
                    ctl = via_server()
                except Exception as server_error:
                    raise RuntimeError(f"direct connection failed: {direct_error}; "
                                       f"Control server connection failed: {server_error}") from server_error
        self._adopt(ctl, target, serial)

    def _open_server(self, serial: str, model: str | None = None) -> KoheronController:
        options = {"model": model} if model is not None else {}
        return repl._checked_controller(expected_serial=serial, **options, transport=ControlServerTransport(
            serial, host=self.discovery.server_host, port=self.discovery.server_port,
        ))

    def connect_server(self, serial: str, model: str | None = None) -> None:
        """Open a specific remote board without scanning or opening local serial ports."""
        serial = repl._serial(serial)
        if not serial:
            raise ValueError("A board serial number is required")
        self._adopt(self._open_server(serial, model), f"SN{serial}", serial)

    def connect_port(self, port: str, baudrate: int = 115200, model: str | None = None) -> None:
        """Open a known port directly, without a discovery round trip."""
        if not repl._is_direct_port(port):
            raise ValueError("Enter a serial port such as /dev/ttyUSB0 or COM3.")
        baudrate = repl._baudrate(baudrate)
        for key, board in self.boards.items():
            if port in board.aliases:
                _check_model(board.status.controller.actual_model, model)
                self.active = key
                return
        ctl = repl._checked_controller(port, baudrate=baudrate, model=model)
        self._adopt(ctl, port)

    def _adopt(self, ctl: KoheronController, target: str, expected_serial: str | None = None) -> None:
        try:
            serial = expected_serial or ctl.actual_serial or None
            aliases = {target}
            if serial:
                aliases.add(f"SN{serial}")
                aliases.update(item.port for item in self.discovery.scanned
                               if repl._serial(item.serial_number) == serial)
                for device in self.discovery.devices:
                    if repl._serial(device.get("serial", "")) == serial:
                        path, _ = repl._device_connection(device)
                        if repl._is_direct_port(path) and not self.discovery.server_only:
                            aliases.add(path)
            # Identity also catches aliases that discovery did not know about.
            duplicate = next((key for key, board in self.boards.items()
                              if serial and board.serial == serial), None)
            if duplicate is not None:
                self.boards[duplicate].aliases.update(aliases)
                repl._close_controller(ctl)
                self.active = duplicate
                return
            scope = hashlib.sha256((serial or target).encode()).hexdigest()[:16]
            status = LiveStatus(ctl, history=repl._history(f"terminal-{scope}"))
            key = str(self.next_id)
            self.boards[key] = Board(status, serial, aliases, target)
            self.next_id += 1
            self.active = key
        except BaseException:
            repl._close_controller(ctl)
            raise

    def dispatch(self, line: str) -> bool:
        parts = repl._parse_input(line)
        if not parts:
            return False
        command, args = parts[0].lower().lstrip("/"), parts[1:]
        if command in {"exit", "disconnect"} and args:
            raise ValueError(f"usage: /{command}")
        if command == "exit":
            return True
        if command == "connect":
            self.connect(args)
        elif command == "switch":
            if len(args) != 1:
                raise ValueError("usage: /switch ID or SN<serial>")
            self.active = self.select(args[0])
        elif command == "disconnect":
            if self.active is None:
                raise ValueError("Select a board with /switch before disconnecting it.")
            board = self.boards.pop(self.active)
            board.status.close_readings()
            board.status.stop_recording()
            repl._close_controller(board.status.controller)
            self.active = next(iter(self.boards), None)
        else:
            raise ValueError(f"Unknown workspace command /{command}. Use /commands.")
        return False

    def close(self) -> None:
        for board in self.boards.values():
            board.status.close_readings()
            board.status.stop_recording()
            repl._close_controller(board.status.controller)
        self.boards.clear()
        self.active = None
