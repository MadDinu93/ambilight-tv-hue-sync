"""Blocking helpers for the Philips TV (JointSpace) and the Hue bridge (CLIP v2).

All functions here do network I/O and must run in the executor.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import string
import warnings

import requests
from requests.auth import HTTPDigestAuth

from . import hue_http
from .tv import Tv

warnings.filterwarnings("ignore", message="Unverified HTTPS request")

# Shared secret every JointSpace v6 client uses to sign the pairing PIN (published in the Philips app).
_PAIR_SECRET = base64.b64decode(
    "ZmVay1EQVFOaZhwQ4Kv81ypLAZNczV9sG4KkseXWn1NEk6cXmPKO/MCa9sryslvLCFMnNe4Z4CPXzToowvhHvA=="
)


class ApiError(Exception):
    """Raised when the TV or bridge rejects a request."""


class PairingBusy(ApiError):
    """The TV still shows the PIN of an earlier request and gives no other one."""


def _device(dev_id: str) -> dict:
    return {
        "device_name": "Home Assistant Ambilight TV + Hue Sync",
        "device_os": "Linux",
        "app_name": "ambilight_hue_stream",
        "type": "native",
        "app_id": "app.ambilight_hue_stream",
        "id": dev_id,
    }


def _answer(response: requests.Response) -> tuple[dict, str]:
    """What the TV says about the pairing, and that in a few words. Those have no key, PIN or id in them."""
    try:
        data = response.json()
    except ValueError:
        data = None
    data = data if isinstance(data, dict) else {}
    return data, f"HTTP {response.status_code}, {re.sub(r'[^A-Za-z_]', '', str(data.get('error_id') or ''))[:40] or 'no reason given'}"


def tv_pair_request(tv: Tv) -> dict:
    dev_id = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
    r, said = _answer(requests.post(
        tv.url("pair/request"),
        json={"scope": ["read", "write", "control"], "device": _device(dev_id)},
        verify=False,
        timeout=10,
    ))
    if r.get("error_id") == "CONCURRENT_PAIRING":
        raise PairingBusy(f"pair request failed: {said}")
    if r.get("error_id") != "SUCCESS" or not r.get("auth_key") or "timestamp" not in r:
        raise ApiError(f"pair request failed: {said}")
    return {"id": dev_id, "auth_key": r["auth_key"], "timestamp": r["timestamp"]}


def tv_pair_grant(tv: Tv, pairing: dict, pin: str) -> tuple[str, str]:
    # The raw digest and "auth_appId", as Home Assistant's own Philips TV integration sends them: a Google TV also
    # accepted the hex digest and "auth_AppId", but Titan OS TVs are only known to work with this.
    sig = base64.b64encode(
        hmac.new(_PAIR_SECRET, f"{pairing['timestamp']}{pin}".encode(), hashlib.sha1).digest()
    ).decode()
    body = {
        "auth": {"auth_appId": "1", "pin": pin, "auth_timestamp": pairing["timestamp"], "auth_signature": sig},
        "device": _device(pairing["id"]),
    }
    r, said = _answer(requests.post(
        tv.url("pair/grant"),
        json=body,
        verify=False,
        timeout=10,
        auth=HTTPDigestAuth(pairing["id"], pairing["auth_key"]),
    ))
    if r.get("error_id") != "SUCCESS":
        raise ApiError(f"pair grant failed: {said}")
    return pairing["id"], pairing["auth_key"]


def hue_register(host: str, fingerprint: str | None = None) -> dict | None:
    """Create an app key with an entertainment client key. None = link button not pressed."""
    r = hue_http.session(None, fingerprint).post(
        f"https://{host}/api",
        json={"devicetype": "ambilight_hue_stream#homeassistant", "generateclientkey": True},
        timeout=10,
    ).json()
    if r and "success" in r[0]:
        user = r[0]["success"]["username"]
        appid = hue_http.session(user, fingerprint).get(f"https://{host}/auth/v1", timeout=10).headers.get(
            "hue-application-id"
        )
        if not appid:
            raise ApiError("bridge did not return hue-application-id")
        return {"username": user, "clientkey": r[0]["success"]["clientkey"], "appid": appid}
    if r and r[0].get("error", {}).get("type") == 101:
        return None
    raise ApiError(f"bridge registration failed: {r}")


def hue_entertainment_areas(host: str, user: str, fingerprint: str | None = None) -> dict[str, str]:
    r = hue_http.session(user, fingerprint).get(
        f"https://{host}/clip/v2/resource/entertainment_configuration", timeout=10
    )
    if r.status_code != 200:
        raise ApiError(f"could not read the entertainment areas: {r.status_code}")
    try:
        return {c["id"]: c["metadata"]["name"] for c in r.json()["data"]}
    except (KeyError, TypeError) as exc:
        raise ApiError(f"unexpected answer about the entertainment areas: {exc!r}") from exc
