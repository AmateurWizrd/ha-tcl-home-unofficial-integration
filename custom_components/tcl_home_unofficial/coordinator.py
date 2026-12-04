"""."""

from datetime import timedelta  # noqa: I001
import logging
from typing import Any

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .aws_iot import AwsIot
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, PUSH_SCAN_INTERVAL
from .device import Device
from .device_types import calculateDeviceType
from .data_storage import get_stored_data
from .config_entry import ConfigData

_LOGGER = logging.getLogger(__name__)


@dataclass
class IotDeviceCoordinatorData:
    devices: list[Device]


class IotDeviceCoordinator(DataUpdateCoordinator):
    """."""

    data: IotDeviceCoordinatorData

    def __init__(
        self, hass: HomeAssistant, config_entry: ConfigEntry, aws_iot: AwsIot
    ) -> None:
        """Initialize coordinator."""

        self.hass = hass
        self.aws_iot = aws_iot
        self.poll_interval = config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        # Latest device list entry and shadow per device, so live updates can
        # rebuild a device without polling, and a slow poll cannot overwrite a
        # newer live update.
        self._tcl_things = {}
        self._shadows = {}
        self._entry = config_entry
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} ({config_entry.unique_id})",
            update_method=self.async_update_data,
            update_interval=timedelta(seconds=self.poll_interval),
        )

    def get_aws_iot(self) -> AwsIot:
        """Return the AwsIot instance."""
        return self.aws_iot

    def get_config_data(self) -> AwsIot:
        """Return the AwsIot instance."""
        return self.aws_iot.get_session_manager().get_config_data()

    async def async_update_data(self):
        """Fetch data"""

        devices = []
        try:
            tcl_things = await self.aws_iot.get_all_things()
            for tcl_thing in tcl_things.data:
                aws_thing = None
                storage = None    
                extra_tcl_data={}            
                # Unsupported devices (e.g. TVs) may have no AWS IoT shadow.
                # Keep their metadata for the NotImplemented diagnostic entity.
                if (
                    tcl_thing.is_online
                    and calculateDeviceType(tcl_thing.device_name) is not None
                ):
                    aws_thing = await self.aws_iot.async_get_thing(tcl_thing.device_id)
                    if aws_thing is not None:
                        newer = self._shadows.get(tcl_thing.device_id)
                        if newer is not None and newer.get("version", 0) > aws_thing.get("version", 0):
                            aws_thing = newer
                        self._shadows[tcl_thing.device_id] = aws_thing
                    storage = await get_stored_data(self.hass, tcl_thing.device_id)
                    extra_tcl_data=await self.aws_iot.get_extra_tcl_data(storage,tcl_thing.device_id,tcl_thing.product_key)

                self._tcl_things[tcl_thing.device_id] = tcl_thing
                d = Device(
                    tcl_thing=tcl_thing,
                    aws_thing=aws_thing,
                    device_storage=storage,
                    extra_tcl_data=extra_tcl_data
                )                
                devices.append(d)
        except Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

        # Devices offline at setup with no cloud state got no entities. Reload
        # once such a device reports, so its entities are created.
        setup_without_state = {
            d.device_id for d in self._entry.devices if not d.supported_features
        }
        if any(d.supported_features and d.device_id in setup_without_state for d in devices):
            _LOGGER.info("A device that had no state at setup now reports one; reloading")
            self.hass.config_entries.async_schedule_reload(self._entry.entry_id)

        return IotDeviceCoordinatorData(devices)

    def get_device_by_id(self, device_id: str) -> Device | None:
        """Return device by device id."""
        try:
            return [
                device for device in self.data.devices if device.device_id == device_id
            ][0]
        except IndexError:
            return None

    def set_device(self, device: Device) -> None:
        """Set device in coordinator data."""
        for i, d in enumerate(self.data.devices):
            if d.device_id == device.device_id:
                self.data.devices[i] = device
                break
        else:
            self.data.devices.append(device)

    def set_push_connected(self, connected: bool) -> None:
        """Poll rarely while live updates arrive, normally otherwise."""
        seconds = max(self.poll_interval, PUSH_SCAN_INTERVAL) if connected else self.poll_interval
        self.update_interval = timedelta(seconds=seconds)

    @callback
    def apply_shadow(self, device_id: str, aws_thing: dict) -> None:
        """Apply a live shadow update without resetting the poll timer."""
        known = self._shadows.get(device_id)
        if known is not None and known.get("version", 0) >= aws_thing.get("version", 0):
            return
        device = self.get_device_by_id(device_id)
        tcl_thing = self._tcl_things.get(device_id)
        if device is None or tcl_thing is None:
            return
        if device.has_aws_thing != "true":
            # The last poll saw the device offline; a shadow update means it is back.
            self.hass.async_create_task(self.async_request_refresh())
            return
        self._shadows[device_id] = aws_thing
        updated = Device(
            tcl_thing=tcl_thing,
            aws_thing=aws_thing,
            device_storage=device.storage,
            extra_tcl_data=device.extra_tcl_data,
        )
        self.data = IotDeviceCoordinatorData(
            [updated if d.device_id == device_id else d for d in self.data.devices]
        )
        self.async_update_listeners()
