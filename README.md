# Koheron Python client

[![PyPI version](https://img.shields.io/pypi/v/koheron.svg)](https://pypi.org/project/koheron/)

Read measurements, log data and control Koheron boards from Python or a terminal.

## Installation

Requires Python 3.10 or later.

```sh
python -m pip install koheron
koheron --version
```

## Connect your board

Run `koheron connect`, select your USB port and press **Enter**.
Connect detects the baud rate and opens live readings and a terminal.
If you are unsure which port to choose, press **F5** to identify boards.

Type `/exit` to release the port before running Python.
If [Koheron Control](#use-koheron-control) already manages the board,
use `koheron connect --server localhost:3000`.

## Read a CTL200 thermistor

Connect your board by USB and replace `12345` with its serial number.
This example probes local serial ports. To limit the search to one port,
add `ports=["COM3"]` or `ports=["/dev/ttyUSB0"]` to `connect()`.

```python
from koheron import KoheronController

with KoheronController.connect(serial="12345", model="CTL200") as ctl:
    print(ctl.get("rtact"), "Ω")
```

Save this as `read_sensor.py` and run `python read_sensor.py`.
`rtact` reads the thermistor resistance in ohms. The connection closes
when the `with` block ends.

If you already know the port and baud rate, you can skip discovery.

```python
from koheron import KoheronController

with KoheronController("/dev/ttyUSB0", baudrate=460800, model="CTL200") as ctl:
    target = ctl.get("rtset")
    measured = ctl.get("rtact")
    print(f"Difference {measured - target:+.1f} Ω")
```

## Use Koheron Control

Use **Koheron Control 5.2.0 or later** (stable release). Leave Control running
and replace `12345` with the serial number from its device list.
You can also [list active boards from Python](docs/usage.md#control-websocket-ipc).

```python
from koheron import KoheronController

with KoheronController.connect("12345", server="localhost:3000", model="CTL200") as ctl:
    print(ctl.get("rtact"), "Ω")
```

## Log and plot measurements

Record one minute of CTL200 data and calculate the mean and peak tracking errors.
Use the port and baud rate shown in Connect. Save
[ctl200_summary.py](examples/ctl200_summary.py) in your working directory.

```sh
koheron log --port /dev/ttyUSB0 --baud 115200 --output run.csv
python ctl200_summary.py
```

For a live chart, run `python -m pip install "koheron[plot]"`
and add `--plot` to the logging command. See the [Python logger](examples/ctl200_log.py)
to customize the measurements.

## Explore your board

Look up a command offline with `koheron controller profile CTL200 v1 rtact`.
On a connected board, use `ctl.commands()` and `ctl.command_info(name)`
to see which commands the firmware supports, their units and access modes.

- [Find available measurements and read their units](docs/usage.md#find-measurements-on-your-board)
- [Set a CTL200 resistance target and measure settling time](examples/README.md#set-a-ctl200-resistance-and-measure-settling-time)
- [Measure a laser at one current or sweep an L-I-V curve](examples/README.md#measure-a-ctl200-l-i-v-curve) (enables the laser)
- [Read XTB300 GPIO and alarm status](docs/usage.md#xtb300-adapter-control)
- [Update firmware through Control](docs/usage.md#firmware-uploads-through-control)

## Troubleshoot a connection

For a Control failure, start with [`koheron control diagnose`](docs/cli.md#diagnose-control-offline).
Use `koheron control logs --errors --context 5 --json` for log excerpts.
These commands work offline. Review identifiers and paths before sharing.

| Symptom | Next step |
| --- | --- |
| `koheron` command unavailable | Activate the environment used for installation and run `python -m pip show koheron`. |
| Port busy or access denied | Run `koheron doctor`. Close other direct sessions or use Control if it owns the board. |
| No valid reply | Check the port and baud rate. Try `koheron scan --port COM3` with your own port. |
| Unknown command | Check `ctl.commands()` on the connected board. Commands vary by model and firmware. |

See [connection troubleshooting](docs/cli.md#troubleshoot-a-serial-connection).
To share a diagnostic report, run `koheron doctor --json > report.json` and
review the file before sending it to support.

## Documentation and examples

| Guide | Contents |
| --- | --- |
| [Serial controllers](docs/usage.md) | Connections, commands, status, IPC, and errors |
| [Command line](docs/cli.md) | Discovery, live workspace, and JSON output |
| [Product API metadata](docs/api.md) | Supported products, firmware profiles, units, and validation |
| [V1 sequencer](docs/sequencer.md) | Compile, upload, and inspect KSEQ programs |
| [Session records](docs/session-recording.md) | JSON Lines events and offline analysis |
| [Examples](examples/README.md) | CSV logging, live plots, setpoints, Koheron Control and sequencer programs |
| [Development](docs/development.md) | Environment setup, checks, and contribution requirements |

Run `koheron docs controller` for Python examples in your terminal.

The package also includes the [Koheron SDK client](docs/sdk.md).
