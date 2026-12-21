# Serial controller guide

Use `KoheronController` to read measurements and change settings on a board.
You can connect directly over serial or [through Koheron Control](#control-websocket-ipc).

## Installation and discovery

[Install the package](../README.md#installation) and connect your controller.
Run `koheron connect`, select your port and press Enter. Type `/exit` before
using the port from Python. If Control owns the port, use the server connection below.

For noninteractive discovery, `koheron scan --port COM3` identifies one board
and its baud rate. `koheron doctor` checks permissions without opening ports.

## Connect by serial number

If you know the board serial number, `KoheronController.connect` can find
the port and baud rate for you. Use the controller serial, which may differ
from the serial number on the USB adapter. The `SN` prefix is optional.

**The default search opens local serial ports and sends identification
queries.** Only use it when all attached serial devices can be probed.
To restrict the search, supply a nonempty list such as
`ports=["COM3", "COM5"]`. No other ports are opened.

```python
from koheron.controller import KoheronController

with KoheronController.connect(serial="12345", model="CTL200") as ctl:
    print(ctl.actual_model, ctl.actual_version, ctl.actual_serial)
    print(ctl.get("rtact"), "Ω")
```

Local discovery tries 115200 and 460800 baud on each candidate. It checks all
candidates for duplicate matches, then opens the matching port and verifies
the serial again. If no port matches or multiple ports report the same serial,
it raises `DeviceIdentityError`. A busy port can prevent identification. Use
`koheron doctor` to check permissions or choose a narrower list of ports.
For a known port and speed, the [constructor](#basic-connection) skips discovery.

If Koheron Control manages the board, use a stable release (5.2.0 or later)
and specify the server's HTTP address.
This uses strict WebSocket discovery and only looks up devices already known
to Control. It never requests a scan or tries a local port.

```python
from koheron.controller import KoheronController

with KoheronController.connect("SN12345", server="localhost:3000", model="CTL200") as ctl:
    print(ctl.get("rtact"), "Ω")
```

Both modes accept the same `model` and `firmware` requirements as the constructor.
The default timeout is one second per operation. Local identification probes
use at most 0.5 seconds per query. The full search may take longer on systems
with many ports. An identity mismatch closes the new connection.

## Basic connection

Replace the port and baud rate with your board's values. This CTL200 example
prints the board identity, inspects the `rtact` command and reads the
thermistor resistance in ohms.

```python
from koheron.controller import KoheronController

with KoheronController("/dev/ttyUSB0", baudrate=460800, model="CTL200") as ctl:
    print(ctl.actual_model, ctl.actual_version, ctl.actual_serial)
    print(ctl.command_info("rtact"))
    print(f"Thermistor resistance: {ctl.get('rtact')} Ω")
```

| Argument | Default | Meaning |
| --- | --- | --- |
| `port` | None | Required for direct serial access; omitted when providing `transport` |
| `baudrate` | `115200` | Serial baud rate for a known port. The constructor uses only this rate. |
| `timeout` | `1.0` | Direct serial response timeout in seconds |
| `firmware` | `"any"` | Accept detected firmware, or require `"v0"` or `"v1"` |
| `model` | None | Optional base product or exact hardware variant |
| `transport` | None | Existing transport to use instead of opening a serial port |

The model and firmware requirements are checked during construction. A mismatch
raises `FirmwareIdentificationError`. For example, `model="CTL200"` accepts
`CTL200-2-B-400`, while `model="CTL20"` rejects it. Pass the full variant for
an exact match. The full model is available as `actual_model`.

The context manager closes the transport on exit, including when an operation
raises. `close()` is safe to call repeatedly. Failed or interrupted controller
initialization also closes the transport. This includes a transport supplied by
the caller. Closing the connection does not send output-disable or `save`
commands; choose those actions explicitly for your application.

## Find measurements on your board

Use the installed command definitions to explore a product before connecting.
This example looks up a CTL200 command without opening a port.

```python
from koheron.controller import load_api_for_firmware

profile = load_api_for_firmware("CTL200", "v1")
info = profile.get_command("rtact")
print(info.description, info.unit)
print("Readable", info.readable, "Writable", info.writable)
```

For `rtact` this prints `Sensor resistance Ω` and
`Readable True Writable False`. To explore another board, choose a
[model and firmware generation](api.md#supported-serial-products).

Installed profiles reuse parsed command definitions within the Python process.
Custom profiles loaded with `load_api_from_path()` are read from disk on each call.

To find readable commands with units on the board in front of you, use its
port and baud rate in this script. It only inspects the command list and
metadata. Some readable commands are settings.

```python
from koheron.controller import KoheronController

with KoheronController("COM3", baudrate=115200) as ctl:
    print(ctl.actual_model, ctl.actual_version, ctl.actual_serial)
    for name in sorted(ctl.commands()):
        info = ctl.command_info(name)
        if info.readable and info.unit:
            print(f"{name:12} {info.unit:6} {info.description or ''}")
```

### Compare a target with its measurement

The following example takes five CTL200 readings through a running Control
server. Replace `12345` with the controller serial. A positive difference
means the measured resistance is higher than the target. Each pair consists
of two sequential reads.

```python
import time

from koheron.controller import KoheronController

with KoheronController.connect("12345", model="CTL200", server="localhost:3000") as ctl:
    for sample in range(5):
        if sample:
            time.sleep(1)
        target = ctl.get_float("rtset")
        measured = ctl.get_float("rtact")
        print(f"Sample {sample + 1}  {measured:.1f} Ω  difference {measured - target:+.1f} Ω")
```

With a direct connection, use the [known-port constructor](#basic-connection)
in the `with` line. To keep a recording for later analysis, see
[logging to CSV](cli.md#log-ctl200-readings).

## Generic command API

Use the same workflow over [serial](#basic-connection) or
[Koheron Control](#control-websocket-ipc). Keep one connection open.

1. Call `ctl.commands()` to list the commands available on your board.
2. Check `ctl.command_info(name)` for access, units and limits. Read a scalar
   with `ctl.get(name)`. For a read-only task, stop here.
3. Before writing, read any named limits from the board. The client checks
   fixed numeric bounds automatically.
   `ctl.set(name, value)` validates access and
   returns `None`. Read the setting back with `ctl.get(name)` when readable.
   A timeout can mean the write took effect. Check the state before retrying.

For CTL200 and CTL300E, `rtset` is the requested thermistor resistance and
`rtact` is the measured resistance, both in ohms. The following CTL200
function checks the board's current limits and returns the applied setpoint.
The measurement may still be settling.

```python
def set_resistance(ctl, ohms):
    if not ctl.get("rtmin") <= ohms <= ctl.get("rtmax"):
        raise ValueError("Setpoint outside the configured resistance limits")
    ctl.set("rtset", ohms)
    return ctl.get("rtset")
```

Call `set_resistance(ctl, target_ohms)` inside the `with` block when you want
to change the setpoint. Saving settings with `ctl.save()` is a separate action.

Boolean settings accept Python and NumPy booleans, numeric scalars
equal to 0 or 1, and the strings `"0"` and `"1"`. The controller receives
`0` or `1`.

Use `get_values(name, expected=N)` for multiple numeric values and
`set_values(name, *values)` for multi-value writes. `set_values()` checks write
access but leaves argument formatting and value validation to the caller and
firmware.

For hexadecimal commands, `get()` returns an integer and `set()` sends an
integer value as hexadecimal. String values are interpreted as hexadecimal too:
for V1 `errmsk`, `ctl.set("errmsk", 0x20)` and `ctl.set("errmsk", "20")` both send
`errmsk 20`. Error masks must be in the range `0` through `0xffffffff`.

`errclr(mask)` clears only the error bits selected by an integer mask on both
V0 and V1. For example, `ctl.errclr(0x20)` sends `errclr 20`; a zero mask clears
no bits. Calling `ctl.errclr()` clears all clearable error bits. Review the
reported condition before clearing it; an error can return if its cause remains.
Masks must be integers from `0` through `0xffffffff`; invalid masks are rejected
before transmission. Clearing is never automatically retried after a timeout.
On V1, `set("errclr", mask)` and `set_errclr(mask)` also send hexadecimal masks;
their string arguments follow the hexadecimal convention described above.

## Dynamic attribute API

Prefer `get()` and `set()` in scripts. Existing code can also read a scalar
with `ctl.rtact()` or write one with `ctl.rtset(10000.0)`, `ctl.set_rtset(10000.0)`
or `ctl.rtset = 10000.0`. These writes use the same validation as `set()`.
Method calls return the parsed reply. Assignment discards it and raises
`AttributeError` for unknown commands.

CTL200's `lckon` is an integer configuration mask on both V0 and V1: bit 0
controls interlock protection, bit 1 inverts polarity, and bit 2 selects laser
ON/OFF switching from the interlock input. Modes `4` and `6` select switching
with the two input polarities. The CTL200 profile accepts masks from 0 to 7;
other products retain their own firmware-specific limits. Firmware may normalize
combinations of bits, so use the returned value when checking the applied mode.

## Low-level command API

```python
from koheron.controller import KoheronController

with KoheronController("/dev/ttyUSB0", baudrate=460800, model="CTL200") as ctl:
    print(ctl.command("version"))
    print(ctl.actual_serial)
```

`save()` persists the public configuration in EEPROM. Setting a value does not
automatically save it.

`command()` sends a raw command to the controller. Use it for commands that do
not fit `get()` or `set()`; it does not apply metadata validation. The `get()`,
`set()`, and scalar attribute APIs provide value, range, and access validation.

`ctl.actual_serial` returns the board's serial number as a string, such as
`"12345"`. It uses the initial `IDN?` reply when available, otherwise it reads
and caches the legacy `serial` reply on first use. If your script must target
a particular board, `ctl.require_serial("12345")` raises `DeviceIdentityError`
when the reported serial differs.
The CLI exposes it as `--expect-serial` for `controller describe`.
See [CLI usage](cli.md).

## Metadata model

`KoheronController` uses a firmware-specific metadata path. V0 command metadata
is hardcoded in per-model package files because V0 has no command-listing
protocol. The V0 profiles cover CTL20, CTL200, CTL300E, CTL300P, DRV700,
DRV800, HTC200, and TEC200. For V1, packaged public profiles cover those
products plus CTL300A and are intersected with the board's live command list
during connection.

The V0 profiles describe the supported product commands and their limits.
For example, `save` is a write-only action. See [`api.md`](api.md) for details
of profile selection and response formats.

The package contains the generated command metadata required at runtime.

Use `ctl.command_info("rtact")` to inspect a command's immutable `CommandInfo`,
including its access mode, response format, unit, description, and limits.
This returns the metadata selected for the connected firmware without querying
the device again. A missing command raises `UnknownCommandError`.

## Timeouts and retries

`KoheronController` retries `IDN?` and readable commands explicitly marked
`retry_safe` in metadata, with at most three total attempts after
`TransportTimeoutError`. Retries apply only when no arguments are supplied.
Readability alone does not enable retries; `command_info(name).retry_safe`
reports the selected policy. A repeated measurement may return a newer sample.

Writes, actions, and unclassified raw commands are sent once. A timeout after a
write does not establish whether the board applied it. Inspect the setting or
device state before deciding whether to issue another write.

After a serial timeout, the transport drains stale input before the next
transaction. If input keeps arriving, recovery stops after 256 reads or two
seconds, allowing the current read to finish. It raises `TransportError` without
writing the next command. A later call tries to drain the input again.
Recovery never resends the failed command. The timeout is
not a deadline for an entire script or a sequence of retry attempts.

## Binary status

V1 firmware supports the delta-status protocol. `delta_status()` discovers the
layout from `fmtlist` and the current `stmsk`, then reconstructs complete active
snapshots from CRC-checked changes. It does not select fields or write settings.
Only fields selected by `stmsk`, plus `crc16`, appear in the returned named tuple.

```python
from koheron.controller import KoheronController

with KoheronController(
    "/dev/ttyUSB0", baudrate=460800, firmware="v1", model="CTL300E"
) as ctl:
    status = ctl.delta_status()
    print(status._asdict())
```

Access `status.rtact` only when `rtact` is selected. `stmsk` must select at least
one supported field, and the full snapshot must fit the 255-byte frame limit.
Writing `stmsk` through the same controller invalidates its cached layout.

A CRC failure raises `StatusCrcError` and clears the cached sample; the next
call requests a full snapshot using the known layout. Other malformed replies
invalidate the layout as well. Recovery from a missing delta baseline may
resynchronize within the call; callers must still handle status and transport
exceptions. V0 firmware has no binary status; use scalar reads instead.

The low-level `command()` method remains available for product-specific commands.
Binary commands should be accessed explicitly rather than through dynamic
attributes.

## V1 sequencer programs

V1 controllers expose the live status and writable-command schemas required by
the native KSEQ format. Compile source against those schemas and upload it with
byte-for-byte verification:

```python
from pathlib import Path

from koheron.controller import KoheronController

source = Path("examples/count_to_five.seq").read_text()
with KoheronController(
    "/dev/ttyUSB0", baudrate=460800, firmware="v1", model="CTL300E"
) as ctl:
    image = ctl.upload_sequence(source, start=True)
    print(image.instructions)
```

`sequencer_schema()` returns the captured schema, `compile_sequence()` compiles
without transferring, and `upload_sequence(..., start=True)` requests a start only
after all 32 user-memory pages have been read back successfully. Firmware loads
the program asynchronously after accepting that request. Use `ctl.get("seqstat")` to check
its execution state. Upload requires a direct serial transport with user-memory
page access. Standalone
`compile_sequence(source, fmtlist, fmtseq)` and `validate_sequence_image()` are
available when no controller is connected. Compilation and transfer failures
raise `SequencerCompileError` and `SequencerTransferError` respectively.
See [the sequencer guide](sequencer.md) for source syntax, instruction forms,
status values, and offline compilation.

## Transport model

The serial transport supports:

- one command at a time;
- CR/LF command termination;
- command echo filtering;
- prompt-terminated text replies;
- raw binary replies, including sized status frames;
- input recovery after a timeout or malformed binary reply.

Bus mode, background polling, and asynchronous operation are not part of this
library's synchronous transport API.

## Error handling

```python
from koheron.controller import (
    CommandAccessError,
    KoheronController,
)

try:
    with KoheronController("/dev/ttyUSB0", baudrate=460800, model="CTL200") as ctl:
        ctl.set("rtact", 10000.0)  # deliberately invalid: rtact is read-only
except CommandAccessError as exc:
    print(f"Invalid command access: {exc}")
```

| Exception | Meaning |
| --- | --- |
| `UnknownCommandError` | A metadata-based operation names an unavailable command |
| `CommandAccessError` | A read targets a write-only command, or a write targets a read-only command |
| `CommandValidationError` | A helper rejects a value or response |
| `FirmwareIdentificationError` | Identity, model, firmware, or profile initialization failed |
| `DeviceIdentityError` | `require_serial()` found an exact serial mismatch |
| `UnsupportedFeatureError` | An explicit firmware capability check or guarded helper rejects an operation |
| `TransportTimeoutError` | A direct serial response timed out |
| `TransportError` | Another transport failure, invalid scalar wire data, or a Control transport request failure |
| `StatusError` | Binary schema, payload, cache, or CRC validation failed |

These exceptions derive from `KoheronControllerError`. `TransportTimeoutError`
is a subclass of `TransportError`, and `DeviceIdentityError` is a subclass of
`FirmwareIdentificationError`. Dynamic access to an unknown command method
raises Python's `AttributeError`; use `commands()` to check availability.

## Control WebSocket IPC

List active boards on the Control server without starting a scan or opening
local serial ports. Each line shows the board type and serial number.

```python
from koheron.controller import ControlClient

with ControlClient(host="localhost:3000", strict_discovery=True) as control:
    for board in control.list_devices()["activeDevices"]:
        print(board["boardType"], board["serial"])
```

Replace `12345` with the intended CTL200's serial number. Keep any leading
zeros. This reads the thermistor resistance in ohms.

```python
from koheron import KoheronController

with KoheronController.connect("12345", server="localhost:3000", model="CTL200") as ctl:
    print(ctl.get("rtact"), "Ω")
```

For a CSV recording, use [`koheron log --server`](cli.md#log-ctl200-readings).
To include disconnected boards, see [control_discovery.py](../examples/control_discovery.py).
`scan_devices()` requests a new scan. `is_scanning()` returns `True` or `False`,
or `None` when the query fails.

### Connection details

Use the Control HTTP port (default 3000) for `ControlClient(http_port=...)`
or `ControlServerTransport(port=...)`. A port in the host string, such as
`localhost:3010`, takes precedence. The client discovers the WebSocket port
through `/wsport`. Pass `strict_discovery=True` to stop if discovery fails.

`ControlServerTransport` waits for the serial in either `activeDevices` or
`inactiveDevices` within its timeout. It does not initiate a scan.
The transport accepts an optional `SN` prefix. Pass only the digits to
`require_serial()` inside the controller session.

Set the IPC timeout on `ControlServerTransport`. The controller's serial
`baudrate` and `timeout` arguments do not configure a supplied transport.
Control forwards sized binary status requests. Unsized binary queries and
user-memory page transfers require a direct serial connection, as does
sequencer upload.

The WebSocket client repeats HTTP port discovery on each connection attempt,
including after a server restart. For IPv6, use a bracketed address such as
`[::1]:3000`. Requests
pending when a connection is lost or replaced fail rather than being replayed.
It restores the board binding before restarting an active KCS1 acquisition
subscription. Ordinary commands, including writes, are never replayed as part
of that recovery.
`ControlServerTransport` reports IPC request failures as `TransportError`;
the controller's serial-timeout retry policy does not retry them. Check device
state after an interrupted write before deciding whether to send it again.

Subscribe to the server's existing acquisition for one device.

```python
with ControlClient(host="localhost", board_serial_number="12345") as control:
    stop = control.subscribe_status(lambda sample: print(sample["statusConfig"]))
    input("Press Enter to stop")
    stop()
```

The callback runs on the receive thread. Keep it short and use a queue to
schedule synchronous requests on another thread. Calling `invoke()` on the same
client from its callback raises `RuntimeError` before sending anything. The
`koheron.controller.ipc` logger reports callback exceptions and the remaining
callbacks still run.

Each sample includes a timestamp, sequence,
schema revision, quality flags and annotated status/configuration values. Check
`stale` before using a reading as current. The disposer is idempotent, and closing
the client also stops its subscription. A transport's `subscribe_status()` has
the same one-active-subscription lifetime and is released when the transport
closes. Remote `koheron live` uses this stream automatically; direct serial
connections continue to use firmware delta reads.

On ALPHA250, connect to the Control HTTP port. The FPGA instrument RPC port
serves a different protocol.

```python
from koheron.controller import ControlServerTransport, KoheronController

transport = ControlServerTransport("1001", host="192.0.2.2", port=3100)
with KoheronController(transport=transport) as ctl:
    print(ctl.delta_status())
```

Replace the host, port and serial number with those from your setup. Delta reads
use the one-byte raw size prefix; other `query_binary_sized()` reads use the
two-byte little-endian prefix. The client validates the frame and status CRC.
Server-side ASCII failures retain their error detail and raise `TransportError`,
while a successful empty text reply remains an empty string.

## Firmware compatibility layers

Use `BasicController` when the firmware generation or product metadata is
unknown. It uses only raw/common commands and can identify the firmware before
selecting optional features:

```python
from koheron.controller import BasicController, PySerialTransport

with BasicController(PySerialTransport("/dev/ttyUSB0")) as ctl:
    print(ctl.info)
    print(ctl.capabilities)
    print(ctl.command("tact"))
```

Identification prefers the complete `IDN?` response used by current firmware,
so V1 devices do not need to support the legacy readable `model` command. For
older firmware with an incomplete `IDN?` response, the client falls back to the
individual `version`, `model`, and `serial` commands.

V1-only operations should be guarded explicitly:

```python
ctl.require("delta_status")
```

Unsupported features raise `UnsupportedFeatureError`; incomplete
identification raises `FirmwareIdentificationError`. Product-specific typed
commands remain available through `KoheronController` after selecting matching
metadata.


## Firmware uploads through Control

Control validates the firmware signature and product, programs the controller
and verifies flash. The Python client sends the file through the existing
server connection.

```python
from koheron.controller import ControlClient

with ControlClient(host="localhost", strict_discovery=True) as control:
    with control.prepare_firmware("CTL300Pv1.2.3.hex", "10002") as upload:
        result = upload.upload(timeout=300, progress=print)
```

For a manual adapter, enter the ROM bootloader after `prepare_firmware()` and
before `upload()`, then reboot into the application after completion. Preparation
releases application acquisition for this handoff. For shared hardware, follow
your site's access and update procedures. The server manages any connected XTB300 adapter.

Files are limited to 1 MiB. Unsigned images require explicit
`allow_unsigned=True`; invalid signatures are always rejected. Closing the
context discards the staged file after completion or an explicit start rejection.
If the upload is still active, the SDK requests cancellation only when Control
supports checking the session and staged file together. With older servers,
an interrupted upload may continue. Inspect its status in Control before
attempting another operation. Do the same if the start response is lost.
The SDK never retries a start automatically.

## XTB300 adapter discovery

Adapter identity is separate from controller identity:

```python
from koheron.controller import KoheronController, detect_serial_adapter

adapter = detect_serial_adapter("/dev/ttyACM0")  # USB metadata only; no command reports.
if adapter:
    print(adapter.product, adapter.serial, adapter.supports_status)

with KoheronController("/dev/ttyACM0", baudrate=460800) as ctl:
    print(ctl.actual_serial)  # Attached controller serial.
    print(ctl.serial_adapter)  # Local USB adapter; None for custom/IPC transports.
```

`koheron scan --json` includes `serial_adapter` for branded XTB300 UARTs while
preserving the attached controller's `serial_number`. Missing or generic USB
descriptors disable GPIO status reads.

Install the optional adapter dependencies:

```sh
python -m pip install "koheron[xtb300]"
```

On Windows, this installs HIDAPI and uses the standard Windows HID and USB serial
drivers. Keep both interfaces on their standard drivers; driver replacement is
unnecessary. Use the COM port name, for example `COM7`, in the same Python and
CLI APIs. Windows serial-port metadata omits the USB product string, so discovery
pairs its USB parent serial number with the branded HID descriptors. The HID
identity is checked again after opening, before sending any commands.

Linux uses libusb directly because the kernel MCP2221 driver can own HID without
exposing hidraw. Only the HID interface is detached temporarily; the CDC UART
stays attached. On Debian/Ubuntu, install `libusb-1.0-0`. Install the bundled
permissions rule, then reconnect the adapter:

```sh
sudo groupadd -f koheron
python -c 'from importlib.resources import files; print(files("koheron.controller").joinpath("data/99-koheron-xtb300.rules").read_text(), end="")' > /tmp/99-koheron-xtb300.rules
sudo install -m 644 /tmp/99-koheron-xtb300.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

The rule grants local-seat access and a `koheron` group fallback. For a headless
account, add it with `sudo usermod -aG koheron "$USER"` and log in again. Keep
ordinary serial port permissions (commonly the `dialout` group) as well. The USB
backend also needs system libusb and interface access on other non-Windows platforms.

## XTB300 adapter control

`koheron.adapter_control.LocalXtb300` provides `status()` on a local adapter. The transport-independent `Xtb300Adapter` protocol
and `Xtb300Status` data type let applications supply other implementations.
Status includes the adapter's identity, persistent/runtime GPIO profiles, four
GPIO levels and directions, and `alarm_level` (raw GP1, without interpreting its
polarity). A GPIO configured for another function has a `None` level/direction.
These reads issue no GPIO writes or controller UART commands. Status is a
sequence of observations, not an atomic capture of all pins and profiles.

The local backend requires exclusive external ownership of UART and HID:

```python
from koheron.adapter_control import LocalXtb300
from koheron.controller import SerialAdapterInfo

adapter = LocalXtb300(
    "/dev/ttyACM0",
    expect_adapter=SerialAdapterInfo("XTB300", "10011", "XTB300-0 V1.0.0"),
)
print(adapter.status().alarm_level)
```
