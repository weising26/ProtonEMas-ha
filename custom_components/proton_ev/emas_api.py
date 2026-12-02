"""Client for the PROTON e.MAS connected-car cloud (ACO Tech platform).

Mirrors the official e.MAS app (recovered from its APK): a Bearer token from
POST /auth/login, which needs an image captcha from GET /auth/img/code, then
read-only vehicle calls under iot/function and basic/user. There is no refresh
call in the app; when the token stops working it logs in again, which here
means Home Assistant asks you to re-authenticate.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from typing import Any
import uuid

import aiohttp

from .const import (
    EMAS_API_BASE,
    EMAS_APP_VERSION_CODE,
    EMAS_APP_VERSION_NAME,
    EMAS_LOGIN_GRANT,
)

_LOGGER = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=30)

# Error codes the app's LoginViewModel handles.
ERR_ACCOUNT_OR_PASSWORD = 100002901
ERR_SHOULD_RESET_PASSWORD = 100002902
ERR_SHOULD_LOGIN_WITH_OTP = 100002909


class EmasError(Exception):
    """Generic e.MAS API error; `code` is the cloud's error code when it sent one."""

    def __init__(self, msg: str, code: int | None = None) -> None:
        super().__init__(msg)
        self.code = code


class EmasAuthError(EmasError):
    """Token missing, expired or rejected; the user must log in again."""


class EmasLoginError(EmasError):
    """The login itself was rejected; `code` is the server's error code."""

    def __init__(self, code: int | None, msg: str) -> None:
        super().__init__(msg, code)


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def decode_captcha_image(img: str) -> bytes:
    """The captcha arrives as Base64, with or without a data: URL prefix."""
    if img.startswith("data:") and "," in img:
        img = img.split(",", 1)[1]
    return base64.b64decode(img)


