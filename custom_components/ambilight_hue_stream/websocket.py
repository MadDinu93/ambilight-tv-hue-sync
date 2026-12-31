"""Websocket API used by the sidebar panel."""

from __future__ import annotations

from datetime import timedelta

import requests
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval

from . import colortest
from .api import ApiError
from .areas import async_pairs, async_set_area
from .const import AUTO_HDMI, AUTO_OFF, AUTO_TV_ON, DOMAIN, OPT_PAUSE, OPT_PAUSE_BRIGHTNESS, OPT_PAUSE_KELVIN, OPT_PAUSE_SATURATION, PAUSE_LIMITS, PAUSE_MODES, SOURCE_KEYS
from .manager import MAX_IMPORT

COLORS_INTERVAL = timedelta(milliseconds=200)


def _manager(hass: HomeAssistant, entry_id: str | None):
    entries = [e for e in hass.config_entries.async_loaded_entries(DOMAIN) if getattr(e, "runtime_data", None)]
    if entry_id:
        entries = [e for e in entries if e.entry_id == entry_id]
    return entries[0].runtime_data if entries else None


def _need_manager(hass: HomeAssistant, connection, msg):
    """The manager for this command, or None after answering with an error."""
    mgr = _manager(hass, msg.get("entry_id"))
    if mgr is None:
        connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")
    return mgr


def _lights(hass: HomeAssistant) -> list[dict]:
    return sorted(
        ({"entity_id": s.entity_id, "name": s.attributes.get("friendly_name", s.entity_id)} for s in hass.states.async_all("light")),
        key=lambda x: x["name"].lower(),
    )


@callback
def async_register(hass: HomeAssistant) -> None:
    for cmd in (ws_get, ws_activate, ws_save, ws_delete, ws_run, ws_reset, ws_refresh_positions, ws_subscribe, ws_colors, ws_connection_test, ws_report, ws_import, ws_detect_rate, ws_set_auto, ws_set_pause, ws_ask_adb, ws_feedback, ws_pairs, ws_set_area):
        websocket_api.async_register_command(hass, cmd)


def _entries(hass: HomeAssistant) -> list[dict]:
    """Every TV that is set up, for the choice in the panel."""
    return [
        {"entry_id": e.entry_id, "title": e.title}
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if getattr(e, "runtime_data", None)
    ]


def _reply(hass, connection, msg, mgr):
    connection.send_result(msg["id"], {**mgr.status(), "entry_id": mgr.entry.entry_id, "entries": _entries(hass), "lights": _lights(hass)})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/get", vol.Optional("entry_id"): str})
