"""The e.MAS app's own result channel: MQTT 5 on the ACO push broker.

After a remote command the car's answer (done, failed and why) and live status
updates are pushed to `mobile/<deviceId>/message` and `mobile/<deviceId>/notify`,
where deviceId is the push device registered with generateDeviceId and bound to the
user with replenish. Payloads are the push SDK's TempMessage JSON:
{messageId, messageCategory, messageSubcategory, content, notification, inAppMsg}.

paho-mqtt runs its own network thread; messages are handed back to the event loop
through `on_message(topic, message)`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
import socket
import ssl
from typing import Any

from .const import (
    EMAS_MQTT_HOST,
    EMAS_MQTT_PORT,
    EMAS_MQTT_SESSION_EXPIRY,
    EMAS_MQTT_TOPICS,
    EMAS_MQTT_USERNAME,
)

_LOGGER = logging.getLogger(__name__)


def parse_message(raw: bytes) -> dict[str, Any] | None:
    """TempMessage JSON; `content` may itself be a JSON string."""
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    for key in ("content", "notification", "inAppMsg"):
        value = msg.get(key)
        if isinstance(value, str) and value[:1] in ("{", "["):
            try:
                msg[key] = json.loads(value)
            except ValueError:
                pass
    return msg


def _broker_verifies(context: ssl.SSLContext) -> bool:
    """True if the broker's certificate passes normal checks.

    The app accepts any certificate. Home Assistant checks it first and only falls
    back to the app's behaviour (with a warning) if the check fails.
    """
    try:
        with socket.create_connection((EMAS_MQTT_HOST, EMAS_MQTT_PORT), timeout=15) as sock:
            with context.wrap_socket(sock, server_hostname=EMAS_MQTT_HOST):
                return True
    except ssl.SSLCertVerificationError as err:
        _LOGGER.warning(
            "e.MAS push broker certificate does not verify (%s); connecting without the check, as the app does",
            err.verify_message,
        )
        return False
    except OSError:
        return True  # not a certificate problem; let paho connect and retry


class EmasPush:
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
        self.connected = False

    def start(self, device_id: str, password: str, keepalive: int) -> None:
        """Blocking: call from an executor."""
        import paho.mqtt.client as mqtt
        from paho.mqtt.packettypes import PacketTypes
        from paho.mqtt.properties import Properties

        self._topics = [t.format(device_id=device_id) for t in EMAS_MQTT_TOPICS]
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id=device_id, protocol=mqtt.MQTTv5,
        )
        client.username_pw_set(EMAS_MQTT_USERNAME, password)
        if _broker_verifies(self._ssl_context):
            client.tls_set_context(self._ssl_context)
        else:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            client.tls_set_context(context)
            client.tls_insecure_set(True)
        client.reconnect_delay_set(min_delay=5, max_delay=300)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        # Like the app (HiveMQ client): no clean start, session kept for 48 hours.
        properties = Properties(PacketTypes.CONNECT)
        properties.SessionExpiryInterval = EMAS_MQTT_SESSION_EXPIRY
        client.connect_async(
            EMAS_MQTT_HOST, EMAS_MQTT_PORT, keepalive=keepalive, clean_start=False, properties=properties
        )
        client.loop_start()
        self._client = client

    def stop(self) -> None:
        """Blocking: call from an executor."""
        if self._client is not None:
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None
        self.connected = False

    def _handle_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            _LOGGER.warning("e.MAS push broker refused the connection: %s", reason_code)
            return
        self.connected = True
        _LOGGER.info("e.MAS push channel connected, listening on %s", self._topics)
        for topic in self._topics:
            client.subscribe(topic, qos=1)

    def _handle_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        if self.connected:
            _LOGGER.info("e.MAS push channel disconnected (%s); paho reconnects", reason_code)
        self.connected = False

    def _handle_message(self, client, userdata, msg) -> None:
        parsed = parse_message(msg.payload)
        if parsed is None:
            _LOGGER.info("e.MAS push: unparsable message on %s: %r", msg.topic, msg.payload[:500])
            return
        self._loop.call_soon_threadsafe(self._on_message, msg.topic, parsed)
