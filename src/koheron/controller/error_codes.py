"""Product error-code definitions shared by V0 and V1 controllers."""
from __future__ import annotations

from collections.abc import Iterable
from enum import IntEnum
from functools import lru_cache
from typing import cast

_ERROR_DEFINITIONS = {
    "CTL200": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("LASER_UNDERTEMPERATURE", "Laser temperature too low"),
        ("LASER_OVERTEMPERATURE", "Laser temperature too high"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("LASER_ON_WHILE_INTERLOCK", "Laser ON while interlock"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
    ),
    "CTL20": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("VPOS_UNDERVOLTAGE", "Positive supply undervoltage"),
        ("VPOS_OVERVOLTAGE", "Positive supply overvoltage"),
        ("VNEG_UNDERVOLTAGE", "Negative supply undervoltage"),
        ("VNEG_OVERVOLTAGE", "Negative supply overvoltage"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("LASER_UNDERTEMPERATURE", "Laser temperature too low"),
        ("LASER_OVERTEMPERATURE", "Laser temperature too high"),
        ("TEC_AMP_OVERTEMPERATURE", "TEC amplifiers temperature too high"),
        ("LDO_OVERTEMPERATURE", "LDO temperature too high"),
        ("LASER_DRIVER_OVERTEMPERATURE", "Laser driver temperature too high"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("LASER_ON_WHILE_INTERLOCK", "Laser ON while interlock"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
    ),
    "CTL300E": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Supply undervoltage"),
        ("BUS_OVERVOLTAGE", "Supply overvoltage"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("LASER_UNDERTEMPERATURE", "Laser temperature too low"),
        ("LASER_OVERTEMPERATURE", "Laser temperature too high"),
        ("LASER_OVERVOLTAGE", "Laser overvoltage"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("TEC_AMP_OVERTEMPERATURE", "TEC amplifiers temperature too high"),
        ("LASER_ON_WHILE_INTERLOCK", "Laser ON while interlock"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
        ("LASER_ON_WHILE_TURNING_OFF", "Laser ON while turning off"),
        ("LASER_DAC_OVERFLOW", "Laser DAC overflow"),
        ("LASER_OVERCURRENT", "Laser overcurrent"),
        ("BOARD_MODEL_UNKNOWN", "Board model unknown"),
    ),
    "CTL300P": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Supply undervoltage"),
        ("BUS_OVERVOLTAGE", "Supply overvoltage"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("LASER_UNDERTEMPERATURE", "Laser temperature too low"),
        ("LASER_OVERTEMPERATURE", "Laser temperature too high"),
        ("LASER_OVERVOLTAGE", "Laser overvoltage"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("LASER_ON_WHILE_INTERLOCK", "Laser ON while interlock"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
        ("LASER_ON_WHILE_TURNING_OFF", "Laser ON while turning off"),
        ("LASER_DAC_OVERFLOW", "Laser DAC overflow"),
        ("LASER_OVERCURRENT", "Laser overcurrent"),
        ("BOARD_MODEL_UNKNOWN", "Unknown board model"),
        ("FET_OVERPOWER", "Excessive FET power dissipation"),
    ),
    "HTC200": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Bus undervoltage"),
        ("BUS_OVERVOLTAGE", "Bus overvoltage"),
        ("BUS_OVERCURRENT", "Bus overcurrent"),
        ("BUS_OVERPOWER", "Bus overpower"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("LOAD_UNDERTEMPERATURE", "Load temperature too low"),
        ("LOAD_OVERTEMPERATURE", "Load temperature too high"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("FET_OVERTEMPERATURE", "FET overtemperature"),
        ("BOARD_MODEL_UNKNOWN", "Board model unknown"),
        ("TVLIM_LOWERED", "Heater voltage limit lowered"),
    ),
    "TEC200": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Bus undervoltage"),
        ("BUS_OVERVOLTAGE", "Bus overvoltage"),
        ("BUS_OVERCURRENT", "Bus overcurrent"),
        ("BUS_OVERPOWER", "Bus overpower"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("LOAD_UNDERTEMPERATURE", "Load temperature too low"),
        ("LOAD_OVERTEMPERATURE", "Load temperature too high"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("H_BRIDGE_OVERTEMPERATURE", "H-bridge overtemperature"),
        ("TEC_OPEN_CIRCUIT", "TEC open circuit"),
        ("TEC_OVERVOLTAGE", "TEC overvoltage"),
        ("TEC_REVERSED_CURRENT", "TEC reversed current"),
        ("BOARD_MODEL_UNKNOWN", "Board model unknown"),
    ),
    "DRV700": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Bus undervoltage"),
        ("BUS_OVERVOLTAGE", "Bus overvoltage"),
        ("BUS_OVERCURRENT", "Bus overcurrent"),
        ("BUS_OVERPOWER", "Bus overpower"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("FET_OVERTEMPERATURE", "FET overtemperature"),
        ("BOARD_MODEL_UNKNOWN", "Board model unknown"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
        ("DRIVER_ON_WHILE_INTERLOCK", "Driver ON while interlock"),
    ),
    "DRV800": (
        ("UART_BUFFER_OVERFLOW", "UART buffer overflow"),
        ("UART_CMD_BEFORE_PROMPT", "UART command before prompt"),
        ("UART_INVALID_ID_ARG", "Invalid UART ID received"),
        ("UART_MISSING_ID", "No UART ID received"),
        ("BUS_UNDERVOLTAGE", "Bus undervoltage"),
        ("BUS_OVERVOLTAGE", "Bus overvoltage"),
        ("BOARD_OVERTEMPERATURE", "Board overtemperature"),
        ("WARNING_BOARD_TEMPERATURE", "Warning: board temperature"),
        ("INTERLOCK_TRIGGERED", "Interlock triggered"),
        ("LASER_ON_WHILE_INTERLOCK", "Laser ON while interlock"),
        ("CMD_UNKNOWN", "Unknown command"),
        ("CMD_INVALID_ARG", "Invalid argument in command"),
        ("LASER1_CONNECTION_FAULT", "Laser 1 connection fault"),
        ("LASER2_CONNECTION_FAULT", "Laser 2 connection fault"),
        ("LASER3_CONNECTION_FAULT", "Laser 3 connection fault"),
        ("LASER4_CONNECTION_FAULT", "Laser 4 connection fault"),
        ("LASER5_CONNECTION_FAULT", "Laser 5 connection fault"),
        ("LASER6_CONNECTION_FAULT", "Laser 6 connection fault"),
        ("LASER7_CONNECTION_FAULT", "Laser 7 connection fault"),
        ("LASER8_CONNECTION_FAULT", "Laser 8 connection fault"),
    ),
}


@lru_cache(maxsize=None)
def errors_for_product(product: str) -> type[IntEnum]:
    """Build the product's ``Errors`` class from its ordered error list."""
    try:
        definitions = _ERROR_DEFINITIONS[product]
    except KeyError as exc:
        raise ValueError(f"No error-code list is defined for {product!r}") from exc
    members = {name: index for index, (name, _label) in enumerate(definitions)}
    members["error_codes_num"] = len(definitions)
    return cast(type[IntEnum], IntEnum(f"{product}Errors", members))


@lru_cache(maxsize=None)
def errors_from_list(error_list: tuple[str, ...]) -> type[IntEnum]:
    """Build an ``Errors`` enum from a firmware-provided ordered list."""
    names = tuple(name.strip() for name in error_list if name.strip())
    if not names or len(set(names)) != len(names):
        raise ValueError("Firmware error list must contain unique names")
    members = {name: index for index, name in enumerate(names)}
    members["error_codes_num"] = len(names)
    return cast(type[IntEnum], IntEnum("FirmwareErrors", members))


def error_names_for_product(product: str) -> dict[int, str]:
    """Return the ordered human-readable error list for a product."""
    try:
        return {index: label for index, (_name, label) in enumerate(_ERROR_DEFINITIONS[product])}
    except KeyError as exc:
        raise ValueError(f"No error-code list is defined for {product!r}") from exc


def error_names_from_list(error_list: tuple[str, ...]) -> dict[int, str]:
    """Return names indexed by bit position from a firmware error list."""
    return {index: name for index, name in enumerate(error_list) if name.strip()}


def _fault_bits(mask: int) -> Iterable[int]:
    while mask:
        lowest = mask & -mask
        yield lowest.bit_length() - 1
        mask -= lowest
