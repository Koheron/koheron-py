import struct

import pytest
from serial_support import QuerySerial

from koheron.controller import (
    KoheronController,
    StatusCacheError,
    StatusCrcError,
    StatusFormatError,
    StatusPayloadError,
)
from koheron.controller.status import crc16_ccitt, parse_status_format


@pytest.mark.parametrize("data,expected", [(b"", 0xFFFF), (b"123456789", 0x29B1)])
def test_crc16_matches_firmware_check_vectors(data, expected):
    assert crc16_ccitt(data) == expected


FMT = """lason B
vlaser f
rtact f
crc16 H
"""


@pytest.mark.parametrize("schema_crc", ["AEFC", "1234", "abcd"])
def test_status_format_accepts_dynamic_firmware_schema_crc(schema_crc):
    assert parse_status_format(FMT + schema_crc + "\n").fields[-1].name == "crc16"


def test_status_format_rejects_non_final_schema_crc():
    with pytest.raises(StatusFormatError, match="Malformed status format"):
        parse_status_format("err I\n1234\ncrc16 H\n")


HELP = """\
model r s
serial r u
version r s
fmtlist r s
stmsk rw x
lason r u
vlaser r f
rtact r f
crc16 r H
errlist r s
"""


def controller(replies):
    replies = {
        "model": "CTL300E",
        "version": "V1.0",
        "serial": "12345",
        "help": HELP,
        "errlist": "STATUS_ERROR",
        **replies,
    }
    uart = QuerySerial(replies)
    return KoheronController(transport=uart.transport, firmware="v1", model="CTL300E"), uart


def delta_frame(mask, values, formats):
    body = b"".join(struct.pack("<" + formats[i], values[i]) for i in sorted(values))
    canonical = struct.pack("<Q", mask) + body
    payload = struct.pack("<Q", mask) + body + struct.pack("<H", crc16_ccitt(canonical))
    return bytes([len(payload)]) + payload


def delta_update(changed, active, changed_values, complete_values, formats):
    body = b"".join(struct.pack("<" + formats[i], changed_values[i]) for i in sorted(changed_values))
    canonical = struct.pack("<Q", active) + b"".join(
        struct.pack("<" + formats[i], complete_values[i]) for i in sorted(complete_values)
    )
    payload = struct.pack("<Q", changed) + body + struct.pack("<H", crc16_ccitt(canonical))
    return bytes([len(payload)]) + payload


@pytest.mark.parametrize("name", ["class", "for", "_hidden", "_"])
def test_invalid_status_alias_raises_format_error_and_next_call_recovers(name):
    ctl, uart = controller({"fmtlist": f"{name} f\ncrc16 H", "stmsk": "1"})

    with pytest.raises(StatusFormatError, match="Invalid status field name"):
        ctl.delta_status()
    assert "%" not in uart.sent_lines

    uart.replies.update({
        "fmtlist": "rtact f\ncrc16 H", "stmsk": "1",
        "%": delta_frame(1, {0: 10000.0}, {0: "f"}),
    })
    assert ctl.delta_status().rtact == pytest.approx(10000.0)
    assert uart.sent_lines[-3:] == ["fmtlist", "stmsk", "%"]


@pytest.mark.parametrize("count,code,message", [
    (65, "B", "at most 64"),
    (64, "I", "255"),
])
def test_unrepresentable_status_schema_is_rejected_before_binary_request(count, code, message):
    fmt = "\n".join(f"field{i} {code}" for i in range(count)) + "\ncrc16 H"
    ctl, uart = controller({"fmtlist": fmt, "stmsk": f"{(1 << count) - 1:x}"})

    with pytest.raises(StatusPayloadError, match=message):
        ctl.delta_status()
    assert "%" not in uart.sent_lines

    uart.replies.update({
        "fmtlist": "rtact f\ncrc16 H", "stmsk": "1",
        "%": delta_frame(1, {0: 10000.0}, {0: "f"}),
    })
    assert ctl.delta_status().rtact == pytest.approx(10000.0)


def test_delta_status_accepts_exact_255_byte_payload():
    codes = ["Q"] * 30 + ["I", "B"]
    formats = dict(enumerate(codes))
    values = {i: i for i in formats}
    mask = (1 << len(codes)) - 1
    fmt = "\n".join(f"field{i} {code}" for i, code in formats.items()) + "\ncrc16 H"
    frame = delta_frame(mask, values, formats)
    assert frame[0] == 255
    ctl, _ = controller({"fmtlist": fmt, "stmsk": f"{mask:x}", "%": frame})

    assert tuple(ctl.delta_status())[:-1] == tuple(values.values())


