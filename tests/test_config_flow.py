"""Setup, reconfigure and migration."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
import requests
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ambilight_hue_stream import api
from custom_components.ambilight_hue_stream.const import DOMAIN

from .conftest import DATA, PKG, make_entry

KEY = {"username": "hueuser", "clientkey": "00" * 16, "appid": "appid"}


@pytest.fixture
async def devices(hass):
    """A TV and a bridge that accept everything; tests change the answers."""
    hass.http = Mock(async_register_static_paths=AsyncMock())
    with (
        patch(f"{PKG}.config_flow.ha_zeroconf.async_get_async_instance", AsyncMock()),
        patch(f"{PKG}.discovery.async_discover", AsyncMock(return_value={"tvs": [], "bridges": []})),
        patch(f"{PKG}.discovery.probe_tv", return_value={"compatible": True}),
        patch(f"{PKG}.discovery.probe_bridge", return_value={"compatible": True}),
        patch(f"{PKG}.api.tv_pair_request", return_value={"id": "i"}) as request,
        patch(f"{PKG}.api.tv_pair_grant", return_value=("tvuser", "tvpass")) as grant,
        patch(f"{PKG}.api.hue_register", return_value=KEY),
        patch(f"{PKG}.api.hue_entertainment_areas", return_value={"area-1": "Living room"}) as areas,
        patch(f"{PKG}.hue_http.fetch_fingerprint", return_value="aa" * 32) as fingerprint,
        patch(f"{PKG}.async_setup", return_value=True),
        patch(f"{PKG}.async_setup_entry", return_value=True),
        patch(f"{PKG}.async_unload_entry", return_value=True),
    ):
        hass.config.components.update({"http", "frontend", "panel_custom", "websocket_api"})
        yield Mock(request=request, grant=grant, areas=areas, fingerprint=fingerprint)
        await hass.async_block_till_done()  # a reload that still runs must not meet the real setup


async def to_pin(hass):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await flow.async_configure(
        result["flow_id"],
        {"tv_choice": "manual", "tv_host": DATA["tv_host"], "hue_choice": "manual", "hue_host": DATA["hue_host"]},
    )


async def enter_pin(hass, result):
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "1234"})
    if result["type"] is FlowResultType.SHOW_PROGRESS:
        await hass.async_block_till_done(wait_background_tasks=True)
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
    return result


async def test_setup_after_a_wrong_pin(hass, devices):
    devices.grant.side_effect = [api.ApiError("wrong"), ("tvuser", "tvpass")]
    result = await to_pin(hass)
    assert result["step_id"] == "tv_pin"
    result = await enter_pin(hass, result)
    assert result["errors"] == {"base": "bad_pin"}
    assert devices.request.call_count == 2  # the TV shows a new PIN
    result = await enter_pin(hass, result)
    assert result["step_id"] == "area"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "area-1"
    assert result["data"] == {**DATA, "adb_source": True}


@pytest.mark.parametrize("error", [requests.ConnectionError("down"), api.ApiError("503")])
async def test_unreadable_areas_keep_the_pairing(hass, devices, error):
    devices.areas.side_effect = [error, {"area-1": "Living room"}]
    result = await enter_pin(hass, await to_pin(hass))
    assert result["step_id"] == "area" and result["errors"] == {"base": "hue_unreachable"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert not result["errors"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_same_area_is_refused(hass, devices):
    devices.areas.return_value = AREAS
    make_entry(hass)
    result = await enter_pin(hass, await to_pin(hass))
    (choice,) = result["data_schema"].schema.values()
    assert choice.container == {"area-1": f"Living room ({DATA['tv_host']})", "area-2": "Bedroom"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["errors"] == {"base": "area_in_use"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-2"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Ambilight TV + Hue Sync: Bedroom"


@pytest.mark.parametrize("accepted", [True, False])
async def test_a_linked_bridge_needs_no_button_for_another_tv(hass, devices, accepted):
    devices.areas.side_effect = [AREAS if accepted else api.ApiError("403"), AREAS]
    entry = make_entry(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "hue_user": "saved"})
    with patch(f"{PKG}.api.hue_register", return_value=KEY) as register:
        result = await enter_pin(hass, await to_pin(hass))
        assert result["step_id"] == "area"
        assert register.called is not accepted
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-2"})
    assert result["data"]["hue_user"] == ("saved" if accepted else "hueuser")


async def test_another_tv_is_suggested_on_the_same_bridge(hass, devices):
    make_entry(hass)
    found = lambda *hosts: [{"host": h, "name": "", "model": "", "platform": "", "api": "", "bridge_id": "", "reason": "", "compatible": True} for h in hosts]  # noqa: E731
    devices_found = {"tvs": found(DATA["tv_host"], "192.0.2.11"), "bridges": found("192.0.2.30", DATA["hue_host"])}
    with patch(f"{PKG}.discovery.async_discover", AsyncMock(return_value=devices_found)):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    chosen = {str(k): k.default() for k in result["data_schema"].schema if str(k).endswith("_choice")}
    assert (chosen["tv_choice"], chosen["hue_choice"]) == ("192.0.2.11", DATA["hue_host"])


async def test_reconfigure_same_bridge_at_a_new_address(hass, devices):
    entry = make_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tv_host": "192.0.2.11", "hue_host": "192.0.2.21"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["tv_host"], entry.data["hue_host"]) == ("192.0.2.11", "192.0.2.21")
    assert entry.unique_id == "area-1"


async def test_reconfigure_asks_about_another_certificate(hass, devices):
    entry = make_entry(hass)
    devices.fingerprint.return_value = "bb" * 32
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tv_host": DATA["tv_host"], "hue_host": "192.0.2.21"}
    )
    assert result["step_id"] == "reconfigure_cert"
    assert result["description_placeholders"]["fingerprint"].startswith("BB:BB")
    assert entry.data["hue_host"] == DATA["hue_host"]  # nothing saved before it is confirmed
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["hue_cert_sha256"] == "bb" * 32


async def test_migration_drops_the_address_from_the_unique_id(hass, devices):
    entries = [
        MockConfigEntry(domain=DOMAIN, data={**DATA, "tv_host": tv}, unique_id=f"{tv}_area-1", version=1, minor_version=1)
        for tv in ("192.0.2.10", "192.0.2.11")
    ]
    for entry in entries:
        entry.add_to_hass(hass)
    for entry in entries:
        if entry.state.value == "not_loaded":
            await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [e.unique_id for e in entries] == ["area-1", "192.0.2.11_area-1"]
    assert {e.minor_version for e in entries} == {2}


async def test_button_picture_is_embedded(hass, devices):
    with patch(f"{PKG}.api.hue_register", return_value=None), patch(f"{PKG}.config_flow.LINK_POLL_S", 0.01):
        result = await hass.config_entries.flow.async_configure((await to_pin(hass))["flow_id"], {"pin": "1234"})
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["description_placeholders"]["image"].startswith("![](data:image/svg+xml;base64,")
        hass.config_entries.flow.async_abort(result["flow_id"])


AREAS = {"area-1": "Living room", "area-2": "Bedroom"}


async def reconfigure(hass, entry, **changes):
    result = await entry.start_reconfigure_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"tv_host": DATA["tv_host"], "hue_host": DATA["hue_host"], "adb_source": False, **changes}
    )


async def test_reconfigure_switches_the_source_sensor(hass, devices):
    entry = make_entry(hass)
    result = await reconfigure(hass, entry, adb_source=True)
    assert result["reason"] == "reconfigure_successful"  # one area: nothing to choose
    assert entry.data["adb_source"] is True


@pytest.mark.parametrize(("title", "after"), [("Ambilight TV + Hue Sync: Living room", "Ambilight TV + Hue Sync: Bedroom"), ("Den", "Den")])
async def test_reconfigure_chooses_another_area(hass, devices, title, after):
    devices.areas.return_value = AREAS
    entry = make_entry(hass, title=title)
    result = await reconfigure(hass, entry)
    assert result["step_id"] == "reconfigure_area"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-2"})
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["entertainment_id"], entry.unique_id, entry.title) == ("area-2", "area-2", after)


async def test_reconfigure_offers_the_areas_when_the_old_one_is_gone(hass, devices):
    devices.areas.return_value = {"area-2": "Bedroom"}
    entry = make_entry(hass)
    result = await reconfigure(hass, entry)
    assert result["step_id"] == "reconfigure_area"
    await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-2"})
    assert entry.data["entertainment_id"] == "area-2"


async def test_an_area_is_used_by_one_entry_only(hass, devices):
    devices.areas.return_value = AREAS
    entry = make_entry(hass)
    make_entry(hass, area="area-2")
    result = await reconfigure(hass, entry)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-2"})
    assert result["errors"] == {"base": "area_in_use"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["reason"] == "reconfigure_successful" and entry.unique_id == "area-1"


async def test_reconfigure_works_while_the_areas_cannot_be_read(hass, devices):
    devices.areas.side_effect = api.ApiError("403")
    entry = make_entry(hass)
    result = await reconfigure(hass, entry, tv_host="192.0.2.11")
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["tv_host"], entry.data["entertainment_id"]) == ("192.0.2.11", "area-1")


@pytest.mark.parametrize("areas", [{"area-1": "Living room", "area-3": "Attic"}, {"area-3": "Attic"}])
async def test_linking_again_asks_for_an_area_only_if_the_old_one_is_gone(hass, devices, areas):
    devices.areas.return_value = areas
    entry = make_entry(hass)
    with patch(f"{PKG}.api.hue_register", return_value={**KEY, "username": "new"}):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reauth", "entry_id": entry.entry_id, "reauth_reason": "hue"}, data=dict(entry.data)
        )
        while result["type"] in (FlowResultType.SHOW_PROGRESS, FlowResultType.SHOW_PROGRESS_DONE):
            await hass.async_block_till_done(wait_background_tasks=True)
            result = await hass.config_entries.flow.async_configure(result["flow_id"])
    if "area-1" not in areas:
        assert result["step_id"] == "reauth_area"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-3"})
    assert result["reason"] == "reauth_successful"
    assert entry.data["hue_user"] == "new" and entry.data["entertainment_id"] in areas
