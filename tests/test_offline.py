"""Offline tests: the API clients against fake e.BOX / e.MAS servers.

Run:  python -m pytest tests -q     (needs aiohttp, cryptography, paho-mqtt, pytest)
No Home Assistant and no real accounts needed.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import re
from pathlib import Path
import sys
import types

import aiohttp
from aiohttp import web
import pytest

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "proton_ev"
if "proton_ev" not in sys.modules:
    pkg = types.ModuleType("proton_ev")
    pkg.__path__ = [str(PKG_DIR)]
    sys.modules["proton_ev"] = pkg
const = importlib.import_module("proton_ev.const")
ebox = importlib.import_module("proton_ev.ebox_api")
emas = importlib.import_module("proton_ev.emas_api")
car = importlib.import_module("proton_ev.emas_status")
ctl = importlib.import_module("proton_ev.emas_control")
push = importlib.import_module("proton_ev.emas_push")
pacing = importlib.import_module("proton_ev.ebox_pacing")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# --- pure helpers --------------------------------------------------------------------


def test_encrypt_password_matches_app_scheme():
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    enc = ebox.encrypt_password("Secret12345A")
    raw = base64.b64decode(enc)
    dec = Cipher(algorithms.AES(const.EBOX_AES_KEY), modes.CBC(const.EBOX_AES_IV)).decryptor()
    unpad = padding.PKCS7(128).unpadder()
    assert unpad.update(dec.update(raw) + dec.finalize()) + unpad.finalize() == b"Secret12345A"
    assert len(raw) == 16


def test_md5_and_captcha_decode():
    assert emas.md5_hex("abc") == "900150983cd24fb0d6963f7d28e17f72"
    png = b"\x89PNG fake"
    b64 = base64.b64encode(png).decode()
    assert emas.decode_captcha_image(b64) == png
    assert emas.decode_captcha_image("data:image/png;base64," + b64) == png


def test_ebox_status_map_matches_app_groups():
    m = const.EBOX_STATUS_MAP
    assert [m[c] for c in (0, 1, 2, 3, 4, 5, 7, 8, 13)] == [
        "unavailable", "available", "preparing", "charging", "charging", "charging",
        "faulted", "reserved", "occupied",
    ]
    assert set(m.values()) <= set(const.EBOX_STATUS_OPTIONS)


# --- e.BOX client against a fake server -------------------------------------------------


class FakeEbox:
    def __init__(self):
        self.logins = 0
        self.expire_next = False
        self.seen_headers: list[dict] = []
        self.calls: list[tuple[str, dict]] = []

    def app(self):
        app = web.Application()
        app.router.add_post("/btxny/{path:.*}", self.handle)
        return app

    async def handle(self, request: web.Request):
        path = request.match_info["path"]
        body = await request.json()
        self.seen_headers.append(dict(request.headers))
        if path == "account/v1/login":
            self.logins += 1
            ok = body == {"name": "me@example.com", "password": ebox.encrypt_password("pw")}
            if not ok:
                return web.json_response({"status": 1, "code": "100001", "msg": "bad password"})
            return web.json_response({"status": 0, "data": {"token": f"tok{self.logins}"}})
        if request.headers.get("mb") is None or self.expire_next:
            self.expire_next = False
            return web.json_response({"status": 1, "code": "401", "msg": "expired"})
        if path == "device/v1/queryDeviceList":
            return web.json_response({"status": 0, "data": [{"id": 7, "deviceNumber": "EB001", "deviceName": "Garage", "ratedPower": 7, "status": 3}]})
        if path == "device/v1/queryDeviceChargingInfo":
            assert body == {"id": 7}
            return web.json_response({"status": 0, "data": {"status": 3, "power": 6.9, "energy": 12.3, "chargingTime": 3600}})
        if path in ("device/v1/remoteStartTransaction", "device/v1/remoteStopTransaction",
                    "device/v1/setPlugAndCharge", "device/v1/setLoadBalance", "device/v2/setLoadBalance"):
            self.calls.append((path, body))
            return web.json_response({"status": 0, "data": None})
        if path == "device/v1/queryEquipParameters":
            return web.json_response({"status": 0, "data": {"turnOn": False, "modelCode": "X"}})
        if path == "device/v1/getLoadBalance":
            return web.json_response({"status": 0, "data": {"model": 0, "current": 16, "maxCurrent": 32}})
        return web.json_response({"status": 1, "code": "404", "msg": path})


async def _with_server(app, fn):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        return await fn(f"http://127.0.0.1:{port}/")
    finally:
        await runner.cleanup()


def test_ebox_login_poll_and_relogin(monkeypatch):
    fake = FakeEbox()

    async def scenario(base):
        monkeypatch.setattr(ebox, "EBOX_API_BASE", base + "btxny/")
        async with aiohttp.ClientSession() as s:
            bad = ebox.EboxApi(s, "me@example.com", ebox.encrypt_password("wrong"))
            with pytest.raises(ebox.EboxAuthError):
                await bad.login()
            api = ebox.EboxApi(s, "me@example.com", ebox.encrypt_password("pw"))
            devices = await api.devices()  # logs in on first use
            assert devices[0]["deviceNumber"] == "EB001"
            fake.expire_next = True  # server rejects the token once
            info = await api.charging_info(7)
            assert info["power"] == 6.9
            assert fake.logins == 3  # bad + first + relogin
            assert fake.seen_headers[-1]["mb"] == "tok3"
            assert fake.seen_headers[-1]["language"] == "en_US"

    run(_with_server(fake.app(), scenario))


def test_ebox_push_parses_topic_and_payload():
    got = []
    loop = asyncio.new_event_loop()
    push = ebox.EboxPush(loop, None, lambda n, k, p: got.append((n, k, p)))
    msg = types.SimpleNamespace(topic="EB001/s2c/command/connectorState", payload=json.dumps({"connectorSerial": 1, "connectorState": 3}).encode())
    push._handle_message(None, None, msg)
    push._handle_message(None, None, types.SimpleNamespace(topic="EB001/x", payload=b"not json"))
    push._handle_message(None, None, types.SimpleNamespace(
        topic="EB001/s2c/command/remoteStart", payload=json.dumps({"status": 1}).encode()))
    loop.call_soon(loop.stop)
    loop.run_forever()
    assert got == [
        ("EB001", "connectorState", {"connectorSerial": 1, "connectorState": 3}),
        ("EB001", "remoteStart", {"status": 1}),
    ]


def test_ebox_results_and_current_limits():
    assert ebox.ebox_result("remoteStart", {"status": 1}) == (False, "charger rejected")
    assert ebox.ebox_result("remoteStop", {"status": -1, "msg": "no order"}) == (False, "no order")
    assert ebox.ebox_result("remoteStart", {"status": 0})[0] is None
    assert ebox.ebox_result("setLoadBalanceResult", {"state": True}) == (True, "charging current set")
    assert ebox.ebox_result("setPlugAndChargeResult", {"state": False}) == (False, "plug and charge not set")
    assert ebox.ebox_result("startTransaction", {}) == (True, "charging started")
    lb = {"model": 0, "current": 16, "maxCurrent": 32, "ratedCurrent": 32}
    assert ebox.current_limits(lb, {"modelCode": "X"}) == (16, 32, False)
    assert ebox.current_limits({**lb, "maxCurrent": 20}, {"modelCode": "AC007EHP30"}) == (20, 32, True)
    assert ebox.current_limits({**lb, "model": 1}, None) is None and ebox.current_limits(None, None) is None


def test_ebox_control_calls(monkeypatch):
    fake = FakeEbox()

    async def scenario(base):
        monkeypatch.setattr(ebox, "EBOX_API_BASE", base + "btxny/")
        async with aiohttp.ClientSession() as s:
            api = ebox.EboxApi(s, "me@example.com", ebox.encrypt_password("pw"))
            await api.start_charging(7)
            await api.stop_charging(7, 99)
            await api.set_plug_and_charge(7, True)
            await api.set_current(7, 16, v2=False)
            await api.set_current(7, 20, v2=True)
            assert (await api.equip_parameters(7))["turnOn"] is False
            assert (await api.load_balance(7))["maxCurrent"] == 32
        assert fake.calls == [
            ("device/v1/remoteStartTransaction", {"id": 7}),
            ("device/v1/remoteStopTransaction", {"id": 7, "orderId": 99}),
            ("device/v1/setPlugAndCharge", {"turnOn": True, "id": 7}),
            ("device/v1/setLoadBalance", {"mode": 0, "id": 7, "current": 16}),
            ("device/v2/setLoadBalance", {"id": 7, "current": 20}),
        ]

    run(_with_server(fake.app(), scenario))


# --- e.MAS client against a fake server ---------------------------------------------------


TEST_APP_SECRET = "made-up-test-secret-22"  # 22 chars like the real one; not the app's value


def decrypt_upload_id(header: str) -> dict:
    """Reverse of the push SDK's X-UPLOAD-ID, to check what HA sends."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    m = re.fullmatch(r"timestamp=(\d{10});value=([A-Za-z0-9_-]+)", header)
    assert m, header
    key = (TEST_APP_SECRET + m.group(1)).encode()
    assert len(key) == 32
    raw = base64.urlsafe_b64decode(m.group(2) + "=" * (-len(m.group(2)) % 4))
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    unpadder = padding.PKCS7(128).unpadder()
    data = unpadder.update(dec.update(raw) + dec.finalize()) + unpadder.finalize()
    return json.loads(data)


