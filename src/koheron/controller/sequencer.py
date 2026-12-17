"""Compiler and image validator for the firmware KSEQ v1 sequencer."""
from __future__ import annotations

import ast
import binascii
import math
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass

from .errors import SequencerCompileError

OPCODES = {
    "NOP": 0x00,
    "END": 0x01,
    "WAIT": 0x02,
    "FTOL": 0x03,
    "JMP": 0x10,
    "JCC": 0x11,
    "INCJCC": 0x12,
    "SET": 0x20,
    "MOV": 0x21,
    "ADD": 0x22,
    "SUB": 0x23,
    "CMP": 0x24,
    "FSET": 0x30,
    "FADD": 0x31,
    "FSUB": 0x32,
    "FMUL": 0x33,
    "FDIV": 0x34,
    "FCMP": 0x35,
    "FCLAMP": 0x36,
    "FABS": 0x37,
    "FMA": 0x38,
    "FMIN": 0x39,
    "FMAX": 0x3A,
    "FSEL": 0x3B,
    "AND": 0x40,
    "OR": 0x41,
    "XOR": 0x42,
    "NOT": 0x43,
    "TST": 0x44,
    "BSET": 0x45,
    "RD": 0x50,
    "WR": 0x51,
    "WRI": 0x52,
}
OPCODE_NAMES = {value: name for name, value in OPCODES.items()}
_REGISTER_OPERANDS = {
    "MOV": 2, "NOT": 2, "CMP": 2, "TST": 2, "FABS": 2,
    "ADD": 3, "SUB": 3, "AND": 3, "OR": 3, "XOR": 3, "FMIN": 3, "FMAX": 3,
    "FCLAMP": 4, "FMA": 4,
}
CONDITIONS = {"EQ": 0, "NE": 1, "LT": 2, "LE": 3, "GT": 4, "GE": 5}
CONDITION_NAMES = {value: name for name, value in CONDITIONS.items()}
TYPE_NAMES = {"INT32", "UINT32", "FLOAT32", "BOOL"}
FIELD_SIZES = {"B": 1, "H": 2, "I": 4, "Q": 8, "f": 4, "u": 4, "i": 4}
LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REGISTER_RE = re.compile(r"^r(?:[0-9]|1[0-5])$")
CRC_RE = re.compile(r"^[0-9A-Fa-f]{4}$")
FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s+([BHIQfui])$")
KEY_RE = re.compile(r"^[\x21-\x7e]{1,4}$")
SOURCE_KEY_RE = re.compile(r"^[\x21-\x7e]+$")
_Number = int | float
_FLOAT_FUNCTIONS: dict[str, Callable[..., float]] = {
    "acos": math.acos,
    "acosh": math.acosh,
    "asin": math.asin,
    "asinh": math.asinh,
    "atan": math.atan,
    "atanh": math.atanh,
    "atan2": math.atan2,
    "cos": math.cos,
    "cosh": math.cosh,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "sin": math.sin,
    "sinh": math.sinh,
    "sqrt": math.sqrt,
    "tan": math.tan,
    "tanh": math.tanh,
    "pow": math.pow,
}
_INTEGER_FUNCTIONS: dict[str, Callable[..., int]] = {
    "ceil": math.ceil,
    "floor": math.floor,
    "trunc": math.trunc,
}
_CONSTANT_NAMES: dict[str, _Number] = {"PI": math.pi, "E": math.e}
_MAGIC = 0x5145534B
_HEADER = struct.Struct("<IBBBBHHHH")
_RECORD = struct.Struct("<8BII")


