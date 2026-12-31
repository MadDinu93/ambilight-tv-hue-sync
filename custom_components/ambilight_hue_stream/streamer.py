"""Ambilight -> Hue Entertainment streaming loop (runs in its own thread)."""

from __future__ import annotations

import logging
import math
import struct
import threading
import time
from collections.abc import Callable

import requests

from .const import CHROMA_FULL_LEVEL, DARK_CONTENT_LEVELS, DARK_LEVEL, PAUSE_FADE_S, SEND_HZ, TV_GIVEUP_S
from . import hue_http
from .dtls import DTLSClient, DTLSError
from .hue_http import HueAuthError
from .tv import Tv, TvAuthError
from .zones import ZoneSampler

_LOGGER = logging.getLogger(__name__)


TV_SILENT = "TV stopped answering"


class AreaMissingError(Exception):
    """The entertainment area chosen at setup is no longer on the bridge."""

    def __init__(self) -> None:
        super().__init__("the entertainment area no longer exists on the Hue bridge, choose another one with Reconfigure")


# A new session must not snapshot the lights while the previous one is still restoring them.
_RESTORE_LOCK = threading.Lock()
RESTORE_FADE_S = 0.8
RECONNECT_GIVEUP_S = 120  # how long to keep trying to get the Hue session back (a bridge restart takes about a minute)
OPEN_ATTEMPTS = 3  # a lost packet or a busy bridge should not end a start
OPEN_RETRY_S = 2
WATCH_S = 5  # how often the bridge is asked whether it still streams, and whether the area was changed
FADE_IN_S = 0.8  # crossfade from the lights' own color to the streamed one when a session starts


def _split_luma(c: list[float]) -> tuple[float, list[float]]:
    lum = max(c)
    return lum, ([v / lum for v in c] if lum > 1e-4 else [1.0, 1.0, 1.0])


class _Clock:
    """When to send the next frame: right when the TV gave new colors, and in between often enough for smooth fades.

    The frames are timed to the TV instead of added to a fixed rhythm, because the bridge should not get more than about
    60 a second. A TV that is read every 40 ms makes it one frame at once and one 20 ms later. One that is read about every
    23 ms gives enough frames by itself: the one in between is only sent when new colors are late.
    """

    PERIOD = 1 / SEND_HZ
    MIN_GAP = PERIOD / 2  # new colors right after a frame wait this long
    OFTEN = 0.034  # new colors at most this far apart need no frame in between

    def __init__(self, now: float) -> None:
        self.due = self._sent = now
        self._repeats = 0  # frames since the last new colors
        self._new_at = -1.0
        self._apart = 1.0  # how far apart new colors come, on average

    def sent(self, now: float, new: bool) -> None:
        """A frame goes out now. `new`: with colors the TV has just given."""
        self._sent = now
        self._repeats = 0 if new else self._repeats + 1
        if new:
            self._apart += 0.2 * (min(1.0, now - self._new_at) - self._apart)
            self._new_at = now
        # The third frame gives the next colors some more time to arrive, or it would go out just before them.
        step = self.PERIOD * (1.5 if self._repeats == 1 else 1)
        if new and self._apart < self.OFTEN:
            step = self.PERIOD * 1.8
        self.due = now + step if new or now - self.due > self.PERIOD else self.due + step

    def wait(self, fresh: threading.Event) -> None:
        """Sleep until the next frame is due, or until there are new colors."""
        if (left := self.due - time.monotonic()) > 0 and fresh.wait(left):
            time.sleep(max(0.0, self._sent + self.MIN_GAP - time.monotonic()))


_WARM_WHITE = (1.0, 0.85, 0.7)


