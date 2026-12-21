import pytest

from koheron.controller import (
    ApiError,
    CommandInfo,
    ControllerApi,
    UnknownCommandError,
    error_names_for_product,
    errors_for_product,
    load_api_for_firmware,
    load_api_for_product,
    load_api_from_path,
)
from koheron.controller.api import api_from_help


def test_profile_references_and_complete_overrides_resolve_from_a_local_base(tmp_path):
    (tmp_path / "shared.yml").write_text("""commands:
- command: measurement
  description: Measured voltage
  type: R
  format: f
  unit: V
- command: setting
  description: Shared setting
  type: R/W
  format: f
  unit: V
- command: unselected
  type: R
""", encoding="utf-8")
    profile = tmp_path / "profile.yml"
    profile.write_text("""base: shared.yml
commands:
- measurement
- command: setting
  type: R/W
  format: u
  min: 0
  max: 3
""", encoding="utf-8")

    api = load_api_from_path(profile)

    assert api.commands() == ["measurement", "setting"]
    assert api.get_command("measurement") == CommandInfo(
        "measurement", description="Measured voltage", type="R", format="f", unit="V",
    )
    setting = api.get_command("setting")
    assert setting.format == "u" and setting.numeric_min == 0 and setting.numeric_max == 3
    assert setting.unit is None and setting.description is None  # Overrides replace the complete definition.


def test_packaged_product_metadata_includes_common_commands():
    api = load_api_for_product("CTL300E")
    for command in ("lason", "ilaser", "vlaser", "save"):
        assert api.get_command(command).command == command
    for command in ("help", "fmtlist", "fmtseq", "stmsk", "errlist"):
        assert command not in api.commands()


@pytest.mark.parametrize(
    ("product", "commands"),
    [
        ("CTL20", {"tset", "tact", "lcksts"}),
        ("CTL200", {"tset", "tact", "kprop"}),
        ("CTL300A", {"pulse", "tset", "vldrop"}),
        ("CTL300E", {"ila0", "ila1", "tset"}),
        ("CTL300P", {"pfet", "rtec", "tset"}),
        ("DRV700", {"lcksts", "tact", "tref", "vsdon", "vsdmon", "rawmode"}),
        ("DRV800", {"lcksts", "modgain", "vslaser"}),
        ("HTC200", {"curron", "rtdmode", "vston"}),
        ("TEC200", {"rcable", "tecmode", "vtinton", "agmode", "agp2", "agp3", "agstat", "tmtint", "tmlimit"}),
    ],
)
def test_v1_profiles_include_current_public_firmware_commands(product, commands):
    api = load_api_for_firmware(product, "v1")

    assert commands | {"sequ", "seqstat", "seqerr"} <= set(api.commands())


@pytest.mark.parametrize("product,command,minimum,maximum", [
    ("CTL20", "vneg", -6.0, -4.0),
    ("DRV800", "ilaser", 0.0, 290.0),
    ("DRV800", "vslaser", 4.8, 9.0),
    ("TEC200", "rcable", 0.0, 100.0),
])
def test_v1_product_numeric_bounds(product, command, minimum, maximum):
    info = load_api_for_firmware(product, "v1").get_command(command)

    assert (info.numeric_min, info.numeric_max) == (minimum, maximum)


@pytest.mark.parametrize("command", ["vtmin", "vtmax"])
def test_tec200_model_dependent_voltage_limits_remain_writable_without_generic_bounds(command):
    info = load_api_for_firmware("TEC200", "v1").get_command(command)

    assert info.writable and info.readable
    assert info.format == "f" and info.unit == "V"
    assert info.numeric_min is None and info.numeric_max is None


def test_live_help_can_only_narrow_packaged_public_access():
    public_api = ControllerApi([
        CommandInfo("measurement", type="R"),
        CommandInfo("action", type="W"),
        CommandInfo("setting", type="R/W"),
        CommandInfo("unavailable", type="R"),
    ])

    api = api_from_help(
        "measurement rw f\naction rw f\nsetting r f\nunavailable w f\nunknown rw f",
        public_api,
    )

    assert api.get_command("measurement").type == "R"
    assert api.get_command("action").type == "W"
    assert api.get_command("setting").type == "R"
    assert "unavailable" not in api.commands()
    assert "unknown" not in api.commands()


