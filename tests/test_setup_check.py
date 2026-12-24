"""What the setup says and offers when it does not get on with a TV or a bridge."""

from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import unquote

import pytest
import requests
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ambilight_hue_stream import api, setup_check
from custom_components.ambilight_hue_stream.tv import Tv

from .conftest import DATA, PKG, make_entry
from .test_config_flow import devices, enter_pin, to_pin  # noqa: F401
from .test_tv import HOST, answers, system  # noqa: F401

PRIVATE = ("Anna", "SN123", HOST, "1234", "192.0.2")


@pytest.fixture
def ports(monkeypatch):
    def build(**state):
        def connect(address, timeout):
            what = state.get(f"p{address[1]}", TimeoutError())
            if isinstance(what, Exception):
                raise what
            return Mock()

        monkeypatch.setattr(setup_check.socket, "create_connection", connect)

    return build


@pytest.mark.parametrize(("state", "problem"), [
    ({}, "tv_silent"),
    ({"p1926": OSError("no route to host")}, "tv_silent"),
    ({"p1926": ConnectionRefusedError()}, "not_a_tv"),
])
def test_an_address_without_a_tv(ports, state, problem):
    ports(**state)
    check = setup_check.check_tv(HOST)
    assert check["problem"] == problem and check["system"] is None


def test_something_else_on_the_port_of_a_tv(ports, answers):  # noqa: F811
    ports(p1926="open")
    answers({"1926/6/system": {"hello": 1}, "1926/5/system": requests.exceptions.SSLError(f"to {HOST}")})
    check = setup_check.check_tv(HOST)
    assert check["problem"] == "not_a_tv"
    assert check["answers"][1:3] == [
        "1926, version 6, system: HTTP 200, not the answer of a Philips TV", "1926, version 5, system: SSLError",
    ]


def test_a_tv_that_answers(ports, answers):  # noqa: F811
    ports(p1926="open", p1925=ConnectionRefusedError())
    answers({"1926/6/system": system(nested="Linux"), "1926/6/ambilight/measured": 401})
    check = setup_check.check_tv(HOST)
    assert check["problem"] == "pair_failed"
    assert check["answers"][2] == "1926, version 6, colors: HTTP 401, needs a pairing"


def test_a_report_does_not_guess_about_a_device_that_said_nothing(ports):
    ports(p1926=ConnectionRefusedError(), p1925=ConnectionRefusedError())
    text = setup_check.build(
        check=setup_check.check_tv(HOST), problem="not_a_tv", step="choosing the TV", failure="", wrong_pins=0, model="55OLED820/12", versions=("1", "2")
    )
    assert "System: unknown" in text and "Android" not in text and "Lists Ambilight" not in text
    assert "Model: 55OLED820/12" in text and "Port 1926 (https): closed" in text


@pytest.mark.parametrize("answer", [{"error_id": "CONCURRENT", "auth_key": "k3y", "text": "pin 1234"}, ["odd"], {"error_id": "SUCCESS"}])
def test_a_refused_pairing_is_told_without_secrets(answer):
    with patch(f"{PKG}.api.requests.post", return_value=Mock(status_code=200, json=Mock(return_value=answer))):
        with pytest.raises(api.ApiError) as error:
            api.tv_pair_request(Tv(HOST))
    assert "k3y" not in str(error.value) and "1234" not in str(error.value)


def offered(result):
    return "report" in [str(k) for k in result["data_schema"].schema]


@pytest.mark.parametrize(("problem", "report"), [("tv_silent", False), ("not_a_tv", True)])
async def test_wrong_address_is_told_without_waiting_for_a_pairing(hass, devices, problem, report):  # noqa: F811
    check = {"problem": problem, "system": None, "answers": []}
    with patch(f"{PKG}.discovery.probe_tv", return_value=None), patch(f"{PKG}.setup_check.check_tv", return_value=check):
        result = await to_pin(hass)
    assert result["errors"] == {"base": problem} and offered(result) is report
    assert not devices.request.called


