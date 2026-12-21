"""Offline inspection of Koheron Control desktop and Node application logs."""
from __future__ import annotations

import heapq
import json
import os
import re
import sys
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_ENTRY = re.compile(r"^\[(\d{4}-\d\d-\d\dT[\d:.]+Z)\] (.*)")
_HEADER = re.compile(r"^\[(trace|info|warning|error)\] \[(electron|node) (\S+) pid=(\d{1,12})\] (.*)")
_FAILURE = re.compile(r"\b(failed|failure|error(?! list)|exception|unhandled|denied|timed out|EACCES|EBUSY)\b", re.I)
_NOTIFICATION = re.compile(
    r"^(?:\[Main\]\s+\[Notifications\] (?:Sending (?:queued )?toast to device manager|"
    r"Queued toast until device manager is ready): |\[Renderer\] Notification toast received )(.+)$"
)
_VERSION = re.compile(r"^\[Main\]\s+Current version: ([\w.+-]+)")
_START = re.compile(r"^\[Main\]\s+Update firmware to (\S+) for (\S+) SN(\S+) @ (.+)")
_ROM = "[CM3SerialDownload] Device data: "
Event = dict[str, Any]


def default_dirs() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        desktop = Path(os.getenv("APPDATA") or home / "AppData/Roaming") / "KoheronControl/logs"
    elif sys.platform == "darwin":
        desktop = home / "Library/Logs/KoheronControl"
    else:
        desktop = Path(os.getenv("XDG_CONFIG_HOME") or home / ".config") / "KoheronControl/logs"
    return [desktop, home / ".koheroncontrol/logs"]


def installed_version() -> str | None:
    """Read package metadata without starting Electron or probing a server."""
    if sys.platform == "win32":
        roots = [Path(os.environ[key]) for key in ("ProgramFiles", "LOCALAPPDATA") if os.getenv(key)]
        apps = [root / folder / "resources/app" for root in roots for folder in
                ("KoheronControl", "Programs/KoheronControl")]
    elif sys.platform == "darwin":
        apps = [root / "KoheronControl.app/Contents/Resources/app" for root in
                (Path("/Applications"), Path.home() / "Applications")]
    else:
        apps = [Path("/usr/lib/koheroncontrol/resources/app"), Path("/opt/KoheronControl/resources/app")]
    for app in apps:
        try:
            package = json.loads((app / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(package, dict) and package.get("name") == "KoheronControl":
            version = package.get("version")
            if isinstance(version, str) and re.fullmatch(r"[\w.+-]+", version):
                return version
    return None


def _fields(text: str, names: tuple[str, ...]) -> Event:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in names
            if type(data.get(key)) is (int if key in ("session", "memorySize") else str)}


def _entries(path: Path) -> Iterator[Event]:
    version = None
    upload: Event = {}
    start = 0
    with path.open(encoding="utf-8", errors="replace") as stream:
        for number, line in enumerate(stream, 1):
            match = _ENTRY.match(line)
            if not match:
                continue
            timestamp, message = match.groups()
            item: Event = dict(file=str(path), line=number, time=timestamp, level=None)
            header = _HEADER.match(message)
            if header:
                level, runtime, release, pid, message = header.groups()
                item.update(level=level, runtime=runtime, version=release, pid=int(pid))
                if message.startswith("[Main]     [FirmwareUpload] "):
                    item["upload"] = _fields(message.split("[FirmwareUpload] ", 1)[1], (
                        "session", "serial", "model", "port", "target", "mode", "event", "stage", "reason",
                    ))
                upload = {}
            else:
                # Earlier Control versions wrote separate start, identity and failure messages.
                if current := _VERSION.match(message):
                    version = current[1]
                    upload = {}
                item["version"] = version
                if begin := _START.match(message):
                    upload = dict(zip(("target", "model", "serial", "port"), begin.groups()))
                    start = number
                if number - start > 20:
                    upload = {}
                if upload and message.startswith("[Main]     " + _ROM):
                    upload["rom"] = _fields(message.split(_ROM, 1)[1], ("name", "memorySize"))
                if message.startswith("[Main]     Firmware upload failed"):
                    item["upload"] = upload
                    upload = {}
            item["message"] = message
            yield item


def _matches(path: Path, errors: bool, contains: str, context: int, summarize: bool) -> Iterator[Event]:
    # Older builds echo a failure through both the notification queue and renderer.
    recent: deque[str] = deque(maxlen=10)
    previous: deque[Event] = deque(maxlen=context)
    for event in _entries(path):
        level = event["level"]
        problem = level in ("warning", "error") or (
            level is None and not event["message"].startswith("[Main]     HttpServer: Add location ")
            and _FAILURE.search(event["message"])
        )
        if summarize and level is None:
            toast = _NOTIFICATION.match(event["message"])
            message = toast[1] if toast else event["message"].removeprefix("[Main]").lstrip()
            if toast and message in recent:
                continue
            recent.append(message)
        if (not errors or problem) and contains in event["message"].casefold():
            yield {**event, "context": list(previous)}
        previous.append(event)


def read_logs(directory: Path | None, limit: int, errors: bool, contains: str, context: int,
              *, summarize: bool = False) -> Event:
    directories = [directory] if directory else default_dirs()
    paths = sorted(p for d in directories for p in d.glob("main-*.log") if not p.is_symlink() and p.is_file())
    matches = (item for path in paths for item in _matches(path, errors, contains.casefold(), context, summarize))
    recent = heapq.nlargest(limit, enumerate(matches), key=lambda pair: (pair[1]["time"], pair[0]))
    return {"directories": list(map(str, directories)), "files": len(paths),
            "events": [item for _, item in reversed(recent)]}


def explain(event: Event) -> str:
    """Only give specific advice when the recorded evidence supports it."""
    message = event["message"]
    rom = event.get("upload", {}).get("rom", {})
    if "cleanup could not be verified" in message or "power-off could not be verified" in message:
        return ("The device state is uncertain. Check power, boot mode and connected loads before recovery. "
                "Review the original operation and cleanup errors separately.")
    if "Unexpected ROM bootloader identity" in message:
        if event["version"] == "5.3.0" and rom.get("memorySize") == 256:
            return ("Control 5.3.0 expected 128 KiB and rejected a loader reporting 256 KiB before erase. "
                    "Use a Control release supporting this ROM identity.")
        return "Check the reported chip and capacity against the uploader's supported ROM identities."
    if re.search(r"invalid (firmware )?signature|firmware signature verification failed", message, re.I):
        return "Download the signed firmware for the exact controller model again. Keep signature checks enabled."
    if re.search(r"\b(EACCES|permission denied)\b", message, re.I):
        return "Check your account's access to the named device or file."
    if re.search(r"\b(EBUSY|port busy|resource busy)\b", message, re.I):
        return "Check which application owns the port before trying another connection."
    if re.search(r"\b(ENOTFOUND|EAI_AGAIN)\b", message):
        return "Name resolution failed. Check the configured hostname and DNS on the Control computer."
    if "ECONNREFUSED" in message:
        return "The connection was refused. Check that the remote service is listening on the configured port."
    if "ETIMEDOUT" in message or "UND_ERR_CONNECT_TIMEOUT" in message:
        return "The connection timed out. Check the target address and network reachability."
    if "fetch failed" in message.lower():
        return "Check the configured server address, port and availability."
    return "Review the preceding events in this file for the first failure."
