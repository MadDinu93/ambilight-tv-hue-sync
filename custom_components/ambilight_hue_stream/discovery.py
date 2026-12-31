"""Find compatible Philips Ambilight TVs and Hue bridges on the local network (used by the config flow).

Candidates come from mDNS, then each one is probed with a request that needs no authentication:
* TV: `/6/system` (JointSpace) with HTTPS on port 1926, then HTTP on port 1925 with older versions of the interface.
  Compatible = it offers its Ambilight colors, after pairing with a PIN or without.
* Hue bridge: `/api/config`. Compatible = a v2 bridge (BSB002 / BSB003).
Everything is local; nothing is sent to the internet.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import warnings
from typing import Any

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from urllib3.exceptions import InsecureRequestWarning, NewConnectionError

from . import hue_http
from .api import PAIR_SECRET
from .tv import Tv, unauthorized

_LOGGER = logging.getLogger(__name__)

# Philips Android / Google TVs show up as Google Cast and Android TV Remote devices; the philipstv_* names are what
# other Philips platforms advertise. Every candidate is verified with a JointSpace request, so extra types are harmless.
TV_SERVICES = (
    "_googlecast._tcp.local.",
    "_androidtvremote2._tcp.local.",
    "_philipstv_s_rpc._tcp.local.",
    "_philipstv_rpc._tcp.local.",
    "_philipstv_h_rpc._tcp.local.",
)
HUE_SERVICE = "_hue._tcp.local."
HUE_V2_MODELS = ("BSB002", "BSB003")
PROBE_TIMEOUT = 2.5
# Where a TV may answer, most likely first: (scheme, port, versions of the interface). The first Android TVs have version 5.
TV_INTERFACES = (("https", 1926, (6, 5)), ("http", 1925, (6, 5, 1)))


# ---------------------------------------------------------------------------------------- mDNS
def _ipv4(addresses: list[str]) -> list[str]:
    out = []
    for a in addresses:
        try:
            if ipaddress.ip_address(a).version == 4 and not ipaddress.ip_address(a).is_loopback:
                out.append(a)
        except ValueError:
            continue
    return out


async def browse(azc: Any, types: tuple[str, ...], wait: float = 3.0) -> list[dict]:
    """Collect mDNS services of the given types for `wait` seconds. `azc` is an AsyncZeroconf instance."""
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

    found: dict[tuple[str, str], None] = {}

    def handler(zeroconf, service_type, name, state_change):  # noqa: ANN001 - zeroconf callback signature
        if state_change is ServiceStateChange.Added:
            found[(service_type, name)] = None

    browser = AsyncServiceBrowser(azc.zeroconf, list(types), handlers=[handler])
    try:
        await asyncio.sleep(wait)
        out = []
        for stype, name in list(found):
            info = AsyncServiceInfo(stype, name)
            if not await info.async_request(azc.zeroconf, 2000):
                continue
            props = {
                (k.decode(errors="replace") if isinstance(k, bytes) else str(k)): (v.decode(errors="replace") if isinstance(v, bytes) else v)
                for k, v in (info.properties or {}).items()
            }
            out.append({"type": stype, "name": name, "addresses": _ipv4(info.parsed_addresses()), "port": info.port, "props": props})
        return out
    finally:
        await browser.async_cancel()


# ----------------------------------------------------------------------------------------- probes
def get(url: str) -> requests.Response:
    with warnings.catch_warnings():  # the TV uses a self-signed certificate
        warnings.simplefilter("ignore", InsecureRequestWarning)
        return requests.get(url, verify=False, timeout=PROBE_TIMEOUT)


def _nobody_there(exc: requests.RequestException) -> bool:
    """Whether the port itself is closed, so that another path on it would not answer either."""
    reason = getattr(exc.args[0], "reason", None) if exc.args else None
    return isinstance(exc, requests.ConnectTimeout) or isinstance(reason, NewConnectionError)


def _android(data: dict, featuring: dict) -> bool:
    """Android and Google TVs start apps with an "intent", the others have a "browser". Those before 2019 (55PUS7181,
    55PUS7600) do not tell the name of their system."""
    if str(data.get("os_type") or "").lower().startswith(("msaf", "android")):
        return True
    return "intent" in str((featuring.get("jsonfeatures") or {}).get("activities"))


def _decrypted(value: Any) -> str:
    """A field of `/system` that newer TVs encrypt (AES-CBC, the first block is the IV) with the key also used for pairing."""
    try:
        raw = base64.b64decode(value or "")  # ends with a line break on a Google TV
        decryptor = Cipher(algorithms.AES(PAIR_SECRET[:16]), modes.CBC(raw[:16])).decryptor()
        text = decryptor.update(raw[16:]) + decryptor.finalize()
        text = text[: -text[-1]].decode("ascii")
    except (ValueError, TypeError, IndexError):  # not encrypted like this
        return ""
    return text if text.isprintable() and len(text) <= 40 else ""


def system_of(data: Any) -> dict[str, str] | None:
    """The useful part of the answer to `/system`, or None when it is not from a Philips TV."""
    if not isinstance(data, dict):
        return None
    api = data.get("api_version")
    if not isinstance(api, dict):
        if not any(k in data for k in ("menulanguage", "softwareversion", "softwareversion_encrypted")):
            return None
        api = {}  # the first versions of the interface do not tell
    featuring = data.get("featuring") if isinstance(data.get("featuring"), dict) else {}
    return {
        "name": str(data.get("name") or ""),
        "model": str(data.get("model") or "") or _decrypted(data.get("model_encrypted")),
        "software": str(data.get("softwareversion") or "") or _decrypted(data.get("softwareversion_encrypted")),
        # Google TVs tell their system at the top ("MSAF_2019_P"), Titan OS among the features ("Linux").
        "platform": str(data.get("os_type") or (featuring.get("systemfeatures") or {}).get("os_type") or ""),
        "android": _android(data, featuring),
        "pairing": str((featuring.get("systemfeatures") or {}).get("pairing_type") or ""),
        "api": f"{api.get('Major') or 0}.{api.get('Minor') or 0}" if api else "",
        "ambilight": any(str(x).lower() == "ambilight" for x in (featuring.get("jsonfeatures") or {}).get("ambilight") or []),
    }


def read_system(tv: Tv) -> dict | None:
    """The system info of a TV that is set up. None when it does not answer."""
    try:
        return system_of(get(tv.url("system")).json())
    except (requests.RequestException, ValueError):
        return None


def _colors_access(tv: Tv) -> str:
    """How a TV reacts when it is asked for its colors without a pairing: "open", "pin" or "none"."""
    try:
        response = get(tv.url("ambilight/measured"))
        if unauthorized(response):
            return "pin"
        return "open" if response.status_code == 200 and isinstance(response.json().get("layer1"), dict) else "none"
    except (requests.RequestException, ValueError, AttributeError):
        return "none"


def probe_tv(host: str) -> dict | None:
    """Find out how a TV can be asked for its colors. None when nothing at this address is a Philips JointSpace TV."""
    refused = None
    for scheme, port, versions in TV_INTERFACES:
        for version in versions:
            tv = Tv(host, scheme=scheme, port=port, version=version)
            try:
                system = system_of(get(tv.url("system")).json())
            except requests.JSONDecodeError:
                continue
            except requests.RequestException as exc:
                if _nobody_there(exc):
                    break
                continue
            except ValueError:
                continue
            if not system:
                continue
            access = _colors_access(tv)
            if scheme == "https":
                # The TV may be too busy (or asleep) to answer the second question; then its own list of features counts.
                old = system["api"] and int(system["api"].split(".")[0]) < 6
                ok = access == "open" or (system["ambilight"] and (not old or access == "pin"))
                reason = "" if ok else f"JointSpace API {system['api']} is older than 6" if old else "does not report Ambilight"
            else:
                ok = access != "none"
                reason = "" if ok else "does not offer its Ambilight colors to other devices"
            tv.platform = system["platform"][:40]
            tv.experimental = scheme != "https" or version != 6 or not system["android"]
            info = {
                "host": host,
                "name": system["name"],
                "model": system["model"],
                "platform": tv.platform,
                "api": system["api"] or str(version),
                "compatible": ok,
                "reason": reason,
                "needs_pin": access != "open",
                "experimental": tv.experimental,
                # Nothing to remember for a Google TV: it is what every entry without this uses.
                "tv_api": tv.saved() if tv.experimental else {},
            }
            if ok:
                return info
            refused = refused or info
    return refused


def _bridge_config(host: str) -> Any:
    """The answer to `/api/config`, or None. Nothing secret is sent, so any certificate will do here."""
    try:
        # HTTPS first: the Bridge Pro redirects HTTP to it, and its certificate is not signed by a public CA.
        fingerprint = hue_http.fetch_fingerprint(host, timeout=PROBE_TIMEOUT)
        with hue_http.session(fingerprint=fingerprint) as http:
            response = http.get(f"https://{host}/api/config", timeout=PROBE_TIMEOUT, allow_redirects=False)
            response.raise_for_status()
            return response.json()
    except (OSError, requests.RequestException, ValueError) as exc:
        _LOGGER.debug("no Hue bridge config over HTTPS from %s: %s", host, exc)
    try:  # a v1 bridge has HTTP only; it is not supported, but the setup can say why
        return requests.get(f"http://{host}/api/config", timeout=PROBE_TIMEOUT, allow_redirects=False).json()
    except (requests.RequestException, ValueError):
        return None


def probe_bridge(host: str) -> dict | None:
    """Ask a host for its (unauthenticated) Hue bridge config. None when it is not a Hue bridge."""
    data = _bridge_config(host)
    if not isinstance(data, dict) or not data.get("bridgeid"):
        return None
    model = str(data.get("modelid") or "")
    ok = model in HUE_V2_MODELS
    return {
        "host": host,
        "name": data.get("name") or "Hue bridge",
        "bridge_id": str(data["bridgeid"]).upper(),
        "model": model,
        "api": str(data.get("apiversion") or ""),
        "compatible": ok,
        "reason": "" if ok else f"model {model or 'unknown'} is not a Hue Bridge v2",
    }


# ------------------------------------------------------------------------------------- discovery
async def _run(hass: Any, fn, *args):
    if hass is not None:
        return await hass.async_add_executor_job(fn, *args)
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


def _tv_hosts(services: list[dict]) -> dict[str, dict]:
    """Address -> service of everything that may be a Philips TV."""
    hosts: dict[str, dict] = {}
    for s in services:
        if s["type"] not in TV_SERVICES:
            continue
        if s["type"] == "_googlecast._tcp.local." and "philips" not in str(s["props"].get("md", "")).lower():
            continue  # other Cast devices are not TVs of ours
        for ip in s["addresses"]:
            hosts.setdefault(ip, s)
    return hosts


# ------------------------------------------------------------------------- a TV with a new IP address
def knows_pairing(tv: Tv, host: str) -> bool | None:
    """Whether the TV at `host` is this one: only the TV we were paired with accepts our user and password.

    The password itself is not sent (digest). A device that lets anybody in proves nothing, so it has to refuse the
    request without the password first. None: nothing useful answers there.
    """
    moved = Tv(host, tv.user, tv.password, scheme=tv.scheme, port=tv.port, version=tv.version)
    try:
        with moved.session() as http, warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            response = http.get(moved.url("ambilight/measured"), timeout=PROBE_TIMEOUT)
    except requests.RequestException:
        return None
    if response.status_code == 401:
        return False
    return True if response.status_code == 200 and any(r.status_code == 401 for r in response.history) else None


async def async_find_tv(hass: Any, azc: Any, tv: Tv, skip: set[str]) -> tuple[str | None, set[str]]:
    """Look for a TV that is no longer at its address: (its new address or None, addresses of other TVs)."""
    others: set[str] = set()
    for ip in _tv_hosts(await browse(azc, TV_SERVICES)):
        if ip == tv.host or ip in skip:
            continue
        known = await _run(hass, knows_pairing, tv, ip)
        if known:
            return ip, others
        if known is False:
            others.add(ip)
    return None, others


async def async_discover(hass: Any, azc: Any, wait: float = 3.0) -> dict[str, list[dict]]:
    """Return {"tvs": [...], "bridges": [...]}, each sorted compatible first. Never raises."""
    try:
        services = await browse(azc, TV_SERVICES + (HUE_SERVICE,), wait)
    except Exception as exc:  # noqa: BLE001 - discovery is a convenience, manual entry must always work
        _LOGGER.debug("mDNS browse failed: %s", exc)
        services = []
    tv_hosts = _tv_hosts(services)
    bridge_hosts: dict[str, dict] = {}
    for s in services:
        if s["type"] == HUE_SERVICE:
            for ip in s["addresses"]:
                bridge_hosts.setdefault(ip, s)

    tv_results = await asyncio.gather(*[_run(hass, probe_tv, ip) for ip in tv_hosts], return_exceptions=True)
    br_results = await asyncio.gather(*[_run(hass, probe_bridge, ip) for ip in bridge_hosts], return_exceptions=True)
    tvs = []
    for ip, res in zip(tv_hosts, tv_results):
        if isinstance(res, dict):
            cast = tv_hosts[ip]["props"]
            # Prefer the friendly names the TV advertises over JointSpace's generic one.
            res["name"] = cast.get("fn") or res["name"] or "Philips TV"
            res["model"] = res["model"] or cast.get("md") or ""
            tvs.append(res)
    bridges = [r for r in br_results if isinstance(r, dict)]
    key = lambda d: (not d["compatible"], d["name"].lower(), d["host"])  # noqa: E731
    return {"tvs": sorted(tvs, key=key), "bridges": sorted(bridges, key=key)}


# ----------------------------------------------------------------------------- presentation
def _cell(text: str) -> str:
    return str(text).replace("|", "/").replace("\n", " ").strip() or "-"


def tv_label(d: dict) -> str:
    return " · ".join(p for p in (d["name"], d["model"], d["host"]) if p)


def bridge_label(d: dict) -> str:
    return " · ".join(p for p in (d["name"], d["model"], d["host"]) if p)


def tv_table(tvs: list[dict]) -> str:
    if not tvs:
        return "_No TV found. Make sure it is switched on and on the same network, or enter its address below._"
    rows = ["| Name | Address | Details | Status |", "|---|---|---|---|"]
    for d in tvs:
        details = " ".join(x for x in (d["model"], f"API {d['api']}", d["platform"]) if x)
        status = "Compatible" if d["compatible"] else f"Not supported: {d['reason']}"
        if d["compatible"] and d.get("experimental"):
            status = "Compatible (experimental)"
        rows.append(f"| {_cell(d['name'])} | {_cell(d['host'])} | {_cell(details)} | {_cell(status)} |")
    return "\n".join(rows)


def bridge_table(bridges: list[dict]) -> str:
    if not bridges:
        return "_No Hue bridge found. Enter its address below._"
    rows = ["| Name | Address | Details | Status |", "|---|---|---|---|"]
    for d in bridges:
        details = " ".join(x for x in (d["model"], f"API {d['api']}" if d["api"] else "", d["bridge_id"][-6:]) if x)
        status = "Compatible" if d["compatible"] else f"Not supported: {d['reason']}"
        rows.append(f"| {_cell(d['name'])} | {_cell(d['host'])} | {_cell(details)} | {_cell(status)} |")
    return "\n".join(rows)
