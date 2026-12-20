import pytest
from serial_support import QuerySerial

from koheron.controller import (
    BasicController,
    CommandValidationError,
    FirmwareIdentificationError,
    FirmwareInfo,
    KoheronController,
    TransportError,
    TransportTimeoutError,
    UnsupportedFeatureError,
)


def test_v0_basic_controller_identifies_and_rejects_v1_feature():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL200,12345,V0.19",
            "version": "V0.19",
            "model": "CTL200",
            "serial": "12345",
            "tact": "25.0",
        }
    )
    ctl = BasicController(uart.transport)

    assert ctl.info.version == "V0.19"
    assert ctl.info.major_version == 0
    assert ctl.capabilities.v1_extensions is False
    assert uart.sent_lines == ["IDN?"]
    assert ctl.command("tact") == "25.0"
    with pytest.raises(UnsupportedFeatureError, match="delta_status.*V0.19"):
        ctl.require("delta_status")


def test_v1_basic_controller_exposes_extended_capabilities():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL300E,10003,V1.0-rc48",
            "version": "V1.0-rc48",
            "model": "CTL300E",
            "serial": "10003",
        }
    )
    ctl = BasicController(uart.transport)

    assert ctl.capabilities.v1_extensions is True
    assert ctl.capabilities.delta_status is True
    assert uart.sent_lines == ["IDN?"]
    ctl.require("delta_status")


def test_basic_controller_falls_back_to_legacy_identity_commands():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL200",
            "version": "V0.19",
            "model": "CTL200",
            "serial": "12345",
        }
    )

    info = BasicController(uart.transport).identify()

    assert info == FirmwareInfo(None, "CTL200", "12345", "V0.19")
    assert uart.sent_lines == ["IDN?", "version", "model", "serial"]


def test_basic_controller_reports_incomplete_identification():
    ctl = BasicController(QuerySerial({"IDN?": "Koheron,CTL200"}).transport)
    with pytest.raises(FirmwareIdentificationError, match="Incomplete firmware identification"):
        ctl.identify()


def test_v1_errors_are_reconstructed_from_errlist():
    uart = QuerySerial(
        {
            "model": "CTL300E",
            "version": "V1.0",
            "help": "model r s\nversion r s\nerrlist r s\nlason rw u\nerr r x\nfmtlist r s\nstmsk rw x\nexample rw f",
            "errlist": "FIRST_ERROR\nSECOND_ERROR",
            "err": "2",
        }
    )
    ctl = KoheronController(transport=uart.transport)

    assert ctl.Errors.FIRST_ERROR == 0
    assert ctl.Errors.SECOND_ERROR == 1
    assert ctl.error_names == {0: "FIRST_ERROR", 1: "SECOND_ERROR"}
    assert ctl.err() == 2
    assert "errlist" in uart.sent_lines
    assert "lason" in ctl.commands()
    assert not {"errlist", "fmtlist", "stmsk", "example"}.intersection(ctl.commands())
    assert not hasattr(ctl, "set_example")


def test_v1_controller_exposes_current_commands_and_preserves_validation():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL300E,10003,V1.0-rc56",
            "version": "V1.0-rc56",
            "help": "ila0 rw f\nila1 rw f\nlason rw u\ntact r f\ntset rw f",
            "errlist": "CMD_INVALID_ARG",
            "tact": "24.5",
        }
    )
    ctl = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    assert {"ila0", "ila1", "tact", "tset"} <= set(ctl.commands())
    assert ctl.tact() == pytest.approx(24.5)
    ctl.set("ila0", 12.5)
    assert uart.sent_lines[-1] == "ila0 12.5"
    with pytest.raises(CommandValidationError, match="boolean"):
        ctl.set("lason", 2)


def test_v1_ctl300a_uses_its_current_public_profile():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL300A-2-200,10003,V1.0-rc56",
            "version": "V1.0-rc56",
            "help": "pulse rw u\ntact r f\ntset rw f",
            "errlist": "CMD_INVALID_ARG",
        }
    )

    ctl = KoheronController(transport=uart.transport, firmware="v1", model="CTL300A")

    assert {"pulse", "tact", "tset"} <= set(ctl.commands())
    ctl.set("pulse", True)
    assert uart.sent_lines[-1] == "pulse 1"


