"""Direct serial and Koheron Control transports."""
from __future__ import annotations

import base64
import binascii
import errno
import struct
import sys
import time
from collections.abc import Callable
from typing import Any, Protocol

from .errors import KoheronControllerError, TransportError, TransportTimeoutError
from .ipc import ControlClient, WebSocketIpcClient, _split_host


class Transport(Protocol):
    supports_memory_pages: bool
    def query(self, line: str) -> str: ...
    def query_binary(self, line: str) -> bytes: ...
    def query_binary_sized(self, line: str, max_payload_size: int) -> bytes: ...
    def query_binary_delta(self, line: str, max_payload_size: int) -> bytes: ...
    def write_memory_page(self, page: int, payload: bytes) -> None: ...
    def read_memory_page(self, page: int) -> bytes: ...
    def close(self) -> None: ...


def _serial_access_problem(port: str, error: OSError) -> tuple[str, str]:
    """Return a short port status and recovery advice for an open failure."""
    # pySerial on Windows embeds repr(WinError()) in a message without errno.
    detail = str(error)
    if error.errno in {errno.EBUSY, errno.EAGAIN} or getattr(error, "winerror", None) == 32:
        return "Busy", f"{port} is busy. Close the other serial session and retry."
    if (isinstance(error, PermissionError) or error.errno in {errno.EACCES, errno.EPERM}
            or ": PermissionError(" in detail):
        if sys.platform == "win32" or ": PermissionError(" in detail:
            return "Denied", f"Access denied to {port}. Close any other serial session or check permissions."
        hint = "Check your serial port permissions."
        if sys.platform.startswith("linux"):
            hint = "Check membership in the port's group (often dialout)."
        return "Denied", f"Permission denied for {port}. {hint}"
    if (isinstance(error, FileNotFoundError) or error.errno in {errno.ENOENT, errno.ENODEV, errno.ENXIO}
            or ": FileNotFoundError(" in detail):
        return "Missing", f"{port} is unavailable. Reconnect the board and check the port name."
    return "Unavailable", f"Cannot access serial port {port}: {error}"


