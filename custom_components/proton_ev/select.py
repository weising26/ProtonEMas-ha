"""Select: seat ventilation level per front seat, like the app's A/C screen (off or fan level 1-3)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from . import emas_status as car
from .coordinator import EmasCoordinator
from .entity import EmasEntity

OPTIONS = ["off", "level_1", "level_2", "level_3"]  # index = the level the car uses


class EmasSeatVentSelect(EmasEntity, SelectEntity):
    """Off = RCE-Ventilation<Seat>OFF; a level = RCE-Ventilation<Seat>ON with rce.ventilation.<seat>."""

    _attr_options = OPTIONS
    _attr_icon = "mdi:car-seat-cooler"

    def __init__(self, coordinator: EmasCoordinator, vin: str, seat: str) -> None:
        super().__init__(coordinator, vin, f"{seat}_seat_ventilation")
        self._seat = seat
        self._attr_translation_key = f"{seat}_seat_ventilation"

    @property
    def current_option(self) -> str | None:
        level = car.seat_vent_level(self._status, self._seat)
        return OPTIONS[level] if level is not None and 0 <= level < len(OPTIONS) else None

    async def async_select_option(self, option: str) -> None:
        service_key, parameters = ctl.seat_vent_command(self._seat, OPTIONS.index(option))
        await self.coordinator.async_command(self._vin, service_key, parameters=parameters)


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(
            EmasSeatVentSelect(coordinator, vin, seat)
            for vin in coordinator.data
            if ctl.supports(coordinator.capabilities.get(vin), ctl.CAP_SEAT_VENT)
            for seat in ctl.SEAT_VENT
        )
