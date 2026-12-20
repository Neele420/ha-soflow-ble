"""Shared entity base."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from . import protocol
from .const import DOMAIN
from .hub import SoflowHub


class SoflowEntity(Entity):
    """Push-updated entity of one scooter device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: SoflowHub, key: str) -> None:
        self.hub = hub
        self._attr_translation_key = key
        self._attr_unique_id = f"{hub.uid}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, hub.uid)},
            # A changing address is no device connection; only fixed-address units get one.
            connections=set() if hub.serial else {(CONNECTION_BLUETOOTH, hub.address)},
            name=hub.name,
            manufacturer="SoFlow",
            model=protocol.model_from_serial(hub.serial),
            serial_number=hub.serial,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.hub.signal, self.async_write_ha_state)
        )
