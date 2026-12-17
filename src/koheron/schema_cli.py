"""Offline discovery of the installed CLI and its declared output contracts."""

from __future__ import annotations

import inspect
import json
import math
import shlex
from typing import Any

import click

from .cli_contracts import CONTRACTS, PARAMETER_CONSTRAINTS, PROTOCOLS, WORKFLOWS
from .cli_output import JsonCommand
from .version import __version__


def _json_value(value: Any) -> Any:
    """Keep metadata serializable without executing defaults or exposing reprs."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items() if isinstance(key, str)}
    return None


def _parameters(command: click.Command, ctx: click.Context, path: tuple[str, ...]) -> list[dict[str, Any]]:
    parameters = []
    for param in command.get_params(ctx):
        if getattr(param, "hidden", False):
            continue
        info = _json_value(param.to_info_dict())
        info["default_is_dynamic"] = callable(param.default)
        constraints = PARAMETER_CONSTRAINTS.get(path, {}).get(param.name)
        if constraints is not None:
            info["constraints"] = constraints
        parameters.append(info)
    return parameters


def _commands(
    command: click.Command, path: tuple[str, ...] = (), parent: click.Context | None = None,
) -> list[dict[str, Any]]:
    # Construct contexts without parsing arguments: parsing can read environment
    # values, execute callbacks, or prompt. Discovery must do none of those.
    with click.Context(command, info_name=path[-1] if path else "koheron", parent=parent) as ctx:
        entry = {
            "path": list(path), "usage": command.get_usage(ctx),
            "kind": "group" if isinstance(command, click.Group) else "command",
            "help": inspect.cleandoc(command.help or ""),
            "parameters": _parameters(command, ctx, path),
            "behavior": CONTRACTS.get(path, {
                "connection": "unknown", "effect": "unknown", "protocol": None,
                "notes": ["No behavior or output contract is declared for this command."],
            }),
        }
        entries = [entry]
        if isinstance(command, click.Group):
            for name in command.list_commands(ctx):
                child = command.get_command(ctx, name)
                if child is not None and not child.hidden:
                    entries.extend(_commands(child, (*path, name), ctx))
        return entries


def _show_parameter(param: dict[str, Any], required: bool) -> None:
    names = ", ".join(param["opts"] + param["secondary_opts"])
    details = [param["type"]["name"]]
    if required or param["required"]:
        details.append("required")
    if param["multiple"]:
        details.append("repeatable")
    if param["default_is_dynamic"]:
        details.append("default: dynamic (not evaluated)")
    elif param["default"] is not None:
        details.append(f"default: {json.dumps(param['default'])}")
    if param["envvar"]:
        details.append(f"env: {param['envvar']}")
    if "choices" in param["type"]:
        details.append("choices: " + ", ".join(str(value) for value in param["type"]["choices"]))
    constraints = param.get("constraints", {})
    for label, bound in (("min", "minimum"), ("max", "maximum")):
        value = constraints.get(bound, param["type"].get(label))
        if value is not None:
            details.append(f"{label}: {value}")
    if "exclusive_minimum" in constraints:
        details.append(f"> {constraints['exclusive_minimum']}")
    if constraints.get("finite"):
        details.append("finite")
    click.echo(f"  {names}: {'; '.join(details)}")
    if param.get("help"):
        click.echo(f"    {param['help']}")


@click.command(cls=JsonCommand, short_help="Inspect CLI parameters and output contracts.")
@click.argument("command_path", nargs=-1)
@click.option("--json", "as_json", is_flag=True, help="Print the machine-readable CLI catalog.")
@click.pass_context
def schema(ctx: click.Context, command_path: tuple[str, ...], as_json: bool) -> None:
    """Discover commands, parameters, output contracts, and workflow examples.

    Runs offline. Optionally select a command, e.g. 'schema controller describe'.
    Ancestor options are included to show where connection options belong.
    """
    entries = _commands(ctx.find_root().command)
    if not any(tuple(entry["path"]) == command_path for entry in entries):
        available = ", ".join(" ".join(entry["path"]) for entry in entries if entry["path"])
        raise click.UsageError(f"Unknown command path {' '.join(command_path)!r}. Available: {available}")
    selected = [entry for entry in entries if tuple(entry["path"][:len(command_path)]) == command_path]
    ancestors = [entry for entry in entries if (
        len(entry["path"]) < len(command_path) and tuple(entry["path"]) == command_path[:len(entry["path"])]
    )]
    protocols = {entry["behavior"]["protocol"] for entry in [*ancestors, *selected]}
    connections = {entry["behavior"]["connection"] for entry in selected}
    if any(
        "--server" in param["opts"]
        for entry in selected if tuple(entry["path"]) in CONTRACTS
        for param in entry["parameters"]
    ):
        connections.add("control")
    workflows = [workflow for workflow in WORKFLOWS if workflow["connection"] in connections]
    result = {
        "cli_version": __version__, "selected_path": list(command_path), "commands": selected, "context": ancestors,
        "json_schema_dialect": "https://json-schema.org/draft/2020-12/schema",
        "protocols": {name: protocol for name, protocol in PROTOCOLS.items() if name in protocols},
        "workflows": workflows,
    }
    if as_json:
        click.echo(json.dumps({"schema_version": 1, "ok": True, "result": result}, allow_nan=False))
        return
    click.echo(f"Koheron {__version__} CLI catalog (offline)")
    for entry in selected:
        behavior = entry["behavior"]
        label = " ".join(["koheron", *entry["path"]])
        click.echo(f"{label:<30} {behavior['connection']:<12} {behavior['effect']}")
    if command_path:
        required_options = {
            (tuple(option["path"]), option["name"])
            for entry in selected for option in entry["behavior"].get("required_options", [])
        }
        for entry in [*ancestors, selected[0]]:
            click.echo(f"\n{entry['usage']}")
            # Keep inherited scopes concise while still showing option placement.
            click.echo(entry["help"] if entry is selected[0] else entry["help"].split("\n\n")[0])
            for param in entry["parameters"]:
                _show_parameter(param, (tuple(entry["path"]), param["name"]) in required_options)
            for note in (*entry["behavior"].get("requirements", []), *entry["behavior"].get("notes", [])):
                click.echo(f"  {note}")
        for workflow in workflows:
            click.echo(f"\nWorkflow: {workflow['description']}")
            for step in workflow["steps"]:
                optional = " (optional write)" if step.get("optional") else ""
                click.echo(f"  {shlex.join(step['argv'])}{optional}")
            click.echo("  Replace placeholders with values from:")
            for name, source in workflow["placeholders"].items():
                click.echo(f"    {name}: {source}")
            for note in workflow.get("notes", []):
                click.echo(f"  {note}")
    click.echo("\nUse 'schema COMMAND --json' for parameter and output schemas.")
    if not command_path:
        click.echo("For direct USB, use scan --port PORT → controller describe → docs controller.")
        click.echo("Use 'schema log' for Koheron Control discovery and readings without a terminal.")
        click.echo("Ethernet: supply a known --host, then devices → commands; devices lists drivers on that host.")
