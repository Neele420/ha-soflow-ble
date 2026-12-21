"""Warning sensors: tyre pressure out of range, battery low, tyre sensor silent too long."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SoflowConfigEntry
from .const import (
    CONF_BATTERY_MIN,
    CONF_FRONT_MAX,
    CONF_FRONT_MIN,
    CONF_REAR_MAX,
    CONF_REAR_MIN,
    CONF_STALE_HOURS,
    DEFAULT_BATTERY_MIN,
    DEFAULT_MAX_BAR,
    DEFAULT_MIN_BAR,
    DEFAULT_STALE_HOURS,
    DOMAIN,
    FRONT,
    REAR,
)
from .entity import SoflowEntity
from .hub import SoflowHub


async def async_setup_entry(
    hass: HomeAssistant, entry: SoflowConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        PressureProblem(hub, FRONT),
        PressureProblem(hub, REAR),
        BatteryLow(hub),
    ]
    if _stale_hours(entry) > 0:
        entities.append(SensorStale(hub))
    else:
        # The warning is switched off (0 h): no entity rather than one that is always
        # unavailable. Changing the option reloads the entry, which brings it back.
        reg = er.async_get(hass)
        if entity_id := reg.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{hub.uid}_{SensorStale.KEY}"
        ):
            reg.async_remove(entity_id)
    async_add_entities(entities)


def _stale_hours(entry: SoflowConfigEntry) -> float:
    return float(entry.options.get(CONF_STALE_HOURS, DEFAULT_STALE_HOURS))


class PressureProblem(SoflowEntity, BinarySensorEntity):
    """On when the last reading of a wheel is outside its range."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, hub: SoflowHub, slot: str) -> None:
        super().__init__(hub, f"{slot}_pressure_problem")
        self.slot = slot

    def _limits(self) -> tuple[float, float]:
        o = self.hub.entry.options
        if self.slot == FRONT:
            return float(o.get(CONF_FRONT_MIN, DEFAULT_MIN_BAR)), float(o.get(CONF_FRONT_MAX, DEFAULT_MAX_BAR))
        return float(o.get(CONF_REAR_MIN, DEFAULT_MIN_BAR)), float(o.get(CONF_REAR_MAX, DEFAULT_MAX_BAR))

    @property
    def available(self) -> bool:
        return self.hub.mac_for(self.slot) is not None and self.hub.wheels[self.slot].bar is not None

    @property
    def is_on(self) -> bool | None:
        bar = self.hub.wheels[self.slot].bar
        if bar is None:
            return None
        lo, hi = self._limits()
        return not lo <= bar <= hi

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        lo, hi = self._limits()
        bar = self.hub.wheels[self.slot].bar
        reason = None
        if bar is not None:
            reason = "zu niedrig" if bar < lo else "zu hoch" if bar > hi else None
        return {"pressure_bar": bar, "min_bar": lo, "max_bar": hi, "reason": reason}


class BatteryLow(SoflowEntity, BinarySensorEntity):
    """On when the last known battery level is below the threshold."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY

    def __init__(self, hub: SoflowHub) -> None:
        super().__init__(hub, "battery_low")

    def _min(self) -> int:
        return int(self.hub.entry.options.get(CONF_BATTERY_MIN, DEFAULT_BATTERY_MIN))

    @property
    def available(self) -> bool:
        return self.hub.scooter.get("battery") is not None

    @property
    def is_on(self) -> bool | None:
        level = self.hub.scooter.get("battery")
        return None if level is None else level < self._min()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"battery": self.hub.scooter.get("battery"), "min_percent": self._min()}


class SensorStale(SoflowEntity, BinarySensorEntity):
    """On when a learned tyre sensor has not been heard for longer than the configured hours.

    Off by default (0 h), and then not created at all: the sensors only broadcast while the
    wheel turns or the pressure changes.
    """

    KEY = "tpms_stale"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, hub: SoflowHub) -> None:
        super().__init__(hub, self.KEY)

    def _hours(self) -> float:
        return _stale_hours(self.hub.entry)

    def _stale(self) -> list[str]:
        limit = timedelta(hours=self._hours())
        now = dt_util.utcnow()
        out = []
        for slot in (FRONT, REAR):
            if self.hub.mac_for(slot) is None:
                continue
            seen = self.hub.wheels[slot].last_seen_dt
            if seen is None or now - seen > limit:
                out.append(slot)
        return out

    @property
    def available(self) -> bool:
        return any(self.hub.mac_for(s) for s in (FRONT, REAR))

    @property
    def is_on(self) -> bool:
        return bool(self._stale())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"stale_wheels": self._stale(), "max_hours": self._hours()}
