"""The DTLS client against a small server, and the streaming thread against a fake TV and bridge."""

import hashlib
import os
import socket
import struct
import threading
import time
from unittest.mock import Mock, patch

import pytest
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from custom_components.ambilight_hue_stream import const, dtls, hue_http, streamer

from .conftest import DATA, PKG
from .test_logic import ring

PSK = bytes(range(16))


# ---------------------------------------------------------------- DTLS
class Server(threading.Thread):
    """One DTLS 1.2 PSK handshake, then one application record. `lose`: how many ClientHellos are ignored first."""

    def __init__(self, lose=0, skip_hello=False):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.lose, self.skip_hello = lose, skip_hello
        self.identity = self.received = self.finished_ok = None
        self.start()

    @staticmethod
    def record(ctype, payload, epoch=0, seq=0):
        return bytes([ctype]) + dtls.VERSION + struct.pack(">H", epoch) + seq.to_bytes(6, "big") + struct.pack(">H", len(payload)) + payload

    @staticmethod
    def message(htype, seq, body):
        size = len(body).to_bytes(3, "big")
        return bytes([htype]) + size + struct.pack(">H", seq) + b"\0\0\0" + size + body

    @staticmethod
    def records(data):
        while data:
            size = struct.unpack(">H", data[11:13])[0]
            yield data[0], data[3:11], data[13 : 13 + size]
            data = data[13 + size :]

    def run(self):
        for _ in range(self.lose):
            self.sock.recvfrom(4096)
        _, addr = self.sock.recvfrom(4096)
        self.sock.sendto(self.record(22, self.message(3, 0, b"\xfe\xfd\x04cook")), addr)
        while True:
            _, _, hello = next(self.records(self.sock.recv(4096)))
            if b"cook" in hello:
                break
        client_random, server_random = hello[14:46], os.urandom(32)
        sh = self.message(2, 1, dtls.VERSION + server_random + b"\0" + dtls.SUITE + b"\0")
        done = self.message(14, 2, b"")
        self.sock.sendto((b"" if self.skip_hello else self.record(22, sh)) + self.record(22, done, seq=1), addr)
        if self.skip_hello:
            return
        cke, _, finished = self.records(self.sock.recv(4096))
        self.identity = cke[2][14:]
        zero, size = b"\0" * len(PSK), struct.pack(">H", len(PSK))
        master = dtls._prf(size + zero + size + PSK, b"master secret", client_random + server_random, 48)
        keys = dtls._prf(master, b"key expansion", server_random + client_random, 40)

        def decrypt(rec):
            ctype, seq, body = rec
            aad = seq + bytes([ctype]) + dtls.VERSION + struct.pack(">H", len(body) - 24)
            return AESGCM(keys[:16]).decrypt(keys[32:36] + body[:8], body[8:], aad)

        verify = dtls._prf(master, b"client finished", hashlib.sha256(hello + sh + done + cke[2]).digest(), 12)
        self.finished_ok = decrypt(finished)[12:] == verify
        self.sock.sendto(self.record(20, b"\1") + self.record(22, b"x" * 40, epoch=1), addr)
        self.received = decrypt(next(self.records(self.sock.recv(4096))))


@pytest.mark.parametrize("lose", [0, 1])
def test_dtls_handshake_and_data(socket_enabled, lose):
    server = Server(lose)
    client = dtls.DTLSClient("127.0.0.1", server.port, "appid", PSK)
    client.connect()
    client.send(b"HueStream")
    server.join(5)
    client.close()
    assert server.identity == b"appid"
    assert server.finished_ok
    assert server.received == b"HueStream"


def test_dtls_lost_server_hello_is_a_dtls_error(socket_enabled):
    server = Server(skip_hello=True)
    client = dtls.DTLSClient("127.0.0.1", server.port, "appid", PSK)
    with pytest.raises(dtls.DTLSError):
        client.connect()
    client.close()


