"""Small, offline guides for the installed Python library and terminal."""

from __future__ import annotations

import json
from textwrap import dedent

import click

from .cli_output import JsonCommand
from .version import __version__

_CTL200 = """
        Read a CTL200 thermistor using your board's port and baud rate.

        from koheron import KoheronController
        with KoheronController("/dev/ttyUSB0", baudrate=460800, model="CTL200") as ctl:
            print(ctl.actual_model, ctl.actual_version, ctl.actual_serial)
            print(ctl.command_info("rtact"))
            print(f"Thermistor resistance: {ctl.get('rtact')} Ω")
"""

GUIDES = {
    "quickstart": ("Koheron quickstart", """
        Connect a CTL200 by USB
          Run koheron connect, select the port and press Enter for live readings.
          Press F5 to identify boards. Type /exit before using the port in Python.

        Read the thermistor in Python
          Replace 12345 with your board's serial number. This probes local
          serial ports. Add ports=["COM3"] to restrict the search.

        from koheron import KoheronController

        with KoheronController.connect(serial="12345", model="CTL200") as ctl:
            print(ctl.get("rtact"), "Ω")

        If Koheron Control manages the board, add server="localhost:3000"
        to connect(). Use stable Control 5.2.0 or later.

        More help
          koheron docs controller   Python reads, writes and Koheron Control
          koheron control diagnose  Local Control failures and advice, offline
          koheron docs live         Interactive workspace and terminal
          koheron docs ethernet     FPGA instruments
          koheron schema --json     CLI parameters and output formats
    """),
    "controller": ("Serial controllers from Python", _CTL200 + """
        Use koheron connect for live readings. Type /exit to release the port.
        For scripts, koheron scan --port /dev/ttyUSB0 identifies one board.
        To inspect the connected board, use its connection values with
          koheron controller --port /dev/ttyUSB0 --baud 460800 describe --json

        Connect by serial number with KoheronController.connect("12345", model="CTL200").
        This probes local ports at 115200 and 460800 baud. Add ports=["COM3", "COM5"]
        to limit the search or server="localhost" to use only Control's known devices.

        Read local Control logs without connecting to any hardware or server:
          koheron control diagnose --json
          koheron control logs --errors --context 5
        Review logs for sensitive data before sharing.

        Inspect installed profiles offline. Use a base model and v0 or v1.
          koheron controller profile --json
          koheron controller profile CTL200 v1 --json
          koheron controller profile CTL200 v1 rtset --json

        In Python:

        from koheron.controller import load_api_for_firmware
        api = load_api_for_firmware("CTL200", "v1")
        print(api.commands())
        info = api.get_command("rtset")
        print(info.readable, info.writable, info.unit, info.min, info.max)

        A V1 board may support fewer commands. Check the connected board
        before use.

        List active boards on Koheron Control (stable 5.2.0 or later).
        This uses the server's device list without starting a scan.

        from koheron.controller import ControlClient

        with ControlClient(host="localhost:3000", strict_discovery=True) as control:
            for board in control.list_devices()["activeDevices"]:
                print(board["boardType"], board["serial"])

        Replace 12345 with the CTL200 serial number, including any leading zeros.

        from koheron import KoheronController
        with KoheronController.connect("12345", server="localhost:3000", model="CTL200") as ctl:
            print(ctl.get("rtact"), "Ω")

        To save a single CTL200 sample to CSV, use the same serial number.
          koheron log --server localhost:3000 --serial 12345 --samples 1 --output reading.csv

        Public methods
          commands()                 Available public command names
          command_info(name)         Access, format, description, unit, limits
          get(name)                  Typed scalar read
          get_float/get_int/get_text Typed scalar reads
          get_values(name)           Multiple numeric values
          set(name, value)           Validated scalar write
          set_values(name, *values)  Multiple values
          command(name, *args)       Raw native command; no metadata validation
          delta_status()             V1 binary status; current stmsk selection
          require_serial(serial)     Check the serial number reported by the board

        For a requested CTL200 setpoint change, read ctl.get("rtmin") and
        ctl.get("rtmax") first. Choose a value in ohms within those limits.
        Use ctl.set("rtset", ohms), then ctl.get("rtset") for readback.
        ctl.get("rtact") measures the thermistor and may still be settling.
        After a timeout, check the board state before retrying a write.
        Keep the context manager open for a sequence of operations. It closes
        the transport on normal completion and on exceptions.
    """),
    "ethernet": ("FPGA instruments from Python", """
        Inspect a known host:
          koheron --host 192.0.2.1 devices --json
          koheron --host 192.0.2.1 commands --device MyDriver --json

        devices lists drivers in one running instrument, not hosts on a network.
        Use the instrument's Python driver for operations. A driver method uses
        the command decorator and a receive method matching its server signature:

        from koheron import KoheronClient, command

        class MyDriver:
            def __init__(self, client):
                self.client = client

            @command()
            def read(self):
                return self.client.recv_float()

        with KoheronClient(host="192.0.2.1") as client:
            print(MyDriver(client).read())

        Replace MyDriver, read, and recv_float with the actual class, method,
        and return type from the running instrument. Reuse one client for the
        script. Instrument deployment is available from Python and the CLI:
          koheron --host 192.0.2.1 upload my-instrument.zip --run
          koheron --host 192.0.2.1 run my-instrument --restart

        The Python equivalents are koheron.upload_instrument and
        koheron.run_instrument. Upload/run return after deployment; the SDK's
        make run also streams logs. These commands accept --timeout and --json.
    """),
    "live": ("Live workspace", """
        koheron connect
          Select a port, then Enter or Connect to open the live view. Opening
          Connect lists ports without probing. Only the selected port is opened;
          its baud is detected if needed. Esc from an empty live terminal returns
          to Connect, where open board sessions can be resumed.
          Options holds port/baud settings, Refresh F4 (passive port listing),
          and Scan F5 (explicit board discovery). F6 opens Options; Esc closes it.
          Tab moves between controls. Open connections are never probed.

        koheron live --port /dev/ttyUSB0 --baud 460800
          Open the specified port directly. Baud defaults to 115200. -p and -port
          alias --port. --model optionally checks the detected model.
          Add --record session.jsonl to save timestamped status, terminal
          commands/replies, firmware identity, fault changes, and errors.

        koheron live --server 192.0.2.1:3100 --serial 1001
          Open Live directly for a board attached to a Control server. No local
          port scanning or forwarding is needed. The client checks the board's
          serial number. --model and --record also work remotely.
          Remote connections retain the server's baud setting.
          Use stable Koheron Control 5.2.0 or later.
          Pause and exit release the subscription; connection recovery restores
          it. ms/wait measures waiting for a sample. /rate limits local updates.
          Use koheron connect --server HOST:PORT to choose from its board list;
          add --serial SERIAL to skip the picker.

        Readings
          V1 binary delta status targets 20 Hz. F3 selects six or nine decimals;
          F4 selects stmsk fields. Click a writable On/Off switch to toggle it.
          Click a writable digit; Up/Down applies a step immediately, Left/Right
          selects a digit. Esc returns focus to the native terminal.

        Terminal
          /commands lists workspace controls. /connect opens the browser.
          /switch ID changes the active board. Native commands go to the board.
          /record starts a timestamped JSONL file; /record PATH chooses a file;
          /record stop finishes it. Each board keeps its own record.
          Records contain one UTC-timestamped JSON object per event, including
          session identity, status, faults, commands, replies, and errors.
          /disconnect closes the active board. /exit closes all connections.
          Esc on an empty command line returns to the browser, preserving board
          connections and drafts. Esc in the browser closes the workspace.

        Only the active board is polled. V0 boards offer the native terminal
        without binary readings. NO_COLOR=1 disables the color palette.
    """),
}


@click.command(cls=JsonCommand)
@click.argument("topic", type=click.Choice(list(GUIDES)), default="quickstart")
@click.option("--json", "as_json", is_flag=True, help="Print the guide as machine-readable JSON.")
def docs(topic: str, as_json: bool) -> None:
    """Read offline guides for Python scripts and the live workspace."""
    title, content = GUIDES[topic]
    body = dedent(content).strip()
    if as_json:
        click.echo(json.dumps({"schema_version": 1, "ok": True, "result": {
            "cli_version": __version__, "topic": topic, "title": title, "text": body,
            "available_topics": list(GUIDES),
        }}, allow_nan=False))
    else:
        click.echo(f"{title}\n\n{body}")
