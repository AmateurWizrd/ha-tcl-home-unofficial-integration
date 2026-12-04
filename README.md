# TCL Home (unofficial), private build

Private copy of [nemesa/ha-tcl-home-unofficial-integration](https://github.com/nemesa/ha-tcl-home-unofficial-integration), a Home Assistant integration for TCL Home devices (split, portable, window and duct ACs, dehumidifiers, Breeva purifiers). It logs in with a TCL Home account and talks to TCL's cloud.

## Changes from upstream

- Live updates: the integration subscribes to each device's AWS IoT shadow over MQTT, so changes made with the remote or the TCL Home app reach Home Assistant within about a second. While that connection is up it polls every 15 minutes (online state, energy data); when it drops it polls at the configured interval and reconnects on its own.
- Energy and work time sensors use the electricity statistics endpoint the current TCL Home app uses. The old one only returns "Parameter error".
- Setup retries when the TCL cloud is unreachable (for example after a power cut), offline devices show as unavailable instead of logging errors, and ECO off no longer resets the fan speed.
- Fixes for the Home Assistant 2027.5 and 2027.11 deprecations.
- Merged community pull requests #55, #86, #95, #97, #98, #102 and #103.

## Install

Copy `custom_components/tcl_home_unofficial` into the `custom_components` folder next to `configuration.yaml`, restart Home Assistant, then add "TCL Home" under Settings, Devices & services. HACS cannot install from this repo.

## Pulling upstream changes

```sh
git fetch upstream
git merge upstream/main
```

The `upstream` remote has pushing disabled.
