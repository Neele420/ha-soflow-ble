"""Sensors: tyre pressure / temperature / last seen, scooter battery and telemetry."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SoflowConfigEntry
from .const import FRONT, REAR
from .entity import SoflowEntity
from .hub import SoflowHub


# Polled only to re-check whether the scooter values have gone stale; no I/O.
SCAN_INTERVAL = timedelta(minutes=1)

# Values read from the scooter itself; they carry the "stale" marker.
_SCOOTER_KEYS = {"battery", "voltage", "odometer", "errors"}


@dataclass(frozen=True, kw_only=True)
class SoflowSensorDescription(SensorEntityDescription):
    value: Callable[[SoflowHub], Any]
    available: Callable[[SoflowHub], bool] = lambda hub: True


def _wheel(slot: str, attr: str) -> Callable[[SoflowHub], Any]:
    def get(hub: SoflowHub) -> Any:
        w = hub.wheels[slot]
        return w.last_seen_dt if attr == "last_seen" else getattr(w, attr)
    return get


def _scooter(key: str) -> Callable[[SoflowHub], Any]:
    return lambda hub: hub.scooter.get(key)


def _ts(value: str | None) -> datetime | None:
    return dt_util.parse_datetime(value) if value else None


def _wheel_descriptions(slot: str) -> list[SoflowSensorDescription]:
    assigned = lambda hub: hub.mac_for(slot) is not None  # noqa: E731
    return [
        SoflowSensorDescription(
            key=f"{slot}_pressure",
            translation_key=f"{slot}_pressure",
            device_class=SensorDeviceClass.PRESSURE,
            native_unit_of_measurement=UnitOfPressure.BAR,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            value=_wheel(slot, "bar"),
            available=assigned,
        ),
        SoflowSensorDescription(
            key=f"{slot}_temperature",
            translation_key=f"{slot}_temperature",
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            state_class=SensorStateClass.MEASUREMENT,
            value=_wheel(slot, "temperature"),
            available=assigned,
        ),
        SoflowSensorDescription(
            key=f"{slot}_last_seen",
            translation_key=f"{slot}_last_seen",
            device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            value=_wheel(slot, "last_seen"),
            available=assigned,
        ),
    ]


SENSORS: list[SoflowSensorDescription] = [
    *_wheel_descriptions(FRONT),
    *_wheel_descriptions(REAR),
    SoflowSensorDescription(
        key="battery",
        translation_key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value=_scooter("battery"),
    ),
    SoflowSensorDescription(
        key="voltage",
        translation_key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=_scooter("voltage"),
    ),
    SoflowSensorDescription(
        key="odometer",
        translation_key="odometer",
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value=_scooter("total_km"),
    ),
    SoflowSensorDescription(
        key="errors",
        translation_key="errors",
        value=lambda hub: (", ".join(hub.scooter["errors"]) or "ok")
        if "errors" in hub.scooter else None,
    ),
    SoflowSensorDescription(
        key="firmware",
        translation_key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=_scooter("firmware"),
    ),
    SoflowSensorDescription(
        key="scooter_last_update",
        translation_key="scooter_last_update",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda hub: _ts(hub.scooter_updated),
    ),
    SoflowSensorDescription(
        key="poll_status",
        translation_key="poll_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda hub: (hub.last_poll_error or ("veraltet" if hub.scooter_stale else "ok"))[
            :255
        ],
    ),
]


async def async_setup_entry(
    hass: HomeAssistant, entry: SoflowConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = entry.runtime_data
    async_add_entities(SoflowSensor(hub, d) for d in SENSORS)


class SoflowSensor(SoflowEntity, SensorEntity):
    entity_description: SoflowSensorDescription

    def __init__(self, hub: SoflowHub, description: SoflowSensorDescription) -> None:
        super().__init__(hub, description.key)
        self.entity_description = description

    @property
    def should_poll(self) -> bool:
        # Staleness changes with time alone, without a new advert or poll.
        key = self.entity_description.key
        return key in _SCOOTER_KEYS or key == "poll_status"

    @property
    def available(self) -> bool:
        return self.entity_description.available(self.hub)

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.hub)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        key = self.entity_description.key
        for slot in (FRONT, REAR):
            if key == f"{slot}_pressure":
                return {"sensor_address": self.hub.mac_for(slot)}
        if key in _SCOOTER_KEYS:
            return {
                "last_update": _ts(self.hub.scooter_updated),
                "stale": self.hub.scooter_stale,
            }
        return None
