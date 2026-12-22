"""API metadata loading for Koheron controllers."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from html import unescape
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .errors import ApiError, UnknownCommandError

if TYPE_CHECKING:
    from importlib.abc import Traversable

_READ_ONLY_COMMANDS = {"model", "serial", "userdata"}


@dataclass(frozen=True)
class CommandInfo:
    command: str
    description: str | None = None
    type: str = "R/W"
    unit: str | None = None
    default: Any = None
    min: Any = None
    max: Any = None
    format: str | None = None
    flags: tuple[str, ...] = ()
    retry_safe: bool = False
    numeric_min: float | None = None
    numeric_max: float | None = None

    @property
    def name(self) -> str:
        return self.command

    @property
    def readable(self) -> bool:
        return self.type in {"R", "R/W"}

    @property
    def writable(self) -> bool:
        return self.type in {"W", "R/W"}

    @property
    def is_bool(self) -> bool:
        return "boolean" in self.flags

    @property
    def accepts_pair(self) -> bool:
        return bool({"pair", "optional_pair", "channel_value", "register_value"}.intersection(self.flags))

    @property
    def is_raw_binary(self) -> bool:
        return "binary" in self.flags or (self.format in {"b"} or (self.format or "").endswith("b"))


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _infer_format(entry: dict[str, Any]) -> str | None:
    """Infer the scalar wire format when SDK V0 metadata omits it.

    V0 public tables predate the generated ``format`` field.  A decimal
    default is enough to identify the floating-point commands without
    guessing formats for string-valued commands or commands whose limits are
    symbolic (for example ``rtmin``/``rtmax``).
    """
    if entry.get("format") is not None:
        return entry["format"]
    default = entry.get("default")
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        return "f" if isinstance(default, float) else "u"
    if isinstance(default, str):
        try:
            float(default)
        except ValueError:
            return None
        return "f" if any(character in default.lower() for character in (".", "e")) else "u"
    return None


def _entry_to_command(entry: dict[str, Any]) -> CommandInfo:
    command = entry.get("command") or entry.get("name")
    if not isinstance(command, str) or not command:
        raise ApiError("API command entry is missing a command name")
    flags = entry.get("flags") or []
    if not isinstance(flags, list):
        raise ApiError(f"API command {command!r} has invalid flags")
    cmd_type = entry.get("type") or "R/W"
    return CommandInfo(
        command=command,
        description=unescape(entry["description"]) if entry.get("description") else None,
        type=str(cmd_type),
        unit=unescape(entry["unit"]) if entry.get("unit") else None,
        default=entry.get("default"),
        min=entry.get("min"),
        max=entry.get("max"),
        format=_infer_format(entry),
        flags=tuple(str(flag) for flag in flags),
        retry_safe=bool(entry.get("retry_safe", False)),
        numeric_min=_as_float(entry.get("min")),
        numeric_max=_as_float(entry.get("max")),
    )


class ControllerApi:
    def __init__(self, commands: list[CommandInfo]) -> None:
        self._commands: dict[str, CommandInfo] = {}
        for cmd in commands:
            if cmd.command in self._commands:
                raise ApiError(f"Duplicate command in API metadata: {cmd.command}")
            self._commands[cmd.command] = cmd

    def get_command(self, name: str) -> CommandInfo:
        try:
            return self._commands[name]
        except KeyError as exc:
            raise UnknownCommandError(f"Unknown command: {name}") from exc

    def commands(self) -> list[str]:
        return list(self._commands)

    def public(self) -> "ControllerApi":
        """Apply standard access modes to the commands in this profile."""
        commands = []
        for command in self._commands.values():
            if command.command == "save":
                command = replace(command, description=command.description or "Save configuration in EEPROM", type="W")
            elif command.command in _READ_ONLY_COMMANDS:
                command = replace(command, type="R")
            commands.append(command)
        return ControllerApi(commands)


def _commands_from_yaml(data: Any) -> list[CommandInfo]:
    if isinstance(data, dict):
        entries = data.get("commands") or data.get("api")
    else:
        entries = data
    if not isinstance(entries, list):
        raise ApiError("API YAML must contain a command list")
    commands: list[CommandInfo] = []
    for entry in entries:
        if isinstance(entry, str):
            commands.append(CommandInfo(command=entry))
        elif isinstance(entry, dict):
            # Empty entries are documentation section headings, not commands.
            if entry.get("description") is None and entry.get("type") is None:
                continue
            commands.append(_entry_to_command(entry))
    return commands


def load_api_from_path(path: str | Path) -> ControllerApi:
    path = Path(path)
    return _load_api(path.parent, path.name)


def packaged_profiles() -> list[tuple[str, str]]:
    """List installed product profiles, excluding shared command definitions."""
    versions = {"api.yml": "v0", "v1.yml": "v1"}
    profiles = []
    for entry in resources.files(__package__ + ".data").iterdir():
        model, _, suffix = entry.name.partition("-")
        if suffix in versions and model != "common" and entry.is_file():
            profiles.append((model, versions[suffix]))
    return sorted(profiles)


def load_api_for_product(product: str) -> ControllerApi:
    """Load the packaged public API for a product."""
    directory = resources.files(__package__ + ".data")
    filename = f"{product}-api.yml"
    if not directory.joinpath(filename).is_file():
        raise ApiError(f"No packaged API metadata found for product {product!r}")
    return ControllerApi(list(_packaged_commands(filename)))


def load_api_for_firmware(product: str, firmware: str) -> ControllerApi:
    """Load the packaged API contract for a product and firmware generation."""
    filename = f"{product}-api.yml" if firmware == "v0" else f"{product}-{firmware}.yml"
    directory = resources.files(__package__ + ".data")
    if not directory.joinpath(filename).is_file():
        raise ApiError(f"No packaged {firmware} API metadata found for product {product!r}")
    return ControllerApi(list(_packaged_commands(filename)))


@lru_cache(maxsize=64)
def _packaged_commands(filename: str) -> tuple[CommandInfo, ...]:
    """Reuse frozen command definitions only for installed profiles."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    api = _load_api(resources.files(__package__ + ".data"), filename, loader)
    return tuple(api.get_command(name) for name in api.commands())


