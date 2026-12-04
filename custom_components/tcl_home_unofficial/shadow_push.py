"""Live device state from AWS IoT shadow updates over MQTT.

Devices write every state change to their AWS IoT shadow, and the shadow
service publishes each change on $aws/things/<id>/shadow/update/documents.
Subscribing with the account's Cognito credentials gets those changes within
a second, so the coordinator only needs to poll for what the shadow does not
carry (online state, energy data).
"""

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import quote, urlparse
import uuid

from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
import paho.mqtt.client as mqtt

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.ssl import client_context

from .aws_iot import CLOUD_ERRORS, AwsIot
from .coordinator import IotDeviceCoordinator

_LOGGER = logging.getLogger(__name__)

RETRY_MIN_SECONDS = 10
RETRY_MAX_SECONDS = 300
# A connection that lasted this long counts as healthy and resets the retry delay.
STABLE_SECONDS = 120
KEEPALIVE_SECONDS = 300


def _documents_topic(device_id: str) -> str:
    return f"$aws/things/{device_id}/shadow/update/documents"


def _signed_path(host: str, region: str, access_key: str, secret_key: str, session_token: str) -> str:
    """Path and query of a SigV4-signed AWS IoT WebSocket URL.

    AWS IoT expects the session token after the signature, outside the signed part.
    """
    request = AWSRequest(method="GET", url=f"wss://{host}/mqtt")
    SigV4QueryAuth(Credentials(access_key, secret_key), "iotdevicegateway", region, expires=3600).add_auth(request)
    url = urlparse(request.url)
    return f"{url.path}?{url.query}&X-Amz-Security-Token={quote(session_token, safe='')}"


def _shadow_from_document(current: dict) -> dict:
    """Turn the "current" part of an update/documents message into a get-shadow response.

    The documents message has no delta, so it is computed the way AWS does it:
    desired keys whose value differs from the reported one.
    """
    state = current.get("state", {})
    reported = state.get("reported", {})
    desired = state.get("desired", {})
    shadow_state = {"reported": reported, "desired": desired}
    delta = {key: value for key, value in desired.items() if reported.get(key) != value}
    if delta:
        shadow_state["delta"] = delta
    return {"state": shadow_state, "version": current.get("version", 0)}


class ShadowPush:
    """Keeps one MQTT connection open and feeds shadow changes to the coordinator."""

    def __init__(self, hass: HomeAssistant, aws_iot: AwsIot, coordinator: IotDeviceCoordinator) -> None:
        self.hass = hass
        self.aws_iot = aws_iot
        self.coordinator = coordinator
        self._client: mqtt.Client | None = None
        self._disconnected = asyncio.Event()
        self._topics: list[tuple[str, int]] = []

    async def async_run(self) -> None:
        """Connect, and reconnect with fresh credentials whenever the connection drops."""
        delay = RETRY_MIN_SECONDS
        try:
            while True:
                started = time.monotonic()
                try:
                    await self._async_connect()
                except (*CLOUD_ERRORS, OSError) as err:
                    _LOGGER.warning("Live updates: connection failed, polling instead: %s", err)
                else:
                    await self._disconnected.wait()
                    await self._async_close()
                    self.coordinator.set_push_connected(False)
                    _LOGGER.warning("Live updates: disconnected, polling until reconnected")
                if time.monotonic() - started >= STABLE_SECONDS:
                    delay = RETRY_MIN_SECONDS
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX_SECONDS)
        finally:
            await self._async_close()

    async def _async_connect(self) -> None:
        session_manager = self.aws_iot.get_session_manager()
        credentials = (await session_manager.async_aws_credentials()).Credentials
        tokens = await session_manager.async_refresh_tokens()
        region = await session_manager.get_aws_region()
        host = urlparse(tokens.data.mqtt_endpoint).hostname

        self._topics = [
            (_documents_topic(device.device_id), 1)
            for device in self.coordinator.data.devices
            if device.is_implemented_by_integration
        ]
        self._disconnected.clear()
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"ha_{uuid.uuid4().hex[:12]}",
            transport="websockets",
            reconnect_on_failure=False,
        )
        client.ws_set_options(
            path=_signed_path(
                host,
                region,
                credentials.access_key_id,
                credentials.secret_key,
                credentials.session_token,
            )
        )
        client.tls_set_context(client_context())
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        self._client = client
        await self.hass.async_add_executor_job(client.connect, host, 443, KEEPALIVE_SECONDS)
        client.loop_start()

    async def _async_close(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        client.disconnect()
        await self.hass.async_add_executor_job(client.loop_stop)

    # The paho callbacks below run in the MQTT thread.

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        if reason_code.is_failure:
            _LOGGER.warning("Live updates: connection refused: %s", reason_code)
            self.hass.loop.call_soon_threadsafe(self._disconnected.set)
            return
        if self._topics:
            client.subscribe(self._topics)
        self.hass.loop.call_soon_threadsafe(self._async_connected)

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any) -> None:
        self.hass.loop.call_soon_threadsafe(self._disconnected.set)

    def _on_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        device_id = message.topic.split("/")[2]
        try:
            current = json.loads(message.payload)["current"]
        except (ValueError, KeyError) as err:
            _LOGGER.debug("Live updates: unreadable message for %s: %s", device_id, err)
            return
        shadow = _shadow_from_document(current)
        self.hass.loop.call_soon_threadsafe(self.coordinator.apply_shadow, device_id, shadow)

    @callback
    def _async_connected(self) -> None:
        _LOGGER.info("Live updates: connected, subscribed to %d device(s)", len(self._topics))
        self.coordinator.set_push_connected(True)
        # Catch anything that changed while there was no connection.
        self.hass.async_create_task(self.coordinator.async_request_refresh())
