"""Climate: remote A/C on/off with a target temperature, like the app's A/C screen."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from . import emas_status as car
from .coordinator import EmasCoordinator
from .entity import EmasEntity
from .sensor import num

DEFAULT_TARGET = 22.0


class EmasClimate(EmasEntity, ClimateEntity, RestoreEntity):
    _attr_translation_key = "air_conditioning"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.COOL]
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "air_conditioning")
        self._spec = coordinator.ac_spec(vin)
        self._attr_min_temp = self._spec.min_temp
        self._attr_max_temp = self._spec.max_temp
        self._attr_target_temperature_step = self._spec.step
        self._attr_target_temperature = self._spec.clamp(DEFAULT_TARGET)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        value = num(last.attributes.get(ATTR_TEMPERATURE)) if last else None
        if value is not None:
            self._attr_target_temperature = self._spec.clamp(value)

    @property
    def hvac_mode(self) -> HVACMode | None:
        on = car.climate_on(self._status)
        return None if on is None else (HVACMode.COOL if on else HVACMode.OFF)

    @property
    def current_temperature(self) -> float | None:
        return num(self._status.get("interiorTemp"))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_command(self._vin, ctl.AC_OFF)
        else:
            await self.coordinator.async_command(
                self._vin, ctl.AC_ON, duration=self.coordinator.ac_run_time(self._vin),
                temperature=self._attr_target_temperature,
            )

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.COOL)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        value = kwargs.get(ATTR_TEMPERATURE)
        if value is not None:
            self._attr_target_temperature = self._spec.clamp(float(value))
            self.async_write_ha_state()
        mode = kwargs.get(ATTR_HVAC_MODE)
        if mode is not None:
            await self.async_set_hvac_mode(mode)
        elif value is not None and self.hvac_mode == HVACMode.COOL:
            # Already running: the app sends a temperature-only command.
            await self.coordinator.async_command(
                self._vin, ctl.AC_TEMPERATURE, temperature=self._attr_target_temperature
            )


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasClimate(coordinator, vin) for vin in coordinator.data)