@dataclass(frozen=True)
class SequencerSchema:
    """Live field and writable-command schemas captured from a controller."""

    fields: tuple[tuple[str, str], ...]
    commands: tuple[str, ...]
    fmtlist_crc: int
    fmtseq_crc: int

    @property
    def field_ids(self) -> dict[str, int]:
        return {name: index for index, (name, _) in enumerate(self.fields)}

    @classmethod
    def from_responses(cls, fmtlist: str, fmtseq: str) -> "SequencerSchema":
        try:
            field_lines, fmtlist_crc = _schema_lines(fmtlist, "fmtlist")
            command_lines, fmtseq_crc = _schema_lines(fmtseq, "fmtseq")
            fields: list[tuple[str, str]] = []
            seen_fields: set[str] = set()
            for line in field_lines:
                match = FIELD_RE.fullmatch(line)
                if match is None:
                    raise ValueError(f"fmtlist: malformed field descriptor {line!r}")
                name, format_code = match.groups()
                if name in seen_fields:
                    raise ValueError(f"fmtlist: duplicate field alias {name!r}")
                seen_fields.add(name)
                fields.append((name, format_code))
            if not fields:
                raise ValueError("fmtlist: empty field schema")
            commands: list[str] = []
            seen_commands: set[str] = set()
            for key in command_lines:
                if not key.isascii() or KEY_RE.fullmatch(key) is None:
                    raise ValueError(f"fmtseq: malformed command key {key!r}")
                if key in seen_commands:
                    raise ValueError(f"fmtseq: duplicate command key {key!r}")
                seen_commands.add(key)
                commands.append(key)
            return cls(tuple(fields), tuple(commands), fmtlist_crc, fmtseq_crc)
        except (TypeError, ValueError) as exc:
            raise SequencerCompileError(str(exc)) from None


@dataclass(frozen=True)
class SequencerImage:
    """Validated KSEQ v1 image and decoded instructions."""

    data: bytes
    instruction_count: int
    program_crc: int
    fmtlist_crc: int
    fmtseq_crc: int
    instructions: tuple[str, ...]

    def __bytes__(self) -> bytes:
        return self.data


def _schema_lines(response: str, name: str) -> tuple[list[str], int]:
    lines = [line.strip() for line in response.splitlines() if line.strip()]
    if not lines or CRC_RE.fullmatch(lines[-1]) is None:
        raise ValueError(f"{name}: missing final four-digit CRC")
    if any(CRC_RE.fullmatch(line) for line in lines[:-1]):
        raise ValueError(f"{name}: duplicate or non-final CRC line")
    return lines[:-1], int(lines[-1], 16)


def _source_line(line: str) -> str:
    return re.split(r"//|;|#", line, maxsplit=1)[0].strip()


def _constant_value(node: ast.AST, constants: dict[str, tuple[str, _Number]]) -> _Number:
    if isinstance(node, ast.Expression):
        return _constant_value(node.body, constants)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in constants:
            return constants[node.id][1]
        if node.id in _CONSTANT_NAMES:
            return _CONSTANT_NAMES[node.id]
        raise ValueError(f"unknown constant {node.id!r}")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _constant_value(node.operand, constants)
        return +value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp):
        left = _constant_value(node.left, constants)
        right = _constant_value(node.right, constants)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Mod):
            return left % right
        if isinstance(node.op, ast.Pow):
            return left**right
        if isinstance(node.op, ast.LShift):
            if (
                isinstance(left, bool)
                or not isinstance(left, int)
                or isinstance(right, bool)
                or not isinstance(right, int)
                or left < 0
            ):
                raise ValueError("shift operands must be non-negative integers")
            if not 0 <= right <= 31:
                raise ValueError("shift count must be between 0 and 31")
            return left << right
        raise ValueError("unsupported constant-expression operator")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.keywords:
            raise ValueError("constant-expression functions do not accept keyword arguments")
        name = node.func.id
        args = [_constant_value(arg, constants) for arg in node.args]
        if name in _FLOAT_FUNCTIONS:
            return _FLOAT_FUNCTIONS[name](*args)
        if name in _INTEGER_FUNCTIONS:
            return _INTEGER_FUNCTIONS[name](*args)
        if name == "abs":
            if len(args) != 1:
                raise ValueError("abs requires exactly one argument")
            return abs(args[0])
        if name == "min":
            if not args:
                raise ValueError("min requires at least one argument")
            return min(args)
        if name == "max":
            if not args:
                raise ValueError("max requires at least one argument")
            return max(args)
        raise ValueError(f"unsupported constant-expression function {name!r}")
    raise ValueError("unsupported constant expression")


