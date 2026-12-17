"""Record the CTL200 thermistor response and TEC drive once per second."""

import csv
import time

from koheron import KoheronController

PORT = "/dev/ttyUSB0"
BAUDRATE = 115200


if __name__ == "__main__":
    with KoheronController(PORT, baudrate=BAUDRATE, model="CTL200") as ctl, open("run.csv", "x", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["elapsed_s", "rtset_ohm", "rtact_ohm", "itec_A", "vtec_V"])
        start = time.monotonic()
        for second in range(60):
            time.sleep(max(0, start + second - time.monotonic()))
            elapsed = time.monotonic() - start
            target, measured = ctl.get("rtset"), ctl.get("rtact")
            writer.writerow([elapsed, target, measured, ctl.get("itec"), ctl.get("vtec")])
            print(f"{elapsed:5.1f} s  {measured:.1f} Ω  error {measured - target:+.1f} Ω")
