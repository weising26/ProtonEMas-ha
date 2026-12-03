"""Proton EV: read your PROTON e.MAS car and e.BOX home charger in Home Assistant."""

from __future__ import annotations

from typing import TypeAlias

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    ACCOUNT_EBOX,
    CONF_ACCESS_TOKEN,
    CONF_ACCOUNT_TYPE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD_ENC,
    CONF_SCAN_INTERVAL,
    DEFAULT_EBOX_SCAN_INTERVAL,
    DEFAULT_EMAS_SCAN_INTERVAL,
)
from .coordinator import EboxCoordinator, EmasCoordinator
from .ebox_api import EboxApi
from .emas_api import EmasApi

EBOX_PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.NUMBER]
EMAS_PLATFORMS = [
    Platform.SENSOR, Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER,
    Platform.BUTTON, Platform.CLIMATE, Platform.LOCK, Platform.SWITCH,
    Platform.NUMBER, Platform.SELECT,
]

ProtonEvConfigEntry: TypeAlias = ConfigEntry[EboxCoordinator | EmasCoordinator]


def _platforms(entry: ConfigEntry) -> list[Platform]:
    return EBOX_PLATFORMS if entry.data[CONF_ACCOUNT_TYPE] == ACCOUNT_EBOX else EMAS_PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ProtonEvConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    coordinator: EboxCoordinator | EmasCoordinator
    if entry.data[CONF_ACCOUNT_TYPE] == ACCOUNT_EBOX:
        api = EboxApi(session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD_ENC])
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_EBOX_SCAN_INTERVAL)
        coordinator = EboxCoordinator(hass, entry, api, interval)
    else:
        api = EmasApi(session, entry.data[CONF_DEVICE_ID], entry.data.get(CONF_ACCESS_TOKEN))
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_EMAS_SCAN_INTERVAL)
        coordinator = EmasCoordinator(hass, entry, api, interval)

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    if isinstance(coordinator, EboxCoordinator):
        await coordinator.async_start_push()
        entry.async_on_unload(coordinator.async_stop_push)
        entry.async_on_unload(coordinator.cancel_refreshes)
    else:
        entry.async_on_unload(coordinator.cancel_refreshes)
        await coordinator.async_start_push()
        entry.async_on_unload(coordinator.async_stop_push)

    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options))
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    return True


async def _async_reload_on_options(hass: HomeAssistant, entry: ProtonEvConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ProtonEvConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, _platforms(entry))
