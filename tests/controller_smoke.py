"""Verify the installed wheel and its controller profiles without hardware."""

from koheron import KoheronController
from koheron.controller import load_api_for_firmware


def main() -> None:
    for firmware in ("v0", "v1"):
        api = load_api_for_firmware("CTL200", firmware)
        sensor = api.get_command("rtact")
        target = api.get_command("rtset")
        assert sensor.readable and sensor.unit == "Ω"
        assert target.writable and target.unit == sensor.unit
        print(f"{KoheronController.__name__} CTL200 {firmware} · {len(api.commands())} commands")


if __name__ == "__main__":
    main()
