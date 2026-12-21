import binascii
import struct

import pytest
from serial_support import QuerySerial

from koheron.controller import (
    CommandAccessError,
    CommandValidationError,
    ControlServerTransport,
    KoheronController,
    SequencerCompileError,
    SequencerSchema,
    SequencerTransferError,
    UnknownCommandError,
    compile_sequence,
    validate_sequence_image,
)

FMTLIST = """\
err I
tms Q
tact f
ilmon f
crc16 H
1A2B
"""
FMTSEQ = """\
ilas
laso
teco
3C4D
"""
CONTROLLER_REPLIES = {
    "IDN?": "Koheron,CTL300E-2-200,10004,V1.0",
    "version": "V1.0",
    "help": "version r s\nerrlist r s\nfmtlist r s\nfmtseq r s\nsequ rw u",
    "errlist": "SEQU_ERROR",
    "fmtlist": FMTLIST,
    "fmtseq": FMTSEQ,
    "sequ 0": "0",
    "sequ 1": "1",
}


def test_ctl200_sequencer_command_metadata_and_wire_values():
    uart = QuerySerial({
        **CONTROLLER_REPLIES,
        "IDN?": "Koheron,CTL200-2-B-400-HV,4946,V1.2",
        "version": "V1.2",
        "help": CONTROLLER_REPLIES["help"] + "\nseqstat r x\nseqerr r x",
        "seqstat": "000C8E72",
        "seqerr": "10",
        "sequ": "1",
    })
    ctl = KoheronController(transport=uart.transport, firmware="v1", model="CTL200")

    for name in ("seqstat", "seqerr"):
        info = ctl.command_info(name)
        assert info.type == "R" and info.format == "x"
        with pytest.raises(CommandAccessError):
            ctl.set(name, 0)
    assert ctl.get("seqstat") == 0x000C8E72
    assert ctl.get("seqerr") == 0x10
    assert ctl.get("sequ") == 1
    with pytest.raises(CommandValidationError):
        ctl.set("sequ", 2)
    ctl.set("sequ", 0)
    assert uart.sent_lines[-4:] == ["seqstat", "seqerr", "sequ", "sequ 0"]


def test_sequencer_metadata_requires_firmware_support():
    uart = QuerySerial(CONTROLLER_REPLIES)
    ctl = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    assert ctl.command_info("sequ").writable
    for name in ("seqstat", "seqerr", "seqrun", "seqauto"):
        with pytest.raises(UnknownCommandError):
            ctl.command_info(name)


def _damaged_image(source, schema, offset, replacement):
    damaged = bytearray(compile_sequence(source, schema).data)
    damaged[offset : offset + len(replacement)] = replacement
    damaged[8:10] = binascii.crc_hqx(damaged[16:], 0xFFFF).to_bytes(2, "little")
    return bytes(damaged)


def test_schema_and_compiler_emit_valid_kseq_v1_image():
    source = """\
CONST FLOAT32 low = 50.0
CONST FLOAT32 step = 0.1
CONST UINT32 samples = 3000
REG FLOAT32 current r0
REG UINT32 count r1
FSET low current
WR ilaser current
SET 0 count
loop: WAIT 10
FADD current step current
WR ilaser current
INCJCC count samples LT loop
END
"""
    schema = SequencerSchema.from_responses(FMTLIST, FMTSEQ)
    program = compile_sequence(source, schema)

    magic, version, size, count, flags, crc, fmtlist_crc, fmtseq_crc, reserved = struct.unpack(
        "<IBBBBHHHH", program.data[:16]
    )
    assert magic.to_bytes(4, "little") == b"KSEQ"
    assert (version, size, count, flags, reserved) == (1, 16, 8, 0, 0)
    assert (fmtlist_crc, fmtseq_crc) == (0x1A2B, 0x3C4D)
    assert crc == binascii.crc_hqx(program.data[16:], 0xFFFF)
    assert program.instructions == (
        "FSET 50 r0",
        "WR ilas r0",
        "SET 0x00000000 r1",
        "WAIT 10",
        "FADD r0 0.100000001 r0",
        "WR ilas r0",
        "INCJCC r1 3000 LT 3",
        "END",
    )


def test_compiler_accepts_typed_expressions_and_immediate_writes():
    source = """\
CONST UINT32 delay = 2 * 5
CONST FLOAT32 target = cos(0.0) * 25.0
REG FLOAT32 value r4
FSET target value
WR ilaser value
WAIT delay
WRI lason 1
END
"""
    program = compile_sequence(source, FMTLIST, FMTSEQ)
    assert program.instruction_count == 5
    assert program.instructions[0] == "FSET 25 r4"
    assert program.instructions[2] == "WAIT 10"
    assert program.instructions[3] == "WRI laso 0x00000001"


