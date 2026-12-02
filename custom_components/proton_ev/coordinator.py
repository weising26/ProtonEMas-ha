"""Data coordinators for the e.BOX charger and the e.MAS car."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.ssl import client_context

from . import emas_control as ctl
from .const import CONF_PIN_MD5, DOMAIN, EBOX_CHARGING_CODES, EMAS_NOTIFY_VEHICLE_LABEL
from .ebox_api import EboxApi, EboxAuthError, EboxError, EboxPush
from .emas_api import EmasApi, EmasAuthError, EmasError

_LOGGER = logging.getLogger(__name__)

# Live values the charger pushes inside "order" while a session runs.
_ORDER_FIELDS = (
    "orderId", "power", "energy", "chargingTime",
    "voltageA", "voltageB", "voltageC", "currentA", "currentB", "currentC",
)


def _owner_key(item: dict[str, Any]) -> str | None:
    """The owner list's id field isn't confirmed; accept the likely names."""
    for key in ("deviceNumber", "deviceId", "id"):
        if item.get(key) not in (None, ""):
            return str(item[key])
    return None


class EboxCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls the charger cloud; MQTT pushes update it between polls.

    data = {device_id: {"device": {...}, "charging": {...}, "total_energy": float | None}}
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: EboxApi, interval: int) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} e.BOX",
            update_interval=timedelta(seconds=interval),
        )
        self.api = api
        self._push: EboxPush | None = None

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            devices = await self.api.devices()
            try:
                owner = {_owner_key(i): i for i in await self.api.owner_devices()}
            except EboxError as err:  # guest-only accounts may not have this
                _LOGGER.debug("Owner device list unavailable: %s", err)
                owner = {}
            data: dict[str, dict[str, Any]] = {}
            for dev in devices:
                dev_id = dev["id"]
                info = await self.api.charging_info(dev_id)
                own = owner.get(str(dev.get("deviceNumber"))) or owner.get(str(dev_id)) or {}
                total = own.get("deviceTotalElectricity")
                data[str(dev_id)] = {
                    "device": dev,
                    "charging": info,
                    "total_energy": float(total) if total not in (None, "") else None,
                }
        except EboxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EboxError as err:
            raise UpdateFailed(str(err)) from err
        return data

    async def async_start_push(self) -> None:
        """Connect to the app's MQTT broker for instant status changes."""
        numbers = [d["device"]["deviceNumber"] for d in (self.data or {}).values() if d["device"].get("deviceNumber")]
        if not numbers:
            return
        try:
            username, password = await self.api.mqtt_credentials()
        except (EboxError, KeyError) as err:
            _LOGGER.warning("e.BOX live updates disabled (no MQTT credentials): %s", err)
            return
        self._push = EboxPush(self.hass.loop, client_context(), self._handle_push)
        await self.hass.async_add_executor_job(self._push.start, username, password, numbers)

    async def async_stop_push(self) -> None:
        if self._push is not None:
            await self.hass.async_add_executor_job(self._push.stop)
            self._push = None

    @callback
    def _handle_push(self, device_number: str, msg: dict[str, Any]) -> None:
        """Apply a connectorState message the same way the app's control page does."""
        if not self.data or msg.get("connectorSerial") != 1:
            return
        for dev_id, entry in self.data.items():
            if str(entry["device"].get("deviceNumber")) != device_number:
                continue
            charging = dict(entry["charging"])
            state = msg.get("connectorState")
            if state is not None:
                charging["status"] = state
            charging["vendorErrorCode"] = msg.get("vendorErrorCode") or ""
            order = msg.get("order") or {}
            if state in EBOX_CHARGING_CODES:
                for key in _ORDER_FIELDS:
                    if key in order:
                        charging[key] = order[key]
            else:
                for key in _ORDER_FIELDS:
                    charging[key] = 0
            new = dict(self.data)
            new[dev_id] = {**entry, "charging": charging}
            self.async_set_updated_data(new)
            return


class EmasCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls the car cloud.  data = {vin: {"vehicle": {...}, "status": {...}}}"""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: EmasApi, interval: int) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} e.MAS",
            update_interval=timedelta(seconds=interval),
        )
        self.api = api
        self._status_failing: set[str] = set()
        self.capabilities: dict[str, list[dict[str, Any]]] = {}
        self._command_lock = asyncio.Lock()
        self._refresh_unsubs: list[Callable[[], None]] = []
        # The app's "Vehicle" notifications, newest first; None until read once.
        self.notifications: list[dict[str, Any]] | None = None
        self._notifications_failing = False
        # {vin: {"service_key", "sent_at", "response"}} for the last command sent from HA.
        self.last_command: dict[str, dict[str, Any]] = {}

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        if not self.api.token:
            raise ConfigEntryAuthFailed("not logged in")
        try:
            vehicles = await self.api.vehicles()
            data: dict[str, dict[str, Any]] = {}
            for vehicle in vehicles:
                vin = vehicle.get("vin")
                if not vin:
                    continue
                data[vin] = {"vehicle": vehicle, **await self._status(vin)}
                if vin not in self.capabilities:
                    self.capabilities[vin] = await self._capabilities(vin)
            await self._notifications()
        except EmasAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EmasError as err:
            raise UpdateFailed(str(err)) from err
        return data

    async def _notifications(self) -> None:
        """Command results reach the phone by push; the same text lands in the app's notification list."""
        try:
            self.notifications = await self.api.notifications(EMAS_NOTIFY_VEHICLE_LABEL)
        except EmasError as err:  # auth problems too: the car calls above already catch a dead token
            if not self._notifications_failing:
                self._notifications_failing = True
                _LOGGER.info("e.MAS notification list unavailable: %s", err)
            return
        self._notifications_failing = False

    async def _status(self, vin: str) -> dict[str, Any]:
        """Like the app, a failed status refresh keeps the last good status and tries again next poll."""
        previous = ((self.data or {}).get(vin) or {}).get("status") or {}
        try:
            status = await self.api.vehicle_status(vin)
        except EmasAuthError:
            raise
        except EmasError as err:
            if vin not in self._status_failing:
                self._status_failing.add(vin)
                _LOGGER.warning(
                    "e.MAS car status unavailable, keeping the last known values and retrying: %s", err
                )
            return {"status": previous, "status_error": str(err)}
        if vin in self._status_failing:
            self._status_failing.discard(vin)
            _LOGGER.info("e.MAS car status is back")
        return {"status": status, "status_error": None}

    async def _capabilities(self, vin: str) -> list[dict[str, Any]]:
        try:
            return await self.api.capabilities(vin)
        except EmasAuthError:
            raise
        except EmasError as err:
            _LOGGER.debug("e.MAS capabilities unavailable, using app defaults: %s", err)
            return []

    def ac_spec(self, vin: str) -> ctl.AcSpec:
        return ctl.ac_spec(self.capabilities.get(vin))

    async def async_command(
        self, vin: str, service_key: str, *, duration: int | None = None, temperature: float | None = None
    ) -> None:
        """Send one remote command the way the app does: PIN check, command, then re-read status."""
        if self._command_lock.locked():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_busy")
        async with self._command_lock:
            if ctl.control_disabled(self.capabilities.get(vin)):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="control_disabled")
            pin_md5 = self.config_entry.options.get(CONF_PIN_MD5)
            try:
                if pin_md5:
                    try:
                        await self.api.check_pin(vin, pin_md5)
                    except EmasAuthError:
                        raise
                    except EmasError as err:
                        raise HomeAssistantError(
                            translation_domain=DOMAIN, translation_key="pin_failed",
                            translation_placeholders={"error": str(err)},
                        ) from err
                request = ctl.build_request(service_key, vin, duration=duration, temperature=temperature)
                _LOGGER.debug("Sending e.MAS command %s", service_key)
                response = await self.api.vehicle_control(request)
                _LOGGER.info("e.MAS command %s accepted by the cloud: %s", service_key, response)
                self.last_command[vin] = {
                    "service_key": service_key, "sent_at": dt_util.utcnow(), "response": response,
                }
            except EmasAuthError as err:
                self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reauth_needed") from err
            except EmasError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="command_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
        self._schedule_refreshes()

    @callback
    def _schedule_refreshes(self) -> None:
        """The car answers through the app's push channel; re-reading status shows the result."""
        self.cancel_refreshes()

        @callback
        def _refresh(_now: Any) -> None:
            self.hass.async_create_task(self.async_request_refresh())

        self._refresh_unsubs = [async_call_later(self.hass, delay, _refresh) for delay in (15, 45, 90)]

    @callback
    def cancel_refreshes(self) -> None:
        for unsub in self._refresh_unsubs:
            unsub()
        self._refresh_unsubs = []
