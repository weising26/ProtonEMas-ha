"""Sensors for the e.BOX charger and the e.MAS car."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ProtonEvConfigEntry
from .const import EBOX_STATUS_MAP, EBOX_STATUS_OPTIONS
from .coordinator import EboxCoordinator, EmasCoordinator
from .emas_status import CHARGE_STATE_OPTIONS, charge_state, notice_time, result_text
from .entity import EboxEntity, EmasEntity


def num(value: Any) -> float | None:
    """Cloud values arrive as numbers or numeric strings; anything else is unknown."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# --- e.BOX -------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class EboxSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]


def _ebox_status(entry: dict[str, Any]) -> str:
    code = entry["charging"].get("status", entry["device"].get("status"))
    return EBOX_STATUS_MAP.get(code, "unknown") if isinstance(code, int) else "unknown"


def _charging(key: str) -> Callable[[dict[str, Any]], float | None]:
    return lambda entry: num(entry["charging"].get(key))


EBOX_SENSORS: tuple[EboxSensorDescription, ...] = (
    EboxSensorDescription(
        key="status", translation_key="charger_status",
        device_class=SensorDeviceClass.ENUM, options=EBOX_STATUS_OPTIONS,
        value_fn=_ebox_status,
    ),
    EboxSensorDescription(
        key="power", translation_key="charging_power",
        device_class=SensorDeviceClass.POWER, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT, suggested_display_precision=2,
        value_fn=_charging("power"),
    ),
    EboxSensorDescription(
        key="session_energy", translation_key="session_energy",
        device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR, suggested_display_precision=2,
        value_fn=_charging("energy"),
    ),
    EboxSensorDescription(
        key="total_energy", translation_key="total_energy",
        device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR, suggested_display_precision=2,
        value_fn=lambda entry: entry.get("total_energy"),
    ),
    EboxSensorDescription(
        key="session_duration", translation_key="session_duration",
        device_class=SensorDeviceClass.DURATION, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.SECONDS, suggested_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=_charging("chargingTime"),
    ),
    *(
        EboxSensorDescription(
            key=f"voltage_{p.lower()}", translation_key=f"voltage_{p.lower()}",
            device_class=SensorDeviceClass.VOLTAGE, state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            entity_registry_enabled_default=(p == "A"),
            value_fn=_charging(f"voltage{p}"),
        )
        for p in "ABC"
    ),
    *(
        EboxSensorDescription(
            key=f"current_{p.lower()}", translation_key=f"current_{p.lower()}",
            device_class=SensorDeviceClass.CURRENT, state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            entity_registry_enabled_default=(p == "A"),
            value_fn=_charging(f"current{p}"),
        )
        for p in "ABC"
    ),
    EboxSensorDescription(
        key="error_code", translation_key="error_code", entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda entry: entry["charging"].get("vendorErrorCode") or None,
    ),
)


