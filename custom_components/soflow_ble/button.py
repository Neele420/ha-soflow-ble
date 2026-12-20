"""Buttons: learn the front / rear tyre sensor, read the battery now."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SoflowConfigEntry
from .const import FRONT, REAR
from .entity import SoflowEntity
from .hub import SoflowHub


async def async_setup_entry(
    hass: HomeAssistant, entry: SoflowConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data
    async_add_entities([LearnButton(hub, FRONT), LearnButton(hub, REAR), PollButton(hub)])


class LearnButton(SoflowEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, hub: SoflowHub, slot: str) -> None:
        super().__init__(hub, f"learn_{slot}")
        self.slot = slot

    async def async_press(self) -> None:
        self.hub.async_start_learn(self.slot)


class PollButton(SoflowEntity, ButtonEntity):
    def __init__(self, hub: SoflowHub) -> None:
        super().__init__(hub, "poll_now")

    async def async_press(self) -> None:
        if not await self.hub.async_poll():
            raise HomeAssistantError(f"Scooter nicht abgefragt: {self.hub.last_poll_error}")
