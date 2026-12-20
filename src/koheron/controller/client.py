"""Metadata and status helpers for KoheronController."""
from __future__ import annotations

import math
from typing import Any

from .api import CommandInfo, ControllerApi
from .errors import (
    CommandAccessError,
    CommandValidationError,
    StatusCacheError,
    StatusCrcError,
    StatusPayloadError,
    UnknownCommandError,
)
from .status import DeltaStatusMetadata, parse_status_format
from .transport import Transport

_DYNAMIC_WRITE_FORMATS = {"f", "u", "x"}


class _MetadataClientMixin:
    """Implementation helpers mixed into the public firmware-aware client."""

    _api: ControllerApi
    _transport: Transport
    _delta_metadata: DeltaStatusMetadata | None
    _delta_cache: dict[int, bytes] | None
    _delta_crc: int | None

    def command(self, name: str, *args: object) -> str:
        raise NotImplementedError

    def get(self, name: str) -> Any:
        raise NotImplementedError

    def set(self, name: str, value: object) -> None:
        raise NotImplementedError

    def _init_metadata_state(self) -> None:
        object.__setattr__(self, "_delta_metadata", None)
        object.__setattr__(self, "_delta_cache", None)
        object.__setattr__(self, "_delta_crc", None)

    def delta_status(self) -> object:
        """Return complete active status reconstructed from firmware deltas."""
        for schema_attempt in range(2):
            try:
                metadata = self._delta_metadata
                if metadata is None:
                    fmt = parse_status_format(self.command("fmtlist"))
                    mask_text = self.command("stmsk").strip()
                    try:
                        mask = int(mask_text, 16)
                    except ValueError as exc:
                        raise StatusPayloadError("stmsk is not hexadecimal") from exc
                    metadata = DeltaStatusMetadata.create(fmt, mask)
                    object.__setattr__(self, "_delta_metadata", metadata)
                # The firmware compact-delta syntax has no space before the CRC.
                command = "%" if self._delta_crc is None else f"%{self._delta_crc:04X}"
                max_payload_size = 8 + sum(metadata.field_sizes[i] for i in metadata.active_indices) + 2
                payload = self._transport.query_binary_delta(command, max_payload_size)
                status, cache, received_crc = metadata.apply(payload, self._delta_cache)
                object.__setattr__(self, "_delta_cache", cache)
                object.__setattr__(self, "_delta_crc", received_crc)
                return status
            except StatusCrcError:
                # The payload shape was valid, so the active schema and mask
                # remain usable.  Discard only the state baseline; the next
                # call can request a full snapshot directly.
                object.__setattr__(self, "_delta_cache", None)
                object.__setattr__(self, "_delta_crc", None)
                raise
            except StatusCacheError:
                self._invalidate_delta_status()
                if schema_attempt == 0:
                    continue
                raise
            except Exception:
                self._invalidate_delta_status()
                raise
        raise AssertionError("unreachable")

    def get_text(self, name: str) -> str:
        return str(self.get(name)).strip()

    def get_float(self, name: str) -> float:
        value = self.get_text(name)
        try:
            number = float(value)
        except ValueError as exc:
            raise CommandValidationError(f"Command {name!r} returned a non-numeric value: {value!r}") from exc
        if not math.isfinite(number):
            raise CommandValidationError(f"Command {name!r} returned a non-finite value: {value!r}")
        return number

    def get_int(self, name: str) -> int:
        value = self.get_text(name)
        try:
            return int(value, 0)
        except ValueError:
            try:
                number = float(value)
            except ValueError as exc:
                raise CommandValidationError(f"Command {name!r} returned a non-integer value: {value!r}") from exc
            if not math.isfinite(number) or not number.is_integer():
                raise CommandValidationError(f"Command {name!r} returned a non-integer value: {value!r}")
            return int(number)

    def get_values(self, name: str, *, expected: int | None = None) -> tuple[float, ...]:
        value = self.get(name)
        items = value if isinstance(value, (tuple, list)) else str(value).strip().split()
        try:
            values = tuple(float(item) for item in items)
        except (TypeError, ValueError) as exc:
            raise CommandValidationError(f"Command {name!r} returned non-numeric values: {value!r}") from exc
        if not all(math.isfinite(item) for item in values):
            raise CommandValidationError(f"Command {name!r} returned non-finite values: {value!r}")
        if expected is not None and len(values) != expected:
            raise CommandValidationError(f"Command {name!r} returned {len(values)} values; expected {expected}")
        return values

    def set_float(self, name: str, value: float) -> None:
        self.set(name, value)

    def set_int(self, name: str, value: int) -> None:
        self.set(name, value)

    def set_values(self, name: str, *values: object) -> None:
        command = self._api.get_command(name)
        if not command.writable:
            raise CommandAccessError(f"Command {name!r} is not writable")
        self.command(name, *values)

    def _invalidate_delta_status(self) -> None:
        object.__setattr__(self, "_delta_metadata", None)
        object.__setattr__(self, "_delta_cache", None)
        object.__setattr__(self, "_delta_crc", None)

    def commands(self) -> list[str]:
        return self._api.commands()

    def command_info(self, name: str) -> CommandInfo:
        """Return immutable metadata for a command on the connected firmware."""
        return self._api.get_command(name)

    def __setattr__(self, name: str, value: object) -> None:
        if name.startswith("_") or "_api" not in self.__dict__:
            object.__setattr__(self, name, value)
            return
        try:
            command = self._api.get_command(name)
        except UnknownCommandError as exc:
            raise AttributeError(f"Unknown controller command {name!r}") from exc
        if (
            not name.isidentifier() or hasattr(type(self), name)
            or command.is_raw_binary or not command.writable
            or not (command.format in _DYNAMIC_WRITE_FORMATS or command.is_bool)
        ):
            raise AttributeError(name)
        self.set(name, value)

    def _format_value(self, command: CommandInfo, value: object) -> str:
        if command.command in {"tecerr", "lasererr"}:
            if not isinstance(value, str) or value != "clr":
                raise CommandValidationError(f"Command {command.command!r} expects 'clr'")
            return "clr"
        is_boolean = command.is_bool or (
            command.format == "u" and command.numeric_min == 0 and command.numeric_max == 1
        )
        if is_boolean:
            scalar = type(value) in (bool, int, float, str)
            if not scalar:
                import numpy as np

                scalar = np.isscalar(value)
            if scalar and value in (0, 1, "0", "1"):
                return "1" if value in (1, "1") else "0"
            raise CommandValidationError(f"Command {command.command!r} expects a boolean value")
        number: float | None
        if command.format in {"f", "u", "x"}:
            number = self._required_numeric_value(command, value)
        else:
            number = self._numeric_value(value)
        if number is not None:
            if command.numeric_min is not None and number < command.numeric_min:
                raise CommandValidationError(f"Value for {command.command!r} is below minimum {command.min}")
            if command.numeric_max is not None and number > command.numeric_max:
                raise CommandValidationError(f"Value for {command.command!r} is above maximum {command.max}")
        if command.format in {"u", "x"}:
            if number is None or not number.is_integer():
                raise CommandValidationError(f"Command {command.command!r} expects an integer value")
            if command.format == "x":
                return format(int(number), "x")
            return str(int(number))
        if isinstance(value, bool):
            return "1" if value else "0"
        return str(value)

    @classmethod
    def _required_numeric_value(cls, command: CommandInfo, value: object) -> float:
        if command.format == "x" and isinstance(value, str):
            try:
                return float(int(value, 16))
            except (ValueError, OverflowError) as exc:
                raise CommandValidationError(
                    f"Command {command.command!r} expects a hexadecimal integer"
                ) from exc
        if command.format == "u" and isinstance(value, str):
            try:
                return float(int(value, 0))
            except (ValueError, OverflowError):
                pass
        number = cls._numeric_value(value)
        if number is None:
            raise CommandValidationError(f"Command {command.command!r} expects a finite numeric value")
        return number

    @staticmethod
    def _numeric_value(value: object) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None
