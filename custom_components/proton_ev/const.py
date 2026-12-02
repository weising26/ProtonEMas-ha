"""Constants for the Proton EV integration (e.MAS car + e.BOX charger)."""

from __future__ import annotations

DOMAIN = "proton_ev"

CONF_ACCOUNT_TYPE = "account_type"
ACCOUNT_EBOX = "ebox"
ACCOUNT_EMAS = "emas"

# e.BOX config entry data
CONF_EMAIL = "email"
CONF_PASSWORD_ENC = "password_enc"  # AES form the app sends; never the plain password

# e.MAS config entry data
CONF_PHONE = "phone"
CONF_DEVICE_ID = "device_id"
CONF_ACCESS_TOKEN = "access_token"
CONF_TOKEN_EXPIRES_AT = "token_expires_at"

CONF_SCAN_INTERVAL = "scan_interval"
CONF_PIN_MD5 = "pin_md5"  # e.MAS remote-control PIN, kept only as the MD5 the cloud expects
DEFAULT_EBOX_SCAN_INTERVAL = 60  # seconds; MQTT pushes live changes in between
DEFAULT_EMAS_SCAN_INTERVAL = 300  # seconds
MIN_SCAN_INTERVAL = 30

# --- e.BOX (Joyson Quin "Joycharge" platform, from the e.BOX uni-app bundle) ---
EBOX_API_BASE = "https://mbeu.joysonquin.com:11443/btxny/"
EBOX_MQTT_HOST = "mbeu.joysonquin.com"
EBOX_MQTT_PORT = 18883
EBOX_MQTT_PATH = "/mqtt"
EBOX_LOCALE = "en_US"
# AES-128-CBC parameters the app uses to wrap the login password.
EBOX_AES_KEY = b"ajsheydqetplbvmz"
EBOX_AES_IV = b"nsyekscyrpoqmnvx"
EBOX_TOPIC_CONNECTOR_STATE = "{device_number}/s2c/command/connectorState"

# Charger status codes -> state, exactly as the app's getStatusString groups them.
EBOX_STATUS_MAP: dict[int, str] = {
    0: "unavailable",
    10: "unavailable",
    1: "available",
    11: "available",
    2: "preparing",
    6: "preparing",
    3: "charging",
    4: "charging",
    5: "charging",
    7: "faulted",
    12: "faulted",
    8: "reserved",
    14: "reserved",
    13: "occupied",
}
EBOX_STATUS_OPTIONS = [
    "unavailable",
    "available",
    "preparing",
    "charging",
    "faulted",
    "reserved",
    "occupied",
    "unknown",
]
EBOX_CHARGING_CODES = {3, 4, 5}

# --- e.MAS (ACO Tech connected-car platform, from the e.MAS APK) ---
EMAS_API_BASE = "https://emas-app.acotech.my:8443/"
EMAS_LOGIN_GRANT = "appPhoneNumberPassword"
EMAS_APP_VERSION_NAME = "2.2.6"
EMAS_APP_VERSION_CODE = "229"
# Notification centre label for "Vehicle" messages (app: NotificationType.Vehicle);
# remote-control results are reported to the phone and appear here.
EMAS_NOTIFY_VEHICLE_LABEL = "1828712894096556033"
CAPTCHA_FILENAME = "proton_ev_captcha.png"
