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
CONF_PUSH_DEVICE_ID = "push_device_id"  # ACO push-service device id for the car-result channel
CONF_PUSH_UNIQUELY_ID = "push_uniquely_id"
CONF_PUSH_INSTALL_ID = "push_install_id"
CONF_PUSH_APP_SECRET = "push_app_secret"  # options; entered by the user, never in the repo
CONF_PUSH_MQTT_PASSWORD = "push_mqtt_password"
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
# Command results the app listens for (stores/useMqttStore.ts): <deviceNumber>/s2c/command/<kind>
EBOX_RESULT_KINDS = (
    "remoteStart", "remoteStop", "startTransaction", "stopTransaction",
    "setPlugAndChargeResult", "setLoadBalanceResult",
)
EBOX_TOPIC_PREFIX = "{device_number}/s2c/command/"
# Chargers that set their current through device/v2/setLoadBalance (app: isBYDTypeCharger).
EBOX_BYD_MODELS = {"AC007EHP30", "AC011EHP30", "AC022EHP30"}
EBOX_MIN_CURRENT = 6  # amps; the app's current picker minimum
# Seconds between charging-current changes; the cloud refuses one sent while the last is
# still being handled (the app blocks for 10 s waiting for the charger's answer).
EBOX_CURRENT_INTERVAL = 15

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

# The app's push channel (ACO push SDK). Its app secret and broker password are the same
# in every copy of the e.MAS app; they are not kept in this repository. You enter them
# in the integration's Configure screen (CONF_PUSH_APP_SECRET / CONF_PUSH_MQTT_PASSWORD).
EMAS_MQTT_HOST = "prodinfomq-atlas.acotech.my"
EMAS_MQTT_PORT = 55883
EMAS_MQTT_USERNAME = "Proton_e.Mas"
EMAS_MQTT_TOPICS = ("mobile/{device_id}/message", "mobile/{device_id}/notify")
EMAS_MQTT_DEFAULT_KEEPALIVE = 60  # seconds; the cloud's getHeartbeatTime overrides it
EMAS_MQTT_SESSION_EXPIRY = 48 * 3600  # seconds; the app keeps its MQTT session this long
EMAS_ERR_DUPLICATE_DEVICE = 170300403  # replenish: device already bound
EVENT_EMAS_MESSAGE = "proton_ev_message"
CAPTCHA_FILENAME = "proton_ev_captcha.png"
