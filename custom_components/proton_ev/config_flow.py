"""Config flow: pick e.BOX (charger) or e.MAS (car), then log in."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from http import HTTPStatus
import logging
import secrets
import time
from typing import Any

from aiohttp import web
import voluptuous as vol

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import KEY_HASS
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import (
    ACCOUNT_EBOX,
    ACCOUNT_EMAS,
    CONF_ACCESS_TOKEN,
    CONF_ACCOUNT_TYPE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD_ENC,
    CONF_PHONE,
    CONF_PIN_MD5,
    CONF_PUSH_APP_SECRET,
    CONF_PUSH_MQTT_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN_EXPIRES_AT,
    DEFAULT_EBOX_SCAN_INTERVAL,
    DEFAULT_EMAS_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .ebox_api import EboxApi, EboxAuthError, EboxError, encrypt_password
from .emas_api import (
    ERR_ACCOUNT_OR_PASSWORD,
    ERR_SHOULD_LOGIN_WITH_OTP,
    ERR_SHOULD_RESET_PASSWORD,
    EmasApi,
    EmasError,
    EmasAuthError,
    EmasLoginError,
    md5_hex,
    normalize_phone,
)

_LOGGER = logging.getLogger(__name__)
CONF_CAPTCHA = "captcha"
_CAPTCHA_STORE = f"{DOMAIN}_captcha"


class CaptchaView(HomeAssistantView):
    """Serves the e.MAS login captcha to the setup dialog (signed URL only)."""

    url = "/api/proton_ev/captcha/{flow_id}"
    name = "api:proton_ev:captcha"
    requires_auth = True

    async def get(self, request: web.Request, flow_id: str) -> web.Response:
        image = request.app[KEY_HASS].data.get(_CAPTCHA_STORE, {}).get(flow_id)
        if image is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        if image.startswith(b"\xff\xd8"):
            content_type = "image/jpeg"
        elif image.startswith(b"GIF8"):
            content_type = "image/gif"
        else:
            content_type = "image/png"
        return web.Response(body=image, content_type=content_type, headers={"Cache-Control": "no-store"})


@callback
def _ensure_captcha_view(hass: HomeAssistant) -> dict[str, bytes]:
    if _CAPTCHA_STORE not in hass.data:
        hass.data[_CAPTCHA_STORE] = {}
        hass.http.register_view(CaptchaView)
    return hass.data[_CAPTCHA_STORE]


class ProtonEvConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle setup of a Proton EV account."""

    VERSION = 1

    def __init__(self) -> None:
        self._phone: str | None = None
        self._password: str | None = None
        self._device_id: str = secrets.token_hex(16)
        self._captcha_uuid: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ProtonEvOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=[ACCOUNT_EBOX, ACCOUNT_EMAS])

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        if entry_data[CONF_ACCOUNT_TYPE] == ACCOUNT_EBOX:
            return await self.async_step_ebox()
        self._device_id = entry_data.get(CONF_DEVICE_ID) or self._device_id
        return await self.async_step_emas()

    # --- e.BOX charger ---------------------------------------------------------

    async def async_step_ebox(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        default_email = ""
        if self.source == SOURCE_REAUTH:
            default_email = self._get_reauth_entry().data.get(CONF_EMAIL, "")
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password_enc = encrypt_password(user_input[CONF_PASSWORD])
            api = EboxApi(async_get_clientsession(self.hass), email, password_enc)
            try:
                await api.login()
            except EboxAuthError:
                errors["base"] = "invalid_auth"
            except EboxError as err:
                _LOGGER.warning("e.BOX login failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(f"{ACCOUNT_EBOX}_{email.lower()}")
                if self.source == SOURCE_REAUTH:
                    self._abort_if_unique_id_mismatch(reason="wrong_account")
                    return self.async_update_reload_and_abort(
                        self._get_reauth_entry(), data_updates={CONF_PASSWORD_ENC: password_enc}
                    )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"e.BOX charger ({email})",
                    data={CONF_ACCOUNT_TYPE: ACCOUNT_EBOX, CONF_EMAIL: email, CONF_PASSWORD_ENC: password_enc},
                )
            default_email = email
        return self.async_show_form(
            step_id="ebox",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=default_email): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    # --- e.MAS car ---------------------------------------------------------------

    async def async_step_emas(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        default_phone = self._phone or ""
        if self.source == SOURCE_REAUTH and not default_phone:
            default_phone = self._get_reauth_entry().data.get(CONF_PHONE, "")
        if user_input is not None:
            self._phone = normalize_phone(user_input[CONF_PHONE])
            self._password = user_input[CONF_PASSWORD]
            return await self.async_step_emas_captcha()
        return self.async_show_form(
            step_id="emas",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PHONE, default=default_phone): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def async_step_emas_captcha(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"server_message": ""}
        api = EmasApi(async_get_clientsession(self.hass), self._device_id)

        if user_input is not None and self._captcha_uuid:
            try:
                login = await api.login(
                    self._phone or "", self._password or "", self._captcha_uuid, user_input[CONF_CAPTCHA].strip()
                )
            except EmasLoginError as err:
                if err.code == ERR_ACCOUNT_OR_PASSWORD:
                    return self.async_show_form(
                        step_id="emas", data_schema=self._emas_schema(), errors={"base": "invalid_auth"}
                    )
                if err.code == ERR_SHOULD_LOGIN_WITH_OTP:
                    return self.async_abort(reason="otp_required")
                if err.code == ERR_SHOULD_RESET_PASSWORD:
                    return self.async_abort(reason="reset_password")
                errors["base"] = "login_rejected"  # most often a mistyped captcha
                placeholders["server_message"] = str(err)
            except EmasError as err:
                _LOGGER.warning("e.MAS login failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return await self._finish_emas(login)

        # Every attempt needs a fresh captcha (they are single-use).
        try:
            self._captcha_uuid, image = await api.captcha()
        except EmasError as err:
            _LOGGER.warning("Could not fetch e.MAS captcha: %s", err)
            return self.async_abort(reason="cannot_connect")
        _ensure_captcha_view(self.hass)[self.flow_id] = image
        path = f"/api/proton_ev/captcha/{self.flow_id}?t={int(time.time())}"
        placeholders["captcha_url"] = async_sign_path(self.hass, path, timedelta(minutes=10))
        return self.async_show_form(
            step_id="emas_captcha",
            data_schema=vol.Schema({vol.Required(CONF_CAPTCHA): str}),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _emas_schema(self) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_PHONE, default=self._phone or ""): str,
                vol.Required(CONF_PASSWORD): str,
            }
        )

    async def _finish_emas(self, login: dict[str, Any]) -> ConfigFlowResult:
        self.hass.data.get(_CAPTCHA_STORE, {}).pop(self.flow_id, None)
        expire_in = login.get("expireIn")
        data = {
            CONF_ACCOUNT_TYPE: ACCOUNT_EMAS,
            CONF_PHONE: self._phone,
            CONF_DEVICE_ID: self._device_id,
            CONF_ACCESS_TOKEN: login["accessToken"],
            CONF_TOKEN_EXPIRES_AT: (time.time() + expire_in) if isinstance(expire_in, (int, float)) else None,
        }
        self._password = None  # never stored
        await self.async_set_unique_id(f"{ACCOUNT_EMAS}_{self._phone}")
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            # data_updates keeps the push device registered earlier.
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=f"e.MAS car ({self._phone})", data=data)

    def async_remove(self) -> None:
        self.hass.data.get(_CAPTCHA_STORE, {}).pop(self.flow_id, None)


