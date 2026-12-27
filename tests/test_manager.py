"""Presets, non-Hue lights, automatic start and the panel's subscription, inside a real Home Assistant core."""

import asyncio
import types
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
import requests
import voluptuous as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service

from custom_components.ambilight_hue_stream import areas, websocket
from custom_components.ambilight_hue_stream.diagnostics import async_get_config_entry_diagnostics
from custom_components.ambilight_hue_stream.manager import Manager, _clean_preset

from .conftest import PKG, make_entry, until
from .test_logic import ring

LOOK_FOR_TV = Manager._look_for_tv  # the fixture replaces it
LIGHT = {"entity_id": "light.lamp", "update_hz": 10}


@pytest.fixture
def services(hass):
    """Records every scene and light call, in order."""
    log = []

    @callback
    def record(call):
        log.append((call.service, dict(call.data)))

    for domain, name in (("scene", "create"), ("scene", "turn_on"), ("light", "turn_on"), ("light", "turn_off")):
        hass.services.async_register(domain, name, record)
    hass.states.async_set("light.lamp", "on", {"supported_color_modes": ["rgb"]})
    hass.states.async_set("light.plug", "on", {"supported_color_modes": ["onoff"]})
    with patch(f"{PKG}.manager.RESTORE_FADE_S", 0.1):
        yield log


def register(hass, platform):
    """Makes light.lamp an entity of that integration."""
    hass.states.async_remove("light.lamp")
    entity = er.async_get(hass).async_get_or_create("light", platform, "1", suggested_object_id="lamp")
    assert entity.entity_id == "light.lamp"


async def running(hass, light=LIGHT, **kwargs):
    entry = make_entry(hass, **kwargs)
    assert await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr.save_preset("game", {**mgr.presets["game"], "extra_lights": [light]})
    await hass.async_block_till_done()
    await mgr.async_start()
    mgr.streamer.extra_out = [[0.5, 0.4, 0.3]]
    return mgr


def scenes(log):
    return [data.get("scene_id") or data["entity_id"] for _, data in log if "scene" in str(data)]


async def test_slider_does_not_touch_the_lights_state(hass, integration, services):
    mgr = await running(hass)
    await until(lambda: any(s == "turn_on" and "brightness" in d for s, d in services))
    services.clear()
    mgr.save_preset("game", {**mgr.presets["game"], "brightness": 60})
    await hass.async_block_till_done()
    await asyncio.sleep(0.2)
    assert scenes(services) == []
    assert mgr.settings["brightness"] == 60


async def test_changed_lights_are_restored_before_a_new_snapshot(hass, integration, services):
    mgr = await running(hass)
    await until(lambda: mgr._snapshot)
    services.clear()
    began = hass.loop.time()
    mgr.save_preset("game", {**mgr.presets["game"], "extra_lights": [{**LIGHT, "x": -1}]})
    await until(lambda: len(scenes(services)) == 2)
    assert [s for s, d in services if "scene" in str(d)] == ["turn_on", "create"]
    assert hass.loop.time() - began >= 0.4  # the restore has finished fading


async def test_each_entry_has_its_own_snapshot(hass, integration, services):
    await running(hass, area="area-1")
    await running(hass, area="area-2")
    await until(lambda: len(scenes(services)) == 2)
    assert len(set(scenes(services))) == 2


async def test_lights_are_restored_when_home_assistant_stops(hass, integration, services):
    mgr = await running(hass)
    await until(lambda: mgr._snapshot)
    services.clear()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not mgr.streamer.running
    assert [s for s, d in services if "scene" in str(d)] == ["turn_on"]


async def test_on_off_light_does_not_chatter(hass, integration, services):
    mgr = await running(hass, {**LIGHT, "entity_id": "light.plug", "smoothing": "fast"})
    for i in range(12):  # a flickering scene
        mgr.streamer.extra_out = [[float(i % 2)] * 3]
        await asyncio.sleep(0.1)
    assert len([1 for _, d in services if d.get("entity_id") == "light.plug"]) == 1


@pytest.mark.parametrize(
    ("platform", "choice", "fine"),
    [("esphome", "auto", True), ("esphome", "off", False), ("mqtt", "auto", False), ("mqtt", "on", True), ("wled", "auto", False)],
)
async def test_small_steps_are_sent_to_lights_that_take_them(hass, integration, services, platform, choice, fine):
    register(hass, platform)
    hass.states.async_set("light.lamp", "on", {"supported_color_modes": ["rgb"]})
    mgr = await running(hass, {**LIGHT, "fine_steps": choice, "smoothing": "fast"})
    await until(lambda: any(s == "turn_on" and "brightness" in d for s, d in services))
    await asyncio.sleep(0.3)
    services.clear()
    mgr.streamer.extra_out = [[0.515, 0.412, 0.309]]  # 3 % brighter, the same color
    await asyncio.sleep(0.8)
    assert bool([d for s, d in services if "brightness" in d]) is fine
    assert not [d for _, d in services if "effect" in d]


@pytest.mark.parametrize(
    ("platform", "saved", "used"),
    [("esphome", None, "Smooth"), ("esphome", "None", None), ("esphome", "Other", "Other"), ("mqtt", None, None)],
)
async def test_smooth_effect_is_used_by_itself(hass, integration, services, platform, saved, used):
    register(hass, platform)
    hass.states.async_set("light.lamp", "on", {"supported_color_modes": ["rgb"], "effect_list": ["None", "Smooth"]})
    await running(hass, {**LIGHT, **({"effect": saved} if saved else {})})
    await until(lambda: any(s == "turn_on" and "brightness" in d for s, d in services))
    first = next(d for s, d in services if s == "turn_on" and "brightness" in d)
    assert first.get("effect") == used
    assert (first["transition"] == 0) is bool(used)