def _smoothstep(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def tone(rgb: list[float], s: dict) -> list[float]:
    """Map a sampled color to the light: brightness response, min/max range, dark-scene handling.

    Custom presets use their own gain + curve; TV-style presets use values emulated from the
    TV's selected Ambilight style. Either way the result spans min_brightness..brightness.
    """
    lo, hi = s["min_brightness"] / 100, s["brightness"] / 100
    p = active_params(s)
    if s["source"] == "tv_style":
        tv = s["tv"]
        if tv["category"] == "off":
            return [0.0, 0.0, 0.0]  # Ambilight is switched off on the TV
        hi *= tv["brightness_factor"]
        if tv["category"] == "color":
            return [c * hi for c in _WARM_WHITE]  # the TV does not expose its fixed color
    lo = min(lo, hi)  # a minimum above the maximum would make bright scenes darker than dark ones
    lum = max(rgb)
    if lum < DARK_LEVEL:
        # "Ambilight on dark content" (same Off/Low/Medium/High as the TV): off, or a dim glow,
        # scaled by the max brightness. It ramps into the normal curve at DARK_LEVEL: a hard
        # switch makes the lights flicker when a scene hovers around the threshold.
        glow = DARK_CONTENT_LEVELS[s["dark_content"]] / 100 * hi
        edge = lo + (hi - lo) * min(1.0, DARK_LEVEL * p["gain"]) ** p["curve"]
        out_l = glow + (edge - glow) * _smoothstep(lum / DARK_LEVEL)
    else:
        out_l = lo + (hi - lo) * min(1.0, lum * p["gain"]) ** p["curve"]
    if lum <= 1e-4:
        return [c * out_l for c in _WARM_WHITE]
    # Normalising a few 8-bit counts to full colour would turn noise into random vivid hues.
    k = _smoothstep(lum / CHROMA_FULL_LEVEL)
    return [(k * v / lum + (1 - k) * w) * out_l for v, w in zip(rgb, _WARM_WHITE)]


# A light told to be dimmer than it can may switch off. The lowest step of a Hue light is 1/254; other lights are switched
# off below 3 of 255 (see `extra_command`).
HUE_FLOOR = 1 / 254
EXTRA_FLOOR = 3.2 / 255


def keep_lit(rgb: list[float], floor: float, s: dict) -> list[float]:
    """With a glow chosen for dark scenes, no light gets a level so low that it goes out. Zero stays zero."""
    level = max(rgb)
    if s["dark_content"] == "off" or not 0 < level < floor:
        return rgb
    return [v * floor / level for v in rgb]


class _Switch:
    """For "Ambilight on dark content" Off: a Hue light gets black, or at least the lowest level it can show.

    Colors below that level make a lamp go out by itself, and some flash blue or green for a moment when they come back.
    A lamp goes out at a lower level than it comes on, so that it does not blink in scenes around that level.
    """

    OFF_AT = 0.5  # of the level at which it comes on

    def __init__(self) -> None:
        self._lit: dict[int, bool] = {}

    def step(self, light: int, rgb: list[float], floor: float, s: dict) -> list[float]:
        if s["dark_content"] != "off":
            self._lit.pop(light, None)
            return keep_lit(rgb, floor, s)
        level = max(rgb)
        most = s["brightness"] / 100 * (s["tv"]["brightness_factor"] if s["source"] == "tv_style" else 1)
        on_at = min(floor, most / 2)  # with a very low max brightness it still has to come on
        lit = level > 0 and level >= on_at * (self.OFF_AT if self._lit.get(light, True) else 1)
        self._lit[light] = lit
        if not lit:
            return [0.0, 0.0, 0.0]
        return [v * floor / level for v in rgb] if level < floor else rgb


def active_params(s: dict) -> dict:
    """Shaping parameters: from the preset, or emulated from the TV's selected Ambilight style."""
    return s["tv"] if s["source"] == "tv_style" else s


def is_paused(s: dict) -> bool:
    """Paused, and the lights show the colors of the screen at the brightness for a pause."""
    return bool((s.get("pause") or {}).get("on"))


def shows_before(s: dict) -> bool:
    """Paused, and the lights show what they did before the sync."""
    return bool((s.get("pause") or {}).get("before"))


def white(kelvin: float, bri: float) -> list[float]:
    """A white of this color temperature as the Hue lights get it (Planckian locus, approximation of Kim et al.)."""
    t = 1000 / kelvin
    if kelvin <= 4000:
        x = -0.2661239 * t**3 - 0.2343589 * t**2 + 0.8776956 * t + 0.179910
    else:
        x = -3.0258469 * t**3 + 2.1070379 * t**2 + 0.2226347 * t + 0.240390
    if kelvin <= 2222:
        y = -1.1063814 * x**3 - 1.34811020 * x**2 + 2.18555832 * x - 0.20219683
    elif kelvin <= 4000:
        y = -0.9549476 * x**3 - 1.37418593 * x**2 + 2.09137015 * x - 0.16748867
    else:
        y = 3.0817580 * x**3 - 5.87338670 * x**2 + 3.75112997 * x - 0.37001483
    return _xy_to_rgb(x, y, bri)


def blend(colors: list[list[float]], target: list[float], share: float) -> list[list[float]]:
    """Every color moved toward the same target (`share` 0..1)."""
    return [[v + share * (t - v) for v, t in zip(rgb, target)] for rgb in colors] if share > 0 else colors


def lift_for_pause(rgb: list[float], s: dict, share: float) -> list[float]:
    """A color of the screen on its way (`share` 0..1) to the brightness chosen for a paused film, also in a dark picture.

    Black has no color to show, so it becomes a warm white.
    """
    if share <= 0 or not s.get("pause"):
        return rgb
    now, level = max(rgb), s["pause"]["brightness"] / 100
    k = _smoothstep(now / 0.02)
    full = [level * (k * v / max(now, 1e-6) + (1 - k) * w) for v, w in zip(rgb, _WARM_WHITE)]
    return [v + _smoothstep(share) * (t - v) for v, t in zip(rgb, full)]


def _xy_to_rgb(x: float, y: float, bri: float) -> list[float]:
    """Approximate display RGB (0..1, max channel = brightness) of a Hue xy color, for the start crossfade."""
    y = max(y, 1e-4)
    X, Z = x / y, (1 - x - y) / y
    r, g, b = 1.656492 * X - 0.354851 - 0.255038 * Z, -0.707196 * X + 1.655397 + 0.036152 * Z, 0.051713 * X - 0.121364 + 1.011530 * Z
    r, g, b = (max(0.0, v) for v in (r, g, b))
    m = max(r, g, b) or 1.0
    return [r / m * bri, g / m * bri, b / m * bri]


class _Smoother:
    """Time-based smoothing with separate time constants for brightness and hue."""

    def __init__(self, n: int):
        self._reset(n)

    def _reset(self, n: int) -> None:
        self.lum = [0.0] * n
        self.hue = [[1.0, 1.0, 1.0] for _ in range(n)]

    def step(self, targets: list[list[float]], dt: float, tau_c: float, tau_l: float) -> list[list[float]]:
        if len(targets) != len(self.lum):
            self._reset(len(targets))
        ac, al = 1 - math.exp(-dt / tau_c), 1 - math.exp(-dt / tau_l)
        for j, t in enumerate(targets):
            tl, th = _split_luma(t)
            self.lum[j] += al * (tl - self.lum[j])
            self.hue[j] = [h + ac * (x - h) for h, x in zip(self.hue[j], th)]
        return [[h * self.lum[j] for h in self.hue[j]] for j in range(len(self.lum))]


# The TV's own temporal filter (libhwambilight amb_algo_applyIntegration, decoded 2026-11): after gamma
# (c^2) and gain the colour goes through a per-frame IIR in YCbCr, then Java takes sqrt for the
# brightness. Rates are Q12 alphas per HAL frame; the frame rate (50 Hz) is an inference.
HAL_FRAME_S = 0.02
HAL_RATE_Y_UP = 256 / 4096  # luminance rising is slower than falling
HAL_RATE_Y_DOWN = 410 / 4096
HAL_RATE_C = 512 / 4096  # Cb and Cr, both directions
HAL_MAX = 0xFF00 / 65536


class _NativeFilter:
    """Experimental: the TV's gamma -> YCbCr IIR -> sqrt chain, one state per light."""

    def __init__(self, n: int):
        self._reset(n)

    def _reset(self, n: int) -> None:
        self.y, self.u, self.v = [0.0] * n, [0.0] * n, [0.0] * n
        self.primed = False

    def step(self, targets: list[list[float]], dt: float, gain: float) -> list[list[float]]:
        """Return linear-light-equivalent RGB so that tone() with the same gain yields sqrt(filtered)."""
        if len(targets) != len(self.y):
            self._reset(len(targets))
        g2 = gain * gain
        frames = max(dt, 0.001) / HAL_FRAME_S  # time based: the time constants hold even if the loop slips
        a_c = 1 - (1 - HAL_RATE_C) ** frames
        out = []
        for j, t in enumerate(targets):
            r, g, b = (min(HAL_MAX, g2 * v * v) for v in t)
            y = 0.299 * r + 0.587 * g + 0.114 * b
            u = -0.168736 * r - 0.331264 * g + 0.5 * b
            v = 0.5 * r - 0.418688 * g - 0.081312 * b
            if not self.primed:
                self.y[j], self.u[j], self.v[j] = y, u, v
            else:
                a_y = 1 - (1 - (HAL_RATE_Y_UP if y > self.y[j] else HAL_RATE_Y_DOWN)) ** frames
                self.y[j] += a_y * (y - self.y[j])
                self.u[j] += a_c * (u - self.u[j])
                self.v[j] += a_c * (v - self.v[j])
            # Chroma settles faster than rising luminance; scale it to what Y can hold, because
            # clamping single channels would flash a fully saturated colour.
            lum_y = self.y[j]
            chroma = (1.402 * self.v[j], -0.344136 * self.u[j] - 0.714136 * self.v[j], 1.772 * self.u[j])
            low = min(chroma)
            scale = lum_y / -low if low < 0 and lum_y + low < 0 else 1.0
            fr, fg, fb = (min(1.0, max(0.0, lum_y + scale * c)) for c in chroma)
            m = max(fr, fg, fb)
            if m <= 1e-6:
                out.append([0.0, 0.0, 0.0])
                continue
            eq = math.sqrt(m) / gain
            out.append([fr / m * eq, fg / m * eq, fb / m * eq])
        self.primed = True
        return out


# Lag of the TV's own Ambilight+Hue (measured 2026-11): the TV sends one lamp every 40-80 ms over
# the bridge's REST API (each lamp gets an update roughly every 0.8 s) and every update is a Hue
# transition of 0.8 s (1.3 s when the light gets dimmer).
NATIVE_HOLD_S = 0.8
NATIVE_RISE_S = 0.8
NATIVE_FALL_S = 1.3


class _Ramp:
    """Emulates that lag: sample-and-hold per light + a linear transition after every update.

    `delay` scales it from 0 (pass through) to 1 (as slow as the TV's own Ambilight+Hue).
    """

    def __init__(self, n: int):
        self._reset(n)

    def _reset(self, n: int) -> None:
        self.out = [[0.0, 0.0, 0.0] for _ in range(n)]
        self.start = [list(o) for o in self.out]
        self.target = [list(o) for o in self.out]
        self.t0 = [0.0] * n
        self.dur = [0.0] * n
        self.due = [0.0] * n
        self._primed = False

    def step(self, now: float, targets: list[list[float]], delay: float) -> list[list[float]]:
        n = len(targets)
        if n != len(self.out):
            self._reset(n)
        if delay <= 0.001 or not self._primed:
            self._primed = delay > 0.001 and bool(targets)
            self.out = [list(t) for t in targets]
            self.start = [list(t) for t in targets]
            self.target = [list(t) for t in targets]
            return self.out
        hold = NATIVE_HOLD_S * delay
        for j, tgt in enumerate(targets):
            if now >= self.due[j]:
                # Stagger the lights like the TV's one-lamp-at-a-time queue.
                self.due[j] = now + hold if self.due[j] else now + hold * (j + 1) / n
                cur = self.out[j]
                self.start[j], self.target[j], self.t0[j] = list(cur), list(tgt), now
                falling = max(tgt) < max(cur)
                self.dur[j] = (NATIVE_FALL_S if falling else NATIVE_RISE_S) * delay
            k = 1.0 if self.dur[j] <= 0 else min(1.0, (now - self.t0[j]) / self.dur[j])
            self.out[j] = [s + (t - s) * k for s, t in zip(self.start[j], self.target[j])]
        return self.out


# The TV's colors go up and down by one of 255 even in a still picture. A dimmed Hue light flickers slightly with every change.
NOISE = 1.001 / 255


def ignore_noise(held: list[list[float]], targets: list[list[float]], saturation: float) -> list[list[float]]:
    """The targets, but the ones used before for every light whose color changed no more than the noise. Black counts at once."""
    if len(held) != len(targets):
        return targets
    most = NOISE * max(1.0, saturation)  # more saturation makes the noise stronger too
    return [h if any(t) and all(abs(a - b) <= most for a, b in zip(h, t)) else t for h, t in zip(held, targets)]


class _Lane:
    """Smoothing, tone mapping and the native-delay ramp for one group of lights (the Hue ones, or the non-Hue ones)."""

    def __init__(self) -> None:
        self._n = -1
        self._smoother, self._native, self._ramp = _Smoother(0), _NativeFilter(0), _Ramp(0)
        self._primed = False
        self._held: list[list[float]] = []

    def step(self, targets: list[list[float]], now: float, dt: float, s: dict) -> list[list[float]]:
        """The color each light should show now, from the sampled target colors and the live settings `s`."""
        p = active_params(s)
        tau_c = max(p["smoothing_color"], 1) / 1000
        tau_l = max(p["smoothing_brightness"], 1) / 1000
        delay = min(1.0, max(0.0, float(s.get("native_delay", 0)) / 100))
        targets = self._held = ignore_noise(self._held, targets, p.get("saturation", 1.0))
        if len(targets) != self._n:
            self._n, self._primed = len(targets), False
        if s.get("smoothing_mode") == "native" and s["source"] == "video":
            smoothed = self._native.step(targets, dt, s["gain"])
        else:
            if not self._primed:  # start at the first frame's color, not from black; the fade-in softens it
                self._smoother.step(targets, 10.0, tau_c, tau_l)
                self._primed = True
            smoothed = self._smoother.step(targets, dt, tau_c, tau_l)
        return self._ramp.step(now, [tone(rgb, s) for rgb in smoothed], delay)


class Streamer:
    """Owns one streaming session at a time; start/stop are thread-safe."""

    def __init__(self, cfg: dict, settings: dict, on_change: Callable[[], None]):
        self.cfg = cfg
        self.tv = Tv.from_data(cfg)
        self.settings = settings  # live preset values, read every frame
        self.extra_positions: list[tuple[float, float]] = []  # non-Hue lights, set by the manager
        self.extra_out: list[list[float]] = []  # smoothed RGB (0..1, brightness applied) for those lights
        self.on_channels: Callable[[list[dict]], None] | None = None  # called (from a thread) when the area was changed
        self.hue_out: dict[int, list[float]] = {}  # channel id -> RGB (0..1, brightness applied) the Hue lights show now
        self._orig: dict[str, list[float]] = {}  # channel key (see _parse_channels) -> RGB the light had before streaming
        self._chans: list[dict] = []  # the area's channels as last read from the bridge; replaced, never changed in place
        self._floors: dict[str, float] = {}  # entertainment service id -> the lowest level (0..1) the light can show
        self._light_names: dict[str, str] = {}  # entertainment service id -> name
        self.on_auth_error: Callable[[str], None] | None = None  # called (from a thread) with "tv" or "hue"
        self.reconnecting = False  # the Hue session ended and is being set up again
        self.established = False  # the current (or last) session got through to the bridge
        self._area_open = False  # we asked the bridge to stream, so it has to be told to stop
        self.last_layer: tuple[float, dict] | None = None  # (time.monotonic, TV ring) of the latest read
        self._on_change = on_change
        self._lock = threading.Lock()
        self._stop = threading.Event()  # replaced for every session, so a straggler thread of an old one cannot be revived
        self._thread: threading.Thread | None = None
        self.running = False
        self.error: str | None = None
        self.stats: dict = {}

    @property
    def _cfg_url(self) -> str:
        return f"https://{self.cfg['hue_host']}/clip/v2/resource/entertainment_configuration/{self.cfg['entertainment_id']}"

    def _http(self):
        """A session for the bridge, pinned to the certificate saved at setup."""
        return hue_http.session_for(self.cfg)

    def _auth_failed(self, which: str) -> None:
        if self.on_auth_error:
            self.on_auth_error(which)

    def _read_area(self, http) -> dict:
        response = hue_http.check_auth(http.get(self._cfg_url, timeout=5))
        if response.status_code == 404:
            raise AreaMissingError
        if response.status_code != 200:
            raise RuntimeError(f"the Hue bridge could not show the entertainment area ({response.status_code})")
        if not (data := response.json()["data"]):
            raise AreaMissingError
        return data[0]

    @staticmethod
    def _parse_channels(area: dict) -> list[dict]:
        out = []
        for c in area["channels"]:
            channel = {"id": c["channel_id"], "x": c["position"]["x"], "z": c["position"]["z"]}
            if members := c.get("members"):
                # The bridge numbers the channels again when a light is added or removed; this key stays the same.
                channel["key"] = f"{members[0]['service']['rid']}:{members[0].get('index', 0)}"
            out.append(channel)
        return out

    def channels(self) -> list[dict]:
        with self._http() as http:
            out = self._parse_channels(self._read_area(http))
            rids = {c["key"].split(":")[0] for c in out if "key" in c}
            if not rids <= self._light_names.keys() and (names := self._read_light_names(http)):
                self._light_names = dict.fromkeys(rids, "") | names  # after a failed read: asked again the next time
        return [{**c, "name": self._light_names.get(c.get("key", "").split(":")[0], "")} for c in out]

    def _read_light_names(self, http) -> dict[str, str]:
        """Entertainment service id -> the name the light has in the Hue app. Empty when they could not be read."""
        try:
            response = http.get(f"https://{self.cfg['hue_host']}/clip/v2/resource/device", timeout=5)
            devices = response.json()["data"] if response.status_code == 200 else []
            return {s["rid"]: d["metadata"]["name"] for d in devices for s in d["services"] if s["rtype"] == "entertainment"}
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            _LOGGER.debug("could not read the light names: %s", exc)  # the numbers alone still work
            return {}

    def refresh_positions(self) -> list[dict]:
        """Re-read the channels from the bridge; a running stream picks them up on its next TV frame."""
        self._chans = chans = self.channels()
        return chans

    def fresh_layer(self, max_age_s: float = 2.0) -> dict | None:
        """The TV ring the running stream read a moment ago, so that others need not ask the TV again."""
        last = self.last_layer
        if self.running and last and time.monotonic() - last[0] < max_age_s:
            return last[1]
        return None

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._stop = stop = threading.Event()
            self.running, self.error, self.stats = True, None, {}
            self.established = self._area_open = False
            self._thread = threading.Thread(target=self._run, args=(stop,), name="ambilight_hue_stream", daemon=True)
            self._thread.start()
        self._on_change()

    def stop(self, wait: bool = False) -> None:
        self._stop.set()
        thread = self._thread
        if wait and thread and thread is not threading.current_thread():
            thread.join(timeout=5)

    def _light_url(self, rid: str) -> str:
        return f"https://{self.cfg['hue_host']}/clip/v2/resource/light/{rid}"

    def _snapshot_lights(self) -> dict[str, dict]:
        """Remember the on/brightness/color of the lights in the entertainment area (Hue does not restore them)."""
        snap: dict[str, dict] = {}
        http = self._http()  # one connection: a TLS handshake per request is slow on the bridge
        try:
            area = self._read_area(http)
            wanted = {ref["rid"] for ref in area.get("light_services", [])}
            lights = http.get(f"https://{self.cfg['hue_host']}/clip/v2/resource/light", timeout=5).json()["data"]
            ent_owner = {e["id"]: e["owner"]["rid"] for e in http.get(
                f"https://{self.cfg['hue_host']}/clip/v2/resource/entertainment", timeout=5).json()["data"]}
            light_by_owner = {d["owner"]["rid"]: d for d in lights if d["id"] in wanted}
            # Of all lights, because one may be added to the area while it streams.
            lowest = {d["owner"]["rid"]: (d.get("dimming") or {}).get("min_dim_level") or 0 for d in lights}
            self._floors = {ent: lowest.get(owner, 0) / 100 for ent, owner in ent_owner.items()}
            self._orig = {}
            for ch in self._parse_channels(area):
                if "key" not in ch:
                    continue
                data = light_by_owner.get(ent_owner.get(ch["key"].split(":")[0]))
                if not data:
                    continue
                if not data["on"]["on"]:
                    self._orig[ch["key"]] = [0.0, 0.0, 0.0]
                elif "color" in data and "dimming" in data:
                    xy = data["color"]["xy"]
                    self._orig[ch["key"]] = _xy_to_rgb(xy["x"], xy["y"], data["dimming"]["brightness"] / 100)
                elif "dimming" in data:  # a white light only shows the brightness
                    self._orig[ch["key"]] = [data["dimming"]["brightness"] / 100] * 3
            for data in lights:
                if data["id"] not in wanted:
                    continue
                state: dict = {"on": {"on": data["on"]["on"]}}
                if data["on"]["on"]:
                    if "dimming" in data:
                        state["dimming"] = {"brightness": max(1.0, data["dimming"]["brightness"])}
                    ct = data.get("color_temperature")
                    points = (data.get("gradient") or {}).get("points")
                    if points:  # a gradient strip: restoring one color would flatten it
                        state["gradient"] = {"points": [{"color": {"xy": pt["color"]["xy"]}} for pt in points]}
                        if data["gradient"].get("mode"):
                            state["gradient"]["mode"] = data["gradient"]["mode"]
                    elif ct and ct.get("mirek_valid") and ct.get("mirek"):
                        state["color_temperature"] = {"mirek": ct["mirek"]}
                    elif "color" in data:
                        state["color"] = {"xy": data["color"]["xy"]}
                snap[data["id"]] = state
        except AreaMissingError:  # the stream reports it
            self._orig = {}
            return {}
        except (requests.RequestException, RuntimeError, KeyError, IndexError, ValueError) as exc:
            _LOGGER.warning("Could not snapshot the Hue lights, they will not be restored: %s", exc)
            self._orig = {}
            return {}
        finally:
            http.close()
        return snap

    def _restore_lights(self, snap: dict[str, dict]) -> None:
        http = self._http()  # one connection for all lights: a TLS handshake per light is slow on the bridge
        try:
            for rid, state in snap.items():
                try:
                    http.put(
                        self._light_url(rid),
                        json={**state, "dynamics": {"duration": int(RESTORE_FADE_S * 1000)}},
                        timeout=5,
                    )
                except requests.RequestException as exc:
                    _LOGGER.warning("Could not restore Hue light %s: %s", rid, exc)
        finally:
            http.close()

    def _run(self, stop: threading.Event) -> None:
        snap: dict[str, dict] = {}
        try:
            with _RESTORE_LOCK:
                snap = self._snapshot_lights()
            self._stream(stop)
        except HueAuthError as exc:
            _LOGGER.warning("Ambilight TV + Hue Sync stopped: %s", exc)
            self.error = "the Hue bridge no longer accepts this integration, it has to be linked again"
            self._auth_failed("hue")
        except requests.RequestException as exc:
            if hue_http.is_cert_mismatch(exc):
                self.error = "the Hue bridge shows a different certificate than the one saved at setup"
                self._auth_failed("cert")
            else:
                self.error = str(exc)
            _LOGGER.warning("Ambilight TV + Hue Sync stopped: %s", exc)
        except Exception as exc:  # noqa: BLE001 - surface any failure on the switch
            _LOGGER.warning("Ambilight TV + Hue Sync stopped: %s", exc)
            self.error = str(exc)
        finally:
            stop.set()  # also ends the TV reader and the bridge watcher after a failure
            if self._area_open:  # not when the bridge refused us: that would end another app's session
                try:
                    with self._http() as http:
                        http.put(self._cfg_url, json={"action": "stop"}, timeout=5)
                except requests.RequestException:
                    pass
            self.reconnecting = False
            self.running = False
            self.extra_out = []
            self.hue_out = {}
            self._on_change()
            if snap:
                with _RESTORE_LOCK:
                    self._restore_lights(snap)
                    time.sleep(0.4)
                    if not self.running:  # the bridge may still be settling from the stream; repeat once
                        self._restore_lights(snap)

    def _stream(self, stop: threading.Event) -> None:
        cfg = self.cfg
        chans = self.refresh_positions()
        # What the last TV frame asks for: the channels together with one color for each of them.
        latest: dict = {"hue": ([], []), "extra": [], "t": time.monotonic()}
        fresh = threading.Event()  # `latest` has colors that were not sent yet
        reads: list[float] = []

        sampler, sampler_extra = ZoneSampler(), ZoneSampler()

        def reader() -> None:
            s, pace = self.tv.line, self.tv.pace()
            s.renew()  # a new start also gets over a connection the TV no longer likes
            while not stop.is_set():
                t0 = time.perf_counter()
                try:
                    layer = self.tv.read(s)
                    took = (time.perf_counter() - t0) * 1000
                    sample(layer)
                except TvAuthError:
                    self._auth_failed("tv")
                    stop.wait(5)
                    continue
                except requests.RequestException:
                    pace.failed()
                    stop.wait(max(0.2, pace.wait))
                    continue
                except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
                    # An odd answer must not end this thread: the stream would die 15 s later for no visible reason.
                    _LOGGER.debug("unusable Ambilight answer from the TV: %r", exc)
                    pace.failed()
                    stop.wait(max(0.2, pace.wait))
                    continue
                self.last_layer = (time.monotonic(), layer)
                reads.append(took)
                pace.answered(took)
                stop.wait(pace.wait)

        def sample(layer: dict) -> None:
            s_ = self.settings
            sat = active_params(s_)["saturation"]
            if is_paused(s_):
                sat *= s_["pause"]["saturation"] / 100
            mode, spread, count = s_.get("zone_mode", "smooth"), s_["spread"], int(s_.get("zone_count", 3))
            nz = s_.get("native_zones") or {}
            now_chans = self._chans  # lights may be added to or removed from the area while it streams
            hue_pos = [(c["x"], c["z"]) for c in now_chans]
            hue_zones = [nz.get(c.get("key"), nz.get(str(c["id"]))) for c in now_chans]
            extra_pos = list(self.extra_positions)
            extra_zones = [None] * len(extra_pos)
            latest["hue"] = (now_chans, sampler.sample(layer, hue_pos, mode, spread, count, hue_zones, sat))
            latest["extra"] = sampler_extra.sample(layer, extra_pos, mode, spread, count, extra_zones, sat)
            latest["t"] = time.monotonic()
            fresh.set()

        threading.Thread(target=reader, name="ambilight_hue_stream_tv", daemon=True).start()

        def open_session() -> DTLSClient:
            self._area_open = True
            with self._http() as http:
                r = hue_http.check_auth(http.put(self._cfg_url, json={"action": "start"}, timeout=5))
            if r.status_code != 200:
                self._area_open = False
                if r.status_code == 404:
                    raise AreaMissingError
                raise RuntimeError(f"bridge refused to start the entertainment area: {r.status_code} {r.text}")
            new = DTLSClient(cfg["hue_host"], 2100, cfg["hue_appid"], bytes.fromhex(cfg["hue_clientkey"]))
            try:
                new.connect()
            except Exception:
                new.close()
                raise
            return new

        for attempt in range(1, OPEN_ATTEMPTS + 1):
            if stop.is_set():
                return
            try:
                client = open_session()
                break
            except HueAuthError:
                raise
            except Exception as exc:  # noqa: BLE001 - network trouble, or the bridge is busy
                if attempt == OPEN_ATTEMPTS or hue_http.is_cert_mismatch(exc):
                    raise
                _LOGGER.debug("could not open the Hue session (attempt %d): %s", attempt, exc)
                stop.wait(OPEN_RETRY_S)
        self.established = True
        lost = threading.Event()  # set when the bridge no longer reports the area as streaming

        def reopen() -> DTLSClient | None:
            """Get the Hue session back. Keeps trying for a while, because a restarting bridge needs about a minute."""
            deadline = time.monotonic() + RECONNECT_GIVEUP_S
            self.reconnecting = True
            self._on_change()
            try:
                while True:
                    try:
                        return open_session()
                    except HueAuthError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the bridge may be down, or busy with another app
                        if stop.is_set():
                            return None
                        if time.monotonic() > deadline:
                            if isinstance(exc, AreaMissingError):
                                raise
                            raise RuntimeError(f"could not get the Hue session back: {exc}") from exc
                        stop.wait(3)
            finally:
                self.reconnecting = False
                self._on_change()

        def watch_bridge() -> None:
            bad = down = 0
            with self._http() as http:
                while not stop.wait(WATCH_S):
                    try:
                        area = http.get(self._cfg_url, timeout=2).json()["data"][0]
                        status, seen = area.get("status"), self._parse_channels(area)
                    except (requests.RequestException, ValueError, KeyError, IndexError):
                        down += 1
                        if down >= 4:  # unreachable for 20 s: the session has timed out on the bridge's side
                            lost.set()
                        continue
                    down = 0
                    bad = bad + 1 if status != "active" else 0
                    if bad >= 2:
                        lost.set()
                    if seen != [{k: v for k, v in c.items() if k != "name"} for c in self._chans]:
                        # A light was added, removed or moved: the numbers may belong to other lights now.
                        try:
                            changed = self.refresh_positions()
                        except Exception as exc:  # noqa: BLE001 - tried again in a moment
                            _LOGGER.debug("could not read the changed entertainment area: %s", exc)
                        else:
                            if self.on_channels:
                                self.on_channels(changed)

        threading.Thread(target=watch_bridge, name="ambilight_hue_stream_watch", daemon=True).start()
        _LOGGER.info("Ambilight TV + Hue Sync started (%d channels)", len(chans))

        ent_id = cfg["entertainment_id"].encode()
        hue_lane, extra_lane, switch = _Lane(), _Lane(), _Switch()
        seq, last, last_stats = 0, time.monotonic(), time.monotonic()
        t_start = last
        clock = _Clock(last)
        last_reconnect = -1e9
        paused, before = float(is_paused(self.settings)), float(shows_before(self.settings))  # 0..1, they fade
        chosen = (self.settings.get("pause") or {}).get("fixed")  # the white or color for a paused film, the last one while it fades
        fixed = float(bool(chosen))
        try:
            while not stop.is_set():
                now = time.monotonic()
                dt, last = now - last, now
                if now - latest["t"] > TV_GIVEUP_S:
                    if self.tv.refuses:
                        raise RuntimeError("The TV refuses every request. Unplug it for a minute, then switch it on again")
                    raise RuntimeError(TV_SILENT)
                new = fresh.is_set()
                fresh.clear()  # before `latest` is read, so that nothing newer is missed
                clock.sent(now, new)
                step = dt / PAUSE_FADE_S
                paused = min(1.0, paused + step) if is_paused(self.settings) else max(0.0, paused - step)
                before = min(1.0, before + step) if shows_before(self.settings) else max(0.0, before - step)
                if wanted := (self.settings.get("pause") or {}).get("fixed"):
                    chosen = wanted
                fixed = min(1.0, fixed + step) if wanted else max(0.0, fixed - step)
                s = self.settings
                frame_chans, colors = latest["hue"]
                if colors:
                    cur = [
                        switch.step(c["id"], rgb, max(HUE_FLOOR, self._floors.get(c.get("key", "").split(":")[0], 0)), s)
                        for rgb, c in zip(hue_lane.step(colors, now, dt, s), frame_chans)
                    ]
                    cur = [lift_for_pause(rgb, s, paused) for rgb in cur]
                    if chosen:
                        cur = blend(cur, chosen["hue"], _smoothstep(fixed))
                    k = _smoothstep((now - t_start) / FADE_IN_S) * (1 - _smoothstep(before))
                    if k < 1.0:
                        cur = [
                            [o + k * (v - o) for o, v in zip(self._orig[c["key"]], cur[j])] if c.get("key") in self._orig else cur[j]
                            for j, c in enumerate(frame_chans)
                        ]
                    self.hue_out = {c["id"]: cur[j] for j, c in enumerate(frame_chans)}
                    body = b"".join(
                        struct.pack(">BHHH", c["id"], *[min(65535, int(v * 65535)) for v in cur[j]])
                        for j, c in enumerate(frame_chans)
                    )
                    try:
                        client.send(b"HueStream" + bytes([2, 0, seq & 255, 0, 0, 0, 0]) + ent_id + body)
                        if seq % 10 == 0:
                            client.check()
                        if lost.is_set():
                            raise DTLSError("the bridge no longer reports the entertainment area as streaming")
                    except (DTLSError, OSError) as exc:
                        # The bridge ended the session (it timed out, or another app took the area). Try once to
                        # get it back; a second failure within 30 s means something keeps ending it.
                        if now - last_reconnect < 30:
                            raise RuntimeError(f"the Hue session keeps ending: {exc}") from exc
                        _LOGGER.warning("Hue entertainment session ended (%s), reconnecting", exc)
                        client.close()
                        new_client = reopen()
                        if new_client is None:  # stopped meanwhile
                            break
                        client = new_client
                        lost.clear()
                        last = last_reconnect = time.monotonic()
                    seq += 1
                if latest["extra"]:
                    extra = [lift_for_pause(keep_lit(rgb, EXTRA_FLOOR, s), s, paused) for rgb in extra_lane.step(latest["extra"], now, dt, s)]
                    self.extra_out = blend(extra, chosen["extra"], _smoothstep(fixed)) if chosen else extra
                if now - last_stats > 10 and reads:
                    v = sorted(reads)
                    self.stats = {"tv_reads_per_s": round(len(v) / (now - last_stats), 1), "tv_read_median_ms": round(v[len(v) // 2])}
                    reads.clear()
                    last_stats = now
                    self._on_change()
                clock.wait(fresh)
        finally:
            client.close()
