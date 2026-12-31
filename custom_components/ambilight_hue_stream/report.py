"""The report a user can send about their TV. It is only shown; nothing leaves Home Assistant by itself.

Every line is put together here from known values, so that no address, key, PIN, serial number or name can slip in.
Always English: it is what the developer and other users read.
"""

from __future__ import annotations

import re
from typing import Any

import requests

from .const import AUTO_OFF, CONF_ADB, OPT_AUTO, TV_MENU_CATEGORIES, TV_MENU_STYLE, TV_MENU_VIDEO_STYLE, TV_VIDEO_STYLES
from .tv import Tv

# A model number of Philips, such as 55OLED806 or 55PUS8108/12.
MODEL = re.compile(r"(?<![A-Za-z0-9])\d{2}(?:[MO]LED|P[A-Z]{2})\d{3,4}[A-Z]?(?:/\d{2})?(?![A-Za-z0-9])")
NO_MODEL = "not told by the TV"
# What may identify somebody in an error text: whole links, addresses, and long codes (keys, ids, serial numbers).
PRIVATE = re.compile(r"\S*://\S*|\b\d{1,3}(?:\.\d{1,3}){3}\b|\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b|host='[^']*'|/\S+|\b[\w-]{16,}\b")
PRESET_KEYS = (
    "source", "zone_mode", "smoothing_mode", "smoothing_color", "smoothing_brightness", "spread", "gain", "curve", "saturation",
    "brightness", "min_brightness", "dark_content", "native_delay",
)


def plain(text: Any) -> str:
    """Text that came from the TV or the bridge, limited to what a system name, a version or a mode needs."""
    return re.sub(r"[^A-Za-z0-9_. -]", "", str(text or ""))[:40] or "?"


def model_of(*texts: str | None) -> str:
    """The model number in one of these names, which may also hold a name somebody gave to the TV."""
    for text in texts:
        if found := MODEL.search(text or ""):
            return found[0]
    return NO_MODEL


def short(tv: Tv, system: dict | None, tv_name: str | None, version: str) -> dict[str, str | None]:
    """For a TV on which everything works: its model (None when it does not tell), its system and the version used."""
    system = system or {}
    model = model_of(system.get("model"), system.get("name"), tv_name)
    platform = plain(system.get("platform") or tv.platform)
    android = system.get("android", not tv.experimental)
    return {
        "model": None if model == NO_MODEL else model,
        "system": platform if not android else "Google TV / Android TV" + (f" ({platform})" if platform != "?" else ""),
        "version": version,
    }


def read_details(tv: Tv) -> dict[str, str]:
    """What the TV says about its power and Ambilight mode; the HTTP status where it does not."""
    out = {}
    with tv.session() as http:
        for name, path, keys in (
            ("power", "powerstate", ("powerstate",)),
            ("ambilight", "ambilight/power", ("power",)),
            ("mode", "ambilight/mode", ("current",)),
            ("style", "ambilight/currentconfiguration", ("styleName", "menuSetting")),
        ):
            try:
                response = http.get(tv.url(path), timeout=2)
                if response.status_code != 200:
                    out[name] = f"HTTP {response.status_code}"
                    continue
                data = response.json()
                out[name] = " ".join(plain(data[k]) for k in keys if data.get(k)) or "?"
            except requests.RequestException:
                out[name] = "no answer"
            except (ValueError, AttributeError, TypeError):
                out[name] = "unusable answer"
        out["menu"] = _menu(tv, http)
    return out


def _menu(tv: Tv, http: requests.Session) -> str:
    """The Ambilight style chosen in the TV's settings. Some Google TVs always say "OFF" everywhere else."""
    nodes = [{"nodeid": n} for n in (TV_MENU_STYLE, TV_MENU_VIDEO_STYLE)]
    try:
        response = http.post(tv.url("menuitems/settings/current"), json={"nodes": nodes}, timeout=3)
        if response.status_code != 200:
            return f"HTTP {response.status_code}"
        data = {v["value"]["Nodeid"]: v["value"].get("data") or {} for v in response.json()["values"]}
        category = TV_MENU_CATEGORIES.get(data[TV_MENU_STYLE].get("activenode_id"), "unknown")
        style = data.get(TV_MENU_VIDEO_STYLE, {}).get("selected_item")
        return f"video {TV_VIDEO_STYLES.get(style, {}).get('name', 'unknown')}" if category == "video" else category
    except requests.JSONDecodeError:
        return "unusable answer"
    except requests.RequestException:
        return "no answer"
    except (ValueError, KeyError, TypeError, AttributeError):
        return "unusable answer"


