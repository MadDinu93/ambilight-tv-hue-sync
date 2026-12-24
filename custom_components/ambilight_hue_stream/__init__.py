"""Ambilight TV + Hue Sync: Philips Ambilight colors -> Hue Entertainment area, low latency."""

from __future__ import annotations

import logging
from pathlib import Path

import voluptuous as vol

from homeassistant.components import panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration

from . import hue_http, websocket
from .adb_source import AdbSource
from .const import CONF_ADB, CONF_ENT_ID, CONF_HUE_CERT, CONF_HUE_HOST, CONF_TV_HOST, DOMAIN, PANEL_URL, STATIC_URL, TUNABLES
from .manager import Manager, preset_store

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.SWITCH, Platform.SELECT, Platform.SENSOR]
_LOGGER = logging.getLogger(__name__)
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)



def _panel_stamp() -> int:
    """Changes whenever panel.js does, so that browsers never keep an old copy of the panel."""
    try:
        return int((Path(__file__).parent / "frontend" / "panel.js").stat().st_mtime)
    except OSError:
        return 0

async def async_serve_frontend(hass: HomeAssistant) -> None:
    """Serve the panel."""
    if hass.data.get(f"{DOMAIN}_static"):
        return
    hass.data[f"{DOMAIN}_static"] = True
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), cache_headers=False)]
    )


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    websocket.async_register(hass)
    await async_serve_frontend(hass)

    def managers(call: ServiceCall) -> list[Manager]:
        """The TV the action is for, or all of them when none was chosen."""
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if wanted := call.data.get(ATTR_CONFIG_ENTRY_ID):
            entries = [e for e in entries if e.entry_id == wanted]
            if not entries:
                raise ServiceValidationError(f"Ambilight TV + Hue Sync has no loaded entry with the id {wanted}")
        return [e.runtime_data for e in entries]

    def with_preset(call: ServiceCall, wanted: str) -> list[tuple[Manager, str]]:
        """The managers that have this preset (by id or name), and its id there: every TV has its own presets."""
        found = [(m, wanted if wanted in m.presets else m.find_by_name(wanted)) for m in managers(call)]
        found = [(m, pid) for m, pid in found if pid is not None]
        if not found:
            raise ServiceValidationError(f"Unknown preset: {wanted}")
        return found

    async def activate_preset(call: ServiceCall) -> None:
        for mgr, pid in with_preset(call, call.data["preset"]):
            mgr.activate(pid)

    async def start(call: ServiceCall) -> None:
        for mgr in managers(call):
            await mgr.async_start()

    async def stop(call: ServiceCall) -> None:
        for mgr in managers(call):
            await mgr.async_stop()

    async def set_preset_value(call: ServiceCall) -> None:
        wanted = call.data.get("preset")
        for mgr, pid in with_preset(call, wanted) if wanted else [(m, None) for m in managers(call)]:
            mgr.set_tunable(pid, call.data["key"], call.data["value"])

    target = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
    hass.services.async_register(
        DOMAIN, "activate_preset", activate_preset, vol.Schema({**target, vol.Required("preset"): cv.string})
    )
    hass.services.async_register(DOMAIN, "start", start, vol.Schema(target))
    hass.services.async_register(DOMAIN, "stop", stop, vol.Schema(target))
    hass.services.async_register(
        DOMAIN,
        "set_preset_value",
        set_preset_value,
        vol.Schema(
            {
                **target,
                vol.Optional("preset"): cv.string,
                vol.Required("key"): vol.In(sorted(TUNABLES)),
                vol.Required("value"): vol.Coerce(float),
            }
        ),
    )
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version == 1 and entry.minor_version < 2:
        # The unique id used to contain the TV's IP address, which can change. The area's id does not.
        unique_id = entry.data[CONF_ENT_ID]
        if any(e.unique_id == unique_id for e in hass.config_entries.async_entries(DOMAIN) if e is not entry):
            unique_id = entry.unique_id  # two entries stream to the same area: leave this one as it is
        hass.config_entries.async_update_entry(entry, unique_id=unique_id, minor_version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not entry.data.get(CONF_HUE_CERT):
        # Entries made before certificate pinning: trust the certificate the bridge shows now, from here on it is checked.
        try:
            fingerprint = await hass.async_add_executor_job(hue_http.fetch_fingerprint, entry.data[CONF_HUE_HOST])
        except OSError as exc:  # the bridge is off: it is pinned the next time
            _LOGGER.debug("could not read the Hue bridge certificate: %s", exc)
        else:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HUE_CERT: fingerprint})
    mgr = Manager(hass, entry, f"{DOMAIN}_{entry.entry_id}_update")
    await mgr.async_load()
    if entry.data.get(CONF_ADB, True):
        mgr.adb = AdbSource(hass, entry.data[CONF_TV_HOST], hass.config.path(".storage", f"{DOMAIN}_adbkey"), lambda source: mgr.on_tv_source(source), lambda: mgr.tv_online, mgr.notify)
        mgr.adb.start()
    elif stale := er.async_get(hass).async_get_entity_id(Platform.SENSOR, DOMAIN, f"{entry.entry_id}_tv_source"):
        er.async_get(hass).async_remove(stale)  # the sensor was switched off with Reconfigure
    entry.runtime_data = mgr
    entry.async_on_unload(entry.add_update_listener(_options_updated))

    async def on_stop(_event) -> None:  # entries are not unloaded when Home Assistant stops
        await mgr.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.async_create_task(mgr.async_refresh_channels())
    mgr.start_color_poll()

    if PANEL_URL not in hass.data.get("frontend_panels", {}):
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name="ambilight-hue-panel",
            frontend_url_path=PANEL_URL,
            module_url=f"{STATIC_URL}/panel.js?v={(await async_get_integration(hass, DOMAIN)).version}-{_panel_stamp()}",
            sidebar_title="Ambilight TV + Hue Sync",
            sidebar_icon="mdi:television-ambient-light",
            require_admin=False,
            config={},  # no entry id: the panel talks to whichever entry is loaded, so removing one cannot orphan it
        )
    return True


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    entry.runtime_data.options_changed()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    mgr: Manager = entry.runtime_data
    await mgr.async_shutdown()
    if mgr.adb:
        await mgr.adb.stop()
    if not [e for e in hass.config_entries.async_loaded_entries(DOMAIN) if e.entry_id != entry.entry_id]:
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL_URL)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The integration was deleted: its presets go too."""
    await preset_store(hass, entry.entry_id).async_remove()
