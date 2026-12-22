# Library development

## Development environment

Use Python 3.10 or newer. From the repository root, create a virtual
environment and install the package in editable mode with its development tools:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

The commands below use the environment's interpreter directly, so activation is
optional. On Windows, create the environment with `py -3 -m venv .venv` and
use `.venv\Scripts\python.exe` in place of `.venv/bin/python`.

Check the installed CTL200 profiles without opening a port.

```sh
.venv/bin/python tests/controller_smoke.py
```

## Controller scope

The library provides command metadata, typed responses, firmware compatibility,
serial framing and recovery, and connection lifecycle management. Product
profiles describe the supported commands, units, access modes, and limits.
Runtime discovery selects the commands available on the connected device.

Product profiles select shared commands from `common-v0.yml` or `common-v1.yml`.
Keep definitions for each firmware generation in its own common file and complete
product-specific overrides in `PRODUCT-api.yml` (V0) or `PRODUCT-v1.yml` (V1).
Overrides replace a definition rather than merging individual fields. A product's
command list controls which shared commands it exposes. Check every referring
product when changing a shared definition, including access, formats, units,
limits, flags, and retry policy. Keep documentation section headings as YAML
comments rather than empty command entries.

Keep profiles, Python helpers, CLI output, examples, and documentation consistent
with the documented product APIs. Generic transport primitives support custom
applications and device protocols.

## Changes and validation

Use the [serial test fixtures](../tests/serial_support.py) to exercise the real
serial transport with scripted board replies. Preserve
model and firmware distinctions. Explicit V0 response formats are preferable
to inference from defaults, especially for measurements without defaults.

Library tests must exercise the public API and meaningful response types and
wire behavior. Integration tests should use the real library with a simulated
transport; permissive mocks can conceal missing methods and incorrect types.
For hardware validation, record the library revision, imported library path,
device model, firmware version, and results.

Run the checks from this repository using its development environment:

```sh
.venv/bin/python -m ruff check src tests examples
.venv/bin/python -m mypy
.venv/bin/python -m pytest --cov=koheron --cov-report=term-missing
.venv/bin/python -m build
```

The test configuration enforces a 70% project coverage floor when coverage is
collected. The full local pytest command above includes the extended REPL
scenarios. To run the same test selection as CI, using four workers:

```sh
.venv/bin/python -m pytest -q -n 4 -m 'not extended or quick'
```

The test suite uses simulated transports and does not require hardware.
The development dependencies include PyUSB for simulated XTB300 endpoint and
interface lifecycle tests; those tests never enumerate or open real USB devices.
Windows HIDAPI tests simulate COM metadata, USB identity pairing, report IDs,
timeouts and handle cleanup. CI runs simulated tests on Linux and Windows.
See [CI execution and release checks](ci.md) for the full release workflow.
Hardware validation requires explicit authorization. Tests with simulated
transports verify software behavior; report hardware validation separately.

Documentation is maintained in [the README](../README.md) and the guides in
`docs/`; short installed CLI guides live in `src/koheron/docs_cli.py`. Check
examples, option names, defaults, and units against the implementation when
editing them. Keep runnable examples in [`examples/`](../examples/README.md)
consistent with the guides.

## Firmware catalog check

The standard tests check the installed profiles without a firmware checkout.
When a V1 firmware checkout is available, generate its catalog in a dedicated
build directory and run the cross-check from the SDK root:

```sh
(cd ../firmware && .venv/bin/python -m tools.build.generate_api_yml --catalog-dir build/sdk-api)
KOHERON_FIRMWARE_CATALOG=../firmware/build/sdk-api .venv/bin/python -m pytest tests/test_firmware_catalog.py
```

The check compares product and command coverage, access, formats, units,
declared bounds and sequencer eligibility. Protocol commands and deliberate
SDK access restrictions are listed in the test. Review each new discrepancy
against the firmware handler and test the serial exchange before changing
an exception.

## Serial recovery and retries

ASCII CLI replies must contain the matching command echo and terminating prompt.
The serial transport ignores preceding boot noise or replies to other commands.
An exact command echo may start after CR, LF or NUL; CTL200 power cycles can
emit NUL-terminated UART noise without a newline. Printable prefixes still
cannot turn a substring into a matching echo. The complete echo and terminating
prompt remain required, and writes are never replayed to recover framing.
A timeout marks the transport desynchronized; the next transaction drains stale
input before writing. It does not clear input before every successful query.
`PySerialTransport.read_reply_after_echo()` is a framing primitive for extensions
that write their own requests; it performs no writes or retries. Unsized replies
must not contain the prompt delimiter inside binary payloads; use the sized
binary protocols when that is possible.

`KoheronController.command()` retries `IDN?` and explicitly marked `retry_safe`
observations at most three total attempts on transport timeout, with no arguments.
The metadata flag defaults to false. Mark only observations known to have no
side effects; readability alone is insufficient. A retried observation may be a
newer sample. Writes, actions, and unclassified raw commands are single-shot.
The transport itself never retransmits a command.

`errclr(mask)` validates a 32-bit unsigned integer and sends the requested
hexadecimal mask on both V0 and V1. Calling `errclr()` selects all bits, using
the argument-free V1 form or an explicit full mask on V0. Selective clearing
must never retry or fall back to clearing all bits.
`close()` releases the connection idempotently, including partial initialization.
Failed or interrupted controller initialization closes the connection while
preserving the original error if cleanup fails.
Station-specific output shutdown remains the caller's responsibility.
