"""How the e.MAS app reads its VehicleStatus fields.

Each rule below copies a helper on the app's own VehicleStatus model
(com.malaysia.acosdk.rvc.api.VehicleStatus), so Home Assistant shows what the
app shows. Values arrive as ints or numeric strings; None means "car didn't say".
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

DOORS = ("LeftFront", "RightFront", "LeftRear", "RightRear")
WINDOWS = DOORS


def _int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _is_normal(value: Any, *normal: int) -> bool | None:
    """App: isNormalStatus(value, normal...). None when the car didn't report it."""
    v = _int(value)
    return None if v is None else v in normal


def _all_normal(values: list[bool | None]) -> bool | None:
    known = [v for v in values if v is not None]
    return all(known) if known else None


# --- locks ----------------------------------------------------------------------------


def is_locked(s: dict[str, Any]) -> bool | None:
    """App: isCentralLocked() -> centralLockingStatus not 0/1 (2 = locked);
    falls back to isLocked() -> every door lock status is 2 or 3."""
    central = _int(s.get("centralLockingStatus"))
    if central is not None:
        return central not in (0, 1)
    return _all_normal([_is_normal(s.get(f"doorLockStatus{d}"), 2, 3) for d in DOORS])


# --- openings: True = open ----------------------------------------------------------------


def _open(value: Any, closed: int) -> bool | None:
    ok = _is_normal(value, closed)
    return None if ok is None else not ok


def hood_open(s: dict[str, Any]) -> bool | None:
    return _open(s.get("engineHoodOpenStatus"), 2)  # app: isEngineHoodClose -> == 2


def charge_lid_open(s: dict[str, Any]) -> bool | None:
    return _open(s.get("dcOrAcDcChargeLidStatus"), 2)  # app: isChargingCapClose -> == 2


def charge_lid_details(s: dict[str, Any]) -> dict[str, Any]:
    """Raw lid values (2 = closed). On an e.MAS 7 both stayed 2 while the lid was open
    and while charging, so they are shown to spot whether either ever changes."""
    return {"lid_status": s.get("dcOrAcDcChargeLidStatus"), "ac_lid_status": s.get("acChargeLidStatus")}


def door_details(s: dict[str, Any]) -> dict[str, Any]:
    return {f"door_{d.lower()}": s.get(f"doorOpenStatus{d}") for d in DOORS} | {
        f"lock_{d.lower()}": s.get(f"doorLockStatus{d}") for d in DOORS
    }


def window_details(s: dict[str, Any]) -> dict[str, Any]:
    return {f"window_{w.lower()}": s.get(f"winStatus{w}") for w in WINDOWS} | {
        f"window_position_{w.lower()}": s.get(f"winPos{w}") for w in WINDOWS
    }


def any_door_open(s: dict[str, Any]) -> bool | None:
    """App: isNormalDoorStatus(x) -> x == 2 means closed."""
    closed = _all_normal([_is_normal(s.get(f"doorOpenStatus{d}"), 2) for d in DOORS])
    return None if closed is None else not closed


def any_window_open(s: dict[str, Any]) -> bool | None:
    """App: isNormalWindowStatus(x) -> x == 0 means closed."""
    closed = _all_normal([_is_normal(s.get(f"winStatus{w}"), 0) for w in WINDOWS])
    return None if closed is None else not closed


def trunk_open(s: dict[str, Any]) -> bool | None:
    return _open(s.get("trunkOpenStatus"), 2)  # app: isTrunkClose -> == 2


def sunroof_open(s: dict[str, Any]) -> bool | None:
    return _open(s.get("sunroofOpenStatus"), 0)  # app: isSunroofClose -> == 0


def tyre_warning(s: dict[str, Any]) -> bool | None:
    """App: isTyreNormal -> every tyrePreWarning* == 0."""
    normal = _all_normal([_is_normal(s.get(f"tyrePreWarning{d}"), 0) for d in DOORS])
    return None if normal is None else not normal


def tyre_details(s: dict[str, Any]) -> dict[str, Any]:
    return {f"pressure_warning_{d.lower()}": s.get(f"tyrePreWarning{d}") for d in DOORS} | {
        f"temperature_warning_{d.lower()}": s.get(f"tyreTempWarning{d}") for d in DOORS
    }


def plugged_in(s: dict[str, Any]) -> bool | None:
    """App: getAcChargingGunConnected (statusOfChargerConnection in 1/2/3) or
    getDcChargingGunConnected (dcDcConnectStatus in 1/2/3); raw isPluggedIn as a last resort."""
    ac = _is_normal(s.get("statusOfChargerConnection"), 1, 2, 3)
    dc = _is_normal(s.get("dcDcConnectStatus"), 1, 2, 3)
    if ac or dc:
        return True
    if ac is not None or dc is not None:
        return False
    raw = s.get("isPluggedIn")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    v = _int(raw)
    return None if v is None else v != 0


# --- climate / charging -------------------------------------------------------------------


def climate_on(s: dict[str, Any]) -> bool | None:
    """App: isAirConditioningOn -> preClimateActive parsed strictly as "true"/"false"."""
    value = s.get("preClimateActive")
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return None


# App enum com.malaysia.acosdk.rvc.api.ChargeStatus: cloud value -> name (from its <clinit>).
CHARGE_STATES: dict[int, str] = {
    0: "unknown",  # DEFAULT
    1: "not_charging",
    2: "ac_charging",
    3: "ac_charging_stopped",
    4: "ac_charging_completed",
    5: "ac_heating",
    6: "ac_scheduled",  # AC_APPOINTMENT_IN_PROGRESS
    15: "dc_charging",
    18: "dc_error",
    24: "dc_fast_charging",
    25: "ac_charging_user_stopped",
    26: "dc_charging_stopped",
    27: "ac_error",
    28: "dc_boost_charging",
    30: "wireless_charging",
}
CHARGE_STATE_OTHER = "other"  # app: OTHER (-1), also used for values it doesn't know
CHARGE_STATE_OPTIONS: list[str] = [*dict.fromkeys(CHARGE_STATES.values()), CHARGE_STATE_OTHER]

# App: VehicleStatus.isCharging()
CHARGING_STATES = frozenset(
    {"ac_charging", "ac_heating", "dc_charging", "dc_fast_charging", "dc_boost_charging", "wireless_charging"}
)


def charge_state(value: Any) -> str | None:
    v = _int(value)
    if v is None:
        return None
    return CHARGE_STATES.get(v, CHARGE_STATE_OTHER)


def is_charging(s: dict[str, Any]) -> bool | None:
    state = charge_state(s.get("chargerState"))
    if state is None or state == "unknown":
        return None
    return state in CHARGING_STATES


def notice_time(item: dict[str, Any]) -> datetime | None:
    """A notification's createTimeInt: epoch milliseconds in practice; seconds also accepted."""
    if item.get("createTimeInt") in (None, "") or isinstance(item.get("createTimeInt"), bool):
        return None
    try:
        value = float(item["createTimeInt"])
        if value > 1e11:
            value /= 1000
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def result_text(content: dict[str, Any]) -> str | None:
    """The human part of a car message: the app shows title/body or message."""
    if not content:
        return None
    parts = [str(content[k]) for k in ("title", "body", "message", "serviceResult") if content.get(k) not in (None, "")]
    return " | ".join(dict.fromkeys(parts))[:255] or None


def seat_vent_level(s: dict[str, Any], seat: str) -> int | None:
    """App: VehicleStatus.drvVentDetail / passVentDetail, 0 = off, 1-3 = fan level."""
    value = s.get("drvVentDetail" if seat == "driver" else "passVentDetail")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
