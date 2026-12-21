"""Runtime state: passive tyre-sensor listener, short scooter polls, learn mode, persistence."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth, persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import protocol
from .const import (
    CONF_ALLOW_PAIRING,
    CONF_FRONT_MAC,
    CONF_SERIAL,
    CONF_POLL_MINUTES,
    CONF_REAR_MAC,
    CONNECT_SETTLE_S,
    DEFAULT_POLL_MINUTES,
    DOMAIN,
    FRONT,
    LEARN_TIMEOUT_S,
    NO_SENSOR,
    REALTIME_TIMEOUT_S,
    REAR,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1


@dataclass
class WheelState:
    """Last reading of a learned tyre sensor."""

    mac: str | None = None
    bar: float | None = None
    temperature: int | None = None
    last_seen: str | None = None  # ISO timestamp

    @property
    def last_seen_dt(self) -> datetime | None:
        return dt_util.parse_datetime(self.last_seen) if self.last_seen else None


@dataclass
class SeenSensor:
    """Any ANPC sensor heard recently (for the options dropdown)."""

    bar: float
    temperature: int
    last_seen: datetime


class SoflowHub:
    """One config entry = one scooter with its two tyre sensors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        # With a serial, the scooter is followed by it and `address` is only the last address it used
        # (it changes every few minutes). Without one (fixed-address units) the address is the identity.
        self.serial: str | None = entry.data.get(CONF_SERIAL)
        self.address: str = entry.data["address"].upper()
        self.uid: str = self.serial or self.address
        self.name: str = entry.title
        self.signal = f"{DOMAIN}_{entry.entry_id}_update"

        self.wheels: dict[str, WheelState] = {FRONT: WheelState(), REAR: WheelState()}
        self.scooter: dict[str, Any] = {}
        self.scooter_updated: str | None = None
        self.last_poll_error: str | None = None
        self.last_rssi: int | None = None
        self.seen: dict[str, SeenSensor] = {}
        # Last ANPC manufacturer-data entries per sensor, to tell the new packet from stale keys.
        self._anpc_last: dict[str, dict[int, bytes]] = {}

        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._unsubs: list[CALLBACK_TYPE] = []
        self._poll_lock = asyncio.Lock()
        self._last_poll_attempt: datetime | None = None
        self._learn_slot: str | None = None
        self._learn_cancel: CALLBACK_TYPE | None = None

    # ── lifecycle ──

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        for slot in (FRONT, REAR):
            stored = data.get(slot)
            # Keep a stored reading only while it belongs to the sensor assigned now.
            if isinstance(stored, dict) and stored.get("mac") and stored["mac"] == self.mac_for(slot):
                self.wheels[slot] = WheelState(**stored)
        self.scooter = data.get("scooter") or {}
        self.scooter_updated = data.get("scooter_updated")

    @callback
    def async_start(self) -> None:
        self._unsubs.append(
            bluetooth.async_register_callback(
                self.hass,
                self._on_tpms_advertisement,
                bluetooth.BluetoothCallbackMatcher(
                    service_uuid=protocol.ANPC_SERVICE_UUID, connectable=False
                ),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        # Re-evaluate time-based states (sensor silent too long) even when nothing is received.
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._on_refresh_timer, timedelta(minutes=5)
            )
        )
        if self.poll_minutes > 0:
            # Poll when the scooter shows up (it only advertises while switched on and while no
            # phone is connected) and on a timer; both respect the minimum interval.
            matcher = (
                bluetooth.BluetoothCallbackMatcher(
                    manufacturer_id=protocol.SERIAL_COMPANY_ID, connectable=True
                )
                if self.serial
                else bluetooth.BluetoothCallbackMatcher(address=self.address, connectable=True)
            )
            self._unsubs.append(
                bluetooth.async_register_callback(
                    self.hass,
                    self._on_scooter_advertisement,
                    matcher,
                    bluetooth.BluetoothScanningMode.ACTIVE,
                )
            )
            if self.serial:
                # The serial is only in the scan response, which a weak link often misses: also
                # listen to the plain "SoFlow" advert (see _is_ours).
                self._unsubs.append(
                    bluetooth.async_register_callback(
                        self.hass,
                        self._on_scooter_advertisement,
                        bluetooth.BluetoothCallbackMatcher(
                            local_name=f"{protocol.GENERIC_NAME}*", connectable=True
                        ),
                        bluetooth.BluetoothScanningMode.ACTIVE,
                    )
                )
            self._unsubs.append(
                async_track_time_interval(
                    self.hass, self._on_poll_timer, timedelta(minutes=self.poll_minutes)
                )
            )

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._learn_cancel:
            self._learn_cancel()
        await self._store.async_save(self._as_store())

    # ── options ──

    @property
    def poll_minutes(self) -> int:
        return int(self.entry.options.get(CONF_POLL_MINUTES, DEFAULT_POLL_MINUTES))

    @property
    def scooter_stale(self) -> bool:
        """True when the battery values were not confirmed recently.

        Recently means two poll intervals (at least an hour), or a day when polling is off.
        The values are kept either way; this only marks them as possibly out of date.
        """
        updated = dt_util.parse_datetime(self.scooter_updated) if self.scooter_updated else None
        if updated is None:
            return True
        if self.poll_minutes > 0:
            limit = timedelta(minutes=max(2 * self.poll_minutes, 60))
        else:
            limit = timedelta(hours=24)
        return dt_util.utcnow() - updated > limit

    def mac_for(self, slot: str) -> str | None:
        key = CONF_FRONT_MAC if slot == FRONT else CONF_REAR_MAC
        mac = self.entry.options.get(key)
        return None if not mac or mac == NO_SENSOR else mac.upper()

    @property
    def learning(self) -> str | None:
        return self._learn_slot

    # ── tyre sensors ──

    @callback
    def _on_tpms_advertisement(
        self, info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        addr = info.address.upper()
        previous = self._anpc_last.get(addr)
        self._anpc_last[addr] = protocol.anpc_entries(info.manufacturer_data)
        reading = protocol.parse_anpc_current(
            info.manufacturer_data, getattr(info, "raw", None), previous
        )
        if reading is None:
            return
        now = dt_util.utcnow()
        self.seen[addr] = SeenSensor(reading.bar, reading.temperature, now)

        if self._learn_slot and reading.burst:
            other = self.mac_for(REAR if self._learn_slot == FRONT else FRONT)
            if addr != other:
                # Keep this reading: the sensor goes back to sleep soon and may not send again
                # before the next ride.
                self._finish_learn(
                    addr, WheelState(addr, reading.bar, reading.temperature, now.isoformat())
                )
                return  # the entry reloads with the new assignment

        for slot in (FRONT, REAR):
            if addr == self.mac_for(slot):
                self.wheels[slot] = WheelState(addr, reading.bar, reading.temperature, now.isoformat())
                self._store.async_delay_save(self._as_store, 10)
                async_dispatcher_send(self.hass, self.signal)
                return

    @callback
    def async_start_learn(self, slot: str) -> None:
        if self._learn_cancel:
            self._learn_cancel()
        self._learn_slot = slot
        self._learn_cancel = async_call_later(self.hass, LEARN_TIMEOUT_S, self._learn_timeout)
        persistent_notification.async_create(
            self.hass,
            f"Lernmodus {'vorne' if slot == FRONT else 'hinten'}: Sensor jetzt ab- und wieder "
            f"anschrauben (max. {LEARN_TIMEOUT_S} s).",
            title=self.name,
            notification_id=f"{DOMAIN}_{self.entry.entry_id}_learn",
        )
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _learn_timeout(self, _now: datetime) -> None:
        self._learn_slot = None
        self._learn_cancel = None
        persistent_notification.async_create(
            self.hass,
            "Anlernen abgebrochen: kein Reifensensor im Aufwach-Modus empfangen.",
            title=self.name,
            notification_id=f"{DOMAIN}_{self.entry.entry_id}_learn",
        )
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _finish_learn(self, addr: str, state: WheelState) -> None:
        slot = self._learn_slot
        self._learn_slot = None
        if self._learn_cancel:
            self._learn_cancel()
            self._learn_cancel = None
        self.wheels[slot] = state
        persistent_notification.async_create(
            self.hass,
            f"Reifensensor {'vorne' if slot == FRONT else 'hinten'} angelernt: {addr}",
            title=self.name,
            notification_id=f"{DOMAIN}_{self.entry.entry_id}_learn",
        )
        key = CONF_FRONT_MAC if slot == FRONT else CONF_REAR_MAC
        self.hass.async_create_task(self._async_store_mac(key, addr))

    async def _async_store_mac(self, key: str, addr: str) -> None:
        await self._store.async_save(self._as_store())
        # Updating the options reloads the entry (update listener) with the new assignment.
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, key: addr}
        )

    # ── scooter poll ──

    @callback
    def _on_scooter_advertisement(
        self, info: bluetooth.BluetoothServiceInfoBleak, change: bluetooth.BluetoothChange
    ) -> None:
        if self.serial:
            if not self._is_ours(info):
                return
            if info.address.upper() != self.address:
                _LOGGER.debug("%s now advertises as %s", self.serial, info.address)
                self.address = info.address.upper()
        self._maybe_poll()

    @callback
    def _on_refresh_timer(self, _now: datetime) -> None:
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _on_poll_timer(self, _now: datetime) -> None:
        self._maybe_poll()

    @callback
    def _maybe_poll(self) -> None:
        if self._poll_lock.locked():
            return
        now = dt_util.utcnow()
        if self._last_poll_attempt and now - self._last_poll_attempt < timedelta(
            minutes=self.poll_minutes
        ):
            return
        self.hass.async_create_background_task(self.async_poll(), f"{DOMAIN} poll {self.uid}")

    async def async_poll(self) -> bool:
        """Connect briefly, read one realtime frame, disconnect. True on success."""
        async with self._poll_lock:
            self._last_poll_attempt = dt_util.utcnow()
            device = self._current_device()
            if device is None:
                self.last_poll_error = (
                    "nicht erreichbar: kein Signal des Scooters (aus, mit Handy verbunden "
                    "oder außer Reichweite)"
                )
                async_dispatcher_send(self.hass, self.signal)
                return False
            try:
                data = await self._async_read_realtime(device)
            except Exception as err:  # noqa: BLE001 - BLE stacks raise many types
                _LOGGER.debug("Poll %s failed: %r", self.address, err)
                self.last_poll_error = f"Verbindung fehlgeschlagen{self._signal()}: {err}"
                async_dispatcher_send(self.hass, self.signal)
                return False
            if data is None:
                self.last_poll_error = f"keine Echtzeitdaten empfangen{self._signal()}"
                async_dispatcher_send(self.hass, self.signal)
                return False
            self.scooter = asdict(data)
            self.scooter_updated = dt_util.utcnow().isoformat()
            self.last_poll_error = None
            await self._store.async_save(self._as_store())
            async_dispatcher_send(self.hass, self.signal)
            return True

    def _is_ours(self, info: bluetooth.BluetoothServiceInfoBleak, others: bool | None = None) -> bool:
        """Advert of this scooter: its serial, or the plain "SoFlow" advert without a serial.

        The address changes every few minutes and the serial only comes in the scan response,
        which a weak link often misses. A serial-less "SoFlow" advert is taken as ours only while no
        scooter with a different serial is around, so a neighbour's scooter is never polled.
        """
        serial = protocol.serial_from_manufacturer(info.manufacturer_data)
        if serial:
            return serial == self.serial
        if (info.name or "").strip().lower() != protocol.GENERIC_NAME.lower():
            return False
        if others is None:
            others = self._other_scooter_nearby()
        return not others

    def _other_scooter_nearby(self) -> bool:
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            serial = protocol.serial_from_manufacturer(info.manufacturer_data)
            if serial and serial != self.serial:
                return True
        return False

    def _current_device(self):
        """BLEDevice at the scooter's current address; with a serial, the most recently seen one."""
        self.last_rssi = None
        if self.serial:
            others = self._other_scooter_nearby()
            matches = [
                info
                for info in bluetooth.async_discovered_service_info(self.hass, connectable=True)
                if self._is_ours(info, others)
            ]
            if matches:
                newest = max(matches, key=lambda i: i.time)
                self.address = newest.address.upper()
                self.last_rssi = newest.rssi
        else:
            info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
            self.last_rssi = info.rssi if info else None
        return bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)

    def _signal(self) -> str:
        return f" (Signal {self.last_rssi} dBm)" if self.last_rssi is not None else ""

    async def _async_read_realtime(self, device) -> protocol.ScooterData | None:
        client = await establish_connection(
            BleakClientWithServiceCache, device, self.name, max_attempts=2
        )
        try:
            await asyncio.sleep(CONNECT_SETTLE_S)
            write_uuid = notify_uuid = None
            for service_uuid, w, n in protocol.TRANSPORTS.values():
                if client.services.get_service(service_uuid) is not None:
                    write_uuid, notify_uuid = w, n
                    break
            if write_uuid is None:
                raise RuntimeError("kein SoFlow-GATT-Dienst gefunden")

            assembler = protocol.FrameAssembler()
            got: asyncio.Future[protocol.ScooterData] = self.hass.loop.create_future()

            def on_notify(_char, value: bytearray) -> None:
                frame = assembler.feed(bytes(value))
                candidate = frame or assembler.pending
                parsed = protocol.parse_realtime(candidate) if candidate else None
                if parsed is not None and not got.done():
                    got.set_result(parsed)

            notifying = False

            async def handshake() -> None:
                nonlocal notifying
                if not notifying:
                    await client.start_notify(notify_uuid, on_notify)
                    notifying = True
                char = client.services.get_characteristic(write_uuid)
                no_response = char is not None and "write-without-response" in char.properties
                for frame in protocol.after_connect_frames():
                    await client.write_gatt_char(
                        write_uuid, protocol.encrypt(frame), response=not no_response
                    )

            try:
                await handshake()
            except Exception as err:  # noqa: BLE001 - BLE stacks raise many types
                if not _is_auth_error(err):
                    raise
                # The GT2 only serves its data over a paired, encrypted link.
                if not self.entry.options.get(CONF_ALLOW_PAIRING, False):
                    raise RuntimeError(
                        "der Scooter verlangt eine Kopplung: in den Optionen "
                        "„Mit dem Scooter koppeln“ einschalten"
                    ) from err
                _LOGGER.info("%s requires pairing, pairing via %s", self.uid, device.address)
                try:
                    paired = await client.pair()
                except NotImplementedError as perr:
                    raise RuntimeError(
                        "der Bluetooth-Proxy kann nicht koppeln (ESPHome-Proxy mit aktiven "
                        "Verbindungen nötig)"
                    ) from perr
                if paired is False:
                    raise RuntimeError("Kopplung mit dem Scooter fehlgeschlagen") from err
                await handshake()
            try:
                return await asyncio.wait_for(got, REALTIME_TIMEOUT_S)
            except TimeoutError:
                return None
        finally:
            await client.disconnect()

    # ── persistence ──

    def _as_store(self) -> dict[str, Any]:
        return {
            FRONT: asdict(self.wheels[FRONT]),
            REAR: asdict(self.wheels[REAR]),
            "scooter": self.scooter,
            "scooter_updated": self.scooter_updated,
        }


def _is_auth_error(err: BaseException) -> bool:
    """GATT "insufficient authentication" (5) or "insufficient encryption" (15)."""
    text = str(err).lower()
    return (
        "insufficient authentication" in text
        or "insufficient encryption" in text
        or "error=5 " in text
        or "error=15 " in text
    )