CONF_PIN = "pin"
CONF_CLEAR_PIN = "clear_pin"


class ProtonEvOptionsFlow(OptionsFlow):
    """Polling interval, and for the car the remote-control PIN."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        is_car = entry.data[CONF_ACCOUNT_TYPE] == ACCOUNT_EMAS
        errors: dict[str, str] = {}
        if user_input is not None:
            options: dict[str, Any] = {CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL]}
            pin = (user_input.get(CONF_PIN) or "").strip()
            if is_car and not user_input.get(CONF_CLEAR_PIN):
                if pin:
                    if not pin.isdigit():
                        errors[CONF_PIN] = "invalid_pin_format"
                    else:
                        error = await self._verify_pin(md5_hex(pin))
                        if error:
                            errors["base" if error == "cannot_connect" else CONF_PIN] = error
                        else:
                            options[CONF_PIN_MD5] = md5_hex(pin)
                elif entry.options.get(CONF_PIN_MD5):
                    options[CONF_PIN_MD5] = entry.options[CONF_PIN_MD5]
            if is_car:
                # Push-channel values: an empty field keeps what is saved.
                for key in (CONF_PUSH_APP_SECRET, CONF_PUSH_MQTT_PASSWORD):
                    value = (user_input.get(key) or "").strip() or entry.options.get(key)
                    if value:
                        options[key] = value
            if not errors:
                return self.async_create_entry(data=options)

        default = DEFAULT_EMAS_SCAN_INTERVAL if is_car else DEFAULT_EBOX_SCAN_INTERVAL
        schema: dict[Any, Any] = {
            vol.Required(CONF_SCAN_INTERVAL, default=entry.options.get(CONF_SCAN_INTERVAL, default)): vol.All(
                vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=3600)
            )
        }
        if is_car:
            schema[vol.Optional(CONF_PIN)] = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
            schema[vol.Optional(CONF_CLEAR_PIN, default=False)] = bool
            secret = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
            schema[vol.Optional(CONF_PUSH_APP_SECRET)] = secret
            schema[vol.Optional(CONF_PUSH_MQTT_PASSWORD)] = secret
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "pin_state": "set" if entry.options.get(CONF_PIN_MD5) else "not set",
                "push_state": "set" if entry.options.get(CONF_PUSH_APP_SECRET) and entry.options.get(CONF_PUSH_MQTT_PASSWORD) else "not set",
            },
        )

    async def _verify_pin(self, pin_md5: str) -> str | None:
        """Check the PIN once with the cloud, so a typo can't fail every later command."""
        coordinator = getattr(self.config_entry, "runtime_data", None)
        if coordinator is None or not coordinator.data:
            return None  # not loaded: it is checked again before each command
        vin = next(iter(coordinator.data))
        try:
            await coordinator.api.check_pin(vin, pin_md5)
        except EmasAuthError:
            return "cannot_connect"
        except EmasError as err:
            _LOGGER.info("e.MAS PIN check failed: %s", err)
            return "invalid_pin"
        return None