def test_controller_prefers_model_from_complete_idn_reply():
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL300E-2-200,10004,V1.0-rc50",
            "model": "cmd unknown",
            "version": "V1.0-rc50",
            "help": "version r s\nerrlist r s\nlason rw u\nerr r x",
            "errlist": "CMD_UNKNOWN",
        }
    )

    ctl = KoheronController(transport=uart.transport, firmware="v1", model="CTL300E")

    assert ctl.actual_model == "CTL300E-2-200"
    assert "model" not in uart.sent_lines


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_controller_closes_transport_when_initial_identification_fails(cleanup_fails):
    class BrokenSerial(QuerySerial):
        def write(self, payload):
            raise TransportError("serial link failed")

        def close(self):
            super().close()
            if cleanup_fails:
                raise RuntimeError("close failed")

    uart = BrokenSerial({})

    with pytest.raises(TransportError, match="serial link failed"):
        KoheronController(transport=uart.transport)

    assert uart.closed


@pytest.mark.parametrize("expected", ["CTL20", "CTL300E", "CTL200-2-B-40"])
def test_controller_closes_transport_when_model_validation_fails(expected):
    uart = QuerySerial(
        {
            "IDN?": "Koheron,CTL200-2-B-400,12345,V0.19",
            "version": "V0.19",
        }
    )

    with pytest.raises(FirmwareIdentificationError, match="Expected.*CTL200-2-B-400"):
        KoheronController(transport=uart.transport, model=expected)

    assert uart.closed


@pytest.mark.parametrize("firmware,command", [
    ("V0.19", "IDN?"), ("V0.19", "version"),
    ("V1.0", "help"), ("V1.0", "errlist"),
])
@pytest.mark.parametrize("failure", [KeyboardInterrupt(), SystemExit(2)])
@pytest.mark.parametrize("close_fails", [False, True])
def test_interrupted_initialization_closes_transport(firmware, command, failure, close_fails):
    class InterruptedSerial(QuerySerial):
        def reply(self, line):
            if line == command:
                raise failure
            return super().reply(line)

        def close(self):
            super().close()
            if close_fails:
                raise RuntimeError("close failed")

    uart = InterruptedSerial({
        "IDN?": f"Koheron,CTL200,12345,{firmware}", "version": firmware,
        "help": "serial r u", "errlist": "CMD_UNKNOWN",
    })

    with pytest.raises(type(failure)) as raised:
        KoheronController(transport=uart.transport)

    assert raised.value is failure
    assert uart.closed


@pytest.mark.parametrize("firmware", ["0.2", "V1.0"])
def test_ctl300p_current_limit_is_numeric(firmware):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL300P,10009,{firmware}", "version": firmware,
        "help": "ilmax rw f", "errlist": "CMD_UNKNOWN", "ilmax": "3200.0",
    })
    with KoheronController(transport=uart.transport) as ctl:
        value = ctl.ilmax()
        assert type(value) is float
        assert value == pytest.approx(3200.0)
        assert uart.sent_lines[-1] == "ilmax"


MEASUREMENT_COMMANDS = {
    "CTL20": "rtact itec vtec tjunc iphd tboard vpos vneg vlaser ilmon".split(),
    "CTL300E": "rtact itec vtec vstec tjunc iphd ain tboard vbus ibus vlaser ilmon vslmon".split(),
    "CTL300P": "rtact itec vtec vstec iphd ain tboard vbus ibus vlaser ilmon vslmon".split(),
}


@pytest.mark.parametrize("firmware", ["0.16", "V1.0"])
@pytest.mark.parametrize("model,command", [
    (model, command) for model, commands in MEASUREMENT_COMMANDS.items() for command in commands
])
def test_measurements_are_typed_through_public_api(model, command, firmware):
    uart = QuerySerial({
        "IDN?": f"Koheron,{model},123,{firmware}", "version": firmware,
        "help": f"{command} r f", "errlist": "CMD_UNKNOWN", command: "4.99137",
    })
    with KoheronController(transport=uart.transport) as ctl:
        info = ctl._command_info(command)
        assert info is not None and info.retry_safe
        assert type(ctl.get(command)) is float
        assert getattr(ctl, command)() == pytest.approx(4.99137)


@pytest.mark.parametrize("firmware", ["0.16", "V1.0"])
def test_bias_selection_is_an_integer(firmware):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL300E,123,{firmware}", "version": firmware,
        "help": "bsel r u", "errlist": "CMD_UNKNOWN", "bsel": "1",
    })
    with KoheronController(transport=uart.transport) as ctl:
        assert type(ctl.bsel()) is int
        assert ctl.bsel() == 1


