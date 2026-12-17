"""Shared structured errors for noninteractive CLI commands."""

from __future__ import annotations

import json
from typing import Any

import click
import requests

from .controller.errors import (
    CommandAccessError,
    CommandValidationError,
    DeviceIdentityError,
    FirmwareError,
    KoheronControllerError,
    TransportError,
    TransportTimeoutError,
    UnknownCommandError,
    UnsupportedFeatureError,
)


def _is_timeout(error: BaseException) -> bool:
    """Recognize socket timeouts wrapped by the SDK connection helpers."""
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, (TimeoutError, requests.Timeout, TransportTimeoutError)):
            return True
        cause = cause.__cause__
    return False


ERROR_TYPES: tuple[tuple[type[Exception], str, int], ...] = (
    (click.ClickException, "usage_error", 2),
    (UnknownCommandError, "unknown_command", 2),
    (CommandAccessError, "command_access", 2),
    (CommandValidationError, "invalid_value", 2),
    (UnsupportedFeatureError, "unsupported_command", 2),
    (TransportError, "transport_error", 1),
    (DeviceIdentityError, "identity_mismatch", 1),
    (FirmwareError, "firmware_error", 1),
    (InterruptedError, "interrupted", 130),
    (requests.HTTPError, "http_error", 1),
    (json.JSONDecodeError, "protocol_error", 1),
    (requests.RequestException, "connection_error", 1),
    (OSError, "connection_error", 1),
    (ValueError, "invalid_value", 2),
)
ERROR_EXIT_CODES = {code: exit_code for _, code, exit_code in ERROR_TYPES}
ERROR_EXIT_CODES.update(controller_error=1, timeout=3)


class CliError(click.ClickException):
    def __init__(self, error: Exception, ctx: click.Context) -> None:
        message = error.format_message() if isinstance(error, click.ClickException) else str(error)
        super().__init__(message)
        self.as_json = ctx.meta.get("cli_json", False)
        self.messages = ctx.meta.get("cli_messages", [])
        self.device = ctx.meta.get("cli_device")
        self.code, self.exit_code = "controller_error", 1
        for error_type, code, exit_code in ERROR_TYPES:
            if isinstance(error, error_type):
                self.code, self.exit_code = code, exit_code
                break
        if _is_timeout(error):
            self.code, self.exit_code = "timeout", 3

    def show(self, file: Any = None) -> None:
        if self.as_json:
            payload: dict[str, Any] = {
                "schema_version": 1,
                "ok": False,
                "error": {"code": self.code, "message": self.message},
            }
            if self.messages:
                payload["messages"] = self.messages
            if self.device is not None:
                payload["device"] = self.device
            click.echo(json.dumps(payload), file=file, err=True)
        else:
            for message in self.messages:
                click.echo(message, file=file, err=True)
            super().show(file)


class JsonCommand(click.Command):
    """Apply structured errors to both option parsing and command execution."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        options = args[:args.index("--")] if "--" in args else args
        ctx.meta["cli_json"] = "--json" in options
        try:
            return super().parse_args(ctx, args)
        except click.ClickException as exc:
            raise CliError(exc, ctx) from exc

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except CliError:
            raise
        except (click.ClickException, KoheronControllerError, requests.RequestException, OSError, ValueError) as exc:
            raise CliError(exc, ctx) from exc
        except (KeyboardInterrupt, EOFError) as exc:
            raise CliError(InterruptedError("Operation interrupted"), ctx) from exc


class JsonGroup(JsonCommand, click.Group):
    """Structured error handling around a group and its subcommands."""
