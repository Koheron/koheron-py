import runpy
import struct
from pathlib import Path

import pytest
from serial_support import QuerySerial

from koheron.controller import KoheronController
from koheron.controller.status import crc16_ccitt

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
sweep = runpy.run_path(str(EXAMPLES / "ctl200_liv.py"))["sweep"]


class SweepSerial(QuerySerial):
    def __init__(self):
        self.values = dict.fromkeys("lason ilaser lmodgain tmodgain iphd vlaser err".split(), "0")
        self.values.update(tprot="1", tact="25", tmin="16", tmax="34", ilmax="150")
        self.values.update({
            "IDN?": "Koheron,CTL200,4946,V1.1", "version": "V1.1", "errlist": "ERROR",
            "help": "ilaser rw f\nlason rw u\nfmtlist r s\nstmsk rw x\ntprot r u\ntmin r f\ntmax r f\n"
                    "ilmax r f\nlmodgain r f\ntmodgain r f",
            "fmtlist": "err I\nlason B\nilaser f\ntact f\nvlaser f\niphd f\ncrc16 H",
            "stmsk": "3F",
        })
        super().__init__(self.values)

    def reply(self, line):
        if not line.startswith("%"):
            name, _, value = line.partition(" ")
            if value and name in ("ilaser", "lason"):
                self.values[name] = value
                return value
            return super().reply(line)
        v = self.values
        frame = struct.pack("<QIBffff", 0x3F, int(v["err"]), int(v["lason"]), float(v["ilaser"]),
                            float(v["tact"]), float(v["vlaser"]), float(v["iphd"]))
        return bytes([len(frame) + 2]) + frame + struct.pack("<H", crc16_ccitt(frame))


@pytest.fixture
def board(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    wire = SweepSerial()
    with KoheronController(transport=wire.transport, model="CTL200", firmware="v1") as ctl:
        yield ctl, wire


def test_single_operating_point(board, monkeypatch):
    ctl, wire = board

    def settle(_):
        if wire.values["lason"] == "1" and wire.values["ilaser"] == "20":
            wire.values.update(vlaser="1.89", iphd="0.032")

    monkeypatch.setattr("time.sleep", settle)
    dark, point = sweep(ctl, [20])
    assert dark.iphd == 0
    assert (point.ilaser, point.vlaser, point.iphd) == pytest.approx((20, 1.89, 0.032))
    assert ctl.get("lason") == ctl.get("ilaser") == 0


def test_ambient_sweep(board):
    ctl, wire = board
    rows = sweep(ctl, range(5, 11, 5))
    assert [row.ilaser for row in rows] == [0, 5, 10]
    assert [line for line in wire.sent_lines if " " in line] == [
        "lason 1", "ilaser 5", "ilaser 10", "lason 0", "ilaser 0"
    ]


@pytest.mark.parametrize("name,value", [
    ("ilmax", "151"), ("ilmax", "9"), ("tmax", "40"), ("tact", "36"),
    ("tprot", "0"), ("lmodgain", "1"), ("err", "1"),
])
def test_preflight_leaves_outputs_alone(board, name, value):
    ctl, wire = board
    wire.values[name] = value
    with pytest.raises((RuntimeError, ValueError)):
        sweep(ctl, range(5, 11, 5))
    assert "lason 1" not in wire.sent_lines


def test_drift_stops_before_next_step(board, monkeypatch):
    ctl, wire = board

    def warm_up(_):
        if wire.values["lason"] == "1":
            wire.values["tact"] = "25.6"

    monkeypatch.setattr("time.sleep", warm_up)
    with pytest.raises(RuntimeError, match="temperature"):
        sweep(ctl, range(5, 11, 5))
    assert "ilaser 5" in wire.sent_lines and "ilaser 10" not in wire.sent_lines
    assert wire.sent_lines[-4:] == ["lason 0", "ilaser 0", "lason", "ilaser"]


def test_plot_subtracts_dark_current(tmp_path, monkeypatch):
    pytest.importorskip("matplotlib").use("Agg")
    import matplotlib.pyplot as plt

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plt, "show", lambda: None)
    path = tmp_path / "liv.csv"
    path.write_text("setpoint_ma,voltage_v,photodiode_ma,temperature_c\n0,0,0.01,25\n5,1.7,0.03,25\n")
    result = runpy.run_path(str(EXAMPLES / "plot_liv.py"))
    light, voltage = result["fig"].axes
    plt.close(result["fig"])
    assert light.lines[0].get_ydata() == pytest.approx([0, 0.02])
    assert list(voltage.lines[0].get_xdata()) == [5]
