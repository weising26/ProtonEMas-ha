"""Buttons: flash the car's lights, or horn + lights (find my car)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from . import emas_control as ctl
from .coordinator import EmasCoordinator
from .entity import EmasEntity


@dataclass(frozen=True, kw_only=True)
class EmasButtonDescription(ButtonEntityDescription):
    service_key: str


BUTTONS: tuple[EmasButtonDescription, ...] = (
    EmasButtonDescription(key="flash_lights", translation_key="flash_lights", service_key=ctl.FLASH_LIGHTS),
    # Off by default: the horn is loud, and automations can press buttons at any hour.
    EmasButtonDescription(
        key="horn_and_lights", translation_key="horn_and_lights", service_key=ctl.HORN_AND_LIGHTS,
        entity_registry_enabled_default=False,
    ),
)


class EmasButton(EmasEntity, ButtonEntity):
    entity_description: EmasButtonDescription

    def __init__(self, coordinator: EmasCoordinator, vin: str, description: EmasButtonDescription) -> None:
        super().__init__(coordinator, vin, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.coordinator.async_command(self._vin, self.entity_description.service_key)


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EmasCoordinator):
        async_add_entities(EmasButton(coordinator, vin, desc) for vin in coordinator.data for desc in BUTTONS)
