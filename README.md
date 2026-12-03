# Proton EV for Home Assistant

Read your **PROTON e.MAS** car and **e.BOX** home charger in Home Assistant.
Built from what the official apps do (see "How it talks to the cloud" below).
Unofficial: not made by or affiliated with PROTON. The PROTON e.MAS logo is PROTON's
trademark and is shown only to identify the car this works with.
The charger can start and stop charging, switch plug and charge, and set its
charging current, like the e.BOX app. For the car it also offers a **low-risk set of remote
controls**: lock and unlock, flash lights, horn + lights, A/C on/off with
temperature and run time, seat ventilation, start/stop charging, and window ventilation
(windows partly down, like the app) and closing the windows. Remote start, opening the windows fully and the sunroof are not offered.

> [!WARNING]
> **Adding the e.MAS car logs your e.MAS phone app out.** The car cloud allows one
> session per account, so when Home Assistant signs in, the PROTON e.MAS app on your
> phone is signed out. Signing the app back in should sign Home Assistant out in
> turn, so it asks you to **Re-authenticate** (expected, not yet seen). The two
> can't stay signed in to the same account at once. You can still use the app now
> and then: just expect to sign Home Assistant in again afterwards (password +
> picture code). The e.MAS app has no way to add a second user to the car.

## What you get

**e.BOX charger** (one device per charger, updated live over the charger cloud's MQTT,
plus a poll every 60 s)

| Entity | Notes |
|---|---|
| Status | unavailable / available / preparing / charging / faulted / reserved / occupied; raw code in attributes |
| Charging | on while the charger reports a charging state |
| Online | off when the charger reports status 0 (offline) |
| Charging power | kW |
| Session energy | kWh for the running session |
| Total energy | lifetime kWh (works in the Energy dashboard) |
| Session duration | |
| Voltage / current L1 (L2, L3 disabled by default) | |
| Error code | vendor error code, if any |
| Charging (switch) | on = `remoteStartTransaction`, off = `remoteStopTransaction` (needs a running session); the charger's answer is in the `last_result` attribute |
| Plug and charge (switch, config) | `setPlugAndCharge`; read from `queryEquipParameters` |
| Charging current limit (number, config) | fixed-current mode only (`getLoadBalance` model 0): 6 A up to the charger's maximum; `setLoadBalance` (BYD-type models use the v2 call, like the app). Unavailable when the charger uses meter-based load balancing. Changes are paced like the app: at least 15 s apart, the latest value wins, an unchanged value is not sent, and a refusal is retried once (the cloud answers "Failed" to a change sent while it is still handling the last one) |

The charger's answers arrive on the same MQTT connection (`<deviceNumber>/s2c/command/remoteStart`,
`remoteStop`, `startTransaction`, `stopTransaction`, `setPlugAndChargeResult`,
`setLoadBalanceResult`); a refusal is logged as a warning and every answer is fired as a
`proton_ev_message` event.

**e.MAS car** (one device per car, polled every 5 minutes)

| Entity | Notes |
|---|---|
| Battery, Range, Odometer | battery = `stateOfCharge`, or `powerBatteryLevel` (what the e.MAS 7 sends) |
| Charging state | the app's 16 states: not charging, AC / DC / DC fast / DC boost / wireless charging, AC heating, scheduled, stopped, completed, errors |
| Charging, Plugged in, Time to full | plugged in = AC or DC gun connected |
| Lock | "Unlocked" when the central lock isn't locked |
| Doors, Windows, Boot, Bonnet, Sunroof, Charge port lid | per-door / per-window detail in attributes |
| Climate | pre-climate running |
| Outside / cabin temperature | |
| Tyre pressure ×4 | kPa |
| Distance / days to service, Last update from car | diagnostic |
| Location | device tracker, from the car's own GPS (`latitude` / `longitude` in its status), not Home Assistant's home location |

**e.MAS car controls**

