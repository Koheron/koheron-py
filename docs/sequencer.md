# V1 sequencer programs

The V1 sequencer runs KSEQ programs from the controller's 1,024-byte user-memory
allocation. A program contains at most 63 fixed-size instructions. The final
instruction must be `END`; the compiler appends it when omitted. The source in
[`examples/count_to_five.seq`](../examples/count_to_five.seq) waits one second
between counts and stops after five counts.

## Compile, upload, and inspect

```python
from pathlib import Path
from koheron.controller import KoheronController

source = Path("examples/count_to_five.seq").read_text()
with KoheronController("/dev/ttyUSB0", baudrate=460800, firmware="v1") as ctl:
    image = ctl.compile_sequence(source)              # No memory write
    print(image.instructions, len(image.data))
    ctl.upload_sequence(image, start=True)             # Write, verify, request start
    print(f"{ctl.get('seqstat'):08X}")                  # Current firmware status
```

`KoheronController` captures `fmtlist` and `fmtseq` from the connected board for
both compilation and upload. The image records their CRCs; an image from a
different schema is rejected before transfer. `upload_sequence()` accepts source
text, `SequencerImage`, or raw image bytes. It validates an image, sends `sequ 0`,
writes all 32 memory pages, reads all 32 back, and compares the complete
allocation. Plain upload leaves the sequencer stopped. With `start=True`, it
sends `sequ 1` only after verification and checks that the command was accepted.
The firmware then loads the program asynchronously. The method does not wait for
loading or execution to finish.

Upload needs a direct serial transport with user-memory page access. The Control
server IPC transport can compile against live schemas but cannot upload memory
pages. A failed transfer can leave the sequencer stopped or the allocation
partially written; upload a valid program again before starting it.

`seqstat` is a hexadecimal status word. Its low nibble is the state: `0` stopped,
`1` loading, `2` waiting or running, `3` finished, `4` error. Bit 6 indicates
that the program loaded successfully. Query again after a start request if the
first status still reflects the previous state. `seqerr` gives sequencer error
diagnostics. A start request can succeed even if loading later fails.

```python
status = ctl.get("seqstat")
diagnostics = ctl.get("seqerr")
state = status & 0xF
program_loaded = bool(status & 0x40)
```

On boards that list these commands in firmware help, both reads return integers
decoded from hexadecimal. Use `ctl.get("sequ")` to check the enable state
and `ctl.set("sequ", 0)` to stop execution. Stopping does not reset the last
setpoint. Read back the enable state to confirm the board accepted the change.

For offline compilation, save complete `fmtlist` and `fmtseq` command replies,
including their final four-digit CRC lines:

```python
from pathlib import Path
from koheron.controller import SequencerSchema, compile_sequence, validate_sequence_image

fmtlist = Path("fmtlist.txt").read_text()
fmtseq = Path("fmtseq.txt").read_text()
schema = SequencerSchema.from_responses(fmtlist, fmtseq)
image = compile_sequence(Path("examples/count_to_five.seq").read_text(), schema)
assert validate_sequence_image(image.data, schema) == image
```

These operations raise `SequencerCompileError` for invalid source, schema, or
image. Upload failures raise `SequencerTransferError`.

## Source syntax

Write one instruction or declaration per line. `//`, `#`, and `;` start a
comment. Instruction names, conditions, type names, `CONST`, and `REG` are
case-insensitive. User-defined names are case-sensitive. Blank lines are ignored.

```text
CONST UINT32 interval = 2 * 500
REG UINT32 count r0
SET 0 count
loop: WAIT interval
INCJCC count 5 LT loop
END
```

