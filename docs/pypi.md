# Koheron Python client

Read measurements, log data and control Koheron boards over a serial port
or through Koheron Control. Requires Python 3.10 or later.

## Installation

```sh
python -m pip install koheron
```

## Read a CTL200 thermistor

Run `koheron connect`, select your USB port and press Enter for live readings.
Type `/exit` to release the port. Replace `12345` with your board's serial number.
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

If Koheron Control manages the board, use a stable release (5.2.0 or later)
and add `server="localhost:3000"` to `connect()`.

Run `koheron doctor` to list ports. The installed guides include Python
examples for serial boards (`koheron docs controller`) and FPGA instruments
(`koheron docs ethernet`).

## Diagnose Control offline

Run `koheron control diagnose` to investigate recent failures, or
`koheron control logs --errors --context 5 --json` for machine-readable
excerpts. Both read local files without connecting to a board. Review
device identifiers, addresses and paths before sharing.

## Upgrading from 0.24.0

Version 1.0 requires Python 3.10 or later. Existing imports for
`KoheronClient`, `connect` and `command` still work.

- Replace `load_instrument(host, "blink", always_restart=True)` with
  `connect(host, "blink", restart=True)`. Specify `"blink"` if you relied on the old default.
- For scripts that parse `devices` or `commands`, use `--json` and read
  `result.devices` or `result.commands`.
