"""Log CTL200 thermal measurements to CSV, optionally with a live plot."""

import csv
import math
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import click

from .controller import ControlServerTransport, KoheronController, KoheronControllerError

FIELDS = ("rtset", "rtact", "itec", "vtec")
HEADER = ("elapsed_s", "rtset_ohm", "rtact_ohm", "itec_A", "vtec_V")


class LivePlot:
    """Keep the most recent 600 samples visible while the CSV retains every row."""

    def __init__(self) -> None:
        try:
            import matplotlib.pyplot as plt
        except ImportError as exc:
            raise click.ClickException("For --plot, run python -m pip install matplotlib.") from exc

        self.plt = plt
        self.rows: deque[tuple[float, ...]] = deque(maxlen=600)
        self.figure, self.axes = plt.subplots(3, sharex=True, figsize=(9, 7), layout="constrained")
        if not self.figure.canvas.required_interactive_framework:
            plt.close(self.figure)
            raise click.ClickException("Live plotting needs a desktop Matplotlib backend. Omit --plot for CSV.")

        resistance, current, voltage = self.axes
        self.lines = [
            resistance.plot([], [], "--", color="#64748b", label="Target")[0],
            resistance.plot([], [], ".-", color="#1470b6", label="Measured")[0],
            current.plot([], [], ".-", color="#008778")[0],
            voltage.plot([], [], ".-", color="#ac5a20")[0],
        ]
        resistance.legend(loc="upper right", ncols=2)
        for axis, label in zip(self.axes, ("Resistance (Ω)", "TEC current (A)", "TEC voltage (V)")):
            axis.set_ylabel(label)
            axis.grid(alpha=0.2)
            axis.ticklabel_format(useOffset=False, axis="y")
        voltage.set_xlabel("Elapsed time (s)")

    def show(self, title: str) -> None:
        self.figure.suptitle(title)
        self.plt.show(block=False)
        self.figure.canvas.draw()
        self.figure.canvas.flush_events()

    def wait_until(self, deadline: float) -> bool:
        while self.plt.fignum_exists(self.figure.number):
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return True
            self.plt.pause(min(0.1, remaining))
        return False

    def append(self, row: tuple[float, ...]) -> None:
        self.rows.append(row)
        elapsed, *series = zip(*self.rows)
        for line, values in zip(self.lines, series):
            line.set_data(elapsed, values)
        for axis in self.axes:
            axis.relim()
            axis.autoscale_view()
        self.figure.canvas.draw_idle()
        self.figure.canvas.flush_events()


def record(ctl: KoheronController, output: Path, samples: int, interval: float, chart: LivePlot | None) -> None:
    title = f"{ctl.actual_model} SN{ctl.actual_serial}"
    for name in FIELDS:
        if name not in ctl.commands() or not ctl.command_info(name).readable:
            raise click.ClickException(f"{title} does not expose a readable {name} command.")

    with output.open("x", encoding="utf-8", newline="") as file:
        click.echo(f"{title} → {output}")
        writer = csv.writer(file)
        writer.writerow(HEADER)
        if chart:
            chart.show(title)
        start = deadline = time.perf_counter()
        for _ in range(samples):
            if chart:
                if not chart.wait_until(deadline):
                    break
            else:
                time.sleep(max(0, deadline - time.perf_counter()))
            elapsed = time.perf_counter() - start
            values = tuple(ctl.get(name) for name in FIELDS)
            for name, value in zip(FIELDS, values):
                if not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise click.ClickException(f"Invalid {name} reading. Stopped before writing this row.")
            row = (round(elapsed, 6), *values)
            writer.writerow(row)
            file.flush()
            _, resistance, current, voltage = values
            click.echo(f"{elapsed:6.2f} s  {resistance:.2f} Ω  {current:.4f} A  {voltage:.4f} V")
            if chart:
                chart.append(row)
            # Skip missed deadlines instead of taking a burst of catch-up samples.
            deadline += interval
            now = time.perf_counter()
            if deadline < now:
                deadline = now + interval


@click.command()
@click.option("--port", help="Serial port, e.g. COM3 or /dev/ttyUSB0.")
@click.option("--baud", "--baudrate", type=click.IntRange(min=1), help="Direct serial baud rate (default 115200).")
@click.option("--server", metavar="HOST[:PORT]", help="Use Koheron Control instead of a direct serial port.")
@click.option("--serial", help="Expected board serial number. Required with --server.")
@click.option("--samples", type=click.IntRange(min=1), default=60, show_default=True)
@click.option("--interval", type=float, default=1.0, show_default=True, help="Seconds between samples.")
@click.option("--output", type=click.Path(path_type=Path), help="New CSV path. Defaults to a timestamped file.")
@click.option("--plot", is_flag=True, help="Show live readings with Matplotlib.")
def log(port: str | None, baud: int | None, server: str | None, serial: str | None,
        samples: int, interval: float, output: Path | None, plot: bool) -> None:
    """Log CTL200 readings to CSV with an optional live plot.

    Use --port for USB or --server and --serial for Koheron Control.
    Try koheron log --port /dev/ttyUSB0 --baud 115200 --output run.csv"""
    if (port is not None and not port.strip()) or (server is not None and not server.strip()):
        raise click.UsageError("Provide a nonempty port or server address.")
    if bool(port) == bool(server):
        raise click.UsageError("Choose either --port or --server.")
    if baud is not None and not port:
        raise click.UsageError("--baud requires --port.")
    if serial is not None:
        serial = serial.strip()
        if serial[:2].upper() == "SN":
            serial = serial[2:]
        if not serial or any(char.isspace() for char in serial):
            raise click.UsageError("Provide a serial number after --serial.")
    if server and not serial:
        raise click.UsageError("--server requires --serial.")
    if not math.isfinite(interval) or interval <= 0:
        raise click.UsageError("--interval must be a positive, finite number of seconds.")

    output = output or Path(f"ctl200_{datetime.now():%Y%m%d_%H%M%S}.csv")
    if not output.parent.is_dir():
        raise click.ClickException(f"Choose an existing folder for --output. Missing folder: {output.parent}")
    if output.exists():
        raise click.ClickException(f"{output} already exists. Choose a new --output path.")
    chart = LivePlot() if plot else None
    try:
        if server and serial:
            transport = ControlServerTransport(serial, host=server)
            connection = KoheronController(transport=transport, model="CTL200")
        else:
            connection = KoheronController(port, baudrate=baud or 115200, model="CTL200")
        with connection as ctl:
            if serial:
                ctl.require_serial(serial)
            record(ctl, output, samples, interval, chart)
        if chart:
            chart.plt.show()
    except (KoheronControllerError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    finally:
        if chart:
            chart.plt.close(chart.figure)
