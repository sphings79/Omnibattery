"""Charge and discharge locks a custom firmware enforces on its own.

The firmware ignores a setpoint beyond its limits and keeps ignoring it until
the SOC has moved a margin back. Without knowing both ends of that band the
control loop would keep commanding a battery that cannot follow, and write it
off as non-responsive.

* Discharge: locked at the floor (100 - depth of discharge), released
  ``release_margin`` points above it. The firmware reports the lock itself
  (register 20011), which is preferred: it judges by the highest pack.
* Charge: locked once every pack has reached the charge limit, released when a
  pack has fallen ``charge_resume`` points below it. No register reports this,
  so it is tracked here. A pack first seen inside the band counts as locked.
"""
from __future__ import annotations

from .pack_soc import effective_min_soc, hardware_reserve_soc

LOCK_FREE = "free"
LOCK_DISCHARGE = "discharge_locked"
LOCK_CHARGE = "charge_locked"
LOCK_BOTH = "both_locked"

_DEFAULT_MARGIN = 5
_PACK_PREFIX = "battery_soc_pack_"
# The 95 % stage holds a full pack from here on until the others caught up.
_STAGE_95_PAUSE_SOC = 94.5


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _margin(value) -> float:
    number = _number(value)
    return number if number is not None and 2 <= number <= 20 else _DEFAULT_MARGIN


def _packs(data: dict) -> dict[str, float]:
    packs = {
        key: float(value)
        for key, value in data.items()
        if key.startswith(_PACK_PREFIX)
        and _number(value) is not None
        and 0 < value <= 100
    }
    if packs:
        return packs
    soc = _number(data.get("battery_soc"))
    return {} if soc is None else {"battery_soc": soc}


def _discharge_locked(coordinator, data: dict) -> bool:
    # The BMS asking for a forced charge leaves nothing to take out.
    flags = data.get("custom_fw_bms_flags")
    if isinstance(flags, int) and flags & 1:
        return True
    reported = data.get("custom_fw_discharge_lock_active")
    if reported is not None:
        return reported == 1
    floor = hardware_reserve_soc(coordinator)
    soc = _number(data.get("battery_soc"))
    if not floor or soc is None:
        return False
    if soc <= floor:
        return True
    if soc >= floor + _margin(data.get("custom_fw_release_margin")):
        return False
    return getattr(coordinator, "_custom_fw_discharge_latch", True)


def _charge_locked(coordinator, data: dict) -> bool:
    limit = _number(data.get("custom_fw_charge_limit"))
    latches = getattr(coordinator, "_custom_fw_charge_latches", None)
    if latches is None:
        latches = coordinator._custom_fw_charge_latches = {}
    if limit is None or not 50 <= limit < 100:
        latches.clear()
        return False
    resume = limit - _margin(data.get("custom_fw_charge_resume"))
    packs = _packs(data)
    for key, soc in packs.items():
        if soc >= limit:
            latches[key] = True
        elif soc <= resume:
            latches[key] = False
        else:
            latches.setdefault(key, True)
    return bool(packs) and all(latches[key] for key in packs)


def _charge_paused(data: dict) -> bool:
    """A pause the firmware makes on its own: balancing or the 95 % stage."""
    mask = data.get("custom_fw_balancing_mask")
    if isinstance(mask, int) and mask:
        return True
    if data.get("custom_fw_stage_95") != 1:
        return False
    return max(_packs(data).values(), default=0.0) >= _STAGE_95_PAUSE_SOC


def update_locks(coordinator) -> None:
    """Judge the locks from the last readings and publish them in ``data``."""
    data = coordinator.data
    discharge = _discharge_locked(coordinator, data)
    coordinator._custom_fw_discharge_latch = discharge
    charge = _charge_locked(coordinator, data)
    data["custom_fw_discharge_lock"] = discharge
    data["custom_fw_charge_lock"] = charge
    data["custom_fw_charge_pause"] = _charge_paused(data)
    data["custom_fw_lock"] = (
        LOCK_BOTH if charge and discharge
        else LOCK_CHARGE if charge
        else LOCK_DISCHARGE if discharge
        else LOCK_FREE
    )
    data["custom_fw_effective_floor"] = effective_min_soc(coordinator)
