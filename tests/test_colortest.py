"""TVs that answer with random numbers, that refuse a request now and then, and the test of all color sources."""

import random
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from homeassistant.helpers import entity_registry as er

from custom_components.ambilight_hue_stream import colortest, tv as tv_module, websocket
from custom_components.ambilight_hue_stream.tv import Tv, check_colors, has_colors, random_values, rings

from .conftest import DATA, make_entry
from .test_tv import HOST, SECRETS, Lists, system

SIDES = {"left": 4, "top": 9, "right": 4, "bottom": 0}


def layer(color):
    return {side: {str(i): dict(zip("rgb", color(side, i))) for i in range(n)} for side, n in SIDES.items()}


def noise():
    return layer(lambda side, i: (0, 0, 0) if (side, i) == ("left", 0) else [random.randrange(256) for _ in range(3)])


def cuts():
    """The hardest picture: every read shows another scene, with a strong gradient around the screen."""
    a, b = ([random.randrange(256) for _ in range(3)] for _ in "ab")
    return layer(lambda _, i: [round(x + (y - x) * i / 8) for x, y in zip(a, b)])


def strobe():
    v = random.choice((0, 255))
    return layer(lambda *_: (v, v, v))


@pytest.mark.parametrize(("picture", "found"), [(noise, True), (cuts, False), (strobe, False), (lambda: layer(lambda *_: (0, 0, 0)), False)])
def test_random_values_are_told_from_pictures(picture, found):
    random.seed(1)
    for _ in range(300):
        assert random_values([rings(picture()) for _ in range(8)]) is found


def test_a_checkerboard_that_stays_is_a_picture():
    frame = rings(noise())
    assert not random_values([frame] * 10)