def test_compiler_accepts_typed_min_max_and_abs_expressions():
    source = """\
CONST FLOAT32 low = min(3.0, 1.5)
CONST FLOAT32 high = max(2.0, abs(-4.0))
REG FLOAT32 value r0
FSET low value
FADD value high value
END
"""

    program = compile_sequence(source, FMTLIST, FMTSEQ)

    assert program.instructions == (
        "FSET 1.5 r0",
        "FADD r0 4 r0",
        "END",
    )


def test_four_register_float_instructions_preserve_every_register():
    source = """\
FCLAMP r1 r2 r3 r4
FMA r5 r6 r7 r8
END
"""
    program = compile_sequence(source, FMTLIST, FMTSEQ)
    assert program.instructions == (
        "FCLAMP r1 r2 r3 r4",
        "FMA r5 r6 r7 r8",
        "END",
    )
    assert program.data[16:] == (
        struct.pack("<8BII", 0x36, 0, 1, 2, 3, 4, 0, 0, 0, 0)
        + struct.pack("<8BII", 0x38, 0, 5, 6, 7, 8, 0, 0, 0, 0)
        + struct.pack("<8BII", 0x01, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    )


def test_all_instruction_families_compile_to_valid_images():
    source = """\
NOP
WAIT 1
WAIT r0
FTOL r0 r1 0.1
JMP done
JCC EQ done
INCJCC r0 5 NE done
SET 1 r0
MOV r0 r1
ADD r0 r1 r2
SUB r0 r1 r2
CMP r0 r1
FSET 1.5 r0
FADD r0 r1 r2
FSUB r0 1.5 r2
FMUL r0 r1 r2
FDIV r0 1.5 r2
FCMP r0 r1
FCMP r0 1.5
FCLAMP r0 r1 r2 r3
FABS r0 r1
FMA r0 r1 r2 r3
FMIN r0 r1 r2
FMAX r0 r1 r2
FSEL EQ r0 r1 r2
AND r0 r1 r2
OR r0 r1 r2
XOR r0 r1 r2
NOT r0 r1
TST r0 r1
BSET EQ 1 r0
RD err r0
WR ilas r0
WRI ilas 1
done: END
"""
    schema = SequencerSchema.from_responses(FMTLIST, FMTSEQ)

    image = compile_sequence(source, schema)

    assert image.instruction_count == 35
    assert validate_sequence_image(image.data, schema) == image


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("RD missing r0", "unknown RD field"),
        ("WRI tset 1", "absent from fmtseq"),
        ("REG FLOAT32 x r0\nSET 1 x", "integer or BOOL"),
        ("WAIT 2147483648", "INT32_MAX"),
        ("CONST FLOAT32 x = abs(1.0, 2.0)\nEND", "abs requires exactly one argument"),
        ("CONST FLOAT32 x = min()\nEND", "min requires at least one argument"),
        ("REG FLOAT32 x r0\nBSET EQ 1 x\nEND", "BSET requires an integer or BOOL"),
        ("CONST UINT32 x = pow(2, 3, bogus=123)\nEND", "keyword arguments"),
        ("CONST FLOAT32 x = pow(2)\nEND", "line 1:.*pow"),
        ("REG FLOAT32 x r16\nEND", "line 1: invalid register"),
        ("same: NOP\nCONST UINT32 same = 2\nEND", "duplicate declaration"),
        ("same: NOP\nREG UINT32 same r0\nEND", "duplicate declaration"),
        ("CONST UINT32 r0 = 1\nWAIT r0\nEND", "invalid or duplicate declaration"),
        ("REG UINT32 r0 r1\nSET 1 r0\nEND", "invalid or duplicate declaration"),
    ],
)
def test_compiler_rejects_invalid_source(source, message):
    with pytest.raises(SequencerCompileError, match=message):
        compile_sequence(source, FMTLIST, FMTSEQ)


def test_deep_constant_expression_raises_compile_error_before_transfer():
    source = "CONST FLOAT32 x = " + "+".join(["1"] * 1500) + "\nEND"
    uart = SequencerSerial(CONTROLLER_REPLIES)
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    with pytest.raises(SequencerCompileError, match="line 1:.*too deeply nested"):
        controller.upload_sequence(source, start=True)

    assert "sequ 0" not in uart.sent_lines
    assert "sequ 1" not in uart.sent_lines
    assert not any(line.startswith("memw ") for line in uart.sent_lines)


def test_image_validation_rejects_crc_and_schema_mismatch():
    schema = SequencerSchema.from_responses(FMTLIST, FMTSEQ)
    program = compile_sequence("END", schema)
    damaged = bytearray(program.data)
    damaged[-1] ^= 1
    with pytest.raises(SequencerCompileError, match="CRC mismatch"):
        validate_sequence_image(bytes(damaged))

    other = SequencerSchema.from_responses(FMTLIST.replace("1A2B", "1A2C"), FMTSEQ)
    with pytest.raises(SequencerCompileError, match="schema CRC"):
        validate_sequence_image(program.data, other)


