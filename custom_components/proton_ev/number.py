"""Numbers: the e.BOX fixed charging current (the app's load-balance page, fixed mode) and the car's A/C run time."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfElectricCurrent, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from .const import EBOX_MIN_CURRENT
from .coordinator import EboxCoordinator, EmasCoordinator
from .ebox_api import current_limits
from .entity import EboxEntity, EmasEntity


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
    def extra_state_attributes(self) -> dict[str, Any]:
        entry = self._entry or {}
        lb = entry.get("load_balance") or {}
        limits = self._limits
        return {
            "model_code": (entry.get("settings") or {}).get("modelCode"),
            "load_balance_mode": {0: "fixed", 1: "meter"}.get(lb.get("model"), lb.get("model")),
            "current": lb.get("current"),
            "max_current": lb.get("maxCurrent"),
            "rated_current": lb.get("ratedCurrent"),
            "api": ("v2" if limits[2] else "v1") if limits else None,
        }

    @property
    def native_value(self) -> float | None:
        return self._limits[0] if self._limits else None

    @property
    def native_max_value(self) -> float:
        limits = self._limits
        return float(limits[1]) if limits and limits[1] else 32.0

    async def async_set_native_value(self, value: float) -> None:
        limits = self._limits
        await self.coordinator.async_set_current(
            self._device_id, int(round(value)), v2=bool(limits and limits[2])
        )


class EmasAcRunTimeNumber(EmasEntity, RestoreNumber):
    """How long the A/C runs when turned on from HA (sent as the command's duration).

    The app has no picker: it always sends the car's DEFAULT_START_TIME, which is where this starts.
    """

    _attr_translation_key = "ac_run_time"
    _attr_icon = "mdi:timer-cog-outline"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "ac_run_time")
        default = coordinator.ac_spec(vin).duration
        self._default = default or ctl.AC_FALLBACK_DURATION
        self._attr_native_min_value = min(ctl.AC_MIN_DURATION, self._default)
        self._attr_native_max_value = max(ctl.AC_MAX_DURATION, self._default)
        self._attr_native_value = self._default

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"car_default": self.coordinator.ac_spec(self._vin).duration}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last and last.native_value is not None:
            value = int(last.native_value)
            if self._attr_native_min_value <= value <= self._attr_native_max_value:
                self._attr_native_value = value
        self.coordinator.ac_duration[self._vin] = int(self._attr_native_value)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = int(round(value))
        self.coordinator.ac_duration[self._vin] = self._attr_native_value
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EboxCoordinator):
        async_add_entities(EboxCurrentNumber(coordinator, dev_id) for dev_id in coordinator.data)
    elif isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasAcRunTimeNumber(coordinator, vin) for vin in coordinator.data)