class FakeEmas:
    def __init__(self):
        self.login_bodies: list[dict] = []
        self.status_fails = False
        self.commands: list[dict] = []

    def app(self):
        app = web.Application()
        app.router.add_get("/auth/img/code", self.captcha)
        app.router.add_post("/auth/login", self.login)
        app.router.add_get("/basic/user/vehicle/list", self.vehicles)
        app.router.add_post("/iot/function/getVehicleStatus", self.status)
        app.router.add_get("/basic/ability/vehicle/{vin}", self.ability)
        app.router.add_post("/basic/vehicle/checkPinCode", self.check_pin)
        app.router.add_post("/iot/function/vehicleControl", self.control)
        app.router.add_get("/information/mobileLog/queryPageList", self.notices)
        app.router.add_get("/information/mobileSync/generateDeviceId", self.generate_device_id)
        app.router.add_post("/information/mobileSync/integrated/replenish", self.replenish)
        app.router.add_get("/information/mobileSync/updateDeviceInfo", self.update_device_info)
        app.router.add_get("/information/mqttConfig/getHeartbeatTime", self.heartbeat)
        return app

    async def generate_device_id(self, request):
        self.device_info = decrypt_upload_id(request.headers["X-UPLOAD-ID"])
        return web.json_response({"code": 200, "data": {"deviceId": "PUSH-DEV-1"}})

    async def update_device_info(self, request):
        self.updated_info = decrypt_upload_id(request.headers["X-UPLOAD-ID"])
        return web.json_response({"code": 200, "data": {}})

    async def replenish(self, request):
        self._sdk(request)
        body = await request.json()
        if getattr(self, "bound", None) == body:
            return web.json_response({"code": 170300403, "msg": "duplicate deviceId reported"})
        self.bound = body
        return web.json_response({"code": 200, "data": None})

    async def heartbeat(self, request):
        return web.json_response({"code": 200, "data": 45})

    async def captcha(self, request):
        return web.json_response({"code": 200, "data": {"uuid": "u-1", "img": "data:image/png;base64," + base64.b64encode(b"IMG").decode()}})

    async def login(self, request):
        assert "REQUEST-ID" not in request.headers and request.headers.get("X-AGENT-TYPE") == "android"
        body = await request.json()
        self.login_bodies.append(body)
        if body["code"] != "abcd":
            return web.json_response({"code": 100002999, "msg": "captcha wrong"})
        if body["password"] != hashlib.md5(b"pw").hexdigest():
            return web.json_response({"code": 100002901, "msg": "account or password error"})
        return web.json_response({"code": 200, "data": {"accessToken": "AT", "expireIn": 86400}})

    def _authed(self, request):
        return request.headers.get("Authorization") == "Bearer AT" and request.headers.get("TENANT-ID") == "e_Mas"

    async def vehicles(self, request):
        if not self._authed(request):
            return web.json_response({"code": 401, "msg": "unauthorized"})
        return web.json_response({"code": 200, "data": [{"vin": "VIN123", "vehicleName": "e.MAS 7"}]})

    async def status(self, request):
        if not self._authed(request):
            return web.Response(status=401)
        assert await request.json() == {"vin": "VIN123"}
        # Car calls use the SDK header set: a 32-hex REQUEST-ID and the en-MY locale.
        assert re.fullmatch(r"[0-9a-f]{32}", request.headers.get("REQUEST-ID", ""))
        assert request.headers.get("ACCEPT-LANGUAGE") == "en-MY"
        assert "X-AGENT-TYPE" not in request.headers
        if self.status_fails:  # what the real cloud answered for a live car
            return web.json_response({"code": 500, "msg": "Server abnormal."})
        return web.json_response({"code": 200, "data": {"vin": "VIN123", "stateOfCharge": "80", "centralLockingStatus": 2}})


    def _sdk(self, request):
        assert self._authed(request)
        assert re.fullmatch(r"[0-9a-f]{32}", request.headers.get("REQUEST-ID", ""))

    async def ability(self, request):
        self._sdk(request)
        return web.json_response({"code": 200, "data": {"vin": request.match_info["vin"], "capabilities": [
            {"itemCode": "A001", "child": [{"itemCode": ctl.CAP_AC, "abilityValue": [
                {"abilityCode": "TEMPERATURE_CONFIGURE", "value": "16,30"},
                {"abilityCode": "TEMPERATURE_STEP_VALUE", "value": "0.5"},
                {"abilityCode": "DEFAULT_START_TIME", "value": "10"},
            ]}]},
        ]}})

    async def check_pin(self, request):
        self._sdk(request)
        body = await request.json()
        if body != {"vin": "VIN123", "pinCode": hashlib.md5(b"1234").hexdigest()}:
            return web.json_response({"code": 100003001, "msg": "PIN code error"})
        return web.json_response({"code": 200, "data": None})

    async def control(self, request):
        self._sdk(request)
        self.commands.append(await request.json())
        return web.json_response({"code": 200, "data": {"requestId": "r1", "timestamp": 1, "vin": "VIN123"}})

    async def notices(self, request):
        # App-side call (NotificationApi): app header set, query parameters only.
        assert self._authed(request) and request.headers.get("X-AGENT-TYPE") == "android"
        assert dict(request.query) == {"currentPage": "1", "pageSize": "10", "labelIdList": "1828712894096556033"}
        return web.json_response({"code": 200, "data": [
            {"id": "n2", "messageContent": "Flash lights failed", "templateLabelId": "1828712894096556033",
             "createTime": "2026-12-02 16:15:30", "createTimeInt": 1796199330000},
        ]})


