"""Switch: start or stop charging (the car must be plugged in)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from . import emas_status as car
from .const import DOMAIN
from .coordinator import EmasCoordinator
from .entity import EmasEntity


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


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasChargingSwitch(coordinator, vin) for vin in coordinator.data)
