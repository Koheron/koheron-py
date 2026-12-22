# Controller commands and firmware metadata

`KoheronController` selects a profile using the board model and firmware
version. Use `ctl.commands()` to list the available commands and
`ctl.command_info(name)` to check access, units and limits.

## Supported serial products

| Products | V0 profile | V1 profile |
| --- | --- | --- |
| CTL20, CTL200, CTL300E, CTL300P, DRV700, DRV800, HTC200, TEC200 | Yes | Yes |
| CTL300A | No | Yes |

Profiles are packaged in `src/koheron/controller/data/`: `PRODUCT-api.yml` for
V0 and `PRODUCT-v1.yml` for V1. A full reported variant such as
`CTL200-2-B-400-HV` selects the base `CTL200` profile. Use
[`BasicController`](usage.md#firmware-compatibility-layers) for raw commands
when a product has no matching profile.

V0 profiles select shared definitions from `common-v0.yml`; V1 profiles use
`common-v1.yml`. Each product lists its commands and keeps complete
product-specific overrides alongside those references. The firmware generations
remain independent. `load_api_from_path()` resolves a profile's `base` relative
to the profile file, using the same loading rules as packaged profiles.

## Inspect a profile offline

Use the base product name and `"v0"` or `"v1"` from the table above. This
reads the installed package without opening a port or contacting a server.

```python
from koheron.controller import load_api_for_firmware

api = load_api_for_firmware("CTL200", "v1")
print(api.commands())
info = api.get_command("rtset")
print(info.readable, info.writable, info.unit, info.min, info.max)
```

The last line prints `True True Ω rtmin rtmax`. The two limit names refer to
settings on the board. See [checking limits and reading back a write](usage.md#generic-command-api).

A profile describes the product family. A V1 board may implement fewer commands.
Once connected, use `ctl.commands()` and `ctl.command_info(name)` to check
availability and access on that board.

## Serial control V0

V0 firmware does not provide a complete runtime command description. The
package therefore ships one hard-coded profile per supported product:

`CTL20`, `CTL200`, `CTL300E`, `CTL300P`, `DRV700`, `DRV800`, `HTC200`, and
`TEC200`.

Command names, response formats, and numeric limits follow the published
Koheron product APIs.

Some limits depend on the hardware variant or sensor mode. For example,
`HTC200.rttol` is a resistance tolerance: it is expressed in ohms and its
maximum depends on whether the board uses an NTC10K or RTD100 sensor.

The `err` command remains a hexadecimal V0 error code. The package supplies
the product-specific V0 error names. On V1 firmware, error names are rebuilt
from the board's `errlist` response.

## Serial control V1

V1 profiles cover the V0 products plus `CTL300A`. During
connection, the package intersects the selected profile with the board's live
command list, so only commands implemented by that exact firmware are
enabled. Live access cannot grant reading or writing that the packaged public
profile does not allow. The profile supplies numeric limits and flags such as
`boolean` and `sequencer`. The board supplies the current wire format.
Units and descriptions are carried by the packaged V1 metadata, checked against
the V1.2 firmware catalog. They are shared by the live REPL
workspace, the controller CLI, and the Python API without rescaling returned
values. Units remain product-specific: for example, `kprop` is expressed in V/°C
on CTL200 and A/°C on HTC200.

## Public package behavior

Use `commands()` to list the connected board's public commands and
`command_info(name)` to retrieve immutable metadata without querying the board
again. The CLI exposes the same information through
`koheron controller --port PORT --baud BAUD describe --json`.

Metadata-based reads convert scalar responses using their selected format:

| Format | Python value |
| --- | --- |
| `f` | `float` |
| `u` | `int` parsed from integer wire text |
| `x` | `int` parsed from hexadecimal wire text |
| `s` | `str` |
| `Q` | Unsigned 64-bit decimal text decoded as `int` |

Multi-value formats and binary protocols use their corresponding helpers; see
the [controller guide](usage.md). Use `actual_serial` for identity text rather
than relying on the firmware-specific numeric format of a legacy `serial`
command.

`get()`, `set()`, and scalar attribute assignment enforce public access and
validate simple values when metadata supplies the constraints. Symbolic limits,
such as another command name, require the caller to read the relevant setting.
Metadata units describe returned values; the library does not convert them to
other units. Check units for the selected product and firmware before reusing
an application across boards.

`lckon` is an integer configuration mask. Bit 0 enables interlock checking and
bit 1 inverts its polarity. For example, `ctl.set("lckon", 3)` enables checking
with inverted polarity. CTL200 accepts masks through `7` on V0 and V1. Other
V0 profiles and DRV800 on V1 accept masks through `3`. Check the connected
board's limits with `ctl.command_info("lckon")` and read the active configuration
with `ctl.get("lckon")`.

`save` is a write-only action, available as `save()`. Setting a value does not
automatically persist it. The raw `command()` method sends native syntax without
metadata validation. The `retry_safe` metadata flag applies only to explicitly
classified observations; see [timeouts and retries](usage.md#timeouts-and-retries).

## V1 commands with multiple values

Use a tuple with `set()` when a write takes two arguments. The equivalent
command methods accept separate positional arguments. Check the connected
board's limits before changing a setpoint.

| Board | Read | Write |
| --- | --- | --- |
| DRV800 | `ctl.get("ilaser")` returns all eight setpoints. `ctl.ilaser(channel)` reads one. | `ctl.set("ilaser", (channel, current_ma))` selects channel 1 through 8. |
| CTL300E | `ctl.get("ilaser")` returns both setpoints. | `ctl.set("ilaser", (ma0, ma1))` sets both. A single number sets channel 0 only. |
| TEC200 | `ctl.get("vdrop")` returns the PNP and NPN drops in volts. | `ctl.set("vdrop", (pnp_v, npn_v))` requires both values. |

The SDK rejects a single value for DRV800 current and TEC200 voltage-drop
writes before sending a command. Read back the setting to confirm the board
accepted it. A current setpoint does not measure delivered current.

On TEC200, `ctl.get("agstat")` returns seven integers followed by six floats.
The current feedback age at index 6 is an integer number of milliseconds.

## V1 diagnostics

Use `ctl.get("tms")` for integer uptime in milliseconds, `ctl.get("ecrc")` for
the EEPROM configuration CRC as an integer, and `ctl.get("profiler")` for the
multiline timing report. The SDK exposes `bdid`, `muxon` and `usrmode` as
read-only so ordinary settings edits cannot change communication or access mode.
See [sequencer registers](sequencer.md#registers) for register access.