class EboxSensor(EboxEntity, SensorEntity):
    entity_description: EboxSensorDescription

    def __init__(self, coordinator: EboxCoordinator, device_id: str, description: EboxSensorDescription) -> None:
        super().__init__(coordinator, device_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        entry = self._entry
        return self.entity_description.value_fn(entry) if entry else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "status" or not (entry := self._entry):
            return None
        return {
            "status_code": entry["charging"].get("status", entry["device"].get("status")),
            "communication_mode": entry["device"].get("communicationMode"),
        }


# --- e.MAS -------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class EmasSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]


def _field(key: str) -> Callable[[dict[str, Any]], float | None]:
    return lambda status: num(status.get(key))


def _battery(status: dict[str, Any]) -> float | None:
    """The app's status model has both; the e.MAS 7 sends only powerBatteryLevel."""
    value = num(status.get("stateOfCharge"))
    return value if value is not None else num(status.get("powerBatteryLevel"))


def _range(status: dict[str, Any]) -> float | None:
    value = num(status.get("distanceToEmptyOnBatteryOnly"))
    return value if value is not None else num(status.get("distanceToEmpty"))


def _updated(status: dict[str, Any]) -> datetime | None:
    raw = num(status.get("updateTime"))
    if raw is None or raw <= 0:
        return None
    return datetime.fromtimestamp(raw / 1000 if raw > 1e11 else raw, tz=timezone.utc)


EMAS_SENSORS: tuple[EmasSensorDescription, ...] = (
    EmasSensorDescription(
        key="battery", translation_key="battery",
        device_class=SensorDeviceClass.BATTERY, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE, value_fn=_battery,
    ),
    EmasSensorDescription(
        key="range", translation_key="range",
        device_class=SensorDeviceClass.DISTANCE, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.KILOMETERS, value_fn=_range,
    ),
    EmasSensorDescription(
        key="odometer", translation_key="odometer",
        device_class=SensorDeviceClass.DISTANCE, state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.KILOMETERS, value_fn=_field("odometer"),
    ),
    EmasSensorDescription(
        key="charge_state", translation_key="charge_state",
        device_class=SensorDeviceClass.ENUM, options=CHARGE_STATE_OPTIONS,
        value_fn=lambda status: charge_state(status.get("chargerState")),
    ),
    EmasSensorDescription(
        key="time_to_full", translation_key="time_to_full",
        device_class=SensorDeviceClass.DURATION, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES, value_fn=_field("timeToFullyCharged"),
    ),
    EmasSensorDescription(
        key="charge_voltage", translation_key="charge_voltage",
        device_class=SensorDeviceClass.VOLTAGE, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT, value_fn=_field("chargeUAct"),
        entity_registry_enabled_default=False,
    ),
    EmasSensorDescription(
        key="charge_current", translation_key="charge_current",
        device_class=SensorDeviceClass.CURRENT, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE, value_fn=_field("chargeIAct"),
        entity_registry_enabled_default=False,
    ),
    EmasSensorDescription(
        key="outside_temperature", translation_key="outside_temperature",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS, value_fn=_field("exteriorTemp"),
    ),
    EmasSensorDescription(
        key="cabin_temperature", translation_key="cabin_temperature",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS, value_fn=_field("interiorTemp"),
    ),
    *(
        EmasSensorDescription(
            key=f"tyre_pressure_{key}", translation_key=f"tyre_pressure_{key}",
            device_class=SensorDeviceClass.PRESSURE, state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPressure.KPA, value_fn=_field(f"tyreStatus{field}"),
        )
        for key, field in (
            ("front_left", "LeftFront"), ("front_right", "RightFront"),
            ("rear_left", "LeftRear"), ("rear_right", "RightRear"),
        )
    ),
    EmasSensorDescription(
        key="distance_to_service", translation_key="distance_to_service",
        device_class=SensorDeviceClass.DISTANCE, native_unit_of_measurement=UnitOfLength.KILOMETERS,
        entity_category=EntityCategory.DIAGNOSTIC, value_fn=_field("distanceToService"),
    ),
    EmasSensorDescription(
        key="days_to_service", translation_key="days_to_service",
        native_unit_of_measurement=UnitOfTime.DAYS, device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC, value_fn=_field("daysToService"),
    ),
    EmasSensorDescription(
        key="last_update", translation_key="last_update",
        device_class=SensorDeviceClass.TIMESTAMP, entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_updated,
    ),
)


class EmasSensor(EmasEntity, SensorEntity):
    entity_description: EmasSensorDescription

    def __init__(self, coordinator, vin: str, description: EmasSensorDescription) -> None:
        super().__init__(coordinator, vin, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self._status)


class EmasNotificationSensor(EmasEntity, SensorEntity):
    """Latest message in the app's Vehicle notifications: where remote-control results show up."""

    _attr_translation_key = "last_notification"

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "last_notification")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.notifications is not None

    @property
    def native_value(self) -> str | None:
        items = self.coordinator.notifications or []
        if not items:
            return None
        text = str(items[0].get("messageContent") or "").strip()
        return text[:255] or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        items = self.coordinator.notifications or []
        recent = [
            {
                "time": t.isoformat() if (t := notice_time(i)) else i.get("createTime"),
                "message": i.get("messageContent"),
            }
            for i in items[:5]
        ]
        return {"time": recent[0]["time"] if recent else None, "recent": recent}


class EmasLastCommandSensor(EmasEntity, SensorEntity):
    """The last command Home Assistant sent, and what the cloud answered."""

    _attr_translation_key = "last_command"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "last_command")

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> datetime | None:
        return (self.coordinator.last_command.get(self._vin) or {}).get("sent_at")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self.coordinator.last_command.get(self._vin) or {}
        response = last.get("response") or {}
        result = last.get("result") or {}
        return {
            "command": last.get("service_key"),
            "request_id": response.get("requestId") if isinstance(response, dict) else None,
            "response": response or None,
            "result": result_text(result),
            "result_code": result.get("code") if result else None,
            "result_at": last["result_at"].isoformat() if last.get("result_at") else None,
            "result_detail": result or None,
        }


class EmasLastMessageSensor(EmasEntity, SensorEntity):
    """Newest message on the app's push channel (command results, status updates)."""

    _attr_translation_key = "last_message"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: EmasCoordinator, vin: str) -> None:
        super().__init__(coordinator, vin, "last_message")

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> datetime | None:
        return (self.coordinator.last_message or {}).get("received_at")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        msg = self.coordinator.last_message or {}
        content = msg.get("content") if isinstance(msg.get("content"), dict) else {}
        notification = msg.get("notification") if isinstance(msg.get("notification"), dict) else {}
        return {
            "connected": self.coordinator.push_connected,
            "subcategory": msg.get("messageSubcategory"),
            "category": msg.get("messageCategory"),
            "text": result_text({**notification, **content}),
            "content": msg.get("content"),
        }


async def async_setup_entry(
    hass: HomeAssistant, entry: ProtonEvConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    if isinstance(coordinator, EboxCoordinator):
        async_add_entities(
            EboxSensor(coordinator, dev_id, desc) for dev_id in coordinator.data for desc in EBOX_SENSORS
        )
    else:
        async_add_entities(
            EmasSensor(coordinator, vin, desc) for vin in coordinator.data for desc in EMAS_SENSORS
        )
        async_add_entities(
            entity
            for vin in coordinator.data
            for entity in (
                EmasNotificationSensor(coordinator, vin),
                EmasLastCommandSensor(coordinator, vin),
                EmasLastMessageSensor(coordinator, vin),
            )
        )
