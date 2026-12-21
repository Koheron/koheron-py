"""WebSocket IPC client for Koheron Control."""
from __future__ import annotations

import itertools
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .control_firmware import ControlFirmwareUpload
from .errors import IpcRejectedError
from .status_config import StatusConfigDecoder

_logger = logging.getLogger(__name__)


def _split_host(host: str, default_port: int) -> tuple[str, int]:
    value = host.strip()
    if not value:
        raise ValueError("Control IPC host must not be empty")
    if value.startswith("[") and "]" in value:
        end = value.index("]")
        suffix = value[end + 1:]
        return value[1:end], int(suffix[1:]) if suffix.startswith(":") else default_port
    if value.count(":") == 1:
        name, suffix = value.rsplit(":", 1)
        if suffix.isdigit():
            return name, int(suffix)
    return value, default_port


@dataclass
class _PendingRequest:
    event: threading.Event
    result: Any = None
    error: BaseException | None = None


class WebSocketIpcClient:
    """Synchronous request API with asynchronous event subscriptions."""

    def __init__(self, host: str = "localhost", http_port: int = 3000, timeout: float = 10.0,
                 *, strict_discovery: bool = False) -> None:
        import requests
        import websocket

        self._websocket = websocket
        self._receive_timeout = getattr(websocket, "WebSocketTimeoutException", TimeoutError)
        self._requests = requests
        hostname, self._http_port = _split_host(host, http_port)
        self._url_host = f"[{hostname}]" if ":" in hostname else hostname
        self._timeout = timeout
        self._strict_discovery = strict_discovery
        self._next_id = itertools.count(1)
        self._lock = threading.Lock()
        self._connection_lock = threading.RLock()
        self._pending: dict[int, _PendingRequest] = {}
        self._callbacks: dict[str, list[Callable[[Any], None]]] = {}
        self._binding: object = None
        self._acquisition: object = None
        self._closed = threading.Event()
        self._status_decoder = StatusConfigDecoder()
        self._socket = self._connect()
        try:
            self._reader = threading.Thread(target=self._read_loop, name="koheron-control-ipc", daemon=True)
            self._reader.start()
        except BaseException:
            self._closed.set()
            try:
                self._socket.close()
            except Exception:
                pass
            raise

    def _find_ws_port(self) -> int:
        try:
            response = self._requests.get(f"http://{self._url_host}:{self._http_port}/wsport", timeout=self._timeout)
            response.raise_for_status()
            port = int(response.json()["wsPort"])
            if not 1 <= port <= 65535:
                raise ValueError("Invalid Control WebSocket port")
            return port
        except Exception as error:
            if self._strict_discovery:
                raise ConnectionError("Could not discover the selected Control server's IPC port") from error
            return 8080

    def _connect(self) -> Any:
        # A restarted Control server can advertise a different WebSocket port.
        port = self._find_ws_port()
        return self._websocket.create_connection(f"ws://{self._url_host}:{port}", timeout=self._timeout)

    def invoke(self, command: str, data: object = None) -> Any:
        if threading.current_thread() is self._reader:
            raise RuntimeError("Cannot invoke synchronous RPC on the receive thread; queue it for another thread")
        request_id = next(self._next_id)
        request = _PendingRequest(threading.Event())
        with self._connection_lock:
            if self._closed.is_set():
                raise ConnectionError("Control IPC client closed")
            with self._lock:
                self._pending[request_id] = request
            try:
                socket = self._socket
                socket.send(json.dumps({
                    "cmdName": command, "cmdType": "handle", "data": data, "requestId": request_id,
                }))
            except BaseException:
                with self._lock:
                    self._pending.pop(request_id, None)
                raise
        try:
            if not request.event.wait(self._timeout):
                raise TimeoutError(f"Control IPC request timed out: {command}")
        finally:
            with self._lock:
                self._pending.pop(request_id, None)
        if request.error is not None:
            raise ConnectionError(f"Control IPC connection lost during: {command}") from request.error
        result = request.result
        if isinstance(result, dict) and result.get("ok") is False:
            raise IpcRejectedError(f"Control IPC rejected {command}: {result}")
        if command == "ws:client-id":
            with self._connection_lock:
                if socket is not self._socket:
                    raise ConnectionError("Connection changed while binding the Control client")
                self._binding = data
        if isinstance(result, dict) and "value" in result and not result.get("error"):
            return result["value"]
        return result

    def send(self, command: str, data: object = None) -> None:
        with self._connection_lock:
            if self._closed.is_set():
                raise ConnectionError("Control IPC client closed")
            if command == "serial-port:stop-stscfg-acquisition":
                self._acquisition = None
            self._socket.send(json.dumps({"cmdName": command, "cmdType": "on", "data": data}))
            if command == "serial-port:start-stscfg-acquisition":
                self._acquisition = data

    def subscribe(self, command: str, callback: Callable[[Any], None]) -> Callable[[], None]:
        with self._lock:
            self._callbacks.setdefault(command, []).append(callback)

        def unsubscribe() -> None:
            with self._lock:
                callbacks = self._callbacks.get(command, [])
                if callback in callbacks:
                    callbacks.remove(callback)

        return unsubscribe

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            socket = self._socket
            try:
                message: dict[str, Any]
                raw = socket.recv()
                with self._connection_lock:
                    if socket is not self._socket:
                        continue
                    if isinstance(raw, bytes):
                        message = {
                            "cmdName": "serial-port:stscfg-data", "cmdType": "send",
                            "data": self._status_decoder.decode(raw),
                        }
                    else:
                        message = json.loads(raw)
                        if isinstance(message, dict) and message.get("cmdName") == "status-config:schema":
                            self._status_decoder.set_schema(message.get("data"))
                            continue
                        if isinstance(message, dict) and message.get("cmdName") == "serial-port:stscfg-data":
                            raise ValueError("JSON status events are no longer supported")
                if not isinstance(message, dict):
                    raise ValueError("Control IPC message must be an object")
                if message.get("cmdType") == "send" and not isinstance(message.get("cmdName"), str):
                    raise ValueError("Control IPC event must contain a command name")
                request_id = message.get("requestId")
                if request_id is not None and (
                    isinstance(request_id, bool) or not isinstance(request_id, (int, float, str))
                ):
                    raise ValueError("Control IPC request id must be a scalar")
            except self._receive_timeout:
                continue
            except Exception:
                reconnect_failed = False
                with self._connection_lock:
                    if self._closed.is_set() or socket is not self._socket:
                        continue
                    self._fail_pending("Control IPC connection lost")
                    try:
                        self.reconnect()
                    except Exception:
                        reconnect_failed = True
                if reconnect_failed:
                    self._closed.wait(min(1.0, self._timeout))
                continue
            if message.get("cmdType") == "send":
                command = message["cmdName"]
                with self._lock:
                    callbacks = tuple(self._callbacks.get(command, ()))
                for callback in callbacks:
                    try:
                        callback(message.get("data"))
                    except Exception:
                        _logger.exception("Control IPC callback failed for %s", command)
                continue
            request_id = message.get("requestId")
            if isinstance(request_id, float) and request_id.is_integer():
                request_id = int(request_id)
            if not isinstance(request_id, int):
                continue
            with self._lock:
                pending = self._pending.get(request_id)
                if pending is not None and not pending.event.is_set():
                    pending.result = message.get("data")
                    pending.event.set()

    def reconnect(self) -> None:
        """Replace the WebSocket connection for subsequent requests."""
        with self._connection_lock:
            if self._closed.is_set():
                raise ConnectionError("Control IPC client closed")
            replacement = self._connect()
            if self._closed.is_set():
                replacement.close()
                raise ConnectionError("Control IPC client closed")
            old_socket = self._socket
            self._fail_pending("Control IPC connection replaced")
            decoder = StatusConfigDecoder()
            try:
                self._restore_session(replacement, decoder)
            except BaseException:
                replacement.close()
                raise
            self._status_decoder = decoder
            self._socket = replacement
            try:
                old_socket.close()
            except Exception:
                pass

    def _restore_session(self, socket: Any, decoder: StatusConfigDecoder) -> None:
        """Handshake before publishing the replacement to the receive loop.

        Reading this socket here avoids waiting on invoke() from the reader thread.
        Acquisition starts only after the server acknowledges the board binding.
        """
        if self._binding is None:
            return
        request_id = next(self._next_id)
        socket.send(json.dumps({"cmdName": "ws:client-id", "cmdType": "handle",
                                "data": self._binding, "requestId": request_id}))
        deadline = time.monotonic() + self._timeout
        while not self._closed.is_set() and time.monotonic() < deadline:
            try:
                raw = socket.recv()
            except self._receive_timeout:
                continue
            # A board already acquired by another client may publish before the
            # binding acknowledgement. Preserve that schema and sequence baseline.
            if isinstance(raw, bytes):
                decoder.decode(raw)
                continue
            message = json.loads(raw)
            if isinstance(message, dict) and message.get("cmdName") == "status-config:schema":
                decoder.set_schema(message.get("data"))
                continue
            if not isinstance(message, dict) or message.get("requestId") != request_id:
                continue
            result = message.get("data")
            if isinstance(result, dict) and result.get("ok") is False:
                raise ConnectionError(f"Control refused restored client binding: {result}")
            if self._closed.is_set():
                break
            if self._acquisition is not None:
                socket.send(json.dumps({"cmdName": "serial-port:start-stscfg-acquisition", "cmdType": "on",
                                        "data": self._acquisition}))
            return
        raise ConnectionError("Control client binding was not restored before the deadline")

    def _fail_pending(self, message: str) -> None:
        with self._lock:
            for pending in self._pending.values():
                if not pending.event.is_set():
                    pending.error = ConnectionError(message)
                    pending.event.set()

    def close(self) -> None:
        self._closed.set()
        with self._connection_lock:
            self._fail_pending("Control IPC client closed")
            self._socket.close()
        if self._reader.is_alive() and threading.current_thread() is not self._reader:
            self._reader.join(timeout=self._timeout)