class PySerialTransport:
    supports_memory_pages = True

    def __init__(
        self,
        port: str,
        *,
        baudrate: int = 115200,
        timeout: float = 1.0,
        serial_instance: object | None = None,
    ) -> None:
        if serial_instance is None:
            try:
                import serial
            except ImportError as exc:
                raise TransportError("pyserial is required for serial communication") from exc
            try:
                self._serial = serial.Serial(port=port, baudrate=baudrate, timeout=timeout)
            except serial.SerialException as exc:
                status, message = _serial_access_problem(port, exc)
                if status == "Unavailable":
                    raise
                if exc.errno is None:
                    raise serial.SerialException(message) from exc
                raise serial.SerialException(exc.errno, message) from exc
        else:
            self._serial = serial_instance
        self._desynchronized = False
        try:
            reset = getattr(self._serial, "reset_input_buffer", None)
            if callable(reset):
                reset()
        except Exception as exc:
            raise TransportError("Unable to initialize serial transport") from exc

    def send_no_reply(self, line: str) -> None:
        """Send a command that may reset the device before replying.

        The next query discards any partial echo or boot output. The write is
        never retried because its effect may already have taken place.
        """
        if not line.strip():
            raise ValueError("Serial command must not be empty")
        try:
            self._recover_if_needed()
            self._desynchronized = True
            self._write_line(line)
        except Exception as exc:
            if isinstance(exc, TransportError):
                raise
            raise TransportError("Serial write failed") from exc

    def query(self, line: str) -> str:
        try:
            self._recover_if_needed()
            self._write_line(line)
            return self._read_reply(line)
        except TransportTimeoutError:
            self._desynchronized = True
            raise
        except Exception as exc:
            if isinstance(exc, TransportError):
                raise
            raise TransportError("Serial communication failed") from exc

    def query_binary(self, line: str) -> bytes:
        try:
            self._recover_if_needed()
            self._write_line(line)
            return self._read_reply_binary(line)
        except TransportTimeoutError:
            self._desynchronized = True
            raise
        except Exception as exc:
            if isinstance(exc, TransportError):
                raise
            raise TransportError("Serial communication failed") from exc

    def query_binary_sized(self, line: str, max_payload_size: int) -> bytes:
        try:
            self._recover_if_needed()
            self._write_line(line)
            echo = self._read_exact(len(line.encode("ascii")) + 2)
            if echo != f"{line}\r\n".encode("ascii"):
                raise TransportError("Controller reply did not contain the exact command echo")
            size_bytes = self._read_exact(2)
            payload_size = struct.unpack("<H", size_bytes)[0]
            if payload_size < 10 or payload_size > max_payload_size:
                raise TransportError(f"Invalid sized binary payload length: {payload_size}")
            payload = self._read_exact(payload_size)
            if self._read_exact(4) != b"\r\n>>":
                raise TransportError("Controller reply did not end with prompt")
            return payload
        except Exception as exc:
            self._desynchronized = True
            if isinstance(exc, KoheronControllerError):
                raise
            raise TransportError("Serial communication failed") from exc

    def query_binary_delta(self, line: str, max_payload_size: int) -> bytes:
        """Read a V1 delta frame: one-byte length, payload, no echo or prompt."""
        try:
            self._recover_if_needed()
            self._write_line(line)
            payload_size = self._read_exact(1)[0]
            if payload_size < 10 or payload_size > max_payload_size:
                raise TransportError(f"Invalid delta payload length: {payload_size}")
            return self._read_exact(payload_size)
        except Exception as exc:
            self._desynchronized = True
            if isinstance(exc, KoheronControllerError):
                raise
            raise TransportError("Serial communication failed") from exc

    def write_memory_page(self, page: int, payload: bytes) -> None:
        """Write one raw 32-byte user-memory page and validate its response."""
        if not 0 <= page <= 0x3F:
            raise ValueError("Memory page must be between 0 and 0x3f")
        if len(payload) != 32:
            raise ValueError("Memory page payload must contain exactly 32 bytes")
        try:
            self._recover_if_needed()
            reset = getattr(self._serial, "reset_input_buffer", None)
            if callable(reset):
                reset()
            crc = binascii.crc_hqx(bytes((page,)) + payload, 0xFFFF)
            self._serial.write(f"memw {page:X} ".encode("ascii") + payload + crc.to_bytes(2, "little"))
            flush = getattr(self._serial, "flush", None)
            if callable(flush):
                flush()
            length = self._read_exact(1)[0]
            response = self._read_exact(length)
            stored_crc = binascii.crc_hqx(payload, 0xFFFF).to_bytes(2, "little")
            if length != 4 or response[:2] != bytes((0, page)) or response[2:] != stored_crc:
                raise TransportError(f"Memory write failed on page 0x{page:02x}: {response.hex()}")
        except Exception as exc:
            self._desynchronized = True
            if isinstance(exc, KoheronControllerError):
                raise
            raise TransportError("Serial memory write failed") from exc

    def read_memory_page(self, page: int) -> bytes:
        """Read and CRC-check one raw 32-byte user-memory page."""
        if not 0 <= page <= 0x3F:
            raise ValueError("Memory page must be between 0 and 0x3f")
        try:
            self._recover_if_needed()
            reset = getattr(self._serial, "reset_input_buffer", None)
            if callable(reset):
                reset()
            self._serial.write(f"memr {page:X}\r".encode("ascii"))
            flush = getattr(self._serial, "flush", None)
            if callable(flush):
                flush()
            length = self._read_exact(1)[0]
            response = self._read_exact(length)
            if (
                length != 36
                or response[:2] != bytes((0, page))
                or binascii.crc_hqx(response[:-2], 0xFFFF) != int.from_bytes(response[-2:], "little")
            ):
                raise TransportError(f"Invalid memory read response for page 0x{page:02x}")
            return response[2:34]
        except Exception as exc:
            self._desynchronized = True
            if isinstance(exc, KoheronControllerError):
                raise
            raise TransportError("Serial memory read failed") from exc

    def _write_line(self, line: str) -> None:
        self._serial.write(f"{line}\r\n".encode("ascii"))
        flush = getattr(self._serial, "flush", None)
        if callable(flush):
            flush()

    def _recover_if_needed(self) -> None:
        if not self._desynchronized:
            return
        try:
            # Bound both fast continuous streams and slow partial reads.
            deadline = time.monotonic() + 2
            for _ in range(256):
                raw = self._serial.read(256)
                if raw in {b"", ""}:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Serial input did not become idle")
            else:
                raise TimeoutError("Serial recovery read limit reached")
            reset = getattr(self._serial, "reset_input_buffer", None)
            if callable(reset):
                reset()
            self._desynchronized = False
        except Exception as exc:
            raise TransportError("Unable to recover desynchronized serial input") from exc

    def _read_exact(self, size: int) -> bytes:
        out = bytearray()
        while len(out) < size:
            raw = self._serial.read(size - len(out))
            if raw in {b"", ""}:
                raise TransportTimeoutError("Timed out waiting for controller reply")
            if isinstance(raw, str):
                raw = raw.encode("ascii", errors="replace")
            out.extend(raw)
        return bytes(out)

    def _read_reply(self, sent_line: str) -> str:
        text = self._read_reply_binary(sent_line).decode("utf-8", errors="replace")
        lines: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or self._is_echo(stripped, sent_line) or self._is_prompt(stripped):
                continue
            lines.append(stripped)
        return "\n".join(lines)

    def _read_reply_binary(self, sent_line: str) -> bytes:
        command = sent_line.encode("ascii")
        return self.read_reply_after_echo((command + b"\r\n", b">>" + command + b"\r\n"))

    def read_reply_after_echo(self, echoes: tuple[bytes, ...]) -> bytes:
        """Read a CLI reply after an exact echo, ignoring preceding boot noise.

        Extension transports can use this framing primitive after writing a
        custom request. Echoes must include their line terminator. This method
        consumes one reply and never retransmits a request.
        """
        if not echoes or any(not echo.endswith(b"\r\n") for echo in echoes):
            raise ValueError("Expected at least one CRLF-terminated echo")
        prompt = b"\r\n>>"
        buffer = bytearray()
        echo_end = None
        try:
            for _ in range(4096):
                raw = self._serial.read(1)
                if raw in {b"", ""}:
                    raise TransportTimeoutError("Timed out waiting for controller reply")
                if isinstance(raw, str):
                    raw = raw.encode("ascii", errors="replace")
                buffer.extend(raw)
                if echo_end is None:
                    for echo in echoes:
                        if buffer.endswith(echo):
                            start = len(buffer) - len(echo)
                            # CTL200 power cycles can leave NUL-terminated UART
                            # noise immediately before the otherwise exact echo.
                            if start == 0 or buffer[start - 1] in b"\r\n\x00":
                                echo_end = len(buffer)
                                break
                if echo_end is not None and buffer.endswith(prompt):
                    return bytes(buffer[echo_end:-len(prompt)])
            raise TransportTimeoutError("Timed out waiting for controller prompt")
        except Exception:
            self._desynchronized = True
            raise

    @staticmethod
    def _is_echo(line: str, sent_line: str) -> bool:
        return line == sent_line.strip()

    @staticmethod
    def _is_prompt(line: str) -> bool:
        return line in {">>", ">"} or line.endswith(">>")

    def close(self) -> None:
        try:
            self._serial.close()
        except Exception as exc:
            raise TransportError("Unable to close serial transport") from exc


