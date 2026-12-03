"""Switches: car charging start/stop and window ventilation; e.BOX charging start/stop and plug and charge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from . import emas_status as car
from .const import DOMAIN, EBOX_CHARGING_CODES
from .coordinator import EboxCoordinator, EmasCoordinator
from .entity import EboxEntity, EmasEntity


class EmasChargingSwitch(EmasEntity, SwitchEntity):
    _attr_translation_key = "charging_control"

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "charging_control")

    @property
    def is_on(self) -> bool | None:
        return car.is_charging(self._status)

    async def async_turn_on(self, **kwargs: Any) -> None:
        if car.plugged_in(self._status) is False:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_plugged_in")
        await self.coordinator.async_command(self._vin, ctl.CHARGE_START)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_command(self._vin, ctl.CHARGE_STOP)


class EmasVentilationSwitch(EmasEntity, SwitchEntity):
    """The app's window ventilation: on = RWS-BreathableON (windows partly down), off = RWS-OFF.

    Shows on while the car reports any window open, so off also closes windows opened by hand.
    """

    _attr_translation_key = "window_ventilation"
    _attr_icon = "mdi:window-open-variant"

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "window_ventilation")

    @property
    def is_on(self) -> bool | None:
        return car.any_window_open(self._status)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_command(self._vin, ctl.VENTILATION_ON)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_command(self._vin, ctl.VENTILATION_OFF)


class EboxChargingSwitch(EboxEntity, SwitchEntity):
    """The app's START / END button: remoteStartTransaction / remoteStopTransaction."""

    _attr_translation_key = "charger_charging"

    def __init__(self, coordinator: EboxCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "charger_charging")

    @property
    def _charging(self) -> dict[str, Any]:
        return (self._entry or {}).get("charging") or {}

    @property
    def is_on(self) -> bool | None:
        status = self._charging.get("status")
        return None if status is None else status in EBOX_CHARGING_CODES

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self.coordinator.last_command.get(self._device_id) or {}
        return {
            "last_command": last.get("command"),
            "last_result": last.get("result"),
            "last_result_at": last["result_at"].isoformat() if last.get("result_at") else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        dev_id = int(self._device_id)
        await self.coordinator.async_command(
            self._device_id, "start charging", lambda: self.coordinator.api.start_charging(dev_id)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        order_id = self._charging.get("orderId")
        if not order_id or int(order_id) <= 0:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_charging_session")
        dev_id = int(self._device_id)
        await self.coordinator.async_command(
            self._device_id, "stop charging", lambda: self.coordinator.api.stop_charging(dev_id, int(order_id))
        )


class EboxPlugAndChargeSwitch(EboxEntity, SwitchEntity):
    """Settings page: start charging as soon as the car is plugged in (setPlugAndCharge)."""

    _attr_translation_key = "plug_and_charge"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EboxCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "plug_and_charge")

    @property
    def _settings(self) -> dict[str, Any] | None:
        return (self._entry or {}).get("settings")

    @property
    def available(self) -> bool:
        return super().available and bool(self._settings) and "turnOn" in self._settings

    @property
    def is_on(self) -> bool | None:
        return bool((self._settings or {}).get("turnOn"))

    async def _set(self, on: bool) -> None:
        dev_id = int(self._device_id)
        await self.coordinator.async_command(
            self._device_id, f"plug and charge {'on' if on else 'off'}",
            lambda: self.coordinator.api.set_plug_and_charge(dev_id, on),
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        entities: list[SwitchEntity] = [EmasChargingSwitch(coordinator, vin) for vin in coordinator.data]
        entities += [
            EmasVentilationSwitch(coordinator, vin)
            for vin in coordinator.data
            if ctl.supports(coordinator.capabilities.get(vin), ctl.CAP_VENTILATION)
        ]
        async_add_entities(entities)
    elif isinstance(coordinator, EboxCoordinator):
        async_add_entities(
            entity
            for dev_id in coordinator.data
            for entity in (EboxChargingSwitch(coordinator, dev_id), EboxPlugAndChargeSwitch(coordinator, dev_id))
        )
