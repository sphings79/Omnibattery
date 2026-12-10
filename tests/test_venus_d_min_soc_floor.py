"""Local patch: the Venus D accepts a 5 % minimum SOC, other models do not."""
import pytest

from custom_components.omnibattery.drivers.marstek import MarstekModbusDriver


@pytest.mark.parametrize(("version", "floor"), [("vD", 5), ("vA", 12), ("v3", 12), ("v2", 12)])
def test_min_soc_floor_in_setup_traits(version, floor):
    traits = MarstekModbusDriver.traits_for({"battery_version": version})
    assert traits.min_soc_range[0] == floor
    assert traits.min_soc_range[2] == 12


@pytest.mark.parametrize(("version", "floor"), [("vD", 5.0), ("vA", 12.0), ("v2", 12.0)])
async def test_min_soc_floor_in_capabilities(version, floor):
    driver = MarstekModbusDriver("127.0.0.1", 502, version)
    assert driver.capabilities.discharge_cutoff_range == (floor, 50.0)