@pytest.mark.parametrize("firmware", ["0.16", "V1.0"])
@pytest.mark.parametrize("mask", [0, 0xA5, 0x80000000, 0xFFFFFFFF])
def test_clear_errors_preserves_the_requested_mask(firmware, mask):
    wire = "errclr" if firmware == "V1.0" and mask == 0xFFFFFFFF else f"errclr {mask:x}"
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL20,123,{firmware}", "version": firmware,
        "help": "errclr w", "errlist": "CMD_UNKNOWN", wire: f"{mask:x}",
    })
    with KoheronController(transport=uart.transport) as ctl:
        sent_before = len(uart.sent_lines)
        assert ctl.errclr(mask) == mask
        assert uart.sent_lines[sent_before:] == [wire]
    assert uart.closed


@pytest.mark.parametrize("firmware,wire", [("0.16", "errclr ffffffff"), ("V1.0", "errclr")])
@pytest.mark.parametrize("reply,expected", [("", 0), ("ffffffff", 0xFFFFFFFF)])
def test_clear_errors_without_mask_keeps_clear_all_syntax(firmware, wire, reply, expected):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL20,123,{firmware}", "version": firmware,
        "help": "errclr w", "errlist": "CMD_UNKNOWN", wire: reply,
    })
    with KoheronController(transport=uart.transport) as ctl:
        sent_before = len(uart.sent_lines)
        assert ctl.errclr() == expected
        assert uart.sent_lines[sent_before:] == [wire]


@pytest.mark.parametrize("firmware", ["0.16", "V1.0"])
@pytest.mark.parametrize("mask", [-1, 0x100000000, 1.5, float("nan"), float("inf"), True, "a5", None])
def test_clear_errors_rejects_invalid_masks_before_sending(firmware, mask):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL20,123,{firmware}", "version": firmware,
        "help": "errclr w", "errlist": "CMD_UNKNOWN",
    })
    with KoheronController(transport=uart.transport) as ctl:
        sent_before = list(uart.sent_lines)
        with pytest.raises(CommandValidationError, match="32-bit unsigned integer"):
            ctl.errclr(mask)
        assert uart.sent_lines == sent_before


@pytest.mark.parametrize("firmware", ["0.16", "V1.0"])
def test_clear_errors_timeout_never_retries_or_falls_back_to_clear_all(firmware):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL20,123,{firmware}", "version": firmware,
        "help": "errclr w", "errlist": "CMD_UNKNOWN", "errclr a5": None,
    })
    with pytest.raises(TransportTimeoutError):
        with KoheronController(transport=uart.transport) as ctl:
            sent_before = len(uart.sent_lines)
            ctl.errclr(0xA5)
    assert uart.sent_lines[sent_before:] == ["errclr a5"]
    assert uart.closed


def test_identification_recovers_from_boot_timeout():
    class BootSerial(QuerySerial):
        def reply(self, line):
            if len(self.sent_lines) == 1:
                return None
            return super().reply(line)

    uart = BootSerial({"IDN?": "Koheron,CTL20,123,0.16", "version": "0.16"})
    with KoheronController(transport=uart.transport):
        assert uart.sent_lines[:2] == ["IDN?", "IDN?"]


@pytest.mark.parametrize("command,args,attempts", [
    ("ibus", (), 3), ("save", (), 1), ("errclr", (), 1),
    ("lason", (1,), 1), ("example", (), 1), ("ibus", (1,), 1),
    ("serial", (), 1),
])
def test_timeouts_retry_only_explicitly_safe_observations(command, args, attempts):
    uart = QuerySerial({"IDN?": "Koheron,CTL300E,123,0.16", "version": "0.16"})
    ctl = KoheronController(transport=uart.transport)
    calls = []

    def timeout(line):
        calls.append(line)
        raise TransportTimeoutError("timeout")

    uart.reply = timeout
    with pytest.raises(TransportTimeoutError):
        ctl.command(command, *args)
    assert len(calls) == attempts
    ctl.close()


