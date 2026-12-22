"""Noninteractive serial controller commands for people and automation."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import click

from .cli_output import JsonGroup
from .controller import (
    CommandInfo,
    KoheronController,
    UnknownCommandError,
    load_api_for_firmware,
)
from .controller.api import packaged_profiles


@dataclass(frozen=True)
class ConnectionOptions:
    port: str | None
    baudrate: int
    timeout: float
    model: str | None
    firmware: str
    expect_serial: str | None


@click.group(cls=JsonGroup)
@click.option("--port", help="Serial port, required to connect, e.g. /dev/ttyUSB0 or COM3.")
@click.option("--baudrate", "--baud", type=click.IntRange(min=1), default=115200, show_default=True)
@click.option("--timeout", type=float, default=1.0, show_default=True, help="Serial read timeout in seconds.")
@click.option("--model", help="Require this base model or exact hardware variant, e.g. CTL200.")
@click.option("--expect-serial", help="Require this exact serial number before any requested operation.")
@click.option("--firmware", type=click.Choice(["any", "v0", "v1"]), default="any", show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Output JSON; also accepted after the subcommand.")
@click.pass_context
def controller(
    ctx: click.Context, port: str | None, baudrate: int, timeout: float,
    model: str | None, firmware: str, expect_serial: str | None, as_json: bool,
) -> None:
    """Inspect controller APIs offline or on a connected board.

    Use 'profile' for installed metadata or 'describe' with a serial port.
    Put connection options before 'describe'.
    """
    if ctx.invoked_subcommand == "profile":
        for name in ctx.params:
            if name != "as_json" and ctx.get_parameter_source(name) == click.core.ParameterSource.COMMANDLINE:
                raise click.UsageError("Profile lookup is offline. Use 'describe' for connection options.")
        return
    if not math.isfinite(timeout) or timeout <= 0:
        raise click.BadParameter("must be finite and positive", param_hint="--timeout")
    if expect_serial is not None and (not expect_serial or any(char.isspace() for char in expect_serial)):
        raise click.BadParameter("must be nonempty and contain no whitespace", param_hint="--expect-serial")
    ctx.obj = ConnectionOptions(port, baudrate, timeout, model, firmware, expect_serial)


def _metadata(info: CommandInfo) -> dict[str, Any]:
    operations = []
    if info.readable and not info.is_raw_binary:
        if info.format in {"f", "u", "x", "s", "Q"} or info.command == "agstat":
            operations.append("get")
        if info.writable and info.format in {"f", "u", "x"}:
            operations.append("set")
    return {
        "command": info.command, "access": info.type, "format": info.format,
        "description": info.description,
        "unit": info.unit,
        "default": info.default, "min": info.min, "max": info.max,
        "retry_safe": info.retry_safe,
        "operations": operations,
    }


def _show_commands(ctx: click.Context, result: dict[str, Any]) -> None:
    if ctx.meta["cli_json"]:
        payload = {"schema_version": 1, "ok": True, "result": result}
        if "cli_device" in ctx.meta:
            payload["device"] = ctx.meta["cli_device"]
        click.echo(json.dumps(payload, allow_nan=False))
        return
    if "profiles" in result:
        for item in result["profiles"]:
            click.echo(f"{item['model']} {item['firmware']}")
        click.echo("Use 'koheron controller profile MODEL FIRMWARE [COMMAND]' to inspect a profile.")
        return
    lookup = "describe"
    if "model" in result:
        lookup = f"profile {result['model']} {result['firmware']}"
        click.echo(f"Packaged {lookup} (offline)")
    if len(result["commands"]) > 1:
        click.echo(f"{'Command':<14} {'Access':<7} {'Format':<10} {'Unit':<12} Python operations")
        for info in result["commands"]:
            click.echo(
                f"{info['command']:<14} {info['access']:<7} {info['format'] or '?':<10} "
                f"{info['unit'] or '—':<12} {', '.join(info['operations']) or 'Python API'}"
            )
        click.echo(f"Use '{lookup} COMMAND' for descriptions and limits.")
        return
    for info in result["commands"]:
        unit = f" [{info['unit']}]" if info["unit"] else ""
        click.echo(f"{info['command']} ({info['access']}, format {info['format'] or 'unknown'}){unit}")
        if info["description"]:
            click.echo(f"  {info['description']}")
        limits = "; ".join(f"{key}: {info[key] if info[key] is not None else 'unspecified'}"
                           for key in ("min", "max", "default"))
        click.echo(f"  {limits}")
        click.echo(f"  Python operations: {', '.join(info['operations']) or 'use the Python API'}")


@controller.command()
@click.argument("command", required=False)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@click.pass_context
def describe(ctx: click.Context, command: str | None, as_json: bool) -> None:
    """Show available commands, access, formats, units, and limits.

    Optionally name one command. Missing metadata is reported as null in JSON.
    """
    options: ConnectionOptions = ctx.obj
    if not options.port:
        raise click.UsageError("Missing option '--port'. Use 'koheron controller profile' for offline inspection.")
    with KoheronController(
        options.port, baudrate=options.baudrate, timeout=options.timeout,
        model=options.model, firmware=options.firmware,
    ) as ctl:
        device = {"port": options.port, "model": ctl.actual_model, "firmware": ctl.actual_version}
        ctx.meta["cli_device"] = device
        device["serial"] = ctl.actual_serial
        if options.expect_serial is not None:
            ctl.require_serial(options.expect_serial)
        names = ctl.commands()
        if command is not None:
            if command not in names:
                raise UnknownCommandError(f"Command {command!r} is not public on {ctl.actual_model}")
            names = [command]
        commands = [_metadata(ctl.command_info(name)) for name in sorted(names)]
    # Emit success only after the connection has closed successfully.
    _show_commands(ctx, {"commands": commands})


@controller.command()
@click.argument("model", required=False)
@click.argument("firmware", required=False, type=click.Choice(["v0", "v1"]))
@click.argument("command", required=False)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@click.pass_context
def profile(ctx: click.Context, model: str | None, firmware: str | None, command: str | None, as_json: bool) -> None:
    """List installed profiles or inspect MODEL FIRMWARE [COMMAND] offline.

    Example: koheron controller profile CTL200 v1 rtset
    """
    profiles = packaged_profiles()
    if model is None:
        _show_commands(ctx, {"profiles": [{"model": m, "firmware": v} for m, v in profiles]})
        return
    if firmware is None:
        raise click.UsageError("Specify a firmware generation after MODEL, e.g. 'profile CTL200 v1'.")
    if (model, firmware) not in profiles:
        raise click.UsageError(f"No profile for {model} {firmware}. Run 'koheron controller profile' to list profiles.")
    api = load_api_for_firmware(model, firmware)
    names = [command] if command is not None else sorted(api.commands())
    commands = [_metadata(api.get_command(name)) for name in names]
    _show_commands(ctx, {"model": model, "firmware": firmware, "commands": commands})