# ---------------------------------------------------------------- streaming thread
AREA = {
    "channels": [{"channel_id": 0, "position": {"x": 0, "y": 0, "z": 0}, "members": [{"service": {"rid": "ent"}}]}],
    "light_services": [],
    "status": "active",
}


def answer(status=200, data=None):
    return Mock(status_code=status, ok=status < 400, text="", json=Mock(return_value=data))


class Bridge:
    """Stands in for every session to the Hue bridge."""

    def __init__(self, start_status=200):
        self.actions, self.start_status = [], start_status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    close = __exit__

    def get(self, url, **_):
        return answer(data={"data": [AREA] if "entertainment_configuration" in url else []})

    def put(self, url, json=None, **_):
        self.actions.append(json["action"])
        return answer(self.start_status if json["action"] == "start" else 200)


@pytest.fixture
def make(monkeypatch):
    made = []

    def build(bridge, client=None, tv=None):
        monkeypatch.setattr(hue_http, "session_for", lambda cfg: bridge)
        monkeypatch.setattr(streamer, "DTLSClient", client or Mock())
        monkeypatch.setattr(streamer, "OPEN_RETRY_S", 0.01)
        monkeypatch.setattr(requests.Session, "get", tv or (lambda *a, **k: answer(data={"layer1": ring()})))
        s = streamer.Streamer(DATA, {**const.DEFAULT_PRESETS["game"], "tv": const.TV_STYLE_DEFAULT}, Mock())
        made.append(s)
        return s

    yield build
    for s in made:
        s.stop(wait=True)


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def test_streams_and_stops(make):
    bridge, client = Bridge(), Mock()
    s = make(bridge, Mock(return_value=client))
    s.start()
    wait_for(lambda: client.send.called)
    assert client.send.call_args[0][0].startswith(b"HueStream") and s.established
    s.stop(wait=True)
    assert not s.running and s.error is None
    assert bridge.actions == ["start", "stop"]


def test_first_connection_is_tried_again(make):
    client = Mock()
    client.connect.side_effect = [dtls.DTLSError("timeout"), None]
    s = make(Bridge(), Mock(return_value=client))
    s.start()
    wait_for(lambda: client.send.called)
    assert s.error is None


def test_refused_start_does_not_stop_the_other_app(make):
    bridge = Bridge(start_status=409)
    s = make(bridge)
    s.start()
    wait_for(lambda: not s.running)
    assert "refused" in s.error and not s.established
    assert bridge.actions == ["start"] * streamer.OPEN_ATTEMPTS


def test_odd_tv_answers_do_not_end_the_reader(make):
    layers = iter([None, {"layer1": None}, {"layer1": {"left": {"0": None}}}, []])
    client = Mock()
    s = make(Bridge(), Mock(return_value=client), lambda *a, **k: answer(data=next(layers, {"layer1": ring()})))
    s.start()
    wait_for(lambda: client.send.called)
    assert s.running


def test_pinned_certificate_is_used():
    with patch(f"{PKG}.hue_http._PinnedAdapter") as adapter:
        hue_http.session_for(DATA)
    adapter.assert_called_once_with(DATA["hue_cert_sha256"])


def test_chosen_zone_reaches_the_light_whatever_its_number(make, monkeypatch):
    seen = []
    sample = streamer.ZoneSampler.sample

    def spy(self, layer, positions, mode, spread, count, zones, saturation):
        seen.append(list(zones))
        return sample(self, layer, positions, mode, spread, count, zones, saturation)

    monkeypatch.setattr(streamer.ZoneSampler, "sample", spy)
    s = make(Bridge())
    s.settings["native_zones"] = {"ent:0": 7, "0": 2}
    s.start()
    wait_for(lambda: [7] in seen)
    s.stop(wait=True)
    assert [2] not in seen