def upload_id(device_info: dict[str, Any], app_secret: str, ts: int | None = None) -> str:
    """The push service's X-UPLOAD-ID header (ACO push SDK).

    "timestamp=<s>;value=" + base64url (no padding) of AES/ECB/PKCS5 over the compact
    DeviceInfo JSON, keyed with the app secret followed by the same timestamp.
    """
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    ts = int(time.time()) if ts is None else ts
    key = (app_secret + str(ts)).encode("utf-8")
    data = json.dumps(device_info, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    padder = padding.PKCS7(128).padder()
    data = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    value = base64.urlsafe_b64encode(enc.update(data) + enc.finalize()).decode().rstrip("=")
    return f"timestamp={ts};value={value}"


def push_device_info(uniquely_id: str, install_id: str, device_id: str | None = None) -> dict[str, Any]:
    """DeviceInfo as the app's push SDK builds it (Moshi field order, nulls left out).

    There is no FCM token: Home Assistant listens on the MQTT channel instead.
    """
    info: dict[str, Any] = {
        "deviceToken": "",
        "appVersion": EMAS_APP_VERSION_NAME,
        "appVersionCode": int(EMAS_APP_VERSION_CODE),
        "deviceSystem": "Android",
        "deviceBrand": "HomeAssistant",
        "deviceModel": "HomeAssistant",
        "deviceSystemVersion": "14",
        "deviceMac": "",
        "country": "MY",
        "lang": "en",
        "fingerprintId": "",
        "hardwareId": "",
        "uniquelyId": uniquely_id,
        "installId": install_id,
        "channel": "MQTT",
    }
    if device_id:
        info["deviceId"] = device_id
    return info


class EmasApi:
    """Thin async client. `token` is None until login succeeds."""

    def __init__(self, session: aiohttp.ClientSession, device_id: str, token: str | None = None) -> None:
        self._session = session
        self._device_id = device_id
        self.token = token

    def _headers(self, sdk: bool) -> dict[str, str]:
        common = {
            "Authorization": f"Bearer {self.token}" if self.token else "",
            "VERSION-NAME": EMAS_APP_VERSION_NAME,
            "VERSION-CODE": EMAS_APP_VERSION_CODE,
            "X-EQUIPMENT-TYPE": "e_Mas",
            "X-EQUIPMENT-BRAND": "HomeAssistant",
            "X-EQUIPMENT-MODEL": "HomeAssistant",
            "X-EQUIPMENT-OS-VERSION": "14",
            "X-AGENT-VERSION": "34",
            "Content-Type": "application/json",
            "CLIENT-ID": "android",
            "TENANT-ID": "e_Mas",
            "APP-NAME": "Proton_e.Mas",
        }
        if sdk:
            # Car calls go through the ACO SDK client (a.p2 header provider): locale
            # "en-MY", no X-AGENT-TYPE, and a fresh REQUEST-ID on every request.
            return {"ACCEPT-LANGUAGE": "en-MY", **common, "REQUEST-ID": uuid.uuid4().hex}
        # Login calls go through the app's own HeaderInterceptor.
        return {"X-AGENT-TYPE": "android", "ACCEPT-LANGUAGE": "en", **common}

    async def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        sdk: bool = False, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = EMAS_API_BASE + path.lstrip("/")
        try:
            async with self._session.request(
                method, url, json=body if method != "GET" else None, params=params,
                headers={**self._headers(sdk), **(headers or {})}, timeout=TIMEOUT,
            ) as resp:
                if resp.status == 401:
                    raise EmasAuthError("token rejected (HTTP 401)")
                resp.raise_for_status()
                payload = await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise EmasError(f"{path}: {err}") from err
        if not isinstance(payload, dict):
            raise EmasError(f"{path}: unexpected response")
        if payload.get("code") == 401:
            raise EmasAuthError(payload.get("msg") or "token rejected")
        return payload

    async def _data(
        self, method: str, path: str, body: dict[str, Any] | None = None, *,
        sdk: bool = False, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
    ) -> Any:
        payload = await self._request(method, path, body, sdk=sdk, params=params, headers=headers)
        if payload.get("code") != 200:
            raise EmasError(
                f"{path}: {payload.get('msg') or 'error'} (code {payload.get('code')})", payload.get("code")
            )
        return payload.get("data")

    # --- login ---------------------------------------------------------------

    async def captcha(self) -> tuple[str, bytes]:
        """Return (uuid, image bytes) for a fresh login captcha."""
        data = await self._data("GET", "/auth/img/code") or {}
        if not data.get("uuid") or not data.get("img"):
            raise EmasError("captcha response missing uuid/img")
        return data["uuid"], decode_captcha_image(data["img"])

    async def login(self, phone: str, password: str, captcha_uuid: str, captcha_code: str) -> dict[str, Any]:
        """Log in; returns the LoginResponse (accessToken, expireIn, ...)."""
        payload = await self._request(
            "POST",
            "/auth/login",
            {
                "phoneNumber": phone,
                "password": md5_hex(password),
                "deviceId": self._device_id,
                "uuid": captcha_uuid,
                "code": captcha_code,
                "grantType": EMAS_LOGIN_GRANT,
            },
        )
        if payload.get("code") != 200:
            raise EmasLoginError(payload.get("code"), payload.get("msg") or "login rejected")
        data = payload.get("data") or {}
        if not data.get("accessToken"):
            raise EmasError("login response had no accessToken")
        self.token = data["accessToken"]
        return data

    # --- read-only vehicle data ------------------------------------------------

    async def vehicles(self) -> list[dict[str, Any]]:
        return await self._data("GET", "basic/user/vehicle/list", sdk=True) or []

    async def vehicle_status(self, vin: str) -> dict[str, Any]:
        return await self._data("POST", "iot/function/getVehicleStatus", {"vin": vin}, sdk=True) or {}

    async def capabilities(self, vin: str) -> list[dict[str, Any]]:
        """What the car supports (A/C range, default run time, remote control lock-out)."""
        data = await self._data("GET", f"basic/ability/vehicle/{vin}", sdk=True)
        if isinstance(data, list):
            return data
        return (data or {}).get("capabilities") or [] if isinstance(data, dict) or data is None else []

    async def check_pin(self, vin: str, pin_md5: str) -> None:
        """App: checkPinCode -> {vin, pinCode: md5(pin)} before a remote command."""
        await self._data("POST", "basic/vehicle/checkPinCode", {"vin": vin, "pinCode": pin_md5}, sdk=True)

    async def vehicle_control(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one remote command; the cloud answers at once with a requestId."""
        return await self._data("POST", "iot/function/vehicleControl", request, sdk=True) or {}

    async def notifications(self, label_id: str, page_size: int = 10) -> list[dict[str, Any]]:
        """The app's notification centre (NotificationApi.queryNotificationList), newest first.

        Entries: {id, messageContent, templateLabelId, createTime, createTimeInt}.
        """
        data = await self._data(
            "GET", "/information/mobileLog/queryPageList",
            params={"currentPage": 1, "pageSize": page_size, "labelIdList": label_id},
        )
        if isinstance(data, dict):  # a page object instead of a bare list
            data = data.get("records") or data.get("list") or []
        return [n for n in data or [] if isinstance(n, dict)]


    # --- push channel (where the car's command results arrive) ------------------

    async def push_device_id(self, device_info: dict[str, Any], app_secret: str) -> str:
        """Register a push device with the ACO push service; returns its deviceId."""
        data = await self._data(
            "GET", "/information/mobileSync/generateDeviceId", sdk=True,
            headers={"X-UPLOAD-ID": upload_id(device_info, app_secret)},
        )
        device_id = data.get("deviceId") if isinstance(data, dict) else data
        if not device_id:
            raise EmasError("generateDeviceId returned no deviceId")
        return str(device_id)

    async def update_push_device(self, device_info: dict[str, Any], app_secret: str) -> Any:
        """Upload the full DeviceInfo, deviceId included (the app's updateToken step)."""
        return await self._data(
            "GET", "/information/mobileSync/updateDeviceInfo", sdk=True,
            headers={"X-UPLOAD-ID": upload_id(device_info, app_secret)},
        )

    async def bind_push_device(self, device_id: str, uniquely_id: str) -> None:
        """Tie the push device to the logged-in user, so the user's car messages go to it."""
        await self._data(
            "POST", "/information/mobileSync/integrated/replenish",
            {"deviceId": device_id, "uniquelyId": uniquely_id}, sdk=True,
        )

    async def push_heartbeat(self) -> int | None:
        """Keep-alive the app uses for the MQTT channel, in seconds."""
        data = await self._data("GET", "/information/mqttConfig/getHeartbeatTime", sdk=True)
        try:
            value = int(data)
        except (TypeError, ValueError):
            return None
        return value if 10 <= value <= 3600 else None


def normalize_phone(value: str) -> str:
    """The app sends country code (no +) followed by the number without its trunk 0.

    Accepts the ways people usually type a Malaysian number: 012..., 6012..., +60 12..., 60012...
    """
    digits = "".join(c for c in value if c.isdigit())
    if digits.startswith("600"):
        return "60" + digits[3:]
    if digits.startswith("0"):
        return "60" + digits[1:]
    return digits
