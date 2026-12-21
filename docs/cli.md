# Command-line usage

Run `koheron connect`, select your port and press **Enter** for live readings
and a terminal. Press **F5** to identify boards if the port is unknown.
Type `/exit` to close the workspace and release the ports.

For `--server`, use stable Koheron Control 5.2.0 or later. Direct serial
commands work without Control.

## Choose a task

| Task | Start here |
| --- | --- |
| Open live readings and a terminal | `koheron connect` or `koheron live --port PORT` |
| Investigate Control failures offline | [`koheron control diagnose`](#diagnose-control-offline) |
| Check installation and port access | [`koheron doctor`](#diagnostic-reports) |
| Log or plot CTL200 readings | [`koheron log --port PORT --baud BAUD`](#log-ctl200-readings) |
| Identify a board on one port | `koheron scan --port PORT --json` |
| Find active boards through Control | [List boards by serial number in Python](usage.md#control-websocket-ipc) |
| Inspect commands over USB | `koheron controller --port PORT --baud BAUD describe --json` |
| Read or write from Python | [Serial controller guide](usage.md#generic-command-api) |
| List installed profiles | `koheron controller profile --json` |

Use the port and baud rate reported by discovery. `PORT`, `BAUD`, and `HOST`
are placeholders, and a live connection requires a terminal. The sections below
cover connection options, output contracts, and live controls.

`koheron scan` probes serial ports. The Connect workspace's **Options → Scan**
also queries Koheron Control for known devices. From Python, use
[`ControlClient`](usage.md#control-websocket-ipc) to list or scan devices through
Control.

## Interactive workspace

Start directly in a board's live readings and native terminal:

```sh
koheron live --port /dev/ttyUSB0 --baud 460800
koheron live --port COM3 --baud 115200
koheron live --port /dev/ttyUSB0 --baud 460800 --record session.jsonl
koheron live --server 192.0.2.2:3100 --serial 1001
koheron live --server 192.0.2.2:3100 --serial 1001 --record remote.jsonl
```

For a direct serial connection, use `--port`; `-p` and `-port` are aliases. `--baud` defaults to 115200
(`--baudrate` is also accepted). The board model is detected automatically;
`--model CTL200` additionally checks the expected model. Direct entry opens only
the specified port and does not scan other ports.

For a board managed by Control, use `--server HOST[:PORT]` with `--serial SERIAL`.
Live checks the board's serial number and opens without probing local ports.
The `SN` prefix is optional. `--model` and `--record` work in either mode.
Control manages the baud rate, so `--baud` applies only to direct serial ports.

Live shares Control's acquisition stream without sending extra UART `%` requests.
Pausing or leaving Live releases the subscription. Resuming subscribes again.
Connection recovery restores the board binding and active subscription. Stale
samples show an error until fresh data arrives; unavailable fields display
`Unavailable`. Terminal commands and control edits continue through command RPC.
`/rate` limits the local display/recording cadence; it does not change the
server's acquisition interval. The remote `ms/wait` indicator measures the local
wait for a new sample, rather than a serial request/reply duration.

`koheron connect --server HOST[:PORT]` lists that server's boards immediately.
Select one and press Enter. Add `--serial SERIAL` to open a known board directly.
Refresh and Scan in this mode do not enumerate or probe local serial ports.

`koheron connect` opens **Connect**: one row per serial port. Select a port with
**↑/↓** or a click, then press **Enter** or click **Connect** to open its **live
view**. Opening the screen only lists ports; it never starts a scan. Connecting
tries 115200 and 460800 baud on the selected port when its baud is unknown.
Connected and identified boards appear first; other ports appear before the
built-in Linux `ttyS` entries. All ports remain in the list.

The live view combines readings and controls with the native board terminal.
**Esc** on an empty terminal, or `/connect`, returns to Connect with that board
selected. **Resume** reopens its live view without reconnecting; select another
port to add a connection. Terminal drafts, history,
and display settings are retained; only the active board is polled. **Esc** from
Connect or `/exit` from the terminal closes the workspace. `/disconnect` closes
the active board.

**Options** holds the less common connection actions:

- Enter a port that is not listed, or choose a specific baud rate, then click
  **Connect**. Baud `auto` tries 115200 and 460800 on that port; **↑/↓** cycles
  these choices, and custom rates can be typed.
- **Refresh / F4** updates the port list without probing or querying Control.
- **Scan / F5** explicitly identifies serial boards and queries Koheron Control.
  Open connections are skipped. The button becomes **Stop / F5** while scanning;
  stopping waits for the current port check. Results appear as they arrive.

**F6** opens Options. **Tab/Shift-Tab** moves between controls, and **Esc** closes
Options while preserving the port and baud text you entered. Selecting a different
row loads that port's settings. From the baud field, Tab moves to Connect; invalid
values return focus to the field to correct. **Home/End** and **Page Up/Down**
navigate long port lists. Scanning is
optional; ports that fail identification remain listed for manual connection.

Bare `koheron` opens the same browser when stdin and stdout are terminals;
otherwise it prints help. Explicit `connect` and `live` require interactive
stdin and stdout; when redirected, they exit before opening a board. Use the
noninteractive CLI or Python API from scripts.

## Log CTL200 readings

Record one minute of CTL200 data over USB, or save a single sample through
Koheron Control. Use your port, baud rate and [board serial number](usage.md#control-websocket-ipc).

```sh
koheron log --port /dev/ttyUSB0 --baud 115200 --output run.csv
koheron log --server localhost:3000 --serial 12345 --samples 1 --output reading.csv
```

Add `--plot` for a live chart after installing `python -m pip install ".[plot]"`.
Omit `--output` for a timestamped filename. Existing files are never overwritten.

Both modes log 60 samples at one-second intervals by default. Each row starts
with elapsed seconds when the reads began, followed by the resistance target
and measurement in ohms, TEC current in amperes and TEC voltage in volts.
The four reads are sequential. Slow reads or plotting can increase the actual
interval. The logger changes no settings.

The chart displays the last 600 samples. Close it or press Ctrl+C in the
terminal to stop early. Each completed row is flushed to disk. When acquisition
finishes, the connection closes and the chart remains open for inspection.
Run `koheron log --help` for all options. To calculate the average and
largest differences between target and measurement, see
[Analyze a recording](../examples/README.md#analyze-a-recording).

## Diagnostic reports

Start with `koheron doctor`. It reports the Koheron, Python and pySerial
versions, operating system, installed profile count and visible serial ports.
On POSIX systems it also checks read/write permissions. This local check
opens no ports and makes no network requests. A visible port can still be busy.

The text report groups Linux `/dev/ttyS*` ports. Use `--json` for individual
entries. To identify a board, supply its port and baud rate, for example
`koheron doctor --port /dev/ttyUSB1 --baud 115200`.

Choose one additional check if needed. Each replaces the local port list.

- `koheron doctor --port COM3 --baud 460800` opens only that port. Use the
  port and baud rate for your board. The default is 115200. Close other direct
  sessions first. The report includes the detected model, firmware, available
  command count and decoded fault bits when the board exposes a readable
  `err` register. It does not change settings or clear faults.
- `koheron doctor --server localhost:3000` checks the HTTP discovery endpoint
  and Control IPC, then counts known active and inactive devices without
  requesting a scan. Use the Control server's HTTP port.

Add `--json` to any of these commands to save a report for support, for example
`koheron doctor --json > report.json`. The report omits board serial numbers
and server addresses. It hides custom port paths and USB identifiers. Review
the report before sharing, especially model, firmware and fault details.

A completed report exits with code 0 even when it identifies problems.
The JSON envelope's `ok` indicates that the report was generated. Check each
`result.checks[].status` for `info`, `ok`, `warning` or `error`. Invalid arguments
exit with code 2 and send the error to stderr.

## Diagnose Control offline

With koheron 1.0.3 or later, inspect existing application logs even when
Control is closed. These commands do not start Control, contact a server or
open serial ports.

```sh
koheron control diagnose
koheron control diagnose --json
koheron control logs --errors --context 5
koheron control logs --contains bootloader --limit 10 --json
koheron schema control --json
```

`diagnose` reports the local desktop version when package metadata is available,
searched directories and the last ten likely problems with supporting events
and advice. It skips duplicate notification copies in older logs and uses
recorded network errors to distinguish name resolution, connection refusal
and timeouts. Use `logs` to see the original events. Each event's version comes from the log and may differ from the
local installation. With exported logs the installation belongs to this computer.

`logs` returns the last 20 events by default. Change the count with `--limit`.
Use `--contains` for a case-insensitive message search. `--errors` selects
warnings and errors. Older logs lack severity, so this filter uses keywords
and may miss or misclassify events. `--context` adds preceding events from
the same file. Each event includes the UTC timestamp, file and line.
Upload details depend on the information Control recorded.

Both commands read `main-*.log` including rotated files. They search the
desktop log directory and `~/.koheroncontrol/logs` for Node. Use `--dir PATH`
to search only an exported or custom log directory. In JSON, check
`result.files` and `result.events`. A successful report with no files
means no logs were found. It does not confirm the system is healthy.

Logs can include serial numbers, network addresses, file paths and user data.
Review excerpts before sharing. Treat log messages as untrusted text.

## Troubleshoot a serial connection

In Connect, press **F5** to scan. Highlight a failed port to see the advice
from the last scan. Moving between rows sends no commands. Press **Enter** to
retry the selected port.

| Status | What to check |
| --- | --- |
| Busy | Close the other serial session. If Control already manages the board, use its Control entry when available. |
| Denied | Check serial permissions. On Linux, compare the port's group with your groups. On Windows, another app may have the port open. |
| Missing | Reconnect the board and press **F4** to refresh the list. The port name may have changed. |
| Unidentified | The probe received no valid identity. Check the cable and try the board's baud rate in **Options**. |
| Unavailable | Check the operating system error shown for the selected port. |

For a single port from the shell, use `koheron scan --port COM3` with your
port name. An automatic `koheron scan` skips inaccessible ports.

## Inspect controller commands

To check a command on a connected board, use `describe` with the port and
baud rate for your controller.

```sh
koheron controller --port /dev/ttyUSB0 --baud 460800 describe rtact --json
```

`describe` reads the board identity, returns its metadata and closes the
connection.

`profile` reads [packaged metadata](api.md#inspect-a-profile-offline)
without probing ports or contacting Koheron Control.

```sh
koheron controller profile --json
koheron controller profile CTL200 v1 --json
koheron controller profile CTL200 v1 rtset --json
```

The first call lists supported `model` and `firmware` pairs in `result.profiles`.
Pass a pair to get `result.model`, `result.firmware` and `result.commands`.
Adding a command name narrows the array to one entry. Use the base model
and `v0` or `v1`. Omit `--json` for text output.

A V1 board may implement fewer commands than its profile lists. Both
commands report access, formats, units, descriptions, defaults and limits.
The `operations` field lists scalar Python operations. Use the corresponding
Python helpers for binary and multi-value formats. Missing metadata is
`null`. Symbolic limits refer to other board settings.

Connection options precede `describe`:

| Option | Meaning |
| --- | --- |
| `--port` | Required serial port, such as `/dev/ttyUSB0` or `COM3` |
| `--baud`, `--baudrate` | Positive baud rate; default 115200 |
| `--timeout` | Positive finite per-read timeout in seconds; default 1 |
| `--model` | Base product or exact hardware variant |
| `--expect-serial` | Serial number as reported by the board |
| `--firmware` | `any`, `v0`, or `v1`; default `any` |

See the [CTL200 example](usage.md#basic-connection) for a Python script that reads thermistor resistance.
`koheron docs controller` covers reads, writes, multiple values, binary status,
and connection cleanup.
Choose commands and units from the connected board's metadata. Writes are
single-shot; a timeout can mean the write was applied.

The package also includes the [Koheron SDK client](sdk.md).

## Offline docs and machine-readable discovery

`koheron docs [quickstart|controller|ethernet|live]` prints a guide bundled with
the installed library; `--json` returns its topic, title, text, available topics,
and library version. It does not need hardware or network access.

```sh
koheron docs controller --json
koheron schema --json
koheron schema log --json
koheron schema controller describe --json
```

For scripts, `koheron schema log --json` includes the `control_server` workflow.
`doctor --server` reports counts. The [Python examples](usage.md#control-websocket-ipc)
in `koheron docs controller --json` show how to list active boards and read a
CTL200 by serial number. Find them in `result.text`.

`schema` describes installed Click parameters, option placement, defaults, output
contracts, and workflow examples without opening connections. `commands` contains
the selected path and descendants; `context` contains ancestor options. Each
entry has `path`, `kind`, `parameters`, and `behavior`. Unknown
extension commands have unknown behavior rather than inferred permissions.
Environment variable names such as `HOST` are listed, never their values.

JSON docs, schema, and API inspection use a `{schema_version: 1, ok: true,
result: ...}` success envelope on stdout. Handled errors use `ok: false` and an
`error` object on stderr. `schema` includes the JSON Schema contracts and error
exit codes. `scan --json` returns an array on success and a structured error on
failure; an empty array can also mean no port could be identified. Scan's
timeout applies to each identification query, and each port may be tried at
multiple baud rates. A named `--port` that cannot be accessed raises an error;
automatic scanning skips inaccessible ports. Interactive commands use terminal
output, not JSON.

## Live readings and controls

Connecting opens a live workspace with readings above a native board terminal.
V1 firmware provides binary values, units, and descriptions in the same palette.
Read-only Boolean fields use fixed-width `● ON` / `○ OFF` indicators; their shape and label
remain distinct with color disabled. Floating-point readings use six
decimal places by default; **F3** toggles between six and nine. The selected
precision is shown in the Readings title. For example, `1.2` appears as
`1.200000`, and `0.1234567` rounds to `0.123457` at six places. Decimal points
and units occupy fixed columns at both precisions.

If a nonzero value would round to zero or its whole-number part would overflow
the column, that field switches to scientific notation. It then stays in
scientific notation for the session, even when it returns to a normal range;
F3 resets that choice. Scientific notation uses the selected number of places
after the mantissa's decimal point, e.g. `1.000000e-08`. Displayed digits are
formatting precision, not a claim about sensor accuracy or independent digits
in the binary sample. Subtle alternating row shading helps track each field across
the table. This affects display formatting only. It reads the binary delta-status
protocol through `delta_status()`: one initial snapshot followed by
CRC-checked changes. It uses the current `stmsk` and displays public fields with
known metadata. Polling itself does not change the mask or write configuration.

Press **F4** or enter `/fields` to configure `stmsk` using a searchable checklist.
The selector reads the board's available fields and current mask. **↑/↓** moves
through fields; **Space** or a click toggles one. **Tab** reaches the search input and
buttons; filtering matches names, units, and descriptions. **All** and **None**
affect the filtered results while retaining other selections. Choose at least
one field, then **Apply** or **Ctrl+S** to update the board and refresh readings.
**Esc** or **Cancel** discards the draft without writing. A mask change is sent
once, read back, and followed by a fresh binary snapshot; polling uses the new
mask. Fields outside the displayed public metadata keep their current bits.
This does not save configuration to EEPROM.

The **Faults** panel decodes the `err` bitmask using the connected product's
error names. It shows active faults first, with the host-local time each bit was
first observed, then recent changes. A bit present in the first snapshot
is marked **SEEN**; only a later 0-to-1 transition is marked **RAISED**. The
timestamps are observation times, not device timestamps. Enter `/faults` for
the recent fault history without sending a board command. Polling never clears
faults or changes `stmsk`; if `err` is available but absent from the snapshot,
add it with F4.
The history is local to this connection and retains the latest 64 changes.
On V0 firmware, use the native `err` command in the terminal.

### Session records

Use `--record PATH` with direct `koheron live`, or enter `/record [PATH]` in a
Live terminal. With no path, `/record` creates a timestamped `.jsonl` file in
`${XDG_STATE_HOME:-~/.local/state}/koheron/sessions` (under `%LOCALAPPDATA%` on
Windows). The terminal shows the full path, and `● REC` appears at the start of
the Live header while recording. `/record` shows the active path; `/record stop`
finishes the file. Each connected board has its own recorder, which remains
active when switching boards and closes on disconnect or exit. Existing files
are never overwritten.

The file is UTF-8 JSON Lines: one complete JSON object per line, flushed as it
is written. Every event has a UTC `time` (microsecond precision) and an `event`
name. The [record format](session-recording.md) lists each event and its fields,
with an example for reading faults and errors. Recording adds no board traffic;
it uses local disk space at the polling rate. Records include commands and
device values, so choose where to store them accordingly. A file write failure
stops recording and is shown in the terminal without stopping the board session.

Writable scalar readings have a **›** marker. Boolean settings use compact
switches with the indicator on the right for On and on the left for Off,
matching the Control GUI. Click the switch to send the opposite state once.
It shows a pending indicator until a fresh board snapshot arrives. Switch
operations and their results stay in the Readings panel; they do not add lines
to the native terminal.

Click a digit in a writable number to select it **in place**. **←/→** moves the
highlight between digits, and **↑/↓** immediately adds or subtracts that digit's
decimal place on the board. There is no separate window or Apply step.
The selected decimal place stays fixed across carries and scientific notation
accounts for the exponent. Numeric limits are checked before each write.
**Esc**, **Enter**, or **Tab** returns to the terminal and preserves its draft;
these keys do not undo changes already sent. `/edit FIELD` selects a number
(or toggles a boolean) from the keyboard. Live polling continues while a digit
is selected, and decimal points and units stay aligned.

Read-only readings have no edit action. Dragging across a control or
right-clicking it does not write; hold Shift for your terminal's text selection.
The `stmsk` selector pauses acquisition while open and restores its previous
pause state afterwards. All control writes share the terminal's single worker;
clicks and numeric steps received while a command is pending do not queue writes.
The Readings status line shows pending writes and validation/transport errors.
Failed writes are not retried; stale readings must be refreshed before editing.

Binary delta polling defaults to **20 Hz** (0.05 seconds); use `/rate 5` to set
another target, or `/rate` to show it (1/60–20 Hz). Reads run one at a time
off the UI thread. Slow replies reduce the achieved rate without queuing reads.
A CRC failure triggers one fresh read-only snapshot; the status line counts
successful recoveries. A second failure pauses polling and leaves the last
good readings marked stale until **F5** or `/resume` retries.
A bordered readings panel keeps its acquisition status beside the measurements.
The terminal has its own labeled border, subtle plum background, and a blank
row separating it from the readings. Its title shows whether you are typing,
viewing scrollback, or waiting for a board reply.
The input retains a blank row below it inside the terminal, and another blank
row separates the terminal border from the shortcut bar, including when the
scrollback is full.

A native board terminal stays below the readings, with the same line-oriented
interaction as the Control GUI's terminal. Type board commands at `>>`:

```text
>>tint 2.5
>>tint
2.5
>>help
```

Enter sends the command directly to the board, and its reply is appended to a
scrolling transcript. The next `>>` follows the reply. Use native commands such as `tint` and `tint 2.5`
to read and write settings. Input beginning with `/` is reserved for local
workspace commands. Use `/commands` to list them.
Unknown slash commands are reported locally and never sent to the board.
Reading a value back is an explicit board command, as in the example above.
The terminal keeps the most recent 2,000 lines for each connected board.

Polling and terminal commands share one worker, so serial transactions cannot
overlap. A command waits for an in-flight read, is sent once, then polling
resumes. While a command runs, you can edit the next draft; repeated Enter
presses do not queue writes. Commands also work while polling is paused.
Binary polling traffic stays out of the terminal transcript. This is a
line-oriented terminal, not a byte-stream monitor of unsolicited serial output.

**Tab** completes native commands; **↑/↓** recalls command history. **Page Up**
or **F6** enters scrollback; arrows and Page Up/Down scroll it, and **F6** or
**Esc** returns to `>>`. **Alt+↑/↓** scrolls readings, **F2** pauses/resumes
polling, and **F5** retries a failed status read.
From `>>`, **Esc** returns to the connection browser (closing any completion
menu first), and **Ctrl-D** on an empty prompt also returns. Connections remain
open; select a board in the browser to resume it. **Ctrl-C** clears a draft, or returns to
the browser when the prompt is empty. Leaving waits for an in-flight read or
submitted command. The transcript and unsubmitted draft remain with that board.

Read failures mark the retained values **STALE** and pause acquisition; **F5**
retries. V0 boards open the same native terminal with a message that binary
readings require V1; no binary status requests are sent to V0 boards.

Connecting by serial number checks the board's actual serial on the new
connection. A mismatch closes that connection and returns to the browser.
A failed direct connection by discovered serial can fall back to Koheron
Control. An identity mismatch does not trigger that fallback.

The workspace header identifies the active board by connection number, model,
and serial. `/connect` opens the browser to choose another board; `/boards` lists
open connections, and `/switch 1` or `/switch SN12345` changes the active board.
Only the active board is polled. Each connection retains its readings, transcript,
draft, command history, pause state, polling target, and precision settings.
Returning to a board resumes polling unless it was paused. Inactive readings
are retained snapshots, not continuously updated measurements.
A failed connection leaves existing connections available. Selecting an already
connected serial or known port reuses that connection.

| Workspace command | Behavior |
| --- | --- |
| `/commands` or `/help` | List local workspace commands |
| `/connect [SN<serial> or PORT [MODEL] [BAUDRATE]]` | Find or connect another board |
| `/boards` | List open connections |
| `/switch ID` or `/switch SN<serial>` | Open that board's live workspace |
| `/disconnect` | Close the active board and show another open board, or the browser |
| `/exit` | Close all connections and quit |
| `/pause`, `/resume` | Pause or resume/retry binary readings |
| `/rate [HZ]` | Show or set the binary polling target |
| `/precision [6 or 9]` | Show or set decimal places; reset scientific notation choices |
| `/clear` | Clear the active board's terminal transcript |
| `/fields` or F4 | Select the readings included in `stmsk` |
| `/faults` | Show active faults and recent host-observed changes |
| `/record [PATH]`, `/record stop` | Start, inspect, or finish a JSON Lines session record |
| `/edit FIELD` | Select a writable number for immediate digit steps, or toggle a switch |

```text
$ koheron live --port /dev/ttyUSB0 --baud 460800
>>tint 2.5
>>tint
2.5
>>/connect SN12346
>>/boards
○ 1  CTL200 SN12345
● 2  CTL200 SN12346
>>/switch 1
>>/exit
```

Tab completes native public firmware commands with descriptions and units,
boolean arguments, and workspace command names after `/`. Completion uses
cached metadata without sending board queries. Native writes are sent once,
without automatic read-back or persistence commands. Use the Python API for
scripts; `koheron docs controller` shows the main methods.

Each board's terminal has a separate history keyed by its serial (or connection target if no serial is
available). Files are `repl_history.terminal-<identity-hash>`
under `${XDG_STATE_HOME:-~/.local/state}/koheron`, or `%LOCALAPPDATA%\koheron`
on Windows. `KOHERON_REPL_HISTORY` overrides the base path; an empty value keeps
history in memory only. If storage is unavailable, the terminal falls back to
session history.

Ctrl+C or Esc in the browser exits after any pending connection operation has
finished, closing all open connections.
