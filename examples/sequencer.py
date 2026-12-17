"""Compile a V1 sequencer program and optionally upload and start it."""

from pathlib import Path

from koheron.controller import KoheronController

PORT = "/dev/ttyUSB0"
BAUDRATE = 460800
MODEL = "CTL300E"
PROGRAM = Path(__file__).with_name("count_to_five.seq")
UPLOAD = False
START = False


if __name__ == "__main__":
    if START and not UPLOAD:
        raise ValueError("Set UPLOAD = True before starting a program")

    with KoheronController(PORT, baudrate=BAUDRATE, model=MODEL, firmware="v1") as ctl:
        image = ctl.compile_sequence(PROGRAM.read_text(encoding="utf-8"))
        for instruction in image.instructions:
            print(instruction)
        print(f"Image size: {len(image.data)} bytes")

        if UPLOAD:
            ctl.upload_sequence(image, start=START)
            print("Program uploaded and verified")
            if START:
                print("Start request accepted")