def test_emas_captcha_login_and_status(monkeypatch):
    fake = FakeEmas()

    async def scenario(base):
        monkeypatch.setattr(emas, "EMAS_API_BASE", base)
        async with aiohttp.ClientSession() as s:
            api = emas.EmasApi(s, "dev1")
            uuid, image = await api.captcha()
            assert (uuid, image) == ("u-1", b"IMG")
            with pytest.raises(emas.EmasLoginError) as err:
                await api.login("60123", "pw", uuid, "zzzz")
            assert err.value.code == 100002999
            with pytest.raises(emas.EmasLoginError) as err:
                await api.login("60123", "bad", uuid, "abcd")
            assert err.value.code == emas.ERR_ACCOUNT_OR_PASSWORD
            login = await api.login("60123", "pw", uuid, "abcd")
            assert login["accessToken"] == "AT"
            assert fake.login_bodies[-1] == {
                "phoneNumber": "60123", "password": hashlib.md5(b"pw").hexdigest(),
                "deviceId": "dev1", "uuid": "u-1", "code": "abcd", "grantType": "appPhoneNumberPassword",
            }
            vehicles = await api.vehicles()
            status = await api.vehicle_status(vehicles[0]["vin"])
            assert status["stateOfCharge"] == "80"
            fake.status_fails = True
            with pytest.raises(emas.EmasError) as failed:
                await api.vehicle_status("VIN123")
            assert not isinstance(failed.value, emas.EmasAuthError)  # retried later, not a re-auth
            assert "Server abnormal. (code 500)" in str(failed.value)
            # token gone -> auth error, which Home Assistant turns into a re-auth prompt
            expired = emas.EmasApi(s, "dev1", token="old")
            with pytest.raises(emas.EmasAuthError):
                await expired.vehicles()
            with pytest.raises(emas.EmasAuthError):
                await expired.vehicle_status("VIN123")

    run(_with_server(fake.app(), scenario))