@websocket_api.async_response
async def ws_get(hass, connection, msg):
    mgr = _manager(hass, msg.get("entry_id"))
    if not mgr:
        return connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")
    if not mgr.hue_channels:
        await mgr.async_refresh_channels()
    _reply(hass, connection, msg, mgr)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/subscribe", vol.Optional("entry_id"): str}
)
@callback
def ws_subscribe(hass, connection, msg):
    mgr = _manager(hass, msg.get("entry_id"))
    if not mgr:
        return connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")

    entry_id = mgr.entry.entry_id
    watched = None  # the manager this panel is counted at

    @callback
    def forward() -> None:
        # Looked up every time: a reload of the entry (new pairing, new address) replaces the manager.
        nonlocal watched
        if (current := _manager(hass, entry_id)) is None:
            return
        if current is not watched:
            watched = current
            current.viewers += 1
            hass.async_create_task(current.async_refresh_channels())
        connection.send_message(websocket_api.event_message(msg["id"], current.status()))

    @callback
    def entry_changed(_change, entry) -> None:
        if entry.entry_id == entry_id and entry.state is ConfigEntryState.LOADED:
            forward()

    unsubs = [
        async_dispatcher_connect(hass, mgr.signal, forward),
        async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, entry_changed),
    ]

    @callback
    def unsubscribe() -> None:
        for unsub in unsubs:
            unsub()
        if watched is not None:
            watched.viewers -= 1

    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    forward()


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/colors", vol.Optional("entry_id"): str})
@callback
def ws_colors(hass, connection, msg):
    """What every Hue light and the edges of the TV show now, for dashboards: Home Assistant itself does not see the streamed colors."""
    mgr = _manager(hass, msg.get("entry_id"))
    if not mgr:
        return connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")

    entry_id = mgr.entry.entry_id
    sent = None

    @callback
    def send(_now=None) -> None:
        nonlocal sent
        current = _manager(hass, entry_id)  # a reload of the entry replaces the manager
        streamer = current.streamer if current else None
        colors = streamer.hue_out if streamer and streamer.running else {}
        names = {c["id"]: c["name"] for c in current.hue_channels} if colors else {}
        lights = [{"name": names[i], "rgb": [round(v, 3) for v in rgb]} for i, rgb in colors.items() if names.get(i)]
        if (data := {"running": bool(colors), "lights": lights, "tv": current.tv_edges() if current else None}) != sent:
            sent = data
            connection.send_message(websocket_api.event_message(msg["id"], data))

    connection.subscriptions[msg["id"]] = async_track_time_interval(hass, send, COLORS_INTERVAL)
    connection.send_result(msg["id"])
    send()


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/activate", vol.Optional("entry_id"): str, vol.Required("preset"): str}
)
@callback
def ws_activate(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    try:
        mgr.activate(msg["preset"])
    except KeyError:
        return connection.send_error(msg["id"], "not_found", "unknown preset")
    _reply(hass, connection, msg, mgr)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/save",
        vol.Optional("entry_id"): str,
        vol.Optional("preset_id"): vol.Any(str, None),
        vol.Required("preset"): dict,
    }
)
@callback
def ws_save(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    pid = mgr.save_preset(msg.get("preset_id"), msg["preset"])
    connection.send_result(msg["id"], {"preset_id": pid, **mgr.status(), "lights": _lights(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/delete", vol.Optional("entry_id"): str, vol.Required("preset_id"): str}
)
@callback
def ws_delete(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    try:
        mgr.delete_preset(msg["preset_id"])
    except ValueError as exc:
        return connection.send_error(msg["id"], "invalid", str(exc))
    _reply(hass, connection, msg, mgr)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/import",
        vol.Optional("entry_id"): str,
        vol.Required("presets"): vol.All([dict], vol.Length(min=1, max=MAX_IMPORT)),
    }
)
@callback
def ws_import(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    result = mgr.import_presets(msg["presets"])
    connection.send_result(msg["id"], {**result, **mgr.status(), "lights": _lights(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_auto",
        vol.Optional("entry_id"): str,
        vol.Optional("mode"): vol.In((AUTO_OFF, AUTO_TV_ON, AUTO_HDMI)),
        vol.Optional("presets"): {vol.In(SOURCE_KEYS): vol.Any(str, None)},
    }
)
@callback
def ws_set_auto(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    try:
        mgr.set_auto(msg.get("mode"), msg.get("presets"))
    except ValueError as exc:
        return connection.send_error(msg["id"], "invalid", str(exc))
    _reply(hass, connection, msg, mgr)


def _within(option: str) -> vol.All:
    low, high = PAUSE_LIMITS[option]
    return vol.All(vol.Coerce(int), vol.Range(min=low, max=high))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_pause",
        vol.Optional("entry_id"): str,
        vol.Optional("players"): [vol.All(str, vol.Match(r"^media_player\.\w+$"))],
        vol.Optional("mode"): vol.In(PAUSE_MODES),
        vol.Optional("brightness"): _within(OPT_PAUSE_BRIGHTNESS),
        vol.Optional("saturation"): _within(OPT_PAUSE_SATURATION),
        vol.Optional("kelvin"): _within(OPT_PAUSE_KELVIN),
        vol.Optional("color"): vol.All(str, vol.Match(r"^#[0-9a-fA-F]{6}$")),
    }
)
@callback
def ws_set_pause(hass, connection, msg):
    """What the lights do while a film is paused."""
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    mgr.set_pause(**{k: msg[k] for o in OPT_PAUSE if (k := o.removeprefix("pause_")) in msg})
    _reply(hass, connection, msg, mgr)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/ask_adb", vol.Optional("entry_id"): str})
@callback
def ws_ask_adb(hass, connection, msg):
    """Show "Allow USB debugging?" on the TV again."""
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    if mgr.adb:
        mgr.adb.ask_again()
    _reply(hass, connection, msg, mgr)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/feedback", vol.Optional("entry_id"): str, vol.Required("answer"): vol.In(("yes", "no", "close"))}
)
@websocket_api.async_response
async def ws_feedback(hass, connection, msg):
    """"Does the sync work well on your TV?" was answered or closed. After "yes": what the user may send, which the panel shows."""
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    result = await mgr.async_feedback() if msg["answer"] == "yes" else {}
    mgr.feedback_answered()
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/pairs", vol.Optional("entry_id"): str})
@websocket_api.async_response
async def ws_pairs(hass, connection, msg):
    """Which TV drives which entertainment area, for all TVs."""
    connection.send_result(msg["id"], {"pairs": await async_pairs(hass)})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_area",
        vol.Required("entry_id"): str,
        vol.Required("area"): str,
        vol.Optional("swap", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_set_area(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    try:
        await async_set_area(hass, mgr.entry, msg["area"], msg["swap"])
    except ValueError as exc:
        return connection.send_error(msg["id"], "invalid", str(exc))
    except (ApiError, requests.RequestException):
        return connection.send_error(msg["id"], "failed", "The Hue bridge does not answer")
    connection.send_result(msg["id"], {"pairs": await async_pairs(hass), "entries": _entries(hass)})


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/refresh_positions", vol.Optional("entry_id"): str})
@websocket_api.async_response
async def ws_refresh_positions(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    await mgr.async_refresh_channels()
    _reply(hass, connection, msg, mgr)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/reset", vol.Optional("entry_id"): str})
@callback
def ws_reset(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    mgr.reset_defaults()
    _reply(hass, connection, msg, mgr)


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/run", vol.Optional("entry_id"): str, vol.Required("running"): bool}
)
@websocket_api.async_response
async def ws_run(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    await (mgr.async_start() if msg["running"] else mgr.async_stop())
    _reply(hass, connection, msg, mgr)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/connection_test",
        vol.Optional("entry_id"): str,
        vol.Optional("count", default=20): vol.All(int, vol.Range(min=5, max=50)),
    }
)
@websocket_api.async_response
async def ws_connection_test(hass, connection, msg):
    mgr = _manager(hass, msg.get("entry_id"))
    if not mgr:
        return connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")
    if mgr._nettest_lock.locked():
        return connection.send_error(msg["id"], "busy", "A connection test is already running")
    try:
        result = await mgr.async_connection_test(msg["count"])
    except Exception as exc:  # noqa: BLE001 - report any failure to the panel
        return connection.send_error(msg["id"], "failed", str(exc))
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/report", vol.Optional("entry_id"): str, vol.Optional("sources", default=False): bool, vol.Optional("capture"): vol.In(colortest.PLAIN), vol.Optional("show_on"): str})
@websocket_api.async_response
async def ws_report(hass, connection, msg):
    mgr = _manager(hass, msg.get("entry_id"))
    if not mgr:
        return connection.send_error(msg["id"], "not_found", "Ambilight TV + Hue Sync is not configured")
    if mgr._nettest_lock.locked():
        return connection.send_error(msg["id"], "busy", "A connection test is already running")
    try:
        if player := msg.get("show_on"):
            if not connection.user.is_admin:  # it changes what is on the TV
                return connection.send_error(msg["id"], "unauthorized", "Only an administrator can do this")
            return connection.send_result(msg["id"], {"captures": await mgr.async_show_and_capture(player)})
        if color := msg.get("capture"):
            return connection.send_result(msg["id"], {"lines": await mgr.async_capture(color)})
        result = await (mgr.async_test_sources() if msg["sources"] else mgr.async_report())
    except Exception as exc:  # noqa: BLE001 - report any failure to the panel
        return connection.send_error(msg["id"], "failed", str(exc))
    connection.send_result(msg["id"], result)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/detect_rate", vol.Optional("entry_id"): str, vol.Required("entity_id"): str}
)
@websocket_api.async_response
async def ws_detect_rate(hass, connection, msg):
    if (mgr := _need_manager(hass, connection, msg)) is None:
        return
    if not msg["entity_id"].startswith("light.") or hass.states.get(msg["entity_id"]) is None:
        return connection.send_error(msg["id"], "invalid", "Unknown light")
    try:
        result = await mgr.async_detect_rate(msg["entity_id"])
    except ValueError as exc:
        return connection.send_error(msg["id"], "invalid", str(exc))
    except Exception as exc:  # noqa: BLE001 - report any failure to the panel
        return connection.send_error(msg["id"], "failed", str(exc))
    connection.send_result(msg["id"], result)
