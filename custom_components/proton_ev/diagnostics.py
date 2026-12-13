"""Diagnostics: the raw cloud data, with secrets and identifiers redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import ProtonEvConfigEntry
from .const import (
    CONF_ACCESS_TOKEN, CONF_DEVICE_ID, CONF_EMAIL, CONF_PASSWORD_ENC, CONF_PHONE, CONF_PIN_MD5,
    CONF_PUSH_APP_SECRET, CONF_PUSH_DEVICE_ID, CONF_PUSH_INSTALL_ID, CONF_PUSH_MQTT_PASSWORD, CONF_PUSH_UNIQUELY_ID,
)

TO_REDACT = {
    CONF_ACCESS_TOKEN, CONF_DEVICE_ID, CONF_EMAIL, CONF_PASSWORD_ENC, CONF_PHONE, CONF_PIN_MD5,
    CONF_PUSH_APP_SECRET, CONF_PUSH_DEVICE_ID, CONF_PUSH_INSTALL_ID, CONF_PUSH_MQTT_PASSWORD, CONF_PUSH_UNIQUELY_ID,
    "vin", "plateNo", "customPlateNo", "userId", "latitude", "longitude", "altitude",
    "deviceNumber", "deviceName", "vehicleName", "vehicleModelUrl", "networkName",
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ProtonEvConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        # Keys are VINs / charger ids, so replace them with positions.
        "data": [async_redact_data(value, TO_REDACT) for value in (coordinator.data or {}).values()],
        # What the car supports (A/C range, run time, remote-control lock-out), per car.
        "capabilities": list(getattr(coordinator, "capabilities", {}).values()),
    }
