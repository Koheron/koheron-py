"""Public V1 command contracts that need more than a scalar format code."""
import pytest
from serial_support import QuerySerial

from koheron.controller import (
    CommandAccessError,
    CommandValidationError,
    KoheronController,
    TransportError,
    UnknownCommandError,
)
from koheron.repl_edit import editable


def device(model, help_text, replies):
    uart = QuerySerial({
        "IDN?": f"Koheron,{model},12345,V1.2",
        "version": "V1.2",
        "help": help_text,
        "errlist": "CMD_INVALID_ARG",
        **replies,
    })
    return KoheronController(transport=uart.transport, model=model, firmware="v1"), uart


def test_drv800_current_read_and_write_have_distinct_wire_forms():
    ctl, uart = device("DRV800", "ilaser rw f", {
        "ilaser": "1 2 3 4 5 6 7 8", "ilaser 2": "1.25", "ilaser 8 12.5": "12.5", "ilaser 1 0": "0",
    })
    assert ctl.get("ilaser") == tuple(range(1, 9))
    assert ctl.ilaser(2) == 1.25
    ctl.set("ilaser", (8, 12.5))
    assert ctl.set_ilaser(1, 0) == 0
    assert uart.sent_lines[-4:] == ["ilaser", "ilaser 2", "ilaser 8 12.5", "ilaser 1 0"]
    assert not editable(ctl.command_info("ilaser"))


@pytest.mark.parametrize("model, name, invalid", [
    ("DRV800", "ilaser", [2, (0, 1), (9, 1), (1.5, 2), (True, 1), (2, 291), (2, -1), (2, float("nan"))]),
    ("TEC200", "vdrop", [0.3, (0.1,), (0.2, 1.1), (-0.1, 0.3), (0.1, 0.2, 0.3)]),
    ("CTL300E", "ilaser", [(-1, 2), (1, -2), (1, float("inf")), (1, 2, 3)]),
    ("CTL200", "regs", [1, (16, 0), (-1, 0), (0, -1), (0, 2**32), (0, 1.5)]),
])
def test_invalid_writes_are_rejected_before_io(model, name, invalid):
    ctl, uart = device(model, f"{name} rw {'x' if name == 'regs' else 'f'}", {})
    before = uart.sent_lines.copy()
    for value in invalid:
        with pytest.raises(CommandValidationError):
            ctl.set(name, value)
        with pytest.raises(CommandValidationError):
            setattr(ctl, name, value)
    assert uart.sent_lines == before


def test_dual_channel_current_and_voltage_pair():
    ctl, uart = device("CTL300E", "ilaser rw f", {"ilaser 1": "1 0", "ilaser 2 3": "2 3"})
    ctl.set("ilaser", 1)
    ctl.set("ilaser", (2, 3))
    assert ctl.ilaser(2, 3) == (2, 3)
    assert uart.sent_lines[-3:] == ["ilaser 1", "ilaser 2 3", "ilaser 2 3"]
    ctl, uart = device("TEC200", "vdrop rw f", {"vdrop 0.2 0.3": "0.2 0.3"})
    ctl.set("vdrop", (0.2, 0.3))
    assert ctl.set_vdrop(0.2, 0.3) == (0.2, 0.3)
    assert uart.sent_lines[-2:] == ["vdrop 0.2 0.3"] * 2
    assert not editable(ctl.command_info("vdrop"))


def test_register_words_are_hex_even_when_they_contain_only_digits():
    ctl, uart = device("CTL200", "regs rw x", {
        "regs": " ".join(f"{n:08X}" for n in range(1, 17)), "regs A": "00000010",
        "regs F FFFFFFFF": "FFFFFFFF", "regs 0 00000001": "00000001",
    })
    assert ctl.get("regs") == tuple(range(1, 17))
    assert ctl.regs(10) == 16
    ctl.set("regs", (15, 0xFFFFFFFF))
    assert ctl.set_regs(0, 1) == 1
    assert uart.sent_lines[-4:] == ["regs", "regs A", "regs F FFFFFFFF", "regs 0 00000001"]


def test_observations_and_access_restrictions():
    ctl, uart = device("CTL200", "tms r Q\necrc r x\nprofiler r s\nbdid rw u\nmuxon rw u\nusrmode rw u\nregs r x", {
        "tms": "18446744073709551615", "ecrc": "0100", "profiler": "loop  712\ntask max total",
        "bdid": "2", "muxon": "0", "usrmode": "1", "regs": "00000001",
    })
    assert ctl.get("tms") == 2**64 - 1
    assert ctl.get("ecrc") == 256
    assert ctl.get("profiler").splitlines() == ["loop  712", "task max total"]
    assert [ctl.get(k) for k in ("bdid", "muxon", "usrmode")] == [2, 0, 1]
    with pytest.raises(UnknownCommandError):
        ctl.command_info("seqstat")
    with pytest.raises(TransportError):
        ctl.get("regs")
    for name in ("bdid", "muxon", "usrmode", "regs"):
        with pytest.raises(CommandAccessError):
            ctl.set(name, 1)
    assert uart.sent_lines[-1] == "regs"


def test_tec200_preserves_integer_status_fields():
    ctl, _ = device("TEC200", "agstat r", {"agstat": "1 1 3 0 0 1 9007199254740993 0.2 1 2 3 4 5"})
    status = ctl.get("agstat")
    assert status[6] == 9007199254740993
    assert all(type(v) is int for v in status[:7])
    assert all(type(v) is float for v in status[7:])


def test_register_write_checks_the_firmware_reply():
    ctl, uart = device("CTL200", "regs rw x", {"regs 1 00000001": "00000002"})
    with pytest.raises(TransportError, match="readback"):
        ctl.set("regs", (1, 1))
    assert uart.sent_lines.count("regs 1 00000001") == 1


@pytest.mark.parametrize("name,fmt,reply", [
    ("regs", "x", "ZZZZZZZZ " * 16),
    ("tms", "Q", "-1"),
    ("tms", "Q", str(2**64)),
    ("agstat", "", "1 0"),
])
def test_malformed_v1_read(name, fmt, reply):
    ctl, _ = device("TEC200", f"{name} r {fmt}", {name: reply})
    with pytest.raises(TransportError):
        ctl.get(name)


def test_selectors_and_write_shortcuts_do_not_bypass_validation():
    ctl, uart = device("DRV800", "ilaser rw f\nmodgain rw u", {})
    before = uart.sent_lines.copy()
    with pytest.raises(CommandValidationError):
        ctl.set_ilaser(2)
    with pytest.raises(CommandValidationError):
        ctl.ilaser(9)
    with pytest.raises(CommandValidationError):
        ctl.set("modgain", 256)
    assert uart.sent_lines == before


def test_wrong_reply_shape_after_channel_write_is_not_retried():
    ctl, uart = device("DRV800", "ilaser rw f", {"ilaser 2 3": "1 2 3 4 5 6 7 8"})
    with pytest.raises(TransportError):
        ctl.set("ilaser", (2, 3))
    assert uart.sent_lines.count("ilaser 2 3") == 1
