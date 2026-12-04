"""The TCL Home - Unofficial integration."""

from __future__ import annotations

import logging
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .aws_iot import CLOUD_ERRORS, AwsIot
from .config_entry import (
    New_NameConfigEntry,
    RuntimeData,
    convertToConfigData,
    sanitizeConfigData,
)
from .coordinator import IotDeviceCoordinator
from .device import Device, get_device_storage, store_rn_prode_data
from .device_features import PORTABLE_AC_NO_ENERGY_REPORTING_PRODUCT_KEYS
from .device_types import is_implemented_by_integration
from .device_rn_probe import fetch_and_parse_config
from .shadow_push import ShadowPush
from .const import DOMAIN
from .data_storage import (
    delete_internal_settings_file,
    delete_session_storage_file,
    delete_device_stored_file,
    get_internal_settings,
    safe_set_value,
    set_internal_settings,
    safe_get_value,
    set_stored_data,
)

_PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.BUTTON,
    Platform.REMOTE,
    Platform.CLIMATE,
    Platform.HUMIDIFIER,
    Platform.TEXT,
    Platform.LIGHT,
]

_LOGGER = logging.getLogger(__name__)

# Bump when the energy/work time endpoint changes, so stored probe results are redone.
ELECTRICITY_API_VERSION = 1


async def async_setup_entry(
    hass: HomeAssistant, config_entry: New_NameConfigEntry
) -> bool:
    """Set up TCL Home - Unofficial from a config entry.

    The TCL cloud is often unreachable or answers with empty data for a while,
    e.g. right after a power cut when the network is still coming up. Those
    errors make Home Assistant retry the setup instead of giving up.
    """
    try:
        return await _async_setup_entry(hass, config_entry)
    except CLOUD_ERRORS as err:
        raise ConfigEntryNotReady(f"TCL cloud is not ready: {err}") from err


async def _async_probe_optional_data(call, device_id: str, what: str):
    """Await an optional cloud call; return None if it failed.

    A failed call leaves the probe undone so the next setup tries again,
    instead of disabling the data for good.
    """
    try:
        return await call
    except CLOUD_ERRORS as err:
        _LOGGER.warning("Could not check %s data for %s, will retry at next setup: %s", what, device_id, err)
        return None


