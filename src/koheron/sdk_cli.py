"""Ethernet/SDK commands for the global Koheron CLI."""

import io
import json
import math
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import click

from .cli_output import JsonCommand


class ConnectionType:
    def __init__(self, host: str = "", unixsock: str = "") -> None:
        self.host = host
        self.unixsock = unixsock


def _timeout(ctx: click.Context, param: click.Parameter, value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise click.BadParameter("must be finite and positive")
    return value


def _options(function: Callable[..., Any]) -> Callable[..., Any]:
    function = click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")(function)
    return click.option(
        "--timeout", type=float, default=10.0, show_default=True, callback=_timeout,
        help="Network operation timeout in seconds.",
    )(function)


def _run(
    ctx: click.Context, operation: Callable[[ConnectionType], dict[str, Any]],
    human_output: Callable[[dict[str, Any]], None],
) -> None:
    connection: ConnectionType = ctx.obj
    if not connection.host:
        raise click.UsageError("Missing --host. Use 'koheron --host HOST " + ctx.info_name + " ...'.")
    # The SDK prints compatibility notices and instrument diagnostics. Keep
    # them separate from data, including when a later operation fails.
    messages = io.StringIO()
    try:
        with redirect_stdout(messages):
            result = operation(connection)
    finally:
        ctx.meta["cli_messages"] = messages.getvalue().splitlines()
    if ctx.meta["cli_json"]:
        payload = {"schema_version": 1, "ok": True, "host": connection.host, "result": result}
        if ctx.meta["cli_messages"]:
            payload["messages"] = ctx.meta["cli_messages"]
        click.echo(json.dumps(payload, allow_nan=False))
    else:
        for message in ctx.meta["cli_messages"]:
            click.echo(message, err=True)
        human_output(result)


@click.command()
def version() -> None:
    """Get the version of the Koheron Python library."""
    from .version import __version__

    click.echo(__version__)


@click.command(cls=JsonCommand)
@_options
@click.pass_context
def devices(ctx: click.Context, timeout: float, as_json: bool) -> None:
    """List driver classes in one running FPGA instrument."""
    from .koheron import KoheronClient

    def operation(connection: ConnectionType) -> dict[str, Any]:
        with KoheronClient(host=connection.host, unixsock=connection.unixsock, timeout=timeout) as client:
            return {"devices": [{"name": name, "id": index} for name, index in sorted(client.devices_idx.items())]}

    def show(result: dict[str, Any]) -> None:
        if not result["devices"]:
            click.echo("No driver classes found in this instrument.")
            return
        click.echo(f"{'ID':<6} Driver")
        for device in result["devices"]:
            click.echo(f"{device['id']:<6} {device['name']}")

    _run(ctx, operation, show)


@click.command(cls=JsonCommand)
@_options
@click.option("--device", default=None, help="Driver class name from 'devices'.")
@click.pass_context
def commands(ctx: click.Context, device: str | None, timeout: float, as_json: bool) -> None:
    """List command signatures for drivers in one FPGA instrument."""
    from .koheron import KoheronClient

    def operation(connection: ConnectionType) -> dict[str, Any]:
        with KoheronClient(host=connection.host, unixsock=connection.unixsock, timeout=timeout) as client:
            if device is None:
                return {"commands": client.commands}
            if device not in client.devices_idx:
                available = ", ".join(sorted(client.devices_idx)) or "none"
                raise click.BadParameter(f"unknown device {device!r}; available: {available}", param_hint="--device")
            device_id = client.devices_idx[device]
            return {"commands": [item for item in client.commands if item.get("id") == device_id]}

    def show(result: dict[str, Any]) -> None:
        if not result["commands"]:
            click.echo("No Ethernet commands found.")
        for item in result["commands"]:
            click.echo(f"{item['class']} (ID {item['id']})")
            for function in item["functions"]:
                arguments = ", ".join(
                    f"{arg['type']} {arg.get('name', '')}".strip() for arg in function.get("args", [])
                )
                return_type = function.get("ret_type") or "unknown"
                click.echo(f"  {function['name']}({arguments}) -> {return_type}")

    _run(ctx, operation, show)


@click.command(cls=JsonCommand)
@_options
@click.argument("instrument_zip", type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path))
@click.option("--run", is_flag=True)
@click.pass_context
def upload(ctx: click.Context, instrument_zip: Path, run: bool, timeout: float, as_json: bool) -> None:
    """Upload an instrument archive through Ethernet."""
    from .koheron import upload_instrument

    def operation(connection: ConnectionType) -> dict[str, Any]:
        upload_instrument(connection.host, instrument_zip, run=run, timeout=timeout)
        return {"archive": str(instrument_zip), "run_requested": run}

    def show(result: dict[str, Any]) -> None:
        click.echo(f"Uploaded {instrument_zip}" + (" and requested instrument start." if run else "."))

    _run(ctx, operation, show)


@click.command(cls=JsonCommand)
@_options
@click.argument("instrument_name", required=False)
@click.option("--restart", is_flag=True)
@click.pass_context
def run(ctx: click.Context, instrument_name: str | None, restart: bool, timeout: float, as_json: bool) -> None:
    """Run an instrument through Ethernet."""
    from .koheron import run_instrument

    def operation(connection: ConnectionType) -> dict[str, Any]:
        response = run_instrument(connection.host, instrument_name, restart=restart, timeout=timeout)
        return {"instrument": instrument_name, "restart_requested": restart, "changed": response is not None}

    def show(result: dict[str, Any]) -> None:
        click.echo("Run request completed." if result["changed"] else "Run request completed (no change reported).")

    _run(ctx, operation, show)


COMMANDS: tuple[Any, ...] = (version, devices, commands, upload, run)
