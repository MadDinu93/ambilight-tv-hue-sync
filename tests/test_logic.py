"""Colors, zones, presets and light commands: pure functions."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from custom_components.ambilight_hue_stream import api, const, manager, zones
from custom_components.ambilight_hue_stream.diagnostics import _scrub
from custom_components.ambilight_hue_stream.streamer import tone
from custom_components.ambilight_hue_stream.tv import Tv

ROOT = Path(__file__).parent.parent / "custom_components" / "ambilight_hue_stream"
GAME = const.DEFAULT_PRESETS["game"]


def ring(color=(10, 20, 30)):
    px = dict(zip("rgb", color))
    return {side: {str(i): dict(px) for i in range(n)} for side, n in zip(zones.SIDES, zones.NATIVE_SIZES)}


@pytest.mark.parametrize("low,high", [(3, 90), (30, 10), (30, 5), (0, 100)])
def test_brighter_scene_is_never_darker(low, high):
    settings = {**GAME, "min_brightness": low, "brightness": high}
    levels = [max(tone([v / 100] * 3, settings)) for v in range(101)]
    assert levels == sorted(levels)
    assert levels[-1] <= high / 100 + 1e-9


def test_tv_style_off_is_dark():
    settings = {**const.DEFAULT_PRESETS["tv_style"], "tv": {**const.TV_STYLE_DEFAULT, "category": "off"}}
    assert tone([1.0, 1.0, 1.0], settings) == [0.0, 0.0, 0.0]


@pytest.mark.parametrize("mode", const.ZONE_MODES)
@pytest.mark.parametrize("sizes", [zones.NATIVE_SIZES, (4, 9, 4, 0)])
def test_zone_weights_sum_to_one(mode, sizes):
    for pos in ((-1, 0), (1, 1), (0, -1), (0, 0)):
        assert sum(zones.weights(mode, sizes, *pos)) == pytest.approx(1)


def test_sampler_returns_the_screen_color():
    out = zones.ZoneSampler().sample(ring((255, 0, 0)), [(0, 0)], "smooth", 0.8, 3, [None], 1.0)
    assert out[0] == pytest.approx([1, 0, 0])


def test_average_color():
    assert manager.Manager._average_color(ring()) == (10, 20, 30)
    for odd in ({}, {"left": None}, {"left": {"0": None}}, {"left": {"0": {"r": 1}}}, []):
        assert manager.Manager._average_color(odd) is None


def test_clean_preset_survives_garbage():
    clean = manager._clean_preset(
        {
            "name": "x" * 99,
            "brightness": 1000,
            "gain": "abc",
            "dark_content": ["low"],
            "source": "nope",
            "native_zones": {"0": 3, "1": 99, "a": 1},
            "extra_lights": [{"entity_id": "switch.a"}, "text", {"entity_id": "light.a", "update_hz": 99, "x": "?"}],
        },
        "game",
    )
    assert len(clean["name"]) == 40
    assert clean["brightness"] == 100 and clean["gain"] == GAME["gain"]
    assert clean["dark_content"] == GAME["dark_content"] and clean["source"] == "video"
    assert clean["native_zones"] == {"0": 3}
    (light,) = clean["extra_lights"]
    assert light["update_hz"] == const.EXTRA_LIGHT_MAX_HZ and light["x"] == 1.0


def test_unique_name():
    assert manager.unique_name("Movie", ["Game"]) == "Movie"
    assert manager.unique_name("Movie", ["movie", "Movie (2)"]) == "Movie (3)"
    assert len(manager.unique_name("x" * 40, ["x" * 40])) == 40


def test_split_command():
    color = {"rgb_color": [255, 0, 0], "brightness": 200}
    # it may be off: brightness first
    calls, _ = manager.split_command(None, color, 0.4)
    assert [sorted(c) for c in calls] == [["brightness", "transition"], ["rgb_color", "transition"]]
    # nothing changed
    assert manager.split_command(color, color, 0.4) == ([], 0.0)
    # a scene cut on a bright light: one color fade that is left alone
    calls, hold = manager.split_command(color, {"rgb_color": [0, 0, 255], "brightness": 200}, 0.4)
    assert len(calls) == 1 and "rgb_color" in calls[0] and hold > 0.4


def test_on_off_light_has_hysteresis():
    def service(level, was_on):
        return manager.extra_command({"kind": "onoff"}, [level / 255] * 3, was_on=was_on)[1]

    middle = (const.ONOFF_ON + const.ONOFF_OFF) / 2
    assert service(middle, was_on=True) == "turn_on"
    assert service(middle, was_on=False) == "turn_off"
    assert service(const.ONOFF_ON + 1, was_on=False) == "turn_on"
    assert service(const.ONOFF_OFF - 1, was_on=True) == "turn_off"


def test_scrub_removes_addresses():
    data = {"tv_host": "192.0.2.10", "hue_host": "192.0.2.20", "entertainment_id": "area-1"}
    out = _scrub("HTTPSConnectionPool(host='192.0.2.20'): /clip/area-1", data)
    assert "192.0.2" not in out and "area-1" not in out
    assert _scrub(None, data) is None


def _keys(tree, prefix=""):
    for key, value in tree.items():
        if isinstance(value, dict):
            yield from _keys(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}"


@pytest.mark.parametrize("path", sorted((ROOT / "translations").glob("*.json")), ids=lambda p: p.stem)
def test_translations_are_complete(path):
    strings = json.loads((ROOT / "strings.json").read_text("utf8"))
    assert set(_keys(json.loads(path.read_text("utf8")))) == set(_keys(strings))


def test_no_default_preset_lags_behind_on_purpose():
    from custom_components.ambilight_hue_stream.const import DEFAULT_PRESETS

    assert all(not p.get("native_delay") for p in DEFAULT_PRESETS.values())


def test_zones_follow_the_light_when_channels_are_renumbered():
    a, b, new = (f"{c * 8}-1111-4111-8111-{c * 12}:0" for c in "abc")
    zones = manager.zones_by_light({"0": 2, "1": 7, "5": 4}, [{"id": 0, "key": a}, {"id": 1, "key": b}])
    assert zones == {a: 2, b: 7}  # a number without a light must not reach a light that is added later
    assert manager._clean_preset({"native_zones": zones}, "game")["native_zones"] == zones
    renumbered = [{"id": 0, "key": new}, {"id": 1, "key": a}, {"id": 2, "key": b}]
    assert manager.zones_by_light(zones, renumbered) == zones
    assert manager.zones_by_light({"0": 2}, []) == {"0": 2}  # the bridge was not read yet


def test_pin_is_confirmed_in_the_format_every_tv_accepts(monkeypatch):
    """The raw digest and "auth_appId": the only format known to work on Titan OS, and checked on a Google TV."""
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"error_id": "SUCCESS"}))
    monkeypatch.setattr(api.requests, "post", post)
    assert api.tv_pair_grant(Tv("192.0.2.1"), {"id": "me", "auth_key": "key", "timestamp": 12345}, "1234") == ("me", "key")
    assert post.call_args.kwargs["json"]["auth"] == {
        "auth_appId": "1",
        "pin": "1234",
        "auth_timestamp": 12345,
        "auth_signature": "ejrvRUPRnMzhuGVJfwiNuOsecWg=",
    }
