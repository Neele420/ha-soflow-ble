"""SoFlow BLE (Community Edition): tyre pressure and battery of SoFlow scooters in Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .hub import SoflowHub

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]

type SoflowConfigEntry = ConfigEntry[SoflowHub]


async def async_setup_entry(hass: HomeAssistant, entry: SoflowConfigEntry) -> bool:
    hub = SoflowHub(hass, entry)
    await hub.async_load()
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SoflowConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: SoflowConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
