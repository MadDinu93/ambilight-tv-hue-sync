"""How a TV is asked: where it answers, which of its two color lists is usable, and how often it may be asked.

Google TVs answer with HTTPS on port 1926 after pairing with a PIN; that is the default here. Titan OS TVs do the same
but may only fill `processed`, and older sets answer with HTTP on port 1925, mostly without a PIN.
Everything here does blocking network I/O and must run in the executor or a thread of its own.
"""

from __future__ import annotations

import logging
import statistics
import time
from collections.abc import Mapping
from typing import Any, NoReturn

import requests
from requests.auth import HTTPDigestAuth

from .const import CONF_TV_API, CONF_TV_HOST, CONF_TV_PASS, CONF_TV_USER
from .zones import SIDES

_LOGGER = logging.getLogger(__name__)

# `measured` is the edge of the picture, `processed` what the TV makes of it for its own LEDs.
MEASURED, PROCESSED = "measured", "processed"
SWITCH_AFTER_S = 5  # only zeros for this long, on a TV that never showed a color: the other list is tried
MEASURED_AGAIN_S = 10  # while `processed` is used: how often `measured` is asked whether it has colors after all
FAILED_TRY_S = 300  # the other list got no answer: asking may upset the TV, so not again soon
# Some Titan OS TVs of 2026 answer with random numbers (issue #8). Those differ by 85 on average, from one read to the next as
# well as from one pixel to its neighbor. In a picture neighbors look alike, and it does not change completely all the time.
NOISE_LEVEL, NOISE_FRAMES = 55, 6  # both have to differ by this much, in so many reads
# A TV may refuse a single request (issue #8 again): a new pairing is only asked for after so many refusals in a row, and
# this long after the first one.
REFUSALS, REFUSED_S = 3, 10
NO_COLORS_S = 120  # after this long without a single color the panel says so
READ_GAP_S = 30  # a pause this long means the TV was off, so its zeros are counted from the start again

FAST_S = 0.03  # pause between two reads: about 25 a second
# A Google TV of 2024 was measured to have about 48 new colors a second, and to answer as quickly as ever when read twice as
# often as that. So a TV that answers quickly is read about 40 times a second, after a while in which it proves to cope.
FASTEST_S, FASTEST_PERIOD_S = 0.012, 0.022  # the pause then, and at least this from the start of one read to the next
QUICK_MS, SLOW_MS = 30, 100  # an answer within the first allows it; one slower than the second speaks against it
PROOF = 100  # quick answers in a row (nearly) for every step from FAST_S to FASTEST_S
STEP_S = 0.003
SLOW_ANSWERS = 4  # so many slow answers close together, and it is read as before for a while
# Slow answers may only come from a change of the input, so reading faster is tried again after this many quick answers
# (about 5 minutes). Each time that goes wrong the wait doubles, up to the second number (over an hour). A long time
# (the third, about 10 minutes) of reading faster without trouble makes it short again.
REST, REST_MAX, WENT_WELL = 7500, 120000, 24000
# Titan OS TVs have been reported to refuse everything (until they are unplugged) after too many requests, and to have
# new colors only every 0.1 s. One has been read about 7 times a second for days, so they are not asked much faster.
CAREFUL_S, CAREFUL_MIN_S = 0.25, 0.1  # from the start of one read to the next: at first, and at best


class TvAuthError(Exception):
    """The TV no longer knows this pairing."""


class TvRefusedOnce(requests.RequestException):
    """The TV refused a request; not yet reason enough to believe that it forgot the pairing."""


def rings(layer: dict) -> list[list[tuple[int, int, int]]]:
    """The pixels of an answer, side by side and in their order."""
    return [[tuple(c[k] for k in "rgb") for _, c in sorted((layer.get(s) or {}).items(), key=lambda x: int(x[0]))] for s in SIDES]


