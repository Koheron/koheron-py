"""Read-only local diagnostics for Koheron Control."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from . import control_logs
from .cli_output import JsonCommand, JsonGroup


@click.group(cls=JsonGroup, short_help="Read application logs and diagnose failures offline.")
def control() -> None:
    """Inspect local Control logs without launching Control or opening ports."""


def _show(report: dict[str, Any], as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps({"schema_version": 1, "ok": True, "result": report}))
        return
    if "installed_version" in report:
        click.echo(f"Local Control version: {report['installed_version'] or 'unknown'}")
    click.echo(f"Log directories: {', '.join(report['directories'])}")
    if not report["files"]:
        click.echo("No main-*.log files found. Use --dir to select a Control log directory.")
    elif not report["events"]:
        click.echo("No matching events.")
    for event in report["events"]:
        click.echo(f"{event['file']}:{event['line']} (Control {event['version'] or 'unknown'})")
        for entry in [*event["context"], event]:
            message = "".join(c if c.isprintable() else " " for c in entry["message"])
            click.echo(f"  {entry['time']} {entry['level'] or '-'} {message}")
        if "advice" in event:
            click.echo(f"  {event['advice']}")


@control.command(cls=JsonCommand)
@click.option("--dir", "directory", type=click.Path(path_type=Path, file_okay=False, exists=True), help="Log folder.")
@click.option("--errors", is_flag=True, help="Warnings and errors, or likely failures in older logs.")
@click.option("--contains", default="", help="Case-insensitive text in the event message.")
@click.option("--context", type=click.IntRange(0, 50), default=0, help="Preceding events from the same file.")
@click.option("--limit", type=click.IntRange(1, 500), default=20, show_default=True, help="Most recent matches.")
@click.option("--json", "as_json", is_flag=True, help="Emit structured JSON.")
def logs(directory: Path | None, errors: bool, contains: str, context: int, limit: int, as_json: bool) -> None:
    """Show recent application events, including rotated logs."""
    _show(control_logs.read_logs(directory, limit, errors, contains, context), as_json)


@control.command(cls=JsonCommand)
@click.option("--dir", "directory", type=click.Path(path_type=Path, file_okay=False, exists=True), help="Log folder.")
@click.option("--limit", type=click.IntRange(1, 100), default=10, show_default=True, help="Most recent problems.")
@click.option("--json", "as_json", is_flag=True, help="Emit structured JSON.")
def diagnose(directory: Path | None, limit: int, as_json: bool) -> None:
    """Explain recent warnings and failures using local log evidence."""
    report = control_logs.read_logs(directory, limit, True, "", 3, summarize=True)
    report["installed_version"] = control_logs.installed_version()
    for event in report["events"]:
        event["advice"] = control_logs.explain(event)
    _show(report, as_json)
