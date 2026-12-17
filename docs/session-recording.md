# Live session records

Live can save a board session as UTF-8 JSON Lines for fault investigation and
release comparisons. Each line is one JSON object. Start recording when opening
a known port, or from the native terminal in an open Live view:

```sh
koheron live --port /dev/ttyUSB0 --baud 460800 --record session.jsonl
```

```text
/record session.jsonl
/record stop
```

`/record` without a path creates a timestamped file under
`${XDG_STATE_HOME:-~/.local/state}/koheron/sessions` on Unix or `%LOCALAPPDATA%`
on Windows. Live displays the chosen path and a `● REC` indicator. Each board
has a separate recorder. Switching views or boards keeps it active; stopping
the recorder, disconnecting, or exiting closes the file. A path must be new:
recording never appends to or overwrites an existing file. V0 boards can record
terminal activity but have no binary status samples.

## Format

Every object has `time`, the host's UTC write time with microsecond precision,
and `event`. The first object is `session_start` with `schema_version: 1`, the
library version, connection target, and an `identity` object containing `model`,
`serial`, and `firmware_version`. Use that identity when comparing files; a
filename alone is not the record's source of truth. `serial` or `target` may be
`null` when unavailable.

| `event` | Additional fields | Meaning |
| --- | --- | --- |
| `status` | `source`, `values`, `latency_s`, `crc_recovered` | Accepted public snapshot. `source` is `poll`, `subscription`, or `readback`; latency is in seconds. For subscriptions this is the local wait for fresh data; for serial polls it is the request/reply duration. Failed reads do not produce a status object. |
| `fault` | `bit`, `name`, `change`, `observed_at` | An `err` bit first seen (`SEEN`), raised later (`RAISED`), or cleared (`CLEARED`). `observed_at` is the host-local observation time, not a device timestamp. |
| `command` | `command_id`, `source`, plus request fields | A submitted native terminal line (`source: terminal`, `line`), control write (`control`, `name`, `value`), or field-mask edit (`fields`, `selected`). |
| `reply` | `command_id`, `source`, `text` | Native terminal response to a recorded command. An empty response is still recorded. |
| `result` | `command_id`, `source`, `ok`, optionally `mask` | A successful control write or field-mask edit. Its fresh status readback is a separate `status` object. |
| `error` | `source`, `message`, plus context | Status/CRC, terminal, control, field, workspace, or Live failure. A command-related error carries its `command_id`; `effect: unknown` means a write may have reached the board. A recovered CRC error has `recovered: true`. |
| `action` | `source`, plus action fields | A local workspace command (`line`) or keyboard action (`key`, sometimes `paused` or `decimals`). `/record` controls are excluded. |
| `view_enter`, `view_leave` | None | Entry to and exit from the Live screen; a recording can span several visits. |
| `session_end` | None | Normal stop or connection close. An interrupted or failed file may have no end object. |

`command_id` pairs requests with replies, results, or errors within one file.
It starts at 1 for each recording. The `values` object contains only public
fields accepted from the current `stmsk` snapshot. If `err` is not selected,
fault changes cannot be observed; removing `err` does not generate false
`CLEARED` events. Fault tracking belongs to the open board session. If recording
starts after Live has already observed a fault, the file does not replay that
fault as `SEEN`; inspect the first recorded `status.values.err` for a baseline.
Non-finite numeric values are encoded as the JSON strings
`"NaN"`, `"Infinity"`, and `"-Infinity"`.

For example, a few lines from a V1 session might look like this:

```jsonl
{"time":"2026-10-11T14:03:21.100000Z","event":"session_start","schema_version":1,"library_version":"1.0.0","identity":{"model":"CTL200","serial":"12345","firmware_version":"V1.0"},"target":"/dev/ttyUSB0"}
{"time":"2026-10-11T14:03:21.123456Z","event":"status","source":"poll","values":{"rtact":9950.5,"err":1},"latency_s":0.003,"crc_recovered":false}
{"time":"2026-10-11T14:03:21.123500Z","event":"fault","bit":0,"name":"UART_BUFFER_OVERFLOW","change":"SEEN","observed_at":"2026-10-11T16:03:21.123400+02:00"}
```

To list the faults and errors in a saved file without connecting to a board:

```python
import json
from pathlib import Path

with Path("session.jsonl").open(encoding="utf-8") as lines:
    for line in lines:
        record = json.loads(line)
        if record["event"] == "fault":
            print(record["time"], record["change"], record["name"])
        elif record["event"] == "error":
            print(record["time"], record["source"], record["message"])
```

Records are flushed after each event without extra board requests. Their size
depends on the selected fields and polling rate. They include device values,
commands, and replies, so store and share them accordingly. A disk write error
stops recording and appears in the terminal while Live stays open; a partial
last line should be treated as incomplete.