def movement(frames: list[list[list[tuple[int, int, int]]]]) -> tuple[float, float]:
    """How much the values differ from one read to the next, and from one pixel to its neighbor (medians over the reads)."""

    def differ(pairs) -> float | None:
        values = [abs(a - b) for one, two in pairs for a, b in zip(one, two)]
        return statistics.fmean(values) if values else None

    steps = [differ((a, b) for x, y in zip(one, two) for a, b in zip(x, y)) for one, two in zip(frames, frames[1:])]
    neighbors = [differ(pair for side in frame for pair in zip(side, side[1:])) for frame in frames]
    return tuple(statistics.median([v for v in values if v is not None] or [0.0]) for values in (steps, neighbors))


def random_values(frames: list[list[list[tuple[int, int, int]]]]) -> bool:
    return len(frames) >= NOISE_FRAMES and min(movement(frames)) >= NOISE_LEVEL


def lit(layer: Any) -> bool:
    """Whether any pixel of this answer has a color."""
    try:
        return any(c[k] > 0 for side in layer.values() for c in (side or {}).values() for k in "rgb")
    except (AttributeError, KeyError, TypeError):  # an odd answer
        return False


def unauthorized(response: requests.Response) -> bool:
    """Some TVs say "Unauthorized" on a web page with status 200 instead of answering 401."""
    return response.status_code == 401 or (isinstance(response.text, str) and "unauthorized" in response.text[:2000].lower())


class Pace:
    """The pause between two reads. A Google TV that answers quickly is read more often after a while; others start slowly."""

    def __init__(self, careful: bool) -> None:
        self.careful = careful
        self.wait = CAREFUL_S if careful else FAST_S
        self.period = CAREFUL_S
        self._floor = CAREFUL_MIN_S
        self._pause = FAST_S
        self._quick = 0  # quick answers since the last step
        self._slow = 0.0  # slow answers (an error counts double), each forgotten after 200 others
        self._rest = 0  # reading faster did not go well: quick answers to wait for before it is tried again
        self._next_rest = REST
        self._well = 0  # quick answers while reading as fast as it gets

    def answered(self, took_ms: float) -> None:
        if not self.careful:
            # Older Android TVs are reported to get slow when they are asked too much: one that already is gets a break.
            if took_ms > SLOW_MS:
                self._doubt()
            else:
                self._slow = max(0.0, self._slow - 0.005)
                if took_ms <= QUICK_MS and self._rest:
                    self._rest -= 1
                elif took_ms <= QUICK_MS:
                    self._quick += 1
                    if self._pause <= FASTEST_S:
                        self._well += 1
                        if self._well >= WENT_WELL:
                            self._next_rest = REST
                    if self._quick >= PROOF:
                        self._quick, self._pause = 0, max(FASTEST_S, self._pause - STEP_S)
            if took_ms >= 150:
                self.wait = took_ms / 2000
            elif took_ms > QUICK_MS:
                self.wait = FAST_S
            else:
                self.wait = max(self._pause, min(FAST_S, FASTEST_PERIOD_S - took_ms / 1000))
            return
        if took_ms > 300:
            self.period = min(1.0, self.period * 1.5)
        elif took_ms < 150:
            self.period = max(self._floor, self.period * 0.9)
        self.wait = max(FAST_S, self.period - took_ms / 1000)

    def _doubt(self, weight: int = 1) -> None:
        self._quick = self._well = 0
        self._slow += weight
        if self._slow >= SLOW_ANSWERS and self._pause < FAST_S:
            self._pause, self._rest, self._slow = FAST_S, self._next_rest, 0.0
            self._next_rest = min(REST_MAX, self._next_rest * 2)

    def failed(self) -> None:
        if not self.careful:
            self._doubt(2)
            self._pause = FAST_S  # and proves itself again, unless this happens too often
        if self.careful:  # and do not get quite as fast again as when it went wrong
            self._floor = min(CAREFUL_S, max(self._floor, self.period * 1.5))
            self.period = self.wait = 0.5


