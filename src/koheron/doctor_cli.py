"""Local diagnostics and opt-in checks for a single controller or Control server."""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import asdict, dataclass
from typing import Literal

import click

from .cli_output import JsonCommand
from .controller import (
    ApiError,
    ControlClient,
    FirmwareIdentificationError,
    KoheronController,
    KoheronControllerError,
    TransportTimeoutError,
)
from .controller.api import packaged_profiles
from .controller.error_codes import _fault_bits
from .controller.transport import _serial_access_problem
from .version import __version__


@dataclass(frozen=True)
class _Check:
    name: str
    status: Literal["ok", "warning", "error", "info"]
    detail: str


def _port_label(port: str) -> str:
    """USB aliases and custom paths can contain identifiers or user names."""
    if re.fullmatch(r"COM[0-9]+|/dev/tty(?:USB|ACM|S)[0-9]+", port, re.IGNORECASE):
        return port
    return "Serial port (path hidden)"


def _ports(*, compact: bool) -> list[_Check]:
    from serial.tools.list_ports import comports

    try:
        ports = sorted({item.device for item in comports() if item.device})
    except OSError:
        return [_Check("Serial ports", "error", "Cannot list ports. Check system device permissions.")]
    if not ports:
        return [_Check("Serial ports", "warning", "No ports found. Check the USB cable and driver.")]
    checks = []
    legacy = []
    for port in ports:
        if compact and re.fullmatch(r"/dev/ttyS[0-9]+", port):
            legacy.append(port)
            continue
        if os.name == "posix" and not os.access(port, os.R_OK | os.W_OK):
            checks.append(_Check(_port_label(port), "warning", "Check read/write permissions for this port."))
        else:
            checks.append(_Check(_port_label(port), "info", "Visible. Port was not opened."))
    if legacy:
        denied = sum(not os.access(port, os.R_OK | os.W_OK) for port in legacy)
        detail = f"{len(legacy)} visible"
        if denied:
            detail += f" · {denied} without read/write access"
        checks.append(_Check(legacy[0] if len(legacy) == 1 else "/dev/ttyS*", "warning" if denied else "info", detail))
    return checks


def _faults(ctl: KoheronController) -> _Check:
    if "err" not in ctl.commands() or not ctl.command_info("err").readable:
        return _Check("Faults", "info", "No readable error register on this firmware.")
    mask = ctl.get("err")
    if type(mask) is not int or not 0 <= mask <= 0xFFFFFFFF:
        return _Check("Faults", "error", "Invalid error register response.")
    if not mask:
        return _Check("Faults", "ok", "No flags set (0x0).")
    names = [ctl.error_names.get(bit, f"Unknown bit {bit}") for bit in _fault_bits(mask)]
    return _Check("Faults", "error", f"0x{mask:X} · {', '.join(names)}")


def _board(port: str, baud: int) -> list[_Check]:
    checks = [_Check("Serial", "info", f"{_port_label(port)} · {baud} baud")]
    try:
        with KoheronController(port, baudrate=baud) as ctl:
            checks.append(_Check("Board", "ok", f"{ctl.actual_model} · {ctl.actual_version}"))
            checks.append(_Check("Command API", "ok", f"Public commands · {len(ctl.commands())}"))
            checks.append(_faults(ctl))
    except TransportTimeoutError:
        checks.append(_Check("Serial", "error", "Timed out. Check the cable and --baud setting."))
    except (FirmwareIdentificationError, ApiError):
        checks.append(_Check("Command API", "error", "Cannot load board API. Check model and firmware."))
    except OSError as exc:
        status, message = _serial_access_problem(_port_label(port), exc)
        if status == "Unavailable":
            message = "Port access failed. Check the connection in koheron connect."
        checks.append(_Check("Serial", "error", message))
    except (KoheronControllerError, ValueError):
        checks.append(_Check("Serial", "error", "Invalid or incomplete board response. Check the connection."))
    return checks


def _server(host: str) -> _Check:
    from websocket import WebSocketException

    try:
        with ControlClient(host=host, strict_discovery=True, timeout=2.0) as control:
            devices = control.list_devices()
    except (OSError, ValueError, RuntimeError, WebSocketException, KoheronControllerError):
        return _Check("Control", "error", "Cannot reach Control. Check the server address, HTTP port and IPC settings.")
    active = devices.get("activeDevices")
    inactive = devices.get("inactiveDevices")
    if not isinstance(active, list) or not isinstance(inactive, list):
        return _Check("Control", "error", "Control returned an incomplete device list.")
    return _Check("Control", "ok", f"{len(active)} active, {len(inactive)} inactive. No scan requested.")


@click.command(cls=JsonCommand)
@click.option("--port", help="Open only this port to inspect board identity, command API and faults.")
@click.option("--baud", "--baudrate", type=click.IntRange(min=1), help="Baud rate for --port (default 115200).")
@click.option("--server", metavar="HOST[:PORT]", help="Check Control and count known devices without scanning.")
@click.option("--json", "as_json", is_flag=True, help="Print a machine-readable support report.")
def doctor(port: str | None, baud: int | None, server: str | None, as_json: bool) -> None:
    """Check installation and ports. No connections unless requested."""
    import serial

    if port is not None and server is not None:
        raise click.UsageError("Choose either --port or --server.")
    if baud is not None and port is None:
        raise click.UsageError("--baud requires --port.")
    if (port is not None and not port.strip()) or (server is not None and not server.strip()):
        raise click.UsageError("Provide a nonempty port or server address.")

    profiles = packaged_profiles()
    runtime = f"Python {platform.python_version()} · {platform.system()} · pySerial {serial.VERSION}"
    checks = [
        _Check("Koheron", "info", __version__),
        _Check("Runtime", "info", runtime),
        _Check("Profiles", "ok" if profiles else "error", f"{len(profiles)} installed"),
    ]
    if port is not None:
        checks.extend(_board(port, baud or 115200))
    elif server is not None:
        checks.append(_server(server))
    else:
        checks.extend(_ports(compact=not as_json))

    if as_json:
        result = {"checks": [asdict(check) for check in checks]}
        click.echo(json.dumps({"schema_version": 1, "ok": True, "result": result}))
        return
    for check in checks:
        click.echo(f"{check.status.upper():<8} {check.name}  {check.detail}")
    if port is None and server is None:
        click.echo("\nRun koheron connect to choose a port and view live readings.")
