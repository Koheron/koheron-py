import numpy as np
import pytest
from serial_support import QuerySerial

from koheron.controller import (
    CommandAccessError,
    CommandValidationError,
    KoheronController,
    UnknownCommandError,
    load_api_for_firmware,
    load_api_from_path,
)


def controller(replies=None):
    values = {
        "model": "CTL200",
        "version": "V0.19",
        "serial": "12345",
        "rtact": "24.5",
        "rtset": "25.0",
    }
    values.update(replies or {})
    uart = QuerySerial(values)
    return KoheronController(transport=uart.transport, firmware="v0", model="CTL200"), uart


def test_read_write_permissions():
    ctl, _ = controller()
    with pytest.raises(CommandAccessError):
        ctl.set("rtact", 1)
    with pytest.raises(CommandAccessError):
        ctl.get("save")
    ctl.set("rtset", 25)
    assert ctl.get("rtset") == 25.0


@pytest.mark.parametrize("product", ["CTL300A", "CTL300P"])
@pytest.mark.parametrize("measured_supported", [False, True])
def test_ctl300_v1_measured_supply_is_distinct_read_only_and_discovered(product, measured_supported):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0",
        "version": "V1.0",
        "help": "vstec r f" + ("\nvstact r f" if measured_supported else ""),
        "errlist": "ERROR",
        "vstec": "4.5000",
        "vstact": "0.0312",
    })
    ctl = KoheronController(transport=uart.transport, firmware="v1", model=product)
    assert ctl.get("vstec") == 4.5
    if measured_supported:
        assert ctl.get("vstact") == 0.0312
        sent = list(uart.sent_lines)
        with pytest.raises(CommandAccessError):
            ctl.set("vstact", 1.0)
        assert uart.sent_lines == sent
    else:
        sent = list(uart.sent_lines)
        with pytest.raises(UnknownCommandError):
            ctl.get("vstact")
        assert uart.sent_lines == sent
    ctl.close()


@pytest.mark.parametrize(
    ("product", "command", "reply", "expected"),
    [
        ("DRV700", "tact", "24.123456", 24.123456),
        ("DRV700", "vsdmon", "4.75", 4.75),
        ("DRV700", "rawmode", "0", 0),
        ("TEC200", "agmode", "1", 1),
        ("TEC200", "agp2", "1 0 1 0.1 1 2 0.2 1 0.1", (1, 0.0, 1.0, 0.1, 1.0, 2.0, 0.2, 1.0, 0.1)),
        (
            "TEC200", "agp3", "1 0 1 0.1 1 2 0.2 2 3 0.3 1 0.1",
            (1, 0.0, 1.0, 0.1, 1.0, 2.0, 0.2, 2.0, 3.0, 0.3, 1.0, 0.1),
        ),
        (
            "TEC200", "agstat", "1 1 2 0 0 1 0 0.5 1 0.1 0 0 0",
            (1.0, 1.0, 2.0, 0.0, 0.0, 1.0, 0.0, 0.5, 1.0, 0.1, 0.0, 0.0, 0.0),
        ),
    ],
)
def test_v1_new_observations_use_firmware_response_formats(product, command, reply, expected):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0-rc57",
        "version": "V1.0-rc57",
        "help": f"{command} r",
        "errlist": "ERROR",
        command: reply,
    })
    ctl = KoheronController(transport=uart.transport, firmware="v1", model=product)

    assert ctl.get(command) == expected
    assert uart.sent_lines[-1] == command

    if command == "tact":
        sent_before = list(uart.sent_lines)
        with pytest.raises(CommandAccessError):
            ctl.set(command, 25.0)
        assert uart.sent_lines == sent_before


@pytest.mark.parametrize(
    ("product", "command", "value", "wire"),
    [
        ("HTC200", "itec", 0.25, "itec 0.25"),
        ("DRV700", "rawmode", 1, "rawmode 1"),
        ("DRV700", "rawmode", 0, "rawmode 0"),
    ],
)
def test_v1_setting_reads_and_writes_are_supported(product, command, value, wire):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0-rc57",
        "version": "V1.0-rc57",
        "help": f"{command} rw",
        "errlist": "ERROR",
        command: "0",
        wire: str(value),
    })
    ctl = KoheronController(transport=uart.transport, firmware="v1", model=product)

    assert ctl.get(command) == 0
    ctl.set(command, value)

    assert uart.sent_lines[-1] == wire


