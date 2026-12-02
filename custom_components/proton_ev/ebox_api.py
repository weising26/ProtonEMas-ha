"""Client for the e.BOX home charger cloud (Joyson Quin platform).

Everything here mirrors what the official e.BOX app does (recovered from its
uni-app JavaScript bundle): JSON POSTs to EBOX_API_BASE, a token in the "mb"
header, and live connector updates over MQTT-over-WebSocket.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import json
import logging
import secrets
import ssl
from typing import Any

import aiohttp
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    EBOX_AES_IV,
    EBOX_AES_KEY,
    EBOX_API_BASE,
    EBOX_LOCALE,
    EBOX_MQTT_HOST,
    EBOX_MQTT_PATH,
    EBOX_MQTT_PORT,
    EBOX_TOPIC_CONNECTOR_STATE,
)

_LOGGER = logging.getLogger(__name__)
TIMEOUT = aiohttp.ClientTimeout(total=20)


class EboxError(Exception):
    """Generic e.BOX API error."""


class EboxAuthError(EboxError):
    """Login rejected (bad email/password)."""


def encrypt_password(password: str) -> str:
    """Wrap the password the way the app does: AES-128-CBC, PKCS7, Base64."""
    padder = padding.PKCS7(128).padder()
    data = padder.update(password.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(EBOX_AES_KEY), modes.CBC(EBOX_AES_IV)).encryptor()
    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode()


class EboxApi:
    """REST client. Keeps its own token and logs in again when it expires."""

    def __init__(self, session: aiohttp.ClientSession, email: str, password_enc: str) -> None:
        self._session = session
        self._email = email
        self._password_enc = password_enc
        self._token: str | None = None

    async def _post(self, path: str, body: dict[str, Any] | None, *, auth: bool = True) -> dict[str, Any]:
        headers = {"content-type": "application/json", "language": EBOX_LOCALE}
        if auth and self._token:
            headers["mb"] = self._token
        try:
            async with self._session.post(
                EBOX_API_BASE + path, json=body or {}, headers=headers, timeout=TIMEOUT
            ) as resp:
                resp.raise_for_status()
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise EboxError(f"{path}: {err}") from err

    async def login(self) -> None:
        payload = await self._post(
            "account/v1/login", {"name": self._email, "password": self._password_enc}, auth=False
        )
        if payload.get("status") != 0:
            raise EboxAuthError(payload.get("msg") or f"login failed (code {payload.get('code')})")
        token = (payload.get("data") or {}).get("token")
        if not token:
            raise EboxError("login response had no token")
        self._token = token

    async def call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        """POST and return `data`, logging in again once if the token was rejected."""
        if self._token is None:
            await self.login()
        payload = await self._post(path, body)
        if payload.get("status") != 0 and str(payload.get("code")) == "401":
            _LOGGER.debug("e.BOX token expired, logging in again")
            await self.login()
            payload = await self._post(path, body)
        if payload.get("status") != 0:
            raise EboxError(f"{path}: {payload.get('msg') or payload.get('code')}")
        return payload.get("data")

    async def devices(self) -> list[dict[str, Any]]:
        return await self.call("device/v1/queryDeviceList") or []

    async def owner_devices(self) -> list[dict[str, Any]]:
        """Owner view of the chargers; carries lifetime energy (deviceTotalElectricity)."""
        return await self.call("device/v1/queryOwnerDeviceList") or []

    async def charging_info(self, device_id: int) -> dict[str, Any]:
        return await self.call("device/v1/queryDeviceChargingInfo", {"id": device_id}) or {}

    async def last_charge(self, device_id: int) -> dict[str, Any]:
        return await self.call("order/v1/queryLastCharge", {"deviceId": device_id}) or {}

    async def mqtt_credentials(self) -> tuple[str, str]:
        data = await self.call("account/v1/mqttAccountInfo") or {}
        return data["username"], data["password"]


class EboxPush:
    """Listens to the cloud MQTT broker the app uses for live connector updates.

    paho-mqtt runs its own network thread; messages are handed back to the
    event loop through `on_message`, which receives (device_number, payload).
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        ssl_context: ssl.SSLContext,
        on_message: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self._loop = loop
        self._ssl_context = ssl_context
        self._on_message = on_message
        self._client: Any = None
        self._topics: list[str] = []

    def start(self, username: str, password: str, device_numbers: list[str]) -> None:
        """Blocking: call from an executor."""
        import paho.mqtt.client as mqtt  # imported lazily: only needed for e.BOX

        self._topics = [EBOX_TOPIC_CONNECTOR_STATE.format(device_number=n) for n in device_numbers]
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"joycharge_mqtt_clientId_{secrets.token_hex(6)}",
            transport="websockets",
            clean_session=True,
        )
        client.username_pw_set(username, password)
        client.ws_set_options(path=EBOX_MQTT_PATH)
        client.tls_set_context(self._ssl_context)
        client.reconnect_delay_set(min_delay=5, max_delay=300)
        client.on_connect = self._handle_connect
        client.on_message = self._handle_message
        client.connect_async(EBOX_MQTT_HOST, EBOX_MQTT_PORT, keepalive=60)
        client.loop_start()
        self._client = client

    def stop(self) -> None:
        """Blocking: call from an executor."""
        if self._client is not None:
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None

    def _handle_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            _LOGGER.warning("e.BOX MQTT connection refused: %s", reason_code)
            return
        _LOGGER.debug("e.BOX MQTT connected, subscribing to %s", self._topics)
        for topic in self._topics:
            client.subscribe(topic, qos=0)

    def _handle_message(self, client, userdata, msg) -> None:
        device_number = msg.topic.split("/", 1)[0]
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            _LOGGER.debug("Ignoring unparsable e.BOX MQTT message on %s", msg.topic)
            return
        self._loop.call_soon_threadsafe(self._on_message, device_number, payload)
