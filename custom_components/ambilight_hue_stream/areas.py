"""Which TV drives which Hue entertainment area: every config entry is one such pair."""

from __future__ import annotations

import asyncio
import logging

import requests
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import api, discovery
from .const import CONF_ENT_ID, CONF_HUE_CERT, CONF_HUE_HOST, CONF_HUE_USER, CONF_TV_HOST, CONF_TV_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)
TITLE = "Ambilight TV + Hue Sync: "  # followed by the name of the entertainment area


def title_for(entry: ConfigEntry, area_name: str) -> str:
    """The entry's title with another area; a title the user chose stays."""
    return f"{TITLE}{area_name}" if entry.title.startswith(TITLE) else entry.title


async def async_read_areas(hass: HomeAssistant, data: dict) -> dict[str, str]:
    """Area id -> name, from the bridge of an entry with this data."""
    return await hass.async_add_executor_job(
        api.hue_entertainment_areas, data[CONF_HUE_HOST], data[CONF_HUE_USER], data.get(CONF_HUE_CERT)
    )


async def _pair(hass: HomeAssistant, entry: ConfigEntry) -> dict:
    async def tv_name() -> str:
        info = await hass.async_add_executor_job(discovery.probe_tv, entry.data[CONF_TV_HOST])
        name = " ".join(p for p in ((info or {}).get("name"), (info or {}).get("model")) if p)
        if name and name != entry.data.get(CONF_TV_NAME):  # remembered for when the TV is off
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TV_NAME: name})
        return name or entry.data.get(CONF_TV_NAME, "")

    async def areas() -> dict[str, str]:
        try:
            return await async_read_areas(hass, entry.data)
        except (api.ApiError, requests.RequestException) as exc:
            _LOGGER.debug("could not read the entertainment areas: %s", exc)
            return {}

    name, found = await asyncio.gather(tv_name(), areas())
    return {
        "entry_id": entry.entry_id,
        "tv": name,
        "host": entry.data[CONF_TV_HOST],
        "area": entry.data[CONF_ENT_ID],
        "areas": [{"id": i, "name": n} for i, n in found.items()],
    }


async def async_pairs(hass: HomeAssistant) -> list[dict]:
    """Every TV with its area, and the areas its bridge offers (none when the bridge does not answer)."""
    return list(await asyncio.gather(*(_pair(hass, e) for e in hass.config_entries.async_loaded_entries(DOMAIN))))


async def async_set_area(hass: HomeAssistant, entry: ConfigEntry, area: str, swap: bool = False) -> None:
    """Let this TV drive another area. `swap`: a TV that uses that area now gets this one's in return."""
    async with hass.data.setdefault(f"{DOMAIN}_area_lock", asyncio.Lock()):
        old = entry.data[CONF_ENT_ID]
        if area == old:
            return
        areas = await async_read_areas(hass, entry.data)
        if area not in areas:
            raise ValueError("This entertainment area is not on the Hue bridge")
        wanted = {entry: area}
        for other in hass.config_entries.async_entries(DOMAIN):
            if other is not entry and other.data[CONF_ENT_ID] == area:
                if not swap or old not in areas:
                    raise ValueError("This entertainment area is already used by another TV")
                wanted[other] = old

        # Both let go of their lights before either takes over the other's.
        running = [e for e in wanted if (mgr := getattr(e, "runtime_data", None)) and mgr.streamer.running]
        for e in running:
            await e.runtime_data.async_stop()
        for e in wanted:
            hass.config_entries.async_update_entry(e, unique_id=None)  # two entries must never have the same one
        for e, area_id in wanted.items():
            hass.config_entries.async_update_entry(
                e, unique_id=area_id, title=title_for(e, areas[area_id]), data={**e.data, CONF_ENT_ID: area_id}
            )
        for e in wanted:
            await hass.config_entries.async_reload(e.entry_id)
        for e in running:
            if e in hass.config_entries.async_loaded_entries(DOMAIN):
                await e.runtime_data.async_start()