async def test_the_form_shows_the_device_it_uses(hass, devices):  # noqa: F811
    listed = {"host": HOST, "name": "TV", "model": "", "platform": "", "api": "6.1", "reason": "", "compatible": True}
    silent = {"problem": "tv_silent", "system": None, "answers": []}
    flow, wrong = hass.config_entries.flow, "192.0.2.99"
    bridge = {"hue_choice": "manual", "hue_host": DATA["hue_host"]}

    def shown(result):
        fields = {str(k): k for k in result["data_schema"].schema}
        return fields["tv_choice"].default(), fields["tv_host"].description["suggested_value"]

    with (
        patch(f"{PKG}.discovery.async_discover", AsyncMock(return_value={"tvs": [listed], "bridges": []})),
        patch(f"{PKG}.discovery.probe_tv", side_effect=lambda host: {"compatible": True} if host == HOST else None) as probe,
        patch(f"{PKG}.setup_check.check_tv", return_value=silent),
    ):
        result = await flow.async_init("ambilight_hue_stream", context={"source": "user"})
        assert shown(result) == (HOST, "")
        # typed while the TV in the list is still selected, as it is by default: the address counts, and the form says so
        result = await flow.async_configure(result["flow_id"], {"tv_choice": HOST, "tv_host": wrong, **bridge})
        assert result["errors"] == {"base": "tv_silent"} and shown(result) == ("manual", wrong)
        # another typed address
        result = await flow.async_configure(result["flow_id"], {"tv_choice": "manual", "tv_host": "192.0.2.98", **bridge})
        assert probe.call_args.args == ("192.0.2.98",) and shown(result) == ("manual", "192.0.2.98")
        # both addresses emptied, which the frontend sends by leaving the fields out: they do not come back
        result = await flow.async_configure(result["flow_id"], {"tv_choice": "manual", "hue_choice": "manual"})
        assert result["errors"] == {"base": "no_tv"} and shown(result) == ("manual", "")
        result = await flow.async_configure(result["flow_id"], {"tv_choice": HOST, "hue_choice": "manual"})
        assert result["errors"] == {"base": "no_bridge"} and shown(result) == (HOST, "")
        result = await flow.async_configure(result["flow_id"], {"tv_choice": "manual", "tv_host": "192.0.2.98", **bridge})
        # the TV picked in the list, with the old address still in the field
        result = await flow.async_configure(result["flow_id"], {"tv_choice": HOST, "tv_host": "192.0.2.98", **bridge})
        assert probe.call_args.args == (HOST,) and result["step_id"] == "tv_pin"


async def test_a_tv_that_was_waking_up(hass, devices):  # noqa: F811
    check = {"problem": "pair_failed", "system": {"name": ""}, "answers": []}
    with patch(f"{PKG}.discovery.probe_tv", side_effect=[None, {"compatible": True}]), patch(f"{PKG}.setup_check.check_tv", return_value=check):
        assert (await to_pin(hass))["step_id"] == "tv_pin"


@pytest.mark.parametrize(("bridge", "error"), [(None, "bridge_not_found"), ({"compatible": False}, "bridge_too_old")])
async def test_a_wrong_bridge_is_told_before_the_pin(hass, devices, bridge, error):  # noqa: F811
    with patch(f"{PKG}.discovery.probe_bridge", return_value=bridge):
        result = await to_pin(hass)
    assert result["errors"] == {"base": error} and not offered(result) and not devices.request.called


async def test_report_when_the_pairing_does_not_start(hass, devices, ports, answers):  # noqa: F811
    ports(p1926="open")
    answers({"1926/6/system": system(nested="Linux", model="55PUS8209/12"), "1926/6/ambilight/measured": 401})
    devices.request.side_effect = api.ApiError("pair request failed: HTTP 200, BUSY")
    configure = hass.config_entries.flow.async_configure
    result = await to_pin(hass)
    assert result["errors"] == {"base": "pair_failed"} and offered(result)
    again = {"tv_choice": "manual", "tv_host": HOST, "hue_choice": "manual", "hue_host": DATA["hue_host"]}
    with patch(f"{PKG}.config_flow.async_get_integration", AsyncMock(return_value=Mock(version="0.12.0"))):
        result = await configure(result["flow_id"], {**again, "report": True})
    assert result["step_id"] == "setup_report"
    (field,) = result["data_schema"].schema
    text = field.description["suggested_value"]
    for part in ("Problem: pair_failed", "HTTP 200, BUSY", "55PUS8209/12", "Linux", "HTTP 401, needs a pairing", "0.12.0"):
        assert part in text
    link = result["description_placeholders"]["link"]
    assert text in unquote(link) and not set(" ()\n") & set(link)
    assert not [p for p in PRIVATE if p in unquote(link)]
    result = await configure(result["flow_id"], {})  # back to the setup, which can still succeed
    assert result["step_id"] == "user" and not result["errors"]
    devices.request.side_effect = None
    result = await enter_pin(hass, await configure(result["flow_id"], again))
    result = await configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and "report" not in result["data"]


