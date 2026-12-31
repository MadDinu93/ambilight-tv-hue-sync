"""Try every way to read the colors of the TV, for TVs whose usual color list is useless (issue #8).

A 65PQS9001 with Titan OS answers with random numbers. This looks whether another list, another version of the interface,
HTTP instead of HTTPS, no pairing, or asking less often gives real colors. It only reads, one request at a time and at most
five a second. `ambilight/lounge` is left out on purpose: it is reported to hang the interface of some TVs.
The report also gets a few raw answers, to see whether the numbers follow a pattern. They are only colors.
Blocking; runs in the executor for about two minutes at most.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import requests

from .tv import MEASURED, NOISE_FRAMES, PROCESSED, Tv, movement, random_values, rings, unauthorized

_LOGGER = logging.getLogger(__name__)

CACHED = "cached"
INTERFACES = (("https", 1926), ("http", 1925))
VERSIONS = (6, 5, 1)
READ_S, READS = 0.2, 20  # from the start of one read to the next, and how many
SLOW_READ_S, SLOW_READS = 2.0, NOISE_FRAMES + 2  # does the TV need more time between two requests?
TIMEOUT_S = 3
LIMIT_S = 150  # no further way is tried after this long
RAW, RAW_USUAL = 2, 6  # answers in a row that are written out, and for the lists of the way that is normally used
ABOUT = ("powerstate", "ambilight/power", "ambilight/mode", "ambilight/topology", "ambilight/currentconfiguration")
FAILURES = 3  # requests in a row without an answer: this way is given up


PLAIN = ("black", "white", "red", "green", "blue")
SHOWN = (*PLAIN, "red", "black")  # two come again: do they give the same numbers as before?
FIRST_SHOW_S, SHOW_S = 10, 5  # how long a color is on the screen before it is read; the player has to start for the first
SHOWS_PICTURES = ("cast", "dlna_dmr")  # integrations whose players show a picture they are sent
CAPTURE = {MEASURED: 15, PROCESSED: 5}  # answers written out for every plain color


def _hex(frame: list) -> str:
    return "|".join("".join(f"{v:02x}" for p in side for v in p) for side in frame)


def _closed(exc: requests.RequestException) -> bool:
    return isinstance(exc, requests.ConnectionError) and "refused" in str(exc).lower()


def sample(tv: Tv, name: str, wait: float = READ_S, reads: int = READS) -> dict[str, Any]:
    """Read one list for a while and say what it holds."""
    frames, times, answers, failed, shape = [], [], Counter(), 0, ""
    with tv.session() as http:
        for i in range(reads):
            start = time.monotonic()
            try:
                response = http.get(tv.url(f"ambilight/{name}"), timeout=TIMEOUT_S)
            except requests.RequestException as exc:
                if _closed(exc):
                    return {"status": "closed"}
                failed += 1
                answers["no answer"] += 1
                if failed >= FAILURES:
                    break
                time.sleep(1)
                continue
            failed = 0
            if response.status_code != 200 or unauthorized(response):
                answers[f"HTTP {401 if response.status_code == 200 else response.status_code}"] += 1
            else:
                try:
                    data = response.json()
                    frames.append(rings(data["layer1"]))
                    shape = shape or _shape(response, data)
                    times.append((time.monotonic() - start) * 1000)
                except (ValueError, KeyError, TypeError, AttributeError):
                    answers["unusable answer"] += 1
            time.sleep(max(0.05, wait - (time.monotonic() - start)))
            if not frames and i >= 1:
                break  # it does not have this list, or does not let us in
    out: dict[str, Any] = {"status": "none", "others": dict(answers)}
    values = [v for frame in frames for side in frame for pixel in side for v in pixel]
    if not values:
        return out
    step, neighbors = movement(frames)
    return out | {
        "status": "noise" if random_values(frames) else "colors" if any(values) else "black",
        "reads": len(frames),
        "sides": [len(side) for side in frames[-1]],
        "different": len({str(f) for f in frames}),
        "average": round(statistics.fmean(values)),
        "max": max(values),
        "step": round(step),
        "neighbors": round(neighbors),
        "ms": round(statistics.median(times)),
        "shape": shape,
        "raw": [_hex(frame) for frame in frames[:RAW_USUAL]],
    }


def _safe(text: Any, length: int) -> str:
    """Text of the TV without anything that could be long enough to identify it."""
    return re.sub(r"[\w+/=-]{33,}", "...", re.sub(r"[^\x20-\x7e]", "", str(text)))[:length]


def _shape(response: requests.Response, data: dict) -> str:
    """How an answer looks apart from its colors: a TV that scrambles them might tell so here."""
    layer = data["layer1"]
    pixel = next((c for side in layer.values() for c in (side or {}).values()), {})
    kind = _safe(response.headers.get("Content-Type"), 40)
    return f"keys {_safe(list(data), 80)}, sides {_safe(list(layer), 80)}, pixel {_safe(list(pixel), 60)}, type {kind}, headers {_safe(sorted(response.headers), 200)}"


def about(tv: Tv) -> list[str]:
    """What the TV says about its Ambilight, as it says it."""
    out = []
    with tv.session() as http:
        for path in ABOUT:
            try:
                response = http.get(tv.url(path), timeout=TIMEOUT_S)
                answer = json.dumps(response.json()) if response.status_code == 200 else f"HTTP {response.status_code}"
            except ValueError:  # also that of requests
                answer = "unusable answer"
            except requests.RequestException:
                answer = "no answer"
            out.append(f"{path}: {_safe(answer, 300)}")
            time.sleep(READ_S)
    return out


def line(result: dict[str, Any]) -> str:
    others = ", ".join(f"{n}x {what}" for what, n in result.get("others", {}).items())
    if result["status"] == "closed":
        return "port closed"
    if result["status"] == "none":
        return others or "empty"
    what = {"noise": "RANDOM VALUES", "colors": "colors", "black": "only zeros"}[result["status"]]
    return (
        f"{what}, {result['reads']} reads ({result['different']} different), pixels {'/'.join(map(str, result['sides']))}, "
        f"average {result['average']}, highest {result['max']}, change between reads {result['step']}, "
        f"between neighbors {result['neighbors']}, {result['ms']} ms" + (f", also {others}" if others else "")
    )


def capture(tv: Tv, color: str) -> list[str]:
    """What the TV answers while the whole screen shows a plain color that is known.

    Scrambled colors give themselves away here: the same picture then gives the same numbers, or numbers that follow a rule.
    """
    out = []
    with tv.session() as http:
        for name, reads in CAPTURE.items():
            began, frames, times, failed = time.monotonic(), [], [], 0
            for _ in range(reads):
                start = time.monotonic()
                try:
                    response = http.get(tv.url(f"ambilight/{name}"), timeout=TIMEOUT_S)
                    frames.append(rings(response.json()["layer1"]))
                    times.append(round((start - began) * 1000))
                except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
                    failed += 1
                    if failed >= FAILURES:
                        break
                time.sleep(max(0.05, READ_S - (time.monotonic() - start)))
            pixels = [p for frame in frames for side in frame for p in side]
            if not pixels:
                out.append(f"{color}, {name}: no colors")
                continue
            mean = "/".join(str(round(statistics.fmean(p[i] for p in pixels))) for i in range(3))
            kinds = len({_hex(f) for f in frames})
            out.append(f"{color}, {name}: {len(frames)} reads, {kinds} different, average red/green/blue {mean}, {failed} failed")
            out.extend(f"{t} ms {_hex(f)}" for t, f in zip(times, frames))
    return out


def run(tv: Tv, stop: Callable[[], bool]) -> dict[str, Any]:
    """{"found": the best that was seen, "lines": the text for the report}. `stop` tells that the test has to end."""
    until = time.monotonic() + LIMIT_S
    lines: list[str] = []
    raw: list[str] = []
    seen: set[str] = set()
    closed: set[tuple[str, int]] = set()

    def ended() -> bool:
        return stop() or time.monotonic() > until

    def way(scheme: str, port: int, version: int, paired: bool) -> Tv:
        user, password = (tv.user, tv.password) if paired else (None, None)
        return Tv(tv.host, user, password, scheme=scheme, port=port, version=version)

    def attempt(one: Tv, name: str, **pace: Any) -> dict[str, Any] | None:
        """None: the TV answers nothing at all any more."""
        result = sample(one, name, **pace)
        seen.add(result["status"])
        slow = ", every 2 s" if pace else ""
        title = f"{one.scheme} {one.port}, version {one.version}, {'paired' if one.user else 'not paired'}, {name}{slow}"
        lines.append(f"{title}: {line(result)}")
        _LOGGER.debug("%s", lines[-1])
        if result["status"] in ("noise", "colors"):
            raw.extend([f"{title}: {result['shape']}", *result["raw"][: RAW_USUAL if one is tv else RAW]])
        if "no answer" in result.get("others", {}):
            time.sleep(3)  # give it a break, then see whether the way that is known to work still does
            if sample(tv, MEASURED, reads=2)["status"] in ("none", "closed"):
                return None
        if result["status"] == "closed" and (one.scheme, one.port) == (tv.scheme, tv.port):
            return None  # it did answer there: its interface is gone
        return result

    def all_ways() -> None:
        usual = (tv.scheme, tv.port, tv.version)
        for name in (MEASURED, PROCESSED, CACHED):
            if ended() or attempt(tv, name) is None:
                return
        if ended() or attempt(tv, MEASURED, wait=SLOW_READ_S, reads=SLOW_READS) is None:
            return
        others = [(*i, v) for i in INTERFACES for v in VERSIONS if (*i, v) != usual]
        for scheme, port, version in (usual, *others):
            for paired in (True, False):
                if (paired and (not tv.user or (scheme, port, version) == usual)) or (not tv.user and (scheme, port, version) == usual):
                    continue  # there is no pairing, or it was tried above
                one = way(scheme, port, version, paired)
                for name in (MEASURED, PROCESSED):
                    if (scheme, port) in closed:
                        break
                    if ended() or (result := attempt(one, name)) is None:
                        return
                    if result["status"] == "closed":
                        closed.add((scheme, port))
                    elif result["status"] == "none":
                        break  # this version does not exist, or does not let us in

    before = about(tv)
    all_ways()
    if stop():
        lines.append("Ended early: the sync was started")
    elif time.monotonic() > until:
        lines.append("Ended early: it took too long")
    elif seen and sample(tv, MEASURED, reads=2)["status"] in ("none", "closed"):
        lines.append("The TV does not answer any more")
    return {"found": next((s for s in ("colors", "noise", "black") if s in seen), "none"), "lines": lines, "about": before, "raw": raw}