async def test_failing_light_is_quiet(hass, integration, services, caplog):
    mgr = await running(hass, {**LIGHT, "separate": "on"})

    async def fail(call):
        raise RuntimeError("offline")

    hass.services.async_register("light", "turn_on", fail)
    await mgr._send_in_order("light.lamp", [{"brightness": 10}])
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_imported_preset_gets_its_own_name(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    (pid,) = mgr.import_presets([mgr.presets["movie"]])["added"]
    name = mgr.presets[pid]["name"]
    assert name == "Movie (2)" and mgr.find_by_name(name) == pid
    mgr.save_preset(pid, mgr.presets[pid])  # saving it again does not count itself
    assert mgr.presets[pid]["name"] == name


# ---------------------------------------------------------------- automatic start and stop
async def test_failed_automatic_start_is_tried_again(hass, integration):
    entry = make_entry(hass, options={"auto_mode": "tv_on"})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    starts = []

    def start(self):
        starts.append(1)
        self.established = len(starts) == 3
        self.running, self.error = self.established, None if self.established else "no route"
        self._on_change()

    with patch(f"{PKG}.manager.Streamer.start", start), patch(f"{PKG}.manager.AUTO_RETRY_S", (0.01,)):
        mgr.tv_online = True
        mgr._evaluate_auto()
        await until(lambda: mgr.streamer.running)
        assert len(starts) == 3


async def test_stop_by_hand_cancels_the_retry(hass, integration):
    entry = make_entry(hass, options={"auto_mode": "tv_on"})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr._auto_prev, mgr.streamer.error = True, "no route"
    mgr._plan_auto_retry()
    assert mgr._auto_retry
    await mgr.async_stop()
    assert mgr._auto_retry is None


async def test_stops_when_the_tv_goes_to_standby_but_keeps_answering(hass, integration):
    entry = make_entry(hass, options={"auto_mode": "tv_on"})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    state = {"powerstate": "On"}

    def get(self, url, **_):
        body = dict(state) if url.endswith("powerstate") else {"layer1": ring()}
        return Mock(ok=True, status_code=200, json=Mock(return_value=body))

    real_sleep = asyncio.sleep
    fast = types.SimpleNamespace(**vars(asyncio))
    fast.sleep = lambda seconds: real_sleep(seconds / 500)
    with (
        patch.object(requests.Session, "get", get),
        patch(f"{PKG}.manager.Streamer.fresh_layer", lambda self: ring() if self.running else None),
        patch(f"{PKG}.manager.POWER_CHECK_S", 0),
        patch(f"{PKG}.manager.asyncio", fast),
    ):
        task = hass.async_create_background_task(mgr._color_loop(), "test")
        await until(lambda: mgr.streamer.running)
        assert mgr.tv_color == (10, 20, 30)
        state["powerstate"] = "Standby"
        await until(lambda: not mgr.streamer.running)
        assert not mgr.tv_online
        task.cancel()


# ---------------------------------------------------------------- panel, diagnostics, entities
async def test_panel_follows_a_reloaded_entry(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    old = entry.runtime_data
    connection = Mock(subscriptions={})
    websocket.ws_subscribe(hass, connection, {"id": 1, "type": "x"})
    assert old.viewers == 1

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    new = entry.runtime_data
    assert new is not old and new.viewers == 1
    connection.send_message.reset_mock()
    new.set_tunable("game", "brightness", 42)
    event = connection.send_message.call_args[0][0]["event"]
    assert event["presets"]["game"]["brightness"] == 42

    connection.subscriptions[1]()
    assert new.viewers == 0


async def test_dashboards_can_follow_the_streamed_colors(hass, integration, services):
    mgr = await running(hass)
    mgr.hue_channels = [{"id": 0, "x": 0, "z": 0, "name": "Left"}, {"id": 1, "x": 1, "z": 0, "name": ""}]
    mgr.streamer.hue_out = {0: [0.50004, 0.2, 0.0], 1: [1.0, 1.0, 1.0], 2: [1.0, 0.0, 0.0]}
    mgr.tv_color = None
    connection = Mock(subscriptions={})

    def events():
        return [c[0][0]["event"] for c in connection.send_message.call_args_list]

    with patch.object(websocket, "COLORS_INTERVAL", timedelta(milliseconds=20)):
        websocket.ws_colors(hass, connection, {"id": 1, "type": "x"})
    assert events() == [{"running": True, "lights": [{"name": "Left", "rgb": [0.5, 0.2, 0.0]}], "tv": None}]  # lights without a name are left out

    await asyncio.sleep(0.1)
    assert len(events()) == 1  # nothing is sent while the colors stay the same
    mgr.streamer.hue_out = {0: [0.1, 0.2, 0.3]}
    await until(lambda: events()[-1]["lights"] == [{"name": "Left", "rgb": [0.1, 0.2, 0.3]}])
    await mgr.async_stop()
    await until(lambda: events()[-1] == {"running": False, "lights": [], "tv": None})

    connection.subscriptions[1]()
    count = len(events())
    mgr.streamer.running, mgr.streamer.hue_out = True, {0: [1.0, 0.0, 0.0]}
    await asyncio.sleep(0.1)
    assert len(events()) == count
    mgr.streamer.running = False


async def test_dashboards_see_the_edges_of_the_tv(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr._tv_layer = {"left": {"0": {"r": 1, "g": 2, "b": 3}, "1": {"r": 4, "g": 5, "b": 6}}, "top": {"0": {"r": 7, "g": 8, "b": 9}}, "bottom": {}}
    mgr.tv_color = (4, 5, 6)
    assert mgr.tv_edges() == {"left": [[1, 2, 3], [4, 5, 6]], "top": [[7, 8, 9]]}
    mgr.tv_color = None  # the TV is off
    assert mgr.tv_edges() is None
    mgr.tv_color, mgr._tv_layer = (1, 1, 1), {"left": {"0": {}}}
    assert mgr.tv_edges() is None


async def test_color_updates_do_not_reach_the_panel(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mgr = entry.runtime_data
    seen = []
    from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send

    async_dispatcher_connect(hass, mgr.signal, lambda: seen.append(1))
    mgr.tv_color = (1, 2, 3)
    async_dispatcher_send(hass, mgr.color_signal)
    await hass.async_block_till_done()
    assert not seen
    assert [s.state for s in hass.states.async_all("sensor") if s.state == "#010203"]


async def test_diagnostics_hide_addresses(hass, integration):
    entry = make_entry(hass)
    hass.config_entries.async_update_entry(entry, unique_id="192.0.2.10_area-1")
    await hass.config_entries.async_setup(entry.entry_id)
    entry.runtime_data.streamer.error = "HTTPSConnectionPool(host='192.0.2.20')"
    entry.runtime_data.hue_channels = [{"id": 0, "x": 0, "z": 0, "key": "k", "name": "Anna's lamp"}]
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    assert "Anna" not in text
    for secret in ("192.0.2", "area-1", "tvuser", "tvpass", "hueuser"):
        assert secret not in text


async def test_presets_survive_a_restart(hass, integration, hass_storage):
    entry = make_entry(hass)
    hass_storage[f"ambilight_hue_stream.{entry.entry_id}"] = {
        "version": 1,
        "key": "x",
        "data": {"active": "b", "defaults_version": 3, "presets": {"a": {"name": "Same"}, "b": {"name": "Same"}}},
    }
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    assert mgr.active == "b"
    assert [p["name"] for p in mgr.presets.values()] == ["Same", "Same (2)"]


async def test_rate_test_listens_in_the_event_loop(hass):
    from custom_components.ambilight_hue_stream import ratetest

    hass.states.async_set("light.lamp", "on")

    @callback
    def answer(call):
        hass.states.async_set("light.lamp", "on", {"brightness": call.data["brightness"]}, force_update=True)

    hass.services.async_register("light", "turn_on", answer)
    async_mock_service(hass, "light", "turn_off")
    with patch.object(ratetest, "STEP_S", 0.5), patch.object(ratetest, "SETTLE_S", 0):
        step = await ratetest._step(hass, "light.lamp", {}, lambda c, rgb: ((), "turn_on", {"brightness": round(rgb[0] * 255)}), 10)
    assert step["ok"] and step["echoed_pct"] == 100


async def test_automatic_start_is_set_from_the_panel(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr.tv_online = True
    connection = Mock()

    async def send(**change):
        connection.reset_mock()
        websocket.ws_set_auto.__wrapped__(hass, connection, {"id": 1, **change})
        await hass.async_block_till_done()

    await send(mode="tv_on")
    assert entry.options == {"auto_mode": "tv_on"} and mgr.streamer.running
    assert connection.send_result.call_args[0][1]["auto"]["mode"] == "tv_on"

    await mgr.async_stop()
    await send(presets={"hdmi1": "movie"})
    assert entry.options == {"auto_mode": "tv_on", "preset_hdmi1": "movie"}
    assert not mgr.streamer.running  # stopped by hand: choosing a preset does not start it again
    mgr.on_tv_source("HDMI 1")
    assert mgr.active == "movie"

    await send(presets={"hdmi1": None})
    assert entry.options == {"auto_mode": "tv_on"}
    for refused in ({"mode": "hdmi"}, {"presets": {"app": "nope"}}):  # no ADB here; no such preset
        await send(**refused)
        assert connection.send_error.called and entry.options == {"auto_mode": "tv_on"}


async def test_the_style_of_the_tv_and_native_are_listed_first(hass, integration, hass_storage):
    entry = make_entry(hass)
    saved = {pid: {"name": pid} for pid in ("native", "movie", "mine", "game", "tv_style")}
    hass_storage[f"ambilight_hue_stream.{entry.entry_id}"] = {
        "version": 1, "key": "x", "data": {"active": "mine", "defaults_version": 3, "presets": saved},
    }
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    assert list(mgr.presets) == ["tv_style", "native", "movie", "mine", "game"] and mgr.active == "mine"
    mgr.reset_defaults()
    assert list(mgr.presets)[:3] == ["tv_style", "native", "movie"]


# ---------------------------------------------------------------- the TV's input
@pytest.fixture
def quick_inputs():
    with patch(f"{PKG}.manager.INPUT_SETTLE_S", 0.02), patch(f"{PKG}.manager.INPUT_LEAVE_HDMI_S", 0.2):
        yield


async def on_hdmi(hass):
    entry = make_entry(hass, options={"auto_mode": "hdmi", "preset_hdmi1": "movie", "preset_app": "relax"})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr.adb = Mock(source="hdmi1", stop=AsyncMock())
    mgr._tv_switched(True)
    await hass.async_block_till_done()
    assert mgr.streamer.running and mgr.active == "movie"
    return mgr


async def test_a_short_look_at_the_home_screen_changes_nothing(hass, integration, quick_inputs):
    mgr = await on_hdmi(hass)
    mgr.activate("game")  # chosen by hand
    for source in ("app", None, "app", "hdmi1"):
        mgr.on_tv_source(source)
        await asyncio.sleep(0.03)
    await asyncio.sleep(0.3)
    assert mgr.streamer.running and mgr.active == "game"


async def test_staying_on_an_app_stops_the_sync(hass, integration, quick_inputs):
    mgr = await on_hdmi(hass)
    mgr.on_tv_source("app")
    await until(lambda: not mgr.streamer.running)
    assert mgr.active == "relax"
    mgr.on_tv_source("hdmi1")
    await until(lambda: mgr.streamer.running)
    assert mgr.active == "movie"


async def test_the_tv_may_come_back_on_another_input(hass, integration, quick_inputs):
    mgr = await on_hdmi(hass)
    mgr._tv_switched(False)
    await until(lambda: not mgr.streamer.running)
    mgr.adb.source = None
    mgr._tv_switched(True)
    await hass.async_block_till_done()
    assert not mgr.streamer.running  # not known yet which input it shows
    mgr.on_tv_source("app")
    assert mgr.active == "relax"
    await hass.async_block_till_done()
    assert not mgr.streamer.running


async def test_no_input_change_after_the_entry_was_unloaded(hass, integration, quick_inputs):
    mgr = await on_hdmi(hass)
    mgr.on_tv_source("app")
    await hass.config_entries.async_unload(mgr.entry.entry_id)
    assert mgr._input_timer is None


# ---------------------------------------------------------------- polling the TV
async def poll(hass, mgr, get, rounds):
    """Run the color loop for some rounds without waiting. Returns the pauses it asked for."""
    pauses, clock = [], types.SimpleNamespace(monotonic=lambda: sum(pauses))
    done = asyncio.Event()

    async def sleep(seconds):
        pauses.append(seconds)
        if len(pauses) >= rounds:
            done.set()
            await asyncio.Event().wait()

    fast = types.SimpleNamespace(**vars(asyncio))
    fast.sleep = sleep
    with patch.object(requests.Session, "get", get), patch(f"{PKG}.manager.asyncio", fast), patch(f"{PKG}.manager.time", clock):
        task = hass.async_create_background_task(mgr._color_loop(), "test")
        await asyncio.wait_for(done.wait(), 10)
        task.cancel()
    return pauses


@pytest.mark.parametrize(("mode", "longest"), [("off", 15), ("tv_on", 3)])
async def test_a_tv_that_is_off_is_asked_often_only_for_the_automatic_start(hass, integration, mode, longest):
    entry = make_entry(hass, options={"auto_mode": mode})
    await hass.config_entries.async_setup(entry.entry_id)
    asked = []

    def get(self, url, **_):
        asked.append(url)
        raise requests.ConnectTimeout

    pauses = await poll(hass, entry.runtime_data, get, 8)
    assert max(pauses) == longest
    assert len(asked) == 8  # one request per round, not a second one that also has to time out


async def test_color_sensor_is_updated_every_ten_seconds_at_most(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    from homeassistant.helpers.dispatcher import async_dispatcher_connect

    seen, reads = [], []
    async_dispatcher_connect(hass, mgr.color_signal, callback(lambda: seen.append(mgr.tv_color)))

    def get(self, url, **_):
        if url.endswith("powerstate"):
            return Mock(ok=True, json=Mock(return_value={"powerstate": "On" if len(reads) < 35 else "Standby"}))
        reads.append(1)
        return Mock(status_code=200, json=Mock(return_value={"layer1": {"left": {"0": {"r": len(reads), "g": 0, "b": 0}}}}))

    await poll(hass, mgr, get, 37)
    assert seen == [(1, 0, 0), (11, 0, 0), (21, 0, 0), (31, 0, 0), None]


# ---------------------------------------------------------------- more than one TV, removal
async def test_actions_can_be_for_one_tv(hass, integration):
    one, two = make_entry(hass), make_entry(hass, area="area-2")
    await hass.config_entries.async_setup(one.entry_id)
    await hass.async_block_till_done()
    a, b = one.runtime_data, two.runtime_data

    async def act(name, **data):
        await hass.services.async_call("ambilight_hue_stream", name, data, blocking=True)

    await act("start", config_entry_id=two.entry_id)
    assert (a.streamer.running, b.streamer.running) == (False, True)
    await act("start")
    assert a.streamer.running
    await act("stop", config_entry_id=one.entry_id)
    assert (a.streamer.running, b.streamer.running) == (False, True)

    b.save_preset(None, {"name": "Only here"})
    await act("activate_preset", preset="only here")  # the other TV has no such preset
    assert (a.active, b.active) == ("game", "only_here")
    await act("set_preset_value", config_entry_id=one.entry_id, preset="game", key="brightness", value=33)
    assert (a.presets["game"]["brightness"], b.presets["game"]["brightness"]) == (33, 90)
    for data in ({"preset": "nope"}, {"preset": "only here", "config_entry_id": one.entry_id}, {"preset": "game", "config_entry_id": "x"}):
        with pytest.raises(ServiceValidationError):
            await act("activate_preset", **data)

    connection = Mock()
    websocket._reply(hass, connection, {"id": 1}, b)
    answer = connection.send_result.call_args[0][1]
    assert answer["entry_id"] == two.entry_id
    assert [e["entry_id"] for e in answer["entries"]] == [one.entry_id, two.entry_id]


async def test_deleting_the_integration_deletes_its_presets(hass, integration, hass_storage):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    key = f"ambilight_hue_stream.{entry.entry_id}"
    entry.runtime_data.set_tunable("game", "brightness", 42)  # not written yet
    await hass.config_entries.async_reload(entry.entry_id)
    assert hass_storage[key]["data"]["presets"]["game"]["brightness"] == 42
    assert entry.runtime_data.presets["game"]["brightness"] == 42
    entry.runtime_data.set_tunable("game", "brightness", 43)
    await hass.config_entries.async_remove(entry.entry_id)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_source_sensor_goes_away_when_it_is_switched_off(hass, integration):
    entry = make_entry(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "ambilight_hue_stream", f"{entry.entry_id}_tv_source", config_entry=entry)
    await hass.config_entries.async_setup(entry.entry_id)
    assert registry.async_get_entity_id("sensor", "ambilight_hue_stream", f"{entry.entry_id}_tv_source") is None


# ---------------------------------------------------------------- which TV drives which area
@pytest.fixture
def two_areas():
    with (
        patch(f"{PKG}.api.hue_entertainment_areas", return_value={"area-1": "Living", "area-2": "Bedroom", "area-3": "Attic"}),
        patch(f"{PKG}.discovery.probe_tv", return_value={"name": "Philips", "model": "OLED"}) as probe,
    ):
        yield probe


async def test_pairs_and_another_area(hass, integration, two_areas):
    entry = make_entry(hass, title=f"{areas.TITLE}Living")
    await hass.config_entries.async_setup(entry.entry_id)
    entry.runtime_data.set_tunable("game", "brightness", 42)
    await entry.runtime_data.async_start()
    (pair,) = await areas.async_pairs(hass)
    assert (pair["tv"], pair["area"], len(pair["areas"])) == ("Philips OLED", "area-1", 3)
    two_areas.return_value = None  # the TV is off: its name is remembered
    assert (await areas.async_pairs(hass))[0]["tv"] == "Philips OLED"

    await areas.async_set_area(hass, entry, "area-3")
    mgr = entry.runtime_data
    assert (entry.unique_id, entry.data["entertainment_id"], entry.title) == ("area-3", "area-3", f"{areas.TITLE}Attic")
    assert mgr.streamer.cfg["entertainment_id"] == "area-3" and mgr.streamer.running
    assert mgr.presets["game"]["brightness"] == 42
    with pytest.raises(ValueError):
        await areas.async_set_area(hass, entry, "nope")


async def test_two_tvs_swap_their_areas(hass, integration, two_areas):
    one, two = make_entry(hass, title="Den"), make_entry(hass, area="area-2", title=f"{areas.TITLE}Bedroom")
    await hass.config_entries.async_setup(one.entry_id)
    await hass.async_block_till_done()
    await two.runtime_data.async_start()
    with pytest.raises(ValueError, match="already used"):
        await areas.async_set_area(hass, one, "area-2")
    await areas.async_set_area(hass, one, "area-2", swap=True)
    assert [(e.unique_id, e.data["entertainment_id"], e.title) for e in (one, two)] == [
        ("area-2", "area-2", "Den"), ("area-1", "area-1", f"{areas.TITLE}Living"),
    ]
    assert [e.runtime_data.streamer.running for e in (one, two)] == [False, True]


async def test_devices_are_named_after_their_area_and_ids_stay(hass, integration, two_areas):
    entry = make_entry(hass, title=f"{areas.TITLE}Living")
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "switch", "ambilight_hue_stream", f"{entry.entry_id}_stream", config_entry=entry, suggested_object_id="ambilight_tv_hue_sync_stream"
    )
    await hass.config_entries.async_setup(entry.entry_id)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.name == f"{areas.TITLE}Living"
    assert hass.states.get(old.entity_id) is not None
    await areas.async_set_area(hass, entry, "area-3")
    assert dr.async_get(hass).async_get(device.id).name == f"{areas.TITLE}Attic"
    assert hass.states.get(old.entity_id) is not None


async def test_a_tv_that_answers_black_in_standby_and_hides_its_power_state(hass, integration):
    """As a 65OLED934 does: no /powerstate, and only zeros while it is off."""
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    level, online = [], []

    def get(self, url, **_):
        if url.endswith("powerstate"):
            return Mock(ok=False, status_code=404)
        online.append(mgr.tv_online)
        level.append(1)
        value = 90 if 5 < len(level) <= 10 else 0  # off, then a picture, then a long time black
        return Mock(status_code=200, text="", json=Mock(return_value={"layer1": {"left": {"0": {"r": value, "g": 0, "b": 0}}}}))

    await poll(hass, mgr, get, 220)
    assert not any(online[:6])  # black from the start: not switched on
    assert all(online[7:180])  # a black scene of almost three minutes
    assert not mgr.tv_online and mgr.tv_color is None


async def test_a_tv_that_was_switched_off_is_no_error(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    s = mgr.streamer
    for off_first in (True, False):  # noticed before or after the sync gave up
        mgr._tv_switched(True)
        if off_first:
            mgr._tv_switched(False)
        s.error = "TV stopped answering"
        mgr._on_streamer_change()
        assert mgr.status()["tv_off"] is off_first
        if not off_first:
            assert mgr.status()["error"] == "TV stopped answering"
            mgr._tv_switched(False)
        assert mgr.status()["error"] is None and mgr.status()["tv_off"]
        mgr._tv_switched(True)
        assert mgr.status()["error"] is None and not mgr.status()["tv_off"]
    s.error = "another problem"
    mgr._tv_switched(False)
    assert mgr.status()["error"] == "another problem" and not mgr.status()["tv_off"]


async def test_settings_of_a_light_are_the_same_in_all_presets(hass, integration, services):
    hass.states.async_set("light.lamp", "on", {"supported_color_modes": ["rgb"]})
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    lamp = {"entity_id": "light.lamp", "update_hz": 5, "transition": 0.3}

    def save(pid, light, **more):
        return mgr.save_preset(pid, {**(mgr.presets[pid] if pid else {"name": "New"}), **more, "extra_lights": [light] if light else []})

    def hz():
        return {pid: x["update_hz"] for pid, p in mgr.presets.items() for x in p["extra_lights"]}

    for pid in ("game", "movie"):  # as saved by an earlier version: they differ
        light = {**lamp, "update_hz": {"game": 10, "movie": 8}[pid]}
        mgr.presets[pid] = _clean_preset({**mgr.presets[pid], "extra_lights": [light]}, pid)
    movie = mgr.presets["movie"]["extra_lights"][0]
    save("movie", movie, brightness=33)
    assert hz() == {"game": 10, "movie": 8}  # another setting of the preset does not spread them
    save("movie", {**movie, "x": -1})
    assert hz() == {"game": 10, "movie": 8} and mgr.presets["game"]["extra_lights"][0]["x"] == 1  # neither does the place
    save("relax", {**lamp, "update_hz": 8, **{k: movie.get(k) for k in ("transition",)}})
    before = mgr.presets["game"]["extra_lights"]
    save("movie", {**movie, "share": True})  # tested, with the same result as before
    assert hz() == {"game": 8, "movie": 8, "relax": 8}
    assert before[0]["update_hz"] == 10  # the running driver notices the change by this
    assert "share" not in mgr.presets["movie"]["extra_lights"][0]
    save("movie", {**movie, "update_hz": 6, "smoothing": "slow"})
    assert hz() == {"game": 6, "movie": 6, "relax": 6} and mgr.presets["game"]["extra_lights"][0]["smoothing"] == "slow"
    save("relax", None)
    assert hz() == {"game": 6, "movie": 6}  # a light can still be left out of a preset
    (new,) = mgr.import_presets([{"name": "Shared", "extra_lights": [{**lamp, "update_hz": 2, "x": 0.5, "share": True}]}])["added"]
    assert hz() == {"game": 6, "movie": 6, new: 6} and mgr.presets[new]["extra_lights"][0]["x"] == 0.5


async def test_a_running_light_gets_settings_changed_in_another_preset(hass, integration, services):
    hass.states.async_set("light.lamp", "on", {"supported_color_modes": ["rgb"]})
    mgr = await running(hass)
    await until(lambda: mgr._extra_task)
    mgr.save_preset("movie", {**mgr.presets["movie"], "extra_lights": [{**LIGHT, "update_hz": 3}]})
    await until(lambda: mgr._extra_driven and mgr._extra_driven[0]["update_hz"] == 3)


# ---------------------------------------------------------------- a TV with a new IP address
@pytest.mark.parametrize(("answer", "searches"), [("none", True), ("standby", False), ("wakes", False)])
async def test_a_tv_that_does_not_answer_at_all_is_looked_for(hass, integration, answer, searches):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr, asked = entry.runtime_data, []

    def get(self, url, **_):
        asked.append(url)
        if answer == "none" or (answer == "wakes" and len(asked) % 3):
            raise requests.ConnectTimeout
        return Mock(ok=True, status_code=200, json=Mock(return_value={"powerstate": "Standby"}))

    pauses = await poll(hass, mgr, get, 20)
    looked = mgr._look_for_tv.call_count
    assert looked > 0 if searches else looked == 0
    assert looked <= sum(pauses) / 60 + 1


async def test_the_new_address_of_the_tv_is_saved_and_used(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    find = AsyncMock(side_effect=[(None, {"192.0.2.50"}), OSError, ("192.0.2.77", set())])
    with patch(f"{PKG}.manager.discovery.async_find_tv", find), patch("homeassistant.components.zeroconf.async_get_async_instance", AsyncMock()):
        await LOOK_FOR_TV(mgr)
        await LOOK_FOR_TV(mgr)
        assert entry.data["tv_host"] == "192.0.2.10"
        await LOOK_FOR_TV(mgr)
        await hass.async_block_till_done()
    assert find.call_args[0][3] == {"192.0.2.50"}  # not asked again
    assert entry.data["tv_host"] == "192.0.2.77" and entry.data["tv_user"] == "tvuser"
    assert entry.runtime_data is not mgr and entry.runtime_data.streamer.tv.host == "192.0.2.77"


# ---------------------------------------------------------------- a paused film
@pytest.fixture
def quick_pause():
    with patch(f"{PKG}.manager.PAUSE_DELAY_S", 0.05):
        yield


async def with_players(hass, **kwargs):
    entry = make_entry(hass, options={"pause_players": ["media_player.box", "media_player.kodi"], "pause_brightness": 30}, **kwargs)
    await hass.config_entries.async_setup(entry.entry_id)
    return entry.runtime_data


async def test_lights_react_to_a_pause(hass, integration, quick_pause):
    mgr = await with_players(hass)
    paused = lambda: mgr.settings["pause"]["on"]  # noqa: E731
    assert mgr.settings["pause"] == {"on": False, "before": False, "fixed": None, "brightness": 30, "saturation": 80}
    hass.states.async_set("media_player.box", "paused")
    await hass.async_block_till_done()
    assert not paused()
    hass.states.async_set("media_player.box", "playing")  # it only skipped
    await asyncio.sleep(0.1)
    assert not paused()
    hass.states.async_set("media_player.box", "paused")
    await until(paused)
    hass.states.async_set("media_player.kodi", "playing")  # another one plays
    await hass.async_block_till_done()
    assert not paused()
    hass.states.async_set("media_player.kodi", "idle")
    await until(paused)
    mgr.activate("movie")
    assert paused() and mgr.settings["brightness"] == mgr.presets["movie"]["brightness"]
    hass.states.async_set("media_player.box", "unavailable")
    await hass.async_block_till_done()
    assert not paused()


async def test_the_tv_showing_an_input_does_not_undo_a_pause(hass, integration, quick_pause):
    mgr = await with_players(hass)
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: mgr._paused)
    for state, app in (("playing", "org.droidtv.playtv"), ("off", None), ("playing", "org.droidtv.playtv")):
        hass.states.async_set("media_player.kodi", state, {"app_id": app})  # as a Philips TV does over ADB
        await hass.async_block_till_done()
        assert mgr._paused
    hass.states.async_set("media_player.kodi", "playing", {"app_id": "com.netflix.ninja"})  # an app on the TV itself
    await hass.async_block_till_done()
    assert not mgr._paused


async def test_a_box_left_paused_on_another_input_does_not_count(hass, integration, quick_pause, quick_inputs):
    mgr = await with_players(hass)
    mgr.on_tv_source("hdmi1")
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: mgr._paused)
    mgr.on_tv_source("hdmi2")
    await until(lambda: not mgr._paused)
    hass.states.async_set("media_player.box", "paused", {"media_position": 5})
    await asyncio.sleep(0.1)
    assert not mgr._paused
    hass.states.async_set("media_player.box", "playing")
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: mgr._paused)


async def test_pause_is_set_from_the_panel(hass, integration, quick_pause):
    entry = make_entry(hass, options={"auto_mode": "tv_on"})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    registry = er.async_get(hass)
    remote = registry.async_get_or_create("media_player", "androidtv_remote", "1", suggested_object_id="tv").entity_id
    hass.states.async_set(remote, "on", {"supported_features": 1})
    hass.states.async_set("media_player.kodi", "paused", {"friendly_name": "Kodi"})
    hass.states.async_set("media_player.apple", "idle", {"friendly_name": "Apple TV", "supported_features": 1 | 16384})
    hass.states.async_set("media_player.radio", "idle", {"supported_features": 4})
    gone = registry.async_get_or_create("media_player", "music_assistant", "1", suggested_object_id="gone").entity_id
    hass.states.async_set(gone, "unavailable", {"friendly_name": "Gone", "supported_features": 1})
    assert [c["name"] for c in mgr.pause_status()["choices"]] == ["Apple TV", "Kodi"]
    mgr.set_pause(players=[gone])  # a chosen one stays in the list
    assert mgr.pause_status()["choices"][1] == {"entity_id": gone, "name": "Gone", "source": "music_assistant"}
    connection = Mock()
    call = websocket.ws_set_pause.__wrapped__ if hasattr(websocket.ws_set_pause, "__wrapped__") else websocket.ws_set_pause
    call(hass, connection, {"id": 1, "type": "x", "players": ["media_player.kodi"], "brightness": 25})
    await until(lambda: mgr._paused)
    assert connection.send_result.called
    assert mgr.settings["pause"] == {"on": True, "before": False, "fixed": None, "brightness": 25, "saturation": 80}
    # The form under Configure does not know these options, and must not lose them.
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"auto_mode": "off"})
    await hass.async_block_till_done()
    assert entry.options == {"auto_mode": "off", "pause_players": ["media_player.kodi"], "pause_brightness": 25}
    mgr.set_pause(players=[])
    await hass.async_block_till_done()
    assert not mgr._paused and mgr._pause_unsub is None


async def test_non_hue_lights_go_back_to_their_own_state_during_a_pause(hass, integration, services, quick_pause):
    mgr = await running(hass, options={"pause_players": ["media_player.box"], "pause_mode": "before"})
    await until(lambda: any(s == "turn_on" and "brightness" in d for s, d in services))
    services.clear()
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: scenes(services))
    assert mgr.settings["pause"]["before"] and not mgr.settings["pause"]["on"] and mgr.streamer.running
    services.clear()
    mgr.streamer.extra_out = [[0.1, 0.9, 0.1]]
    mgr.activate("movie")
    mgr.activate("game")
    await asyncio.sleep(0.5)
    assert services == []  # left alone, also when the preset changes
    hass.states.async_set("media_player.box", "playing")
    await until(lambda: any(s == "turn_on" and "brightness" in d for s, d in services))
    assert [s for s, d in services if "scene" in str(d)] == ["create"]  # their state then is what they get back on stop
    # Another choice in the panel counts at once.
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: not mgr._extra_task)
    mgr.set_pause(mode="dim")
    await until(lambda: mgr._snapshot and mgr.settings["pause"]["on"])
    services.clear()
    await mgr.async_stop()
    await until(lambda: scenes(services))


