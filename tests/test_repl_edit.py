import pytest

from koheron.controller.api import CommandInfo
from koheron.repl_edit import digit_places, editable, step_value

pytestmark = pytest.mark.extended


@pytest.mark.parametrize("text,place,direction,expected", [
    ("9.99", -2, 1, "10.00"),
    ("100.00", 2, -1, "0.00"),
    ("-0.10", -1, 1, "0.00"),
    ("0.00", -2, -1, "-0.01"),
    ("1.234567890", -9, 1, "1.234567891"),
    ("1.234", -1, 1, "1.334"),
    ("42", 0, -1, "41"),
    ("999", 1, 1, "1009"),
    ("  1.250000e-08  ", -9, 1, "0.00000001350000"),
])
def test_inline_step_applies_selected_decimal_place(text, place, direction, expected):
    assert step_value(text, place, direction) == expected


def test_digit_mapping_preserves_columns_and_excludes_sign_decimal_and_exponent():
    assert digit_places("  -2.50   ") == {3: 0, 5: -1, 6: -2}
    assert digit_places("1.250e-08 ") == {0: -8, 2: -9, 3: -10, 4: -11}
    assert digit_places("   123 ") == {3: 2, 4: 1, 5: 0}


@pytest.mark.parametrize("text", ["", "-", "NaN", "Infinity", "abc"])
def test_invalid_inline_edit_is_local_error(text):
    with pytest.raises(ValueError):
        step_value(text, 0, 1)


def test_only_public_readable_writable_scalar_fields_are_editable():
    assert editable(CommandInfo("tint", format="f"))
    assert editable(CommandInfo("lason", format="u", flags=("boolean",)))
    for options in [{"type": "R"}, {"type": "W"}, {"format": "fff"}, {"format": "x"}]:
        assert not editable(CommandInfo("example", **{"format": "f", **options}))
