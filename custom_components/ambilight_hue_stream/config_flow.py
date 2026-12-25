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
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)
from homeassistant.loader import async_get_integration

from . import api, discovery, hue_http, setup_check
from .areas import TITLE, async_read_areas, title_for
from .tv import Tv, check_colors, check_details, has_colors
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
    CONF_TV_API,
    CONF_TV_HOST,
    CONF_TV_NAME,
    CONF_TV_PASS,
    CONF_TV_USER,
    DOMAIN,
    OPT_AUTO,
    OPT_PAUSE,
    OPT_PRESET_PREFIX,
    SOURCE_KEYS,
)

_LOGGER = logging.getLogger(__name__)

MANUAL = "manual"
CONF_TV_CHOICE = "tv_choice"
CONF_HUE_CHOICE = "hue_choice"
CONF_RESCAN = "rescan"
CONF_CHECK_AGAIN = "check_again"
CONF_REPORT = "report"
# Problems that may be special to this kind of TV, so that a report helps. Not those of an address where nothing answers.
REPORTED = ("not_a_tv", "tv_not_compatible", "pair_failed")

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
        self._problem = ""  # for the report: the last error, what the pairing said, and how many PINs were refused
        self._failure = ""
        self._wrong_pins = 0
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

    def _pick(self, user_input: dict, manual_key: str, choice_key: str) -> str:
        """The address to use: what was changed last, a new typed address or the selection in the list.

        `user_input` is changed to say the same, so that the form shown again after an error does not select one device
        and use another.
        """
        typed = (user_input.get(manual_key) or "").strip()
        choice = user_input.get(choice_key) or MANUAL
        if choice != MANUAL and typed in ("", self._last.get(manual_key, "")):
            user_input[manual_key] = ""  # a device was picked instead of the address typed before
            return str(choice)
        user_input[manual_key] = typed
        if typed:
            user_input[choice_key] = MANUAL
        return typed

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            user_input = dict(user_input)
            tv = self._pick(user_input, CONF_TV_HOST, CONF_TV_CHOICE)
            hue = self._pick(user_input, CONF_HUE_HOST, CONF_HUE_CHOICE)
            self._last = user_input
            if user_input.get(CONF_REPORT):
                return await self.async_step_setup_report()
            if user_input.get(CONF_RESCAN):
                self._found = None
            else:
                if not tv:
                    errors["base"] = "no_tv"
                elif not hue:
                    errors["base"] = "no_bridge"
                else:
                    self._data.update({CONF_TV_HOST: tv, CONF_HUE_HOST: hue, CONF_ADB: user_input.get(CONF_ADB, True)})
                    self._data.pop(CONF_TV_API, None)  # from another TV tried before
                    self._failure, self._wrong_pins, self._pairing = "", 0, None
                    info, bridge = await asyncio.gather(
                        self._probe_tv(tv), self.hass.async_add_executor_job(discovery.probe_bridge, hue)
                    )
                    if info.get("tv_api"):
                        self._data[CONF_TV_API] = info["tv_api"]
                    if problem := info.get("problem"):
                        errors["base"] = problem
                    elif not info["compatible"]:
                        _LOGGER.warning("The TV cannot be used: %s", info["reason"])
                        errors["base"] = "tv_not_compatible"
                    elif not bridge or not bridge["compatible"]:  # told now, not after the PIN
                        errors["base"] = "bridge_too_old" if bridge else "bridge_not_found"
                    elif not info.get("needs_pin", True):
                        return await self._tv_done()
                    elif problem := await self._request_pin():
                        errors["base"] = problem
                    else:
                        return await self.async_step_tv_pin()
                    self._problem = errors["base"]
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

        def typed(key: str) -> vol.Optional:
            # Not a default: an emptied field is left out of the input, and a default would bring the old address back.
            return vol.Optional(key, description={"suggested_value": self._last.get(key, "")})

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TV_CHOICE, default=default(ok_tvs, CONF_TV_CHOICE)): selector(ok_tvs, discovery.tv_label),
                    typed(CONF_TV_HOST): str,
                    vol.Required(CONF_HUE_CHOICE, default=default(ok_bridges, CONF_HUE_CHOICE)): selector(ok_bridges, discovery.bridge_label),
                    typed(CONF_HUE_HOST): str,
                    vol.Required(CONF_ADB, default=self._last.get(CONF_ADB, True)): bool,
                    vol.Optional(CONF_RESCAN, default=False): bool,
                    **({vol.Optional(CONF_REPORT, default=False): bool} if errors.get("base") in REPORTED else {}),
                }
            ),
            description_placeholders={"tv_table": discovery.tv_table(tvs), "bridge_table": discovery.bridge_table(bridges)},
            errors=errors,
        )

    def _tv(self) -> Tv:
        return Tv.from_data(self._data)

    async def _probe_tv(self, host: str) -> dict:
        """How to ask the TV for its colors, or {"problem": why nothing useful answers}."""
        if info := await self.hass.async_add_executor_job(discovery.probe_tv, host):
            return info
        check = await self.hass.async_add_executor_job(setup_check.check_tv, host)
        if not check["system"]:
            return {"problem": check["problem"]}
        # It answers now, so it was waking up. If it is still too slow, pairing is tried in the way of a Google TV.
        return await self.hass.async_add_executor_job(discovery.probe_tv, host) or {"compatible": True}

    async def _tv_failed(self, exc: Exception) -> str:
        """The error to show after the pairing failed: is it the TV, its address, or the pairing itself?"""
        self._failure = str(exc) if isinstance(exc, api.ApiError) else type(exc).__name__
        _LOGGER.warning("TV pairing failed: %s", exc)
        if isinstance(exc, api.ApiError):
            return "pair_failed"
        return (await self.hass.async_add_executor_job(setup_check.check_tv, self._data[CONF_TV_HOST]))["problem"]

    async def _request_pin(self) -> str | None:
        """Let the TV show a PIN. Returns the error to show if it does not."""
        try:
            self._pairing = await self.hass.async_add_executor_job(api.tv_pair_request, self._tv())
        except api.PairingBusy:
            return "pair_busy"
        except (api.ApiError, requests.RequestException) as exc:
            return await self._tv_failed(exc)
        return None

    async def _enter_pin(self, pin: str) -> tuple[tuple[str, str] | None, str | None]:
        """The user and password the TV gives for this PIN, or the error to show."""
        try:
            return await self.hass.async_add_executor_job(api.tv_pair_grant, self._tv(), self._pairing, pin.strip()), None
        except api.ApiError as exc:
            _LOGGER.warning("TV pairing failed: %s", exc)
            self._failure = str(exc)
            self._wrong_pins += 1
            # A new PIN, unless the TV keeps showing the one it has: then that one can be entered again.
            problem = await self._request_pin()
            if problem in (None, "pair_busy"):
                return None, "bad_pin"
            self._pairing = None
            return None, problem
        except requests.RequestException as exc:
            return None, await self._tv_failed(exc)

    async def _tv_done(self) -> ConfigFlowResult:
        """The TV accepts us: go on with the bridge."""
        if await self._reuse_bridge():
            return await self.async_step_area()
        return await self.async_step_hue_link()

    async def async_step_tv_pin(self, user_input=None) -> ConfigFlowResult:
        problem = None
        if user_input is not None:
            if user_input.get(CONF_REPORT):
                return await self.async_step_setup_report()
            if self._pairing and user_input.get("pin"):
                access, problem = await self._enter_pin(user_input["pin"])
                if access:
                    self._data[CONF_TV_USER], self._data[CONF_TV_PASS] = access
                    return await self._tv_done()
        if self._pairing is None and not problem:
            problem = await self._request_pin()
        offer = problem in REPORTED or self._wrong_pins >= 2
        self._problem = problem or self._problem
        fields: dict = {}
        if self._pairing:  # otherwise the TV shows no PIN: submitting asks it for one again
            fields[(vol.Optional if offer else vol.Required)("pin")] = str
        if offer:
            fields[vol.Optional(CONF_REPORT, default=False)] = bool
        return self.async_show_form(
            step_id="tv_pin", data_schema=vol.Schema(fields), errors={"base": problem} if problem else {}
        )

    async def async_step_setup_report(self, user_input=None) -> ConfigFlowResult:
        """What this TV answers, to copy or to open as an issue: the panel with its report is not there yet."""
        if user_input is not None:
            return await self.async_step_user()
        host = self._data[CONF_TV_HOST]
        announced = next((d["model"] for d in (self._found or {}).get("tvs", []) if d["host"] == host), None)
        text = setup_check.build(
            check=await self.hass.async_add_executor_job(setup_check.check_tv, host),
            problem=self._problem,
            step="PIN" if self._wrong_pins or self._pairing else "choosing the TV",
            failure=self._failure,
            wrong_pins=self._wrong_pins,
            model=announced,
            versions=(str((await async_get_integration(self.hass, DOMAIN)).version), HA_VERSION),
        )
        field = vol.Optional("report_text", description={"suggested_value": text})
        return self.async_show_form(
            step_id="setup_report",
            data_schema=vol.Schema({field: TextSelector(TextSelectorConfig(multiline=True))}),
            description_placeholders={"link": setup_check.issue_url(text)},
        )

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
            if self._tv().experimental:
                return await self.async_step_experimental()
            return self._create()
        try:
            self._areas = await self.hass.async_add_executor_job(
                api.hue_entertainment_areas, self._data[CONF_HUE_HOST], self._data[CONF_HUE_USER], self._data.get(CONF_HUE_CERT)
            )
        except (api.ApiError, requests.RequestException) as exc:  # keep the pairings made so far
            _LOGGER.warning("Could not read the entertainment areas: %s", exc)
            return self.async_show_form(step_id="area", data_schema=vol.Schema({}), errors={"base": "hue_unreachable"})
        if not self._areas:  # one can be created meanwhile; submitting looks again
            return self.async_show_form(step_id="area", data_schema=vol.Schema({}), errors={"base": "no_areas"})
        return self.async_show_form(
            step_id="area",
            data_schema=vol.Schema({vol.Required(CONF_ENT_ID): vol.In(self._area_choices())}),
            errors=errors,
        )

    def _create(self) -> ConfigFlowResult:
        return self.async_create_entry(title=f"{TITLE}{self._areas[self._data[CONF_ENT_ID]]}", data=self._data)

    async def async_step_experimental(self, user_input=None) -> ConfigFlowResult:
        """Last screen for a TV nobody could test this with: does it give its colors, and how to report back."""
        if user_input is not None and not user_input.get(CONF_CHECK_AGAIN):
            return self._create()
        check = await self.hass.async_add_executor_job(check_colors, self._tv())
        if has_colors(check):
            errors = {}
        elif all(c["status"] == "black" for c in check.values()):
            errors = {"base": "only_black"}
        else:
            errors = {"base": "no_colors"}
        return self.async_show_form(
            step_id="experimental",
            data_schema=vol.Schema({vol.Optional(CONF_CHECK_AGAIN, default=False): bool}),
            description_placeholders={"details": check_details(check)},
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
        problem = None
        if user_input is not None and self._pairing:
            access, problem = await self._enter_pin(user_input["pin"])
            if access:
                return self.async_update_reload_and_abort(
                    self._reauth_entry, data_updates={CONF_TV_USER: access[0], CONF_TV_PASS: access[1]}
                )
        if self._pairing is None and not problem:
            problem = await self._request_pin()
        return self.async_show_form(
            step_id="reauth_tv",
            data_schema=vol.Schema({vol.Required("pin"): str} if self._pairing else {}),
            errors={"base": problem} if problem else {},
        )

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
            tv_info = await self._probe_tv(tv)
            bridge_info = await self.hass.async_add_executor_job(discovery.probe_bridge, hue)
            updates: dict[str, Any] = {CONF_TV_HOST: tv, CONF_HUE_HOST: hue, CONF_ADB: user_input[CONF_ADB]}
            if CONF_TV_API in entry.data or tv_info.get("tv_api"):  # another TV may need another way
                updates[CONF_TV_API] = tv_info.get("tv_api") or {}
            if problem := tv_info.get("problem"):
                errors["base"] = problem
            elif not tv_info["compatible"]:
                errors["base"] = "tv_not_compatible"
            elif not bridge_info or not bridge_info["compatible"]:
                errors["base"] = "bridge_too_old" if bridge_info else "bridge_not_found"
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
            kept = {k: v for k, v in entry.options.items() if k in OPT_PAUSE}  # these are only in the panel
            return self.async_create_entry(data={**kept, **{k: v for k, v in user_input.items() if v != NO_PRESET}})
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
