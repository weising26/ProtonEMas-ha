"""Binary sensors: charger charging/online; car locks, openings, plug and climate."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_status as car
from .const import EBOX_CHARGING_CODES
from .coordinator import EboxCoordinator
from .entity import EboxEntity, EmasEntity


@dataclass(frozen=True, kw_only=True)
class ProtonBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], bool | None]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _ebox_code(entry: dict[str, Any]) -> Any:
    return entry["charging"].get("status", entry["device"].get("status"))


EBOX_BINARY: tuple[ProtonBinaryDescription, ...] = (
    ProtonBinaryDescription(
        key="charging", translation_key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda e: _ebox_code(e) in EBOX_CHARGING_CODES,
    ),
    ProtonBinaryDescription(
        key="online", translation_key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY, entity_category=EntityCategory.DIAGNOSTIC,
        # The app treats status 0 (and 10) as offline/unavailable.
        value_fn=lambda e: _ebox_code(e) not in (0, 10, None),
    ),
)

# For "opening" sensors Home Assistant shows on = open; for "lock", on = unlocked.
EMAS_BINARY: tuple[ProtonBinaryDescription, ...] = (
    ProtonBinaryDescription(
        key="lock", translation_key="lock", device_class=BinarySensorDeviceClass.LOCK,
        value_fn=lambda s: None if (v := car.is_locked(s)) is None else not v,
    ),
    ProtonBinaryDescription(
        key="doors", translation_key="doors", device_class=BinarySensorDeviceClass.DOOR,
        value_fn=car.any_door_open, attrs_fn=car.door_details,
    ),
    ProtonBinaryDescription(
        key="windows", translation_key="windows", device_class=BinarySensorDeviceClass.WINDOW,
        value_fn=car.any_window_open, attrs_fn=car.window_details,
    ),
    ProtonBinaryDescription(
        key="trunk", translation_key="trunk", device_class=BinarySensorDeviceClass.OPENING,
        value_fn=car.trunk_open,
    ),
    ProtonBinaryDescription(
        key="bonnet", translation_key="bonnet", device_class=BinarySensorDeviceClass.OPENING,
        value_fn=car.hood_open,
    ),
    ProtonBinaryDescription(
        key="sunroof", translation_key="sunroof", device_class=BinarySensorDeviceClass.OPENING,
        value_fn=car.sunroof_open,
    ),
    ProtonBinaryDescription(
        key="charge_port", translation_key="charge_port", device_class=BinarySensorDeviceClass.OPENING,
        value_fn=car.charge_lid_open, attrs_fn=car.charge_lid_details,
    ),
    ProtonBinaryDescription(
        key="plugged_in", translation_key="plugged_in", device_class=BinarySensorDeviceClass.PLUG,
        value_fn=car.plugged_in,
    ),
    ProtonBinaryDescription(
        key="charging", translation_key="charging", device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=car.is_charging,
    ),
    ProtonBinaryDescription(
        key="climate", translation_key="climate", device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=car.climate_on,
    ),
    ProtonBinaryDescription(
        key="tyre_warning", translation_key="tyre_warning", device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=car.tyre_warning, attrs_fn=car.tyre_details,
    ),
)


class EboxBinarySensor(EboxEntity, BinarySensorEntity):
    entity_description: ProtonBinaryDescription

    def __init__(self, coordinator, device_id: str, description: ProtonBinaryDescription) -> None:
        super().__init__(coordinator, device_id, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        entry = self._entry
        return self.entity_description.value_fn(entry) if entry else None


class EmasBinarySensor(EmasEntity, BinarySensorEntity):
    entity_description: ProtonBinaryDescription

    def __init__(self, coordinator, vin: str, description: ProtonBinaryDescription) -> None:
        super().__init__(coordinator, vin, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self._status)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        return fn(self._status) if fn else None


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EboxCoordinator):
        async_add_entities(
            EboxBinarySensor(coordinator, dev_id, desc) for dev_id in coordinator.data for desc in EBOX_BINARY
        )
    else:
        async_add_entities(
            EmasBinarySensor(coordinator, vin, desc) for vin in coordinator.data for desc in EMAS_BINARY
        )
