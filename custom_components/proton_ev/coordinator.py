"""Data coordinators for the e.BOX charger and the e.MAS car."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.ssl import client_context

from .const import DOMAIN, EBOX_CHARGING_CODES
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
        except EmasAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EmasError as err:
            raise UpdateFailed(str(err)) from err
        return data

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