async def test_report_is_offered_after_two_refused_pins(hass, devices, ports, answers):  # noqa: F811
    ports(p1926="open")
    answers({"1926/6/system": system("MSAF_2019_P")})
    devices.grant.side_effect = api.ApiError("pair grant failed: HTTP 200, INVALID_PIN")
    result = await enter_pin(hass, await to_pin(hass))
    assert result["errors"] == {"base": "bad_pin"} and not offered(result)
    result = await enter_pin(hass, result)
    assert offered(result)
    with patch(f"{PKG}.config_flow.async_get_integration", AsyncMock(return_value=Mock(version="0.12.0"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"report": True})
    (field,) = result["data_schema"].schema
    text = field.description["suggested_value"]
    assert "Stopped at: PIN" in text and "PINs refused: 2" in text and "INVALID_PIN" in text and "1234" not in text


async def test_a_tv_that_keeps_showing_the_same_pin(hass, devices):  # noqa: F811
    """Seen on a Google TV: after a wrong PIN it refuses another pairing, because the first one is still open."""
    first, busy = {"id": "first"}, api.PairingBusy("pair request failed: HTTP 200, CONCURRENT_PAIRING")
    devices.request.side_effect = [first, busy]
    devices.grant.side_effect = [api.ApiError("pair grant failed: HTTP 200, INVALID_PIN"), ("tvuser", "tvpass")]
    result = await enter_pin(hass, await to_pin(hass))
    assert result["errors"] == {"base": "bad_pin"} and [str(k) for k in result["data_schema"].schema] == ["pin"]
    result = await enter_pin(hass, result)
    assert result["step_id"] == "area" and devices.grant.call_args.args[1] == first


async def test_a_pin_of_an_earlier_setup_is_still_on_the_tv(hass, devices):  # noqa: F811
    devices.request.side_effect = api.PairingBusy("busy")
    result = await to_pin(hass)
    assert result["step_id"] == "user" and result["errors"] == {"base": "pair_busy"} and not offered(result)


async def test_no_pin_on_the_tv_no_field_for_it(hass, devices):  # noqa: F811
    devices.request.side_effect = [{"id": "i"}, api.ApiError("odd")]
    devices.grant.side_effect = api.ApiError("wrong")
    result = await enter_pin(hass, await to_pin(hass))
    assert result["errors"] == {"base": "pair_failed"} and [str(k) for k in result["data_schema"].schema] == ["report"]


def test_busy_is_recognised():
    answer = Mock(status_code=200, json=Mock(return_value={"error_id": "CONCURRENT_PAIRING"}))
    with patch(f"{PKG}.api.requests.post", return_value=answer), pytest.raises(api.PairingBusy):
        api.tv_pair_request(Tv(HOST))


async def test_the_tv_goes_silent_during_the_pin(hass, devices, ports):  # noqa: F811
    ports()
    result = await to_pin(hass)
    devices.grant.side_effect = devices.request.side_effect = requests.ConnectTimeout()
    result = await enter_pin(hass, result)
    assert result["errors"] == {"base": "tv_silent"} and devices.request.call_count == 1  # its PIN may still be valid
    devices.grant.side_effect = None
    assert (await enter_pin(hass, result))["step_id"] == "area"


async def test_an_area_can_be_created_meanwhile(hass, devices):  # noqa: F811
    devices.areas.side_effect = [{}, {"area-1": "Living room"}]
    result = await enter_pin(hass, await to_pin(hass))
    assert result["step_id"] == "area" and result["errors"] == {"base": "no_areas"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_pairing_again_asks_for_a_new_pin(hass, devices, ports):  # noqa: F811
    ports()
    entry = make_entry(hass)
    configure = hass.config_entries.flow.async_configure
    devices.request.side_effect = requests.ConnectTimeout()
    result = await hass.config_entries.flow.async_init(
        "ambilight_hue_stream", context={"source": "reauth", "entry_id": entry.entry_id, "reauth_reason": "tv"}, data=dict(entry.data)
    )
    assert result["errors"] == {"base": "tv_silent"}
    devices.request.side_effect = None
    result = await configure(result["flow_id"], {})
    result = await configure(result["flow_id"], {"pin": "1234"})
    assert result["reason"] == "reauth_successful" and entry.data["tv_user"] == "tvuser"