async def _async_setup_entry(
    hass: HomeAssistant, config_entry: New_NameConfigEntry
) -> bool:
    configData = convertToConfigData(config_entry)

    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.async_setup_entry %s",sanitizeConfigData(configData))

    config_entry.devices = []
    config_entry.non_implemented_devices = []

    internal_settings = await internal_settings_setup(hass)
    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.internal_settings %s",internal_settings)    

    aws_iot = AwsIot(
        hass=hass,
        config_entry=config_entry,
        use_fakes=safe_get_value(internal_settings, "fake.use_fake_data", False)
    )
    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.async_setup_entry session_manager.clear_storage")
    await aws_iot.get_session_manager().clear_storage()

    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.async_setup_entry aws_iot.async_init")
    await aws_iot.async_init()

    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.async_setup_entry aws_iot.get_all_things")

    things = await aws_iot.get_all_things()

    if configData.verbose_setup_logging:
        _LOGGER.info("Setup.async_setup_entry aws_iot.get_all_things result %s", things)

    for thing in things.data:
        is_implemented = is_implemented_by_integration(thing.device_name)

        if thing.is_online and is_implemented:
            if configData.verbose_setup_logging:
                _LOGGER.info("Setup.async_setup_entry aws_iot.async_get_thing deviceName:%s id:%s",thing.device_name,thing.device_id,)
            aws_thing = await aws_iot.async_get_thing(thing.device_id)
        else:
            aws_thing = None
            if thing.is_online:
                _LOGGER.warning("Setup.async_setup_entry device is not implemented by this integration: %s",thing)
            else:
                _LOGGER.warning("Setup.async_setup_entry device is not online or not implemented by this integration (is_implemented:%s): %s",is_implemented,thing)

        device_id = thing.device_id

        probe_result = await fetch_and_parse_config(
            hass= hass, 
            session_manager= aws_iot.get_session_manager(), 
            device_id= device_id, 
            product_key=thing.product_key,
            use_fakes=safe_get_value(internal_settings, "fake.use_fake_data", False)
        )
        storage_data = await store_rn_prode_data(hass, device_id, probe_result)

        # Models that never report energy / work-time to the cloud: disable the
        # polling entirely so we don't make pointless hourly requests.
        no_usage_reporting = thing.product_key in PORTABLE_AC_NO_ENERGY_REPORTING_PRODUCT_KEYS
        if no_usage_reporting:
            need_save = False
            for path in (
                "non_user_config.power_consumption.enabled",
                "non_user_config.work_time.enabled",
            ):
                storage_data, changed = safe_set_value(storage_data, path, False, True)
                need_save = need_save or changed
            for path in (
                "non_user_config.power_consumption.init_done",
                "non_user_config.work_time.init_done",
            ):
                storage_data, changed = safe_set_value(storage_data, path, True, True)
                need_save = need_save or changed
            if need_save:
                storage_data = await set_stored_data(hass, device_id, storage_data)

        # Energy and work time both come from the electricity summary endpoint.
        # Probes stored before electricity_api 1 used retired endpoints that always
        # failed, so they run again.
        probe_needed = not no_usage_reporting and (
            not safe_get_value(storage_data, "non_user_config.power_consumption.init_done", False)
            or not safe_get_value(storage_data, "non_user_config.work_time.init_done", False)
            or safe_get_value(storage_data, "non_user_config.electricity_api", 0) < ELECTRICITY_API_VERSION
        )
        if configData.verbose_setup_logging:
            _LOGGER.info("_init_.electricity probe needed - %s", probe_needed)
        if probe_needed:
            summary = await _async_probe_optional_data(
                aws_iot.async_get_electricity_summary(device_id, thing.product_key),
                device_id,
                "energy and work time",
            )
            if summary is not None:
                if configData.verbose_setup_logging:
                    _LOGGER.info("_init_.electricity probe - code=%s message=%s", summary.code, summary.message)
                available = summary.code == 0
                for key in ("power_consumption", "work_time"):
                    storage_data, _ = safe_set_value(storage_data, f"non_user_config.{key}.init_done", True, True)
                    storage_data, _ = safe_set_value(storage_data, f"non_user_config.{key}.enabled", available, True)
                storage_data, _ = safe_set_value(storage_data, "non_user_config.electricity_api", ELECTRICITY_API_VERSION, True)
                storage_data = await set_stored_data(hass, device_id, storage_data)

        extra_tcl_data = await aws_iot.get_extra_tcl_data(storage_data, device_id, thing.product_key)

        device = Device(
            tcl_thing=thing,
            aws_thing=aws_thing,
            device_storage=storage_data,
            extra_tcl_data=extra_tcl_data
        )
        if configData.verbose_setup_logging:
            _LOGGER.info("_init_.device:%s", device.print_data())
            
        if device.device_type is not None:
            if configData.verbose_setup_logging:
                _LOGGER.info("Setup.async_setup_entry found device:%s", device)
            device.storage = await get_device_storage(hass, device)
            config_entry.devices.append(device)
        else:
            config_entry.non_implemented_devices.append(device)

    # Initialise a listener for config flow options changes.
    cancel_update_listener = config_entry.async_on_unload(
        config_entry.add_update_listener(_async_update_listener)
    )

    coordinator = IotDeviceCoordinator(hass, config_entry, aws_iot)
    await coordinator.async_config_entry_first_refresh()
    config_entry.runtime_data = RuntimeData(coordinator, cancel_update_listener)

    if not aws_iot.use_fakes:
        # Cancelled by Home Assistant when the entry unloads.
        config_entry.async_create_background_task(
            hass,
            ShadowPush(hass, aws_iot, coordinator).async_run(),
            f"{DOMAIN} live updates",
        )

    await hass.config_entries.async_forward_entry_setups(config_entry, _PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: New_NameConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: New_NameConfigEntry) -> bool:
    """Remove a config entry."""
    for device in entry.devices:
        await delete_device_stored_file(hass, device.device_id)
    await delete_internal_settings_file(hass)
    await delete_session_storage_file(hass)

async def _async_update_listener(hass: HomeAssistant, config_entry: ConfigEntry):
    """Handle config options update.

    Reload the integration when the options change.
    Called from our listener created above.
    """
    configData = convertToConfigData(config_entry)

    if configData.verbose_setup_logging:
        _LOGGER.info(
            "Setup._async_update_listener %s",
            sanitizeConfigData(configData),
        )
    await hass.config_entries.async_reload(config_entry.entry_id)

async def internal_settings_setup(hass: HomeAssistant):
    need_save = False
    stored_data = await get_internal_settings(hass)
    if stored_data is None:
        stored_data = {}
        need_save = True

    stored_data, need_save = safe_set_value(stored_data, "fake.use_fake_data", False, overwrite_if_exists=False)
    stored_data, need_save = safe_set_value(stored_data, "fake.data", {}, overwrite_if_exists=False)    
    if need_save:
        await set_internal_settings(hass, stored_data)
    return stored_data


"""
{
  "version": 1,
  "minor_version": 1,
  "key": "tcl_home_unofficial.internal_settings_storage",
  "data": {
    "fake": {
      "use_fake_data": false,
      "data": {}
    }
  }
}
"""