def _load_api(directory: Traversable, filename: str, loader: type[Any] = yaml.SafeLoader) -> ControllerApi:
    """Parse a profile and its base using the same safe YAML loader."""
    with directory.joinpath(filename).open("r", encoding="utf-8") as handle:
        data = yaml.load(handle, Loader=loader)
    if isinstance(data, dict) and data.get("base"):
        with directory.joinpath(str(data["base"])).open("r", encoding="utf-8") as handle:
            base = ControllerApi(_commands_from_yaml(yaml.load(handle, Loader=loader)))
        commands: list[CommandInfo] = []
        for entry in data.get("commands", []):
            if isinstance(entry, str):
                try:
                    commands.append(base.get_command(entry))
                except UnknownCommandError:
                    commands.append(CommandInfo(command=entry))
            elif isinstance(entry, dict):
                commands.append(_entry_to_command(entry))
        return ControllerApi(commands).public()
    return ControllerApi(_commands_from_yaml(data)).public()


def api_from_help(text: str, public_api: ControllerApi) -> ControllerApi:
    """Intersect a V1 help response with the selected product profile."""
    commands: list[CommandInfo] = []
    seen: set[str] = set()
    public_names = set(public_api.commands())
    for line in text.splitlines():
        fields = line.strip().split()
        if len(fields) < 2:
            continue
        command, access = fields[:2]
        if access not in {"r", "w", "rw"}:
            continue
        if command not in public_names:
            continue
        if command in seen:
            continue
        reference = public_api.get_command(command)
        if command in _READ_ONLY_COMMANDS:
            reference = replace(reference, type="R")
        readable = reference.readable and "r" in access
        writable = reference.writable and "w" in access
        if not readable and not writable:
            continue
        seen.add(command)
        public_access = "R/W" if readable and writable else "R" if readable else "W"
        commands.append(
            replace(
                reference,
                type=public_access,
                format=fields[2] if len(fields) > 2 and fields[2] else reference.format,
            )
        )
    if not commands:
        raise ApiError("V1 help response did not contain command metadata")
    return ControllerApi(commands)