def _typed_constant(type_name: str, value: _Number, name: str) -> _Number:
    if type_name == "BOOL":
        if value not in (0, 1, False, True):
            raise ValueError(f"constant {name!r} is not boolean")
        return bool(value)
    if type_name in {"INT32", "UINT32"}:
        if isinstance(value, bool) or not float(value).is_integer():
            raise ValueError(f"constant {name!r} is not an integer")
        integer = int(value)
        low, high = (-0x80000000, 0x7FFFFFFF) if type_name == "INT32" else (0, 0xFFFFFFFF)
        if not low <= integer <= high:
            raise ValueError(f"constant {name!r} is outside {type_name} range")
        return integer
    if type_name == "FLOAT32":
        number = float(value)
        struct.pack("<f", number)
        return number
    raise ValueError(f"unknown constant type {type_name!r}")


class _Compiler:
    def __init__(self, source: str, schema: SequencerSchema) -> None:
        self.source = source
        self.schema = schema
        self.constants: dict[str, tuple[str, _Number]] = {}
        self.registers: dict[str, tuple[str, int]] = {}
        self.lines: list[tuple[int, list[str]]] = []
        self.labels: dict[str, int] = {}

    def compile(self) -> bytes:
        self._parse()
        records: list[bytes] = []
        ended = False
        for line_number, tokens in self.lines:
            try:
                opcode = tokens[0].upper()
                args = tokens[1:]
                if ended:
                    raise ValueError("instruction after END")
                if opcode not in OPCODES:
                    raise ValueError(f"unknown opcode {opcode}")
                self._check_types(opcode, args)
                record = self._compile_instruction(opcode, args)
                records.append(record)
                ended = opcode == "END"
            except (KeyError, OverflowError, struct.error, ValueError) as exc:
                raise SequencerCompileError(f"line {line_number}: {exc}") from None
        if not ended:
            records.append(_record(OPCODES["END"]))
        if not 1 <= len(records) <= 63:
            raise SequencerCompileError("program must contain 1..63 records including END")
        self._validate_targets(records)
        body = b"".join(records)
        crc = binascii.crc_hqx(body, 0xFFFF)
        return _HEADER.pack(
            _MAGIC,
            1,
            16,
            len(records),
            0,
            crc,
            self.schema.fmtlist_crc,
            self.schema.fmtseq_crc,
            0,
        ) + body

    def _parse(self) -> None:
        for number, raw in enumerate(self.source.splitlines(), 1):
            line = _source_line(raw)
            if not line:
                continue
            tokens = line.split()
            declaration = tokens[0].upper()
            if declaration == "CONST":
                self._parse_constant(number, line, tokens)
                continue
            if declaration == "REG":
                self._parse_register(number, tokens)
                continue
            if ":" in line:
                label, rest = line.split(":", 1)
                label = label.strip()
                if LABEL_RE.fullmatch(label) is None or label in self.labels:
                    raise SequencerCompileError(f"line {number}: invalid or duplicate label {label!r}")
                if label in self.constants or label in self.registers:
                    raise SequencerCompileError(f"line {number}: label {label!r} conflicts with a declaration")
                self.labels[label] = len(self.lines)
                line = rest.strip()
                if not line:
                    continue
                tokens = line.split()
            self.lines.append((number, tokens))

    def _parse_constant(self, number: int, line: str, tokens: list[str]) -> None:
        if len(tokens) < 5 or tokens[1].upper() not in TYPE_NAMES or tokens[3] != "=":
            raise SequencerCompileError(f"line {number}: expected CONST TYPE name = expression")
        type_name = tokens[1].upper()
        name = tokens[2]
        if (
            LABEL_RE.fullmatch(name) is None
            or REGISTER_RE.fullmatch(name) is not None
            or name in self.constants
            or name in self.registers
            or name in self.labels
        ):
            raise SequencerCompileError(f"line {number}: invalid or duplicate declaration {name!r}")
        try:
            expression = ast.parse(line.split("=", 1)[1].strip(), mode="eval")
            value = _constant_value(expression, self.constants)
            self.constants[name] = (type_name, _typed_constant(type_name, value, name))
        except RecursionError:
            raise SequencerCompileError(f"line {number}: constant expression is too deeply nested") from None
        except (OverflowError, SyntaxError, TypeError, ValueError, ZeroDivisionError) as exc:
            raise SequencerCompileError(f"line {number}: {exc}") from None

    def _parse_register(self, number: int, tokens: list[str]) -> None:
        if len(tokens) != 4 or tokens[1].upper() not in TYPE_NAMES:
            raise SequencerCompileError(f"line {number}: expected REG TYPE name register")
        type_name = tokens[1].upper()
        name = tokens[2]
        if (
            LABEL_RE.fullmatch(name) is None
            or REGISTER_RE.fullmatch(name) is not None
            or name in self.constants
            or name in self.registers
            or name in self.labels
        ):
            raise SequencerCompileError(f"line {number}: invalid or duplicate declaration {name!r}")
        try:
            self.registers[name] = (type_name, self._register(tokens[3]))
        except ValueError as exc:
            raise SequencerCompileError(f"line {number}: {exc}") from None

    def _register(self, token: str) -> int:
        if token in self.registers:
            return self.registers[token][1]
        if REGISTER_RE.fullmatch(token) is None:
            raise ValueError(f"invalid register {token!r}")
        return int(token[1:])

    def _is_register(self, token: str) -> bool:
        return token in self.registers or REGISTER_RE.fullmatch(token) is not None

    def _u32(self, token: str) -> int:
        item = self.constants.get(token)
        value = item[1] if item is not None else int(token, 0)
        if item is not None and item[0] not in {"INT32", "UINT32"}:
            raise ValueError(f"{token!r} is not an integer constant")
        integer = int(value)
        if not 0 <= integer <= 0xFFFFFFFF:
            raise ValueError(f"value out of uint32 range: {token}")
        return integer

    def _float(self, token: str) -> float:
        item = self.constants.get(token)
        if item is not None and item[0] != "FLOAT32":
            raise ValueError(f"{token!r} is not a FLOAT32 constant")
        return float(item[1] if item is not None else token)

    def _float_bits(self, token: str) -> int:
        return struct.unpack("<I", struct.pack("<f", self._float(token)))[0]

    def _wri(self, token: str) -> int:
        item = self.constants.get(token)
        return self._float_bits(token) if item is not None and item[0] == "FLOAT32" else self._u32(token)

    def _target(self, token: str) -> int:
        value = self.labels[token] if token in self.labels else int(token, 0)
        if not 0 <= value < 63:
            raise ValueError(f"invalid target {token}")
        return value

    def _check_types(self, opcode: str, args: list[str]) -> None:
        def typed(values: list[str]) -> list[str]:
            return [self.registers[value][0] for value in values if value in self.registers]

        if opcode == "SET" and len(args) == 2 and args[1] in self.registers:
            if self.registers[args[1]][0] not in {"INT32", "UINT32", "BOOL"}:
                raise ValueError("SET requires an integer or BOOL destination")
            return
        if opcode == "FSET" and len(args) == 2 and args[1] in self.registers:
            if self.registers[args[1]][0] != "FLOAT32":
                raise ValueError("FSET requires a FLOAT32 destination")
            return
        if opcode == "WAIT" and len(args) == 1 and args[0] in self.registers:
            if self.registers[args[0]][0] not in {"INT32", "UINT32"}:
                raise ValueError("WAIT requires an integer register")
            return
        if opcode == "INCJCC" and len(args) == 4 and args[0] in self.registers:
            if self.registers[args[0]][0] not in {"INT32", "UINT32"}:
                raise ValueError("INCJCC requires an integer counter")
            return
        if opcode == "BSET" and len(args) == 3 and args[2] in self.registers:
            if self.registers[args[2]][0] not in {"INT32", "UINT32", "BOOL"}:
                raise ValueError("BSET requires an integer or BOOL destination")
            return
        if opcode == "MOV":
            types = typed(args)
            if len(set(types)) > 1:
                raise ValueError("MOV operands have incompatible register types")
            return
        if opcode == "FSEL":
            types = typed(args[1:])
            if len(set(types)) > 1:
                raise ValueError("FSEL operands have incompatible register types")
            return
        float_ops = {"FADD", "FSUB", "FMUL", "FDIV", "FCMP", "FCLAMP", "FABS", "FMA", "FMIN", "FMAX", "FTOL"}
        integer_ops = {"ADD", "SUB", "CMP"}
        bitwise_ops = {"AND", "OR", "XOR", "NOT", "TST"}
        types = typed(args)
        if opcode in float_ops and any(item != "FLOAT32" for item in types):
            raise ValueError(f"{opcode} requires FLOAT32 registers")
        if opcode in integer_ops and any(item not in {"INT32", "UINT32"} for item in types):
            raise ValueError(f"{opcode} requires integer registers")
        if opcode in bitwise_ops and any(item not in {"INT32", "UINT32", "BOOL"} for item in types):
            raise ValueError(f"{opcode} requires integer or BOOL registers")
        if opcode in float_ops | integer_ops | bitwise_ops and len(set(types)) > 1:
            raise ValueError(f"{opcode} operands have incompatible register types")

    def _compile_instruction(self, opcode: str, args: list[str]) -> bytes:
        def require(count: int) -> None:
            if len(args) != count:
                raise ValueError(f"{opcode} expects {count} operands")

        code = OPCODES[opcode]
        if opcode in {"NOP", "END"}:
            require(0)
            return _record(code)
        if opcode == "WAIT":
            require(1)
            if self._is_register(args[0]):
                return _record(code, flags=1, a=self._register(args[0]))
            delay = self._u32(args[0])
            if delay > 0x7FFFFFFF:
                raise ValueError("WAIT exceeds INT32_MAX")
            return _record(code, value=delay)
        if opcode == "JMP":
            require(1)
            return _record(code, a=self._target(args[0]))
        if opcode == "JCC":
            require(2)
            return _record(code, a=CONDITIONS[args[0].upper()], b=self._target(args[1]))
        if opcode == "FTOL":
            require(3)
            return _record(code, a=self._register(args[0]), b=self._register(args[1]), value=self._float_bits(args[2]))
        if opcode == "INCJCC":
            require(4)
            return _record(
                code,
                a=self._register(args[0]),
                b=CONDITIONS[args[2].upper()],
                c=self._target(args[3]),
                value=self._u32(args[1]),
            )
        if opcode == "SET":
            require(2)
            value = self._u32(args[0])
            if args[1] in self.registers and self.registers[args[1]][0] == "BOOL" and value not in {0, 1}:
                raise ValueError("SET BOOL destination requires 0 or 1")
            return _record(code, a=self._register(args[1]), value=value)
        if opcode == "FSET":
            require(2)
            return _record(code, a=self._register(args[1]), value=self._float_bits(args[0]))
        if opcode in _REGISTER_OPERANDS:
            require(_REGISTER_OPERANDS[opcode])
            return _record(code, **dict(zip("abcd", (self._register(arg) for arg in args))))
        if opcode == "FCMP":
            require(2)
            if self._is_register(args[1]):
                return _record(code, a=self._register(args[0]), b=self._register(args[1]))
            return _record(code, flags=1, a=self._register(args[0]), value=self._float_bits(args[1]))
        if opcode in {"FADD", "FSUB", "FMUL", "FDIV"}:
            require(3)
            if self._is_register(args[1]):
                return _record(code, a=self._register(args[0]), b=self._register(args[1]), c=self._register(args[2]))
            return _record(
                code,
                flags=1,
                a=self._register(args[0]),
                c=self._register(args[2]),
                value=self._float_bits(args[1]),
            )
        if opcode == "FSEL":
            require(4)
            return _record(
                code,
                a=CONDITIONS[args[0].upper()],
                b=self._register(args[1]),
                c=self._register(args[2]),
                d=self._register(args[3]),
            )
        if opcode == "BSET":
            require(3)
            return _record(code, a=CONDITIONS[args[0].upper()], b=self._register(args[2]), value=self._u32(args[1]))
        if opcode == "RD":
            require(2)
            field_ids = self.schema.field_ids
            if args[0] not in field_ids:
                raise ValueError(f"unknown RD field alias {args[0]!r}")
            return _record(code, a=field_ids[args[0]], b=self._register(args[1]))
        if opcode in {"WR", "WRI"}:
            require(2)
            source_key = args[0]
            if not source_key.isascii() or SOURCE_KEY_RE.fullmatch(source_key) is None:
                raise ValueError("command key must contain printable ASCII bytes")
            key = source_key[:4]
            if source_key not in self.schema.commands and key not in self.schema.commands:
                raise ValueError(f"{opcode} key {source_key!r} is absent from fmtseq")
            encoded = key.encode().ljust(4, b"\0")
            value = self._register(args[1]) if opcode == "WR" else self._wri(args[1])
            return _record(code, a=encoded[0], b=encoded[1], c=encoded[2], d=encoded[3], value=value)
        raise ValueError(f"unsupported opcode {opcode}")

    @staticmethod
    def _validate_targets(records: list[bytes]) -> None:
        for record in records:
            opcode, _, a, b, c, *_ = _RECORD.unpack(record)
            target = a if opcode == OPCODES["JMP"] else b if opcode == OPCODES["JCC"] else c
            if opcode in {OPCODES["JMP"], OPCODES["JCC"], OPCODES["INCJCC"]} and target >= len(records):
                raise SequencerCompileError("jump target is outside the program")


