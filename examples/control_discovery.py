"""Find controller serial numbers on a running Koheron Control server."""

from koheron.controller import ControlClient

HOST = "localhost"
HTTP_PORT = 3000


if __name__ == "__main__":
    with ControlClient(host=HOST, http_port=HTTP_PORT) as control:
        devices = control.list_devices()

    for state in ("activeDevices", "inactiveDevices"):
        print(f"{state}:")
        for device in devices.get(state, []):
            model = device.get("boardName") or device["boardType"]
            serial = device["serial"]
            print(f"  {model} (SN{serial})")
