"""Global command-line interface for Koheron products."""

import sys
from pathlib import Path
from typing import TypedDict

import click

from .control_cli import control
from .controller_cli import controller
from .docs_cli import docs
from .doctor_cli import doctor
from .log_cli import log
from .schema_cli import schema
from .sdk_cli import COMMANDS, ConnectionType
from .serial_cli import scan
from .version import __version__


class _ServerOptions(TypedDict, total=False):
    server: str
    serial: str


class _LiveOptions(_ServerOptions, total=False):
    record: Path


class KoheronGroup(click.Group):
    """Keep the two product families easy to find in the shared CLI."""

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        remaining = {name: command for name in self.list_commands(ctx)
                     if (command := self.get_command(ctx, name)) is not None and not command.hidden}
        sections = (
            ("Serial boards", ("connect", "live", "log", "scan", "doctor", "controller")),
            ("Koheron Control", ("control",)),
            ("FPGA instruments", ("devices", "commands", "upload", "run")),
            ("Reference", ("docs", "schema", "version")),
            ("Other commands", tuple(remaining)),
        )
        limit = formatter.width - 6 - max((len(name) for name in remaining), default=0)
        for title, names in sections:
            rows = [(name, remaining.pop(name).get_short_help_str(limit)) for name in names if name in remaining]
            if rows:
                with formatter.section(title):
                    formatter.write_dl(rows)


def run_connections(*, port: str | None = None, baud: int = 115200, model: str | None = None,
                    record: Path | None = None, server: str | None = None, serial: str | None = None) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise click.ClickException(
            "Connect and Live require an interactive terminal. Use 'koheron docs' for scripting."
        )
    # Offline docs and SDK commands do not need to import the terminal UI.
    from .repl_connect import run_connections as run

    try:
        options = _server_options(server, serial)
        run(port=port, baud=baud, model=model, record=record, **options)
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc


def _server_options(server: str | None, serial: str | None) -> _ServerOptions:
    if server is None:
        if serial is not None:
            raise click.UsageError("--serial requires --server.")
        return {}
    server = server.strip()
    if not server:
        raise click.BadParameter("must not be empty", param_hint="--server")
    options: _ServerOptions = {"server": server}
    if serial is not None:
        serial = serial.strip()
        serial = serial[2:] if serial[:2].lower() == "sn" else serial
        if not serial:
            raise click.BadParameter("must not be empty", param_hint="--serial")
        options["serial"] = serial
    return options


@click.group(cls=KoheronGroup, invoke_without_command=True)
@click.version_option(__version__, message="%(version)s")
@click.option("--host", default="", help="FPGA host for devices, commands, upload, and run", envvar="HOST")
@click.pass_context
def cli(ctx: click.Context, host: str) -> None:
    """Control Koheron boards from Python or an interactive terminal.

    Run 'koheron connect' for live readings or 'koheron docs' for Python examples.
    """
    ctx.obj = ConnectionType(host=str(host))
    if ctx.invoked_subcommand is None:
        if host or not (sys.stdin.isatty() and sys.stdout.isatty()):
            click.echo(ctx.get_help())
        else:
            run_connections()


@cli.command()
@click.option("--port", "-p", "-port", help="Serial port, for example /dev/ttyUSB0 or COM3.")
@click.option("--server", metavar="HOST[:PORT]", help="Control server, for example 192.0.2.2:3100.")
@click.option("--serial", help="Board serial number on the Control server.")
@click.option("--baud", "--baudrate", type=click.IntRange(min=1), default=115200, show_default=True)
@click.option("--model", default=None, help="Expected board model (otherwise detected automatically).")
@click.option("--record", type=click.Path(dir_okay=False, path_type=Path),
              help="Create a JSON Lines session record at PATH (never overwrites).")
def live(port: str | None, baud: int, model: str | None, record: Path | None,
         server: str | None, serial: str | None) -> None:
    """Open a board's live readings and native terminal directly."""
    options: _LiveOptions = {**_server_options(server, serial)}
    if port is not None and options:
        raise click.UsageError("Use --port or --server with --serial, not both.")
    if port is None and not options:
        raise click.UsageError("Provide --port or --server with --serial.")
    if server is not None and serial is None:
        raise click.UsageError("--serial is required with --server for Live.")
    if server is not None and baud != 115200:
        raise click.UsageError("--baud applies only to a direct --port connection.")
    if record is not None:
        options["record"] = record
    run_connections(port=port, baud=baud, model=model, **options)


@cli.command()
@click.option("--server", metavar="HOST[:PORT]", help="Browse boards attached to this Control server.")
@click.option("--serial", help="Open this board's Live view immediately; requires --server.")
def connect(server: str | None, serial: str | None) -> None:
    """Choose a port, connect, and open its live view."""
    run_connections(**_server_options(server, serial))


for command in COMMANDS:
    cli.add_command(command)

cli.add_command(scan)
cli.add_command(doctor)
cli.add_command(log)
cli.add_command(controller)
cli.add_command(control)
cli.add_command(schema)
cli.add_command(docs)