def _record(opcode: int, flags: int = 0, a: int = 0, b: int = 0, c: int = 0, d: int = 0, value: int = 0) -> bytes:
    return _RECORD.pack(opcode, flags, a, b, c, d, 0, 0, value, 0)


def compile_sequence(source: str, fmtlist: str | SequencerSchema, fmtseq: str | None = None) -> SequencerImage:
    """Compile native KSEQ source against captured or parsed live schemas."""
    if isinstance(fmtlist, SequencerSchema):
        if fmtseq is not None:
            raise SequencerCompileError("fmtseq must be omitted when a SequencerSchema is supplied")
        schema = fmtlist
    else:
        if fmtseq is None:
            raise SequencerCompileError("fmtseq is required with a fmtlist response")
        schema = SequencerSchema.from_responses(fmtlist, fmtseq)
    image = _Compiler(source, schema).compile()
    return validate_sequence_image(image, schema)


def validate_sequence_image(image: bytes, schema: SequencerSchema | None = None) -> SequencerImage:
    """Validate an image header, program CRC, records, and optional schemas."""
    try:
        if len(image) < _HEADER.size:
            raise ValueError("image is shorter than the KSEQ header")
        magic, version, size, count, flags, crc, fmtlist_crc, fmtseq_crc, reserved = _HEADER.unpack_from(image)
        if magic != _MAGIC or version != 1 or size != 16 or flags != 0 or reserved != 0:
            raise ValueError("invalid or unsupported KSEQ header")
        if not 1 <= count <= 63:
            raise ValueError("instruction count is outside 1..63")
        expected_size = _HEADER.size + count * _RECORD.size
        if len(image) != expected_size:
            raise ValueError(f"image length is {len(image)} bytes; expected {expected_size}")
        body = image[_HEADER.size:]
        actual_crc = binascii.crc_hqx(body, 0xFFFF)
        if actual_crc != crc:
            raise ValueError(f"program CRC mismatch: header {crc:04x}, calculated {actual_crc:04x}")
        if schema is not None and (fmtlist_crc != schema.fmtlist_crc or fmtseq_crc != schema.fmtseq_crc):
            raise ValueError("image schema CRC does not match the supplied schemas")
        records = [body[index : index + _RECORD.size] for index in range(0, len(body), _RECORD.size)]
        if records[-1][0] != OPCODES["END"]:
            raise ValueError("final instruction is not END")
        for index, record in enumerate(records):
            _validate_instruction(record, index, count, schema)
        instructions = tuple(_decode_instruction(record, schema) for record in records)
        return SequencerImage(bytes(image), count, crc, fmtlist_crc, fmtseq_crc, instructions)
    except (IndexError, struct.error, ValueError) as exc:
        raise SequencerCompileError(str(exc)) from None


