"""Read XTB300 GPIO levels with exclusive access to UART and HID."""

from koheron.adapter_control import LocalXtb300
from koheron.controller import SerialAdapterInfo

PORT = "/dev/ttyACM0"
ADAPTER_SERIAL = "10011"


if __name__ == "__main__":
    adapter = LocalXtb300(
        PORT,
        expect_adapter=SerialAdapterInfo("XTB300", ADAPTER_SERIAL, "XTB300-0 V1.0.0"),
    )
    status = adapter.status()
    print(f"GPIO levels: {status.gpio_values}")
    print(f"Alarm input (raw GP1): {status.alarm_level}")