class Tv:
    """One TV. `source` and `no_colors` change while it is read."""

    def __init__(
        self, host: str, user: str | None = None, password: str | None = None, *,
        scheme: str = "https", port: int = 1926, version: int = 6, platform: str = "", experimental: bool = False,
    ) -> None:
        self.host, self.user, self.password = host, user, password
        self.scheme, self.port, self.version = scheme, port, version
        self.platform, self.experimental = platform, experimental
        self.source = MEASURED
        self.no_colors = False
        self.refuses = False  # it answers, but with "forbidden" or "not found" to what worked before
        self._refusals, self._refused_at = 0, 0.0
        self._any_color = False  # some list showed a color
        self._settled = False  # `measured` did: it is never left again, because a black scene is black in it too
        self._black_since: float | None = None
        self._last_read = -1e9
        self._try_due = 0.0

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> Tv:
        """The TV of a config entry. Entries without `tv_api` use the defaults."""
        return cls(data[CONF_TV_HOST], data.get(CONF_TV_USER), data.get(CONF_TV_PASS), **(data.get(CONF_TV_API) or {}))

    def saved(self) -> dict[str, Any]:
        """What `from_data` needs to talk to this TV in the same way."""
        return {k: getattr(self, k) for k in ("scheme", "port", "version", "platform", "experimental")}

    def url(self, path: str) -> str:
        return f"{self.scheme}://{self.host}:{self.port}/{self.version}/{path}"

    def session(self) -> requests.Session:
        http = requests.Session()
        http.verify = False  # self-signed certificate
        if self.user:
            http.auth = HTTPDigestAuth(self.user, self.password)
        return http

    def pace(self) -> Pace:
        return Pace(self.experimental)

    def _get(self, http: requests.Session, source: str, timeout: float) -> dict | None:
        response = http.get(self.url(f"ambilight/{source}"), timeout=timeout)
        if response.status_code == 401:
            self._refused()
        self.refuses = response.status_code in (403, 404)
        try:
            layer = response.json()["layer1"]
        except (ValueError, KeyError, TypeError, IndexError):
            if unauthorized(response):
                self._refused()
            return None
        self._refusals = 0
        return layer

    def _refused(self) -> NoReturn:
        now = time.monotonic()
        if not self._refusals or now - self._refused_at > READ_GAP_S * 2:
            self._refusals, self._refused_at = 0, now
        self._refusals += 1
        _LOGGER.debug("the TV refused a request (%d in a row, %.0f s)", self._refusals, now - self._refused_at)
        if self._refusals >= REFUSALS and now - self._refused_at >= REFUSED_S:
            raise TvAuthError
        raise TvRefusedOnce("the TV refused a request")

    def _try(self, http: requests.Session, source: str, timeout: float) -> dict | None:
        try:
            return self._get(http, source, timeout)
        except (requests.RequestException, TvAuthError):
            self._try_due = time.monotonic() + FAILED_TRY_S
            return None

    def read(self, http: requests.Session, timeout: float = 2) -> dict:
        """The pixels around the picture, from the list that has colors."""
        layer = self._get(http, self.source, timeout)
        now = time.monotonic()
        if now - self._last_read > READ_GAP_S:
            self._black_since = None
        self._last_read = now
        if not self._settled:
            layer = self._choose(http, layer, now, timeout)
        if layer is None:
            raise ValueError("no Ambilight colors in the answer of the TV")
        return layer

    def _choose(self, http: requests.Session, layer: dict | None, now: float, timeout: float) -> dict | None:
        """Move to the other list if only that one has colors. `measured` wins as soon as it shows any."""
        if lit(layer):
            self._any_color, self.no_colors, self._black_since = True, False, None
            if self.source == MEASURED:
                self._settled = True
            elif now >= self._try_due:
                self._try_due = now + MEASURED_AGAIN_S
                if lit(measured := self._try(http, MEASURED, timeout)):
                    self.source, self._settled = MEASURED, True
                    return measured
            return layer
        if self._black_since is None:
            self._black_since = now
            self._try_due = max(self._try_due, now + SWITCH_AFTER_S)
        elif now - self._black_since >= NO_COLORS_S and not self._any_color:
            self.no_colors = True
        if now >= self._try_due:
            self._try_due = now + SWITCH_AFTER_S
            other = PROCESSED if self.source == MEASURED else MEASURED
            # Asked once more afterwards: the picture may have stopped being black just between the two requests.
            if lit(found := self._try(http, other, timeout)) and not lit(self._try(http, self.source, timeout)):
                self.source, self._black_since = other, None
                self._any_color, self.no_colors = True, False
                self._settled = other == MEASURED
                return found
        return layer


