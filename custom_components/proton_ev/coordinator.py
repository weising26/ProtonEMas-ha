"""Data coordinators for the e.BOX charger and the e.MAS car."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any
import uuid

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.ssl import client_context

from . import emas_control as ctl
from .const import (
    CONF_PIN_MD5,
    CONF_PUSH_APP_SECRET,
    CONF_PUSH_DEVICE_ID,
    CONF_PUSH_INSTALL_ID,
    CONF_PUSH_MQTT_PASSWORD,
    CONF_PUSH_UNIQUELY_ID,
    DOMAIN,
    EBOX_CHARGING_CODES,
    EBOX_CURRENT_INTERVAL,
    EMAS_ERR_DUPLICATE_DEVICE,
    EMAS_MQTT_DEFAULT_KEEPALIVE,
    EMAS_NOTIFY_VEHICLE_LABEL,
    EVENT_EMAS_MESSAGE,
)
from .ebox_api import EboxApi, EboxAuthError, EboxError, EboxPush, current_limits, ebox_result
from .ebox_pacing import CurrentPacer
from .emas_api import EmasApi, EmasAuthError, EmasError, push_device_info
from .emas_push import EmasPush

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

    data = {device_id: {"device": {...}, "charging": {...}, "total_energy": float | None,
                        "settings": {...} | None, "load_balance": {...} | None}}
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: EboxApi, interval: int) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} e.BOX",
            update_interval=timedelta(seconds=interval),
        )
        self.api = api
        self._push: EboxPush | None = None
        self._command_lock = asyncio.Lock()
        self._refresh_unsubs: list[Callable[[], None]] = []
        # {device_id: {"command", "sent_at", "result"?, "result_ok"?, "result_at"?}}
        self.last_command: dict[str, dict[str, Any]] = {}
        self._current_pacers: dict[str, CurrentPacer] = {}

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
                previous = (self.data or {}).get(str(dev_id)) or {}
                data[str(dev_id)] = {
                    "device": dev,
                    "charging": info,
                    "total_energy": float(total) if total not in (None, "") else None,
                    "settings": await self._optional(self.api.equip_parameters(dev_id), previous.get("settings")),
                    "load_balance": await self._optional(self.api.load_balance(dev_id), previous.get("load_balance")),
                }
        except EboxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EboxError as err:
            raise UpdateFailed(str(err)) from err
        return data

    @staticmethod
    async def _optional(call: Any, previous: Any) -> Any:
        """Settings pages: a failure keeps what was read before instead of failing the poll."""
        try:
            return await call
        except EboxAuthError:
            raise
        except EboxError as err:
            _LOGGER.debug("e.BOX setting unavailable: %s", err)
            return previous

    async def async_command(self, device_id: str, name: str, call: Callable[[], Any]) -> None:
        """Send one charger command; its result arrives on MQTT, then status is re-read."""
        if self._command_lock.locked():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_busy")
        async with self._command_lock:
            try:
                await call()
            except EboxError as err:
                _LOGGER.warning("e.BOX command %s refused: %s", name, err)
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="charger_command_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
            _LOGGER.info("e.BOX command %s accepted by the cloud", name)
            self.last_command[device_id] = {"command": name, "sent_at": dt_util.utcnow()}
        self.cancel_refreshes()

        @callback
        def _refresh(_now: Any) -> None:
            self.hass.async_create_task(self.async_request_refresh())

        # The app waits 10 s for the charger before re-reading.
        self._refresh_unsubs = [async_call_later(self.hass, delay, _refresh) for delay in (10, 30)]

    def current_value(self, device_id: str) -> int | None:
        """The fixed charging current as the charger last reported it (None outside fixed mode)."""
        entry = (self.data or {}).get(device_id) or {}
        limits = current_limits(entry.get("load_balance"), entry.get("settings"))
        return limits[0] if limits else None

    async def async_set_current(self, device_id: str, current: int, *, v2: bool) -> None:
        """Change the charging current, paced like the app (see ebox_pacing)."""
        pacer = self._current_pacers.setdefault(
            device_id, CurrentPacer(EBOX_CURRENT_INTERVAL, retry_on=HomeAssistantError)
        )

        async def _send(value: int) -> None:
            await self.async_command(
                device_id, f"charging current {value} A ({'v2' if v2 else 'v1'} setLoadBalance)",
                lambda: self.api.set_current(int(device_id), value, v2=v2),
            )
            # Show it now; the re-reads at 10 and 30 s confirm it.
            lb = ((self.data or {}).get(device_id) or {}).get("load_balance")
            if lb is not None:
                lb["maxCurrent" if v2 else "current"] = value
                self.async_update_listeners()

        await pacer.set(current, _send, lambda: self.current_value(device_id))

    @callback
    def cancel_refreshes(self) -> None:
        for unsub in self._refresh_unsubs:
            unsub()
        self._refresh_unsubs = []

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
    def _handle_push(self, device_number: str, kind: str, msg: dict[str, Any]) -> None:
        if kind != "connectorState":
            self._handle_result(device_number, kind, msg)
            return
        self._handle_connector_state(device_number, msg)

    @callback
    def _handle_result(self, device_number: str, kind: str, msg: dict[str, Any]) -> None:
        """A charger's answer to a command, read the way the app's pages read it."""
        ok, text = ebox_result(kind, msg)
        log = _LOGGER.warning if ok is False else _LOGGER.info
        log("e.BOX %s for %s: %s", kind, device_number, text or msg)
        for dev_id, entry in (self.data or {}).items():
            if str(entry["device"].get("deviceNumber")) == device_number and dev_id in self.last_command:
                self.last_command[dev_id] = {
                    **self.last_command[dev_id],
                    "result": text or kind, "result_ok": ok, "result_at": dt_util.utcnow(),
                }
        self.hass.bus.async_fire(
            EVENT_EMAS_MESSAGE,
            {"charger": device_number, "kind": kind, "ok": ok, "text": text, "content": msg},
        )
        self.async_update_listeners()
        if kind in ("startTransaction", "stopTransaction", "setPlugAndChargeResult", "setLoadBalanceResult"):
            self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_connector_state(self, device_number: str, msg: dict[str, Any]) -> None:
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
        # A/C run time chosen in HA (minutes), per car; None = the car's default.
        self.ac_duration: dict[str, int] = {}
        self._command_lock = asyncio.Lock()
        self._refresh_unsubs: list[Callable[[], None]] = []
        # The app's "Vehicle" notifications, newest first; None until read once.
        self.notifications: list[dict[str, Any]] | None = None
        self._notifications_failing = False
        # {vin: {"service_key", "sent_at", "response", "result"?, "result_at"?}} for the last command from HA.
        self.last_command: dict[str, dict[str, Any]] = {}
        # Newest message from the push channel, with "received_at" and "topic" added.
        self.last_message: dict[str, Any] | None = None
        self._push: EmasPush | None = None
        self._seen_message_ids: list[str] = []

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

    # --- push channel -----------------------------------------------------------

    @property
    def push_connected(self) -> bool:
        return self._push is not None and self._push.connected

    async def async_start_push(self) -> None:
        """Register (once) and bind a push device like the app, then listen for the car's answers.

        Never fatal: without it, commands still work and status is re-read afterwards.
        """
        entry = self.config_entry
        app_secret = entry.options.get(CONF_PUSH_APP_SECRET)
        mqtt_password = entry.options.get(CONF_PUSH_MQTT_PASSWORD)
        if not app_secret or not mqtt_password:
            _LOGGER.info(
                "e.MAS command results are off: enter the push app secret and broker password "
                "in the integration's Configure screen to turn them on"
            )
            return
        device_id = entry.data.get(CONF_PUSH_DEVICE_ID)
        uniquely_id = entry.data.get(CONF_PUSH_UNIQUELY_ID) or uuid.uuid4().hex
        install_id = entry.data.get(CONF_PUSH_INSTALL_ID) or uuid.uuid4().hex
        try:
            if not device_id:
                device_id = await self.api.push_device_id(push_device_info(uniquely_id, install_id), app_secret)
                _LOGGER.info("e.MAS push device registered")
            if (device_id, uniquely_id, install_id) != (
                entry.data.get(CONF_PUSH_DEVICE_ID), entry.data.get(CONF_PUSH_UNIQUELY_ID),
                entry.data.get(CONF_PUSH_INSTALL_ID),
            ):
                self.hass.config_entries.async_update_entry(entry, data={
                    **entry.data, CONF_PUSH_DEVICE_ID: device_id,
                    CONF_PUSH_UNIQUELY_ID: uniquely_id, CONF_PUSH_INSTALL_ID: install_id,
                })
        except EmasError as err:
            _LOGGER.warning("e.MAS command results disabled: push device registration failed: %s", err)
            return
        try:
            # The app uploads its full device info, deviceId included, once it has one.
            reply = await self.api.update_push_device(
                push_device_info(uniquely_id, install_id, device_id), app_secret
            )
            _LOGGER.info("e.MAS push device info uploaded: %s", reply)
        except EmasError as err:
            _LOGGER.warning("e.MAS push device info upload failed (results may not arrive): %s", err)
        try:
            await self.api.bind_push_device(device_id, uniquely_id)
        except EmasError as err:
            if err.code == EMAS_ERR_DUPLICATE_DEVICE:
                _LOGGER.debug("e.MAS push device already bound to your account")
            else:
                # Listen anyway: the binding may still stand from an earlier start.
                _LOGGER.warning(
                    "e.MAS push device could not be bound to your account (results may not arrive): %s", err
                )
        try:
            keepalive = await self.api.push_heartbeat() or EMAS_MQTT_DEFAULT_KEEPALIVE
        except EmasError:
            keepalive = EMAS_MQTT_DEFAULT_KEEPALIVE
        self._push = EmasPush(self.hass.loop, client_context(), self._handle_push)
        try:
            await self.hass.async_add_executor_job(self._push.start, device_id, mqtt_password, keepalive)
        except Exception as err:  # noqa: BLE001 - paho/socket errors must not stop setup
            _LOGGER.warning("e.MAS push channel could not start: %s", err)
            self._push = None

    async def async_stop_push(self) -> None:
        if self._push is not None:
            await self.hass.async_add_executor_job(self._push.stop)
            self._push = None

    @callback
    def _handle_push(self, topic: str, msg: dict[str, Any]) -> None:
        """Log every message, match command results, fire an event, refresh on status updates."""
        message_id = msg.get("messageId")
        if message_id:
            if message_id in self._seen_message_ids:
                return
            self._seen_message_ids = [*self._seen_message_ids[-49:], message_id]
        _LOGGER.info("e.MAS push message on %s: %s", topic.rsplit("/", 1)[-1], msg)
        now = dt_util.utcnow()
        self.last_message = {**msg, "topic": topic.rsplit("/", 1)[-1], "received_at": now}
        content = msg.get("content") if isinstance(msg.get("content"), dict) else {}
        vin = content.get("vin")
        service_key = content.get("serviceKey")
        if service_key or content.get("taskId"):
            targets = [vin] if vin in self.last_command else list(self.last_command)
            for target in targets:
                last = self.last_command[target]
                if service_key and service_key != last.get("service_key"):
                    continue
                self.last_command[target] = {**last, "result": content, "result_at": now}
        self.hass.bus.async_fire(
            EVENT_EMAS_MESSAGE,
            {
                "topic": self.last_message["topic"],
                "message_id": message_id,
                "category": msg.get("messageCategory"),
                "subcategory": msg.get("messageSubcategory"),
                "vin": vin,
                "service_key": service_key,
                "content": msg.get("content"),
                "notification": msg.get("notification"),
            },
        )
        self.async_update_listeners()
        if msg.get("messageSubcategory") == "VEHICLE_STATUS_UPDATE" or service_key:
            self.hass.async_create_task(self.async_request_refresh())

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

    def ac_run_time(self, vin: str) -> int | None:
        """Minutes the A/C runs: the HA setting, else the car's default (as the app sends)."""
        return self.ac_duration.get(vin) or self.ac_spec(vin).duration

    async def async_command(
        self, vin: str, service_key: str, *, duration: int | None = None, temperature: float | None = None,
        parameters: list[dict[str, Any]] | None = None,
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
                request = ctl.build_request(
                    service_key, vin, duration=duration, temperature=temperature, parameters=parameters
                )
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