@pytest.mark.parametrize("product,units", [
    ("CTL20", {"ilmon": "mA", "rtact": "Ω", "kprop": "V/°C"}),
    ("CTL200", {"kprop": "V/°C", "tint": "s", "tder": "s"}),
    ("CTL300A", {"itec": "A", "tact": "°C", "kprop": "V/°C"}),
    ("CTL300E", {"ila0": "mA", "ila1": "mA", "ibus": "A"}),
    ("CTL300P", {"rtec": "Ω", "vtec": "V", "tecfs": "Hz"}),
    ("DRV700", {"iout": "mA", "imodgain": "mA/V", "ainfs": "Hz"}),
    ("DRV800", {"imon": "mA", "vmon": "V", "ldelay": "ms"}),
    ("HTC200", {"kprop": "A/°C", "itec": "A", "tvlim": "V"}),
    ("TEC200", {"kprop": "V/°C", "rcable": "Ω", "tilim": "A", "tmtint": "s", "tmlimit": "°C"}),
])
def test_v1_units_follow_each_products_public_firmware_contract(product, units):
    api = load_api_for_firmware(product, "v1")
    assert {name: api.get_command(name).unit for name in units} == units


@pytest.mark.parametrize("product", ["CTL20", "CTL200", "CTL300A", "CTL300E", "CTL300P", "HTC200", "TEC200"])
def test_v1_differential_time_is_in_seconds(product):
    assert load_api_for_firmware(product, "v1").get_command("tder").unit == "s"


@pytest.mark.parametrize("product", [
    "CTL20", "CTL200", "CTL300A", "CTL300E", "CTL300P", "DRV700", "DRV800", "HTC200", "TEC200",
])
def test_v1_public_commands_have_descriptions(product):
    api = load_api_for_firmware(product, "v1")
    assert not [name for name in api.commands() if not api.get_command(name).description]
    assert api.get_command("errmsk").description == "Error mask"
    assert api.get_command("errmsk").format == "x"


def test_save_is_public_write_only_action(api_path):
    api = load_api_from_path(api_path)
    save = api.get_command("save")

    assert "save" in api.commands()
    assert save.writable
    assert not save.readable


def test_product_error_enum_is_reconstructed_from_ordered_error_list():
    errors = errors_for_product("TEC200")
    names = error_names_for_product("TEC200")

    assert errors.error_codes_num == len(names)
    assert errors.BUS_OVERCURRENT == 6
    assert names[errors.TEC_REVERSED_CURRENT] == "TEC reversed current"


def test_drv800_error_enum_matches_v0_order():
    errors = errors_for_product("DRV800")
    assert errors.error_codes_num == 20
    assert errors.WARNING_BOARD_TEMPERATURE == 7
    assert errors.LASER8_CONNECTION_FAULT == 19


def test_ctl200_v0_includes_sdk_pid_commands():
    api = load_api_for_firmware("CTL200", "v0")
    for name in ("pgain", "igain", "dgain"):
        command = api.get_command(name)
        assert command.readable and command.writable
        assert command.format == "f"
    assert api.get_command("pgain").default == "0.001"
    assert api.get_command("save").writable


@pytest.mark.parametrize("command,unit", [
    ("rtact", "Ω"), ("rtset", "Ω"), ("rtmin", "Ω"), ("rtmax", "Ω"),
    ("tact", "°C"), ("tset", "°C"), ("ttol", "°C"), ("tmodgain", "°C/V"),
    ("ilaser", "mA"), ("iphd", "mA"), ("itec", "A"), ("vtec", "V"),
    ("vlaser", "V"), ("ain1", "V"), ("ain2", "V"),
])
def test_ctl200_v1_measurements_have_firmware_specific_units_and_descriptions(command, unit):
    info = load_api_for_firmware("CTL200", "v1").get_command(command)
    assert info.unit == unit
    assert info.description


def test_ctl200_metadata_keeps_v0_and_v1_contracts_distinct():
    v0 = load_api_for_firmware("CTL200", "v0")
    v1 = load_api_for_firmware("CTL200", "v1")
    assert v0.get_command("tmodgain").unit == "Ω/V"
    assert v1.get_command("tmodgain").unit == "°C/V"
    assert not v0.get_command("vtec").writable
    assert v1.get_command("vtec").writable
    assert v1.get_command("rtset").min == "rtmin"
    assert v1.get_command("rtset").max == "rtmax"
    assert v1.get_command("rtset").default is None


def test_ctl300e_v0_includes_documented_pid_commands():
    api = load_api_for_firmware("CTL300E", "v0")
    expected = {
        "pgain": ("10.0", "100.0"),
        "igain": ("0.4", "4.0"),
        "dgain": ("0.0", "100.0"),
    }
    for name, (default, maximum) in expected.items():
        command = api.get_command(name)
        assert command.readable and command.writable
        assert command.format == "f"
        assert command.default == default
        assert command.max == maximum
    assert api.get_command("save").writable