| Entity | What it sends (same as the app) |
|---|---|
| Car lock | `RDL-OFF` to lock, `RDU-ON` to unlock |
| Air conditioning (climate) | Cool = `RCE-ON` with your target temperature and the **A/C run time**; Off = `RCE-OFF`; changing the temperature while it runs = `RCE-Temperature` |
| A/C run time (number, config) | minutes the A/C runs when turned on from Home Assistant, sent as the command's `duration`. Starts at the car's own default (`DEFAULT_START_TIME`, in the `car_default` attribute). The app has no picker for this and always sends the default, so 5–30 min is this integration's range, not the car's; the car may refuse or cap other values |
| Driver / passenger seat ventilation (select) | Off = `RCE-VentilationDriverOFF` / `RCE-VentilationPassengerOFF`; Level 1–3 = `RCE-VentilationDriverON` / `RCE-VentilationPassengerON` with `rce.ventilation.driver` / `rce.ventilation.passenger`, like the app's A/C screen. Shows the level the car reports (`drvVentDetail` / `passVentDetail`). Only added when the car lists seat ventilation (`A001X006Y007-RSV` / `A001X006Y008-RCE`) |
| Flash lights (button) | `RHL-LIGHT` |
| Horn and lights (button, disabled by default) | `RHL-HornAndLight` |
| Charging control (switch) | `RCS-ChargingStart` / `RCS-ChargingStop`; refuses to start when the car reports it isn't plugged in |
| Window ventilation (switch) | on = `RWS-BreathableON` (the app's ventilation: windows partly down), off = `RWS-OFF` (closes the windows). Shows on while any window is open, so off also closes windows left open. Only added when the car lists the ventilation capability (`A001X001Y005-RWS` / `A001X001Y020-RWS`) |

How a command works:

- If you saved a remote-control PIN (integration **Configure**), it is checked with
  the cloud first (`checkPinCode`), exactly like the app's PIN dialog. Only the MD5 of
  the PIN is stored, which is the form the app sends.
- The command goes to `iot/function/vehicleControl`; the cloud answers at once with a
  `requestId`. The car's own answer (done, or failed and why) comes back over the
  app's push channel, which Home Assistant now listens to (see below). The car status
  is also read again 15, 45 and 90 seconds later.
- **Last car notification** shows the newest message in the app's Vehicle
  notifications (`/information/mobileLog/queryPageList`), with the last five in its
  `recent` attribute. If the cloud records a command's result there, it shows up here.
  **Last command** (diagnostic) shows when HA last sent a command, which one, and the
  cloud's reply (`requestId`), and once the car answers, its answer in `result`
  (`result_code`, `result_at`, full message in `result_detail`). Everything is
  also logged at info level.
- **Last car message** shows when the newest message arrived on the push channel;
  its attributes hold the type (`subcategory`), the text and the raw content, and
  `connected` says whether the channel is up. Every message is also fired as a
  `proton_ev_message` event for automations.
- One command at a time. The A/C range, step and run time come from the car's
  capabilities (`basic/ability/vehicle/{vin}`); without them the app's defaults are
  used (15.5–28 °C). If the cloud marks remote control as disabled for the car,
  commands are refused.
- Each command wakes the car's telematics unit. Don't run them from tight loops in
  automations; it costs 12 V battery.

### The push channel (command results)

The e.MAS app gets command results and live status over MQTT from the ACO push
service. Home Assistant does the same:

1. Once, it registers a push device (`/information/mobileSync/generateDeviceId`)
   and keeps its id in the config entry.
2. On every start it uploads the full device info with that id
   (`/information/mobileSync/updateDeviceInfo`) and binds the device to your account
   (`/information/mobileSync/integrated/replenish`; "duplicate deviceId" means it is
   already bound), like the app.
3. It connects to `prodinfomq-atlas.acotech.my:55883` (MQTT 5 over TLS) with the
   same broker login every copy of the app uses (session kept, 48-hour expiry, like
   the app's HiveMQ client), and listens on
   `mobile/<deviceId>/message` and `mobile/<deviceId>/notify`.

**Turning it on:** registration and the broker need two values that are the same in
every copy of the e.MAS app: the push app secret and the broker password. They are
not shipped in this repository. Enter them once under the integration's
**Configure** (fields "Push app secret" and "Push broker password"); they are kept
in Home Assistant's config entry only. Without them everything else works and the
log says the command results are off.

The certificate is checked normally first. The app accepts any certificate, so if
the check fails Home Assistant logs a warning and connects the same way. If any
step fails, commands still work; only the answers are missing.

## Install

Needs Home Assistant 2026.3 or newer for the e.MAS logo to show on the integration
(older versions work, with a placeholder icon).

**With HACS:** HACS → ⋮ → **Custom repositories** → add
`https://github.com/weising26/ProtonEMas-ha` as type **Integration**, download
**Proton EV**, restart Home Assistant, then continue from step 3 below.

**By hand:**

1. Copy the `custom_components/proton_ev` folder into your Home Assistant
   `/config/custom_components/` folder (with the File editor or Advanced SSH app,
   or Samba).
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → Proton EV**.
4. Pick **e.BOX home charger** (email + password) or **e.MAS car**
   (phone number, password, then type the code from the picture). `012-345 6789`,
   `+60 12-345 6789` and `60123456789` all work.
   Add the integration twice to get both.
   **Signing in to the car logs the e.MAS phone app out** (see the warning at the top).

### Charger pointed at another OCPP server

The e.BOX entities come from the Proton charger cloud. If you point the charger's
OCPP backend somewhere else (for example Home Assistant's own OCPP integration),
the cloud stops hearing from it: the e.BOX app and these entities both show
**Unavailable**, and only lifetime energy (stored in the cloud) remains. In that
setup read the charger through the OCPP integration instead and only add the car here.

### When the car cloud has a hiccup

If `getVehicleStatus` fails (the cloud sometimes answers "Server abnormal."), the
integration keeps the last known values and tries again on the next poll, like the
app does. A warning with the cloud's error code goes to the log once. Car entities
stay unavailable until the first status arrives.

### About the car login

- **One login at a time.** The e.MAS cloud keeps one session per account. Signing in
  from Home Assistant signs the e.MAS phone app out (confirmed). Signing the app
  back in should sign Home Assistant out, which then shows **Re-authenticate**.
- The e.MAS cloud asks for a picture code on every password login, so Home
  Assistant can't sign in again on its own. When the car's session ends,
  Home Assistant shows a **Re-authenticate** prompt; enter your password and a new code.
- Your car password is used once and **not stored**. Only the session token is kept.
- The charger password is stored in the same encrypted form the e.BOX app sends,
  so Home Assistant can sign in again automatically.

## Try your logins first (optional)

On a PC with Python:

```
pip install aiohttp cryptography
python tools/probe.py ebox
python tools/probe.py emas
```

It prints exactly what the cloud returns, which is the quickest way to spot a field
that doesn't match.

## How it talks to the cloud

| | e.BOX charger | e.MAS car |
|---|---|---|
| API | `https://mbeu.joysonquin.com:11443/btxny/` | `https://emas-app.acotech.my:8443/` |
| Login | `account/v1/login` `{name, password: AES-128-CBC+Base64}` → `data.token` | `GET /auth/img/code` → `POST /auth/login` `{phoneNumber, password: MD5, deviceId, uuid, code, grantType: appPhoneNumberPassword}` → `data.accessToken` |
| Auth header | `mb: <token>` | `Authorization: Bearer <token>` + `TENANT-ID: e_Mas` etc. |
| Data | `device/v1/queryDeviceList`, `queryDeviceChargingInfo {id}`, `queryOwnerDeviceList` | `GET basic/user/vehicle/list`, `POST iot/function/getVehicleStatus {vin}` |
| Live | MQTT over WSS `mbeu.joysonquin.com:18883/mqtt`, topic `<deviceNumber>/s2c/command/connectorState`, credentials from `account/v1/mqttAccountInfo` | — |

## Known unknowns

These were read from the apps' code, not yet confirmed against a live account:

- Whether signing the e.MAS phone app back in really sends Home Assistant to
  **Re-authenticate** (expected from the one-session rule, not yet seen).
- Whether the e.BOX charger cloud also allows only one login per account (not
  seen so far; the e.MAS car cloud does, see "About the car login").
- The exact fields of the car's command answers on the push channel (the
  integration looks for `vin`, `serviceKey`, `code`, `title`, `body`, `message`).
- How long an e.MAS token lasts (`expireIn`).
- Whether the car cloud reports live charging states the same way when charging
  away from home (the codes match the app; field values on a real car may still surprise).
- The exact field in the charger owner list that identifies each charger
  (the integration tries `deviceNumber`, `deviceId`, then `id`).

## Tests

```
pip install aiohttp cryptography paho-mqtt pytest
python -m pytest tests -q
```

Runs both clients against fake servers and checks the car-status rules;
no Home Assistant or accounts needed.
