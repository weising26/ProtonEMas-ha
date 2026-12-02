"""Car lock: shows the central lock and can lock the car. Unlocking is not offered."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from . import emas_status as car
from .const import DOMAIN
from .coordinator import EmasCoordinator
from .entity import EmasEntity


class EmasLock(EmasEntity, LockEntity):
    _attr_translation_key = "car_lock"

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "car_lock")
        self._locking = False

    @property
    def is_locked(self) -> bool | None:
        return car.is_locked(self._status)

    @property
    def is_locking(self) -> bool:
        return self._locking and not self.is_locked

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.is_locked:
            self._locking = False
        super()._handle_coordinator_update()

    async def async_lock(self, **kwargs: Any) -> None:
        self._locking = True
        self.async_write_ha_state()
        try:
            await self.coordinator.async_command(self._vin, ctl.LOCK)
        except HomeAssistantError:
            self._locking = False
            self.async_write_ha_state()
            raise

    async def async_unlock(self, **kwargs: Any) -> None:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="unlock_not_supported")


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasLock(coordinator, vin) for vin in coordinator.data)
