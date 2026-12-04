"""."""
from dataclasses import dataclass
import datetime
import hashlib
import logging
import random
import string
import time

import jwt
from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client

_LOGGER = logging.getLogger(__name__)

# The TCL gateway compresses the response body with whatever encoding the request
# advertises. When brotli (or zstd) is advertised the gateway can answer with a body
# that Home Assistant's httpx has no decoder for, and the still-compressed bytes then
# fail inside response.json() - which the config flow could only report as
# "Unknown error". Asking for JSON + gzip keeps every answer decodable.
JSON_ACCEPT_HEADERS = {
    "accept": "application/json",
    "accept-encoding": "gzip",
}


class TclApiError(Exception):
    """A TCL endpoint answered with something we cannot use."""


def required_field(data: dict, key: str, context: str):
    """A field the response cannot do without; a missing one is a cloud hiccup, so setup retries."""
    value = data.get(key)
    if value is None:
        raise TclApiError(
            f"{context} returned no {key} (code={data.get('code')}, message={data.get('message')})"
        )
    return value


def parse_json_response(response, context: str) -> dict:
    """Parse a TCL response body, reporting what actually arrived when it is not JSON."""
    try:
        return response.json()
    except ValueError as err:
        # UnicodeDecodeError is a ValueError, so an undecodable (still compressed)
        # body lands here too.
        raise TclApiError(
            f"{context}: HTTP {response.status_code} body was not JSON"
            f" (content-type={response.headers.get('content-type')},"
            f" content-encoding={response.headers.get('content-encoding')}):"
            f" {response.content[:200]!r}"
        ) from err



def getValue(data: dict, keys: list[str]) -> str:
    """Get value from dictionary with fallback."""
    value = None

    for key in keys:
        if key in data:
            value = data[key]
            break

    return value

@dataclass
class DoAccountAuthResponseUser:
    def __init__(self, data: dict) -> None:
        self.country_abbr = getValue(data, ["country_abbr", "countryAbbr"])
        self.username = getValue(data, ["username"])
        self.nickname = getValue(data, ["nickname"])

    country_abbr: str
    username: str
    nickname: str


@dataclass
class DoAccountAuthResponse:
    def __init__(self, data: dict) -> None:
        self.status = getValue(data, ["status"])
        if self.status == 1:
            self.token = getValue(data, ["token"])
            self.refresh_token = getValue(data, ["refresh_token", "refreshtoken"])
            self.user = DoAccountAuthResponseUser(data["user"])

    token: str
    status: int
    refresh_token: str
    user: DoAccountAuthResponseUser


@dataclass
class RefreshTokensResponseData:
    def __init__(self, data: dict) -> None:
        self.saas_token = getValue(data, ["saas_token", "saasToken"])
        self.cognito_token = getValue(data, ["cognito_token", "cognitoToken"])
        self.cognito_id = getValue(data, ["cognito_id", "cognitoId"])
        self.mqtt_endpoint = getValue(data, ["mqtt_endpoint", "mqttEndpoint"])

    saas_token: str
    cognito_token: str
    cognito_id: str
    mqtt_endpoint: str


@dataclass
class RefreshTokensResponse:
    def __init__(self, data: dict) -> None:
        self.data = RefreshTokensResponseData(required_field(data, "data", "refresh_tokens"))
        self.code = getValue(data, ["code"])
        self.message = getValue(data, ["message"])

    code: int
    message: str
    data: RefreshTokensResponseData


@dataclass
class CloudUrlsResponseData:
    def __init__(self, data: dict) -> None:
        self.sso_region = getValue(data, ["sso_region"])
        self.cloud_region = getValue(data, ["cloud_region"])
        self.sso_url = getValue(data, ["sso_url"])
        self.cloud_url = getValue(data, ["cloud_url"])
        self.icon_resource_url = getValue(data, ["icon_resource_url"])
        self.identity_pool_id = getValue(data, ["identity_pool_id"])
        self.upload_web_url = getValue(data, ["upload_web_url"])
        self.device_url = getValue(data, ["device_url"])
        self.cloud_url_emq = getValue(data, ["cloud_url_emq"])
        self.new_struct = getValue(data, ["new_struct", "newStruct"])

    sso_region: str
    cloud_region: str
    sso_url: str
    cloud_url: str
    icon_resource_url: str
    identity_pool_id: str
    upload_web_url: str
    device_url: str
    cloud_url_emq: str
    new_struct: int


