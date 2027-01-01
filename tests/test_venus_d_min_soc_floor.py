"""A Venus D with custom firmware accepts a 5 % minimum SOC, nothing else does."""
import pytest

from custom_components.omnibattery.drivers.marstek import MarstekModbusDriver


@pytest.mark.parametrize(("version", "floor"), [("vD", 5), ("vA", 12), ("v3", 12), ("v2", 12)])
def test_min_soc_floor_in_setup_traits(version, floor):
    traits = MarstekModbusDriver.traits_for(
        {"battery_version": version, "custom_fw": True}
    )
    assert traits.min_soc_range[0] == floor
    assert traits.min_soc_range[2] == 12


@pytest.mark.parametrize("version", ["vD", "vA", "v2"])
async def test_stock_firmware_keeps_the_upstream_floor(version):
    assert MarstekModbusDriver.traits_for({"battery_version": version}).min_soc_range[0] == 12
    driver = MarstekModbusDriver("127.0.0.1", 502, version)
    assert driver.capabilities.discharge_cutoff_range == (12.0, 50.0)
