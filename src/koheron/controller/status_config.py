"""KCS1 application status/config stream, shared by Control backends.

The UART % delta protocol is separate. This decoder consumes complete application
samples and never requests device data or maintains a firmware CRC baseline.
"""
from __future__ import annotations

import copy
import json
import math
import struct
from typing import Any

_HEADER = struct.Struct('<4sIIIdIdI')
_MAX_FRAME = 4 * 1024 * 1024


def _integer(value: object, maximum: int) -> bool:
    return (type(value) in (int, float) and isinstance(value, (int, float))
            and 0 <= value <= maximum and math.isfinite(value) and value == int(value))


class StatusConfigDecoder:
    """Own one ordered, device-bound stream; replace schema on each revision."""

    def __init__(self) -> None:
        self._schema: dict[str, Any] | None = None
        self._sequence: int | None = None

    def set_schema(self, schema: object) -> None:
        if not isinstance(schema, dict) or not _integer(schema.get('version'), 1) or schema['version'] != 1:
            raise ValueError('Invalid status/config schema version')
        revision = schema.get('revision')
        if not _integer(revision, 0xffffffff):
            raise ValueError('Invalid status/config schema revision')
        for group in ('status', 'config'):
            fields = schema.get(group)
            if not isinstance(fields, list) or len(fields) > 4096:
                raise ValueError('Invalid status/config schema fields')
            for field in fields:
                if not isinstance(field, dict) or not isinstance(field.get('name'), str):
                    raise ValueError('Invalid status/config field')
                if group == 'status' and not isinstance(field.get('available'), bool):
                    raise ValueError('Invalid status availability')
                for key in ('key', 'unit', 'command'):
                    if key in field and not isinstance(field[key], str):
                        raise ValueError('Invalid status/config field metadata')
                if 'apiIndex' in field and (
                    not _integer(field['apiIndex'], 0xffffffff)
                ):
                    raise ValueError('Invalid configuration index')
                if 'binaryType' in field and field['binaryType'] not in {
                    'u8', 'i8', 'u16', 'i16', 'u32', 'i32', 'i64', 'u64', 'f32', 'f64'
                }:
                    raise ValueError('Invalid binary type')
        self._errors(schema.get('errorDefinitions', []))
        self._schema = copy.deepcopy(schema)
        self._sequence = None

    @staticmethod
    def _errors(errors: object) -> None:
        if not isinstance(errors, list) or len(errors) > 4096:
            raise ValueError('Invalid error definitions')
        for error in errors:
            if (not isinstance(error, dict) or not _integer(error.get('errno'), 31)
                    or type(error.get('code')) not in (str, int, float)
                    or (isinstance(error['code'], float) and not math.isfinite(error['code']))
                    or not isinstance(error.get('description'), str)
                    or ('timeStamp' in error and not isinstance(error['timeStamp'], str))):
                raise ValueError('Invalid status/config error')

    def decode(self, frame: bytes) -> dict[str, Any]:
        schema = self._schema
        if schema is None or not _HEADER.size <= len(frame) <= _MAX_FRAME:
            raise ValueError('Status/config frame requires schema and header')
        magic, revision, sequence, flags, timestamp, error_code, interval, size = _HEADER.unpack_from(frame)
        distance = (sequence - self._sequence) & 0xffffffff if self._sequence is not None else 1
        if (magic != b'KCS1' or revision != schema['revision'] or flags > 31 or flags & 12 == 12
                or not math.isfinite(timestamp) or abs(timestamp) > 8640000000000000
                or (not math.isnan(interval) and (not math.isfinite(interval) or interval <= 0))
                or not 0 < distance < 0x80000000 or size > len(frame) - _HEADER.size):
            raise ValueError('Invalid status/config header')
        offset = _HEADER.size + size
        details = json.loads(frame[_HEADER.size:offset].decode('utf8'))
        if not isinstance(details, dict) or ('reason' in details and not isinstance(details['reason'], str)):
            raise ValueError('Invalid status/config diagnostics')
        self._errors(details.get('error', []))

        def read_value() -> float | str | None:
            nonlocal offset
            if offset >= len(frame):
                raise ValueError('Truncated status/config value')
            tag = frame[offset]
            offset += 1
            if tag == 0:
                return None
            if tag == 1 and offset + 8 <= len(frame):
                value, = struct.unpack_from('<d', frame, offset)
                offset += 8
                if not math.isfinite(value):
                    raise ValueError('Nonfinite status/config value')
                return float(value)
            if tag == 2 and offset + 4 <= len(frame):
                length, = struct.unpack_from('<I', frame, offset)
                offset += 4
                if length > len(frame) - offset:
                    raise ValueError('Truncated status/config string')
                text = frame[offset:offset + length].decode('utf8')
                offset += length
                return text
            raise ValueError('Invalid status/config value tag')

        snapshot: dict[str, Any] | None = None
        if flags & 2:
            snapshot = {
                group: [{**field, 'value': read_value()} for field in schema[group]]
                for group in ('status', 'config')
            }
            snapshot.update(error=details.get('error', []), errorDefinitions=schema.get('errorDefinitions', []),
                            errcode=error_code if flags & 16 else None)
        if offset != len(frame):
            raise ValueError('Trailing status/config bytes')
        self._sequence = sequence
        # Keep Unix milliseconds numeric: Python datetime has a narrower range than the protocol.
        result = {'timestampMs': timestamp, 'sequence': sequence, 'schemaRevision': revision,
                  'stale': bool(flags & 1), 'statusConfig': snapshot}
        if not flags & 8:
            result['statusProtocol'] = 'ascii' if flags & 4 else 'binary'
        if not math.isnan(interval):
            result['acquisitionIntervalMs'] = interval
        if 'reason' in details:
            result['reason'] = details['reason']
        return result
