"""Serial identification shared by Python connections and CLI discovery."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, replace
from typing import Any

from .errors import DeviceIdentityError
from .serial_adapter import SerialAdapterInfo, detect_serial_adapter
from .transport import _serial_access_problem

PROMPT = b"\r\n>>"
DEFAULT_BAUDRATES = (115200, 460800)


@dataclass(frozen=True)
class Controller:
    port: str
    model: str
    serial_number: str
    firmware: str
    baudrate: int
    serial_adapter: SerialAdapterInfo | None = None


def _read_until_prompt(
    ser: Any, timeout: float, max_bytes: int = 512, *, echoes: tuple[bytes, ...] = (),
) -> bytes:
    """Read one reply, ignoring preceding output until a matching command echo."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite positive number")
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    deadline = time.monotonic() + timeout
    response = bytearray()
    echo_end = 0 if not echoes else None
    while time.monotonic() < deadline and len(response) < max_bytes:
        chunk = ser.read(1)
        if not chunk:
            continue
        response.extend(chunk)
        if echo_end is None:
            for echo in echoes:
                if response.endswith(echo):
                    start = len(response) - len(echo)
                    if start == 0 or response[start - 1] in b"\r\n":
                        echo_end = len(response)
                        break
        if echo_end is not None and response.endswith(PROMPT):
            return bytes(response[echo_end : -len(PROMPT)])
    if len(response) >= max_bytes:
        raise ValueError("response exceeded maximum size")
    if echoes and echo_end is None:
        raise TimeoutError("timed out waiting for the Koheron CLI command echo")
    raise TimeoutError("timed out waiting for the Koheron CLI prompt")


def _query(ser: Any, command: str, timeout: float) -> str:
    query = f"{command}\r\n".encode()
    ser.write(query)
    ser.flush()
    response = _read_until_prompt(ser, timeout, echoes=(query, b">>" + query))
    value = response.decode("ascii").strip()
    if not value or "\r" in value or "\n" in value:
        raise ValueError(f"invalid response to {command}")
    return value


def _parse_idn(response: str) -> tuple[str, str, str]:
    fields = [field.strip() for field in response.split(",")]
    if len(fields) != 4 or fields[0].casefold() != "koheron" or not all(fields):
        raise ValueError("not a Koheron IDN response")
    return fields[1], fields[2], fields[3]


def _probe(port: str, baudrate: int, timeout: float) -> Controller:
    import serial

    serial_options = {
        "port": port,
        "baudrate": baudrate,
        "timeout": min(timeout, 0.1),
    }
    if os.name != "nt":
        serial_options["exclusive"] = True
    with serial.Serial(**serial_options) as ser:
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        time.sleep(0.1)
        try:
            model, serial_number, firmware = _parse_idn(_query(ser, "IDN?", timeout))
        except (TimeoutError, UnicodeError, ValueError):
            model = _query(ser, "model", timeout)
            serial_number = _query(ser, "serial", timeout)
            firmware = _query(ser, "version", timeout)
        return Controller(port, model, serial_number, firmware, baudrate)


def _scan(
    ports: tuple[str, ...], baudrates: tuple[int, ...], timeout: float, *, include_adapter: bool = False,
) -> tuple[list[Controller], tuple[str, OSError] | None]:
    """Keep the first access failure so callers can distinguish it from a silent port."""
    import serial
    from serial.tools import list_ports

    selected = tuple(dict.fromkeys(ports)) or tuple(
        dict.fromkeys(sorted(port.device for port in list_ports.comports() if port.device))
    )
    selected_baudrates = tuple(dict.fromkeys(baudrates))
    controllers: list[Controller] = []
    first_access_error: tuple[str, OSError] | None = None
    for port in selected:
        access_error: OSError | None = None
        for baudrate in selected_baudrates:
            try:
                board = _probe(port, baudrate, timeout)
                if include_adapter:
                    try:
                        board = replace(board, serial_adapter=detect_serial_adapter(port))
                    except ValueError:
                        pass
                controllers.append(board)
                break
            except (TimeoutError, UnicodeError, ValueError):
                continue
            except (OSError, serial.SerialException) as exc:
                access_error = exc
                continue
        else:
            if access_error is not None and first_access_error is None:
                first_access_error = (port, access_error)
    return controllers, first_access_error


def _find_controller(serial: str, ports: tuple[str, ...], timeout: float) -> Controller:
    boards, failure = _scan(ports, DEFAULT_BAUDRATES, timeout)
    matches = [board for board in boards if board.serial_number == serial]
    if len(matches) > 1:
        paths = ", ".join(board.port for board in matches)
        raise DeviceIdentityError(f"Multiple ports report SN{serial}: {paths}. Restrict the search with ports=[...].")
    if matches:
        return matches[0]
    message = f"No board reported SN{serial}."
    if failure:
        port, error = failure
        _, advice = _serial_access_problem(port, error)
        raise DeviceIdentityError(f"{message} {advice}") from error
    raise DeviceIdentityError(f"{message} Check the connection and serial number or use koheron scan.")
