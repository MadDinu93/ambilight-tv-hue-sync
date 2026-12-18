"""Diagnostics download (Settings -> Devices & services -> the integration -> Download diagnostics)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ENT_ID,
    CONF_HUE_APPID,
    CONF_HUE_CERT,
    CONF_HUE_CLIENTKEY,
    CONF_HUE_HOST,
    CONF_HUE_USER,
    CONF_TV_HOST,
    CONF_TV_PASS,
    CONF_TV_USER,
)

TO_REDACT = {
    CONF_TV_HOST,
    CONF_TV_USER,
    CONF_TV_PASS,
    CONF_HUE_HOST,
    CONF_HUE_USER,
    CONF_HUE_CLIENTKEY,
    CONF_HUE_APPID,
    CONF_HUE_CERT,
    CONF_ENT_ID,
}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    mgr = entry.runtime_data
    streamer = mgr.streamer
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "state": {
            "running": streamer.running,
            "reconnecting": streamer.reconnecting,
            "error": streamer.error,
            "stats": streamer.stats,
            "tv_online": mgr.tv_online,
            "tv_source": mgr.adb.source if mgr.adb else None,
            "active_preset": mgr.active,
            "hue_certificate_pinned": bool(entry.data.get(CONF_HUE_CERT)),
        },
        "hue_channels": mgr.hue_channels,
        "presets": mgr.presets,
    }