@pytest.mark.parametrize(
    ("source", "offset", "replacement", "message"),
    [
        ("JMP 1\nEND", 18, b"\xfa", "JMP target"),
        ("JCC EQ 1\nEND", 18, b"\xff", "JCC condition"),
        ("SET 1 r0\nEND", 18, b"\x10", "SET register"),
        ("WAIT 1\nEND", 24, b"\x00\x00\x00\x80", "WAIT immediate"),
        ("RD err r0\nEND", 18, b"\xff", "RD field"),
        ("WR ilas r0\nEND", 18, b"zzzz", "WR key"),
        ("NOP\nEND", 17, b"\x01", "NOP flags"),
        ("NOP\nEND", 16, b"\x01", "END precedes"),
    ],
)
def test_image_validation_rejects_semantically_invalid_records(source, offset, replacement, message):
    schema = SequencerSchema.from_responses(FMTLIST, FMTSEQ)
    damaged = _damaged_image(source, schema, offset, replacement)
    with pytest.raises(SequencerCompileError, match=message):
        validate_sequence_image(damaged, schema)


class SequencerSerial(QuerySerial):
    """Reply to the sequencer's binary memory transfers on the serial wire."""

    def __init__(self, replies):
        super().__init__(replies)
        self.memory_pages = {}

    def write(self, payload):
        if not payload.startswith((b"memw ", b"memr ")):
            return super().write(payload)
        operation, argument = payload.split(b" ", 1)
        address, _, data = argument.partition(b" ")
        page = int(address, 16)
        self.sent_lines.append(f"{operation.decode()} {page:X}")
        if operation == b"memw":
            block = data[:-2]
            assert len(block) == 32
            assert binascii.crc_hqx(bytes([page]) + block, 0xFFFF) == int.from_bytes(data[-2:], "little")
            self.memory_pages[page] = block
            body = bytes([0, page]) + struct.pack("<H", binascii.crc_hqx(block, 0xFFFF))
        else:
            body = bytes([0, page]) + self.memory_pages[page]
            body += struct.pack("<H", binascii.crc_hqx(body, 0xFFFF))
        self.payload.extend(bytes([len(body)]) + body)


def test_controller_compiles_uploads_and_verifies_complete_allocation():
    uart = SequencerSerial(CONTROLLER_REPLIES)
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")
    image = controller.upload_sequence("WRI ilaser 50\nEND")

    assert image.instruction_count == 2
    assert uart.memory_pages[0].startswith(b"KSEQ")
    assert b"".join(uart.memory_pages[page] for page in range(32))[: len(image.data)] == image.data
    assert uart.sent_lines.count("fmtlist") == 1
    assert uart.sent_lines.count("fmtseq") == 1
    assert uart.sent_lines[-1] == "memr 1F"


def test_upload_rejects_invalid_precompiled_image_before_stopping():
    schema = SequencerSchema.from_responses(FMTLIST, FMTSEQ)
    damaged = _damaged_image("JMP 1\nEND", schema, 18, b"\xfa")
    uart = SequencerSerial(CONTROLLER_REPLIES)
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    with pytest.raises(SequencerCompileError, match="JMP target"):
        controller.upload_sequence(damaged)
    assert "sequ 0" not in uart.sent_lines


def test_upload_checks_memory_page_capability_before_stopping():
    assert ControlServerTransport.supports_memory_pages is False
    uart = QuerySerial(CONTROLLER_REPLIES)
    uart.transport.supports_memory_pages = False
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    with pytest.raises(SequencerTransferError, match="requires a transport with user-memory page access"):
        controller.upload_sequence("END")
    assert "sequ 0" not in uart.sent_lines


def test_upload_stops_if_stop_command_is_rejected():
    uart = SequencerSerial({**CONTROLLER_REPLIES, "sequ 0": "1"})
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    with pytest.raises(SequencerTransferError, match="stop was not accepted"):
        controller.upload_sequence("END")
    assert uart.sent_lines[-1] == "sequ 0"


def test_upload_reports_rejected_start_after_verification():
    uart = SequencerSerial({**CONTROLLER_REPLIES, "sequ 1": "0"})
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    with pytest.raises(SequencerTransferError, match="start was not accepted"):
        controller.upload_sequence("END", start=True)
    assert uart.sent_lines[-1] == "sequ 1"
    assert uart.memory_pages[0].startswith(b"KSEQ")


def test_upload_sends_start_only_after_complete_readback():
    uart = SequencerSerial(CONTROLLER_REPLIES)
    controller = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    controller.upload_sequence("END", start=True)
    assert uart.sent_lines[-2:] == ["memr 1F", "sequ 1"]
