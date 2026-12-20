"""Config and options flow."""

from __future__ import annotations

import logging
import re
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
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

_LOGGER = logging.getLogger(__name__)
_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
MANUAL_CHOICE = "manual"
# Verification errors after which the entry may still be created (tyre sensors need no connection).
_UNREACHABLE = ("not_found", "cannot_connect")


class SoflowConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up one scooter."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovery: bluetooth.BluetoothServiceInfoBleak | None = None
        self._candidates: dict[str, str] = {}
        self._unverified: tuple[str, str | None] | None = None

    # ── discovery ──

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        if not protocol.is_candidate(discovery_info.name, discovery_info.service_uuids):
            return self.async_abort(reason="not_supported")
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name or discovery_info.address}
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._discovery is not None
        info = self._discovery
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_verify(info.address, info.name)
            if error is None:
                return self._create(info.address, info.name)
            if error in _UNREACHABLE:
                return await self._async_offer_unverified(info.address, info.name, error)
            errors["base"] = error
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": info.name or info.address},
            errors=errors,
        )

    # ── manual start ──

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            if address == MANUAL_CHOICE:
                return await self.async_step_manual()
            address = address.upper()
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            name = self._candidates.get(address)
            error = await self._async_verify(address, name)
            if error is None:
                return self._create(address, name)
            if error in _UNREACHABLE:
                return await self._async_offer_unverified(address, name, error)
            return self._user_form({"base": error})

        configured = self._async_current_ids(include_ignore=False)
        self._candidates = {}
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            addr = info.address.upper()
            if addr not in configured and protocol.is_candidate(info.name, info.service_uuids):
                self._candidates[addr] = info.name or addr
        if not self._candidates:
            return await self.async_step_manual()
        return self._user_form({})

    def _user_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        choices = {addr: f"{name} ({addr})" for addr, name in self._candidates.items()}
        choices[MANUAL_CHOICE] = "Adresse von Hand eingeben / enter address manually"
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(choices)}),
            errors=errors,
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper().replace("-", ":")
            if not _MAC_RE.match(address):
                errors["base"] = "invalid_address"
            else:
                await self.async_set_unique_id(address, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                error = await self._async_verify(address, None)
                if error is None:
                    return self._create(address, None)
                if error in _UNREACHABLE:
                    return await self._async_offer_unverified(address, None, error)
                errors["base"] = error
        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): str}),
            errors=errors,
        )

    # ── setup without a connection ──

    async def _async_offer_unverified(
        self, address: str, name: str | None, error: str
    ) -> ConfigFlowResult:
        self._unverified = (address, name)
        return self.async_show_form(
            step_id="unverified",
            description_placeholders={"name": name or address, "reason": error},
        )

    async def async_step_unverified(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The scooter did not accept a connection (e.g. it only talks to its paired phone).

        Tyre pressure needs no connection, so the entry can still be created; the battery poll
        then reports "unreachable" until a connection works.
        """
        assert self._unverified is not None
        address, name = self._unverified
        _LOGGER.info("Setting up %s without a verified connection", address)
        return self._create(address, name)

    # ── verification ──

    async def _async_verify(self, address: str, name: str | None) -> str | None:
        """None if the device is a supported scooter, else an error key.

        A model name (SFSGT/SFSOP/SFSRE) is trusted; anything else (the generic "SoFlow" name, a
        manually entered address) is connected once to confirm the KingMeter GATT service, as the
        app does after connecting.
        """
        if protocol.is_model_name(name):
            return None
        device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if device is None:
            return "not_found"
        try:
            client = await establish_connection(
                BleakClientWithServiceCache, device, name or address, max_attempts=2
            )
        except Exception as err:  # noqa: BLE001 - BLE stacks raise many types
            _LOGGER.debug("Verify %s: connect failed: %r", address, err)
            return "cannot_connect"
        try:
            ok = client.services.get_service(protocol.KINGMETER_SERVICE_UUID) is not None
        finally:
            await client.disconnect()
        _LOGGER.debug("Verify %s: KingMeter service %s", address, "found" if ok else "missing")
        return None if ok else "not_supported"

    @callback
    def _create(self, address: str, name: str | None) -> ConfigFlowResult:
        address = address.upper()
        generic = not name or name.strip().lower() == protocol.GENERIC_NAME.lower()
        title = f"SoFlow {address[-5:]}" if generic else name
        return self.async_create_entry(title=title, data={CONF_ADDRESS: address})

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SoflowOptionsFlow()


def _bar() -> selector.NumberSelector:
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
                vol.Required(CONF_FRONT_MIN, default=opt(CONF_FRONT_MIN, DEFAULT_MIN_BAR)): _bar(),
                vol.Required(CONF_FRONT_MAX, default=opt(CONF_FRONT_MAX, DEFAULT_MAX_BAR)): _bar(),
                vol.Required(CONF_REAR_MIN, default=opt(CONF_REAR_MIN, DEFAULT_MIN_BAR)): _bar(),
                vol.Required(CONF_REAR_MAX, default=opt(CONF_REAR_MAX, DEFAULT_MAX_BAR)): _bar(),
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
