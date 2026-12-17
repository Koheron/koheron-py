# Controller examples

[Install the package](../README.md#installation) and run these examples from
the repository root. Edit each script's connection settings before running it.

| Experiment | Script |
| --- | --- |
| [Measure a laser at one or more currents](#measure-a-ctl200-l-i-v-curve) | [ctl200_liv.py](ctl200_liv.py) |
| [Measure TEC settling time](#set-a-ctl200-resistance-and-measure-settling-time) | [ctl200_set_resistance.py](ctl200_set_resistance.py) |
| [Record thermistor and TEC readings](#log-and-plot-ctl200-readings) | [ctl200_log.py](ctl200_log.py) |
| [Calculate tracking error](#analyze-a-recording) | [ctl200_summary.py](ctl200_summary.py) |
| Find boards in Control | [control_discovery.py](control_discovery.py) |
| Read the XTB300 alarm | [xtb300_adapter.py](xtb300_adapter.py) |
| Run a V1 sequence | [sequencer.py](sequencer.py) |
| List FPGA instrument drivers | [ethernet_client.py](ethernet_client.py) |

## Measure a CTL200 L-I-V curve

[ctl200_liv.py](ctl200_liv.py) **enables the laser**. Each current step
captures voltage, monitor current and temperature in one `delta_status()` call.
[plot_liv.py](plot_liv.py) plots the dark-corrected signal and the
[I-V curve](https://www.koheron.com/blog/2018/09/07/laser-iv-curve-measurement/).

Set the port and serial number. Use `CURRENTS_MA = [20]` for one reading
at 20 mA if suitable for your diode, or `range(5, 51, 5)` for a sweep.
The script prints each measurement after switching the laser off.

Start at zero with the laser and modulation off, inputs undriven and temperature stable.
Set diode-specific limits within 150 mA and 15–35 °C. Enclose and terminate
the beam, verify cooling and interlock protection, and attend the hardware
cutoff in case communication fails.

```sh
python examples/ctl200_liv.py  # creates liv.csv
python examples/plot_liv.py    # requires the plot extra
```

## Log and plot CTL200 readings

Record one minute of resistance, TEC current and voltage to `run.csv`.

```sh
python examples/ctl200_log.py
```

For a live chart, install `python -m pip install ".[plot]"` and run
`koheron log --port /dev/ttyUSB0 --baud 115200 --plot`.
See [logging through Control](../docs/cli.md#log-ctl200-readings).

## Analyze a recording

```sh
python examples/ctl200_summary.py
```

The mean error in `run.csv` shows a persistent offset. The peak absolute
error catches excursions that cancel out in the mean. For example, +2 Ω and
−2 Ω average to zero with a peak of 2 Ω.

## Set a CTL200 resistance and measure settling time

With temperature control running, choose a `TARGET_OHM` suitable for your
module and different from the current setpoint.

```sh
python examples/ctl200_set_resistance.py
```

The script confirms settling after five consecutive readings within 5 Ω
of the target. The target remains active even after the 120 s timeout.
It is never saved to EEPROM.

## Run a sequencer program

[sequencer.py](sequencer.py) compiles [count_to_five.seq](count_to_five.seq)
against a connected V1 CTL300E. Set `PROGRAM` to use your own file.

```sh
python examples/sequencer.py
```

By default the script only compiles. Set `UPLOAD = True` to replace and
verify the program on the board. Also set `START = True` to request a start.
See the [sequencer guide](../docs/sequencer.md#compile-upload-and-inspect)
to check execution status.

## Find a board in Koheron Control

[control_discovery.py](control_discovery.py) lists the models and serial
numbers known to Koheron Control (stable 5.2.0 or later) at `HOST` and `HTTP_PORT`.
Use the serial number to [connect through Control](../docs/usage.md#control-websocket-ipc).

## Read the XTB300 alarm input

[xtb300_adapter.py](xtb300_adapter.py) prints the GPIO levels and raw GP1
alarm input. Set `PORT` and `ADAPTER_SERIAL`. Disconnect other applications
to get exclusive access to UART and HID before running the script.
See the [adapter guide](../docs/usage.md#xtb300-adapter-control).

The package also includes the [Koheron SDK client](../docs/sdk.md).
