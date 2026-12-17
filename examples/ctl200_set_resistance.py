"""Measure settling time after a resistance step on a running CTL200 TEC loop."""

import time

from koheron import KoheronController

PORT = "/dev/ttyUSB0"
BAUDRATE = 115200
SERIAL = "YOUR_SERIAL"
TARGET_OHM = 10000
TOLERANCE_OHM = 5


def measure_settling(ctl, target):
    if not ctl.get("tecon"):
        raise RuntimeError("Start temperature control before measuring settling time.")
    if not ctl.get("rtmin") <= target <= ctl.get("rtmax"):
        raise ValueError("Target outside the configured resistance limits.")

    ctl.set("rtset", target)
    if abs(ctl.get("rtset") - target) > 0.01:
        raise RuntimeError("The controller did not accept the requested target.")
    start = time.monotonic()
    stable = 0
    while time.monotonic() - start < 120:
        measured = ctl.get("rtact")
        elapsed = time.monotonic() - start
        print(f"{elapsed:5.1f} s  {measured:.1f} Ω  error {measured - target:+.1f} Ω")
        stable = stable + 1 if abs(measured - target) <= TOLERANCE_OHM else 0
        if stable == 5:
            return elapsed
        time.sleep(1)
    raise TimeoutError("Thermistor did not settle within 120 s.")


if __name__ == "__main__":
    with KoheronController(PORT, baudrate=BAUDRATE, model="CTL200") as ctl:
        ctl.require_serial(SERIAL)
        print(f"Settling confirmed after {measure_settling(ctl, TARGET_OHM):.1f} s")
