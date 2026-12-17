"""Bounded latest-sample handoff from Control IPC to the Live worker."""
from __future__ import annotations

import threading
from typing import Any

from .controller import ControlServerTransport
from .controller.api import CommandInfo


class RemoteStatus:
    def __init__(self, transport: ControlServerTransport, metadata: dict[str, CommandInfo]) -> None:
        self._condition = threading.Condition()
        self._sample: dict[str, Any] | None = None
        self._version = 0
        self._consumed = 0
        self._closed = False
        self._metadata = metadata
        self._stop = transport.subscribe_status(self._receive)

    def _receive(self, sample: dict[str, Any]) -> None:
        with self._condition:
            if not self._closed:
                self._sample = sample
                self._version += 1
                self._condition.notify_all()

    def read(self, *, fresh: bool = False) -> dict[str, Any]:
        with self._condition:
            if fresh:
                self._consumed = self._version
            if not self._condition.wait_for(lambda: self._closed or self._version > self._consumed, timeout=1.0):
                raise TimeoutError("Waiting for fresh Control status; check the server connection")
            if self._closed:
                raise ConnectionError("Control status subscription closed")
            sample = self._sample
            self._consumed = self._version
        assert sample is not None
        snapshot = sample.get("statusConfig")
        if sample.get("stale") or not isinstance(snapshot, dict):
            raise ValueError(str(sample.get("reason") or "Control status is stale or unavailable"))
        values: dict[str, Any] = {}
        for item in snapshot.get("status", []) + snapshot.get("config", []):
            name = item.get("key") or item.get("command")
            info = self._metadata.get(name)
            if info is None or not info.readable:
                continue
            value = item.get("value") if item.get("available", True) else None
            if info.format in {"u", "x"} and value is not None:
                if isinstance(value, str):
                    value = int(value)
                elif isinstance(value, (int, float)) and value == int(value):
                    value = int(value)
            values[name] = value
        if "err" in self._metadata and self._metadata["err"].readable:
            error = snapshot.get("errcode")
            values["err"] = int(error) if error is not None else None
        if not values:
            raise ValueError("Control publishes no readable public fields for this board")
        return values

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        self._stop()
