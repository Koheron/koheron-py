"""List devices on an FPGA instrument served by koheron-server."""

from koheron import KoheronClient

HOST = "koheron.local"
PORT = 36000


if __name__ == "__main__":
    with KoheronClient(host=HOST, port=PORT) as client:
        for name, device_id in client.devices_idx.items():
            print(f"{name}: {device_id}")