@pytest.mark.parametrize("product", [
    "CTL20", "CTL200", "CTL300A", "CTL300E", "CTL300P", "DRV700", "HTC200", "TEC200",
])
def test_v1_ntc_coefficients_are_available_through_the_product_profile(product):
    coefficients = (0.00112530872, 0.000234711888, 8e-8)
    reply = " ".join(str(value) for value in coefficients)
    wire = f"ntccal {reply}"
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0-rc58",
        "version": "V1.0-rc58",
        "help": "ntccal rw fff",
        "errlist": "ERROR",
        "ntccal": reply,
        wire: reply,
    })
    ctl = KoheronController(transport=uart.transport, firmware="v1", model=product)

    info = ctl.command_info("ntccal")
    assert info.readable and info.writable
    assert info.format == "fff"
    assert ctl.get("ntccal") == pytest.approx(coefficients)
    assert ctl.ntccal(*coefficients) == pytest.approx(coefficients)
    assert uart.sent_lines[-2:] == ["ntccal", wire]


@pytest.mark.parametrize("name", ["tecerr", "lasererr"])
def test_v1_subsystem_diagnostics(name):
    uart = QuerySerial({
        "IDN?": "Koheron,CTL300P,12345,V1.1", "version": "V1.1",
        "help": f"{name} rw x", "errlist": "ERROR", name: "2", f"{name} clr": "0",
    })
    with KoheronController(transport=uart.transport) as ctl:
        assert ctl.get(name) == 2
        ctl.set(name, "clr")
        with pytest.raises(CommandValidationError):
            ctl.set(name, 1)
        assert uart.sent_lines[-2:] == [name, f"{name} clr"]


def error_mask_controller(product="CTL200"):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0-rc58",
        "version": "V1.0-rc58",
        "help": "errmsk rw",
        "errlist": "ERROR",
        "errmsk": "ffffffff",
        "errmsk 20": "20",
    })
    return KoheronController(transport=uart.transport, firmware="v1", model=product), uart


@pytest.mark.parametrize("product", [
    "CTL20", "CTL200", "CTL300A", "CTL300E", "CTL300P", "DRV700", "DRV800", "HTC200", "TEC200",
])
def test_v1_error_mask_reads_and_writes_use_hexadecimal(product):
    ctl, uart = error_mask_controller(product)

    assert ctl.get("errmsk") == 0xFFFFFFFF
    ctl.set("errmsk", 0x20)
    assert ctl.errmsk(0x20) == 0x20
    assert uart.sent_lines[-3:] == ["errmsk", "errmsk 20", "errmsk 20"]


@pytest.mark.parametrize("value,wire", [
    (0, "0"), (0xFFFFFFFF, "ffffffff"), ("20", "20"),
    ("0x20", "20"), ("FFFFFFFF", "ffffffff"),
])
def test_v1_error_mask_accepts_integer_masks_and_hexadecimal_strings(value, wire):
    ctl, uart = error_mask_controller()

    ctl.set("errmsk", value)

    assert uart.sent_lines[-1] == f"errmsk {wire}"


@pytest.mark.parametrize("value", [-1, 0x100000000, 1.5, float("nan"), float("inf"), True, "invalid", "1.5"])
def test_v1_error_mask_rejects_invalid_masks_before_writing(value):
    ctl, uart = error_mask_controller()
    sent_before = list(uart.sent_lines)

    with pytest.raises(CommandValidationError):
        ctl.set("errmsk", value)

    assert uart.sent_lines == sent_before


@pytest.mark.parametrize("product", [
    "CTL20", "CTL200", "CTL300A", "CTL300E", "CTL300P", "DRV700", "DRV800", "HTC200", "TEC200",
])
def test_v1_error_clearing_setters_preserve_hexadecimal_masks(product):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,V1.0", "version": "V1.0",
        "help": "errclr w", "errlist": "ERROR", "errclr a5": "a5",
    })
    with KoheronController(transport=uart.transport) as ctl:
        sent_before = len(uart.sent_lines)
        ctl.set("errclr", 0xA5)
        assert ctl.set_errclr(0xA5) == 0xA5
        assert uart.sent_lines[sent_before:] == ["errclr a5", "errclr a5"]
        with pytest.raises(CommandAccessError):
            ctl.get("errclr")
        for invalid in (-1, 0x100000000, True):
            with pytest.raises(CommandValidationError):
                ctl.set("errclr", invalid)
        assert uart.sent_lines[sent_before:] == ["errclr a5", "errclr a5"]
    assert uart.closed


