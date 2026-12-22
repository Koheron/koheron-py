"""Firmware-version-neutral controller functionality."""
from __future__ import annotations

import math
import operator
import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from .api import CommandInfo, api_from_help, load_api_for_firmware
from .client import _MetadataClientMixin
from .discovery import _find_controller
from .error_codes import (
    error_names_for_product,
    error_names_from_list,
    errors_for_product,
    errors_from_list,
)
from .errors import (
    CommandAccessError,
    CommandValidationError,
    DeviceIdentityError,
    FirmwareIdentificationError,
    SequencerTransferError,
    TransportError,
    TransportTimeoutError,
    UnknownCommandError,
    UnsupportedFeatureError,
)
from .sequencer import (
    SequencerImage,
    SequencerSchema,
    compile_sequence,
    validate_sequence_image,
)
from .serial_adapter import SerialAdapterInfo, detect_serial_adapter
from .transport import ControlServerTransport, Transport


def _bounded_integer(value: object, label: str, low: int, high: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    raise CommandValidationError(f"{label} must be an integer from {low} to {high}")


def _selector(info: CommandInfo, value: object) -> str:
    if "register_value" in info.flags:
        return format(_bounded_integer(value, "Register index", 0, 15), "X")
    return str(_bounded_integer(value, "Channel", 1, 8))


@dataclass(frozen=True)
class FirmwareInfo:
    """Identification returned by a controller's common commands."""

    manufacturer: str | None
    model: str
    serial: str
    version: str

    @property
    def major_version(self) -> int | None:
        match = re.search(r"(?:^|[^0-9])V?(\d+)(?:\.|$)", self.version, re.IGNORECASE)
        return int(match.group(1)) if match else None


@dataclass(frozen=True)
class FirmwareCapabilities:
    """Features that are safe to use with the identified firmware."""

    version_major: int | None
    v1_extensions: bool
    delta_status: bool


def capabilities_for(info: FirmwareInfo) -> FirmwareCapabilities:
    """Derive conservative capabilities from a firmware version string."""
    is_v1 = info.major_version is not None and info.major_version >= 1
    return FirmwareCapabilities(version_major=info.major_version, v1_extensions=is_v1, delta_status=is_v1)


def _model_from_idn(response: str) -> str | None:
    """Return the model field from a complete SCPI identification reply."""
    fields = [field.strip() for field in response.split(",")]
    if len(fields) >= 4 and fields[1]:
        return fields[1]
    return None


def _validate_firmware(firmware: str) -> None:
    if firmware not in {"any", "v0", "v1"}:
        raise ValueError("firmware must be any, v0, or v1")


def _check_model(actual: str, expected: str | None) -> None:
    if expected is not None and expected not in (actual, actual.split("-", 1)[0]):
        raise FirmwareIdentificationError(f"Expected model {expected!r}, got {actual!r}")


class KoheronController(_MetadataClientMixin):
    """Controller connection with optional model and firmware validation."""

    @classmethod
    def connect(
        cls,
        serial: str | int,
        *,
        model: str | None = None,
        firmware: str = "any",
        ports: Sequence[str] | None = None,
        server: str | None = None,
        timeout: float = 1.0,
    ) -> KoheronController:
        """Find a controller by serial number and verify the opened connection.

        By default this sends identification queries to local serial ports at
        115200 and 460800 baud. Supply ports to restrict the search, or server
        to use only the devices already known to Koheron Control. The timeout
        applies per operation. Use the serial shown by the controller.
        """
        if not isinstance(serial, (str, int)) or isinstance(serial, bool):
            raise ValueError("Provide a board serial number.")
        expected = str(serial).strip()
        if expected[:2].upper() == "SN":
            expected = expected[2:]
        if not expected or any(char.isspace() for char in expected) or expected.startswith("-"):
            raise ValueError("Provide a nonempty serial number without whitespace.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        _validate_firmware(firmware)
        if server is not None:
            if ports is not None or not server.strip():
                raise ValueError("Provide a nonempty server without local ports.")
            transport = ControlServerTransport(expected, host=server, timeout=timeout, strict_discovery=True)
            controller = cls(transport=transport, model=model, firmware=firmware)
        else:
            if isinstance(ports, str):
                raise ValueError("Use a list of ports, for example ports=['COM3'].")
            selected = tuple(ports) if ports is not None else ()
            if ports is not None and (not selected or any(not isinstance(p, str) or not p.strip() for p in selected)):
                raise ValueError("Provide at least one nonempty port name.")
            board = _find_controller(expected, selected, min(timeout, 0.5))
            controller = cls(board.port, baudrate=board.baudrate, timeout=timeout, model=model, firmware=firmware)
        try:
            controller.require_serial(expected)
        except BaseException:
            with suppress(Exception):
                controller.close()
            raise
        return controller

    def __init__(
        self,
        port: str | None = None,
        *,
        baudrate: int = 115200,
        timeout: float = 1.0,
        firmware: str = "any",
        model: str | None = None,
        transport: Transport | None = None,
    ) -> None:
        _validate_firmware(firmware)
        self._serial_port = port if transport is None else None
        if transport is None:
            if port is None:
                raise ValueError("port is required when transport is not provided")
            from .transport import PySerialTransport
            transport = PySerialTransport(port, baudrate=baudrate, timeout=timeout)
        self._closed = False
        self._controller = BasicController(transport)
        self._transport = transport
        try:
            self._initialize(firmware=firmware, model=model)
        except BaseException:
            with suppress(Exception):
                self.close()
            raise

    def _initialize(self, *, firmware: str, model: str | None) -> None:
        """Identify the controller and load its API after transport creation."""
        self._firmware_requirement = firmware
        # IDN? is the canonical identity path. Some V1 builds advertise the
        # legacy ``model`` command but reject its read form, which otherwise
        # leaves a sticky CMD_UNKNOWN error and prevents connection.
        identity = self.command("IDN?")
        self._model = _model_from_idn(identity) or self.command("model").strip()
        fields = [field.strip() for field in identity.split(",")]
        self._serial = fields[2] if len(fields) >= 4 and fields[1] and fields[2] else None
        _check_model(self._model, model)
        self._version = self.command("version").strip()
        actual_major = FirmwareInfo(None, self._model, "", self._version).major_version
        self._firmware = actual_major
        if firmware != "any" and actual_major != int(firmware[1:]):
            raise FirmwareIdentificationError(
                f"Expected firmware {firmware}, got version {self._version!r}"
            )
        # Model validation may receive a full hardware variant such as
        # ``CTL200-2-B-400-HV``; metadata is keyed by the base product name.
        self._product = self._model.split("-", 1)[0]
        if actual_major == 0:
            self._api = load_api_for_firmware(self._product, "v0")
            self._error_names = error_names_for_product(self._product)
            self._errors = errors_for_product(self._product)
        elif actual_major is not None and actual_major >= 1:
            try:
                self._api = api_from_help(
                    self.command("help"),
                    public_api=load_api_for_firmware(self._product, "v1"),
                )
                error_list = tuple(line.strip() for line in self.command("errlist").splitlines() if line.strip())
                self._error_names = error_names_from_list(error_list)
                self._errors = errors_from_list(error_list)
            except Exception as exc:
                raise FirmwareIdentificationError(
                    f"Could not retrieve the V1 command API from {self._model!r}: {exc}"
                ) from exc
        else:
            raise FirmwareIdentificationError(
                f"Cannot select a command API for firmware version {self._version!r}"
            )
        self._init_metadata_state()

    def command(self, name: str, *args: object) -> str:
        if self.__dict__.get("_firmware") == 0:
            if name == "help":
                if len(args) > 1:
                    return "Usage: help [command]"
                if args:
                    info = self._command_info(str(args[0]))
                    if info is None:
                        return f"Unknown command '{args[0]}'"
                    return f"{args[0]}: {info.description or ''} [{info.unit or ''}]"
                lines = []
                for command_name in self._api.commands():
                    command = self._api.get_command(command_name)
                    access = command.type.replace("R/W", "rw").replace("R", "r").replace("W", "w")
                    lines.append(f"  {command_name} {access} {command.format or ''}")
                return "\n".join(lines)
            if not args and name in {"fmtlist", "fmtseq", "stmsk"}:
                raise UnsupportedFeatureError(
                    f"V0 firmware does not provide the V1 binary-status command {name!r}"
                )
        info = self._command_info(name) if "_api" in self.__dict__ else None
        # Only explicitly classified observations and identification may be
        # repeated. Readability alone does not imply absence of side effects.
        retry_safe = name == "IDN?" or (info is not None and info.readable and info.retry_safe)
        attempts = 3 if not args and retry_safe else 1
        for attempt in range(attempts):
            try:
                result = self._controller.command(" ".join((name, *(str(arg) for arg in args))))
                break
            except TransportTimeoutError:
                if attempt == attempts - 1:
                    raise
        if name == "stmsk" and args:
            self._invalidate_delta_status()
        return result

    def get(self, name: str) -> Any:
        """Read a command declared by the identified product API."""
        info = self._command_info(name)
        if info is None:
            raise UnknownCommandError(f"Command {name!r} is not defined for {self._product}")
        if not info.readable:
            raise CommandAccessError(f"Command {name!r} is write-only")
        return self._read_command(name)

    def set(self, name: str, value: object) -> None:
        """Write a command declared by the identified product API."""
        info = self._command_info(name)
        if info is None:
            raise UnknownCommandError(f"Command {name!r} is not defined for {self._product}")
        if not info.writable:
            raise CommandAccessError(f"Command {name!r} is read-only")
        if info.accepts_pair:
            self._write_command(name, value)
        else:
            self.command(name, self._format_value(info, value))

    def save(self) -> str:
        """Persist the current public configuration in EEPROM."""
        return self.command("save")

    def sequencer_schema(self) -> SequencerSchema:
        """Capture the live status and writable-command schemas."""
        if self._firmware is None or self._firmware < 1:
            raise UnsupportedFeatureError("Native KSEQ programs require V1 firmware")
        return SequencerSchema.from_responses(self.command("fmtlist"), self.command("fmtseq"))

    def compile_sequence(self, source: str) -> SequencerImage:
        """Compile KSEQ source against schemas captured from this controller."""
        return compile_sequence(source, self.sequencer_schema())

    def upload_sequence(
        self,
        program: str | bytes | SequencerImage,
        *,
        start: bool = False,
    ) -> SequencerImage:
        """Compile or validate, transfer, and byte-verify a KSEQ program."""
        schema = self.sequencer_schema()
        if isinstance(program, str):
            image = compile_sequence(program, schema)
        elif isinstance(program, SequencerImage):
            image = validate_sequence_image(program.data, schema)
        else:
            image = validate_sequence_image(bytes(program), schema)
        if len(image.data) > 1024:
            raise SequencerTransferError("Sequencer image exceeds the 1024-byte user-memory allocation")
        if not getattr(self._transport, "supports_memory_pages", True):
            raise SequencerTransferError("Sequencer upload requires a transport with user-memory page access")
        padded = image.data.ljust(1024, b"\0")
        try:
            stop_reply = self.command("sequ", 0).strip()
            if stop_reply != "0":
                raise SequencerTransferError(f"Sequencer stop was not accepted: {stop_reply!r}")
            for page in range(32):
                self._transport.write_memory_page(page, padded[32 * page : 32 * (page + 1)])
            readback = b"".join(self._transport.read_memory_page(page) for page in range(32))
            if readback != padded:
                offset = next(index for index, pair in enumerate(zip(readback, padded)) if pair[0] != pair[1])
                raise SequencerTransferError(
                    f"Sequencer verification failed at byte 0x{offset:03x}: "
                    f"wrote {padded[offset]:02x}, read {readback[offset]:02x}"
                )
            if start:
                start_reply = self.command("sequ", 1).strip()
                if start_reply != "1":
                    raise SequencerTransferError(f"Sequencer start was not accepted: {start_reply!r}")
            return image
        except SequencerTransferError:
            raise
        except Exception as exc:
            raise SequencerTransferError(f"Sequencer transfer failed: {exc}") from exc

    def errclr(self, mask: int = 0xFFFFFFFF) -> int:
        """Clear only the selected error bits; the default selects all bits.

        The mask must be a 32-bit unsigned integer. The command is sent once
        and is never retried with a broader mask after a failure.
        """
        message = "errclr mask must be a 32-bit unsigned integer"
        if isinstance(mask, bool):
            raise CommandValidationError(message)
        try:
            mask = operator.index(mask)
        except TypeError as exc:
            raise CommandValidationError(message) from exc
        if not 0 <= mask <= 0xFFFFFFFF:
            raise CommandValidationError(message)
        args = () if self._firmware != 0 and mask == 0xFFFFFFFF else (f"{mask:x}",)
        response = self.command("errclr", *args)
        return int(response, 16) if response.strip() else 0

    def close(self) -> None:
        if self.__dict__.get("_closed", False):
            return
        self._closed = True
        controller = self.__dict__.get("_controller")
        if controller is not None:
            controller.close()

    def __enter__(self) -> "KoheronController":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    @property
    def serial_adapter(self) -> SerialAdapterInfo | None:
        """USB adapter identity, separate from the attached controller serial."""
        return detect_serial_adapter(self._serial_port) if self._serial_port is not None else None

    @property
    def actual_model(self) -> str:
        return self._model

    @property
    def actual_version(self) -> str:
        return self._version

    @property
    def actual_serial(self) -> str:
        """Serial text from IDN?, or a cached legacy serial read when needed."""
        if self._serial is None:
            serial = self.command("serial").strip()
            if not serial or any(character.isspace() for character in serial):
                raise FirmwareIdentificationError(f"Invalid serial number reply: {serial!r}")
            self._serial = serial
        return self._serial

    def require_serial(self, expected: str) -> None:
        """Require an exact serial match before the caller performs operations.

        Pass the digits reported by the board as a string, without the SN prefix.
        This check does not reserve or authenticate the device.
        """
        if not isinstance(expected, str) or not expected or any(char.isspace() for char in expected):
            raise ValueError("expected serial must be a nonempty string without whitespace")
        actual = self.actual_serial
        if actual != expected:
            raise DeviceIdentityError(f"Expected serial {expected!r}, got {actual!r}")

    @property
    def firmware_requirement(self) -> str:
        return self._firmware_requirement

    @property
    def Errors(self) -> type:
        """Error enum from V0 metadata or the V1 ``errlist`` response."""
        return self._errors

    @property
    def error_names(self) -> dict[int, str]:
        """Error names indexed by firmware error bit."""
        return self._error_names

    def _command_info(self, name: str) -> CommandInfo | None:
        try:
            return self._api.get_command(name)
        except UnknownCommandError:
            return None

    def _parse_response(self, name: str, response: str, *, selected: bool = False) -> Any:
        value = response.strip()
        tokens = value.split()
        info = self._command_info(name)
        if info is not None and info.format == "s":
            return value
        if info is not None and "register_value" in info.flags:
            if len(tokens) != (1 if selected else 16) or not all(re.fullmatch(r"[a-fA-F0-9]{8}", t) for t in tokens):
                raise TransportError(f"Invalid sequencer register data: {value!r}")
            words = tuple(int(t, 16) for t in tokens)
            return words[0] if selected else words
        if info is not None and info.accepts_pair:
            # DRV800 returns every channel for a bare query and one value for
            # a selected channel. Both CTL300E and TEC200 always reply in pairs.
            count = (1 if selected else 8) if "channel_value" in info.flags else 2
            try:
                if len(tokens) != count:
                    raise ValueError
                values = tuple(map(float, tokens))
            except ValueError as exc:
                raise TransportError(f"Expected {count} numeric values for {name!r}, received {value!r}") from exc
            return values[0] if count == 1 else values
        if info is not None and info.format == "Q":
            if not re.fullmatch(r"[0-9]{1,20}", value) or int(value) >= 2**64:
                raise TransportError(f"Command {name!r} returned invalid uint64 data: {value!r}")
            return int(value)
        if self._product == "TEC200" and self._firmware != 0 and name == "agstat":
            # Flags, counts and the 64-bit age must not round through float.
            try:
                if len(tokens) != 13:
                    raise ValueError
                return tuple(map(int, tokens[:7])) + tuple(map(float, tokens[7:]))
            except ValueError as exc:
                raise TransportError(f"Invalid TEC status: {value!r}") from exc
        if len(tokens) > 1:
            try:
                return tuple(float(token) for token in tokens)
            except ValueError:
                return tuple(tokens)
        if info is not None and info.format == "x":
            try:
                return int(value, 16)
            except ValueError as exc:
                raise TransportError(f"Command {name!r} returned invalid hexadecimal data: {value!r}") from exc
        if info is not None and info.format == "u":
            try:
                return int(value, 0)
            except ValueError as exc:
                raise TransportError(f"Command {name!r} returned an invalid integer: {value!r}") from exc
        if info is not None and info.format == "f":
            try:
                return float(value)
            except ValueError as exc:
                raise TransportError(f"Command {name!r} returned an invalid number: {value!r}") from exc
        return value

    def _read_command(self, name: str, *args: object) -> Any:
        info = self._command_info(name)
        if args and info is not None:
            if len(args) == 1 and ("register_value" in info.flags or "channel_value" in info.flags):
                reply = self.command(name, _selector(info, args[0]))
                return self._parse_response(name, reply, selected=True)
            if info.writable:
                return self._write_command(name, *args)
            # Read arguments select averaging or a DRV800 measurement channel.
            if name != "ain" and not (self._product == "DRV800" and name in {"imon", "vmon", "vdrop"}):
                raise CommandAccessError(f"Command {name!r} is read-only")
        return self._parse_response(name, self.command(name, *args))

    def _write_arguments(self, info: CommandInfo, args: tuple[object, ...]) -> tuple[object, ...]:
        if info.accepts_pair:
            if len(args) == 1 and isinstance(args[0], (tuple, list)):
                args = tuple(args[0])
            elif len(args) == 1 and "optional_pair" in info.flags:
                return (self._format_value(info, args[0]),)
            if len(args) != 2:
                raise CommandValidationError(f"{info.command} expects two values: {info.description}")
            if "register_value" in info.flags:
                word = _bounded_integer(args[1], "Register word", 0, 0xFFFFFFFF)
                return _selector(info, args[0]), f"{word:08X}"
            if "channel_value" in info.flags:
                return _selector(info, args[0]), self._format_value(info, args[1])
            return tuple(self._format_value(info, value) for value in args)
        if info.format in {"f", "u", "x"} or info.is_bool:
            if len(args) != 1:
                raise TypeError(f"{info.command} expects exactly one value")
            return (self._format_value(info, args[0]),)
        return args

    def _write_command(self, name: str, *args: object) -> Any:
        info = self._command_info(name)
        if info is None:
            raise UnknownCommandError(f"Command {name!r} is not defined for {self._product}")
        if not info.writable:
            raise CommandAccessError(f"Command {name!r} is read-only")
        wire = self._write_arguments(info, args)
        response = self.command(name, *wire)
        result = self._parse_response(name, response, selected=True)
        if "register_value" in info.flags and result != int(str(wire[1]), 16):
            raise TransportError("Sequencer register readback did not match the requested word")
        return result

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def invoke(operation: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
            if kwargs:
                if name == "ain" and set(kwargs) == {"navg"} and not args:
                    args = (kwargs["navg"],)
                else:
                    raise TypeError(f"{name} does not accept keyword arguments: {', '.join(kwargs)}")
            return operation(*args)

        if name.startswith("set_"):
            command = name[4:]
            if command in {"igain", "pgain"} and self._product == "CTL300E" and self._firmware != 0:
                raise UnsupportedFeatureError(f"CTL300E command {command!r} is only available on V0 firmware")
            if command == "kprop" and self._product == "CTL300E" and self._firmware == 0:
                raise UnsupportedFeatureError("CTL300E command 'kprop' is not available on V0 firmware")
            if self._command_info(command) is not None or command in {"igain", "pgain"}:
                return lambda *args, **kwargs: invoke(self._write_command, command, *args, **kwargs)
        if name == "kprop" and self._product == "CTL300E" and self._firmware == 0:
            raise UnsupportedFeatureError("CTL300E command 'kprop' is not available on V0 firmware")
        info = self._command_info(name)
        if info is not None and (info.readable or info.writable):
            if not info.readable and info.writable:
                return lambda *args, **kwargs: invoke(self._write_command, name, *args, **kwargs)
            return lambda *args, **kwargs: invoke(self._read_command, name, *args, **kwargs)
        raise AttributeError(name)


class BasicController:
    """Metadata-free access to commands common across firmware generations."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._info: FirmwareInfo | None = None

    def command(self, line: str) -> str:
        """Send a raw command without assuming a product API or V1 syntax."""
        if not line.strip():
            raise ValueError("Firmware command must not be empty")
        try:
            return self._transport.query(line)
        except Exception as exc:
            if isinstance(exc, TransportError):
                raise
            raise TransportError(f"Firmware command failed: {line.split()[0]!r}") from exc

    def identify(self) -> FirmwareInfo:
        """Read and parse the common identification commands."""
        try:
            idn = self.command("IDN?")
            fields = [field.strip() for field in idn.split(",")]
            if len(fields) >= 4 and all(fields[index] for index in (1, 2, 3)):
                self._info = FirmwareInfo(fields[0] or None, fields[1], fields[2], fields[3])
                return self._info

            version = self.command("version").strip()
            model = self.command("model").strip()
            serial = self.command("serial").strip()
        except Exception as exc:
            raise FirmwareIdentificationError("Unable to read common firmware identification commands") from exc
        if not version or not model or not serial:
            raise FirmwareIdentificationError(
                f"Incomplete firmware identification: version={version!r}, model={model!r}, serial={serial!r}"
            )
        self._info = FirmwareInfo(None, model, serial, version)
        return self._info

    @property
    def info(self) -> FirmwareInfo:
        if self._info is None:
            return self.identify()
        return self._info

    @property
    def capabilities(self) -> FirmwareCapabilities:
        return capabilities_for(self.info)

    def require(self, feature: str) -> None:
        """Raise a clear error when a version-specific feature is unavailable."""
        capabilities = self.capabilities
        if feature == "delta_status" and not capabilities.delta_status:
            raise UnsupportedFeatureError(
                f"Feature 'delta_status' is not supported by firmware {self.info.version!r}; "
                "use the common ASCII command interface"
            )
        if feature == "v1_extensions" and not capabilities.v1_extensions:
            raise UnsupportedFeatureError(f"Feature 'v1_extensions' is not supported by firmware {self.info.version!r}")
        if feature not in {"delta_status", "v1_extensions"}:
            raise UnsupportedFeatureError(f"Unknown firmware feature: {feature!r}")

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> "BasicController":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
