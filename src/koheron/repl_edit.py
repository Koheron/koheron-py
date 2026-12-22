"""Decimal-place selection and immediate edits for live readings."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext

from .controller.api import CommandInfo


def is_boolean(info: CommandInfo) -> bool:
    return info.is_bool or (info.format == "u" and info.numeric_min == 0 and info.numeric_max == 1)


def editable(info: CommandInfo) -> bool:
    if info.accepts_pair:
        return False
    return info.readable and info.writable and (is_boolean(info) or info.format in {"f", "u"})


def digit_places(text: str) -> dict[int, int]:
    """Map displayed mantissa digit columns to powers of ten, including an exponent."""
    mantissa, marker, exponent = text.lower().partition("e")
    try:
        power = int(exponent) if marker else 0
    except ValueError:
        return {}
    point = mantissa.find(".") if "." in mantissa else len(mantissa.rstrip())
    return {index: point - index - (1 if index < point else 0) + power
            for index, char in enumerate(mantissa) if char.isascii() and char.isdigit()}


def step_value(text: str, place: int, direction: int) -> str:
    """Step from the displayed value using decimal arithmetic, without float drift."""
    try:
        value = Decimal(text.strip())
    except InvalidOperation as exc:
        raise ValueError("The displayed value is not a number.") from exc
    if not value.is_finite() or place not in digit_places(text).values():
        raise ValueError("Select an available digit.")
    with localcontext() as context:
        context.prec = max(50, len(text) + abs(place) + abs(value.adjusted()) + 3)
        result = value + Decimal(direction) * Decimal(10) ** place
        return format(abs(result) if result == 0 else result, "f")
