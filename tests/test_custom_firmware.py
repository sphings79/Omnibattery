"""Custom Venus D firmware: detection, locks, hands-off routines, exceptions.

Everything runs against a fake Modbus client holding a register map, so no
battery is needed. Unassigned addresses answer like the firmware does.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.control.custom_fw import update_locks
from custom_components.omnibattery.drivers import MarstekModbusDriver
from custom_components.omnibattery.drivers import marstek_custom_fw as custom_fw
from custom_components.omnibattery.drivers.marstek_client import BLOCK_REFUSED
from custom_components.omnibattery.infra import coordinator as coordinator_module
from custom_components.omnibattery.infra.coordinator import (
    MarstekVenusDataUpdateCoordinator,
)

ALL_BITS = [0, 0, 0xFFFF, 0xFFFF]


def _identification(features=ALL_BITS, model=1, magic=0x4D43, spec=1):
    return [magic, spec, 1, 9031, model, 149, *features, 0, 0, 0, 0, 0, 0]


def _registers(**overrides):
    registers = dict(enumerate(_identification(), start=20900))
    registers.update({
        48002: 40, 48003: 0, 48004: 2500, 48007: 0,
        48016: 5, 48017: 0, 48018: 2500, 48019: 0, 48020: 100, 48021: 5,
        48022: 0, 48023: 0, 48024: 0, 48025: 0, 48026: 0,
        20000: 0, 20001: 0, 20011: 1, 20041: 0, 20042: 0, 20043: 10,
        20044: 0, 20045: 0, 32104: 50, 34002: 500, 37005: 50,
    })
    registers.update({int(k[1:]): v for k, v in overrides.items()})
    return registers


class FakeClient:
    """The client interface the driver uses, over a dict of registers."""

    def __init__(self, registers=None):
        self.registers = _registers() if registers is None else registers
        self.writes: list[tuple[int, int]] = []
        self.reads: list[tuple[int, int]] = []
        self.busy: set[int] = set()
        self.silent = False
        self.last_write_exception_code = None
        self.host = "192.0.2.1"
        self.unit_id = 1
        self.connected = True

    async def async_connect(self):
        return True

    async def async_close(self):
        pass

    def set_shutting_down(self, value):
        pass

    async def async_read_block(self, start, count, **_kw):
        self.reads.append((start, count))
        if self.silent:
            return None
        span = range(start, start + count)
        if any(address not in self.registers for address in span):
            return BLOCK_REFUSED
        return [self.registers[address] for address in span]

    async def async_read_register(self, register, data_type="uint16", count=None, **_kw):
        width = 2 if data_type in ("uint32", "int32") else 1
        regs = await self.async_read_block(register, width)
        if regs is None or regs is BLOCK_REFUSED:
            return None
        return regs[0] << 16 | regs[1] if width == 2 else regs[0]

    async def async_write_register(self, register, value, **_kw):
        self.last_write_exception_code = None
        if register in self.busy:
            self.last_write_exception_code = 6
            return False
        self.writes.append((register, value))
        return True


def _driver(client):
    """A real Venus D driver (real definitions) on the fake client."""
    driver = MarstekModbusDriver("192.0.2.1", 502, "vD", ems_version=9031)
    driver._client = client
    return driver


async def _connected(**overrides):
    client = FakeClient(_registers(**overrides))
    driver = _driver(client)
    assert await driver.connect()
    return driver, client


# ------------------------------------------------------------ detection

async def test_a_valid_block_is_adopted():
    driver, _ = await _connected()
    assert driver.custom_firmware.build == 9031
    assert driver.custom_firmware.features == 0xFFFFFFFF
    assert driver.capabilities.discharge_cutoff_range == (5.0, 50.0)
    assert {d["key"] for d in driver.sensor_definitions} >= {
        "custom_fw_lock", "custom_fw_hands_off", "custom_fw_effective_floor",
    }


@pytest.mark.parametrize("block", [
    _identification(magic=0),
    _identification(spec=2),
    _identification(model=2),
])
async def test_no_usable_block_means_stock_behaviour(block):
    client = FakeClient(dict(enumerate(block, start=20900)))
    driver = _driver(client)
    await driver.connect()
    assert driver.custom_firmware is None
    assert driver.hands_off_reason() is None
    assert client.reads == [(20900, 16)]
    assert driver.capabilities.discharge_cutoff_range == (12.0, 50.0)


async def test_stock_answering_an_exception_is_not_asked_again():
    client = FakeClient({})
    driver = _driver(client)
    await driver.connect()
    await driver.connect()
    assert driver.custom_firmware is None
    assert client.reads == [(20900, 16)]


async def test_no_answer_is_asked_again_from_the_poll():
    client = FakeClient()
    client.silent = True
    driver = _driver(client)
    await driver.connect()
    assert driver.custom_firmware is None
    client.silent = False
    driver._custom_fw_next_probe = 0.0
    await driver.read_telemetry(["battery_soc"])
    assert driver.custom_firmware is not None


async def test_only_registers_of_set_bits_are_read():
    # Bits 1 and 19 only: no lock margin, no calibration registers.
    registers = dict(enumerate(_identification([0, 0, 0x0008, 0x0002]), start=20900))
    registers.update({48002: 95, 20000: 0, 20001: 0, 20011: 0,
                      20041: 0, 20042: 0, 20043: 10, 20044: 0})
    client = FakeClient(registers)
    driver = _driver(client)
    await driver.connect()
    assert all(
        all(address in registers for address in range(start, start + count))
        for start, count in client.reads
    )


async def test_the_shared_registers_are_one_request():
    driver, client = await _connected()
    assert (48016, 11) in client.reads
    assert max(block["count"] for block in driver._register_blocks) <= 122


async def test_depth_of_discharge_becomes_the_hardware_floor():
    driver, _ = await _connected()
    snapshot = await driver.read_telemetry(["custom_fw_dod"])
    assert snapshot["hardware_reserve_soc"] == 60.0


async def test_power_class_caps_the_envelope():
    driver, _ = await _connected(r48004=800)
    assert driver.capabilities.max_charge_power_w == 800
    assert driver.capabilities.max_discharge_power_w == 800


async def test_diagnostics_become_alarms():
    driver, _ = await _connected()
    codes = [(a.kind, a.code) for a in driver.active_alarms(
        {"custom_fw_error_bits": 1 << 9, "custom_fw_protection_2": 1 << 15}
    )]
    assert codes == [("fault", 109), ("fault", 315)]


# ------------------------------------------------------------ writes

async def test_power_caps_are_left_to_the_device():
    driver, client = await _connected()
    assert await driver.apply_config(
        max_soc_pct=100, min_soc_pct=5,
        max_charge_power_w=1000, max_discharge_power_w=1000,
    )
    assert client.writes == []


async def test_stock_still_gets_its_power_caps():
    registers = {44002: 800, 44003: 800}
    client = FakeClient(registers)
    driver = _driver(client)
    await driver.connect()
    await driver.apply_config(
        max_soc_pct=100, min_soc_pct=12,
        max_charge_power_w=1000, max_discharge_power_w=1200,
    )
    assert client.writes == [(44002, 1000), (44003, 1200)]


async def test_exception_6_is_a_state_not_a_failure():
    driver, client = await _connected()
    client.busy = {42020, 42021, 42010}
    result = await driver.apply_setpoint(500)
    assert result.ok and result.net_power_w == 0 and result.failure_reason is None


# ------------------------------------------------------------ hands off

@pytest.mark.parametrize(("register", "value", "reason"), [
    (48017, 1, "calibration"),
    (48017, 11, "calibration"),
    (48022, 1, "offgrid_source"),
])
async def test_routines_take_the_battery_out(register, value, reason):
    driver, _ = await _connected(**{f"r{register}": value})
    assert driver.hands_off_reason() == reason
    assert driver.is_self_managed({})


@pytest.mark.parametrize("status", [0, 2, 8, 12])
async def test_a_finished_calibration_does_not(status):
    driver, _ = await _connected(r48017=status)
    assert driver.hands_off_reason() is None


def _coordinator(monkeypatch, client):
    monkeypatch.setattr(DataUpdateCoordinator, "__init__", lambda *_a, **_k: None)
    coordinator = MarstekVenusDataUpdateCoordinator(
        MagicMock(),
        {"name": "D", "host": "192.0.2.1", "port": 502, "battery_version": "vD",
         "ems_version": 9031, "max_charge_power": 2500,
         "max_discharge_power": 2500, "max_soc": 100, "min_soc": 5},
        "sensor.grid_power",
    )
    coordinator.hass = MagicMock()
    coordinator.data = {}
    coordinator.async_request_refresh = AsyncMock()
    coordinator.driver._client = client
    return coordinator


@pytest.mark.parametrize("routine", [{"r48017": 1}, {"r48022": 1}])
async def test_nothing_is_written_during_a_routine(monkeypatch, routine):
    client = FakeClient(_registers(**routine))
    coordinator = _coordinator(monkeypatch, client)
    assert await coordinator.connect()

    assert await coordinator.set_rs485_control(True) is False
    assert await coordinator.set_rs485_control(False) is False
    assert await coordinator.apply_config(
        max_soc_pct=100, min_soc_pct=5,
        max_charge_power_w=2500, max_discharge_power_w=2500,
    ) is False
    assert await coordinator.write_control("user_work_mode", 1) is False
    assert (await coordinator.apply_power(800)).ok
    assert await coordinator.standby() is False
    assert await coordinator.async_reconnect_fresh()
    coordinator.data = {"max_charge_power": 0}
    await coordinator._restore_zeroed_power_limit("max_charge_power")
    assert client.writes == []


async def test_control_resumes_with_rs485_after_the_routine(monkeypatch):
    client = FakeClient(_registers(r48017=1))
    coordinator = _coordinator(monkeypatch, client)
    coordinator.persist_battery_config = MagicMock()
    await coordinator.connect()
    await coordinator_module._follow_custom_firmware(coordinator)
    assert client.writes == []
    client.registers[48017] = 2
    await coordinator.driver.refresh_custom_state()
    await coordinator_module._follow_custom_firmware(coordinator)
    assert client.writes == [(42000, 0x55AA)]
    coordinator.persist_battery_config.assert_called_once_with("custom_fw", True)


# ------------------------------------------------------------ locks

def _battery(**data):
    return SimpleNamespace(data=dict(data), min_soc=5)


def test_the_reported_discharge_lock_wins():
    battery = _battery(custom_fw_discharge_lock_active=1, battery_soc=90,
                       hardware_reserve_soc=60)
    update_locks(battery)
    assert battery.data["custom_fw_discharge_lock"] is True
    assert battery.data["custom_fw_effective_floor"] == 60


def test_without_the_report_the_release_margin_applies():
    battery = _battery(hardware_reserve_soc=60, custom_fw_release_margin=5)
    for soc, locked in ((70, False), (61, False), (60, True), (64, True),
                        (65, False), (62, False)):
        battery.data["battery_soc"] = soc
        update_locks(battery)
        assert battery.data["custom_fw_discharge_lock"] is locked, soc


def test_the_charge_lock_holds_until_the_resume_point():
    battery = _battery(custom_fw_charge_limit=80, custom_fw_charge_resume=10)
    for soc, locked in ((50, False), (79, False), (80, True), (71, True),
                        (70, False), (75, False)):
        battery.data["battery_soc"] = soc
        update_locks(battery)
        assert battery.data["custom_fw_charge_lock"] is locked, soc


def test_one_pack_below_the_resume_point_keeps_charging_open():
    battery = _battery(custom_fw_charge_limit=80, custom_fw_charge_resume=5,
                       battery_soc=80, battery_soc_pack_1=80,
                       battery_soc_pack_2=60)
    update_locks(battery)
    assert battery.data["custom_fw_charge_lock"] is False
    battery.data["battery_soc_pack_2"] = 80
    update_locks(battery)
    assert battery.data["custom_fw_charge_lock"] is True


def test_inside_the_band_after_a_restart_counts_as_locked():
    battery = _battery(custom_fw_charge_limit=80, custom_fw_charge_resume=5,
                       battery_soc=77)
    update_locks(battery)
    assert battery.data["custom_fw_charge_lock"] is True


def test_limit_100_is_off():
    battery = _battery(custom_fw_charge_limit=100, battery_soc=100)
    update_locks(battery)
    assert battery.data["custom_fw_charge_lock"] is False


@pytest.mark.parametrize(("data", "paused"), [
    ({"custom_fw_balancing_mask": 2}, True),
    ({"custom_fw_stage_95": 1, "battery_soc_pack_1": 95}, True),
    ({"custom_fw_stage_95": 1, "battery_soc_pack_1": 60}, False),
    ({}, False),
])
def test_charge_pauses(data, paused):
    battery = _battery(**data)
    update_locks(battery)
    assert battery.data["custom_fw_charge_pause"] is paused


def test_locks_become_blockers():
    controller = MagicMock()
    controller.coordinators = [SimpleNamespace(name="D", data={
        "custom_fw_charge_lock": True, "custom_fw_discharge_lock": False,
    })]
    ChargeDischargeController._refresh_custom_fw_blocks(controller)
    assert controller.set_charge_block.call_args.args[0] == "firmware_charge_lock"
    controller.set_discharge_block.assert_not_called()
    controller.remove_discharge_block.assert_called_once()


@pytest.mark.parametrize(("data", "charge"), [
    ({"custom_fw_charge_lock": True}, True),
    ({"custom_fw_charge_pause": True}, True),
    ({"custom_fw_discharge_lock": True}, False),
])
async def test_a_lock_is_not_non_delivery(data, charge):
    controller = MagicMock()
    await ChargeDischargeController._check_non_delivery(
        controller, SimpleNamespace(data=data), 500, 0, attempt=0,
        direction="charge" if charge else "discharge",
    )
    assert controller.method_calls == []


@pytest.mark.parametrize(("state", "counted"), [
    ("offgrid_source", False), ("calibration", True),
])
def test_off_grid_charging_stays_out_of_the_grid_balance(state, counted, monkeypatch):
    battery = SimpleNamespace(data={"custom_fw_hands_off": state, "battery_power": 900},
                              is_available=True, battery_manual_mode_enabled=True,
                              capabilities=SimpleNamespace(),
                              driver=SimpleNamespace(is_self_managed=lambda _d: True))
    controller = SimpleNamespace(coordinators=[battery])
    monkeypatch.setattr(ChargeDischargeController, "_offgrid_former",
                        staticmethod(lambda _c: None))
    monkeypatch.setattr(ChargeDischargeController, "_coordinator_delivered_power",
                        staticmethod(lambda _c: 900.0))
    powers = ChargeDischargeController._uncommanded_battery_powers(controller)
    assert bool(powers) is counted


def test_parse_identification_rejects_short_answers():
    assert custom_fw.parse_identification([0x4D43], "vD") is None