@pytest.mark.parametrize("name", ["agmode", "agp2", "agp3", "tmlimit", "tmtint"])
def test_tec200_observations_are_read_only(name):
    api = load_api_for_firmware("TEC200", "v1")
    info = api.get_command(name)
    assert info.readable and not info.writable


def test_save_is_public_action():
    ctl, uart = controller({"save": ""})
    assert ctl.save() == ""
    assert uart.sent_lines[-1] == "save"


def test_dynamic_write():
    ctl, uart = controller()
    ctl.rtset = 30.0
    assert uart.sent_lines[-1] == "rtset 30.0"


@pytest.fixture(params=["v0", "v1"])
def scalar_controller(request):
    firmware = request.param
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200,12345,{firmware}.19",
        "version": f"{firmware}.19",
        "help": "lason rw u\nilmax rw f\nrtact r f\nbrate rw u\nuserdata r s\nerr r x",
        "errlist": "ERROR",
        "rtact": "12.5",
        "userdata": "1e3",
        "err": "a",
        "lason 1": "1",
        "ilmax 1000": "1000.0",
        "brate 115200": "115200",
    })
    with KoheronController(transport=uart.transport, firmware=firmware, model="CTL200") as ctl:
        yield ctl, uart


def test_boolean_scalar_wire_format(scalar_controller):
    ctl, uart = scalar_controller
    for value in (True, np.bool_(True), 1.0, "1"):
        ctl.set("lason", value)
        assert uart.sent_lines[-1] == "lason 1"
    for value in (False, np.bool_(False), 0.0, "0"):
        ctl.set("lason", value)
        assert uart.sent_lines[-1] == "lason 0"


@pytest.mark.parametrize("command,value", [
    ("lason", np.array([1])), ("lason", 2), ("ilmax", -0.1), ("ilmax", 1000.1),
    ("ilmax", float("nan")), ("ilmax", float("inf")),
    ("ilmax", "invalid"), ("brate", 115200.5),
])
@pytest.mark.parametrize("prefix", ["set_", ""])
def test_scalar_method_setters_validate_before_sending(scalar_controller, command, value, prefix):
    ctl, uart = scalar_controller
    sent_before = list(uart.sent_lines)

    with pytest.raises(CommandValidationError):
        getattr(ctl, prefix + command)(value)

    assert uart.sent_lines == sent_before


def test_method_setter_rejects_read_only_command_before_sending(scalar_controller):
    ctl, uart = scalar_controller
    sent_before = list(uart.sent_lines)

    with pytest.raises(CommandAccessError, match="read-only"):
        ctl.set_rtact(1)
    with pytest.raises(CommandAccessError, match="read-only"):
        ctl.rtact(1)

    assert uart.sent_lines == sent_before


@pytest.mark.parametrize("command,value,wire,expected", [
    ("lason", True, "lason 1", 1),
    ("ilmax", 1000, "ilmax 1000", 1000.0),
    ("brate", "0x1C200", "brate 115200", 115200),
])
@pytest.mark.parametrize("prefix", ["set_", ""])
def test_scalar_method_setters_format_values_and_preserve_response(
    scalar_controller, command, value, wire, expected, prefix,
):
    ctl, uart = scalar_controller

    assert ctl.set(command, value) is None
    result = getattr(ctl, prefix + command)(value)

    assert uart.sent_lines[-2:] == [wire, wire]
    assert type(result) is type(expected)
    assert result == expected


@pytest.mark.parametrize("args", [(), (1, 2)])
def test_scalar_method_setters_reject_wrong_argument_count(scalar_controller, args):
    ctl, uart = scalar_controller
    sent_before = list(uart.sent_lines)

    with pytest.raises(TypeError, match="exactly one value"):
        ctl.set_lason(*args)

    assert uart.sent_lines == sent_before


@pytest.mark.parametrize("name", ["imon", "vmon", "vdrop"])
def test_drv800_channel_reads(name):
    uart = QuerySerial({
        "IDN?": "Koheron,DRV800,12345,V1.0", "version": "V1.0",
        "help": f"{name} r f", "errlist": "ERROR", f"{name} 2": "1.25",
    })
    with KoheronController(transport=uart.transport, model="DRV800") as ctl:
        assert getattr(ctl, name)(2) == 1.25
        assert uart.sent_lines[-1] == f"{name} 2"


