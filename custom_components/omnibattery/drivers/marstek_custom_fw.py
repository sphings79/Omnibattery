"""Custom firmware interface for Marstek Venus batteries (specification version 1).

The interface is defined in the Marstek Modbus Suite repository
(``docs/custom-fw-interface.md``). Nothing here applies without a valid
identification block, and every register is read only when its feature bit is
set. Nothing is derived from version numbers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .base import DriverAlarm

IDENTIFICATION_REGISTER = 20900
IDENTIFICATION_COUNT = 16
MAGIC = 0x4D43
SPEC_VERSION = 1

# Model in register 20904 per stored battery version.
_MODEL_BY_VERSION = {"vD": 1, "vA": 2, "v3": 3, "v2": 4}

# Feature bits used here.
BIT_DEPTH_OF_DISCHARGE = 1
BIT_RELEASE_MARGIN = 2
BIT_SURPLUS = 3
BIT_POWER_CLASS = 4
BIT_BMS_FLAGS = 7
BIT_CALIBRATION = 13
BIT_CALIBRATION_HOLD = 14
BIT_CALIBRATION_PACKS = 15
BIT_CHARGE_LIMIT = 16
BIT_OFFGRID_SOURCE = 17
BIT_EMPTY_BALANCING = 18
BIT_DIAGNOSTICS = 19
BIT_BALANCING_MASK = 20
BIT_STAGE_95 = 25

# Status values of register 48017 during which the run is active.
CALIBRATION_ACTIVE = (1, 11)

HANDS_OFF_CALIBRATION = "calibration"
HANDS_OFF_OFFGRID = "offgrid_source"
HANDS_OFF_NONE = "none"

POWER_CLASSES = (800, 2200, 2500)

# Modbus exception: the state of the device forbids the write right now.
EXCEPTION_DEVICE_BUSY = 6


@dataclass(frozen=True)
class CustomFirmware:
    """The identification block of a battery running a custom firmware."""

    project: int
    build: int
    model: int
    features: int

    def has(self, bit: int) -> bool:
        return bool(self.features >> bit & 1)


def parse_identification(registers, version: str) -> Optional[CustomFirmware]:
    """The firmware described by the 16 registers, or None for "no block".

    A block for another model or an unknown specification version counts as
    none: nothing may be written on the strength of it.
    """
    if not isinstance(registers, list) or len(registers) < IDENTIFICATION_COUNT:
        return None
    magic, spec, project, build, model = registers[:5]
    if magic != MAGIC or spec != SPEC_VERSION or project == 0:
        return None
    if model != _MODEL_BY_VERSION.get(version):
        return None
    features = 0
    for word in registers[6:10]:
        features = features << 16 | word
    return CustomFirmware(project, build, model, features)


def _register(key: str, register: int, interval: str, data_type: str = "uint16") -> dict:
    return {
        "key": key,
        "register": register,
        "data_type": data_type,
        "scan_interval": interval,
    }


def poll_definitions(firmware: CustomFirmware) -> list[dict]:
    """Registers to poll for this firmware, entity-less.

    Neighbouring registers share an interval so they are fetched in one
    request; a register is listed only when its bit guarantees it exists, so no
    block ever spans an unassigned address.
    """
    definitions: list[dict] = []

    def add(bit: int, key: str, register: int, interval: str, data_type="uint16"):
        if firmware.has(bit):
            definitions.append(_register(key, register, interval, data_type))

    add(BIT_DEPTH_OF_DISCHARGE, "custom_fw_dod", 48002, "low")
    add(BIT_SURPLUS, "custom_fw_surplus", 48003, "low")
    add(BIT_POWER_CLASS, "custom_fw_power_class", 48004, "low")
    add(BIT_BMS_FLAGS, "custom_fw_bms_flags", 48007, "medium")

    # 48016-48026 is one contiguous run on a firmware that has all of it.
    add(BIT_RELEASE_MARGIN, "custom_fw_release_margin", 48016, "medium")
    add(BIT_CALIBRATION, "custom_fw_calibration", 48017, "medium")
    add(BIT_CALIBRATION, "custom_fw_calibration_power", 48018, "medium")
    add(BIT_CALIBRATION_HOLD, "custom_fw_calibration_hold", 48019, "medium")
    add(BIT_CHARGE_LIMIT, "custom_fw_charge_limit", 48020, "medium")
    add(BIT_CHARGE_LIMIT, "custom_fw_charge_resume", 48021, "medium")
    add(BIT_OFFGRID_SOURCE, "custom_fw_offgrid_source", 48022, "medium")
    add(BIT_OFFGRID_SOURCE, "custom_fw_offgrid_power", 48023, "medium")
    add(BIT_CALIBRATION_PACKS, "custom_fw_calibration_packs", 48024, "medium")
    add(BIT_EMPTY_BALANCING, "custom_fw_empty_balancing", 48025, "medium")
    add(BIT_STAGE_95, "custom_fw_stage_95", 48026, "medium")

    add(BIT_DIAGNOSTICS, "custom_fw_error_bits", 20000, "low", "uint32")
    add(BIT_DIAGNOSTICS, "custom_fw_discharge_lock_active", 20011, "medium")
    add(BIT_DIAGNOSTICS, "custom_fw_protection_1", 20041, "medium")
    add(BIT_DIAGNOSTICS, "custom_fw_protection_2", 20042, "medium")
    add(BIT_DIAGNOSTICS, "custom_fw_work_mode", 20043, "medium")
    add(BIT_DIAGNOSTICS, "custom_fw_remote_mode", 20044, "medium")
    add(BIT_BALANCING_MASK, "custom_fw_balancing_mask", 20045, "medium")
    return definitions


_SENSOR_BASE = {"category": "diagnostic", "enabled_by_default": True}

# Read-only: every setting stays with the Marstek Modbus Suite.
SENSOR_DEFINITIONS = [
    {
        **_SENSOR_BASE,
        "key": "custom_fw_effective_floor",
        "name": "Effective Discharge Floor",
        "unit": "%",
        "precision": 0,
        "state_class": "measurement",
        "icon": "mdi:battery-arrow-down-outline",
    },
    {
        **_SENSOR_BASE,
        "key": "custom_fw_lock",
        "name": "Firmware Lock",
        "icon": "mdi:lock-outline",
    },
    {
        **_SENSOR_BASE,
        "key": "custom_fw_hands_off",
        "name": "Firmware Routine",
        "icon": "mdi:hand-back-left-outline",
    },
]


def hands_off_reason(state: dict) -> Optional[str]:
    """Why the battery must be left alone right now, or None."""
    if state.get("custom_fw_calibration") in CALIBRATION_ACTIVE:
        return HANDS_OFF_CALIBRATION
    if state.get("custom_fw_offgrid_source") == 1:
        return HANDS_OFF_OFFGRID
    return None


def hardware_floor(depth_of_discharge) -> Optional[float]:
    """The SOC discharging ends at, from register 48002."""
    if isinstance(depth_of_discharge, (int, float)) and 30 <= depth_of_discharge <= 95:
        return float(100 - depth_of_discharge)
    return None


_ERROR_BITS = {
    0: "No link to BMS",
    1: "No link to MPPT",
    2: "No link to Micro",
    3: "BMS versions differ",
    8: "EEPROM error",
    9: "Flash error",
    10: "External RAM error",
    11: "Network chip error",
}
_PROTECTION_1_BITS = {
    0: "Pack 1: cell undervoltage",
    1: "Pack 1: cell overvoltage",
    2: "Pack 1: charge overcurrent",
    3: "Pack 1: discharge overcurrent",
    4: "Pack 1: charge undertemperature",
    5: "Pack 1: charge overtemperature",
    6: "Pack 1: discharge undertemperature",
    7: "Pack 1: discharge overtemperature",
    8: "Pack 1: MOSFET overtemperature",
    9: "Pack 1: relay, driver or pre-charge",
}
_PROTECTION_2_BITS = {
    9: "Pack 1: temperature sensor",
    11: "Pack 1: cell voltage measurement",
    12: "Pack 1: MOSFET overtemperature",
    14: "Pack 1: BMS versions differ",
    15: "Pack 1: offline",
}


def decode_alarms(data: dict) -> list[DriverAlarm]:
    """Faults from the diagnostics block. Codes are unique across registers."""
    alarms = []
    for offset, key, names in (
        (100, "custom_fw_error_bits", _ERROR_BITS),
        (200, "custom_fw_protection_1", _PROTECTION_1_BITS),
        (300, "custom_fw_protection_2", _PROTECTION_2_BITS),
    ):
        value = data.get(key)
        if not isinstance(value, int):
            continue
        alarms.extend(
            DriverAlarm("fault", offset + bit, name)
            for bit, name in names.items()
            if value >> bit & 1
        )
    return alarms