@dataclass
class CloudUrlsResponse:
    def __init__(self, data: dict) -> None:
        self.data = CloudUrlsResponseData(required_field(data, "data", "cloud_urls"))
        self.code = getValue(data, ["code"])
        self.message = getValue(data, ["message"])

    code: int
    message: str
    data: CloudUrlsResponseData


@dataclass
class GetThingsResponseData:
    def __init__(self, data: dict) -> None:
        self.device_id = getValue(data, ["device_id", "deviceId"])
        self.product_key = getValue(data, ["product_key", "productKey"])
        self.platform = getValue(data, ["platform"])
        self.nick_name = getValue(data, ["nick_name", "nickName"])
        self.device_name = getValue(data, ["device_name", "deviceName"])
        self.category = getValue(data, ["category"])
        self.firmware_version = getValue(data, ["firmware_version", "firmwareVersion"])
        self.is_online = int(getValue(data, ["is_online", "isOnline"]))
        self.room = getValue(data, ["room"])
        self.type = getValue(data, ["type"])
        self.net_type = getValue(data, ["net_type", "netType"])
        self.device_type = getValue(data, ["device_type", "deviceType"])
        if self.room is None:
            if data["labels"] and len(data["labels"]) > 0:
                for label in data["labels"]:
                    if label["labelKey"] == "room":
                        self.room = label["labelValue"]
                        break

        if self.nick_name is None and self.room is not None:
            self.nick_name = self.room

    device_id: str
    platform: str
    nick_name: str
    device_name: str
    category: str
    firmware_version: str
    is_online: int
    room: str
    type: int
    device_type: str
    net_type: int


@dataclass
class GetThingsResponse:
    def __init__(self, data: dict) -> None:
        self.code = getValue(data, ["code"])
        self.message = getValue(data, ["message"])
        if data.get("data") is None:
            # The cloud sometimes answers 200 with "data": null for a few seconds.
            raise TclApiError(
                f"get_things returned no data (code={self.code}, message={self.message})"
            )
        self.data = [GetThingsResponseData(item) for item in data["data"]]

    code: int
    message: str
    data: list[GetThingsResponseData]


@dataclass
class GetAwsCredentialsResponseCredentials:
    def __init__(self, data: dict) -> None:
        self.access_key_id = getValue(data, ["access_key_id", "AccessKeyId"])
        self.expiration = int(getValue(data, ["expiration", "Expiration"]))
        self.secret_key = getValue(data, ["secret_key", "SecretKey"])
        self.session_token = getValue(data, ["session_token", "SessionToken"])

    access_key_id: str
    expiration: int
    secret_key: str
    session_token: str


@dataclass
class GetAwsCredentialsResponse:
    def __init__(self, data: dict) -> None:
        self.Credentials = GetAwsCredentialsResponseCredentials(required_field(data, "Credentials", "aws_credentials"))
        self.identity_id = getValue(data, ["IdentityId", "identity_id"])

    identity_id: str
    Credentials: GetAwsCredentialsResponseCredentials


def _to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass
class ElectricitySummary:
    """Daily usage from the electricity statistics TCL Home 7 shows.

    days maps a local date ("2026-12-04") to {"kwh": float, "hours": float}.
    """

    def __init__(self, data: dict) -> None:
        self.code = getValue(data, ["code"])
        self.message = getValue(data, ["message"])
        self.days = {}
        payload = data.get("data")
        if not isinstance(payload, dict):
            return
        for month in payload.get("ecoDetails") or []:
            for day in month.get("dataList") or []:
                kwh = _to_float(day.get("totalElectricity"))
                if day.get("time") and kwh is not None:
                    self.days[day["time"]] = {
                        "kwh": kwh,
                        "hours": _to_float(day.get("runningHours")) or 0.0,
                    }

    code: int | str | None
    message: str | None
    days: dict[str, dict[str, float]]


