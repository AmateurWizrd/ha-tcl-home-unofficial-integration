"""."""

import datetime
from functools import partial
import json
import logging

import boto3
import boto3.session
from botocore.exceptions import BotoCoreError, ClientError
import httpx

from homeassistant.core import HomeAssistant

from .config_entry import New_NameConfigEntry
from .data_storage import safe_get_value, safe_set_value, set_stored_data
from .session_manager import SessionManager
from .tcl import (
    ElectricitySummary,
    GetThingsResponse, 
    TclApiError,
    get_electricity_summary,
    get_things,
    get_day_for_data
)
from .fakes_for_debug import aws_iot_get_all_things, aws_iot_get_thing

_LOGGER = logging.getLogger(__name__)

# Errors that mean the TCL or AWS cloud did not answer usefully right now.
CLOUD_ERRORS = (TclApiError, httpx.HTTPError, BotoCoreError, ClientError)


def getTopic(device_id: str) -> str:
    """Get the topic for the device."""
    return f"$aws/things/{device_id}/shadow/update"


class AwsIot:
    """Class to handle AWS IoT operations."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: New_NameConfigEntry | None = None,
        use_fakes: bool = False,
    ) -> None:
        """Initialize the AWS IoT client."""
        self.hass = hass
        self.session_manager = SessionManager(hass=hass, config_entry=config_entry)
        self.client = None
        self.use_fakes = use_fakes

    async def async_setup_client(self) -> None:
        aws_region = await self.session_manager.get_aws_region()
        awsCred = await self.session_manager.async_aws_credentials()

        boto3Session = boto3.session.Session(
            region_name=aws_region,
            aws_access_key_id=awsCred.Credentials.access_key_id,
            aws_secret_access_key=awsCred.Credentials.secret_key,
            aws_session_token=awsCred.Credentials.session_token,
        )

        self.client = await self.hass.async_add_executor_job(
            partial(boto3Session.client, service_name="iot-data")
        )
        # self.client = boto3Session.client(service_name="iot-data")

    async def async_init(self) -> None:
        await self.session_manager.async_load()
        await self.async_setup_client()

    def get_session_manager(self) -> SessionManager:
        return self.session_manager

    async def get_all_things(self) -> GetThingsResponse:
        if self.session_manager.is_verbose_device_logging():
            _LOGGER.info("AwsIot.get_all_things")
        if self.use_fakes:
            _LOGGER.warning("AwsIot.get_all_things.FAKES_ENABLED")
            fake_things = await aws_iot_get_all_things(self.hass)
            return fake_things
        authResult = await self.session_manager.async_get_auth_data()
        refreshTokensResult = await self.session_manager.async_refresh_tokens()
        saas_token = refreshTokensResult.data.saas_token

        clud_urls = await self.session_manager.async_aws_cloud_urls()

        things = await get_things(
            hass=self.hass,
            device_url=clud_urls.data.device_url,
            saas_token=saas_token,
            country_abbr=authResult.user.country_abbr,
            verbose_logging=self.session_manager.is_verbose_device_logging(),
        )

        return things
    
    async def async_get_electricity_summary(self, device_id: str, product_key: str) -> ElectricitySummary:
        if self.session_manager.is_verbose_device_logging():
            _LOGGER.info("AwsIot.async_get_electricity_summary")
        if self.use_fakes:
            _LOGGER.warning("AwsIot.async_get_electricity_summary.FAKES_ENABLED")
            return ElectricitySummary({"code": 10003, "message": "FAKES_ENABLED"})
        refreshTokensResult = await self.session_manager.async_refresh_tokens()
        clud_urls = await self.session_manager.async_aws_cloud_urls()

        return await get_electricity_summary(
            hass=self.hass,
            device_url=clud_urls.data.device_url,
            saas_token=refreshTokensResult.data.saas_token,
            device_id=device_id,
            product_key=product_key,
            time_zone=self.hass.config.time_zone,
            verbose_logging=self.session_manager.is_verbose_device_logging(),
        )

    async def get_extra_tcl_data(self, device_storage: dict, device_id: str, product_key: str) -> dict:
        """Today's and yesterday's energy (kWh) and work time (minutes) for the sensors."""
        energy_enabled = safe_get_value(device_storage, "non_user_config.power_consumption.enabled", False)
        work_time_enabled = safe_get_value(device_storage, "non_user_config.work_time.enabled", False)
        today = get_day_for_data()
        yesterday = get_day_for_data(-1)
        days = {}
        if energy_enabled or work_time_enabled:
            days = safe_get_value(device_storage, "non_user_config.electricity_summary.days", {})
            last_time = safe_get_value(device_storage, "non_user_config.electricity_summary.timestamp", 0)
            interval_minutes = safe_get_value(device_storage, "non_user_config.power_consumption.polling_interval_in_minutes", 60)
            now_timestamp = int(datetime.datetime.now().timestamp())
            if now_timestamp - last_time >= interval_minutes * 60:
                try:
                    summary = await self.async_get_electricity_summary(device_id, product_key)
                except CLOUD_ERRORS as err:
                    # Optional data: keep the stored values rather than making the device unavailable.
                    _LOGGER.warning("Energy and work time update failed for %s: %s", device_id, err)
                else:
                    if summary.code == 0:
                        days = {d: summary.days[d] for d in (today, yesterday) if d in summary.days}
                        stored_data, _ = safe_set_value(device_storage, "non_user_config.electricity_summary.timestamp", now_timestamp, True)
                        stored_data, _ = safe_set_value(stored_data, "non_user_config.electricity_summary.days", days, True)
                        await set_stored_data(self.hass, device_id, stored_data)
                    else:
                        _LOGGER.warning("Energy and work time update for %s refused: code=%s message=%s", device_id, summary.code, summary.message)

        def value(day: str, key: str) -> float:
            return days.get(day, {}).get(key, 0)

        return {
            "today_total_electricity": value(today, "kwh") if energy_enabled else 0,
            "yesterday_total_electricity": value(yesterday, "kwh") if energy_enabled else 0,
            # The work time sensors expect minutes.
            "today_work_time": value(today, "hours") * 60 if work_time_enabled else 0,
            "yesterday_work_time": value(yesterday, "hours") * 60 if work_time_enabled else 0,
        }

    async def execute_and_re_try_call_with_device_id(
        self,
        function,
        device_id: str,
        fromException: bool = False,
    ):
        try:
            return await self.hass.async_add_executor_job(function, device_id)
        except Exception as e:
            # re-try if the error is due to expired credentials
            if not fromException:
                self.client.close()
                await self.async_setup_client()
                return await self.execute_and_re_try_call_with_device_id(
                    function=function,
                    device_id=device_id,
                    fromException=True,
                )
            _LOGGER.error(
                "Aws_iot - Error execute_and_re_try_call_with_device_id %s: %s",
                device_id,
                e,
            )
            raise e

    async def execute_and_re_try_call_with_device_id_and_desired_state(
        self,
        function,
        device_id: str,
        desired_state: dict[str, any],
        fromException: bool = False,
    ):
        try:
            return await self.hass.async_add_executor_job(
                function, device_id, desired_state
            )
        except Exception as e:
            # re-try if the error is due to expired credentials
            if not fromException:
                self.client.close()
                await self.async_setup_client()
                return (
                    await self.execute_and_re_try_call_with_device_id_and_desired_state(
                        function=function,
                        device_id=device_id,
                        desired_state=desired_state,
                        fromException=True,
                    )
                )
            _LOGGER.error(
                "Aws_iot - Error execute_and_re_try_call_with_device_id_and_desired_state %s - %s | %s",
                device_id,
                desired_state,
                e,
            )
            raise e

    async def async_get_thing(
        self, device_id: str, fromException: bool = False
    ) -> dict:
        if self.session_manager.is_verbose_device_logging():
            _LOGGER.info("AwsIot.async_get_thing (%s)", device_id)
        if self.use_fakes:
            _LOGGER.warning("AwsIot.async_get_thing (%s) FAKES_ENABLED", device_id)
            fake_thing = await aws_iot_get_thing(self.hass, device_id)
            return fake_thing

        return await self.execute_and_re_try_call_with_device_id(
            self.get_thing, device_id, fromException
        )

    def get_thing(self, device_id: str) -> dict | None:
        """The device's shadow, or None if the cloud has none for it yet."""
        try:
            response = self.client.get_thing_shadow(thingName=device_id)
        except self.client.exceptions.ResourceNotFoundException:
            _LOGGER.warning("AwsIot.get_thing (%s): the cloud has no state for this device yet", device_id)
            return None
        payload = response["payload"].read().decode("utf-8")
        if self.session_manager.is_verbose_device_logging():
            _LOGGER.info("AwsIot.get_thing (%s): %s", device_id, payload)
        return json.loads(payload)

    async def async_set_desired_state(
        self,
        device_id: str,
        desired_state: dict[str, any],
        fromException: bool = False,
    ) -> None:
        await self.execute_and_re_try_call_with_device_id_and_desired_state(
            self.set_desired_state, device_id, desired_state, fromException
        )

    def set_desired_state(self, device_id: str, desired_state: dict[str, any]) -> None:
        if self.session_manager.is_verbose_device_logging():
            _LOGGER.info("AwsIot.set_desired_state: (%s) %s", device_id, desired_state)
        payload = json.dumps(
            {
                "state": {"desired": desired_state},
                "clientToken": f"mobile_{int(datetime.datetime.now().timestamp())}",
            }
        )
        
        if self.use_fakes:
            _LOGGER.warning("AwsIot.set_desired_state (%s) FAKES_ENABLED", device_id)
            _LOGGER.info("AwsIot.set_desired_state (%s) payload: %s", device_id, payload)
            return
        
        self.client.publish(topic=getTopic(device_id), qos=1, payload=payload)

