"""Bounded firmware file transfer and upload through a Control server's IPC API."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .errors import IpcRejectedError

if TYPE_CHECKING:
    from .ipc import WebSocketIpcClient


class ControlFirmwareUpload:
    """One prepared upload; the server owns flash programming and verification.

    Preparation validates/stages the file and releases application acquisition.
    For a manual adapter, enter the bootloader after preparation and before
    upload(). Cleanup discards the file once the upload is inactive. A start request is
    never automatically replayed after a timeout or lost connection.
    """

    def __init__(
        self, ipc: WebSocketIpcClient, path: str | Path, serial_number: str, *, allow_unsigned: bool = False
    ) -> None:
        source = Path(path)
        with source.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if not 0 < len(raw) <= 1024 * 1024 or not source.name.endswith(".hex"):
            raise ValueError("Expected an Intel HEX file of at most 1 MiB")
        text = raw.decode("ascii")
        if "\0" in text or not serial_number or type(allow_unsigned) is not bool:
            raise ValueError("Invalid firmware file, controller serial or signature policy")
        self.ipc = ipc
        self.file_id = ""
        self.device: dict[str, Any] = {}
        self.session: dict[str, Any] | None = None
        self._started = False
        self._start_unknown = False
        self._session_cancellation = False
        self._closed = False
        try:
            result = self._invoke("firmware:begin-file", {"fileName": source.name, "size": len(raw)})
            if not isinstance(result.get("fileId"), str) or not result["fileId"]:
                raise RuntimeError("Control returned no staged firmware identity")
            self.file_id = result["fileId"]
            for offset in range(0, len(text), 12288):
                result = self._invoke(
                    "firmware:append-file",
                    {"fileId": self.file_id, "offset": offset, "content": text[offset : offset + 12288]},
                )
                if result.get("ok") is not True:
                    raise RuntimeError("Control did not accept the firmware chunk")
            validated = self._invoke("firmware:finish-file", {"fileId": self.file_id}, allow_unsigned=allow_unsigned)
            matches = [
                device
                for device in validated.get("compatibleDevices", [])
                if str(device.get("serial")) == serial_number
            ]
            if len(matches) != 1:
                raise RuntimeError("Firmware is not compatible with the selected controller")
            self.device = self._invoke(
                "firmware:prepare-upload",
                {"fileId": self.file_id, "serialNumber": serial_number, "allowNotSigned": allow_unsigned},
            )
            if (
                str(self.device.get("serial")) != serial_number
                or not isinstance(self.device.get("com"), str)
                or not self.device["com"]
            ):
                raise RuntimeError("Control prepared a different or invalid controller")
        except BaseException as error:
            try:
                self.close()
            except Exception as cleanup:
                if hasattr(error, "add_note"):
                    error.add_note(f"Control firmware file cleanup was not verified: {cleanup}")
            raise

    def _invoke(self, command: str, payload: object = None, *, allow_unsigned: bool = False) -> dict[str, Any]:
        result = self.ipc.invoke(command, payload)
        if not isinstance(result, dict):
            raise RuntimeError(f"Invalid Control firmware response: {command}")
        error = result.get("error")
        if error and not (allow_unsigned and error == "No Signature"):
            raise IpcRejectedError(f"Control firmware operation failed: {error}")
        return result

    def upload(
        self, *, timeout: float = 300, progress: Callable[[dict[str, Any]], None] | None = None
    ) -> dict[str, Any]:
        """Start once and wait for the server's terminal, verified upload result."""
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Upload timeout must be finite and positive")
        if self._closed or self._started:
            raise RuntimeError("This firmware upload has already started or closed")
        self._started = True
        deadline = time.monotonic() + timeout
        self._start_unknown = True
        try:
            result = self._invoke(
                "firmware:start-upload",
                {
                    "fwPath": self.file_id,
                    "port": self.device["com"],
                    "serialNumber": self.device["serial"],
                    "allowNotSigned": self.device.get("allowNotSigned", False),
                },
            )
        except IpcRejectedError:
            self._start_unknown = False
            raise
        session = result.get("session")
        if (
            not isinstance(session, dict)
            or type(session.get("id")) not in (int, float)
            or not math.isfinite(session["id"])
            or not 0 < session["id"] <= 2**53 - 1
            or int(session["id"]) != session["id"]
        ):
            raise RuntimeError("Control returned no upload session")
        self._start_unknown = False
        self._session_cancellation = result.get("sessionCancellation") is True
        identity = session["id"]
        while True:
            if session.get("id") != identity:
                self.session = None
                raise RuntimeError("Control firmware upload session changed")
            self.session = session
            update = session.get("progress")
            if not isinstance(update, dict) or not isinstance(update.get("errors"), list):
                raise RuntimeError("Invalid Control upload progress")
            if progress:
                progress(dict(update))
            status = session.get("status")
            if status == "completed":
                if update.get("done") is not True or update.get("progress") != 100 or update["errors"]:
                    raise RuntimeError("Control reported an incomplete firmware verification")
                return session
            if status in ("failed", "cancelled"):
                raise RuntimeError(f"Control firmware upload {status}: {update['errors']}")
            if status != "uploading":
                raise RuntimeError("Invalid Control firmware upload status")
            if time.monotonic() >= deadline:
                if not self._session_cancellation:
                    raise TimeoutError("Control firmware upload timed out; inspect the active upload in Control")
                raise TimeoutError("Control firmware upload timed out; cancellation and cleanup are required")
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
            session = self._invoke("firmware:upload-state")

    def cancel(self) -> None:
        """Ask the server to cancel and finish its serial cleanup before returning."""
        if self._start_unknown:
            raise RuntimeError("Control upload start outcome is unknown; inspect the server before further operations")
        if self.session is None or self.session.get("status") != "uploading":
            return
        identity = self.session["id"]
        accepted = False
        if self._session_cancellation:
            try:
                result = self._invoke("firmware:cancel-upload-session", {"sessionId": identity, "fileId": self.file_id})
                accepted = result.get("ok") is True
            except IpcRejectedError:
                # The upload may have finished between the last poll and cancellation.
                pass
        # Native Control acknowledges the request before serial cleanup finishes.
        deadline = time.monotonic() + 10
        while True:
            state = self._invoke("firmware:upload-state")
            if state.get("id") != identity:
                self.session = None
                raise RuntimeError("Control firmware upload session changed")
            if state.get("status") in ("cancelled", "completed", "failed"):
                self.session = state
                return
            if not self._session_cancellation:
                raise RuntimeError("Control lacks session-specific cancellation; inspect the upload in Control")
            if not accepted or state.get("status") != "uploading" or time.monotonic() >= deadline:
                raise RuntimeError("Control firmware cancellation has not completed")
            time.sleep(0.1)

    def close(self) -> None:
        if not self._closed:
            self.cancel()
            if self.file_id:
                result = self._invoke("firmware:discard-file", {"fileId": self.file_id})
                if result.get("ok") is not True:
                    raise RuntimeError("Control did not discard the staged firmware file")
            self._closed = True

    def __enter__(self) -> ControlFirmwareUpload:
        return self

    def __exit__(self, exc_type: object, error: BaseException | None, traceback: object) -> None:
        try:
            self.close()
        except Exception as cleanup:
            if error is None:
                raise
            if hasattr(error, "add_note"):
                error.add_note(f"Control firmware cleanup was not verified: {cleanup}")