# --- e.MAS status rules ------------------------------------------------------------------


def test_emas_phone_normalize():
    assert emas.normalize_phone("012-345 6789") == "60123456789"
    assert emas.normalize_phone("+60 12 345 6789") == "60123456789"
    assert emas.normalize_phone("600123456789") == "60123456789"
    assert emas.normalize_phone("60123456789") == "60123456789"


def test_emas_charge_state_codes_match_app_enum():
    assert car.charge_state(None) is None
    assert car.charge_state("2") == "ac_charging"
    assert car.charge_state(24) == "dc_fast_charging"
    assert car.charge_state(25) == "ac_charging_user_stopped"
    assert car.charge_state(4) == "ac_charging_completed"
    assert car.charge_state(99) == "other"
    assert car.charge_state(-1) == "other"
    assert set(car.CHARGE_STATES.values()) | {"other"} == set(car.CHARGE_STATE_OPTIONS)
    assert car.is_charging({"chargerState": 15}) is True
    assert car.is_charging({"chargerState": 5}) is True
    assert car.is_charging({"chargerState": 4}) is False
    assert car.is_charging({"chargerState": 0}) is None
    assert car.is_charging({}) is None


def test_emas_plug_lock_and_openings():
    assert car.plugged_in({"statusOfChargerConnection": 2}) is True
    assert car.plugged_in({"statusOfChargerConnection": 0, "dcDcConnectStatus": 3}) is True
    assert car.plugged_in({"statusOfChargerConnection": 0}) is False
    assert car.plugged_in({"isPluggedIn": "true"}) is True
    assert car.plugged_in({}) is None
    assert car.is_locked({"centralLockingStatus": 2}) is True
    assert car.is_locked({"centralLockingStatus": 1}) is False
    assert car.is_locked({"doorLockStatusLeftFront": 2, "doorLockStatusRightFront": 3}) is True
    assert car.is_locked({}) is None
    closed = {f"doorOpenStatus{d}": 2 for d in car.DOORS}
    assert car.any_door_open(closed) is False
    assert car.any_door_open(closed | {"doorOpenStatusLeftRear": 1}) is True
    assert car.any_window_open({"winStatusLeftFront": 0}) is False
    assert car.trunk_open({"trunkOpenStatus": 1}) is True
    assert car.climate_on({"preClimateActive": "false"}) is False
    assert car.tyre_warning({"tyrePreWarningLeftFront": 1}) is True