def _validate_instruction(raw: bytes, index: int, count: int, schema: SequencerSchema | None) -> None:
    opcode, flags, a, b, c, d, reserved0, reserved1, value, reserved2 = _RECORD.unpack(raw)
    name = OPCODE_NAMES.get(opcode)

    def require(valid: bool, reason: str) -> None:
        if not valid:
            raise ValueError(f"instruction {index}: {reason}")

    require(name is not None, f"unknown opcode 0x{opcode:02x}")
    require(not (reserved0 or reserved1 or reserved2), "non-zero reserved field")
    require(flags in ({0, 1} if name in {"WAIT", "FCMP", "FADD", "FSUB", "FMUL", "FDIV"} else {0}),
            f"invalid {name} flags")

    def registers(*numbers: int) -> bool:
        return all(number < 16 for number in numbers)

    def condition(number: int) -> bool:
        return number in CONDITION_NAMES

    if name in {"NOP", "END"}:
        require((a, b, c, d, value) == (0, 0, 0, 0, 0), f"invalid {name} fields")
        if name == "END":
            require(index == count - 1, "END precedes the final instruction")
    elif name == "WAIT":
        if flags == 0:
            require((a, b, c, d) == (0, 0, 0, 0) and value <= 0x7FFFFFFF,
                    "invalid WAIT immediate or fields")
        else:
            require(registers(a) and (b, c, d, value) == (0, 0, 0, 0), "invalid WAIT register or fields")
    elif name == "FTOL":
        require(registers(a, b) and (c, d) == (0, 0), "invalid FTOL registers or fields")
    elif name == "JMP":
        require(
            a < count and (b, c, d, value) == (0, 0, 0, 0),
            "JMP target is outside the program or fields are non-zero",
        )
    elif name == "JCC":
        require(condition(a) and b < count and (c, d, value) == (0, 0, 0),
                "invalid JCC condition, target, or fields")
    elif name == "INCJCC":
        require(registers(a) and condition(b) and c < count and d == 0,
                "invalid INCJCC register, condition, target, or fields")
    elif name in {"SET", "FSET"}:
        require(registers(a) and (b, c, d) == (0, 0, 0), f"invalid {name} register or fields")
    elif name in _REGISTER_OPERANDS:
        operand_count = _REGISTER_OPERANDS[name]
        numbers = (a, b, c, d)
        require(registers(*numbers[:operand_count]) and not any(numbers[operand_count:]) and value == 0,
                f"invalid {name} registers or fields")
    elif name == "FCMP":
        require(registers(a) and (c, d) == (0, 0) and
                (registers(b) and value == 0 if flags == 0 else b == 0),
                "invalid FCMP registers or fields")
    elif name in {"FADD", "FSUB", "FMUL", "FDIV"}:
        require(registers(a, c) and d == 0 and (registers(b) and value == 0 if flags == 0 else b == 0),
                f"invalid {name} registers or fields")
    elif name == "FSEL":
        require(condition(a) and registers(b, c, d) and value == 0, "invalid FSEL condition, registers, or fields")
    elif name == "BSET":
        require(condition(a) and registers(b) and (c, d) == (0, 0), "invalid BSET condition, register, or fields")
    elif name == "RD":
        require(registers(b) and (c, d, value) == (0, 0, 0) and (schema is None or a < len(schema.fields)),
                "invalid RD field, register, or fields")
    elif name in {"WR", "WRI"}:
        key_bytes = bytes((a, b, c, d))
        key = key_bytes.split(b"\0", 1)[0]
        require(bool(key) and key_bytes == key.ljust(4, b"\0") and
                all(0x21 <= byte <= 0x7E for byte in key) and
                (schema is None or key.decode("ascii") in schema.commands) and
                (name != "WR" or value < 16),
                f"invalid {name} key or register")


