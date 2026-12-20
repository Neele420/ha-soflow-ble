"""Config and options flow."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util

from . import protocol
from .const import (
    CONF_BATTERY_MIN,
    CONF_FRONT_MAC,
    CONF_FRONT_MAX,
    CONF_FRONT_MIN,
    CONF_POLL_MINUTES,
    CONF_REAR_MAC,
    CONF_REAR_MAX,
    CONF_REAR_MIN,
    CONF_STALE_HOURS,
    DEFAULT_BATTERY_MIN,
    DEFAULT_MAX_BAR,
    DEFAULT_MIN_BAR,
    DEFAULT_POLL_MINUTES,
    DEFAULT_STALE_HOURS,
    DOMAIN,
    NO_SENSOR,
)


def _is_scooter(info: bluetooth.BluetoothServiceInfoBleak) -> bool:
    return bool(info.name) and info.name.upper().startswith(protocol.SCOOTER_NAME_PREFIXES)


class SoflowConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up one scooter."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: bluetooth.BluetoothServiceInfoBleak | None = None
        self._candidates: dict[str, str] = {}

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name}
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovery is not None
        if user_input is not None:
            return self._create(self._discovery.address, self._discovery.name)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm", description_placeholders={"name": self._discovery.name}
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS].upper()
            await self.async_set_unique_id(address)
            self._abort_if_unique_id_configured()
            return self._create(address, self._candidates.get(address, f"SoFlow {address[-5:]}"))

        configured = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            if _is_scooter(info) and info.address.upper() not in configured:
                self._candidates[info.address.upper()] = info.name
        if not self._candidates:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {addr: f"{name} ({addr})" for addr, name in self._candidates.items()}
                    )
                }
            ),
        )

    @callback
    def _create(self, address: str, name: str) -> ConfigFlowResult:
        return self.async_create_entry(title=name, data={CONF_ADDRESS: address.upper()})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SoflowOptionsFlow()


def _bar(default: float) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(min=0, max=6, step=0.05, unit_of_measurement="bar",
                                      mode=selector.NumberSelectorMode.BOX)
    )


class SoflowOptionsFlow(OptionsFlow):
    """Tyre sensor assignment, warning thresholds, poll interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            if (
                user_input[CONF_FRONT_MAC] != NO_SENSOR
                and user_input[CONF_FRONT_MAC] == user_input[CONF_REAR_MAC]
            ):
                return self._form(user_input, {"base": "same_sensor"})
            return self.async_create_entry(data=user_input)
        return self._form(dict(self.config_entry.options), {})

    def _form(self, current: dict[str, Any], errors: dict[str, str]) -> ConfigFlowResult:
        hub = self.config_entry.runtime_data
        now = dt_util.utcnow()
        choices: dict[str, str] = {NO_SENSOR: "—"}
        for mac in (current.get(CONF_FRONT_MAC), current.get(CONF_REAR_MAC)):
            if mac and mac != NO_SENSOR:
                choices[mac] = mac
        for mac, s in sorted(hub.seen.items(), key=lambda kv: kv[1].last_seen, reverse=True):
            ago = int((now - s.last_seen).total_seconds())
            choices[mac] = f"{mac} – {s.bar:.2f} bar, {s.temperature} °C, vor {ago} s"
        options = [selector.SelectOptionDict(value=k, label=v) for k, v in choices.items()]
        sensor_select = selector.SelectSelector(
            selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.DROPDOWN)
        )

        def opt(key: str, default: Any) -> Any:
            return current.get(key, default)

        schema = vol.Schema(
            {
                vol.Required(CONF_FRONT_MAC, default=opt(CONF_FRONT_MAC, NO_SENSOR)): sensor_select,
                vol.Required(CONF_REAR_MAC, default=opt(CONF_REAR_MAC, NO_SENSOR)): sensor_select,
                vol.Required(CONF_FRONT_MIN, default=opt(CONF_FRONT_MIN, DEFAULT_MIN_BAR)): _bar(DEFAULT_MIN_BAR),
                vol.Required(CONF_FRONT_MAX, default=opt(CONF_FRONT_MAX, DEFAULT_MAX_BAR)): _bar(DEFAULT_MAX_BAR),
                vol.Required(CONF_REAR_MIN, default=opt(CONF_REAR_MIN, DEFAULT_MIN_BAR)): _bar(DEFAULT_MIN_BAR),
                vol.Required(CONF_REAR_MAX, default=opt(CONF_REAR_MAX, DEFAULT_MAX_BAR)): _bar(DEFAULT_MAX_BAR),
                vol.Required(CONF_BATTERY_MIN, default=opt(CONF_BATTERY_MIN, DEFAULT_BATTERY_MIN)):
                    selector.NumberSelector(selector.NumberSelectorConfig(
                        min=0, max=100, step=1, unit_of_measurement="%",
                        mode=selector.NumberSelectorMode.SLIDER)),
                vol.Required(CONF_STALE_HOURS, default=opt(CONF_STALE_HOURS, DEFAULT_STALE_HOURS)):
                    selector.NumberSelector(selector.NumberSelectorConfig(
                        min=0, max=720, step=1, unit_of_measurement="h",
                        mode=selector.NumberSelectorMode.BOX)),
                vol.Required(CONF_POLL_MINUTES, default=opt(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES)):
                    selector.NumberSelector(selector.NumberSelectorConfig(
                        min=0, max=1440, step=1, unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.BOX)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