# --- e.MAS remote commands ---------------------------------------------------------------


def test_emas_command_requests_match_app():
    assert ctl.build_request(ctl.LOCK, "V") == {"serviceKey": "RDL-OFF", "vin": "V"}
    assert ctl.build_request(ctl.AC_ON, "V", duration=10, temperature=22) == {
        "serviceKey": "RCE-ON", "vin": "V", "duration": 10,
        "parameters": [{"key": "rce.temp", "stringVal": "22.0"}],
    }
    assert ctl.build_request(ctl.AC_TEMPERATURE, "V", temperature=21.5)["parameters"][0]["stringVal"] == "21.5"
    assert ctl.FLASH_LIGHTS == "RHL-LIGHT" and ctl.CHARGE_START == "RCS-ChargingStart"


def test_emas_ac_spec_from_capabilities():
    default = ctl.ac_spec([])
    assert (default.min_temp, default.max_temp, default.step, default.duration) == (15.5, 28.0, 1.0, None)
    caps = [{"itemCode": "X", "child": [{"itemCode": ctl.CAP_AC, "abilityValue": [
        {"abilityCode": "TEMPERATURE_CONFIGURE", "value": "16,30"},
        {"abilityCode": "TEMPERATURE_STEP_VALUE", "value": "0.5"},
        {"abilityCode": "DEFAULT_START_TIME", "value": "15"},
    ]}]}]
    spec = ctl.ac_spec(caps)
    assert (spec.min_temp, spec.max_temp, spec.step, spec.duration) == (16.0, 30.0, 0.5, 15)
    assert spec.clamp(22.3) == 22.5 and spec.clamp(40) == 30.0 and spec.clamp(5) == 16.0
    shift = ctl.ac_spec([{"itemCode": ctl.CAP_AC, "abilityValue": [{"abilityCode": "TEMPERATURE_CONTROL_TYPE", "value": "SHIFT"}]}])
    assert shift.levels and shift.clamp(26) == 24.0 and shift.clamp(16) == 17.0
    assert ctl.control_disabled([{"itemCode": "Y", "child": [{"itemCode": ctl.CAP_DISABLE_CONTROL}]}])
    assert not ctl.control_disabled(caps)