class World:
    """A TV: `get(address, paired)` gives a layer, a status, or an exception. The clock runs only while it is asked."""

    def __init__(self, monkeypatch, get):
        self.now, self.asked = 1000.0, []

        def request(http, method, url, **_):
            address = url.split("://")[1].split(":")[1]
            self.asked.append((self.now, address))
            self.now += 0.01
            found = get(address, bool(http.auth))
            if isinstance(found, Exception):
                raise found
            ok = isinstance(found, dict)
            body = {"layer1": found} if ok and "left" in found else found
            return Mock(status_code=200 if ok else found, text="", headers={"Content-Type": "application/json"}, json=Mock(return_value=body))

        monkeypatch.setattr(requests.Session, "request", request)
        monkeypatch.setattr(tv_module.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(tv_module.time, "sleep", self.sleep)

    def sleep(self, seconds):
        self.now += seconds


REFUSED = requests.ConnectionError("Connection refused")


def test_the_way_that_has_real_colors_is_found(monkeypatch):
    def get(address, paired):
        if address == "1925/5/ambilight/measured":
            return cuts()
        if address.startswith("1926/6/ambilight") and paired:
            return noise() if address.endswith(("measured", "processed")) else 404
        return 401 if address.startswith("1926/6") else 404

    world = World(monkeypatch, get)
    out = colortest.run(Tv(HOST, "tvuser", "tvpass", experimental=True), lambda: False)
    text = "\n".join(out["lines"])
    assert out["found"] == "colors"
    assert "https 1926, version 6, paired, measured: RANDOM VALUES, 20 reads (20 different), pixels 4/9/4/0" in text
    assert "measured, every 2 s: RANDOM VALUES, 8 reads" in text
    assert "https 1926, version 6, paired, cached: 2x HTTP 404" in text
    assert "https 1926, version 6, not paired, measured: 2x HTTP 401" in text
    assert "http 1925, version 5, paired, measured: colors" in text
    assert not any(s in str(out) for s in SECRETS)
    assert any(len(x.split("|")) == 4 and len(x) == 17 * 6 + 3 for x in out["raw"])
    assert not any("lounge" in a for _, a in world.asked)
    times = [t for t, _ in world.asked]
    assert min(b - a for a, b in zip(times, times[1:])) >= 0.05 and times[-1] - times[0] < colortest.LIMIT_S + 20
    assert max(sum(t <= x < t + 1 for x in times) for t in times) <= 6


@pytest.mark.parametrize("closed", [True, False])
def test_a_tv_that_stops_answering_is_left_alone(monkeypatch, closed):
    asked = []

    def get(address, paired):
        asked.append(address)
        if len(asked) > 40:
            return REFUSED if closed else requests.ReadTimeout()
        return noise()

    World(monkeypatch, get)
    out = colortest.run(Tv(HOST, "tvuser", "tvpass"), lambda: False)
    assert out["lines"][-1] == "The TV does not answer any more"
    assert len(asked) < 60


def test_a_closed_port_is_tried_only_once_and_the_sync_ends_the_test(monkeypatch):
    world = World(monkeypatch, lambda address, _: REFUSED if address.startswith("1925") else noise())
    assert "port closed" in str(colortest.run(Tv(HOST, "u", "p"), lambda: False)["lines"])
    assert sum(a.startswith("1925") for _, a in world.asked) == 1
    out = colortest.run(Tv(HOST, "u", "p"), lambda: True)
    assert out["lines"] == ["Ended early: the sync was started"] and out["found"] == "none"


@pytest.mark.parametrize(("scrambled", "different"), [(True, "1 different"), (False, "15 different")])
def test_plain_colors_show_whether_the_values_follow_a_rule(monkeypatch, scrambled, different):
    key = iter(range(10**6))

    def get(address, paired):
        if address.endswith("processed"):
            return 404
        n = 0 if scrambled else next(key)
        return layer(lambda side, i: [(v ^ hash((n, side == "top", i, k))) & 255 for k, v in enumerate((255, 0, 0))])

    World(monkeypatch, get)
    lines = colortest.capture(Tv(HOST, "tvuser", "tvpass"), "red")
    assert lines[0].startswith("red, measured: 15 reads, " + different) and lines[-1] == "red, processed: no colors"
    assert lines[1].startswith("0 ms ") and len(lines[1].split()[-1]) == 17 * 6 + 3 and len(lines) == 17


def test_random_values_are_not_called_colors_in_the_report(monkeypatch):
    World(monkeypatch, lambda *_: noise())
    check = check_colors(Tv(HOST, "u", "p", experimental=True))
    assert {c["status"] for c in check.values()} == {"noise"} and not has_colors(check)


def test_a_single_refusal_does_not_end_the_pairing(monkeypatch):
    tv = Lists(monkeypatch, measured=layer(lambda *_: (9, 9, 9)))
    good = tv.layers["measured"]
    for _ in range(50):  # every other request is refused, for minutes
        tv.read()
        tv.layers["measured"] = 401
        with pytest.raises(tv_module.TvRefusedOnce):
            tv.read()
        tv.now += 5
        tv.layers["measured"] = good


async def test_the_source_test_through_the_panel(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    handler = websocket.ws_report
    asked = handler._ws_schema({"id": 1, "type": "ambilight_hue_stream/report", "sources": True})
    assert handler._ws_schema({"id": 1, "type": "ambilight_hue_stream/report"})["sources"] is False
    result = {"found": "noise", "lines": ["a line"], "about": ["powerstate: On"], "raw": ["00ff"]}
    info = {**system(nested="Linux"), "softwareversion": "TPM267E_V167"}
    connection = Mock()
    with patch.object(colortest, "run", return_value=result), patch.object(requests.Session, "request", return_value=Mock(status_code=200, json=lambda: info)):
        await handler.__wrapped__(hass, connection, asked)
    answer = connection.send_result.call_args[0][1]
    assert answer["found"] == "noise"
    assert all(x in answer["report"] for x in ("a line", "powerstate: On", "00ff", "System: Linux, API 6.1, software TPM267E_V167"))
    assert not any(s in answer["report"] for s in (*SECRETS, DATA["hue_host"]))
    with patch.object(colortest, "capture", return_value=["red: 1"]) as capture:
        await handler.__wrapped__(hass, connection, handler._ws_schema({"id": 2, "type": "ambilight_hue_stream/report", "capture": "red"}))
    assert connection.send_result.call_args[0][1] == {"lines": ["red: 1"]} and capture.call_args[0][1] == "red"
    entry.runtime_data.streamer.running = True
    await handler.__wrapped__(hass, connection, asked)
    assert "Stop the sync first" in connection.send_error.call_args[0][2]
    entry.runtime_data.streamer.running = False


async def test_the_colors_are_shown_on_the_tv_and_read(hass, integration, monkeypatch):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    registry = er.async_get(hass)
    for platform, name, state, more in (
        ("cast", "streamer", "idle", {}), ("cast", "speaker", "idle", {"device_class": "speaker"}),
        ("dlna_dmr", "tv", "unavailable", {}), ("sonos", "other", "idle", {}),
    ):
        registry.async_get_or_create("media_player", platform, name, suggested_object_id=name)
        hass.states.async_set(f"media_player.{name}", state, more)
    assert [p["entity_id"] for p in mgr.picture_players()] == ["media_player.streamer"]
    events = []

    async def played(call):
        events.append(call.data.get("media_content_id", call.service).split("/")[-1])

    hass.services.async_register("media_player", "play_media", played)
    hass.services.async_register("media_player", "media_stop", played)
    monkeypatch.setattr(colortest, "FIRST_SHOW_S", 0)
    monkeypatch.setattr(colortest, "SHOW_S", 0)
    monkeypatch.setattr(colortest, "capture", lambda tv, color: events.append(color) or [f"{color} read"])
    connection = Mock(user=Mock(is_admin=True))
    ask = {"id": 1, "type": "ambilight_hue_stream/report", "show_on": "media_player.streamer"}
    await websocket.ws_report.__wrapped__(hass, connection, websocket.ws_report._ws_schema(ask))
    captures = connection.send_result.call_args[0][1]["captures"]
    assert events == [x for c in colortest.SHOWN for x in (f"{c}.png", c)] + ["media_stop"]
    assert set(captures) == set(colortest.PLAIN) and captures["red"].count("red read") == 2 and captures["blue"].count("blue read") == 1
    for color in colortest.PLAIN:
        assert (Path(colortest.__file__).parent / "frontend" / "colors" / f"{color}.png").read_bytes().startswith(b"\x89PNG")
    connection.user.is_admin = False
    await websocket.ws_report.__wrapped__(hass, connection, websocket.ws_report._ws_schema(ask))
    assert connection.send_error.call_args[0][1] == "unauthorized"
    with pytest.raises(ValueError):
        await mgr.async_show_and_capture("media_player.other")
    events.clear()
    monkeypatch.setattr(colortest, "capture", Mock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        await mgr.async_show_and_capture("media_player.streamer")
    assert events[-1] == "media_stop"  # the last color does not stay on the screen
