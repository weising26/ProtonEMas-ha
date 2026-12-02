"""Diagnostics: the raw cloud data, with secrets and identifiers redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import ProtonEvConfigEntry
from .const import CONF_ACCESS_TOKEN, CONF_DEVICE_ID, CONF_EMAIL, CONF_PASSWORD_ENC, CONF_PHONE

TO_REDACT = {
    CONF_ACCESS_TOKEN, CONF_DEVICE_ID, CONF_EMAIL, CONF_PASSWORD_ENC, CONF_PHONE,
    "vin", "plateNo", "customPlateNo", "userId", "latitude", "longitude", "altitude",
    "deviceNumber", "deviceName", "vehicleName", "vehicleModelUrl", "networkName",
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ProtonEvConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        # Keys are VINs / charger ids, so replace them with positions.
        "data": [async_redact_data(value, TO_REDACT) for value in (coordinator.data or {}).values()],
    }
