"""Config flow: pair with the TV (PIN), link the Hue bridge (button), pick the entertainment area."""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from typing import Any

import requests
import voluptuous as vol

from homeassistant.components import zeroconf as ha_zeroconf
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import SelectOptionDict, SelectSelector, SelectSelectorConfig, SelectSelectorMode

from . import api, discovery, hue_http
from .areas import TITLE, async_read_areas, title_for
from .const import (
    AUTO_HDMI,
    AUTO_OFF,
    AUTO_TV_ON,
    CONF_ADB,
    CONF_ENT_ID,
    CONF_HUE_APPID,
    CONF_HUE_CERT,
    CONF_HUE_CLIENTKEY,
    CONF_HUE_HOST,
    CONF_HUE_USER,
    CONF_TV_HOST,
    CONF_TV_NAME,
    CONF_TV_PASS,
    CONF_TV_USER,
    DOMAIN,
    OPT_AUTO,
    OPT_PRESET_PREFIX,
    SOURCE_KEYS,
)

_LOGGER = logging.getLogger(__name__)

MANUAL = "manual"
CONF_TV_CHOICE = "tv_choice"
CONF_HUE_CHOICE = "hue_choice"
CONF_RESCAN = "rescan"

# Waiting for the link button of the Hue bridge
LINK_POLL_S = 2
LINK_WAIT_S = 120
LINK_MAX_FAILURES = 3  # requests in a row that got no answer

NO_PRESET = "none"


def _button_picture() -> str:
    """The "press the button" picture as markdown. Embedded, so that showing it does not depend on another request."""
    try:
        svg = (Path(__file__).parent / "frontend" / "press-button.svg").read_bytes()
    except OSError:
        return ""  # the text alone is enough
    return f"![](data:image/svg+xml;base64,{base64.b64encode(svg).decode()})"


class AmbiHueConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return AmbiHueOptionsFlow()

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._pairing: dict | None = None
        self._areas: dict[str, str] = {}
        self._area_step = "reconfigure_area"
        self._found: dict[str, list[dict]] | None = None  # autodiscovered devices, filled on first display
        self._last: dict[str, Any] = {}  # what the user entered last, to refill the form after an error
        self._updates: dict[str, Any] = {}  # new addresses waiting for the certificate to be trusted
        self._link_task: asyncio.Task | None = None  # waits for the bridge's link button
        self._link_data: dict[str, Any] = {}  # the key and certificate it got
        self._link_error: str | None = None
        self._picture = ""
        self._link_step = "hue_link"  # the step to go back to for another try

    async def _discover(self) -> None:
        try:
            azc = await ha_zeroconf.async_get_async_instance(self.hass)
            self._found = await discovery.async_discover(self.hass, azc)
        except Exception as exc:  # noqa: BLE001 - discovery is a convenience; manual entry must always work
            _LOGGER.debug("device discovery failed: %s", exc)
            self._found = {"tvs": [], "bridges": []}

    @staticmethod
    def _pick(user_input: dict, manual_key: str, choice_key: str) -> str:
        """A typed address wins over the list selection."""
        manual = (user_input.get(manual_key) or "").strip()
        choice = user_input.get(choice_key)
        return manual or ("" if choice in (None, MANUAL) else str(choice))

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            self._last = dict(user_input)
            if user_input.get(CONF_RESCAN):
                self._found = None
            else:
                tv = self._pick(user_input, CONF_TV_HOST, CONF_TV_CHOICE)
                hue = self._pick(user_input, CONF_HUE_HOST, CONF_HUE_CHOICE)
                if not tv:
                    errors["base"] = "no_tv"
                elif not hue:
                    errors["base"] = "no_bridge"
                else:
                    self._data.update({CONF_TV_HOST: tv, CONF_HUE_HOST: hue, CONF_ADB: user_input.get(CONF_ADB, True)})
                    try:
                        self._pairing = await self.hass.async_add_executor_job(api.tv_pair_request, tv)
                    except (api.ApiError, requests.RequestException) as exc:
                        _LOGGER.warning("TV pairing request failed: %s", exc)
                        errors["base"] = "tv_unreachable"
                    else:
                        return await self.async_step_tv_pin()
        if self._found is None:
            await self._discover()
        tvs, bridges = self._found["tvs"], self._found["bridges"]
        ok_tvs = [d for d in tvs if d["compatible"]]
        ok_bridges = [d for d in bridges if d["compatible"]]

        def selector(devices: list[dict], label) -> SelectSelector:
            options = [SelectOptionDict(value=d["host"], label=label(d)) for d in devices]
            options.append(SelectOptionDict(value=MANUAL, label="Enter the address manually (below)"))
            return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST))

        entries = self._async_current_entries()
        used_tvs = {e.data[CONF_TV_HOST] for e in entries}
        used_bridges = {e.data[CONF_HUE_HOST] for e in entries}

        def default(devices: list[dict], key: str) -> str:
            hosts = [d["host"] for d in devices]
            previous = self._last.get(key)
            if previous in [*hosts, MANUAL]:
                return previous
            # Adding another TV: one that is not set up yet, on the bridge that is.
            if key == CONF_TV_CHOICE:
                preferred = [h for h in hosts if h not in used_tvs]
            else:
                preferred = [h for h in hosts if h in used_bridges]
            return next(iter(preferred or hosts), MANUAL)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TV_CHOICE, default=default(ok_tvs, CONF_TV_CHOICE)): selector(ok_tvs, discovery.tv_label),
                    vol.Optional(CONF_TV_HOST, default=self._last.get(CONF_TV_HOST, "")): str,
                    vol.Required(CONF_HUE_CHOICE, default=default(ok_bridges, CONF_HUE_CHOICE)): selector(ok_bridges, discovery.bridge_label),
                    vol.Optional(CONF_HUE_HOST, default=self._last.get(CONF_HUE_HOST, "")): str,
                    vol.Required(CONF_ADB, default=self._last.get(CONF_ADB, True)): bool,
                    vol.Optional(CONF_RESCAN, default=False): bool,
                }
            ),
            description_placeholders={"tv_table": discovery.tv_table(tvs), "bridge_table": discovery.bridge_table(bridges)},
            errors=errors,
        )

    async def async_step_tv_pin(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None and self._pairing:
            try:
                user, password = await self.hass.async_add_executor_job(
                    api.tv_pair_grant, self._data[CONF_TV_HOST], self._pairing, user_input["pin"].strip()
                )
            except (api.ApiError, requests.RequestException) as exc:
                _LOGGER.warning("TV pairing grant failed: %s", exc)
                errors["base"] = "bad_pin"
                self._pairing = None  # the PIN is used up: the TV shows a new one
            else:
                self._data[CONF_TV_USER], self._data[CONF_TV_PASS] = user, password
                if await self._reuse_bridge():
                    return await self.async_step_area()
                return await self.async_step_hue_link()
        if self._pairing is None:
            try:
                self._pairing = await self.hass.async_add_executor_job(api.tv_pair_request, self._data[CONF_TV_HOST])
            except (api.ApiError, requests.RequestException) as exc:
                _LOGGER.warning("TV pairing request failed: %s", exc)
                errors["base"] = "tv_unreachable"
        return self.async_show_form(step_id="tv_pin", data_schema=vol.Schema({vol.Required("pin"): str}), errors=errors)

    async def _reuse_bridge(self) -> bool:
        """Take over the key of an entry that is already linked to this bridge, if the bridge still accepts it."""
        for entry in self._async_current_entries():
            if entry.data[CONF_HUE_HOST] != self._data[CONF_HUE_HOST] or not entry.data.get(CONF_HUE_CERT):
                continue
            try:
                await async_read_areas(self.hass, entry.data)  # only sent to the bridge with the saved certificate
            except (api.ApiError, requests.RequestException) as exc:
                _LOGGER.debug("the saved Hue key cannot be used again: %s", exc)
                continue
            keys = (CONF_HUE_USER, CONF_HUE_CLIENTKEY, CONF_HUE_APPID, CONF_HUE_CERT)
            self._data.update({k: entry.data[k] for k in keys})
            return True
        return False

    def _area_choices(self, own: ConfigEntry | None = None) -> dict[str, str]:
        """Area id -> name, followed by the TV that uses it already."""
        used = {
            e.data[CONF_ENT_ID]: e.data.get(CONF_TV_NAME) or e.data[CONF_TV_HOST]
            for e in self._async_current_entries() if own is None or e.entry_id != own.entry_id
        }
        return {i: f"{name} ({used[i]})" if i in used else name for i, name in self._areas.items()}

    async def _wait_for_button(self, host: str) -> str | None:
        """Ask the bridge for a key until its link button is pressed. Returns the error to show, or None when linked."""
        try:
            fingerprint = await self.hass.async_add_executor_job(hue_http.fetch_fingerprint, host)
        except OSError as exc:
            _LOGGER.warning("Could not reach the Hue bridge: %s", exc)
            return "hue_unreachable"
        failures = 0
        deadline = self.hass.loop.time() + LINK_WAIT_S
        while self.hass.loop.time() < deadline:
            try:
                key = await self.hass.async_add_executor_job(api.hue_register, host, fingerprint)
            except api.ApiError as exc:
                _LOGGER.warning("Hue registration failed: %s", exc)
                return "hue_unreachable"
            except (requests.RequestException, OSError) as exc:
                failures += 1  # one lost request should not end the wait
                if failures >= LINK_MAX_FAILURES:
                    _LOGGER.warning("Hue registration failed: %s", exc)
                    return "hue_unreachable"
                key = None
            else:
                failures = 0
            if key:
                self._link_data = {
                    CONF_HUE_USER: key["username"],
                    CONF_HUE_CLIENTKEY: key["clientkey"],
                    CONF_HUE_APPID: key["appid"],
                    CONF_HUE_CERT: fingerprint,
                }
                return None
            await asyncio.sleep(LINK_POLL_S)
        return "link_button"

    async def _link_progress(self, step_id: str, next_step_id: str) -> ConfigFlowResult:
        """Show "press the button" and go on to `next_step_id` by itself once it was pressed."""
        if self._link_task is None:
            self._picture = await self.hass.async_add_executor_job(_button_picture)
            # in the background, so that it does not hold up a shutdown of Home Assistant
            self._link_task = self.hass.async_create_background_task(
                self._wait_for_button(self._data[CONF_HUE_HOST]), f"{DOMAIN}_link_button"
            )
        if not self._link_task.done():
            return self.async_show_progress(
                step_id=step_id,
                progress_action="press_button",
                description_placeholders={"image": self._picture},
                progress_task=self._link_task,
            )
        self._link_error = self._link_task.result()
        self._link_task = None
        if self._link_error:
            self._link_step = step_id
            return self.async_show_progress_done(next_step_id="hue_link_retry")
        self._data.update(self._link_data)
        return self.async_show_progress_done(next_step_id=next_step_id)

    async def async_step_hue_link(self, user_input=None) -> ConfigFlowResult:
        return await self._link_progress("hue_link", "area")

    async def async_step_hue_link_retry(self, user_input=None) -> ConfigFlowResult:
        """The button was not pressed in time, or the bridge did not answer: submitting waits again."""
        if user_input is not None:
            return await getattr(self, f"async_step_{self._link_step}")()
        return self.async_show_form(
            step_id="hue_link_retry", data_schema=vol.Schema({}), errors={"base": self._link_error}
        )

    async def async_step_area(self, user_input=None) -> ConfigFlowResult:
        # Without an area: the first visit (which may still carry the input of an earlier step), or another try after
        # the areas could not be read.
        errors = {}
        if user_input and CONF_ENT_ID in user_input and any(
            e.data[CONF_ENT_ID] == user_input[CONF_ENT_ID] for e in self._async_current_entries()
        ):
            errors["base"] = "area_in_use"  # another one can be chosen: the pairings made so far are kept
        elif user_input and CONF_ENT_ID in user_input:
            self._data[CONF_ENT_ID] = user_input[CONF_ENT_ID]
            await self.async_set_unique_id(user_input[CONF_ENT_ID])
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=f"{TITLE}{self._areas[user_input[CONF_ENT_ID]]}", data=self._data)
        try:
            self._areas = await self.hass.async_add_executor_job(
                api.hue_entertainment_areas, self._data[CONF_HUE_HOST], self._data[CONF_HUE_USER], self._data.get(CONF_HUE_CERT)
            )
        except (api.ApiError, requests.RequestException) as exc:  # keep the pairings made so far
            _LOGGER.warning("Could not read the entertainment areas: %s", exc)
            return self.async_show_form(step_id="area", data_schema=vol.Schema({}), errors={"base": "hue_unreachable"})
        if not self._areas:
            return self.async_abort(reason="no_areas")
        return self.async_show_form(
            step_id="area",
            data_schema=vol.Schema({vol.Required(CONF_ENT_ID): vol.In(self._area_choices())}),
            errors=errors,
        )

    # ---- the TV or the bridge no longer accepts us ---------------------------
    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        self._reauth_entry = self._get_reauth_entry()
        self._data = dict(self._reauth_entry.data)
        self._pairing = None
        reason = self.context.get("reauth_reason")
        if reason == "tv":
            return await self.async_step_reauth_tv()
        if reason == "hue":
            return await self.async_step_reauth_hue()
        if reason == "cert":
            return await self.async_step_reauth_cert()
        return self.async_show_menu(step_id="reauth", menu_options=["reauth_tv", "reauth_hue", "reauth_cert"])

    async def async_step_reauth_tv(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        host = self._data[CONF_TV_HOST]
        if user_input is not None and self._pairing:
            try:
                user, password = await self.hass.async_add_executor_job(
                    api.tv_pair_grant, host, self._pairing, user_input["pin"].strip()
                )
            except (api.ApiError, requests.RequestException) as exc:
                _LOGGER.warning("TV pairing grant failed: %s", exc)
                errors["base"] = "bad_pin"
                self._pairing = None  # the PIN is used up: the TV shows a new one
            else:
                return self.async_update_reload_and_abort(
                    self._reauth_entry, data_updates={CONF_TV_USER: user, CONF_TV_PASS: password}
                )
        if self._pairing is None:
            try:
                self._pairing = await self.hass.async_add_executor_job(api.tv_pair_request, host)
            except (api.ApiError, requests.RequestException) as exc:
                _LOGGER.warning("TV pairing request failed: %s", exc)
                errors["base"] = "tv_unreachable"
        return self.async_show_form(step_id="reauth_tv", data_schema=vol.Schema({vol.Required("pin"): str}), errors=errors)

    async def async_step_reauth_hue(self, user_input=None) -> ConfigFlowResult:
        return await self._link_progress("reauth_hue", "reauth_hue_done")

    async def async_step_reauth_hue_done(self, user_input=None) -> ConfigFlowResult:
        self._updates = dict(self._link_data)
        return await self._finish_with_area(self._reauth_entry, "reauth_area", only_if_missing=True)

    async def async_step_reauth_area(self, user_input=None) -> ConfigFlowResult:
        return self._area_chosen(self._reauth_entry, user_input)

    # ---- another entertainment area for an entry that exists ---------------------
    async def _finish_with_area(self, entry: ConfigEntry, step_id: str, only_if_missing: bool) -> ConfigFlowResult:
        """Save `self._updates`, after asking for the entertainment area if there is something to choose."""
        self._area_step = step_id
        data = {**entry.data, **self._updates}
        try:
            self._areas = await self.hass.async_add_executor_job(
                api.hue_entertainment_areas, data[CONF_HUE_HOST], data[CONF_HUE_USER], data.get(CONF_HUE_CERT)
            )
        except (api.ApiError, requests.RequestException) as exc:  # e.g. another bridge, which has to be linked first
            _LOGGER.warning("Could not read the entertainment areas, the saved one is kept: %s", exc)
            self._areas = {}
        known = data[CONF_ENT_ID] in self._areas
        if not self._areas or (known and (only_if_missing or len(self._areas) == 1)):
            return self.async_update_reload_and_abort(entry, data_updates=self._updates)
        return self._area_chosen(entry, None)

    def _area_chosen(self, entry: ConfigEntry, user_input: dict | None) -> ConfigFlowResult:
        errors = {}
        current = entry.data[CONF_ENT_ID]
        if user_input is not None:
            area = user_input[CONF_ENT_ID]
            others = [e for e in self.hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id]
            if area == current:
                return self.async_update_reload_and_abort(entry, data_updates=self._updates)
            if not any(area in (e.unique_id, e.data.get(CONF_ENT_ID)) for e in others):
                changes: dict[str, Any] = {"unique_id": area, "data_updates": {**self._updates, CONF_ENT_ID: area}}
                changes["title"] = title_for(entry, self._areas[area])
                return self.async_update_reload_and_abort(entry, **changes)
            errors["base"] = "area_in_use"
        field = vol.Required(CONF_ENT_ID, default=current) if current in self._areas else vol.Required(CONF_ENT_ID)
        return self.async_show_form(
            step_id=self._area_step, data_schema=vol.Schema({field: vol.In(self._area_choices(entry))}), errors=errors
        )

    async def async_step_reauth_cert(self, user_input=None) -> ConfigFlowResult:
        host = self._data[CONF_HUE_HOST]
        try:
            fingerprint = await self.hass.async_add_executor_job(hue_http.fetch_fingerprint, host)
        except OSError as exc:
            _LOGGER.warning("Could not read the Hue bridge certificate: %s", exc)
            return self.async_show_form(
                step_id="reauth_cert",
                data_schema=vol.Schema({}),
                errors={"base": "hue_unreachable"},
                description_placeholders={"fingerprint": "?"},
            )
        if user_input is not None:
            return self.async_update_reload_and_abort(self._reauth_entry, data_updates={CONF_HUE_CERT: fingerprint})
        return self.async_show_form(
            step_id="reauth_cert",
            data_schema=vol.Schema({}),
            description_placeholders={"fingerprint": self._shown(fingerprint)},
        )

    @staticmethod
    def _shown(fingerprint: str) -> str:
        return ":".join(fingerprint[i : i + 2] for i in range(0, 32, 2)).upper() + "..."

    # ---- another IP address or entertainment area, or the TV source sensor on / off ----------------------------
    async def async_step_reconfigure(self, user_input=None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is not None:
            tv, hue = user_input[CONF_TV_HOST].strip(), user_input[CONF_HUE_HOST].strip()
            tv_info = await self.hass.async_add_executor_job(discovery.probe_tv, tv)
            bridge_info = await self.hass.async_add_executor_job(discovery.probe_bridge, hue)
            updates: dict[str, Any] = {CONF_TV_HOST: tv, CONF_HUE_HOST: hue, CONF_ADB: user_input[CONF_ADB]}
            if not tv_info or not tv_info["compatible"]:
                errors["base"] = "tv_not_found"
            elif not bridge_info or not bridge_info["compatible"]:
                errors["base"] = "bridge_not_found"
            elif hue != entry.data[CONF_HUE_HOST]:
                try:  # the same bridge shows the same certificate at its new address
                    updates[CONF_HUE_CERT] = await self.hass.async_add_executor_job(hue_http.fetch_fingerprint, hue)
                except OSError:
                    errors["base"] = "bridge_not_found"
                else:
                    if entry.data.get(CONF_HUE_CERT) not in (None, updates[CONF_HUE_CERT]):
                        self._updates = updates
                        return await self.async_step_reconfigure_cert()
            if not errors:
                self._updates = updates
                return await self._finish_with_area(entry, "reconfigure_area", only_if_missing=False)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TV_HOST, default=entry.data[CONF_TV_HOST]): str,
                    vol.Required(CONF_HUE_HOST, default=entry.data[CONF_HUE_HOST]): str,
                    vol.Required(CONF_ADB, default=entry.data.get(CONF_ADB, True)): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure_cert(self, user_input=None) -> ConfigFlowResult:
        """The new address shows another certificate than the saved one: only go on if the user trusts it."""
        if user_input is not None:
            return await self._finish_with_area(self._get_reconfigure_entry(), "reconfigure_area", only_if_missing=False)
        return self.async_show_form(
            step_id="reconfigure_cert",
            data_schema=vol.Schema({}),
            description_placeholders={"fingerprint": self._shown(self._updates[CONF_HUE_CERT])},
        )

    async def async_step_reconfigure_area(self, user_input=None) -> ConfigFlowResult:
        return self._area_chosen(self._get_reconfigure_entry(), user_input)


class AmbiHueOptionsFlow(OptionsFlow):
    """Start / stop by themselves, and a preset for each TV input."""

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is not None:
            return self.async_create_entry(data={k: v for k, v in user_input.items() if v != NO_PRESET})
        mgr = getattr(entry, "runtime_data", None)
        has_adb = bool(mgr.adb) if mgr else bool(entry.data.get(CONF_ADB, True))
        modes = [AUTO_OFF, AUTO_TV_ON] + ([AUTO_HDMI] if has_adb else [])
        current = entry.options.get(OPT_AUTO, AUTO_OFF)
        schema: dict = {
            vol.Required(OPT_AUTO, default=current if current in modes else AUTO_OFF): SelectSelector(
                SelectSelectorConfig(options=modes, translation_key="auto_mode", mode=SelectSelectorMode.DROPDOWN)
            )
        }
        if has_adb and mgr:
            presets = [SelectOptionDict(value=NO_PRESET, label="-")] + [
                SelectOptionDict(value=pid, label=p["name"]) for pid, p in mgr.presets.items()
            ]
            for key in SOURCE_KEYS:
                name = OPT_PRESET_PREFIX + key
                value = entry.options.get(name, NO_PRESET)
                schema[vol.Required(name, default=value if value in mgr.presets else NO_PRESET)] = SelectSelector(
                    SelectSelectorConfig(options=presets, mode=SelectSelectorMode.DROPDOWN)
                )
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
