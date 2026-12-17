"""CTL200 V1 L-I-V sweep. Running this script enables the laser."""

import csv
import time

from koheron.controller import KoheronController

PORT = "/dev/ttyUSB0"
SERIAL = "YOUR_SERIAL"
CURRENTS_MA = range(5, 51, 5)


def sweep(ctl, currents):
    dark = ctl.delta_status()
    if dark.err or dark.lason or dark.ilaser or ctl.get("lmodgain") or ctl.get("tmodgain"):
        raise RuntimeError("Start with laser, setpoint and modulation off and no faults.")
    if not 0 < min(currents) <= max(currents) <= ctl.get("ilmax") <= 150:
        raise ValueError("Check current limits.")
    if not ctl.get("tprot") or not 15 <= ctl.get("tmin") < dark.tact < ctl.get("tmax") <= 35:
        raise RuntimeError("Check temperature protection and limits.")

    readings = [dark]
    try:
        ctl.set("lason", 1)
        for current in currents:
            ctl.set("ilaser", current)
            time.sleep(0.5)
            point = ctl.delta_status()
            if point.err or not point.lason or point.ilaser != current:
                raise RuntimeError("Laser fault or unexpected setpoint.")
            if not 15 < point.tact < 35 or abs(point.tact - dark.tact) > 0.5:
                raise RuntimeError("Excessive temperature drift.")
            readings.append(point)
    finally:
        try:
            ctl.set("lason", 0)
        finally:
            ctl.set("ilaser", 0)
        if ctl.get("lason") or ctl.get("ilaser"):
            raise RuntimeError("Shutdown failed. Use the hardware cutoff.")
    return readings


if __name__ == "__main__":
    with open("liv.csv", "x", newline="") as file:
        with KoheronController(PORT, baudrate=115200, model="CTL200", firmware="v1") as ctl:
            ctl.require_serial(SERIAL)
            readings = sweep(ctl, CURRENTS_MA)

        writer = csv.writer(file)
        writer.writerow(["setpoint_ma", "voltage_v", "photodiode_ma", "temperature_c"])
        for point in readings:
            writer.writerow([point.ilaser, point.vlaser, point.iphd, point.tact])
            print(f"{point.ilaser:g} mA  {point.vlaser:.3f} V  {point.iphd * 1000:.2f} µA  {point.tact:.2f} °C")
