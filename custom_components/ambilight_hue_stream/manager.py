"""Presets, start/stop and the non-Hue light driver for one config entry."""

from __future__ import annotations

import asyncio
import copy
import logging
import math
import re
import time

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.loader import IntegrationNotLoaded, async_get_integration, async_get_loaded_integration
from homeassistant.util.color import color_temperature_to_rgb

from .const import (
    AUTO_HDMI,
    AUTO_OFF,
    AUTO_RETRY_S,
    BLACK_OFF_S,
    CHANNEL_REFRESH_S,
    CONF_TV_HOST,
    CONF_TV_NAME,
    DARK_CONTENT_LEVELS,
    DEFAULT_ACTIVE,
    DEFAULT_PRESETS,
    DEFAULTS_VERSION,
    FINE_PLATFORMS,
    FIRST_PRESETS,
    DOMAIN,
    EXTRA_FINE_STEPS,
    EXTRA_LIGHT_DEFAULTS,
    EXTRA_LIGHT_MAX_HZ,
    EXTRA_LIGHT_OWN,
    EXTRA_SEPARATE,
    EXTRA_SMOOTHING,
    INPUT_LEAVE_HDMI_S,
    INPUT_SETTLE_S,
    MESH_MAX_HZ,
    MESH_PLATFORMS,
    NO_PAUSE_PLATFORMS,
    ONOFF_MIN_S,
    ONOFF_OFF,
    ONOFF_ON,
    ZIGBEE_PLATFORMS,
    OPT_AUTO,
    OPT_PAUSE_BRIGHTNESS,
    OPT_PAUSE_COLOR,
    OPT_PAUSE_KELVIN,
    OPT_PAUSE_MODE,
    OPT_PAUSE_PLAYERS,
    OPT_PAUSE_SATURATION,
    OPT_PRESET_PREFIX,
    PAUSE_BEFORE,
    PAUSE_COLOR,
    PAUSE_DEFAULTS,
    PAUSE_DELAY_S,
    PAUSE_DIM,
    PAUSE_WHITE,
    POWER_CHECK_S,
    POWER_MISSING_S,
    SMOOTHING_MODES,
    SOURCE_KEYS,
    STATIC_URL,
    SOURCES,
    TUNABLE_FALLBACK,
    TUNABLES,
    TV_MENU_BRIGHTNESS,
    TV_MENU_CATEGORIES,
    TV_MENU_SATURATION,
    TV_MENU_STYLE,
    TV_MENU_VIDEO_STYLE,
    TV_STYLE_DEFAULT,
    SMOOTH_EFFECT,
    TV_BACKOFF_MAX_S,
    TV_COLOR_SENSOR_S,
    TV_GONE_S,
    TV_OTHER_S,
    TV_SEARCH_S,
    TV_STYLE_POLL_S,
    TV_VIDEO_STYLES,
    TV_WAKE_S,
    ZONE_MODES,
    TV_INPUT_APP,
)

# Default presets introduced after the first release, keyed by the defaults version that added them.
_ADDED_IN = {"tv_style": 2, "native": 3}
from . import colortest, discovery, hue_http, nettest, ratetest, report
from .hue_http import HueAuthError
from .streamer import RESTORE_FADE_S, TV_SILENT, Streamer, white
from .tv import TvAuthError
from .zones import SIDES

_LOGGER = logging.getLogger(__name__)
_LIGHT_KEY = re.compile(r"[0-9a-f-]{36}:\d+")  # entertainment service id and segment of a Hue light
STORE_VERSION = 1
MAX_IMPORT = 50

COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}
MATTER_COLOR_TEMP_LIGHT, MATTER_COLOR_LIGHT = 0x010C, 0x010D  # Matter device types


def light_caps(state, white_only: bool = False) -> dict:
    """What a non-Hue light can show: full color, only a white temperature, only brightness, or just on / off.

    `white_only`: it is a tunable white light even if it lists color modes (see Manager._matter_white_only).
    """
    attrs = state.attributes if state else {}
    modes = set(attrs.get("supported_color_modes") or [])
    if white_only and "color_temp" in modes:
        modes -= COLOR_MODES
    if modes & COLOR_MODES or not modes:  # unknown (e.g. not available yet): assume color, as before
        kind = "color"
    elif "color_temp" in modes:
        kind = "color_temp"
    elif modes - {"onoff"}:
        kind = "brightness"
    else:
        kind = "onoff"
    # Lights that only take xy colors (Zigbee panels, bulbs) have a gamut narrower than sRGB: very saturated colors are
    # clipped at its edge and jump instead of fading (measured on IKEA panels: smooth up to ~85 % saturation).
    xy_only = "xy" in modes and not modes & {"rgb", "rgbw", "rgbww"}
    return {
        "kind": kind,
        "gamut_sat": 0.8 if xy_only else 1.0,
        "min_k": int(attrs.get("min_color_temp_kelvin") or 2000),
        "max_k": int(attrs.get("max_color_temp_kelvin") or 6500),
    }