class ControlServerTransport:
    """Synchronous transport through the Koheron Control WebSocket server."""

    supports_memory_pages = False

    def __init__(
        self,
        serial_number: str,
        *,
        host: str = "localhost",
        port: int = 3000,
        timeout: float = 10.0,
        ipc: WebSocketIpcClient | None = None,
        strict_discovery: bool = False,
    ) -> None:
        self._host, self._http_port = _split_host(host, port)
        self._timeout = timeout
        self._serial_number = self._normalize_serial_number(serial_number)
        self._status_client: ControlClient | None = None
        try:
            self._ipc = ipc or WebSocketIpcClient(
                self._host, self._http_port, timeout, strict_discovery=strict_discovery
            )
            self._ipc.invoke("ws:client-id", {"windowKind": "deviceManager"})
            self._wait_for_device()
            self._ipc.invoke("ws:client-id", {"boardSerialNumber": self._serial_number})
        except Exception as exc:
            if hasattr(self, "_ipc"):
                self._ipc.close()
            raise TransportError("Unable to connect to the Koheron Control server") from exc

    @staticmethod
    def _normalize_serial_number(serial_number: object) -> str:
        value = str(serial_number).strip()
        if value[:2].upper() == "SN" and value[2:]:
            return value[2:]
        if not value:
            raise ValueError("Control-server serial number must not be empty")
        return value

    def _wait_for_device(self) -> None:
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            result = self._request("devices:list-all", None)
            devices = (result or {}).get("activeDevices", []) + (result or {}).get("inactiveDevices", [])
            if any(str(device.get("serial")) == self._serial_number for device in devices):
                return
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        raise TransportError(f"Device SN{self._serial_number} was not found by the Control server")

    def query(self, line: str) -> str:
        result = self._request(
            "serial-port:read-command",
            {"boardSerialNumber": self._serial_number, "command": line},
        )
        if isinstance(result, list):
            return "\n".join(str(item) for item in result)
        if isinstance(result, dict):
            detail = result.get("error") or result.get("message") or result.get("reason")
            suffix = f": {detail}" if detail else "; the device serial port may be closed"
            raise TransportError(f"Control server returned no command response{suffix}")
        return "" if result is None else str(result)

    def send_event(self, command: str, data: object) -> None:
        """Send a fire-and-forget Control IPC event."""
        try:
            self._ipc.send(command, data)
        except Exception as exc:
            raise TransportError(f"Control-server event failed: {command}") from exc

    def subscribe_status(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Share Control's acquisition on this device-bound connection."""
        if self._status_client is None:
            self._status_client = ControlClient(ipc=self._ipc, board_serial_number=self._serial_number)
        return self._status_client.subscribe_status(callback)

    def query_binary(self, line: str) -> bytes:
        raise TransportError("Un-sized binary queries are not supported through Control-server IPC")

    def query_binary_delta(self, line: str, max_payload_size: int) -> bytes:
        frame = self._request_binary_frame(line, max_payload_size)
        echo = f"{line}\r\n".encode("ascii")
        if frame.startswith(echo):
            frame = frame[len(echo):]
        if not frame:
            raise TransportError("Control-server delta response was empty")
        payload_size = frame[0]
        if payload_size < 10 or payload_size > max_payload_size:
            raise TransportError(f"Invalid delta payload length: {payload_size}")
        if len(frame) != payload_size + 1:
            raise TransportError(
                f"Expected {payload_size + 1} delta reply bytes, got {len(frame)}"
            )
        return frame[1:]

    def query_binary_sized(self, line: str, max_payload_size: int) -> bytes:
        frame = self._request_binary_frame(line, max_payload_size)
        echo = f"{line}\r\n".encode("ascii")
        if not frame.startswith(echo):
            raise TransportError("Control-server binary response did not contain the exact command echo")
        body = frame[len(echo):]
        if len(body) < 2:
            raise TransportError("Control-server binary response is shorter than the size field")
        size_length = 1 if line.startswith("%") else 2
        payload_size = int.from_bytes(body[:size_length], "little")
        if payload_size < 10 or payload_size > max_payload_size:
            raise TransportError(f"Invalid sized binary payload length: {payload_size}")
        if len(body) != payload_size + size_length:
            raise TransportError(f"Expected {payload_size + size_length} sized binary reply bytes, got {len(body)}")
        return body[size_length:]

    def _request_binary_frame(self, line: str, max_payload_size: int) -> bytes:
        result = self._request(
            "serial-port:read-binary-command",
            {
                "boardSerialNumber": self._serial_number,
                "command": line,
                "options": {
                    "framing": {
                        "kind": "u8-size-prefixed-raw" if line.startswith("%") else "u16le-size-prefixed",
                        "minimumPayloadLength": 10,
                        "maximumPayloadLength": max_payload_size,
                    }
                },
            },
        )
        if not isinstance(result, dict):
            raise TransportError("Control-server returned an invalid binary response")
        if result.get("reason") != "full":
            raise TransportError(f"Control-server binary query failed: {result.get('reason', 'unknown')}")
        encoded = result.get("frame")
        if not isinstance(encoded, str):
            raise TransportError("Control-server binary response did not contain a frame")
        try:
            return base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise TransportError("Control-server returned invalid base64 binary data") from exc

    def write_memory_page(self, page: int, payload: bytes) -> None:
        raise TransportError("Raw user-memory writes are not supported through Control-server IPC")

    def read_memory_page(self, page: int) -> bytes:
        raise TransportError("Raw user-memory reads are not supported through Control-server IPC")

    def _request(self, command: str, data: object) -> Any:
        try:
            return self._ipc.invoke(command, data)
        except Exception as exc:
            raise TransportError(f"Control-server request failed: {command}") from exc

    def close(self) -> None:
        try:
            try:
                status_client = getattr(self, "_status_client", None)
                if status_client is not None:
                    status_client.close()
            finally:
                self._ipc.close()
        except Exception as exc:
            raise TransportError("Unable to close Control-server transport") from exc
