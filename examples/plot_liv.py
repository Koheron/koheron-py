"""Plot a sweep recorded by ctl200_liv.py."""

import matplotlib.pyplot as plt
import numpy as np

data = np.genfromtxt("liv.csv", delimiter=",", names=True)
current = data["setpoint_ma"]
monitor = data["photodiode_ma"]

fig, (light, voltage) = plt.subplots(2, sharex=True, layout="constrained")
light.plot(current, monitor - monitor[0], ".-")
light.set_ylabel("Monitor current (mA)")

# Skip the laser-off reading for the forward voltage curve.
voltage.plot(current[1:], data["voltage_v"][1:], ".-")
voltage.set_ylabel("Laser voltage (V)")
voltage.set_xlabel("Laser current setpoint (mA)")
plt.show()