async def test_a_white_or_a_color_during_a_pause(hass, integration, services, quick_pause):
    mgr = await running(hass, {**LIGHT, "smoothing": "fast"}, options={"pause_players": ["media_player.box"], "pause_mode": "white", "pause_brightness": 50})
    hass.states.async_set("light.bulb", "on", {"supported_color_modes": ["color_temp"], "min_color_temp_kelvin": 2200, "max_color_temp_kelvin": 6000})
    assert mgr.settings["pause"]["fixed"] is None
    hass.states.async_set("media_player.box", "paused")
    await until(lambda: mgr.settings["pause"]["fixed"])
    warm = mgr.settings["pause"]["fixed"]
    assert not mgr.settings["pause"]["on"] and mgr._extra_task  # the other lights are still driven
    assert max(warm["hue"]) == pytest.approx(0.5) and max(warm["extra"]) == pytest.approx(0.5)
    assert all(c[0] > c[1] > c[2] for c in warm.values())
    mgr.set_pause(kelvin=6500)
    await hass.async_block_till_done()
    cool = mgr.settings["pause"]["fixed"]
    assert all(c[2] > 0.85 * max(c) for c in cool.values())
    # A tunable white light gets exactly this white, as far as it can.
    mgr.save_preset("game", {**mgr.presets["game"], "extra_lights": [{"entity_id": "light.bulb", "update_hz": 10}]})
    mgr.streamer.extra_out = [cool["extra"]]
    await until(lambda: any(d.get("color_temp_kelvin") == 6000 for _, d in services))
    mgr.set_pause(mode="color", color="#800040", brightness=100)
    await hass.async_block_till_done()
    assert mgr.settings["pause"]["fixed"]["hue"] == pytest.approx([1, 0, 0.5])
    mgr.set_pause(color="#000000")
    await hass.async_block_till_done()
    assert mgr.settings["pause"]["fixed"]["hue"] == [0, 0, 0]
    hass.states.async_set("media_player.box", "playing")
    await hass.async_block_till_done()
    assert mgr.settings["pause"]["fixed"] is None