def test_parameterized_reads_require_a_profile_command():
    uart = QuerySerial({
        "IDN?": "Koheron,CTL300E,12345,V1.0",
        "version": "V1.0",
        "help": "ain r f\nexample rw",
        "errlist": "ERROR",
        "ain 16": "1.25",
    })
    with KoheronController(transport=uart.transport, model="CTL300E") as ctl:
        assert ctl.ain(16) == 1.25
        assert "example" not in ctl.commands()
        with pytest.raises(UnknownCommandError):
            ctl.set("example", (1, 2, 3))
        assert uart.sent_lines[-1] == "ain 16"


def test_numeric_range_validation():
    ctl, uart = controller()
    with pytest.raises(CommandValidationError):
        ctl.set("lason", 2)
    ctl.set("lason", 1)
    assert uart.sent_lines[-1] == "lason 1"


def test_context_manager_closes():
    uart = QuerySerial({"model": "CTL200", "version": "V0.19", "serial": "12345"})
    with KoheronController(transport=uart.transport, firmware="v0", model="CTL200"):
        pass
    assert uart.closed


def test_typed_accessors_accept_converted_controller_values(scalar_controller):
    ctl, uart = scalar_controller
    assert ctl.get_text("rtact") == "12.5"
    assert ctl.get_float("rtact") == pytest.approx(12.5)
    assert ctl.get_int("userdata") == 1000
    assert ctl.get_int("err") == 0xA

    uart.replies["userdata"] = "1 2 3.5"
    assert ctl.get_values("userdata", expected=3) == (1.0, 2.0, 3.5)


@pytest.mark.parametrize("value", ["1.9", "nan", "inf", "invalid"])
def test_get_int_rejects_non_integral_values(scalar_controller, value):
    ctl, uart = scalar_controller
    uart.replies["userdata"] = value
    with pytest.raises(CommandValidationError, match="non-integer"):
        ctl.get_int("userdata")


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_float_accessors_reject_non_finite_values(scalar_controller, value):
    ctl, uart = scalar_controller
    uart.replies.update({"rtact": value, "userdata": f"1 {value}"})
    with pytest.raises(CommandValidationError, match="non-finite"):
        ctl.get_float("rtact")
    with pytest.raises(CommandValidationError, match="non-finite"):
        ctl.get_values("userdata")


def test_get_values_validates_numeric_content_and_count(scalar_controller):
    ctl, uart = scalar_controller
    uart.replies["userdata"] = "1 two"
    with pytest.raises(CommandValidationError, match="non-numeric"):
        ctl.get_values("userdata")
    uart.replies["userdata"] = "1 2"
    with pytest.raises(CommandValidationError, match="returned 2 values; expected 3"):
        ctl.get_values("userdata", expected=3)


@pytest.mark.parametrize("value", ["invalid", float("nan"), float("inf"), True])
def test_numeric_setters_reject_invalid_values(value):
    ctl, uart = controller()

    with pytest.raises(CommandValidationError, match="finite numeric"):
        ctl.set("rtset", value)

    assert all(not line.startswith("rtset ") for line in uart.sent_lines)


@pytest.mark.parametrize("value", [115200.5, "115200.5", float("nan"), True, 10**400, "0x" + "f" * 256])
def test_integer_setters_reject_non_integral_values(value):
    ctl, uart = controller()

    with pytest.raises(CommandValidationError):
        ctl.set("brate", value)

    assert all(not line.startswith("brate ") for line in uart.sent_lines)


def test_integer_setters_normalize_exact_numeric_values():
    ctl, uart = controller()

    ctl.set("brate", "0x1C200")
    ctl.set("brate", 115200.0)
    assert uart.sent_lines[-2:] == ["brate 115200", "brate 115200"]


def test_numeric_setters_enforce_inclusive_boundaries():
    ctl, uart = controller()

    ctl.set("ilmax", 0)
    ctl.set("ilmax", 1000)
    with pytest.raises(CommandValidationError, match="below minimum"):
        ctl.set("ilmax", -0.1)
    with pytest.raises(CommandValidationError, match="above maximum"):
        ctl.set("ilmax", 1000.1)

    assert uart.sent_lines[-2:] == ["ilmax 0", "ilmax 1000"]


def test_dynamic_attributes_reject_raw_and_read_only_commands(api_path):
    ctl, uart = controller()
    ctl._api = load_api_from_path(api_path)

    for name in ("blob", "rtact", "bad-name", "commands"):
        with pytest.raises(AttributeError):
            setattr(ctl, name, 1)


def test_misspelled_assignment_does_not_create_an_attribute():
    ctl, uart = controller()
    sent_lines = list(uart.sent_lines)
    with pytest.raises(AttributeError, match="rtste"):
        ctl.rtste = 10000
    assert not hasattr(ctl, "rtste")
    assert uart.sent_lines == sent_lines


