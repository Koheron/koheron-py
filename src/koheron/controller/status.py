"""Binary status helpers for Koheron controllers."""
from __future__ import annotations

import binascii
import keyword
import re
import struct
from collections import namedtuple
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .errors import StatusCacheError, StatusCrcError, StatusFormatError, StatusPayloadError

_CRC_FIELD = ("crc16", "H")
_CRC_SIZE = 2
_SCHEMA_CRC_RE = re.compile(r"^[0-9A-Fa-f]{4}$")
_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
_ALLOWED_FORMAT_CODES = set("?bBhHiIlLqQefd")
_StatusTupleFactory = Callable[..., tuple[Any, ...]]


@dataclass(frozen=True)
class StatusField:
    name: str
    code: str


@dataclass(frozen=True)
class StatusFormat:
    fields: tuple[StatusField, ...]
    struct_format: str
    size: int
    type: _StatusTupleFactory

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(field.name for field in self.fields)


@dataclass(frozen=True)
class DeltaStatusMetadata:
    format: StatusFormat
    active_mask: int
    field_sizes: tuple[int, ...]
    active_indices: tuple[int, ...]
    type: _StatusTupleFactory

    @classmethod
    def create(cls, fmt: StatusFormat, active_mask: int) -> "DeltaStatusMetadata":
        selectable = fmt.fields[:-1]
        if len(selectable) > 64:
            raise StatusPayloadError("Delta status supports at most 64 fields")
        supported_mask = (1 << len(selectable)) - 1
        if active_mask == 0 or active_mask & ~supported_mask:
            raise StatusPayloadError("stmsk selects unsupported status fields")
        sizes = tuple(struct.calcsize("<" + field.code) for field in selectable)
        indices = tuple(i for i in range(len(selectable)) if active_mask & (1 << i))
        if 8 + sum(sizes[i] for i in indices) + _CRC_SIZE > 255:
            raise StatusPayloadError("Full delta status payload exceeds the 255-byte frame limit")
        result_type = namedtuple(  # type: ignore[misc]
            "DeltaStatus",
            [selectable[i].name for i in indices] + ["crc16"],
        )
        return cls(fmt, active_mask, sizes, indices, result_type)

    def remaining_size(self, header: bytes) -> int:
        if len(header) != 8:
            raise StatusPayloadError("Delta status header must be eight bytes")
        changed_mask = struct.unpack("<Q", header)[0]
        if changed_mask & ~self.active_mask:
            raise StatusPayloadError("Delta mask contains bits outside stmsk")
        return sum(self.field_sizes[i] for i in self.active_indices if changed_mask & (1 << i)) + _CRC_SIZE

    def apply(self, payload: bytes, cache: dict[int, bytes] | None) -> tuple[object, dict[int, bytes], int]:
        if len(payload) < 8:
            raise StatusPayloadError("Delta status payload is shorter than its mask")
        changed_mask = struct.unpack("<Q", payload[:8])[0]
        expected = 8 + self.remaining_size(payload[:8])
        if len(payload) != expected:
            raise StatusPayloadError(f"Expected {expected} delta status bytes, got {len(payload)}")
        if cache is None and changed_mask != self.active_mask:
            raise StatusCacheError("Controller returned a delta before a full snapshot")
        updated = dict(cache or {})
        pos = 8
        for i in self.active_indices:
            if changed_mask & (1 << i):
                size = self.field_sizes[i]
                updated[i] = payload[pos:pos + size]
                pos += size
        if any(i not in updated for i in self.active_indices):
            raise StatusCacheError("Full delta snapshot omitted an active field")
        received_crc = struct.unpack("<H", payload[pos:pos + _CRC_SIZE])[0]
        canonical = struct.pack("<Q", self.active_mask) + b"".join(updated[i] for i in self.active_indices)
        calculated_crc = crc16_ccitt(canonical)
        if received_crc != calculated_crc:
            raise StatusCrcError(
                f"Delta status CRC mismatch: received 0x{received_crc:04x}, calculated 0x{calculated_crc:04x}"
            )
        values = [struct.unpack("<" + self.format.fields[i].code, updated[i])[0] for i in self.active_indices]
        return self.type(*values, received_crc), updated, received_crc


def parse_status_format(text: str) -> StatusFormat:
    fields: list[StatusField] = []
    lines = [line.strip() for line in text.splitlines() if line.strip() and line.strip() not in {">>", ">"}]
    if lines and _SCHEMA_CRC_RE.fullmatch(lines[-1]):
        lines.pop()
    for lineno, line in enumerate(lines, start=1):
        if line.endswith(">>"):
            continue
        parts = line.split()
        if len(parts) != 2:
            raise StatusFormatError(f"Malformed status format line {lineno}: {line!r}")
        name, code = parts
        if not _NAME_RE.match(name) or name.startswith("_") or keyword.iskeyword(name):
            raise StatusFormatError(f"Invalid status field name on line {lineno}: {name!r}")
        if code not in _ALLOWED_FORMAT_CODES:
            raise StatusFormatError(f"Unsupported status field format on line {lineno}: {code!r}")
        fields.append(StatusField(name, code))

    if not fields:
        raise StatusFormatError("Status format is empty")
    if len({field.name for field in fields}) != len(fields):
        raise StatusFormatError("Status format contains duplicate field names")
    if (fields[-1].name, fields[-1].code) != _CRC_FIELD:
        raise StatusFormatError("Status format must end with 'crc16 H'")

    struct_format = "<" + "".join(field.code for field in fields)
    try:
        size = struct.calcsize(struct_format)
    except struct.error as exc:
        raise StatusFormatError(f"Invalid status struct format: {struct_format!r}") from exc
    if size < _CRC_SIZE:
        raise StatusFormatError("Status format is too short to contain a CRC")
    status_type = namedtuple("Status", [field.name for field in fields])  # type: ignore[misc]
    return StatusFormat(tuple(fields), struct_format, size, status_type)


def crc16_ccitt(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: polynomial 0x1021, initial value 0xffff."""
    return binascii.crc_hqx(data, 0xFFFF)
