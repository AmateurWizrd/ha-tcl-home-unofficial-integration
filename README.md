# TCL Home (unofficial), maintained fork

A Home Assistant integration for devices in the TCL Home app. This is a fork of [nemesa/ha-tcl-home-unofficial-integration](https://github.com/nemesa/ha-tcl-home-unofficial-integration), which András Nemes wrote and which hasn't had a commit since May 2026. I use it every day and fix what I can without owning every device type. It is not an official TCL product and not affiliated with TCL.

## Compared with upstream

For one AC on one account:

| | Upstream 3.16.0 | This fork |
|---|---|---|
| Requests to TCL's cloud per day | about 2,900 (device list and device state every 60 s) | about 220 (one open MQTT connection, a check every 15 minutes, energy hourly) |
| Remote or app change shows in Home Assistant | up to 60 s later | about 1 s later |
| Energy and work time sensors | missing (TCL retired the old endpoint) | working, and usable in the Energy dashboard |
| After a power cut or cloud outage | setup can fail until you reload by hand | retries on its own |
| Device unplugged when Home Assistant starts | no entities until you reload | entities come back when it's plugged in |
| 23.5 °C (74 °F) target | shown as 23 °C (73 °F) | shown as 23.5 °C (74 °F) |

Fewer requests mean less load on TCL's servers and less chance of the account getting rate limited or blocked. Each change is listed below with the upstream issue it closes.

## Supported devices

- Split AC, Split AC Fresh air, Floor Standing AC
- Portable AC, Window AC, Duct AC, Cylindrical AC
- Dehumidifier (DEM and DF)
- Breeva A2, A3 and A5 air purifiers

Devices the integration doesn't recognize show up as a remote with their device type, which is what to include in a support request.

## Changes from upstream

- Live updates. The integration subscribes to each device's AWS IoT shadow over MQTT, so changes made with the remote or the TCL Home app reach Home Assistant within about a second. While that connection is up it polls every 15 minutes (online state, energy data); when it drops it polls at the configured interval and reconnects.
- Energy and work time sensors use the statistics endpoint the current TCL Home app uses (the old one only answers "Parameter error"). Today's energy works in the Energy dashboard as individual device consumption. Upstream #105.
- Half degrees are kept: a 23.5 °C target no longer shows as 23, and Fahrenheit setpoints round to the 0.5 °C steps the remote sends (74 °F is 23.5 °C). Upstream #64.
- Setup retries when the TCL cloud is unreachable or answers with empty data, for example after a power cut, instead of failing until a manual reload. Upstream #81, #87, #88, #93.
- A device that was unplugged when Home Assistant started gets its entities from its last known state and comes back when it is plugged in. A device with no cloud state no longer breaks the whole integration. Upstream #39, #67.
- Offline devices show as unavailable instead of logging errors. Upstream #92.
- Turning ECO off no longer resets the fan speed. Upstream #104.
- Floor Standing AC units are supported as Split ACs. Upstream #99.
- Fresh air units that report flat `sensorTVOCLevel` / `sensorTVOCValue` keys get their TVOC sensors. Upstream #80.
- Portable ACs without a room temperature sensor get a climate entity, and its setpoint uses the portable's own temperature key. Upstream #74.
- Fixes for the Home Assistant 2027.5 and 2027.11 deprecations.
- Russian translation of the setup screens. Upstream #23.

Merged pull requests from the upstream repo, with thanks to their authors:

| PR | Author | Change |
|---|---|---|
| #55 | @muminkoykiran | Turkish translation |
| #86 | @mrkaktuz | Portable AC 2-speed fan crash, Turbo, models without energy data (#84) |
| #95 | @daninger4995 | Login errors on the EU cloud (#91) |
| #97 | @samanahavemail | Unsupported devices without a cloud shadow |
| #98 | @jgillum | Dehumidifier state refresh |
| #102 | @itispip | Setup hang from a missing timeout (#101) |
| #103 | @alex-brazh | Native climate temperature names for Home Assistant 2026.11 |

The Floor Standing AC support follows the patch @marcoragazzini posted in upstream #99.

## Install

### HACS

1. In HACS, open the menu, choose Custom repositories, and add this repository's URL with the type Integration.
2. Download "TCL Home (unofficial, maintained fork)" and restart Home Assistant.
3. Go to Settings, Devices & services, Add integration, and search for "TCL Home".

If you used the upstream integration, this replaces it in place (same domain, same entities). Remove the upstream repository from HACS so it doesn't overwrite this one.

### Manual

Copy `custom_components/tcl_home_unofficial` into the `custom_components` folder next to `configuration.yaml`, restart Home Assistant, then add the integration as above.

## Account

Log in with the same email and password as the TCL Home app. The integration presents itself as the Android app. A separate TCL account with your devices shared to it is safer, in case TCL ever blocks the account.

## Issues

Bugs that reproduce on supported devices are welcome. For a new device type, attach the integration's diagnostics download; I can only add what the diagnostics show, since I don't own the device.

## Credits

András Nemes ([@nemesa](https://github.com/nemesa)) wrote the integration. The login flow started from [DavidIlie's project](https://github.com/DavidIlie/tcl-home-ac), and the Home Assistant [integration examples](https://github.com/msp1974/HAIntegrationExamples) helped the original. Breeva support came from Ajsalemo and Cylindrical AC support from joe-sal. MIT license, see `LICENSE`.