class ControlClient:
    """Control-specific operations built on the generic IPC client."""

    def __init__(
        self,
        ipc: WebSocketIpcClient | None = None,
        *,
        host: str = "localhost",
        http_port: int = 3000,
        timeout: float = 10.0,
        board_serial_number: str | None = None,
        strict_discovery: bool = False,
    ) -> None:
        self._status_unsubscribe: Callable[[], None] | None = None
        self._status_lock = threading.RLock()
        self._serial_number = board_serial_number
        self._owns_ipc = ipc is None
        self.ipc = ipc or WebSocketIpcClient(host, http_port, timeout, strict_discovery=strict_discovery)
        client_info = (
            {"boardSerialNumber": board_serial_number}
            if board_serial_number
            else {"windowKind": "deviceManager"}
        )
        try:
            self.ipc.invoke("ws:client-id", client_info)
        except BaseException:
            if self._owns_ipc:
                try:
                    self.ipc.close()
                except Exception:
                    pass
            raise

    def list_devices(self) -> dict[str, Any]:
        result = self.ipc.invoke("devices:list-all")
        return result if isinstance(result, dict) else {}

    def scan_devices(self) -> Any:
        return self.ipc.invoke("devices:scan-devices")

    def is_scanning(self) -> bool | None:
        try:
            result = self.ipc.invoke("devices:is-scanning")
        except Exception:
            return None
        return bool(result.get("isScanningDevices")) if isinstance(result, dict) else None

    def prepare_firmware(self, path: str | Path, serial_number: str,
                         *, allow_unsigned: bool = False) -> ControlFirmwareUpload:
        """Stage and validate a firmware image for upload by this Control server."""
        return ControlFirmwareUpload(self.ipc, path, serial_number, allow_unsigned=allow_unsigned)

    def subscribe_status(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Subscribe to server-acquired KCS1 snapshots without issuing UART % requests.

        The client must be bound to a serial number. Dispose the returned subscription
        before starting another acquisition subscription on this connection.
        """
        with self._status_lock:
            return self._subscribe_status(callback)

    def _subscribe_status(self, callback: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        if self._serial_number is None:
            raise ValueError("Bind ControlClient to a board serial number before subscribing")
        if self._status_unsubscribe is not None:
            raise RuntimeError("A status subscription is already active on this client")
        stopped = False

        def receive(sample: Any) -> None:
            if not stopped:
                callback(sample)

        unsubscribe = self.ipc.subscribe("serial-port:stscfg-data", receive)
        target = {"boardSerialNumber": self._serial_number}

        def stop() -> None:
            nonlocal stopped
            with self._status_lock:
                if not stopped:
                    stopped = True
                    unsubscribe()
                    self._status_unsubscribe = None
                    self.ipc.send("serial-port:stop-stscfg-acquisition", target)

        self._status_unsubscribe = stop
        try:
            self.ipc.send("serial-port:start-stscfg-acquisition", target)
        except BaseException:
            stopped = True
            unsubscribe()
            self._status_unsubscribe = None
            raise
        return stop

    def close(self) -> None:
        try:
            if self._status_unsubscribe is not None:
                self._status_unsubscribe()
        finally:
            if self._owns_ipc:
                self.ipc.close()

    def __enter__(self) -> "ControlClient":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