# ------------------------------------------------------------------------------------------- color check
def _check_source(tv: Tv, http: requests.Session, source: str, pace: Pace, seconds: float) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "no_answer"}
    times: list[float] = []
    first, last, top, changes, failures = None, None, 0, 0, 0
    frames: list = []
    levels: list[int] = []  # the strongest channel of every pixel: how bright the TV reports its colors
    end = time.monotonic() + seconds
    while time.monotonic() < end and failures < 2:
        start = time.perf_counter()
        try:
            response = http.get(tv.url(f"ambilight/{source}"), timeout=2)
        except requests.RequestException:
            failures += 1
            pace.failed()
            time.sleep(pace.wait)
            continue
        took = (time.perf_counter() - start) * 1000
        if response.status_code != 200:
            return {"status": "refused" if response.status_code == 401 else "missing", "http": response.status_code}
        try:
            layer = response.json()["layer1"]
            sides = [len(layer.get(side) or {}) for side in SIDES]
            pixels = [tuple(c[k] for k in "rgb") for side in layer.values() for c in (side or {}).values()]
            top = max([top, *(v for p in pixels for v in p)])
            frames.append(rings(layer))
        except (ValueError, KeyError, TypeError, AttributeError):
            return {"status": "refused" if unauthorized(response) else "missing", "http": 200}
        failures = 0
        levels += [max(p) for p in pixels]
        if first is None:  # its time is mostly the connection being set up
            first = time.monotonic()
        else:
            times.append(took)
            changes += pixels != last
            pace.answered(took)
        last = pixels
        out = {"status": "colors" if top else "black", "pixels": len(pixels), "sides": sides, "max": top, "changing": changes > 0}
        out["average"] = round(statistics.fmean(levels)) if levels else 0
        time.sleep(pace.wait)
    if random_values(frames):
        out["status"] = "noise"
    if times:
        out["ms"] = round(statistics.median(times))
        out["per_s"] = round(1 / (statistics.median(times) / 1000 + pace.wait))
        out["new_per_s"] = round(changes / (time.monotonic() - first), 1)
    return out


def check_colors(tv: Tv, seconds: float = 2.5) -> dict[str, dict]:
    """Read both lists for a moment: {"measured": {...}, "processed": {...}}. Takes about 5 s, 9 s at most."""
    pace = tv.pace()
    with tv.session() as http:
        return {source: _check_source(tv, http, source, pace, seconds) for source in (MEASURED, PROCESSED)}


def has_colors(check: dict[str, dict]) -> bool:
    return any(c["status"] == "colors" for c in check.values())


def check_details(check: dict[str, dict]) -> str:
    """The check in numbers, readable in any language."""
    out = []
    for source, c in check.items():
        if c["status"] in ("colors", "black", "noise"):
            parts = ["random values"] if c["status"] == "noise" else []
            parts += [f"{c['pixels']} px", f"max {c['max']}"]
            if "ms" in c:
                parts += [f"{c['per_s']}/s", f"{c['ms']} ms"]
        else:
            parts = [f"HTTP {c['http']}"] if "http" in c else ["-"]
        out.append(f"`{source}`: {' · '.join(parts)}")
    return "\n\n".join(out)