@pytest.mark.parametrize(
    ("change", "valid"),
    [({"color": "#12aBcd"}, True), ({"color": "red"}, False), ({"kelvin": 2700}, True), ({"kelvin": 900}, False), ({"mode": "white"}, True), ({"mode": "x"}, False)],
)
def test_the_panel_can_only_set_what_makes_sense(change, valid):
    schema, message = websocket.ws_set_pause._ws_schema, {"id": 1, "type": "ambilight_hue_stream/set_pause", **change}
    if valid:
        assert schema(message)
    else:
        with pytest.raises(vol.Invalid):
            schema(message)


async def test_no_pause_after_the_entry_was_unloaded(hass, integration, quick_pause):
    mgr = await with_players(hass)
    hass.states.async_set("media_player.box", "paused")
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(mgr.entry.entry_id)
    assert mgr._pause_timer is None and mgr._pause_unsub is None


async def test_the_panel_asks_once_how_it_goes_after_some_hours(hass, integration, hass_storage):
    entry = make_entry(hass, area="area-1")
    hass.config_entries.async_update_entry(entry, data={**entry.data, "tv_name": "55OLED909 Philips"})
    await hass.config_entries.async_setup(entry.entry_id)
    key, mgr = f"ambilight_hue_stream.{entry.entry_id}", entry.runtime_data
    mgr._count_sync(2 * 3600)
    assert not mgr.status()["feedback"]
    await hass.config_entries.async_reload(entry.entry_id)
    mgr = entry.runtime_data
    assert mgr._synced_s == 2 * 3600  # the time before a restart counts
    mgr._count_sync(3600)
    assert mgr.status()["feedback"]

    connection = Mock()
    answer = websocket.ws_feedback.__wrapped__.__wrapped__
    with patch(f"{PKG}.manager.discovery.read_system", return_value={"model": "", "name": "Living room", "platform": "MSAF_2019_P", "android": True}):
        await answer(hass, connection, {"id": 1, "answer": "yes"})
    sent = connection.send_result.call_args[0][1]
    assert sent["model"] == "55OLED909" and sent["system"] == "Google TV / Android TV (MSAF_2019_P)" and sent["version"]
    assert not mgr.status()["feedback"]
    await hass.config_entries.async_reload(entry.entry_id)
    assert hass_storage[key]["data"]["answered"]
    entry.runtime_data._count_sync(9 * 3600)
    assert not entry.runtime_data.status()["feedback"]


async def test_only_time_with_colors_counts_as_synced(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    layer = {"left": {"0": {"r": 90, "g": 0, "b": 0}}}
    black = {"left": {"0": {"r": 0, "g": 0, "b": 0}}}
    answer = Mock(status_code=200, ok=True, text="", json=Mock(return_value={"powerstate": "On", "layer1": layer}))
    for shown, counts in ((None, False), (black, False), (layer, True)):
        mgr._synced_s = 0.0
        with patch.object(mgr.streamer, "fresh_layer", return_value=shown):
            await poll(hass, mgr, lambda self, url, **_: answer, 5)
        assert (mgr._synced_s > 0) is counts