def extra_command(
    caps: dict, rgb: list[float], effect: bool = False, was_on: bool = False, fine: bool = False, kelvin: int | None = None
) -> tuple[tuple, str, dict]:
    """(change key, light service, service data) that shows `rgb` (0..1, brightness applied) on such a light.

    The key only changes when the eye would notice, so that the lights are not sent a command for every frame.
    `was_on`: whether a plain on/off light is on now (it switches off at a lower level than it switches on).
    `fine`: small changes count too.
    `kelvin`: the color is a white of this temperature, which a tunable white light can show exactly.
    """
    level = max(rgb)
    bri = round(level * 255)
    kind = caps["kind"]
    if kind == "onoff":
        on = bri >= (ONOFF_OFF if was_on else ONOFF_ON)
        return (on,), "turn_on" if on else "turn_off", {}
    if kind == "color":
        color = tuple(round(v / level * 255) for v in rgb) if level > 1e-3 else (255, 255, 255)
        # a light that smooths on its own (an effect) wants fine steps
        key = (bri, tuple(c // 2 for c in color)) if effect or fine else (bri // 4, tuple(c // 8 for c in color))
        data: dict = {"rgb_color": list(color), "brightness": max(1, bri)}
    elif kind == "color_temp":
        # Cooler (bluer) colors map to a higher temperature, warmer (redder) ones to a lower temperature.
        cool = 0.5 + 0.5 * (rgb[2] - rgb[0]) / max(rgb[2] + rgb[0], 1e-3) if level > 1e-3 else 0.4
        if kelvin is None:
            kelvin = round((caps["min_k"] + cool * (caps["max_k"] - caps["min_k"])) / 50) * 50
        kelvin = min(caps["max_k"], max(caps["min_k"], kelvin))
        key = (bri // 10, kelvin // 200)  # coarse: these lights (often Zigbee) stutter on many small steps
        data = {"color_temp_kelvin": kelvin, "brightness": max(1, bri)}
    else:
        key = (bri // 10,)
        data = {"brightness": max(1, bri)}
    if bri < 3 and not effect:
        return key, "turn_off", {}
    return key, "turn_on", data  # turning off would end an effect, so such a light only gets very dim


# A color light is only sent a new command when its brightness moved by this much (of the 0-255 scale, and as a share
# of the last level) or one color channel moved by this much: smaller steps are not worth the flicker they cause.
MIN_BRI_STEP = 8
MIN_BRI_SHARE = 0.07
MIN_COLOR_STEP = 20


def _worth_sending(last: tuple, fields: dict) -> bool:
    bri, rgb = last
    if abs(fields["brightness"] - bri) >= max(MIN_BRI_STEP, MIN_BRI_SHARE * bri):
        return True
    if "rgb_color" not in fields:
        return True  # going dim before switching off: only a brightness
    return max(abs(a - b) for a, b in zip(fields["rgb_color"], rgb)) >= MIN_COLOR_STEP


COLOR_FIELDS = ("rgb_color", "color_temp_kelvin")


# A color change this big on a split light (largest channel, 0-255, or Kelvin) is a scene cut: a visible jump unless faded.
CUT_RGB = 30
CUT_KELVIN = 600
CUT_DIM = 40  # at or below this brightness a color jump is not noticeable


def _color_change(last: dict, fields: dict) -> tuple[bool, bool]:
    """(worth sending, a scene cut): how much the color in `fields` differs from what the light was last sent."""
    if "rgb_color" in fields:
        old = last.get("rgb_color")
        step = max(abs(a - b) for a, b in zip(fields["rgb_color"], old)) if old else 255
        return step >= 6, step >= CUT_RGB
    if "color_temp_kelvin" in fields:
        step = abs(fields["color_temp_kelvin"] - last.get("color_temp_kelvin", 0))
        return step >= 100, step >= CUT_KELVIN
    return False, False


def split_command(last: dict | None, fields: dict, fade: float) -> tuple[list[dict], float]:
    """The `light.turn_on` calls that show `fields` on a light that cannot fade brightness and color together, and for
    how many seconds the light must then be left alone.

    IKEA Zigbee lights run one fade at a time: a color fade stops a brightness fade, and Zigbee2MQTT therefore drops the
    brightness fade when both are in one message and cuts a running color fade short. Sent together, every update is a
    visible jump. So the color goes first, as a small step without a fade, and then the brightness with a fade.
    A big color change would be a visible jump too: it waits while the light is getting darker, is made at once on a dim
    light, and otherwise gets a fade of its own that nothing may interrupt.
    `last` is what the light was sent before (None: it may be off, so it must not light up at its old brightness).
    """
    color = {k: fields[k] for k in COLOR_FIELDS if k in fields}
    level = {"brightness": fields["brightness"], "transition": fade}
    if last is None:
        return ([level, {**color, "transition": 0}] if color else [level]), 0.0
    changed, cut = _color_change(last, fields)
    old_bri = last.get("brightness", 0)
    if cut and old_bri > CUT_DIM:
        if fields["brightness"] <= 0.75 * old_bri:
            return [level], 0.0
        color_fade = min(max(fade, 0.3), 0.5)
        return [{**color, "transition": color_fade}], color_fade + 0.1
    calls = [{**color, "transition": 0}] if changed else []
    # A color step can stop a brightness fade that is still running, so the brightness always follows it.
    if calls or abs(fields["brightness"] - old_bri) >= 2:
        calls.append(level)
    return calls, 0.0


def limit_saturation(rgb: list[float], limit: float) -> list[float]:
    """Blend a color toward white of the same brightness so that its saturation is at most `limit` (1 = unchanged)."""
    level = max(rgb)
    if limit >= 1 or level <= 1e-3:
        return rgb
    return [level * (1 - limit * (1 - v / level)) for v in rgb]


def zones_by_light(zones: dict[str, int], channels: list[dict]) -> dict[str, int]:
    """Tie zones saved per channel number to the light that has that number now: the numbers change when lights are added."""
    keys = {str(c["id"]): c.get("key") for c in channels}
    if not channels or not all(keys.values()):
        return zones
    out = {k: z for k, z in zones.items() if ":" in k}
    for number, zone in zones.items():
        if key := keys.get(number):
            out.setdefault(key, zone)
    return out


def _clean_preset(raw: dict, name_fallback: str) -> dict:
    out = {"name": str(raw.get("name") or name_fallback)[:40]}
    # Missing keys (e.g. tunables added later) come from the matching default preset.
    base = DEFAULT_PRESETS.get(name_fallback, DEFAULT_PRESETS["game"])
    for key, (lo, hi, _) in TUNABLES.items():
        try:
            out[key] = min(hi, max(lo, float(raw.get(key, base.get(key, TUNABLE_FALLBACK.get(key))))))
        except (TypeError, ValueError):
            out[key] = base.get(key, TUNABLE_FALLBACK.get(key))
    out["source"] = raw.get("source") if raw.get("source") in SOURCES else base["source"]
    out["zone_mode"] = raw.get("zone_mode") if raw.get("zone_mode") in ZONE_MODES else base.get("zone_mode", "smooth")
    out["smoothing_mode"] = (
        raw.get("smoothing_mode") if raw.get("smoothing_mode") in SMOOTHING_MODES
        else base.get("smoothing_mode", "standard")
    )
    zones = {}
    native_zones = raw.get("native_zones")
    for ch, zone in (native_zones.items() if isinstance(native_zones, dict) else ()):
        try:
            # Keyed by light (see Streamer.channels); up to 0.10.2, and until the bridge was read, by channel number.
            if 0 <= int(zone) <= 9:
                zones[ch if _LIGHT_KEY.fullmatch(str(ch)) else str(int(ch))] = int(zone)
        except (TypeError, ValueError):
            continue
    out["native_zones"] = zones
    dark = raw.get("dark_content")
    legacy = raw.get("dark_mode")
    if legacy is not None and out["source"] == "video":
        # Custom presets saved before "Dark scenes" was merged into "Ambilight on dark content":
        # their only dark-scene choice was the old setting (dark_mode is dropped on the next save).
        floor = out["min_brightness"]
        if legacy == "off":
            dark = "off"
        else:
            dark = "low" if floor <= 3 else "medium" if floor <= 6 else "high"
    elif not isinstance(dark, str) or dark not in DARK_CONTENT_LEVELS:
        dark = base["dark_content"]
    out["dark_content"] = dark
    lights = []
    for light in raw.get("extra_lights") or []:
        if not isinstance(light, dict):
            continue
        entity_id = str(light.get("entity_id", ""))
        if not entity_id.startswith("light."):
            continue
        item = {"entity_id": entity_id}
        for key, default in EXTRA_LIGHT_DEFAULTS.items():
            try:
                item[key] = float(light.get(key, default))
            except (TypeError, ValueError):
                item[key] = default
        item["x"] = min(1.5, max(-1.5, item["x"]))
        item["z"] = min(1.5, max(-1.5, item["z"]))
        item["update_hz"] = min(EXTRA_LIGHT_MAX_HZ, max(0.2, item["update_hz"]))
        item["transition"] = min(5.0, max(0.0, item["transition"]))
        try:
            item["max_saturation"] = min(1.0, max(0.4, float(light["max_saturation"])))
        except (KeyError, TypeError, ValueError):
            item["max_saturation"] = None  # automatic: from what the light supports
        smoothing = str(light.get("smoothing") or "auto")
        item["smoothing"] = smoothing if smoothing in EXTRA_SMOOTHING else "auto"
        item["separate"] = light.get("separate") if light.get("separate") in EXTRA_SEPARATE else "auto"
        item["fine_steps"] = light.get("fine_steps") if light.get("fine_steps") in EXTRA_FINE_STEPS else "auto"
        effect = str(light.get("effect") or "").strip()  # not in the panel; "None" = do not use SMOOTH_EFFECT
        if effect:
            item["effect"] = effect
        lights.append(item)
    out["extra_lights"] = lights
    return out


def unique_name(name: str, taken: list[str]) -> str:
    """`name`, or `name (2)` and so on: presets are picked by name in the select entity and in actions."""
    used = {t.lower() for t in taken}
    out, n = name, 2
    while out.lower() in used:
        suffix = f" ({n})"
        out, n = name[: 40 - len(suffix)] + suffix, n + 1
    return out


def preset_store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, STORE_VERSION, f"{DOMAIN}.{entry_id}")


class Manager:
    def __init__(self, hass: HomeAssistant, entry, signal: str):
        self.hass = hass
        self.entry = entry
        self.signal = signal
        self.color_signal = f"{signal}_color"  # its own signal: it changes often, the rest hardly ever
        self.viewers = 0  # open panels
        self._restore_scene = f"{DOMAIN}_restore_{entry.entry_id}".lower()  # one per entry: they run side by side
        self._store = preset_store(hass, entry.entry_id)
        self._unsaved = False
        self._answered = False  # the panel's question whether the sync works well was answered or closed: never asked again
        self.presets: dict[str, dict] = {}
        self.active = DEFAULT_ACTIVE
        # Live values of the active preset, read by the streamer thread; "tv" = emulated TV style.
        self.settings: dict = {"tv": dict(TV_STYLE_DEFAULT)}
        self.streamer = Streamer(dict(entry.data), self.settings, self._notify_threadsafe)
        self.adb = None
        self.hue_channels: list[dict] = []
        self._extra_task: asyncio.Task | None = None
        self._extra_driven: list[dict] = []  # the lights the running driver was started with
        self._restored_at = -1e9  # when the lights last started fading back to their own state
        self._snapshot = False
        # A restore and the next snapshot must not interleave: starting right after a preset change
        # would let the pending restore use up the new snapshot, leaving nothing to restore on stop.
        self._extra_lock = asyncio.Lock()
        self._detecting: set[str] = set()  # lights being rate-tested right now
        self._extra_calls: set[asyncio.Task] = set()
        self._was_running = False
        self.tv_color: tuple[int, int, int] | None = None
        self._tv_layer: dict | None = None  # the TV ring read last while not streaming
        self.tv_online = False  # the TV answers (and is not in standby)
        self.tv_off = False  # the sync ended because the TV was switched off (or cannot be reached), and it still is
        self._tv_misses = 0
        self._input: str | None = None  # the SOURCE_KEYS entry the TV settled on, see on_tv_source
        self._input_timer: asyncio.TimerHandle | None = None
        self._auto_prev: bool | None = None  # what the auto start / stop saw last, to act only on changes
        self._auto_retry: asyncio.TimerHandle | None = None
        self._auto_failures = 0
        self._paused = False  # a chosen player is paused (and the lights show it)
        self._pause_stale: set[str] = set()  # players that were paused when the TV changed to another input
        self._pause_timer: asyncio.TimerHandle | None = None
        self._pause_unsub = None
        self._other_tvs: dict[str, float] = {}  # address -> when a TV there did not know our pairing
        self._auto_mode = entry.options.get(OPT_AUTO, AUTO_OFF)
        self._closing = False
        self._auth_reported = False
        self._nettest_lock = asyncio.Lock()
        self.streamer.on_auth_error = self._auth_failed_threadsafe
        self.streamer.on_channels = lambda chans: hass.loop.call_soon_threadsafe(self._channels_read, chans)

    # ---- state ---------------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._answered = bool(data.get("answered"))
        presets = data.get("presets") or copy.deepcopy(DEFAULT_PRESETS)
        seen = data.get("defaults_version", 1 if data else DEFAULTS_VERSION)
        for pid, version in _ADDED_IN.items():
            if seen < version and pid not in presets:
                presets[pid] = copy.deepcopy(DEFAULT_PRESETS[pid])
        self.presets = {}
        for pid, p in presets.items():
            clean = _clean_preset(p, pid)
            clean["name"] = unique_name(clean["name"], [x["name"] for x in self.presets.values()])
            self.presets[pid] = clean
        self.presets = {k: self.presets[k] for k in (*(p for p in FIRST_PRESETS if p in self.presets), *self.presets)}
        if seen < DEFAULTS_VERSION or any("dark_mode" in p for p in presets.values()):
            self._save()  # persists newly added defaults and the dark_mode -> dark_content migration
        for candidate in (data.get("active"), DEFAULT_ACTIVE, next(iter(self.presets))):
            if candidate in self.presets:
                self.active = candidate
                break
        self._apply_active()
        self._follow_players()

    def _save(self) -> None:
        self._unsaved = True
        self._store.async_delay_save(self._data_to_save, 1)

    @callback
    def _data_to_save(self) -> dict:
        self._unsaved = False
        return {
            "active": self.active,
            "presets": self.presets,
            "defaults_version": DEFAULTS_VERSION,
            "answered": self._answered,
        }

    def _apply_active(self) -> None:
        p = self.presets[self.active]
        self.settings.update(
            {k: p[k] for k in TUNABLES},
            source=p["source"],
            dark_content=p["dark_content"],
            zone_mode=p["zone_mode"],
            native_zones=p["native_zones"],
            smoothing_mode=p["smoothing_mode"],
        )
        self.streamer.extra_positions = [(light["x"], light["z"]) for light in p["extra_lights"]]

    @callback
    def notify(self) -> None:
        async_dispatcher_send(self.hass, self.signal)

    def _notify_threadsafe(self) -> None:
        self.hass.loop.call_soon_threadsafe(self._on_streamer_change)

    @callback
    def _on_streamer_change(self) -> None:
        running = self.streamer.running
        if running != self._was_running:
            self._was_running = running
            if running:
                self._start_extra()
            else:
                self.hass.async_create_task(self._stop_extra())
        if running:
            self.tv_off = False
        else:
            self._plan_auto_retry()
            self._explain_silence()
        self.notify()

    @callback
    def _explain_silence(self) -> None:
        """A TV that was switched off is no error, and neither is worth telling once the TV is back."""
        s = self.streamer
        if not s.running and s.error == TV_SILENT and not self.tv_online:
            s.error, self.tv_off = None, True

    def status(self) -> dict:
        s = self.streamer
        return {
            "running": s.running,
            "reconnecting": s.reconnecting,
            "tv_online": self.tv_online,
            "tv_off": self.tv_off,
            "error": s.error,
            "stats": s.stats,
            "tv_source": self.adb.source if self.adb else None,
            "tv_style": self.settings.get("tv") if self.settings.get("source") == "tv_style" else None,
            "active": self.active,
            "presets": self.presets,
            "hue_channels": self.hue_channels,
            "auto": self.auto_status(),
            "pause": self.pause_status(),
            "experimental": s.tv.experimental,
            "no_colors": s.tv.no_colors,
            "feedback": not self._answered,
        }

    # ---- presets -------------------------------------------------------
    @callback
    def activate(self, preset_id: str) -> None:
        if preset_id not in self.presets:
            raise KeyError(preset_id)
        self.active = preset_id
        self._apply_active()
        self._restart_extra()
        self._save()
        self.notify()

    def find_by_name(self, name: str) -> str | None:
        return next((pid for pid, p in self.presets.items() if p["name"].lower() == name.lower()), None)

    @callback
    def save_preset(self, preset_id: str | None, preset: dict) -> str:
        if not preset_id:
            base = re.sub(r"[^a-z0-9]+", "_", str(preset.get("name", "preset")).lower()).strip("_") or "preset"
            preset_id, n = base, 2
            while preset_id in self.presets:
                preset_id, n = f"{base}_{n}", n + 1
        clean = _clean_preset(preset, preset_id)
        clean["name"] = unique_name(clean["name"], [p["name"] for pid, p in self.presets.items() if pid != preset_id])
        old, self.presets[preset_id] = self.presets.get(preset_id), clean
        changed = self._share_light_settings(preset_id, old, preset.get("extra_lights"))
        if self.active in (preset_id, *changed):
            self._apply_active()
            self._restart_extra()
        self._save()
        self.notify()
        return preset_id

    def _share_light_settings(self, preset_id: str, old: dict | None, sent: list | None) -> list[str]:
        """Give the lights whose settings were changed in this preset the same settings in the others.

        Only for changed ones: presets saved before this may differ, and moving a slider must not spread that. `share` in
        what the panel sent marks a light that was just configured by the test. Returns the presets that were changed."""

        def own(light: dict) -> dict:
            return {key: light.get(key) for key in EXTRA_LIGHT_OWN}

        tested = {x.get("entity_id") for x in sent or [] if isinstance(x, dict) and x.get("share")}
        others = {pid: p for pid, p in self.presets.items() if pid != preset_id}
        new: dict[str, dict] = {}
        for light in self.presets[preset_id]["extra_lights"]:
            entity_id = light["entity_id"]
            before = [own(x) for x in (old or {}).get("extra_lights", []) if x["entity_id"] == entity_id]
            if not before:  # just added here: its settings are news only when no other preset has them
                before = [own(x) for p in others.values() for x in p["extra_lights"] if x["entity_id"] == entity_id]
            if entity_id in tested or (old is not None and own(light) not in before):
                new[entity_id] = own(light)
        changed = []
        for pid, p in others.items():
            lights = [{**x, **new.get(x["entity_id"], {})} for x in p["extra_lights"]]
            if lights != p["extra_lights"]:
                p["extra_lights"] = lights  # a new list: the running driver still holds the old one
                changed.append(pid)
        return changed

    def _known_light(self, light: dict) -> dict:
        """An imported light, with the settings it already has in this Home Assistant."""
        for pid in (self.active, *self.presets):
            for x in self.presets[pid]["extra_lights"]:
                if x["entity_id"] == light.get("entity_id"):
                    return {**light, **{key: x.get(key) for key in EXTRA_LIGHT_OWN}}
        return light

    @callback
    def delete_preset(self, preset_id: str) -> None:
        if len(self.presets) <= 1 or preset_id not in self.presets:
            raise ValueError("cannot delete the last preset")
        del self.presets[preset_id]
        if self.active == preset_id:
            self.active = next(iter(self.presets))
            self._apply_active()
            self._restart_extra()
        self._save()
        self.notify()

    @callback
    def reset_defaults(self) -> None:
        self.presets = {pid: _clean_preset(p, pid) for pid, p in copy.deepcopy(DEFAULT_PRESETS).items()}
        self.active = DEFAULT_ACTIVE
        self._apply_active()
        self._restart_extra()
        self._save()
        self.notify()

    @callback
    def set_tunable(self, preset_id: str | None, key: str, value: float) -> None:
        """Change one numeric setting (brightness, gain, ...) of a preset, the active one by default."""
        pid = preset_id or self.active
        if pid not in self.presets:
            raise KeyError(pid)
        if key not in TUNABLES:
            raise ValueError(f"unknown setting: {key}")
        lo, hi, _ = TUNABLES[key]
        self.presets[pid][key] = min(hi, max(lo, float(value)))
        if pid == self.active:
            self._apply_active()
        self._save()
        self.notify()

    @callback
    def import_presets(self, items: list) -> dict:
        """Add presets from a shared file. Lights that do not exist here are left out; nothing is overwritten."""
        added, dropped = [], 0
        for raw in items[:MAX_IMPORT]:
            if not isinstance(raw, dict):
                continue
            lights = [x for x in (raw.get("extra_lights") or []) if isinstance(x, dict)]
            keep = [self._known_light({**x, "share": False}) for x in lights if self.hass.states.get(str(x.get("entity_id", ""))) is not None]
            dropped += len(lights) - len(keep)
            added.append(self.save_preset(None, {**raw, "extra_lights": keep}))
        return {"added": added, "dropped_lights": dropped}

    # ---- credentials that stopped working ---------------------------------
    def _auth_failed_threadsafe(self, which: str) -> None:
        self.hass.loop.call_soon_threadsafe(self.auth_failed, which)

    @callback
    def auth_failed(self, which: str) -> None:
        """The TV or the bridge no longer accepts us: ask once for a new pairing (Home Assistant shows "Repair")."""
        if self._auth_reported:
            return
        self._auth_reported = True
        _LOGGER.warning("The %s no longer accepts this integration, asking for a new pairing", which)
        self.entry.async_start_reauth(self.hass, context={"reauth_reason": which})

    # ---- start / stop by themselves ---------------------------------------
    @staticmethod
    def source_key(source: str | None) -> str | None:
        """Which of SOURCE_KEYS a TV input name belongs to."""
        if not source:
            return None
        name = re.sub(r"\s+", "", source.lower())
        return name if name in SOURCE_KEYS else "other"

    @callback
    def on_tv_source(self, source: str | None) -> None:
        """The TV shows another input, or the input is not known (None). Acts once the TV stays on it for a moment."""
        self._cancel_input_timer()
        self.notify()
        key = self.source_key(source)
        if key is None or key == self._input or self._closing:
            return  # not known (the ADB link is down for a moment), or back where it was
        if self._input is None:
            self._settle_input(key)
            return
        leaves_hdmi = self._input.startswith("hdmi") and not key.startswith("hdmi")
        self._input_timer = self.hass.loop.call_later(
            INPUT_LEAVE_HDMI_S if leaves_hdmi else INPUT_SETTLE_S, self._settle_input, key
        )

    @callback
    def _cancel_input_timer(self) -> None:
        if self._input_timer:
            self._input_timer.cancel()
            self._input_timer = None

    @callback
    def _settle_input(self, key: str) -> None:
        """Pick the preset of the input the TV is on now, and start or stop if so configured."""
        self._input_timer = None
        if self._input is not None and key != self._input:
            # Another device is watched now: one that stays paused on the old input must not keep the lights dimmed.
            self._pause_stale |= {p for p in self._pause_players() if self._player_state(p) == "paused"}
            self._evaluate_pause()
        self._input = key
        pid = self.entry.options.get(OPT_PRESET_PREFIX + key)
        if pid in self.presets and pid != self.active:
            self.activate(pid)
        self._evaluate_auto()

    @callback
    def _tv_switched(self, online: bool) -> None:
        """The TV was switched on or off (standby)."""
        self.tv_online = online
        if online:
            self.tv_off = False
        else:
            self._explain_silence()
        self._cancel_input_timer()
        self._input = None  # it may come back on another input
        if online and self.adb:
            self.on_tv_source(self.adb.source)
        self._evaluate_auto()
        self.notify()

    @callback
    def options_changed(self) -> None:
        """The options (auto start, input presets) were saved: apply them now."""
        mode = self.entry.options.get(OPT_AUTO, AUTO_OFF)
        if mode != self._auto_mode:  # another preset for an input must not restart a sync that was stopped by hand
            self._auto_mode = mode
            self._cancel_auto_retry()
            self._auto_prev = None
            self._evaluate_auto()
        self._follow_players()
        self.notify()

    def auto_status(self) -> dict:
        """The options as the panel shows them."""
        options = self.entry.options
        return {
            "mode": options.get(OPT_AUTO, AUTO_OFF),
            "has_adb": self.adb is not None,
            "question": self.adb.question if self.adb else None,
            "fingerprint": self.adb.fingerprint if self.adb else None,
            "input": self.source_key(self.adb.source if self.adb else None),
            "presets": {k: pid for k in SOURCE_KEYS if (pid := options.get(OPT_PRESET_PREFIX + k)) in self.presets},
        }

    @callback
    def set_auto(self, mode: str | None = None, presets: dict[str, str | None] | None = None) -> None:
        """Change the options from the panel; the same ones as under Configure. A preset of None clears that input."""
        options = dict(self.entry.options)
        if mode is not None:
            if mode == AUTO_HDMI and not self.adb:
                raise ValueError("the TV source sensor (ADB) is switched off")
            options[OPT_AUTO] = mode
        for key, pid in (presets or {}).items():
            if pid is None:
                options.pop(OPT_PRESET_PREFIX + key, None)
            elif pid in self.presets:
                options[OPT_PRESET_PREFIX + key] = pid
            else:
                raise ValueError("unknown preset")
        self.hass.config_entries.async_update_entry(self.entry, options=options)

    @callback
    def _evaluate_auto(self) -> None:
        mode = self.entry.options.get(OPT_AUTO, AUTO_OFF)
        if self._closing:
            return
        if mode == AUTO_OFF:
            self._auto_prev = None
            self._cancel_auto_retry()
            return
        wanted = self.tv_online
        if mode == AUTO_HDMI and wanted:
            # Not known yet: keep what was decided.
            wanted = self._input.startswith("hdmi") if self._input else bool(self._auto_prev)
        if wanted == self._auto_prev:
            return
        self._auto_prev = wanted  # only changes act, so a stop by hand is not undone while the TV stays as it is
        self._cancel_auto_retry()
        if wanted and not self.streamer.running:
            self.hass.async_create_task(self.async_start())
        elif not wanted and self.streamer.running:
            self.hass.async_create_task(self.async_stop())

    @callback
    def _cancel_auto_retry(self) -> None:
        self._auto_failures = 0
        if self._auto_retry:
            self._auto_retry.cancel()
            self._auto_retry = None

    @callback
    def _plan_auto_retry(self) -> None:
        """An automatic start never got through to the bridge (e.g. it was still booting): try again later.

        Not when the sync had been running (another app may have taken the lights) or was stopped by hand.
        """
        s = self.streamer
        if s.established:
            self._auto_failures = 0
            return
        if self._closing or self._auto_retry or not self._auto_prev or not s.error or self._auth_reported:
            return
        delay = AUTO_RETRY_S[min(self._auto_failures, len(AUTO_RETRY_S) - 1)]
        self._auto_failures += 1
        self._auto_retry = self.hass.loop.call_later(delay, self._run_auto_retry)

    @callback
    def _run_auto_retry(self) -> None:
        self._auto_retry = None
        if self._auto_prev and not self._closing and not self.streamer.running:
            self.hass.async_create_task(self._start_stream())

    # ---- a paused film ----------------------------------------------------
    def _pause_players(self) -> list[str]:
        return self.entry.options.get(OPT_PAUSE_PLAYERS, [])

    def _player_state(self, entity_id: str) -> str | None:
        """The state of a player, or None when it cannot tell anything about the film."""
        state = self.hass.states.get(entity_id)
        return state.state if state and state.attributes.get("app_id") != TV_INPUT_APP else None

    def _pause_option(self, option: str) -> int | str:
        return self.entry.options.get(option, PAUSE_DEFAULTS[option])

    @callback
    def _follow_players(self) -> None:
        """Listen to the players that are chosen now."""
        self._unfollow_players()
        if players := self._pause_players():
            self._pause_unsub = async_track_state_change_event(self.hass, players, self._player_changed)
        self._apply_pause()
        self._evaluate_pause()

    @callback
    def _unfollow_players(self) -> None:
        self._cancel_pause_timer()
        if self._pause_unsub:
            self._pause_unsub()
            self._pause_unsub = None

    @callback
    def _cancel_pause_timer(self) -> None:
        if self._pause_timer:
            self._pause_timer.cancel()
            self._pause_timer = None

    @callback
    def _player_changed(self, event) -> None:
        new = event.data["new_state"]
        if new is None or new.state != "paused":  # from the event: by now it may be paused again
            self._pause_stale.discard(event.data["entity_id"])
        self._evaluate_pause()

    @callback
    def _evaluate_pause(self) -> None:
        states = {p: self._player_state(p) for p in self._pause_players()}
        paused = {p for p, state in states.items() if state == "paused"}
        self._pause_stale &= paused  # one that plays again counts again
        if not paused - self._pause_stale or "playing" in states.values():
            self._cancel_pause_timer()
            self._set_paused(False)
        elif not self._paused and not self._pause_timer:
            self._pause_timer = self.hass.loop.call_later(PAUSE_DELAY_S, self._pause_lasts)

    @callback
    def _pause_lasts(self) -> None:
        self._pause_timer = None
        self._set_paused(True)

    @callback
    def _set_paused(self, paused: bool) -> None:
        if paused != self._paused:
            self._paused = paused
            self._apply_pause()
            self.notify()

    def _shows_before(self) -> bool:
        """The film is paused, and the lights show what they did before the sync."""
        return self._paused and self._pause_option(OPT_PAUSE_MODE) == PAUSE_BEFORE

    def _pause_kelvin(self) -> int | None:
        """The white the lights show now, if the film is paused and a white was chosen."""
        return self._pause_option(OPT_PAUSE_KELVIN) if self._paused and self._pause_option(OPT_PAUSE_MODE) == PAUSE_WHITE else None

    def _pause_color(self) -> dict[str, list[float]] | None:
        """The one color (0..1, brightness applied) all lights show now, for the Hue lights and the others."""
        level = self._pause_option(OPT_PAUSE_BRIGHTNESS) / 100
        if kelvin := self._pause_kelvin():
            # Home Assistant takes RGB as a screen shows it, the bridge does not: the same white has other numbers there.
            rgb = color_temperature_to_rgb(kelvin)
            return {"hue": white(kelvin, level), "extra": [v / max(rgb) * level for v in rgb]}
        if self._paused and self._pause_option(OPT_PAUSE_MODE) == PAUSE_COLOR:
            rgb = bytes.fromhex(self._pause_option(OPT_PAUSE_COLOR)[1:])
            color = [v / max(1, *rgb) * level for v in rgb]
            return {"hue": color, "extra": color}
        return None

    def _apply_pause(self) -> None:
        before = self._shows_before()
        changed = before != (self.settings.get("pause") or {}).get("before", False)
        self.settings["pause"] = {  # a new dict: the streamer reads it from its own threads
            "on": self._paused and self._pause_option(OPT_PAUSE_MODE) == PAUSE_DIM,
            "before": before,
            "fixed": self._pause_color(),
            "brightness": self._pause_option(OPT_PAUSE_BRIGHTNESS),
            "saturation": self._pause_option(OPT_PAUSE_SATURATION),
        }
        if changed and self.streamer.running:
            self._redrive_extra()  # the Hue lights are up to the streamer

    def pause_status(self) -> dict:
        """The options as the panel shows them, and the players to choose from."""
        return {
            "players": self._pause_players(),
            "mode": self._pause_option(OPT_PAUSE_MODE),
            "brightness": self._pause_option(OPT_PAUSE_BRIGHTNESS),
            "saturation": self._pause_option(OPT_PAUSE_SATURATION),
            "kelvin": self._pause_option(OPT_PAUSE_KELVIN),
            "color": self._pause_option(OPT_PAUSE_COLOR),
            "paused": self._paused,
            "choices": self._players_that_pause(),
        }

    def _players_that_pause(self) -> list[dict]:
        """The media players that can be reached and can tell that they are paused, and the chosen ones in any case."""
        found = {p: {"entity_id": p, "name": p, "source": ""} for p in self._pause_players()}
        registry = er.async_get(self.hass)
        for state in self.hass.states.async_all("media_player"):
            entry = registry.async_get(state.entity_id)
            pauses = state.state == "paused" or int(state.attributes.get("supported_features") or 0) & 1  # MediaPlayerEntityFeature.PAUSE
            usable = pauses and state.state != "unavailable" and not (entry and entry.platform in NO_PAUSE_PLATFORMS)
            if state.entity_id in found or usable:
                found[state.entity_id] = {
                    "entity_id": state.entity_id,
                    "name": str(state.attributes.get("friendly_name") or state.entity_id),
                    "source": self._integration_name(entry.platform) if entry else "",
                }
        return sorted(found.values(), key=lambda x: (x["name"].lower(), x["entity_id"]))

    def _integration_name(self, domain: str) -> str:
        """Several players often have the name of the TV or the room; this tells them apart."""
        try:
            return async_get_loaded_integration(self.hass, domain).name
        except IntegrationNotLoaded:
            return domain

    @callback
    def set_pause(self, **changes) -> None:
        """Change some of the options: players, mode, brightness, saturation, kelvin, color (see OPT_PAUSE)."""
        options = {**self.entry.options, **{f"pause_{k}": v for k, v in changes.items()}}
        self.hass.config_entries.async_update_entry(self.entry, options=options)

    # ---- a TV that got another IP address ----------------------------------
    async def _look_for_tv(self) -> None:
        """Find the TV by its pairing, save its new address and start again with that."""
        tv, now = self.streamer.tv, time.monotonic()
        self._other_tvs = {ip: t for ip, t in self._other_tvs.items() if now - t < TV_OTHER_S}
        try:
            from homeassistant.components import zeroconf

            azc = await zeroconf.async_get_async_instance(self.hass)
            host, others = await discovery.async_find_tv(self.hass, azc, tv, set(self._other_tvs))
        except Exception as exc:  # noqa: BLE001 - only a convenience: the address can be changed with Reconfigure
            _LOGGER.debug("could not look for the TV: %r", exc)
            return
        self._other_tvs |= dict.fromkeys(others, now)
        if not host or self._closing or self.tv_online or self.entry.data[CONF_TV_HOST] != tv.host:
            return
        _LOGGER.warning("The TV has moved from %s to %s, using the new address", tv.host, host)
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, CONF_TV_HOST: host})
        self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    # ---- run -----------------------------------------------------------
    async def async_start(self) -> None:
        self._cancel_auto_retry()
        await self._start_stream()

    async def _start_stream(self) -> None:
        await self.hass.async_add_executor_job(self.streamer.start)

    async def async_detect_rate(self, entity_id: str) -> dict:
        """Find the update rate a non-Hue light keeps up with (see ratetest.py). Not while the sync is running."""
        if self.streamer.running:
            raise ValueError("Stop the sync first: the test changes the light's brightness and color")
        if entity_id in self._detecting:
            raise ValueError("This light is already being tested")
        # Several lights can be tested at once (like in real use, where they all share the same network). The first
        # test takes the lights lock and the last one gives it back, which also holds back a sync started meanwhile.
        if not self._detecting:
            if self._extra_lock.locked():
                raise ValueError("The lights are busy, try again in a moment")
            await self._extra_lock.acquire()  # free: returns at once, so nothing can slip in between
        self._detecting.add(entity_id)
        try:
            caps = self._light_caps(entity_id)
            entry = er.async_get(self.hass).async_get(entity_id)
            mesh = entry is not None and entry.platform in MESH_PLATFORMS
            scene_id = f"{DOMAIN}_ratetest_{entity_id.replace('.', '_')}"
            result = await ratetest.run(
                self.hass, entity_id, caps, extra_command, scene_id, MESH_MAX_HZ if mesh else None
            )
        finally:
            self._detecting.discard(entity_id)
            if not self._detecting:
                self._extra_lock.release()
        hz = result["recommended"]
        # Settings that go with that rate. A fade about twice the interval keeps one fade running into the next
        # (0.4 s at 5 Hz was the smoothest in the camera tests); lights behind a mesh also get the calmer filter.
        result["suggested"] = {
            "update_hz": hz,
            "transition": round(min(1.0, max(0.2, 2 / hz)), 1),
            "smoothing": "normal" if mesh else "auto",
            "max_saturation": None,  # Auto: 80 % for xy-only lights (cannot be measured from Home Assistant)
        }
        result["mesh"] = mesh
        result["gamut_limited"] = caps["kind"] == "color" and caps["gamut_sat"] < 1
        return result

    async def async_connection_test(self, count: int = 20) -> dict:
        """Ping the TV, read its Ambilight endpoint and probe the Hue bridge (see nettest.py)."""
        async with self._nettest_lock:
            return await nettest.run(self.hass, self.streamer.tv, self.entry.data["hue_host"], count)

    async def async_report(self) -> dict:
        """Everything about this TV that helps to find out why something does not work, without personal data."""
        async with self._nettest_lock:
            tv, data = self.streamer.tv, self.entry.data
            test = await nettest.run(self.hass, tv, data["hue_host"], colors=True)
            text = report.build(
                tv=tv,
                system=await self.hass.async_add_executor_job(discovery.read_system, tv),
                details=await self.hass.async_add_executor_job(report.read_details, tv),
                bridge=await self.hass.async_add_executor_job(discovery.probe_bridge, data["hue_host"]),
                test=test,
                preset=self.presets[self.active],
                status=self.status(),
                entry=dict(data),
                options=dict(self.entry.options),
                tv_name=data.get(CONF_TV_NAME),
                versions=(str((await async_get_integration(self.hass, DOMAIN)).version), HA_VERSION),
            )
            return {"colors": test["colors"], "report": text}

    async def async_test_sources(self) -> dict:
        """Try every way to read the TV's colors (see colortest.py). Not while the sync asks the TV as well."""
        if self.streamer.running:
            raise ValueError("Stop the sync first")
        async with self._nettest_lock:
            tv = self.streamer.tv
            result = await self.hass.async_add_executor_job(colortest.run, tv, lambda: self.streamer.running or self._closing)
            text = report.sources(
                tv,
                await self.hass.async_add_executor_job(discovery.read_system, tv),
                self.entry.data.get(CONF_TV_NAME),
                (str((await async_get_integration(self.hass, DOMAIN)).version), HA_VERSION),
                result,
            )
            return {"found": result["found"], "report": text, "players": self.picture_players()}

    async def async_capture(self, color: str) -> list[str]:
        """The TV's raw answers while its whole screen shows this plain color."""
        if self.streamer.running:
            raise ValueError("Stop the sync first")
        async with self._nettest_lock:
            return await self.hass.async_add_executor_job(colortest.capture, self.streamer.tv, color)

    def picture_players(self) -> list[dict[str, str]]:
        """Media players that can show a picture: Google Cast and DLNA, except speakers."""
        registry, found = er.async_get(self.hass), []
        for state in self.hass.states.async_all("media_player"):
            entry = registry.async_get(state.entity_id)
            if (
                entry and entry.platform in colortest.SHOWS_PICTURES and state.state != "unavailable"
                and state.attributes.get("device_class") != "speaker"
            ):
                found.append({"entity_id": state.entity_id, "name": state.name})
        return found

    async def async_show_and_capture(self, player: str) -> dict[str, list[str]]:
        """Let a player on the TV show the plain colors one after the other, and note the TV's answers for each."""
        if self.streamer.running:
            raise ValueError("Stop the sync first")
        if player not in [p["entity_id"] for p in self.picture_players()]:
            raise ValueError("This player cannot show the colors")
        out: dict[str, list[str]] = {}
        async with self._nettest_lock:
            try:
                for i, color in enumerate(colortest.SHOWN):
                    picture = {"media_content_type": "image/png", "media_content_id": f"{STATIC_URL}/colors/{color}.png"}
                    await self.hass.services.async_call("media_player", "play_media", {"entity_id": player, **picture}, blocking=True)
                    await asyncio.sleep(colortest.SHOW_S if i else colortest.FIRST_SHOW_S)
                    if self.streamer.running or self._closing:
                        raise ValueError("The sync was started, so the test ended")
                    state = self.hass.states.get(player)
                    lines = await self.hass.async_add_executor_job(colortest.capture, self.streamer.tv, color)
                    out.setdefault(color, []).extend([f"{color}, sent as a picture, player {state.state if state else 'gone'}", *lines])
            finally:
                try:
                    await self.hass.services.async_call("media_player", "media_stop", {"entity_id": player}, blocking=True)
                except Exception as exc:  # noqa: BLE001 - not every player can be stopped; the result counts
                    _LOGGER.debug("could not stop %s after the color test: %s", player, exc)
        return out

    # ---- "Does the sync work well on your TV?" ---------------------------
    @callback
    def feedback_answered(self) -> None:
        self._answered = True
        self._save()
        self.notify()

    async def async_feedback(self) -> dict[str, str | None]:
        """What somebody whose TV works well can tell others about it."""
        tv = self.streamer.tv
        return report.short(
            tv,
            await self.hass.async_add_executor_job(discovery.read_system, tv),
            self.entry.data.get(CONF_TV_NAME),
            str((await async_get_integration(self.hass, DOMAIN)).version),
        )

    async def async_stop(self) -> None:
        self._cancel_auto_retry()
        await self.hass.async_add_executor_job(self.streamer.stop, True)

    async def async_shutdown(self) -> None:
        """Home Assistant stops, or the entry is unloaded: stop for good and put all lights back."""
        self._closing = True
        self._cancel_input_timer()
        self._unfollow_players()
        await self.async_stop()
        await self._stop_extra()
        if self._unsaved:  # not left to the timer: a reload reads the file now, and a removal deletes it
            await self._store.async_save(self._data_to_save())

    async def async_refresh_channels(self) -> None:
        try:
            channels = await self.hass.async_add_executor_job(self.streamer.refresh_positions)
        except HueAuthError:
            self.auth_failed("hue")
            return
        except Exception as exc:  # noqa: BLE001 - bridge may be briefly unreachable
            if hue_http.is_cert_mismatch(exc):
                self.auth_failed("cert")
                return
            _LOGGER.debug("could not read entertainment channels: %s", exc)
            return
        self._channels_read(channels)

    @callback
    def _channels_read(self, channels: list[dict]) -> None:
        if self._closing:
            return
        moved = False
        for p in self.presets.values():
            zones = zones_by_light(p["native_zones"], channels)
            if zones != p["native_zones"]:
                p["native_zones"], moved = zones, True
        if moved:
            self._apply_active()
            self._save()
        if moved or channels != self.hue_channels:
            self.hue_channels = channels
            self.notify()

    async def _channel_refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(CHANNEL_REFRESH_S)
            if self.streamer.running or self.viewers:  # nobody needs the positions otherwise
                await self.async_refresh_channels()

    # ---- TV Ambilight style (read from the TV settings menu) -----------
    async def _tv_style_loop(self) -> None:
        import requests

        session = self.streamer.tv.session()
        url = self.streamer.tv.url("menuitems/settings/current")
        nodes = [TV_MENU_STYLE, TV_MENU_VIDEO_STYLE, TV_MENU_BRIGHTNESS, TV_MENU_SATURATION]

        def fetch() -> dict | None:
            try:
                values = session.post(url, json={"nodes": [{"nodeid": n} for n in nodes]}, timeout=3).json()["values"]
                data = {v["value"]["Nodeid"]: v["value"].get("data") or {} for v in values}
                category = TV_MENU_CATEGORIES.get(data.get(TV_MENU_STYLE, {}).get("activenode_id"), "video")
                style = data.get(TV_MENU_VIDEO_STYLE, {}).get("selected_item", 1)
                # Follow audio cannot be mirrored (no audio data), so it falls back to Standard on video.
                params = TV_VIDEO_STYLES.get(style if category == "video" else 1, TV_VIDEO_STYLES[1])
                bri = data.get(TV_MENU_BRIGHTNESS, {}).get("value", 10)
                sat = data.get(TV_MENU_SATURATION, {}).get("value", 0)
                return {
                    **params,
                    "category": category,
                    "style": style,
                    "brightness_factor": min(10, max(0, bri)) / 10 if bri <= 10 else 1.0,  # 255 = not set
                    "saturation": params["saturation"] * (1 + 0.15 * max(-2, min(2, sat))),
                }
            except requests.RequestException:
                return None
            except Exception as exc:  # noqa: BLE001 - an odd answer from the TV must not end this loop
                _LOGGER.debug("could not read the TV Ambilight style: %r", exc)
                return None

        wait = TV_STYLE_POLL_S
        while True:
            if self.settings.get("source") == "tv_style":
                tv = await self.hass.async_add_executor_job(fetch)
                if tv and tv != self.settings.get("tv"):
                    self.settings["tv"] = tv
                    self.notify()
                # A TV that is off or unreachable is asked less and less often, up to every TV_BACKOFF_MAX_S.
                wait = TV_STYLE_POLL_S if tv else min(TV_BACKOFF_MAX_S, wait * 2)
            else:
                wait = TV_STYLE_POLL_S
            await asyncio.sleep(wait)

    # ---- average screen color (for dashboards) -------------------------
    def start_color_poll(self) -> None:
        self.entry.async_create_background_task(self.hass, self._color_loop(), f"{DOMAIN}_tv_color")
        self.entry.async_create_background_task(self.hass, self._tv_style_loop(), f"{DOMAIN}_tv_style")
        self.entry.async_create_background_task(self.hass, self._channel_refresh_loop(), f"{DOMAIN}_channels")

    def tv_edges(self) -> dict[str, list[list[int]]] | None:
        """RGB (0..255) along every side of the TV, in ring order, or None while the TV does not answer."""
        layer = self.streamer.fresh_layer() or self._tv_layer
        if not self.tv_color or not layer:
            return None
        try:
            return {side: [[px[str(i)][k] for k in "rgb"] for i in range(len(px))] for side in SIDES if (px := layer.get(side))}
        except (AttributeError, KeyError, TypeError):  # an odd answer from the TV
            return None

    @staticmethod
    def _average_color(layer: dict) -> tuple[int, int, int] | None:
        try:
            px = [c for side in layer.values() for c in (side or {}).values()]
            if not px:
                return None
            return tuple(round(sum(c[k] for c in px) / len(px)) for k in ("r", "g", "b"))
        except (AttributeError, KeyError, TypeError):  # an odd answer from the TV must not end the loop that asks
            return None

    async def _color_loop(self) -> None:
        import requests

        tv = self.streamer.tv
        session = tv.session()
        power_missing, power_known = -1e9, True
        silent = False  # the TV gave no answer at all, not even that it is in standby

        def in_standby() -> bool:
            """A TV without this endpoint (or that does not answer it) is judged by the Ambilight read alone."""
            nonlocal power_missing, power_known
            if time.monotonic() - power_missing < POWER_MISSING_S:
                return False
            try:
                power = session.get(tv.url("powerstate"), timeout=2)
                power_known = power.status_code not in (403, 404)  # e.g. a 65OLED934 and some Titan OS TVs
                if not power_known:
                    power_missing = time.monotonic()
                return power.ok and str(power.json().get("powerstate", "")).lower() == "standby"
            except requests.ConnectTimeout:
                raise  # nothing is there: asking for the colors would only take another two seconds
            except (requests.RequestException, ValueError, AttributeError):
                return False

        def fetch() -> tuple[int, int, int] | None:
            """The average Ambilight color, or None when the TV is off, in standby or does not answer."""
            nonlocal silent
            silent = False
            try:
                if in_standby():
                    return None
                layer = tv.read(session)
                color = self._average_color(layer)
                self._tv_layer = layer if color else None
                return color
            except TvAuthError:
                self.hass.loop.call_soon_threadsafe(self.auth_failed, "tv")
                return None
            except requests.RequestException:
                silent = True
                return None
            except Exception as exc:  # noqa: BLE001 - an odd answer from the TV must not end this loop
                _LOGGER.debug("could not read the average Ambilight color: %r", exc)
                return None

        def in_standby_streaming() -> bool:
            try:
                return in_standby()
            except requests.RequestException:
                return False

        wait = 1.0
        standby, power_due = False, 0.0
        silent_since: float | None = None
        search_due, search = -1e9, None
        no_colors = tv.no_colors
        lit_at = -1e9  # when the last color was seen
        shown_at = -1e9  # when the sensor was updated last
        shown: tuple[int, int, int] | None = self.tv_color
        while True:
            # While streaming, the stream's own reads are used instead of asking the TV a second time. Some TVs may
            # keep answering those in standby, so the power state still has to be asked for.
            layer = self.streamer.fresh_layer()
            if layer:
                if standby or time.monotonic() >= power_due:
                    standby = await self.hass.async_add_executor_job(in_standby_streaming)
                    power_due = time.monotonic() + POWER_CHECK_S
                color = None if standby else self._average_color(layer)
            else:
                standby, power_due = False, 0.0
                color = await self.hass.async_add_executor_job(fetch)
            now = time.monotonic()
            if layer or not silent:
                silent_since = None
            elif silent_since is None:
                silent_since = now
            elif tv.user and now - silent_since >= TV_GONE_S and now >= search_due and (search is None or search.done()):
                search_due = now + TV_SEARCH_S  # without a pairing there is nothing to recognize the TV by
                search = self.entry.async_create_background_task(self.hass, self._look_for_tv(), f"{DOMAIN}_look_for_tv")
            if color and not power_known:
                if any(color):
                    lit_at = now
                elif not self.tv_online or now - lit_at >= BLACK_OFF_S:
                    color = None  # standby, as far as can be told
            self.tv_color = color
            if color != shown and (not color or not shown or now - shown_at >= TV_COLOR_SENSOR_S):
                shown, shown_at = color, now
                async_dispatcher_send(self.hass, self.color_signal)
            if tv.no_colors != no_colors:  # the panel shows a message about it
                no_colors = tv.no_colors
                self.notify()
            self._tv_misses = 0 if color else self._tv_misses + 1
            online = bool(color) or (self.tv_online and self._tv_misses < 3)  # one lost answer is not "off"
            if online != self.tv_online:
                self._tv_switched(online)
            automatic = self.entry.options.get(OPT_AUTO, AUTO_OFF) != AUTO_OFF
            wait = 1.0 if color else min(TV_WAKE_S if automatic else TV_BACKOFF_MAX_S, wait * 2)  # back off while the TV does not answer
            await asyncio.sleep(wait)

    # ---- non-Hue lights --------------------------------------------------
    def _extra_lights(self) -> list[dict]:
        return self.presets[self.active]["extra_lights"]

    @callback
    def _start_extra(self) -> None:
        lights = self._extra_lights()
        if not lights or self._extra_task or self._closing or self._shows_before():
            return
        self._extra_driven = lights
        self._extra_task = self.hass.async_create_background_task(self._drive_extra(lights), f"{DOMAIN}_extra_lights")
        self._extra_task.add_done_callback(self._extra_done)

    def _extra_done(self, task: asyncio.Task) -> None:
        # A crashed driver would otherwise leave the non-Hue lights dead without a word.
        if not task.cancelled() and (exc := task.exception()) is not None:
            _LOGGER.error("Driving the non-Hue lights stopped: %r", exc, exc_info=exc)

    @callback
    def _restart_extra(self) -> None:
        if self._extra_task and not self._extra_task.done() and self._extra_driven == self._extra_lights():
            return  # same lights, same settings: restarting would flash them back to their own state for nothing
        self._redrive_extra()

    @callback
    def _redrive_extra(self) -> None:
        """Put the non-Hue lights back, and drive the ones of the active preset if they are to follow the TV now."""

        # Restore the old lights first, otherwise the next snapshot would capture streamed colors.
        async def _restart() -> None:
            await self._stop_extra()
            if self.streamer.running:
                self._start_extra()

        self.hass.async_create_task(_restart())

    async def _stop_extra(self) -> None:
        if self._extra_task:
            self._extra_task.cancel()
            self._extra_task = None
        # Queued light.turn_on calls would land after the restore and override it.
        for task in self._extra_calls:
            task.cancel()
        self._extra_calls.clear()
        async with self._extra_lock:
            await asyncio.sleep(0.1)  # let calls already sent to the lights settle
            await self._restore_extra()

    async def _drive_extra(self, lights: list[dict]) -> None:
        entity_ids = [light["entity_id"] for light in lights]
        caps = [self._light_caps(e) for e in entity_ids]
        async with self._extra_lock:
            # A snapshot during the fade of the last restore would save some color in between.
            await asyncio.sleep(max(0.0, self._restored_at + RESTORE_FADE_S + 0.3 - time.monotonic()))
            try:
                await self.hass.services.async_call(
                    "scene", "create", {"scene_id": self._restore_scene, "snapshot_entities": entity_ids}, blocking=True
                )
            except Exception as exc:  # noqa: BLE001 - e.g. the scene integration is not loaded
                # Without a snapshot the lights could not be put back, so they are left alone.
                _LOGGER.warning("Not driving the non-Hue lights, their state could not be saved for restoring: %s", exc)
                return
            self._snapshot = True
        next_due = [0.0] * len(lights)
        sent: list[tuple | None] = [None] * len(lights)
        first = [True] * len(lights)
        smooth: list[list[float] | None] = [None] * len(lights)  # a second, slower low-pass for these slow lights
        low_since: list[float | None] = [None] * len(lights)
        sent_vals: list[tuple | None] = [None] * len(lights)  # (brightness, rgb) of the last color command
        switched = [-1e9] * len(lights)  # when a plain on/off light last switched
        split = [c["kind"] != "onoff" and self._sends_separately(light) for light, c in zip(lights, caps)]
        effects = [self._effect(light) if c["kind"] == "color" else None for light, c in zip(lights, caps)]
        fine = [self._takes_fine_steps(light) for light in lights]
        split_last: list[dict | None] = [None] * len(lights)  # what a split light was last sent
        split_call: list[asyncio.Task | None] = [None] * len(lights)
        last = time.monotonic()
        while True:
            now = time.monotonic()
            dt, last = now - last, now
            out = self.streamer.extra_out
            kelvin = self._pause_kelvin()
            for j, light in enumerate(lights):
                if j >= len(out):
                    continue
                # Regular lights cannot follow the 50 Hz stream: smooth it again (white-only lights, which
                # are mostly Zigbee, flicker and jump on small fast steps, so they get a slower filter).
                kind = caps[j]["kind"]
                tau = EXTRA_SMOOTHING.get(light.get("smoothing", "auto")) or (
                    (0.4 if caps[j]["gamut_sat"] < 1 else 0.2) if kind == "color" else 0.8
                )
                a = 1 - math.exp(-dt / tau) if dt > 0 else 0.0
                prev = smooth[j]
                smooth[j] = list(out[j]) if prev is None else [p + (o - p) * a for p, o in zip(prev, out[j])]
                if now < next_due[j]:
                    continue
                next_due[j] = now + 1 / light["update_hz"]
                effect = effects[j]
                rgb = smooth[j]
                if kind == "color":
                    rgb = limit_saturation(rgb, light.get("max_saturation") or caps[j]["gamut_sat"])
                was_on = kind == "onoff" and sent[j] == (True,)
                key, service, fields = extra_command(caps[j], rgb, bool(effect), was_on, fine[j], kelvin)
                if kind == "onoff" and key != sent[j]:
                    if now - switched[j] < ONOFF_MIN_S:
                        continue
                    switched[j] = now
                if service == "turn_off" and kind != "onoff" and not effect:
                    # Do not power-cycle the light on every dark moment (it comes back at its own brightness):
                    # stay at the lowest level first and only switch off if the scene stays dark.
                    low_since[j] = low_since[j] or now
                    if now - low_since[j] < 1.5:
                        service, fields = "turn_on", {"brightness": 1}
                        key = (key, "dim")
                else:
                    low_since[j] = None
                if split_call[j] and not split_call[j].done():
                    continue  # still busy with the last update: skip this one instead of queueing up or overtaking it
                if split[j] and service == "turn_on" and not effect:
                    fade = 0.8 if first[j] else min(max(light["transition"], 1 / light["update_hz"]), 2 / light["update_hz"])
                    target = limit_saturation(out[j], light.get("max_saturation") or caps[j]["gamut_sat"]) if kind == "color" else out[j]
                    goal = extra_command(caps[j], target, kelvin=kelvin)[2]
                    if split_last[j] and goal.get("brightness", 0) >= 10 and _color_change(split_last[j], goal)[1]:
                        # Scene cut: go to the new color in one go, not in several big steps along the low-pass.
                        fields = {**goal, "brightness": fields["brightness"]}
                        scale = max(smooth[j]) / max(out[j])
                        smooth[j] = [v * scale for v in out[j]]
                    calls, hold = split_command(split_last[j], fields, fade)
                    next_due[j] = max(next_due[j], now + hold)
                    if calls:
                        split_last[j] = {**(split_last[j] or {}), **{k: v for c in calls for k, v in c.items()}}
                        split_call[j] = self.hass.async_create_task(self._send_in_order(light["entity_id"], calls))
                        self._extra_calls.add(split_call[j])
                        split_call[j].add_done_callback(self._extra_calls.discard)
                    first[j], sent[j] = False, key
                    continue
                split_last[j] = None  # off (or an effect): the next update has to switch it on again
                if key == sent[j]:
                    continue
                if kind == "color" and service == "turn_on" and not effect and not fine[j] and sent_vals[j] is not None:
                    # Color lights (Zigbee ones above all) flicker when they get many small steps: each command makes
                    # them pulse. Only send once brightness or color moved by a visible amount.
                    if not _worth_sending(sent_vals[j], fields):
                        continue
                sent_vals[j] = (fields["brightness"], tuple(fields["rgb_color"])) if service == "turn_on" and "rgb_color" in fields else None
                sent[j] = key
                # The first command fades in from the light's own state instead of jumping.
                data = {"entity_id": light["entity_id"], "transition": max(light["transition"], 0.8) if first[j] else max(light["transition"], 1 / light["update_hz"])}
                if effect:
                    data["transition"] = 0  # the effect does its own transitions
                    if first[j]:
                        data["effect"] = effect
                first[j] = False
                if service == "turn_on":
                    data.update(fields)
                if caps[j]["kind"] == "onoff":
                    data.pop("transition", None)  # a plain switch has no fades
                call = self.hass.async_create_task(self.hass.services.async_call("light", service, data))
                self._extra_calls.add(call)
                call.add_done_callback(self._extra_calls.discard)
            await asyncio.sleep(0.05)

    async def _send_in_order(self, entity_id: str, calls: list[dict]) -> None:
        try:
            for data in calls:
                await self.hass.services.async_call("light", "turn_on", {"entity_id": entity_id, **data}, blocking=True)
        except Exception as exc:  # noqa: BLE001 - e.g. the light is offline; the next update tries again
            _LOGGER.debug("could not update %s: %s", entity_id, exc)

    def _light_caps(self, entity_id: str) -> dict:
        return light_caps(self.hass.states.get(entity_id), self._matter_white_only(entity_id))

    def _matter_white_only(self, entity_id: str) -> bool:
        """A Matter light whose device type is "color temperature light" but that may also list xy as a color mode.

        IKEA's tunable white bulbs do: they accept a color and jump to some white near it, without a fade.
        """
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or entry.platform != "matter" or not entry.device_id:
            return False
        device = dr.async_get(self.hass).async_get(entry.device_id)
        if device is None:
            return False
        try:
            # Not a public API of the Matter integration, so any change there only loses this correction.
            from homeassistant.components.matter.helpers import get_node_from_device_entry

            node = get_node_from_device_entry(self.hass, device)
            types = {t.device_type for endpoint in node.endpoints.values() for t in endpoint.device_types}
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("Could not read the Matter device type of %s: %s", entity_id, exc)
            return False
        return MATTER_COLOR_TEMP_LIGHT in types and MATTER_COLOR_LIGHT not in types

    def _platform(self, entity_id: str) -> str | None:
        entry = er.async_get(self.hass).async_get(entity_id)
        return entry.platform if entry else None

    def _takes_fine_steps(self, light: dict) -> bool:
        choice = light.get("fine_steps", "auto")
        return choice == "on" or (choice != "off" and self._platform(light["entity_id"]) in FINE_PLATFORMS)

    def _effect(self, light: dict) -> str | None:
        """The effect a color light runs during the sync: the one saved for it, or else SMOOTH_EFFECT if it has that."""
        if saved := light.get("effect"):
            return None if saved.lower() == "none" else saved
        state = self.hass.states.get(light["entity_id"])
        known = (state.attributes.get("effect_list") if state else None) or []
        return SMOOTH_EFFECT if SMOOTH_EFFECT in known and self._platform(light["entity_id"]) == "esphome" else None

    def _sends_separately(self, light: dict) -> bool:
        choice = light.get("separate", "auto")
        return choice == "on" or (choice != "off" and self._fades_one_thing(light["entity_id"]))

    def _fades_one_thing(self, entity_id: str) -> bool:
        """An IKEA light on Zigbee (see split_command). Its Matter / Thread version does not go through Zigbee2MQTT."""
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None or entry.platform not in ZIGBEE_PLATFORMS or not entry.device_id:
            return False
        device = dr.async_get(self.hass).async_get(entry.device_id)
        return bool(device and "ikea" in (device.manufacturer or "").lower())

    async def _restore_extra(self) -> None:
        if self._snapshot:
            self._snapshot = False
            self._restored_at = time.monotonic()
            await self.hass.services.async_call(
                "scene",
                "turn_on",
                {"entity_id": f"scene.{self._restore_scene}", "transition": RESTORE_FADE_S},
                blocking=True,
            )