@pytest.mark.parametrize("firmware", ["v0", "v1"])
@pytest.mark.parametrize("command", ["tboard", "rtact", "itec", "vtec", "vlaser", "iphd", "ain1", "ain2"])
def test_ctl200_measurements_return_floats(firmware, command):
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200-0-B-600,10007,{firmware}.21",
        "version": f"{firmware}.21",
        "model": "CTL200-0-B-600",
        "serial": "10007",
        command: "30.3",
        "help": f"{command} r f",
        "errlist": "ERROR",
    })
    with KoheronController(transport=uart.transport, firmware=firmware, model="CTL200") as ctl:
        value = getattr(ctl, command)()
        assert isinstance(value, float)
        assert value == pytest.approx(30.3)
        assert uart.sent_lines[-1] == command


@pytest.mark.parametrize("command", ["tmodgain", "lmodgain"])
@pytest.mark.parametrize("reply", ["0.00", "10.25", "-10.25"])
def test_ctl200_v0_modulation_gains_return_floats(command, reply):
    ctl, uart = controller({command: reply})
    with ctl:
        value = getattr(ctl, command)()
        assert isinstance(value, float)
        assert value == pytest.approx(float(reply))
        assert uart.sent_lines[-1] == command
        ctl.set(command, float(reply))
        assert uart.sent_lines[-1] == f"{command} {float(reply)}"


@pytest.mark.parametrize("product", ["CTL20", "CTL200", "CTL300E", "CTL300P", "DRV700", "DRV800"])
@pytest.mark.parametrize("firmware", ["V0.2", "V1.0"])
def test_interlock_polarity_modes_use_integer_writes_and_readbacks(product, firmware):
    uart = QuerySerial({
        "IDN?": f"Koheron,{product},12345,{firmware}",
        "version": firmware,
        "help": "lckon rw u",
        "errlist": "TEST_ERROR",
        "lckon": "3",
        **{f"lckon {mode}": str(mode) for mode in range(4)},
    })
    with KoheronController(transport=uart.transport, model=product) as ctl:
        before = len(uart.sent_lines)
        for mode in range(4):
            result = ctl.set_lckon(mode)
            assert type(result) is int
            assert result == mode
        assert ctl.lckon() == 3
        assert uart.sent_lines[before:] == ["lckon 0", "lckon 1", "lckon 2", "lckon 3", "lckon"]

        before = len(uart.sent_lines)
        maximum = 3 if product == "DRV800" or (firmware == "V0.2" and product != "CTL200") else 7
        for invalid in (-1, maximum + 1, 1.5, float("nan"), float("inf"), "invalid"):
            with pytest.raises(CommandValidationError):
                ctl.set_lckon(invalid)
        assert uart.sent_lines[before:] == []
    assert uart.closed


@pytest.mark.parametrize("firmware", ["V0.19", "V1.0"])
@pytest.mark.parametrize("mode", [4, 6])
def test_ctl200_switch_modes_use_all_public_scalar_write_apis(firmware, mode):
    wire = f"lckon {mode}"
    uart = QuerySerial({
        "IDN?": f"Koheron,CTL200,12345,{firmware}", "version": firmware,
        "help": "lckon rw u", "errlist": "TEST_ERROR",
        wire: str(mode), "lckon": str(mode),
    })
    with KoheronController(transport=uart.transport, model="CTL200") as ctl:
        before = len(uart.sent_lines)
        assert ctl.set_lckon(mode) == mode
        ctl.set("lckon", mode)
        ctl.lckon = mode
        assert ctl.get("lckon") == mode
        assert uart.sent_lines[before:] == [wire, wire, wire, "lckon"]
        before = len(uart.sent_lines)
        for invalid in (-1, 8, 4.5, float("nan"), float("inf")):
            with pytest.raises(CommandValidationError):
                ctl.set_lckon(invalid)
        assert uart.sent_lines[before:] == []


def test_ctl200_v1_switch_mode_retains_discovered_read_only_access():
    uart = QuerySerial({
        "IDN?": "Koheron,CTL200,12345,V1.0", "version": "V1.0",
        "help": "lckon r u", "errlist": "TEST_ERROR",
    })
    with KoheronController(transport=uart.transport, model="CTL200") as ctl:
        before = len(uart.sent_lines)
        with pytest.raises(CommandAccessError):
            ctl.set_lckon(4)
        assert uart.sent_lines[before:] == []
