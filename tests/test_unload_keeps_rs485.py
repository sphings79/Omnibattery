"""Local patch: unloading the entry never turns RS485 control mode off."""
from unittest.mock import AsyncMock, MagicMock

from custom_components.omnibattery import DOMAIN, async_unload_entry


async def test_unload_idles_the_battery_and_leaves_rs485_on():
    coordinator = MagicMock()
    coordinator.data = None
    coordinator._is_connected = True
    coordinator.capabilities.has_rs485_control = True
    coordinator.standby = AsyncMock(return_value=True)
    coordinator.set_rs485_control = AsyncMock()
    coordinator.disconnect = AsyncMock()

    entry = MagicMock(entry_id="entry")
    hass = MagicMock()
    hass.data = {DOMAIN: {"entry": {"coordinators": [coordinator]}}}
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    assert await async_unload_entry(hass, entry)

    coordinator.standby.assert_awaited_once()
    coordinator.set_rs485_control.assert_not_awaited()
    coordinator.disconnect.assert_awaited_once()
