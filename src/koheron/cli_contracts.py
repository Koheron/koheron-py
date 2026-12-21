"""Declared CLI behavior and output contracts, alongside Click's parser metadata.

Schemas describe CLI output, not a connected instrument's API. Extra response
fields remain allowed so additive output changes do not invalidate clients.
"""

from __future__ import annotations

from typing import Any

from .cli_output import ERROR_EXIT_CODES
from .serial_cli import DEFAULT_BAUDRATES

TEXT = {"type": "string"}
NULLABLE_TEXT = {"type": ["string", "null"]}
NUMBER = {"type": "number"}
BOOLEAN = {"type": "boolean"}


def object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required}


def array_schema(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


DEVICE_SCHEMA = object_schema({"port": TEXT, "model": TEXT, "firmware": TEXT, "serial": TEXT})
ERROR_SCHEMA = object_schema({
    "schema_version": {"const": 1}, "ok": {"const": False},
    "error": object_schema({"code": {"enum": sorted(ERROR_EXIT_CODES)}, "message": TEXT}),
})
ENVELOPE_SCHEMA = object_schema({
    "schema_version": {"const": 1}, "ok": {"const": True}, "result": {"type": "object"},
    "device": DEVICE_SCHEMA, "host": TEXT, "messages": array_schema(TEXT),
}, ["schema_version", "ok", "result"])
SCAN_SCHEMA = array_schema(object_schema({
    "port": TEXT, "model": TEXT, "serial_number": TEXT, "firmware": TEXT, "baudrate": {"type": "integer"},
}))
COMMAND_SCHEMA = object_schema({
    "command": TEXT, "access": TEXT, "format": NULLABLE_TEXT, "description": NULLABLE_TEXT,
    "unit": NULLABLE_TEXT, "default": {}, "min": {}, "max": {}, "retry_safe": BOOLEAN,
    "operations": array_schema({"enum": ["get", "set"]}),
})
PROTOCOLS = {
    "envelope_v1": {
        "success_schema": ENVELOPE_SCHEMA, "error_schema": ERROR_SCHEMA,
        "success_stream": "stdout", "error_stream": "stderr", "success_exit_code": 0,
        "error_exit_codes": ERROR_EXIT_CODES,
        "notes": [
            "With --json, success and handled failure each emit one JSON document on their respective stream.",
            "Errors parsing global options before a subcommand use Click text diagnostics.",
            "Human-readable output is not a stable parsing interface.",
        ],
    },
    "scan_array": {
        "success_schema": SCAN_SCHEMA, "error_schema": ERROR_SCHEMA,
        "success_stream": "stdout", "error_stream": "stderr", "success_exit_code": 0,
        "error_exit_codes": ERROR_EXIT_CODES,
        "notes": [
            "--json returns an array on success and a structured error on failure.",
            "Unidentifiable ports are skipped; an empty array is a successful scan.",
        ],
    },
    "text": {"success_schema": None, "error_schema": None, "notes": ["No JSON output contract."]},
}

CONTROL_ENTRY = object_schema({
    "file": TEXT, "line": {"type": "integer"}, "time": TEXT, "level": NULLABLE_TEXT,
    "version": NULLABLE_TEXT, "message": TEXT, "runtime": TEXT, "pid": {"type": "integer"},
    "upload": object_schema({
        "serial": TEXT, "model": TEXT, "port": TEXT, "target": TEXT, "session": {"type": "integer"},
        "mode": TEXT, "event": TEXT, "stage": TEXT, "reason": TEXT, "rom": {"type": "object"},
    }, required=[]),
}, required=["file", "line", "time", "level", "version", "message"])
CONTROL_EVENT = {**CONTROL_ENTRY["properties"], "context": array_schema(CONTROL_ENTRY)}
CONTROL_REQUIRED = [*CONTROL_ENTRY["required"], "context"]
CONTROL_REPORT = {"directories": array_schema(TEXT), "files": {"type": "integer"}}

# Paths are relative to the koheron executable. Signatures are always obtained
# from Click; this table supplies semantics that the parser cannot infer.
CONTRACTS: dict[tuple[str, ...], dict[str, Any]] = {
    (): {
        "connection": "none", "effect": "depends_on_subcommand", "protocol": "text",
        "notes": ["Bare koheron opens the board browser in a terminal; otherwise it shows help."],
    },
    ("schema",): {
        "connection": "none", "effect": "none", "protocol": "envelope_v1",
        "result_schema": object_schema({
            "cli_version": TEXT, "selected_path": array_schema(TEXT),
            "commands": array_schema({"type": "object"}), "context": array_schema({"type": "object"}),
            "protocols": {"type": "object"}, "workflows": array_schema({"type": "object"}),
            "json_schema_dialect": TEXT,
        }),
        "notes": ["Inspects the installed CLI offline. Does not discover instrument-specific command availability."],
    },
    ("version",): {"connection": "none", "effect": "none", "protocol": "text"},
    ("docs",): {
        "connection": "none", "effect": "none", "protocol": "envelope_v1",
        "result_schema": object_schema({
            "cli_version": TEXT, "topic": TEXT, "title": TEXT, "text": TEXT, "available_topics": array_schema(TEXT),
        }),
        "notes": ["Offline guides for the installed Python API and interactive workspace."],
    },
    ("connect",): {
        "connection": "interactive", "effect": "depends_on_user_commands", "protocol": "text",
        "requirements": ["--serial requires --server."],
        "notes": ["Full-screen board browser. Keeps connections open until the workspace exits.",
                  "--server browses boards on that Control server; --serial opens a known board immediately."],
    },
    ("live",): {
        "connection": "interactive", "effect": "depends_on_user_commands", "protocol": "text",
        "requirements": ["Provide --port or both --server and --serial; the connection modes are mutually exclusive."],
        "notes": ["Opens the specified board directly. Requires a terminal.",
                  "--baud applies to direct serial ports; remote ports retain the server's configured baud rate."],
    },
    ("log",): {
        "connection": "serial_or_control", "effect": "record", "protocol": "text",
        "requirements": ["Provide --port or both --server and --serial. Only --port accepts --baud."],
        "effective_defaults": {"baud": 115200},
        "notes": [
            "Creates a new CSV.",
            "Reads CTL200 resistance target, measured resistance, TEC current and TEC voltage sequentially.",
            "A direct connection checks the serial number when supplied. Control always checks it.",
            "--plot requires Matplotlib and an interactive desktop backend.",
        ],
    },
    ("control",): {
        "connection": "none", "effect": "depends_on_subcommand", "protocol": "text",
        "notes": ["Read local Koheron Control logs offline. No serial or server connection."],
    },
    ("control", "logs"): {
        "connection": "none", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({
            **CONTROL_REPORT, "events": array_schema(object_schema(CONTROL_EVENT, CONTROL_REQUIRED)),
        }),
        "notes": ["Messages may include device identifiers and paths. Review before sharing."],
    },
    ("control", "diagnose"): {
        "connection": "none", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({
            **CONTROL_REPORT, "installed_version": NULLABLE_TEXT,
            "events": array_schema(object_schema({**CONTROL_EVENT, "advice": TEXT}, [*CONTROL_REQUIRED, "advice"])),
        }),
        "notes": ["Inspect events for advice. A successful report may contain failures or no logs."],
    },
    ("doctor",): {
        "connection": "optional", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({"checks": array_schema(object_schema({
            "name": TEXT, "status": {"enum": ["info", "ok", "warning", "error"]}, "detail": TEXT,
        }))}),
        "notes": [
            "Lists local ports without opening them by default. Choose either --port or --server.",
            "--port reads one board at --baud (default 115200). --server counts known devices without scanning.",
            "A completed report exits successfully. Inspect individual check statuses for problems.",
        ],
    },
    ("scan",): {
        "connection": "serial", "effect": "probe", "protocol": "scan_array",
        "effective_defaults": {"baudrate": list(DEFAULT_BAUDRATES)},
        "notes": [
            "Opens local serial ports and sends identification queries; --port restricts the candidates.",
            "An empty automatic-scan result can mean absent, inaccessible, or unidentifiable devices.",
            "Explicit --port access failures are errors; auto-discovery skips inaccessible ports.",
            "Timeout is per identification query; a port may need several queries at each baud rate.",
        ],
    },
    ("controller",): {
        "connection": "none", "effect": "depends_on_subcommand", "protocol": "envelope_v1",
        "notes": ["Use profile offline. For board inspection, connection options precede describe."],
    },
    ("controller", "profile"): {
        "connection": "none", "effect": "none", "protocol": "envelope_v1",
        "requirements": ["Supply no arguments or MODEL FIRMWARE [COMMAND]."],
        "result_schema": {"oneOf": [
            object_schema({"profiles": array_schema(object_schema({"model": TEXT, "firmware": TEXT}))}),
            object_schema({"model": TEXT, "firmware": TEXT, "commands": array_schema(COMMAND_SCHEMA)}),
        ]},
        "notes": ["Installed metadata only. Use describe to check availability on a connected board."],
    },
    ("controller", "describe"): {
        "connection": "serial", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({"commands": array_schema(COMMAND_SCHEMA)}),
        "notes": ["Inspect public command availability, formats, units, limits, and scalar Python operations.",
                  "Opens one serial connection. Timeout applies to each read."],
    },
    ("devices",): {
        "connection": "ethernet", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({"devices": array_schema(object_schema({"name": TEXT, "id": NUMBER}))}),
        "notes": ["Lists driver classes within one FPGA server, not boards or hosts on the network."],
    },
    ("commands",): {
        "connection": "ethernet", "effect": "inspect", "protocol": "envelope_v1",
        "result_schema": object_schema({"commands": array_schema(object_schema({
            "class": TEXT, "id": NUMBER, "functions": array_schema(object_schema({
                "name": TEXT, "id": NUMBER,
                "args": array_schema(object_schema({"name": TEXT, "type": TEXT}, ["type"])),
                "ret_type": NULLABLE_TEXT,
            }, ["name", "id"])),
        }))}),
        "notes": [
            "Lists generated server signatures. Argument names may be absent; return types may be null or absent.",
            "Calling arbitrary discovered functions currently uses Python.",
        ],
    },
    ("run",): {
        "connection": "ethernet", "effect": "write", "protocol": "envelope_v1",
        "result_schema": object_schema({"instrument": NULLABLE_TEXT, "restart_requested": BOOLEAN, "changed": BOOLEAN}),
        "notes": ["May replace the running instrument; --restart can restart it. changed does not verify health."],
    },
    ("upload",): {
        "connection": "ethernet", "effect": "write", "protocol": "envelope_v1",
        "result_schema": object_schema({"archive": TEXT, "run_requested": BOOLEAN}),
        "notes": ["Uploads a local archive. --run also requests instrument start."],
    },
}
CONTRACTS[("controller", "describe")]["required_options"] = [{"path": ["controller"], "name": "port"}]
for path in (("devices",), ("commands",), ("run",), ("upload",)):
    CONTRACTS[path]["required_options"] = [{"path": [], "name": "host"}]
    CONTRACTS[path]["requirements"] = ["Supply --host before the command or set the HOST environment variable."]
    CONTRACTS[path]["notes"].append("Timeout applies per network operation; requests are not automatically retried.")

# Constraints enforced by callbacks or command handlers, beyond Click's types.
PARAMETER_CONSTRAINTS: dict[tuple[str, ...], dict[str, Any]] = {
    ("log",): {"interval": {"finite": True, "exclusive_minimum": 0}},
    ("controller",): {"timeout": {"finite": True, "exclusive_minimum": 0}, "baudrate": {"minimum": 1}},
    ("scan",): {"timeout": {"finite": True, "exclusive_minimum": 0}, "baudrate": {"minimum": 1}},
}
for path in (("devices",), ("commands",), ("run",), ("upload",)):
    PARAMETER_CONSTRAINTS[path] = {"timeout": {"finite": True, "exclusive_minimum": 0}}

WORKFLOWS: list[dict[str, Any]] = [
    {
        "name": "serial_controller", "connection": "serial",
        "description": "Identify a board on one port and inspect its API.",
        "placeholders": {
            "PORT": "The selected port, e.g. COM3 or /dev/ttyUSB0",
            "BAUDRATE": "scan[].baudrate", "SERIAL": "scan[].serial_number",
        },
        "steps": [
            {"command": ["scan"], "argv": ["koheron", "scan", "--port", "${PORT}", "--json"]},
            {"command": ["controller", "describe"], "argv": [
                "koheron", "controller", "--port", "${PORT}", "--baudrate", "${BAUDRATE}",
                "--expect-serial", "${SERIAL}", "describe", "--json",
            ]},
            {"command": ["docs"], "argv": ["koheron", "docs", "controller", "--json"]},
        ],
        "notes": ["Keep one Python connection open for reads, writes, and acquisition."],
    },
    {
        "name": "control_server", "connection": "control",
        "description": "Check Koheron Control and get Python examples for listing boards and reading a CTL200.",
        "placeholders": {"SERVER": "Control HTTP address, e.g. localhost:3000"},
        "steps": [
            {"command": ["doctor"], "argv": ["koheron", "doctor", "--server", "${SERVER}", "--json"]},
            {"command": ["docs"], "argv": ["koheron", "docs", "controller", "--json"]},
        ],
        "notes": [
            "Check result.checks for device counts and errors. The report omits serial numbers.",
            "Use ControlClient.list_devices()['activeDevices'] for serial numbers. See result.text in docs.",
        ],
    },
    {
        "name": "fpga_server", "connection": "ethernet",
        "description": "Inspect the running instrument's drivers and command signatures.",
        "placeholders": {"HOST": "A known FPGA server hostname or address", "DEVICE": "devices.result.devices[].name"},
        "steps": [
            {"command": ["devices"], "argv": ["koheron", "--host", "${HOST}", "devices", "--json"]},
            {"command": ["commands"], "argv": [
                "koheron", "--host", "${HOST}", "commands", "--device", "${DEVICE}", "--json",
            ]},
        ],
        "notes": ["Use a known FPGA host. The devices command lists drivers on that host."],
    },
]