def test_unknown_command(api_path):
    api = load_api_from_path(api_path)
    with pytest.raises(UnknownCommandError):
        api.get_command("missing")


def test_missing_type_defaults_to_read_write(api_path):
    api = load_api_from_path(api_path)
    command = api.get_command("missingtype")
    assert command.type == "R/W"
    assert command.readable
    assert command.writable


def test_non_numeric_limits_do_not_break_loading(tmp_path):
    path = tmp_path / "api.yml"
    path.write_text(
        """
commands:
  - command: symbolic
    type: R/W
    min: SYMBOLIC_MIN
    max: SYMBOLIC_MAX
    format: f
    flags: []
""",
        encoding="utf-8",
    )
    command = load_api_from_path(path).get_command("symbolic")
    assert command.numeric_min is None
    assert command.numeric_max is None


def test_duplicate_commands_are_rejected(tmp_path):
    path = tmp_path / "api.yml"
    path.write_text(
        """
commands:
  - command: rtset
    type: R/W
    format: f
    flags: []
  - command: rtset
    type: R
    format: f
    flags: []
""",
        encoding="utf-8",
    )
    with pytest.raises(ApiError, match="Duplicate command"):
        load_api_from_path(path)


@pytest.mark.parametrize("product,maximum", [
    ("CTL20", 7), ("CTL200", 7), ("CTL300A", 7), ("CTL300E", 7),
    ("CTL300P", 7), ("DRV700", 7), ("DRV800", 3),
])
def test_v1_interlock_profile_is_a_product_specific_mask(product, maximum):
    command = load_api_for_firmware(product, "v1").get_command("lckon")
    assert not command.is_bool
    assert command.format == "u" and command.writable
    assert "sequencer" in command.flags
    assert command.numeric_min == 0 and command.numeric_max == maximum


@pytest.mark.parametrize("product,maximum", [
    ("CTL20", 3), ("CTL200", 7), ("CTL300E", 3),
    ("CTL300P", 3), ("DRV700", 3), ("DRV800", 3),
])
def test_v0_interlock_profile_supports_product_specific_mask(product, maximum):
    command = load_api_for_firmware(product, "v0").get_command("lckon")
    assert not command.is_bool
    assert command.format == "u" and command.writable
    assert command.numeric_min == 0 and command.numeric_max == maximum


@pytest.mark.parametrize("product", ["CTL300A", "CTL300P"])
def test_ctl300_v1_tec_current_limit_matches_driver_ceiling(product):
    command = load_api_for_firmware(product, "v1").get_command("tilim")
    assert command.readable and command.writable
    assert command.format == "f" and command.unit == "A"
    assert "sequencer" in command.flags
    assert command.numeric_min == 0.25 and command.numeric_max == 3.0


@pytest.mark.parametrize("product", ["CTL300A", "CTL300P"])
def test_ctl300_v1_measured_supply_profile(product):
    api = load_api_for_firmware(product, "v1")
    measured = api.get_command("vstact")
    assert measured.readable and not measured.writable
    assert measured.format == "f" and measured.unit == "V"
    assert measured.retry_safe
    assert api.get_command("vstec").description == "TEC supply voltage demand"
    if product == "CTL300P":
        assert "vstact" not in load_api_for_firmware(product, "v0").commands()


def test_packaged_profiles_reuse_parsed_commands_but_local_files_stay_live(tmp_path):
    first = load_api_for_product("CTL300E")
    second = load_api_for_firmware("CTL300E", "v0")
    assert first is not second
    assert first.get_command("rtact") is second.get_command("rtact")
    assert load_api_for_firmware("CTL300E", "v1").get_command("rtact") is not first.get_command("rtact")

    path = tmp_path / "CTL300E-api.yml"
    for name in ("first", "second"):
        path.write_text(f"commands: [{name}]\n")
        assert load_api_from_path(path).commands() == [name]


def test_packaged_profiles_match_python_safe_loader(monkeypatch):
    from koheron.controller import api

    def profiles():
        api._packaged_commands.cache_clear()
        result = {}
        for product, version in api.packaged_profiles():
            profile = load_api_for_firmware(product, version)
            result[product, version] = [profile.get_command(name) for name in profile.commands()]
        return result

    try:
        installed = profiles()
        monkeypatch.delattr(api.yaml, "CSafeLoader", raising=False)
        assert profiles() == installed
    finally:
        api._packaged_commands.cache_clear()
