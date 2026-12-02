"""Number: the e.BOX fixed charging current (the app's load-balance page, fixed mode)."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from .const import EBOX_MIN_CURRENT
from .coordinator import EboxCoordinator
from .ebox_api import current_limits
from .entity import EboxEntity


class EboxCurrentNumber(EboxEntity, NumberEntity):
    _attr_translation_key = "charging_current_limit"
    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_native_step = 1
    _attr_native_min_value = EBOX_MIN_CURRENT
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EboxCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "charging_current_limit")

    @property
    def _limits(self) -> tuple[int | None, int | None, bool] | None:
        entry = self._entry or {}
        return current_limits(entry.get("load_balance"), entry.get("settings"))

    @property
    def available(self) -> bool:
        return super().available and self._limits is not None

    @property
    def native_value(self) -> float | None:
        return self._limits[0] if self._limits else None

    @property
    def native_max_value(self) -> float:
        limits = self._limits
        return float(limits[1]) if limits and limits[1] else 32.0

    async def async_set_native_value(self, value: float) -> None:
        limits = self._limits
        v2 = bool(limits and limits[2])
        dev_id = int(self._device_id)
        current = int(round(value))
        await self.coordinator.async_command(
            self._device_id, f"charging current {current} A",
            lambda: self.coordinator.api.set_current(dev_id, current, v2=v2),
        )


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EboxCoordinator):
        async_add_entities(EboxCurrentNumber(coordinator, dev_id) for dev_id in coordinator.data)