async def do_account_auth(
    hass: HomeAssistant,
    username: str,
    password: str,
    login_url: str,
    verbose_logging: bool = False,
) -> DoAccountAuthResponse:
    if verbose_logging:
        _LOGGER.info("TCL-Service.do_account_auth: %s", login_url)
    pw = hashlib.md5(password.encode("utf-8")).hexdigest()

    payload = {
        "equipment": 2,
        "password": pw,
        "osType": 1,
        "username": username,
        "clientVersion": "4.8.1",
        "osVersion": "6.0",
        "deviceModel": "AndroidAndroid SDK built for x86",
        "captchaRule": 2,
        "channel": "app",
    }

    headers = {
        "th_platform": "android",
        "th_version": "4.8.1",
        "th_appbulid": "830",
        "user-agent": "Android",
        "content-type": "application/json; charset=UTF-8",
        **JSON_ACCEPT_HEADERS,
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.post(login_url, json=payload, headers=headers, timeout=15)

    if response.status_code != 200:
        _LOGGER.error(
            "TCL-Service.do_account_auth: login failed with HTTP %s: %s",
            response.status_code,
            response.text[:500],
        )
        return None

    response_obj = parse_json_response(response, "TCL-Service.do_account_auth")
    if verbose_logging:
        _LOGGER.info("TCL-Service.do_account_auth response: %s", response_obj)

    authResponse = DoAccountAuthResponse(response_obj)
    if authResponse.status == 1:
        return authResponse

    # TCL answers 200 with a status/msg pair when it refuses the credentials,
    # e.g. {"status": 3, "msg": "Username is invalid"}.
    _LOGGER.error(
        "TCL-Service.do_account_auth: TCL refused the login (status=%s, msg=%s)",
        getValue(response_obj, ["status"]),
        getValue(response_obj, ["msg", "message"]),
    )
    return None


async def get_cloud_urls(
    hass: HomeAssistant,
    cloud_urls: str,
    username: str,
    token: str,
    verbose_logging: bool = False,
) -> CloudUrlsResponse:
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_cloud_urls: %s", cloud_urls)

    payload = {"ssoId": username, "ssoToken": token}

    headers = {
        "user-agent": "Android",
        "content-type": "application/json; charset=UTF-8",
        **JSON_ACCEPT_HEADERS,
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.post(cloud_urls, json=payload, headers=headers, timeout=15)
    if response.status_code != 200:
        _LOGGER.error(
            "TCL-Service.get_cloud_urls: failed with HTTP %s: %s",
            response.status_code,
            response.text[:500],
        )
        return None

    response_obj = parse_json_response(response, "TCL-Service.get_cloud_urls")
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_cloud_urls response: %s", response_obj)

    cloudUrls = CloudUrlsResponse(response_obj)
    if cloudUrls.data.cloud_url is None:
        # Without cloud_url every later call would be built against "None/v3/...".
        raise TclApiError(
            f"TCL-Service.get_cloud_urls: no cloud_url in the response"
            f" (code={cloudUrls.code}, message={cloudUrls.message})"
        )
    return cloudUrls


async def refreshTokens(
    hass: HomeAssistant,
    refresh_tokens_url: str,
    username: str,
    accessToken: str,
    appId: str,
    verbose_logging: bool = False,
) -> RefreshTokensResponse:
    url = f"{refresh_tokens_url}/v3/auth/refresh_tokens"
    if verbose_logging:
        _LOGGER.info("TCL-Service.refreshTokens: %s", url)

    payload = {
        "userId": username,
        "ssoToken": accessToken,
        "appId": appId,
    }

    headers = {
        "user-agent": "Android",
        "content-type": "application/json; charset=UTF-8",
        **JSON_ACCEPT_HEADERS,
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.post(url, json=payload, headers=headers, timeout=15)
    if response.status_code != 200:
        _LOGGER.error(
            "TCL-Service.refreshTokens: failed with HTTP %s: %s",
            response.status_code,
            response.text[:500],
        )
        return None

    response_obj = parse_json_response(response, "TCL-Service.refreshTokens")
    if verbose_logging:
        _LOGGER.info("TCL-Service.refreshTokens response: %s", response_obj)
    return RefreshTokensResponse(response_obj)


async def get_aws_credentials(
    hass: HomeAssistant,
    aws_region: str,
    cognitoToken: str,
    verbose_logging: bool = False,
) -> GetAwsCredentialsResponse:
    url = f"https://cognito-identity.{aws_region}.amazonaws.com/"

    if verbose_logging:
        _LOGGER.info("TCL-Service.get_aws_credentials: %s", url)
    identity_pool_id = get_sub_from_jwt_token(cognitoToken)

    payload = {
        "IdentityId": identity_pool_id,
        "Logins": {"cognito-identity.amazonaws.com": cognitoToken},
    }

    headers = {
        "User-agent": "aws-sdk-android/2.22.6 Linux/6.1.23-android14-4-00257-g7e35917775b8-ab9964412 Dalvik/2.1.0/0 en_US",
        "X-Amz-Target": "AWSCognitoIdentityService.GetCredentialsForIdentity",
        "content-type": "application/x-amz-json-1.1",
        "accept-encoding": "gzip",
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.post(url, json=payload, headers=headers, timeout=15)
    if response.status_code != 200:
        _LOGGER.error(
            "TCL-Service.get_aws_credentials: failed with HTTP %s: %s",
            response.status_code,
            response.text[:500],
        )
        return None

    response_obj = parse_json_response(response, "TCL-Service.get_aws_credentials")
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_aws_credentials response: %s", response_obj)
    return GetAwsCredentialsResponse(response_obj)


async def get_things(
    hass: HomeAssistant,
    device_url: str,
    saas_token: str,
    country_abbr: str,
    verbose_logging: bool = False,
) -> GetThingsResponse:
    url = f"{device_url}/v3/user/get_things"
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_things: %s", url)
    timestamp = str(int(time.time() * 1000))
    nonce = "".join(
        random.choices(string.ascii_lowercase + string.digits, k=16)
    )  # similar to Math.random().toString(36)
    sign = calculate_md5_hash_bytes(timestamp + nonce + saas_token)

    headers = {
        "platform": "android",
        "appversion": "5.4.1",
        "thomeversion": "4.8.1",
        "accesstoken": saas_token,
        #"countrycode": country_abbr,
        "accept-language": "en",
        "timestamp": timestamp,
        "nonce": nonce,
        "sign": sign,
        "user-agent": "Android",
        "content-type": "application/json; charset=UTF-8",
        **JSON_ACCEPT_HEADERS,
    }    

    httpx_client = get_async_client(hass)

    response = await httpx_client.post(url, json={}, headers=headers, timeout=15)
    if response.status_code != 200:
        raise TclApiError(f"get_things: HTTP {response.status_code}: {response.text[:500]}")
    response_obj = parse_json_response(response, "TCL-Service.get_things")
    # _LOGGER.info("TCL-Service.get_things: %s", response_obj)
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_things response: %s", response_obj)
    return GetThingsResponse(response_obj)




async def get_electricity_summary(
    hass: HomeAssistant,
    device_url: str,
    saas_token: str,
    device_id: str,
    product_key: str,
    time_zone: str,
    verbose_logging: bool = False,
) -> ElectricitySummary:
    """Daily kWh and running hours for the last few months.

    This is the endpoint TCL Home 7 uses. The older /v3/ac/{id}/power/consumption/info
    and /v3/ac/{id}/work-time/info routes now answer code 10003 "Parameter error".
    timeType=2 returns daily rows grouped by month.
    """
    url = f"{device_url}/v1/ac/statistics/electricity/summary"
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_electricity_summary: %s", url)

    timestamp = str(int(time.time() * 1000))
    nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=16))
    sign = calculate_md5_hash_bytes(timestamp + nonce + saas_token)

    headers = {
        "platform": "android",
        "timestamp": timestamp,
        "nonce": nonce,
        "sign": sign,
        "user-agent": "Android",
        **JSON_ACCEPT_HEADERS,
        "accept-language": "en",
        "accessToken": saas_token,
        "deviceId": device_id,
        "productKey": product_key,
        "timeZone": time_zone,
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.get(url, params={"timeType": "2"}, headers=headers, timeout=15)
    if response.status_code != 200:
        raise TclApiError(
            f"get_electricity_summary: HTTP {response.status_code}: {response.text[:500]}"
        )
    response_obj = parse_json_response(response, "TCL-Service.get_electricity_summary")
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_electricity_summary response: %s", response_obj)
    return ElectricitySummary(response_obj)

@dataclass
class ConfigGetResponse:
    def __init__(self, data: dict) -> None:
        self.code = getValue(data, ["code"])
        self.message = getValue(data, ["message"])
        # Store full payload from the API under .data (no filtering)
        self.data = data.get("data", data)

    code: int | None
    message: str | None
    data: dict


async def get_config(
    hass: HomeAssistant,
    cloud_url: str,
    saas_token: str,
    country_abbr: str | None = None,
    product_key: str | None = None,
    verbose_logging: bool = False,
) -> ConfigGetResponse | None:
    """Call `/v3/config/get` and return the full response.

    Stores the entire payload under `.data` without adding convenience fields
    or aliases. Callers should access fields directly from `.data`.
    """
    url = f"{cloud_url}/v3/config/get"
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_config: %s (productKey=%s)", url, product_key)

    payload = {}
    if product_key:
        payload["productKey"] = product_key
    if country_abbr:
        payload["countryCode"] = country_abbr

    timestamp = str(int(time.time() * 1000))
    nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=16))
    sign = calculate_md5_hash_bytes(timestamp + nonce + saas_token)

    headers = {
        "platform": "android",
        "appversion": "5.4.1",
        "thomeversion": "4.8.1",
        "accesstoken": saas_token,
        "accept-language": "en",
        "timestamp": timestamp,
        "nonce": nonce,
        "sign": sign,
        "user-agent": "Android",
        "content-type": "application/json; charset=UTF-8",
        **JSON_ACCEPT_HEADERS,
    }

    httpx_client = get_async_client(hass)
    response = await httpx_client.post(url, json=payload, headers=headers, timeout=15)
    if response.status_code != 200:
        if verbose_logging:
            _LOGGER.error(
                "TCL-Service.get_config: HTTP %s - %s",
                response.status_code,
                response.text,
            )
        return None

    resp_json = parse_json_response(response, "TCL-Service.get_config")
    if verbose_logging:
        _LOGGER.info("TCL-Service.get_config response: %s", resp_json)

    return ConfigGetResponse(resp_json)


def calculate_md5_hash_bytes(input_str: str) -> str:
    try:
        digest = hashlib.md5(input_str.encode("utf-8")).digest()
        hex_chars = []
        for b in digest:
            byte_value = b & 0xFF
            if byte_value < 16:
                hex_chars.append("0")
            hex_chars.append(format(byte_value, "x"))
        return "".join(hex_chars)
    except Exception:
        _LOGGER.exception("Error calculating MD5 hash")
        return ""


def get_sub_from_jwt_token(token: str) -> str:
    try:
        decoded = jwt.decode(token, options={"verify_signature": False})
        return decoded.get("sub", "")
    except Exception as e:
        _LOGGER.error("Error decoding JWT token: %s", e)
        return ""


def check_if_jwt_expired(
    tokenName: str, jwt_token: str, exp_property_name: str
) -> bool:
    """Check if the JWT token is expired."""
    try:
        decoded = jwt.decode(jwt_token, options={"verify_signature": False})
        exp = int(decoded.get(exp_property_name, "0"))
        now = datetime.datetime.now().timestamp()

        is_expired = exp < now
        _LOGGER.debug(
            "JWT token (%s) expiration check: exp=%s, now=%s (is_expired=%s)",
            tokenName,
            exp,
            now,
            is_expired,
        )

        return is_expired
    except Exception as e:
        _LOGGER.error("Error decoding JWT token: %s", e)
        return ""


def check_if_expired(exp) -> bool:
    """Check if the given expiration time is in the past."""
    now = datetime.datetime.now().timestamp()
    is_expired = exp < now
    return is_expired

def get_day_for_data(addDays=0) -> str:    
    time=datetime.datetime.now()+ datetime.timedelta(days=addDays)    
    return time.strftime("%Y-%m-%d")