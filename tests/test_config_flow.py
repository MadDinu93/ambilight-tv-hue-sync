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
def devices(hass):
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
    make_entry(hass)
    result = await enter_pin(hass, await to_pin(hass))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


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