`CONST TYPE name = expression` declares a compile-time value. Types are
`INT32`, `UINT32`, `FLOAT32`, and `BOOL`. Expressions support arithmetic,
parentheses, `PI`, `E`, and `abs`, `min`, `max`, `ceil`, `floor`, `trunc`, `sqrt`,
`pow`, `exp`, `log`, `log10`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2`,
`sinh`, `cosh`, `tanh`, `asinh`, `acosh`, and `atanh`. Function calls cannot use
keyword arguments. `REG TYPE name rN` gives register `r0` through `r15` a
typed alias. Direct `rN` operands remain untyped. Labels, constants, and register
aliases share a namespace. Constant and register alias names cannot be direct
register spellings. A label may be on its own line or precede an
instruction on the same line.

Integer instruction immediates are unsigned 32-bit decimal or `0x` literals,
or compatible constants. `WAIT` accepts an immediate up to `0x7fffffff` or a
register. Float literals and `FLOAT32` constants are converted to binary32.
There is no implicit conversion between integer and float typed aliases.
Conditions are `EQ`, `NE`, `LT`, `LE`, `GT`, and `GE`. Jump targets may be labels
or instruction indices within the program.

## Instruction forms

In these forms, `r` means a register or typed alias; `n` an unsigned integer
immediate or compatible constant; `x` a float literal or `FLOAT32` constant;
`q` a condition; and `t` a label or instruction index. Operations with several
typed register aliases require compatible types. `RD`, `WR`, and `WRI` use the
captured device schemas.

| Form | Effect |
| --- | --- |
| `NOP`, `END` | Do nothing; terminate the program |
| `WAIT n`, `WAIT r` | Wait on the sequencer timeline |
| `JMP t`, `JCC q t` | Jump unconditionally or when the condition matches |
| `INCJCC r n q t` | Increment an integer counter, compare with `n`, and jump if `q` matches |
| `SET n r`, `FSET x r` | Set an integer/BOOL or FLOAT32 register |
| `MOV r r`, `ADD r r r`, `SUB r r r` | Copy, add, or subtract registers |
| `CMP r r`, `TST r r` | Compare integer values or test their bitwise intersection |
| `AND r r r`, `OR r r r`, `XOR r r r`, `NOT r r` | Bitwise operations |
| `BSET q n r` | OR an integer mask into a register when `q` matches |
| `FADD r r/x r`, `FSUB r r/x r`, `FMUL r r/x r`, `FDIV r r/x r` | Float arithmetic; right operand may be a register or immediate |
| `FCMP r r/x`, `FTOL r r x` | Float comparison or tolerance comparison |
| `FCLAMP r r r r`, `FABS r r`, `FMA r r r r` | Float clamp, absolute value, fused multiply-add |
| `FMIN r r r`, `FMAX r r r`, `FSEL q r r r` | Float minimum/maximum, or conditional selection |
| `RD field r` | Read a `fmtlist` field into a register |
| `WR key r`, `WRI key scalar` | Write a `fmtseq` command from a register or immediate |

`WR` and `WRI` keys must match the live writable-command schema. A full
printable command name is accepted when its first four characters match a schema
key; the four-character key is stored in the image. `WRI` accepts a `FLOAT32`
constant and writes its raw binary32 bit pattern. It does not accept an inline
float literal. `RD` places the field's raw low 32 bits in the register.

`CMP` compares signed 32-bit values. `INCJCC` compares its incremented counter
as signed 32-bit. Float operations interpret register bits as binary32. `WAIT`
uses the previous absolute deadline, so a late step does not restart the delay
from its execution time.

Typed aliases add compile-time checks:

| Forms | Typed register requirement |
| --- | --- |
| `SET`, `BSET` | Destination is `INT32`, `UINT32`, or `BOOL`; `SET` to `BOOL` accepts only `0` or `1` |
| `WAIT`, `INCJCC` | Register is `INT32` or `UINT32` |
| `MOV`, `FSEL` | All typed register operands have the same type |
| `ADD`, `SUB`, `CMP` | All typed operands have the same integer type |
| `AND`, `OR`, `XOR`, `NOT`, `TST` | All typed operands have the same integer or `BOOL` type |
| `FSET`, `FTOL`, and other `F` arithmetic/comparison forms | Typed operands are `FLOAT32` |
| `RD`, `WR`, `WRI` | Raw field and command formats determine how bits are interpreted |

## Registers

Read all 16 sequencer registers with `ctl.get("regs")` or read one with
`ctl.regs(index)`. Python uses integer indices 0 through 15 and unsigned
32-bit words. The SDK handles hexadecimal encoding on the wire.

A write changes live sequencer state. With execution stopped and advanced
write access enabled, use `ctl.set("regs", (index, word))`. The SDK checks
the returned word against the requested value. This does not save settings.