def test_light_names_are_read_once_and_are_optional(make):
    bridge = Bridge()
    s = make(bridge)
    assert s.channels() == [{"id": 0, "x": 0, "z": 0, "key": "ent:0", "name": ""}]
    asked = []
    device = {"metadata": {"name": "Fado"}, "services": [{"rid": "ent", "rtype": "entertainment"}]}

    def get(url, **_):
        asked.append(url)
        return answer(data={"data": [AREA] if "entertainment_configuration" in url else [device]})

    bridge.get, s._light_names = get, {}
    assert s.channels()[0]["name"] == "Fado" and s.channels()[0]["name"] == "Fado"
    assert sum(url.endswith("/device") for url in asked) == 1


def channel(number, rid):
    return {"channel_id": number, "position": {"x": 0, "y": 0, "z": 0}, "members": [{"service": {"rid": rid}}]}


def test_colors_stay_with_their_light_when_the_area_changes(make, monkeypatch):
    """Adding a light makes the bridge number the channels again, also while it streams."""
    monkeypatch.setattr(streamer, "WATCH_S", 0.02)
    bridge, client, told = Bridge(), Mock(), []
    area = {**AREA, "channels": [channel(0, "red"), channel(1, "blue")]}
    bridge.get = lambda url, **_: answer(data={"data": [area] if "entertainment_configuration" in url else []})
    s = make(bridge, Mock(return_value=client))
    s.on_channels = told.append
    # one color per light: the zone chosen for it is painted in that color
    s.settings["native_zones"] = {"red:0": 2, "blue:0": 6, "new:0": 6}
    s.settings.update(zone_mode="native", smoothing_color=1, smoothing_brightness=1)
    layer = {side: {i: {"r": 200 * (side == "left"), "g": 0, "b": 200 * (side != "left")} for i in px} for side, px in ring().items()}
    monkeypatch.setattr(requests.Session, "get", lambda *a, **k: answer(data={"layer1": layer}))
    s.start()
    wait_for(lambda: s.hue_out.get(0, [0, 0, 0])[0] > 0.3 and s.hue_out[1][2] > 0.3)
    area = {**area, "channels": [channel(0, "new"), channel(1, "blue"), channel(2, "red")]}
    wait_for(lambda: len(s.hue_out) == 3 and s.hue_out[2][0] > 0.3)
    assert s.hue_out[0][0] < 0.1 and s.hue_out[0][2] > 0.3
    assert len(client.send.call_args[0][0]) == 9 + 7 + len(DATA["entertainment_id"]) + 3 * 7
    assert [c["key"] for c in told[-1]] == ["new:0", "blue:0", "red:0"] and len(told) == 1


@pytest.mark.parametrize("gone", [answer(404, {"data": [], "errors": [{"description": "Not Found"}]}), answer(200, {"data": []})])
def test_a_missing_area_says_what_to_do(make, gone):
    bridge = Bridge()
    bridge.get = lambda url, **_: gone
    s = make(bridge)
    s.start()
    wait_for(lambda: not s.running)
    assert "Reconfigure" in s.error and bridge.actions == []


@pytest.mark.parametrize("failure", [answer(503, {"data": []}), requests.ConnectionError("down")])
def test_light_names_are_asked_again_after_a_failure(make, failure):
    bridge = Bridge()
    device = {"metadata": {"name": "Fado"}, "services": [{"rid": "ent", "rtype": "entertainment"}]}
    answers = [failure, answer(data={"data": [device]})]

    def get(url, **_):
        if "entertainment_configuration" in url:
            return answer(data={"data": [AREA]})
        result = answers.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    bridge.get = get
    s = make(bridge)
    assert [s.channels()[0]["name"] for _ in range(3)] == ["", "Fado", "Fado"]


def test_a_tv_that_refuses_everything_is_named_as_the_reason(make, monkeypatch):
    monkeypatch.setattr(streamer, "TV_GIVEUP_S", 0.3)
    s = make(Bridge(), tv=lambda *a, **k: answer(404, {}))
    s.start()
    wait_for(lambda: not s.running)
    assert "Unplug it" in s.error


