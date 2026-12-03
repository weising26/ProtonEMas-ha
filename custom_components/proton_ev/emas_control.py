"""Remote commands for the e.MAS car, as the app's ACO SDK builds them.

From com.malaysia.acosdk.rvc (a.u1.a builds CommandRequest from a Command;
RemoteVehicleControlServiceImpl.prepareRequest fills the A/C duration from the
car's capabilities). Only the low-risk set is wired up in Home Assistant:
lock, lights, horn + lights, A/C on/off/temperature, charging start/stop,
window ventilation (windows partly down) and closing the windows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# serviceKey per command (app: a.u1.a)
LOCK = "RDL-OFF"
UNLOCK = "RDU-ON"
FLASH_LIGHTS = "RHL-LIGHT"
HORN_AND_LIGHTS = "RHL-HornAndLight"
AC_ON = "RCE-ON"
AC_OFF = "RCE-OFF"
AC_TEMPERATURE = "RCE-Temperature"
CHARGE_START = "RCS-ChargingStart"
CHARGE_STOP = "RCS-ChargingStop"
VENTILATION_ON = "RWS-BreathableON"  # app: Command.OpenVentilation (windows partly down)
VENTILATION_OFF = "RWS-OFF"  # app: Command.CloseVentilation (closes the windows)
# Seat ventilation (app: Command.SetupSeatVentilation for one seat; level 1-3, 0 = off)
SEAT_VENT = {
    "driver": ("RCE-VentilationDriverON", "RCE-VentilationDriverOFF", "rce.ventilation.driver"),
    "passenger": ("RCE-VentilationPassengerON", "RCE-VentilationPassengerOFF", "rce.ventilation.passenger"),
}
SEAT_VENT_LEVELS = (0, 1, 2, 3)  # the app cycles 3 -> 2 -> 1 -> 0 -> 3

# Capability item codes (app: Capability.TurnOnAcVentilation / DisableVehicleControl / Ventilation)
CAP_AC = "A001X006Y001-RCE"
CAP_DISABLE_CONTROL = "D001X001Y024"
CAP_VENTILATION = ("A001X001Y005-RWS", "A001X001Y020-RWS")
CAP_SEAT_VENT = ("A001X006Y007-RSV", "A001X006Y008-RCE")  # app: Capability.TurnOnSeatVentilation

# A/C run time in minutes. The app always sends the car's DEFAULT_START_TIME and has no picker,
# so these bounds are ours, not the car's.
AC_MIN_DURATION = 5
AC_MAX_DURATION = 30
AC_FALLBACK_DURATION = 10

# App defaults (AirConditionerSettingsContract.State) when the car doesn't say.
DEFAULT_MIN_TEMP = 15.5
DEFAULT_MAX_TEMP = 28.0
DEFAULT_TEMP_STEP = 1.0
SHIFT_LEVELS = [17.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 24.0]


def temperature_value(temperature: float) -> str:
    """The app sends String.valueOf(float): 22 -> "22.0", 22.5 -> "22.5"."""
    return str(float(round(float(temperature) * 10) / 10))


def build_request(
    service_key: str, vin: str, *, duration: int | None = None, temperature: float | None = None,
    parameters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """CommandRequest as the app's JSON library writes it (null fields are left out)."""
    body: dict[str, Any] = {"serviceKey": service_key, "vin": vin}
    if duration is not None:
        body["duration"] = int(duration)
    params = list(parameters or [])
    if temperature is not None:
        params.insert(0, {"key": "rce.temp", "stringVal": temperature_value(temperature)})
    if params:
        body["parameters"] = params
    return body


def seat_vent_command(seat: str, level: int) -> tuple[str, list[dict[str, Any]] | None]:
    """serviceKey and parameters for one seat, as a.u1.a builds SetupSeatVentilation."""
    on, off, key = SEAT_VENT[seat]
    if int(level) <= 0:
        return off, None
    return on, [{"key": key, "intVal": int(level)}]


def _walk(capabilities: list[dict[str, Any]] | None):
    for item in capabilities or []:
        if isinstance(item, dict):
            yield item
            yield from _walk(item.get("child"))


def find_capability(capabilities: list[dict[str, Any]] | None, item_code: str) -> dict[str, Any] | None:
    return next((c for c in _walk(capabilities) if c.get("itemCode") == item_code), None)


def ability_values(capabilities: list[dict[str, Any]] | None, item_code: str) -> dict[str, str]:
    cap = find_capability(capabilities, item_code) or {}
    values = cap.get("abilityValue") or []
    return {
        v["abilityCode"]: v.get("value")
        for v in values
        if isinstance(v, dict) and v.get("abilityCode")
    }


def control_disabled(capabilities: list[dict[str, Any]] | None) -> bool:
    """App: isRemoteControlAllowed -> false when the DisableVehicleControl item is present."""
    return find_capability(capabilities, CAP_DISABLE_CONTROL) is not None


def supports(capabilities: list[dict[str, Any]] | None, item_codes: tuple[str, ...]) -> bool:
    """True when the car lists one of the item codes, or when its capabilities couldn't be read."""
    if not capabilities:
        return True
    return any(find_capability(capabilities, code) is not None for code in item_codes)


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class AcSpec:
    min_temp: float = DEFAULT_MIN_TEMP
    max_temp: float = DEFAULT_MAX_TEMP
    step: float = DEFAULT_TEMP_STEP
    levels: list[float] = field(default_factory=list)  # set when the car uses fixed levels
    duration: int | None = None  # minutes the A/C runs (DEFAULT_START_TIME)

    def clamp(self, temperature: float) -> float:
        if self.levels:
            return min(self.levels, key=lambda level: abs(level - temperature))
        value = min(max(temperature, self.min_temp), self.max_temp)
        if self.step > 0:
            value = self.min_temp + round((value - self.min_temp) / self.step) * self.step
        return round(min(value, self.max_temp), 1)


def ac_spec(capabilities: list[dict[str, Any]] | None) -> AcSpec:
    """App: AirConditionerSettingsViewModel.<init> reads these ability codes."""
    values = ability_values(capabilities, CAP_AC)
    spec = AcSpec()
    duration = _float(values.get("DEFAULT_START_TIME"))
    spec.duration = int(duration) if duration is not None else None
    if values.get("TEMPERATURE_CONTROL_TYPE") == "SHIFT":
        spec.levels = list(SHIFT_LEVELS)
        spec.min_temp, spec.max_temp, spec.step = SHIFT_LEVELS[0], SHIFT_LEVELS[-1], 1.0
        return spec
    bounds = [b for b in (_float(x) for x in str(values.get("TEMPERATURE_CONFIGURE") or "").split(",")) if b is not None]
    if len(bounds) == 2:
        spec.min_temp, spec.max_temp = bounds
    step = _float(values.get("TEMPERATURE_STEP_VALUE"))
    if step and step > 0:
        spec.step = step
    return spec