def test_delta_status_accepts_64_fields_when_selected_payload_fits():
    formats = {i: "I" for i in range(64)}
    values = {i: i for i in range(61)}
    mask = (1 << len(values)) - 1
    fmt = "\n".join(f"field{i} I" for i in formats) + "\ncrc16 H"
    ctl, _ = controller({"fmtlist": fmt, "stmsk": f"{mask:x}", "%": delta_frame(mask, values, formats)})

    assert tuple(ctl.delta_status())[:-1] == tuple(values.values())


def test_delta_status_full_delta_zero_and_uppercase_crc():
    formats = {0: "B", 1: "f", 2: "f"}
    first_values = {0: 1, 1: 2.5, 2: 24.25}
    full = delta_frame(0x7, first_values, formats)
    first_crc = struct.unpack("<H", full[-2:])[0]
    second_values = {**first_values, 2: 25.0}
    delta = delta_update(0x4, 0x7, {2: 25.0}, second_values, formats)
    second_crc = struct.unpack("<H", delta[-2:])[0]
    zero = delta_update(0, 0x7, {}, second_values, formats)
    ctl, uart = controller(
        {
            "fmtlist": FMT,
            "stmsk": "7",
            "%": full,
            f"%{first_crc:04X}": delta,
            f"%{second_crc:04X}": zero,
        }
    )

    first = ctl.delta_status()
    second = ctl.delta_status()
    third = ctl.delta_status()

    assert first.rtact == pytest.approx(24.25)
    assert second.rtact == pytest.approx(25.0)
    assert third == second
    assert uart.sent_lines[-5:] == ["fmtlist", "stmsk", "%", f"%{first_crc:04X}", f"%{second_crc:04X}"]


def test_delta_failure_invalidates_all_metadata_and_resynchronizes():
    formats = {0: "B", 1: "f", 2: "f"}
    full_old = delta_frame(0x7, {0: 1, 1: 2.0, 2: 3.0}, formats)
    bad_new_mask = b"\x0e" + struct.pack("<Q", 0x2) + struct.pack("<fH", 4.0, 0)
    full_new = delta_frame(0x3, {0: 1, 1: 4.0}, formats)
    first_crc = struct.unpack("<H", full_old[-2:])[0]
    ctl, uart = controller({"fmtlist": FMT, "stmsk": "7", "%": full_old})
    ctl.delta_status()
    uart.replies[f"%{first_crc:04X}"] = bad_new_mask
    with pytest.raises(StatusPayloadError):
        ctl.delta_status()
    uart.replies["fmtlist"] = FMT
    uart.replies["stmsk"] = "3"
    uart.replies["%"] = full_new
    recovered = ctl.delta_status()
    assert recovered.vlaser == pytest.approx(4.0)
    assert uart.sent_lines[-3:] == ["fmtlist", "stmsk", "%"]


def test_delta_crc_failure_keeps_metadata_and_resynchronizes_with_full_snapshot():
    formats = {0: "B", 1: "f", 2: "f"}
    full = delta_frame(0x7, {0: 1, 1: 2.0, 2: 3.0}, formats)
    bad = bytearray(delta_update(0x4, 0x7, {2: 9.0}, {0: 1, 1: 2.0, 2: 9.0}, formats))
    bad[-1] ^= 1
    recovered = delta_frame(0x7, {0: 1, 1: 2.0, 2: 9.0}, formats)
    ctl, uart = controller(
        {
            "fmtlist": FMT,
            "stmsk": "7",
            "%": full,
            f"%{struct.unpack('<H', full[-2:])[0]:04X}": bytes(bad),
        }
    )
    ctl.delta_status()
    with pytest.raises(StatusCrcError):
        ctl.delta_status()
    assert ctl._delta_metadata is not None
    assert ctl._delta_cache is None
    assert ctl._delta_crc is None
    uart.replies["%"] = recovered
    assert ctl.delta_status().rtact == pytest.approx(9.0)
    assert uart.sent_lines[-1] == "%"


def test_client_stmsk_write_invalidates_delta():
    formats = {0: "B", 1: "f", 2: "f"}
    full = delta_frame(0x7, {0: 1, 1: 2.0, 2: 3.0}, formats)
    ctl, uart = controller({"fmtlist": FMT, "stmsk": "7", "%": full})
    ctl.delta_status()
    ctl.command("stmsk", "7")
    assert ctl._delta_metadata is None
    assert uart.sent_lines[-1] == "stmsk 7"


def test_delta_rejects_delta_without_cache_and_unsupported_mask():
    ctl, _ = controller({"fmtlist": FMT, "stmsk": "7", "%": b"\x0a" + struct.pack("<QH", 0, 0)})
    with pytest.raises(StatusCacheError):
        ctl.delta_status()
    ctl, _ = controller({"fmtlist": FMT, "stmsk": "8"})
    with pytest.raises(StatusPayloadError):
        ctl.delta_status()
