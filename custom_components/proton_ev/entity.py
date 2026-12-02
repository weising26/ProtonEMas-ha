"""Base entities that tie each entity to its charger or car device."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EboxCoordinator, EmasCoordinator


class EboxEntity(CoordinatorEntity[EboxCoordinator]):
    """An entity belonging to one e.BOX charger."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EboxCoordinator, device_id: str, key: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        dev = coordinator.data[device_id]["device"]
        number = str(dev.get("deviceNumber") or device_id)
        self._attr_unique_id = f"ebox_{number}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"ebox_{number}")},
            manufacturer="PROTON / Joyson Quin",
            model=f"e.BOX {dev.get('ratedPower', '?')} kW",
            name=dev.get("deviceName") or f"e.BOX {number}",
            serial_number=number,
        )

    @property
    def _entry(self) -> dict[str, Any] | None:
        return (self.coordinator.data or {}).get(self._device_id)

    @property
    def available(self) -> bool:
        return super().available and self._entry is not None


class EmasEntity(CoordinatorEntity[EmasCoordinator]):
    """An entity belonging to one e.MAS car."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: EmasCoordinator, vin: str, key: str) -> None:
        super().__init__(coordinator)
        self._vin = vin
        vehicle = coordinator.data[vin]["vehicle"]
        self._attr_unique_id = f"emas_{vin}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"emas_{vin}")},
            manufacturer="PROTON",
            model=vehicle.get("modelName") or vehicle.get("matName") or "e.MAS",
            name=vehicle.get("vehicleName") or vehicle.get("plateNo") or f"e.MAS {vin[-6:]}",
            serial_number=vin,
        )

    @property
    def _status(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get(self._vin) or {}).get("status") or {}

    @property
    def available(self) -> bool:
        # Unavailable until the cloud has returned a status at least once.
        return super().available and bool(self._status)