@pytest.mark.parametrize(("delay", "at_once"), [(0, True), (100, False)])
def test_native_delay_works_with_the_style_of_the_tv(delay, at_once):
    tv = {**const.TV_STYLE_DEFAULT, "smoothing_color": 1, "smoothing_brightness": 1}
    settings = {**const.DEFAULT_PRESETS["tv_style"], "tv": tv, "native_delay": delay}
    lane = streamer._Lane()
    dark = lane.step([[0.05] * 3], 0.0, 0.02, settings)[0][0]
    lane.step([[0.05] * 3], 0.02, 0.02, settings)
    soon = lane.step([[0.8] * 3], 0.1, 0.08, settings)[0][0]
    assert (soon > dark + 0.2) is at_once
    for i in range(200):
        late = lane.step([[0.8] * 3], 0.12 + i / 50, 0.02, settings)[0][0]
    assert late > dark + 0.2


# ---------------------------------------------------------------- the lowest level of a light
def lamps(min_dim):
    """A bridge with one lamp in the area."""
    lamp = {"id": "l", "owner": {"rid": "dev"}, "on": {"on": False}, "dimming": {"brightness": 0, **min_dim}}
    data = {"entertainment_configuration": AREA, "resource/light": lamp, "resource/entertainment": {"id": "ent", "owner": {"rid": "dev"}}}
    bridge = Bridge()
    bridge.get = lambda url, **_: answer(data={"data": [next((v for k, v in data.items() if k in url), {"services": []})]})
    return bridge


@pytest.mark.parametrize(("min_dim", "dark", "brightness", "level"), [
    ({"min_dim_level": 5.0}, "low", 100, 0.05),  # the glow of 3 % is below what this lamp can show
    ({"min_dim_level": 0.2}, "low", 100, 0.03),
    ({"min_dim_level": 5.0}, "off", 100, 0),
    ({"min_dim_level": 5.0}, "low", 0, 0),
    ({}, "low", 1, 1 / 254),
])
def test_the_glow_of_dark_scenes_stays_above_the_lowest_level_of_the_lamp(make, min_dim, dark, brightness, level):
    black = {side: {i: dict.fromkeys("rgb", 0) for i in pixels} for side, pixels in ring().items()}
    client = Mock()
    s = make(lamps(min_dim), Mock(return_value=client), lambda *a, **k: answer(data={"layer1": black}))
    s.settings.update(dark_content=dark, brightness=brightness, min_brightness=0)
    s.extra_positions = [(0, 0)]
    s._orig = {}
    with patch.object(streamer, "FADE_IN_S", 0.001), patch.object(s, "_restore_lights"):
        s.start()
        wait_for(lambda: client.send.call_count > 5 and s.extra_out)
        sent, extra = client.send.call_args[0][0], max(s.extra_out[0])
        s.stop(wait=True)
    assert max(struct.unpack(">HHH", sent[-6:])) / 65535 == pytest.approx(level, abs=0.0002)
    glow = 0 if dark == "off" else 0.03 * brightness / 100
    assert extra == pytest.approx(max(glow, streamer.EXTRA_FLOOR) if glow else 0)


def off(**more):
    return {"dark_content": "off", "brightness": 100, "source": "video", **more}


def lane_settings(**more):
    return {**off(), "gain": 2.2, "curve": 0.7, "min_brightness": 0, "smoothing_color": 40, "smoothing_brightness": 90, "saturation": 1.0, **more}