def test_emas_command_calls(monkeypatch):
    fake = FakeEmas()

    async def scenario(base):
        monkeypatch.setattr(emas, "EMAS_API_BASE", base)
        async with aiohttp.ClientSession() as s:
            api = emas.EmasApi(s, "dev1", token="AT")
            caps = await api.capabilities("VIN123")
            assert ctl.ac_spec(caps).duration == 10
            await api.check_pin("VIN123", emas.md5_hex("1234"))
            with pytest.raises(emas.EmasError):
                await api.check_pin("VIN123", emas.md5_hex("0000"))
            reply = await api.vehicle_control(ctl.build_request(ctl.AC_ON, "VIN123", duration=10, temperature=23))
            assert reply["requestId"] == "r1"
            assert fake.commands[-1]["parameters"] == [{"key": "rce.temp", "stringVal": "23.0"}]
            notices = await api.notifications("1828712894096556033")
            assert notices[0]["messageContent"] == "Flash lights failed"
            assert car.notice_time(notices[0]).year == 2026
            assert car.notice_time({"createTimeInt": 1796199330}) == car.notice_time(notices[0])

    run(_with_server(fake.app(), scenario))


def test_emas_push_device_setup(monkeypatch):
    fake = FakeEmas()

    async def scenario(base):
        monkeypatch.setattr(emas, "EMAS_API_BASE", base)
        async with aiohttp.ClientSession() as s:
            api = emas.EmasApi(s, "dev1", token="AT")
            info = emas.push_device_info("uniq1", "inst1")
            assert list(info)[:3] == ["deviceToken", "appVersion", "appVersionCode"]
            assert await api.push_device_id(info, TEST_APP_SECRET) == "PUSH-DEV-1"
            assert fake.device_info == info and fake.device_info["channel"] == "MQTT"
            await api.bind_push_device("PUSH-DEV-1", "uniq1")
            assert fake.bound == {"deviceId": "PUSH-DEV-1", "uniquelyId": "uniq1"}
            with pytest.raises(emas.EmasError) as dup:
                await api.bind_push_device("PUSH-DEV-1", "uniq1")
            assert dup.value.code == const.EMAS_ERR_DUPLICATE_DEVICE
            await api.update_push_device(emas.push_device_info("uniq1", "inst1", "PUSH-DEV-1"), TEST_APP_SECRET)
            assert fake.updated_info["deviceId"] == "PUSH-DEV-1" and list(fake.updated_info)[-1] == "deviceId"
            assert await api.push_heartbeat() == 45

    run(_with_server(fake.app(), scenario))
    header = emas.upload_id({"a": 1}, TEST_APP_SECRET, ts=1796199330)
    assert header.startswith("timestamp=1796199330;value=") and "=" not in header.split("value=")[1]
    assert decrypt_upload_id(header) == {"a": 1}


