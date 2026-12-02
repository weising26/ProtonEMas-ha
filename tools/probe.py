"""Check your e.BOX / e.MAS logins and see the raw data, without Home Assistant.

    python tools/probe.py ebox     # charger: email + password
    python tools/probe.py emas     # car: phone + password + captcha picture

Needs: pip install aiohttp cryptography
Prompts for your password (not echoed). Nothing is saved except the captcha
picture, written next to this script and deleted afterwards.
"""

from __future__ import annotations

import asyncio
import getpass
import importlib
import json
from pathlib import Path
import secrets
import sys
import types
import webbrowser

import aiohttp

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "proton_ev"


def load(name: str):
    """Import the integration's API modules without Home Assistant installed."""
    if "proton_ev" not in sys.modules:
        pkg = types.ModuleType("proton_ev")
        pkg.__path__ = [str(PKG_DIR)]
        sys.modules["proton_ev"] = pkg
    return importlib.import_module(f"proton_ev.{name}")


def show(title: str, data) -> None:
    print(f"\n=== {title}")
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


async def probe_ebox() -> None:
    ebox = load("ebox_api")
    email = input("e.BOX email: ").strip()
    password = getpass.getpass("e.BOX password: ")
    async with aiohttp.ClientSession() as session:
        api = ebox.EboxApi(session, email, ebox.encrypt_password(password))
        await api.login()
        print("Login OK")
        devices = await api.devices()
        show("device/v1/queryDeviceList", devices)
        try:
            show("device/v1/queryOwnerDeviceList", await api.owner_devices())
        except ebox.EboxError as err:
            print(f"owner list: {err}")
        for dev in devices:
            show(f"queryDeviceChargingInfo id={dev['id']}", await api.charging_info(dev["id"]))
        user, _pw = await api.mqtt_credentials()
        print(f"\nMQTT credentials OK (username {user})")


async def probe_emas() -> None:
    emas = load("emas_api")
    phone = emas.normalize_phone(input("e.MAS phone number (e.g. 012-345 6789): "))
    password = getpass.getpass("e.MAS password: ")
    async with aiohttp.ClientSession() as session:
        api = emas.EmasApi(session, secrets.token_hex(16))
        picture = Path(__file__).with_name("captcha.png")
        try:
            while True:
                uuid, image = await api.captcha()
                picture.write_bytes(image)
                webbrowser.open(picture.as_uri())
                code = input(f"Type the code shown in {picture}: ").strip()
                try:
                    login = await api.login(phone, password, uuid, code)
                    break
                except emas.EmasLoginError as err:
                    print(f"Login rejected ({err.code}): {err}")
                    if err.code == emas.ERR_ACCOUNT_OR_PASSWORD:
                        return
        finally:
            picture.unlink(missing_ok=True)
        print(f"Login OK, token valid for {login.get('expireIn')} (expireIn)")
        vehicles = await api.vehicles()
        show("basic/user/vehicle/list", vehicles)
        for vehicle in vehicles:
            show(f"iot/function/getVehicleStatus {vehicle['vin']}", await api.vehicle_status(vehicle["vin"]))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("ebox", "emas"):
        sys.exit(__doc__)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(probe_ebox() if sys.argv[1] == "ebox" else probe_emas())