@pytest.mark.parametrize("more", [{}, {"smoothing_mode": "native"}, {"saturation": 1.3}])
def test_a_still_picture_gives_still_lights(more):
    """The TV's colors go up and down by one of 255, which makes a dimmed lamp flicker slightly."""
    lane, s, sent = streamer._Lane(), lane_settings(**more), set()
    for i in range(600):
        noise = (i // 2 % 3 % 2) * s["saturation"] / 255
        out = lane.step([[0.2 + noise, 0.1, 0.1 + noise]], i / 50, 0.02, s)[0]
        if i > 400:
            sent.add(tuple(int(v * 65535) for v in out))
    assert len(sent) == 1


def test_a_slow_fade_and_black_are_still_followed():
    lane, s, shown = streamer._Lane(), lane_settings(), []
    for i in range(400):  # one of 255 less every 80 ms, then black
        shown.append(max(lane.step([[max(0, 60 - i // 4) / 255] * 3], i / 50, 0.02, s)[0]))
    assert all(b <= a + 1e-9 for a, b in zip(shown, shown[1:]))
    assert max(a - b for a, b in zip(shown, shown[1:])) < 0.02  # no visible steps
    assert shown[-1] < 1e-4


def test_with_dark_content_off_a_lamp_gets_black_or_a_level_it_can_show():
    switch, floor, shown = streamer._Switch(), 0.01, []
    fade = [i / 1000 for i in range(40, -1, -1)] + [i / 1000 for i in range(41)]
    for level in fade:
        out = switch.step(1, [level, level / 2, 0.0], floor, off())
        assert max(out) == 0 or max(out) >= floor - 1e-9
        assert out[1] == pytest.approx(out[0] / 2)  # the color stays
        shown.append(max(out) > 0)
    assert sum(a != b for a, b in zip(shown, shown[1:])) == 2  # out once, on once
    went_out, came_on = shown.index(False), 41 + shown[41:].index(True)
    assert fade[went_out] < 0.005 and fade[came_on] == 0.01


def test_a_lamp_does_not_blink_around_its_lowest_level():
    switch = streamer._Switch()
    levels = [0.02] + [0.009, 0.0055, 0.0105, 0.006] * 10
    assert all(max(switch.step(1, [v] * 3, 0.01, off())) > 0 for v in levels)
    switch.step(1, [0.0] * 3, 0.01, off())
    assert not any(max(switch.step(1, [v] * 3, 0.01, off())) for v in (0.004, 0.009, 0.006))
    assert max(switch.step(2, [0.02] * 3, 0.01, off())) == 0.02  # every lamp on its own


@pytest.mark.parametrize("settings", [off(brightness=1), off(source="tv_style", brightness=10, tv={"brightness_factor": 0.1})])
def test_a_lamp_still_comes_on_with_a_very_low_max_brightness(settings):
    switch = streamer._Switch()
    switch.step(1, [0.0] * 3, 0.05, settings)
    assert max(switch.step(1, [0.01] * 3, 0.05, settings)) == pytest.approx(0.05)


def test_an_extra_light_with_a_glow_is_not_switched_off():
    from custom_components.ambilight_hue_stream.manager import extra_command

    settings = {"dark_content": "low"}
    for kind in ("color", "brightness"):
        rgb = streamer.keep_lit([0.004, 0.003, 0.002], streamer.EXTRA_FLOOR, settings)
        assert extra_command({"kind": kind}, rgb)[1] == "turn_on"
    assert extra_command({"kind": "onoff"}, rgb)[1] == "turn_off"  # it could only show full brightness


# ---------------------------------------------------------------- when frames are sent
@pytest.mark.parametrize("every_ms", [20, 23, 25, 28, 30, 33, 35, 40, 41, 47, 60, 100, 250, 5000])
def test_new_colors_are_sent_at_once_without_more_frames(monkeypatch, every_ms):
    """The clock on a simulated time line, with a TV that answers every `every_ms`."""
    now = [0.0]
    arrivals = [i * every_ms / 1000 for i in range(1, int(20000 / every_ms))]
    fresh = Mock()

    def wait(left):
        end = now[0] + left
        now[0] = min(end, max(now[0], pending[0])) if pending and pending[0] <= end else end
        return bool(pending) and pending[0] <= now[0]

    fresh.wait = wait
    monkeypatch.setattr(streamer, "time", Mock(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)))
    clock, pending, delays, sent = streamer._Clock(0.0), list(arrivals), [], []
    while pending:
        new = False
        while pending and pending[0] <= now[0] + 1e-9:
            delays.append(now[0] - pending.pop(0))
            new = True
        sent.append(now[0])
        clock.sent(now[0], new)
        clock.wait(fresh)
    rate = len(sent) / sent[-1]
    assert (29 if every_ms < 35 else 40) <= rate <= 61, rate  # the bridge itself passes on about 25
    assert max(delays) <= 0.0101 and sum(delays) / len(delays) < 0.004
    gaps = [b - a for a, b in zip(sent, sent[1:])]
    assert min(gaps) >= 0.0099 and max(gaps) <= (0.0361 if every_ms < 35 else 0.0301)


def test_a_paused_film_changes_the_brightness_gradually_and_back(make, monkeypatch):
    monkeypatch.setattr(streamer, "PAUSE_FADE_S", 0.3)
    monkeypatch.setattr(streamer, "FADE_IN_S", 0.01)
    s = make(Bridge(), tv=lambda *a, **k: answer(data={"layer1": ring((200, 60, 60))}))
    s.settings.update(source="video", brightness=100, min_brightness=0, gain=4.0, curve=1.0)
    pause = {"brightness": 20, "saturation": 0}
    s.settings["pause"] = {**pause, "on": False}
    s.start()
    level = lambda: max((max(rgb) for rgb in s.hue_out.values()), default=0)  # noqa: E731
    wait_for(lambda: level() > 0.5)
    time.sleep(0.6)  # smoothed
    bright = level()
    s.settings["pause"] = {**pause, "on": True}
    wait_for(lambda: 0.3 * bright < level() < 0.8 * bright)  # on its way, not a jump
    wait_for(lambda: all(max(rgb) == pytest.approx(0.2) for rgb in s.hue_out.values()))
    wait_for(lambda: all(max(rgb) - min(rgb) < 0.02 for rgb in s.hue_out.values()))  # no color
    s.settings["pause"] = {**pause, "on": False}
    wait_for(lambda: level() > 0.95 * bright)


@pytest.mark.parametrize(("screen", "warm_white"), [((14, 5, 3), False), ((0, 0, 0), True)])
def test_a_paused_dark_scene_gets_brighter(make, monkeypatch, screen, warm_white):
    monkeypatch.setattr(streamer, "PAUSE_FADE_S", 0.3)
    monkeypatch.setattr(streamer, "FADE_IN_S", 0.01)
    s = make(Bridge(), tv=lambda *a, **k: answer(data={"layer1": ring(screen)}))
    s.extra_positions = [(1.0, 0.0)]
    s.settings.update(source="video", brightness=75, min_brightness=0, gain=1.0, curve=1.0, dark_content="off")
    pause = {"brightness": 40, "saturation": 100}
    s.settings["pause"] = {**pause, "on": False}
    s.start()
    lights = lambda: [*s.hue_out.values(), *s.extra_out]  # noqa: E731
    wait_for(lambda: len(lights()) > 1)
    time.sleep(0.5)
    assert all(max(rgb) < 0.1 for rgb in lights())
    s.settings["pause"] = {**pause, "on": True}
    wait_for(lambda: all(max(rgb) == pytest.approx(0.4, abs=0.001) for rgb in lights()))
    for r, g, b in lights():
        assert r > g > b
        if warm_white:
            assert [r, g, b] == pytest.approx([0.4 * v for v in streamer._WARM_WHITE], abs=0.002)
    s.settings["pause"] = {**pause, "on": False}
    wait_for(lambda: all(max(rgb) < 0.1 for rgb in lights()))


def test_a_paused_film_brings_back_the_colors_from_before(make, monkeypatch):
    monkeypatch.setattr(streamer, "PAUSE_FADE_S", 0.3)
    monkeypatch.setattr(streamer, "FADE_IN_S", 0.01)
    client = Mock()
    s = make(Bridge(), Mock(return_value=client), tv=lambda *a, **k: answer(data={"layer1": ring((200, 60, 60))}))
    own = [0.1, 0.2, 0.6]
    monkeypatch.setattr(s, "_snapshot_lights", lambda: s._orig.update({c["key"]: own for c in s._parse_channels(AREA)}) or {})
    pause = {"on": False, "brightness": 20, "saturation": 50}
    s.settings["pause"] = {**pause, "before": False}
    s.start()
    shown = lambda: next(iter(s.hue_out.values()), [0, 0, 1])  # noqa: E731
    wait_for(lambda: shown()[0] > 2 * shown()[2])  # red like the picture
    s.settings["pause"] = {**pause, "before": True}
    wait_for(lambda: shown() == pytest.approx(own))
    sent = client.send.call_count
    wait_for(lambda: client.send.call_count > sent + 5)  # the session stays open
    s.settings["pause"] = {**pause, "before": False}
    wait_for(lambda: shown()[0] > 2 * shown()[2])


def test_the_colors_from_before_are_read_from_the_bridge(make):
    ent = [m["service"]["rid"] for c in AREA["channels"] for m in c["members"]]
    light = {"id": "l1", "owner": {"rid": "d1"}, "on": {"on": True}, "dimming": {"brightness": 40}}

    class Lamps(Bridge):
        def get(self, url, **_):
            if "entertainment_configuration" in url:
                return answer(data={"data": [{**AREA, "light_services": [{"rid": "l1"}]}]})
            if url.endswith("/light"):
                return answer(data={"data": [light]})
            return answer(data={"data": [{"id": rid, "owner": {"rid": "d1"}} for rid in ent]})

    s = make(Lamps())
    keys = [c["key"] for c in s._parse_channels(AREA)]
    s._snapshot_lights()
    assert s._orig == {k: [0.4] * 3 for k in keys}  # a white light
    light["color"] = {"xy": {"x": 0.675, "y": 0.322}}
    s._snapshot_lights()
    assert all(rgb[0] == pytest.approx(0.4) and rgb[2] < 0.1 for rgb in s._orig.values())
    light["on"]["on"] = False
    s._snapshot_lights()
    assert s._orig == {k: [0.0] * 3 for k in keys}


def test_a_paused_film_can_show_one_color(make, monkeypatch):
    monkeypatch.setattr(streamer, "PAUSE_FADE_S", 0.3)
    monkeypatch.setattr(streamer, "FADE_IN_S", 0.01)
    s = make(Bridge(), tv=lambda *a, **k: answer(data={"layer1": ring((200, 60, 60))}))
    s.extra_positions = [(1.0, 0.0)]
    pause = {"on": False, "before": False, "brightness": 20, "saturation": 50}
    s.settings["pause"] = {**pause, "fixed": None}
    s.start()
    shown = lambda: next(iter(s.hue_out.values()), [0, 0, 1])  # noqa: E731
    wait_for(lambda: shown()[0] > 2 * shown()[2])
    s.settings["pause"] = {**pause, "fixed": {"hue": [0.1, 0.2, 0.6], "extra": [0.1, 0.3, 0.5]}}
    wait_for(lambda: 0.15 < shown()[2] < 0.55)  # on its way
    wait_for(lambda: shown() == pytest.approx([0.1, 0.2, 0.6]) and s.extra_out[0] == pytest.approx([0.1, 0.3, 0.5]))
    s.settings["pause"] = {**pause, "fixed": None}
    wait_for(lambda: shown()[0] > 2 * shown()[2] and s.extra_out[0][0] > 2 * s.extra_out[0][2])


@pytest.mark.parametrize(("kelvin", "xy"), [(2000, (0.527, 0.413)), (2700, (0.460, 0.411)), (4000, (0.380, 0.377)), (6500, (0.314, 0.324))])
def test_whites_are_on_the_line_of_whites(kelvin, xy, monkeypatch):
    monkeypatch.setattr(streamer, "_xy_to_rgb", lambda x, y, bri: (x, y))
    assert streamer.white(kelvin, 1) == pytest.approx(xy, abs=0.003)
