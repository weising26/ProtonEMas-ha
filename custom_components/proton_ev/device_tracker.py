"""Car location from the e.MAS vehicle status."""

from __future__ import annotations

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from .coordinator import EmasCoordinator
from .entity import EmasEntity
from .sensor import num


class EmasTracker(EmasEntity, TrackerEntity):
    _attr_name = None  # the device name, e.g. "My e.MAS 7"

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "location")

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        value = num(self._status.get("latitude"))
        return value if value not in (None, 0) else None

    @property
    def longitude(self) -> float | None:
        value = num(self._status.get("longitude"))
        return value if value not in (None, 0) else None


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasTracker(coordinator, vin) for vin in coordinator.data)