def test_close_is_idempotent_and_handles_partial_initialization():
    ctl = KoheronController.__new__(KoheronController)
    ctl.close()
    ctl.close()
    uart = QuerySerial({"IDN?": "Koheron,CTL20,123,0.16", "version": "0.16"})
    ctl = KoheronController(transport=uart.transport)
    calls = []
    uart.close = lambda: calls.append("close")
    ctl.close()
    ctl.close()
    assert calls == ["close"]


@pytest.mark.parametrize("firmware", ["V0.2", "V1.0"])
@pytest.mark.parametrize("command,reply", [
    ("ibus", "0.058429"), ("vbus", "24.0"), ("tboard", "23.5"),
    ("tjunc", "25.5"), ("imon", "500.0"), ("vmon", "5.0"),
    ("vdrop", "1.0"), ("rtact", "10000.0"), ("ain", "0.25"),
    ("ainfs", "10.33"), ("imin", "0.0"),
    ("imax", "600.0"), ("imodgain", "0.0"),
])
def test_drv700_decimal_responses_use_explicit_numeric_types(firmware, command, reply):
    uart = QuerySerial({
        "IDN?": f"Koheron,DRV700,10010,{firmware}", "version": firmware,
        "help": f"{command} r f", "errlist": "CMD_UNKNOWN", command: reply,
    })
    with KoheronController(transport=uart.transport) as ctl:
        value = getattr(ctl, command)()
        assert type(value) is float
        assert value == pytest.approx(float(reply))
        assert uart.sent_lines[-1] == command
        if command == "ibus":
            assert value * 1e3 == pytest.approx(58.429)


@pytest.mark.parametrize("version", ["V0.19", "V1.0"])
def test_serial_guard_preserves_identity_text_and_avoids_legacy_reads(version):
    from koheron.controller import DeviceIdentityError

    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200,00123,{version}", "version": version,
        "help": "lason rw u", "errlist": "ERROR",
    })
    with KoheronController(transport=uart.transport) as ctl:
        assert ctl.actual_serial == "00123"
        ctl.require_serial("00123")
        with pytest.raises(DeviceIdentityError, match="Expected serial '123', got '00123'"):
            ctl.require_serial("123")
        assert "serial" not in uart.sent_lines
        assert not any(line.startswith("lason") for line in uart.sent_lines)
    assert uart.closed


def test_serial_fallback_is_lazy_and_cached_for_legacy_firmware():
    uart = QuerySerial({"IDN?": "", "model": "CTL200", "version": "V0.19", "serial": "00123\r\n"})
    with KoheronController(transport=uart.transport) as ctl:
        assert "serial" not in uart.sent_lines
        ctl.require_serial("00123")
        assert ctl.actual_serial == "00123"
        assert uart.sent_lines.count("serial") == 1
    assert uart.closed


@pytest.mark.parametrize("reply", ["", "Command unknown", "12\n34"])
def test_serial_guard_rejects_missing_or_malformed_identity(reply):
    uart = QuerySerial({"IDN?": "", "model": "CTL200", "version": "V0.19", "serial": reply})
    with KoheronController(transport=uart.transport) as ctl:
        with pytest.raises(FirmwareIdentificationError, match="Invalid serial"):
            ctl.require_serial("12345")
        assert uart.sent_lines[-1] == "serial"


@pytest.mark.parametrize("expected", ["", "12 34", "123\n", 123])
def test_serial_guard_rejects_invalid_expectation_without_extra_io(expected):
    uart = QuerySerial({"IDN?": "Koheron,CTL200,12345,V0.19", "version": "V0.19"})
    with KoheronController(transport=uart.transport) as ctl:
        before = list(uart.sent_lines)
        with pytest.raises(ValueError, match="expected serial"):
            ctl.require_serial(expected)
        assert uart.sent_lines == before


def test_boolean_writes_accept_builtin_and_numpy_scalars_but_reject_arrays():
    import numpy as np

    uart = QuerySerial({
        "IDN?": "Koheron,CTL200,00123,V1.0", "version": "V1.0",
        "help": "lason rw u", "errlist": "ERROR", "lason 0": "0", "lason 1": "1",
    })
    with KoheronController(transport=uart.transport) as ctl:
        for value in (True, 1, 0.0, "0", np.bool_(True), np.int64(0)):
            ctl.set("lason", value)
        with pytest.raises(CommandValidationError):
            ctl.set("lason", np.array([1]))
    assert uart.sent_lines[4:] == ["lason 1", "lason 1", "lason 0", "lason 0", "lason 1", "lason 0"]