def test_emas_push_message_parsing():
    raw = json.dumps({
        "messageId": "m1", "messageCategory": "VEHICLE", "messageSubcategory": "REMOTE_CONTROL",
        "content": json.dumps({"vin": "VIN123", "serviceKey": "RHL-LIGHT", "code": "1001",
                               "title": "Flash lights", "message": "Vehicle is not in a remote-control state"}),
    }).encode()
    msg = push.parse_message(raw)
    assert msg["content"]["serviceKey"] == "RHL-LIGHT"
    assert car.result_text(msg["content"]) == "Flash lights | Vehicle is not in a remote-control state"
    assert car.result_text({}) is None
    assert push.parse_message(b"not json") is None and push.parse_message(b"[1]") is None
    assert [t.format(device_id="D") for t in const.EMAS_MQTT_TOPICS] == ["mobile/D/message", "mobile/D/notify"]
    assert ctl.UNLOCK == "RDU-ON"


def test_ebox_current_pacing():
    CurrentPacer = pacing.CurrentPacer

    class Refused(Exception):
        pass

    async def scenario():
        now = [0.0]
        sent: list[tuple[float, int]] = []
        refuse = {"left": 0}
        present = {"value": 32}

        async def sleep(seconds):  # overlapping sleeps share one clock
            until = now[0] + seconds
            await asyncio.sleep(0)
            now[0] = max(now[0], until)

        async def send(value):
            if refuse["left"]:
                refuse["left"] -= 1
                raise Refused("Failed")
            sent.append((now[0], value))
            present["value"] = value

        pacer = CurrentPacer(15, retry_on=Refused, sleep=sleep, clock=lambda: now[0])
        get = lambda: present["value"]

        assert await pacer.set(32, send, get) is False          # unchanged: not sent
        assert await pacer.set(16, send, get) is True and sent == [(0.0, 16)]
        # Three quick changes while waiting: only the last goes, 15 s after the previous one.
        results = await asyncio.gather(pacer.set(10, send, get), pacer.set(12, send, get),
                                       pacer.set(20, send, get))
        assert results == [False, False, True] and sent[-1] == (15.0, 20)
        # A refusal is retried once, 15 s later.
        now[0] = 100.0
        refuse["left"] = 1
        assert await pacer.set(8, send, get) is True and sent[-1] == (115.0, 8)
        # Two refusals in a row are raised.
        now[0] = 200.0
        refuse["left"] = 2
        with pytest.raises(Refused):
            await pacer.set(9, send, get)

    asyncio.run(scenario())


def test_emas_ventilation_support():
    assert ctl.build_request(ctl.VENTILATION_ON, "VIN") == {"serviceKey": "RWS-BreathableON", "vin": "VIN"}
    assert ctl.build_request(ctl.VENTILATION_OFF, "VIN") == {"serviceKey": "RWS-OFF", "vin": "VIN"}
    assert ctl.supports([], ctl.CAP_VENTILATION) is True  # capabilities unknown: offer it
    caps = [{"itemCode": "A001X001", "child": [{"itemCode": "A001X001Y020-RWS"}]}]
    assert ctl.supports(caps, ctl.CAP_VENTILATION) is True
    assert ctl.supports([{"itemCode": "A001X006Y001-RCE"}], ctl.CAP_VENTILATION) is False


def test_emas_seat_ventilation_and_run_time():
    assert ctl.seat_vent_command("driver", 2) == (
        "RCE-VentilationDriverON", [{"key": "rce.ventilation.driver", "intVal": 2}]
    )
    assert ctl.seat_vent_command("passenger", 0) == ("RCE-VentilationPassengerOFF", None)
    key, params = ctl.seat_vent_command("passenger", 3)
    assert ctl.build_request(key, "VIN", parameters=params) == {
        "serviceKey": "RCE-VentilationPassengerON", "vin": "VIN",
        "parameters": [{"key": "rce.ventilation.passenger", "intVal": 3}],
    }
    # A/C on: temperature first, run time as duration (unchanged shape for the app's request).
    assert ctl.build_request(ctl.AC_ON, "VIN", duration=15, temperature=22) == {
        "serviceKey": "RCE-ON", "vin": "VIN", "duration": 15,
        "parameters": [{"key": "rce.temp", "stringVal": "22.0"}],
    }
    assert car.seat_vent_level({"drvVentDetail": 3}, "driver") == 3
    assert car.seat_vent_level({"passVentDetail": None}, "passenger") is None
    assert ctl.supports([{"itemCode": "A001X006Y008-RCE"}], ctl.CAP_SEAT_VENT) is True
