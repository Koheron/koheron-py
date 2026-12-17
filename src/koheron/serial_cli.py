"""Serial-control commands for the global Koheron CLI."""

from __future__ import annotations

import json
import math
from dataclasses import asdict

import click

from .cli_output import JsonCommand
from .controller.discovery import DEFAULT_BAUDRATES, Controller, _scan
from .controller.transport import _serial_access_problem


class _PortAccessError(OSError):
    def __init__(self, port: str, error: OSError) -> None:
        self.status, message = _serial_access_problem(port, error)
        super().__init__(message)


def _discover(ports: tuple[str, ...], baudrates: tuple[int, ...], timeout: float) -> list[Controller]:
    """Report access failures for requested ports, skip them during automatic discovery."""
    controllers, first_access_error = _scan(ports, baudrates, timeout, include_adapter=True)
    if ports and first_access_error is not None:
        port, error = first_access_error
        raise _PortAccessError(port, error) from error
    return controllers


@click.command(cls=JsonCommand)
@click.option("--port", multiple=True, help="Probe only this port; repeatable. Access failures are errors.")
@click.option("--baudrate", multiple=True, type=int, help="Baud rate to try; may be repeated.")
@click.option("--timeout", type=float, default=0.5, show_default=True,
              help="Timeout for each identification query, in seconds.")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def scan(port: tuple[str, ...], baudrate: tuple[int, ...], timeout: float, as_json: bool) -> None:
    """Probe serial ports and identify Koheron controllers."""
    baudrates = tuple(baudrate) or DEFAULT_BAUDRATES
    if not math.isfinite(timeout) or timeout <= 0 or any(rate <= 0 for rate in baudrates):
        raise click.UsageError("--timeout and --baudrate must be positive")

    controllers = _discover(tuple(port), baudrates, timeout)
    if as_json:
        click.echo(json.dumps([{key: value for key, value in asdict(controller).items()
                                if value is not None} for controller in controllers], indent=2))
    elif controllers:
        for controller in controllers:
            click.echo(
                f"{controller.port}: Koheron {controller.model}, "
                f"serial={controller.serial_number}, firmware={controller.firmware}, "
                f"baudrate={controller.baudrate}"
                + (f", adapter={controller.serial_adapter.product} SN{controller.serial_adapter.serial}"
                   if controller.serial_adapter else "")
            )
    else:
        click.echo("No Koheron controllers found.")