def _decode_instruction(raw: bytes, schema: SequencerSchema | None) -> str:
    opcode, flags, a, b, c, d, reserved0, reserved1, value, reserved2 = _RECORD.unpack(raw)
    if reserved0 or reserved1 or reserved2:
        raise ValueError("instruction contains non-zero reserved fields")
    name = OPCODE_NAMES.get(opcode)
    if name is None:
        raise ValueError(f"unknown opcode 0x{opcode:02x}")
    def register(number: int) -> str:
        return f"r{number}"

    if name in {"NOP", "END"}:
        return name
    if name == "WAIT":
        return f"WAIT {register(a) if flags & 1 else value}"
    if name == "JMP":
        return f"JMP {a}"
    if name == "JCC":
        return f"JCC {CONDITION_NAMES.get(a, str(a))} {b}"
    if name == "INCJCC":
        return f"INCJCC {register(a)} {value} {CONDITION_NAMES.get(b, str(b))} {c}"
    if name == "SET":
        return f"SET 0x{value:08x} {register(a)}"
    if name == "FSET":
        return f"FSET {_bits_to_float(value):.9g} {register(a)}"
    if name == "FTOL":
        return f"FTOL {register(a)} {register(b)} {_bits_to_float(value):.9g}"
    if name in _REGISTER_OPERANDS:
        return name + " " + " ".join(register(number) for number in (a, b, c, d)[:_REGISTER_OPERANDS[name]])
    if name == "FCMP":
        right = f"{_bits_to_float(value):.9g}" if flags & 1 else register(b)
        return f"FCMP {register(a)} {right}"
    if name in {"FADD", "FSUB", "FMUL", "FDIV"}:
        right = f"{_bits_to_float(value):.9g}" if flags & 1 else register(b)
        return f"{name} {register(a)} {right} {register(c)}"
    if name == "FSEL":
        return f"FSEL {CONDITION_NAMES.get(a, str(a))} {register(b)} {register(c)} {register(d)}"
    if name == "BSET":
        return f"BSET {CONDITION_NAMES.get(a, str(a))} 0x{value:08x} {register(b)}"
    if name == "RD":
        field = schema.fields[a][0] if schema is not None and a < len(schema.fields) else str(a)
        return f"RD {field} {register(b)}"
    key = bytes((a, b, c, d)).split(b"\0", 1)[0].decode("ascii", errors="replace")
    return f"WR {key} {register(value)}" if name == "WR" else f"WRI {key} 0x{value:08x}"


def _bits_to_float(value: int) -> float:
    return struct.unpack("<f", struct.pack("<I", value))[0]