def _source(c: dict[str, Any]) -> str:
    if c["status"] == "no_answer":
        return "no answer"
    if c["status"] in ("refused", "missing"):
        return f"{c['status']} (HTTP {c['http']})"
    pixels = f"{c['pixels']} pixels (left {c['sides'][0]}, top {c['sides'][1]}, right {c['sides'][2]}, bottom {c['sides'][3]})"
    speed = f", {c['per_s']}/s possible, {c['ms']} ms" if "ms" in c else ""
    if c["status"] == "black":
        return f"only zeros, {pixels}{speed}"
    changing = f"changing {c['new_per_s']} times/s" if c["changing"] else "not changing"
    what = "RANDOM VALUES" if c["status"] == "noise" else "colors"
    return f"{what}, {pixels}, highest value {c['max']}, average {c['average']}, {changing}{speed}"


def _times(s: dict[str, Any]) -> str:
    if not s.get("received"):
        return "no answer"
    return f"{s['median']} ms, 95% within {s['p95']} ms, longest {s['max']} ms, {s['loss_pct']}% lost"


def _error(text: str | None) -> str:
    return PRIVATE.sub("...", text)[:200] if text else "none"


def sources(tv: Tv, system: dict | None, tv_name: str | None, versions: tuple[str, str], result: dict[str, Any]) -> str:
    """The result of the longer test of the color lists (see colortest.py)."""
    system = system or {}
    return "\n".join([
        f"Ambilight TV + Hue Sync {versions[0]}, Home Assistant {versions[1]}",
        f"Model: {model_of(system.get('model'), system.get('name'), tv_name)}",
        f"System: {plain(system.get('platform') or tv.platform)}, API {plain(system.get('api'))}, software {plain(system.get('software'))}",
        "",
        "[Color sources]",
        *result["lines"],
        "",
        "[Ambilight]",
        *result["about"],
        "",
        "[First answers: left|top|right|bottom, two hex digits each for red, green and blue]",
        *result["raw"],
    ])


def build(
    *, tv: Tv, system: dict | None, details: dict[str, str], bridge: dict | None, test: dict[str, Any], preset: dict[str, Any],
    status: dict[str, Any], entry: dict[str, Any], options: dict[str, Any], tv_name: str | None, versions: tuple[str, str],
) -> str:
    """`test` is a connection test with colors, `status` the manager's, `entry` and `options` those of the config entry."""
    system = system or {}
    if not status["running"]:
        sync = "stopped"
    elif stats := status["stats"]:
        sync = f"running, {stats['tv_reads_per_s']} reads/s, {stats['tv_read_median_ms']} ms"
    else:
        sync = "running"
    ping = test["tv_ping"]
    lines = [
        f"Ambilight TV + Hue Sync {versions[0]}, Home Assistant {versions[1]}",
        "",
        "[TV]",
        f"Model: {model_of(system.get('model'), system.get('name'), tv_name)}",
        f"System: {plain(system.get('platform') or tv.platform)}, API {plain(system.get('api'))}",
        f"Method: {tv.scheme}, port {tv.port}, version {tv.version}, {'paired with PIN' if tv.user else 'no PIN'}",
        f"Support: {'experimental' if tv.experimental else 'regular'}",
        f"Power: {details['power']}",
        f"Ambilight: {details['ambilight']}, mode {details['mode']}, style {details['style']}, in the TV's menu: {details['menu']}",
        "",
        "[Colors]",
        *(f"{source.capitalize()}: {_source(c)}" for source, c in test["colors"].items()),
        f"In use: {tv.source}",
        "",
        "[Connection]",
        f"Result: {test['rating']}",
        f"TV {'ping' if ping.get('method') == 'icmp' else 'connect'}: {_times(ping)}",
        f"TV colors: {_times(test['tv_read'])}",
        f"Hue bridge: {_times(test['bridge'])}",
        "",
        "[Sync]",
        f"State: {sync}",
        f"Last error: {_error(status['error'])}",
        f"Settings: {', '.join(f'{k} {preset[k]}' for k in PRESET_KEYS if k in preset)}",
        f"Lights: Hue channels {len(status['hue_channels'])}, other lights {len(preset.get('extra_lights') or [])}",
        f"Hue bridge: {plain((bridge or {}).get('model'))}, API {plain((bridge or {}).get('api'))}",
        f"Automatic start: {options.get(OPT_AUTO, AUTO_OFF)}, TV source sensor: {'on' if entry.get(CONF_ADB, True) else 'off'}",
    ]
    return "\n".join(lines)
