"""TVs that are not a Google TV: how they are found, which colors are used, and what the report says."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
import requests
from homeassistant.data_entry_flow import FlowResultType
from urllib3.exceptions import MaxRetryError, NewConnectionError

from custom_components.ambilight_hue_stream import discovery, report, tv as tv_module
from custom_components.ambilight_hue_stream.tv import Tv, check_colors, check_details, has_colors

from .conftest import DATA, PKG, make_entry
from .test_config_flow import devices, enter_pin, to_pin  # noqa: F401

HOST = DATA["tv_host"]
BLACK = {"left": {"0": {"r": 0, "g": 0, "b": 0}}, "top": {"0": {"r": 0, "g": 0, "b": 0}}}
COLOR = {"left": {"0": {"r": 9, "g": 80, "b": 3}}, "top": {"0": {"r": 1, "g": 2, "b": 3}}}
SECRETS = ("Anna", "SN123", HOST, "tvuser", "tvpass", "192.0.2", "hueuser", "area-1")


def system(os_type="", nested="", major=6, **more):
    features = {"jsonfeatures": {"ambilight": ["Ambilight"]}, "systemfeatures": {"os_type": nested} if nested else {}}
    out = {"name": "Anna's TV", "serialnumber": "SN123", "api_version": {"Major": major, "Minor": 1}, "featuring": features, **more}
    return {**out, "os_type": os_type} if os_type else out


@pytest.fixture
def answers(monkeypatch):
    """Network of one TV: "port/path" -> JSON, or a status. Ports that are not mentioned are closed."""

    def build(table):
        asked = []

        def get(self, method, url, **_):
            address = url.split("://")[1].split(":")[1]
            asked.append(address)
            if not any(k.split("/")[0] == address.split("/")[0] for k in table):
                raise requests.ConnectionError(MaxRetryError(None, url, NewConnectionError(None, "refused")))
            found = table.get(address, 404)
            if isinstance(found, Exception):
                raise found
            if isinstance(found, str) and found.startswith("<html"):
                return Mock(status_code=200, text=found, json=Mock(side_effect=requests.JSONDecodeError("", "", 0)))
            if isinstance(found, int):
                return Mock(status_code=found, json=Mock(side_effect=requests.JSONDecodeError("", "", 0)))
            return Mock(status_code=200, json=Mock(return_value=found))

        monkeypatch.setattr(requests.Session, "request", get)
        return asked

    return build


# ---------------------------------------------------------------- detection
def test_google_tv_needs_nothing_new(answers):
    asked = answers({"1926/6/system": system("MSAF_2019_P"), "1926/6/ambilight/measured": 401, "1925/6/system": system("MSAF_2019_P")})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and found["needs_pin"] and not found["experimental"] and found["tv_api"] == {}
    assert not any(a.startswith("1925") for a in asked)


def test_android_tv_that_does_not_tell_its_system(answers):
    """55PUS7181 (2016)."""
    info = system()
    info["featuring"]["jsonfeatures"]["activities"] = ["intent"]
    answers({"1926/6/system": info, "1926/6/ambilight/measured": 401})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and not found["experimental"] and found["tv_api"] == {}


def test_a_google_tv_that_is_too_busy_for_the_second_question_is_still_accepted(answers):
    answers({"1926/6/system": system("MSAF_2019_P"), "1926/6/ambilight/measured": requests.ReadTimeout()})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and found["needs_pin"]


def test_titan_os(answers):
    answers({"1926/6/system": system(nested="Linux"), "1926/6/ambilight/measured": 401})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and found["needs_pin"] and found["experimental"]
    assert found["tv_api"] == {"scheme": "https", "port": 1926, "version": 6, "platform": "Linux", "experimental": True}


@pytest.mark.parametrize("version", [1, 5, 6])
def test_older_tv_without_a_pin(answers, version):
    info = {"menulanguage": "English", "name": "Anna's TV"} if version == 1 else system(major=version)
    answers({f"1925/{version}/system": info, f"1925/{version}/ambilight/measured": {"layer1": BLACK}})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and not found["needs_pin"] and found["experimental"]
    tv = Tv.from_data({"tv_host": HOST, "tv_api": found["tv_api"]})
    assert tv.url("ambilight/measured") == f"http://{HOST}:1925/{version}/ambilight/measured"
    assert tv.session().auth is None


def test_the_first_android_tvs(answers):
    """55PUS7600: version 5, but already with a PIN on the secure port."""
    answers({"1926/5/system": system(major=5), "1926/5/ambilight/measured": 401})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and found["needs_pin"] and found["tv_api"]["version"] == 5


@pytest.mark.parametrize("port", [1926, 1925])
def test_unauthorized_on_a_page_that_claims_to_be_fine(answers, port):
    page = "<html><head><title>Unauthorized</title></head></html>"
    answers({f"{port}/6/system": system(nested="Linux"), f"{port}/6/ambilight/measured": page})
    found = discovery.probe_tv(HOST)
    assert found["compatible"] and found["needs_pin"]
    tv = Tv.from_data({"tv_host": HOST, "tv_api": found["tv_api"]})
    with pytest.raises(tv_module.TvRefusedOnce):
        tv.read(tv.session())


def test_titan_os_that_does_not_ask_for_the_pin_it_announces(answers):
    """70PUS8108."""
    answers({"1926/6/system": system(nested="Linux"), "1926/6/ambilight/measured": {"layer1": COLOR}})
    assert not discovery.probe_tv(HOST)["needs_pin"]


def test_a_tv_that_keeps_its_colors_to_itself(answers):
    answers({"1925/6/system": system()})
    found = discovery.probe_tv(HOST)
    assert not found["compatible"] and "colors" in found["reason"]


@pytest.mark.parametrize("answer", [{"hello": 1}, [], None, "x"])
def test_something_else_answers(answers, answer):
    answers({"1925/6/system": answer, "1926/6/system": answer})
    assert discovery.probe_tv(HOST) is None


def test_nobody_answers_is_noticed_at_once(answers):
    asked = answers({})
    assert discovery.probe_tv(HOST) is None and len(asked) == 2  # one request per port


# ---------------------------------------------------------------- measured or processed
class Lists:
    """Both color lists of a TV and a clock."""

    def __init__(self, monkeypatch, **layers):
        self.layers, self.now, self.asked = layers, 100.0, []
        monkeypatch.setattr(tv_module.time, "monotonic", lambda: self.now)
        self.tv = Tv(HOST)

    def get(self, url, **_):
        name = url.split("/")[-1]
        self.asked.append(name)
        layer = self.layers[name]
        if isinstance(layer, Exception):
            raise layer
        if isinstance(layer, int):
            return Mock(status_code=layer, json=Mock(return_value={}))
        return Mock(status_code=200, json=Mock(return_value={"layer1": layer}))

    def read(self, seconds=0):
        """Read once a second for some time, at least once."""
        for _ in range(max(1, seconds)):
            layer = self.tv.read(self)
            self.now += 1
        return layer


def test_a_tv_with_measured_colors_is_never_asked_for_the_others(monkeypatch):
    tv = Lists(monkeypatch, measured=COLOR, processed=COLOR)
    tv.read()
    tv.layers["measured"] = BLACK  # a long black scene, while the LEDs still glow
    tv.read(600)
    assert set(tv.asked) == {"measured"} and tv.tv.source == "measured" and not tv.tv.no_colors


def test_processed_is_used_when_only_it_has_colors(monkeypatch):
    tv = Lists(monkeypatch, measured=BLACK, processed=COLOR)
    tv.read(4)
    assert tv.tv.source == "measured"
    assert tv.read(4) == COLOR and tv.tv.source == "processed"
    tv.layers["processed"] = BLACK
    tv.read(600)
    assert tv.tv.source == "processed" and not tv.tv.no_colors  # just a black picture
    tv.layers["measured"] = tv.layers["processed"] = COLOR
    tv.read(20)
    assert tv.tv.source == "measured"  # it does work after all


def test_a_picture_that_comes_back_between_two_requests_changes_nothing(monkeypatch):
    tv = Lists(monkeypatch, measured=BLACK, processed=COLOR)
    tv.read(5)
    tv._get, tv.get = tv.get, lambda url, **k: tv._get(url, **k)
    real = tv.tv._try

    def _try(http, source, timeout):
        found = real(http, source, timeout)
        tv.layers["measured"] = COLOR
        return found

    tv.tv._try = _try
    tv.read(3)
    assert tv.tv.source == "measured"


def test_no_colors_at_all_is_told_and_taken_back(monkeypatch):
    tv = Lists(monkeypatch, measured=BLACK, processed=BLACK)
    tv.read(100)
    assert not tv.tv.no_colors
    tv.now += 3600  # the TV was off
    tv.read(60)
    assert not tv.tv.no_colors
    tv.read(70)
    assert tv.tv.no_colors
    tv.layers["measured"] = COLOR
    tv.read()
    assert not tv.tv.no_colors


def test_a_list_that_upsets_the_tv_is_left_alone(monkeypatch):
    tv = Lists(monkeypatch, measured=BLACK, processed=requests.ReadTimeout())
    tv.read(250)
    assert tv.asked.count("processed") == 1


def test_a_list_that_does_not_exist(monkeypatch):
    tv = Lists(monkeypatch, measured=404, processed=COLOR)
    with pytest.raises(ValueError):
        tv.read()
    tv.now += 6
    assert tv.read() == COLOR and tv.tv.source == "processed"


def test_pairing_that_is_no_longer_valid(monkeypatch):
    tv = Lists(monkeypatch, measured=401)
    for _ in range(3):  # not at the first refusal
        with pytest.raises(tv_module.TvRefusedOnce):
            tv.read()
        tv.now += 4
    with pytest.raises(tv_module.TvAuthError):
        tv.read()


def test_pace():
    fixed, careful = Tv(HOST).pace(), Tv(HOST, experimental=True).pace()
    for pace in (fixed, careful):
        for took in (15, 500):
            pace.answered(took)
        pace.failed()
    assert fixed.wait == 0.25  # only a TV that is slow already gets a break
    fixed.answered(15)
    assert fixed.wait == 0.03  # as it always was
    assert careful.wait == 0.5
    for _ in range(100):
        careful.answered(15)
    assert 0.1 < careful.wait <= 0.25  # not as fast again as when it failed
    for took, wait in ((15, 0.085), (80, 0.03)):  # ten times a second at most, also on a TV that needs 80 ms to answer
        careful = Tv(HOST, experimental=True).pace()
        for _ in range(100):
            careful.answered(took)
        assert careful.wait == pytest.approx(wait)


def feed(pace, took, count):
    for _ in range(count):
        pace.answered(took)
    return pace.wait


def test_a_quick_google_tv_is_read_more_often_after_a_while():
    pace = Tv(HOST).pace()
    assert feed(pace, 11, 50) == 0.03
    assert 0.012 < feed(pace, 11, 300) < 0.03
    assert feed(pace, 11, 2000) == 0.012
    assert feed(pace, 3, 1) == pytest.approx(0.019)  # not more often than the TV has new colors
    assert feed(pace, 45, 1) == 0.03  # a late answer is followed by the usual pause
    assert feed(pace, 11, 1) == 0.012  # but one alone changes nothing


@pytest.mark.parametrize("took", [40, 80])
def test_a_slower_tv_is_read_as_before(took):
    assert feed(Tv(HOST).pace(), took, 2000) == 0.03


def test_a_tv_that_gets_slow_is_read_as_before_for_a_while():
    pace = Tv(HOST).pace()
    feed(pace, 11, 2000)
    feed(pace, 120, 4)
    assert feed(pace, 11, 5000) == 0.03


def slowdown(pace):
    """Quick answers until it is read as fast as it gets again, after it was slow for a moment."""
    feed(pace, 120, 4)
    assert feed(pace, 11, 1) == 0.03
    count = 0
    while feed(pace, 11, 100) > 0.012:
        count += 100
        assert count < 200000
    return count


def test_reading_faster_is_tried_again_later_and_less_often_each_time():
    pace = Tv(HOST).pace()
    feed(pace, 11, 2000)
    waits = [slowdown(pace) for _ in range(6)]
    assert waits[0] == pytest.approx(7500, rel=0.1)
    assert waits[1] == pytest.approx(15000, rel=0.1)
    assert waits[4] == pytest.approx(waits[5], rel=0.01)  # the longest wait
    feed(pace, 11, 24000)  # a long time without trouble
    assert slowdown(pace) == pytest.approx(waits[0], rel=0.05)


def test_after_an_error_the_tv_has_to_prove_itself_again():
    pace = Tv(HOST).pace()
    feed(pace, 11, 2000)
    pace.failed()
    assert feed(pace, 11, 50) == 0.03
    assert feed(pace, 11, 2000) == 0.012
    for _ in range(4):
        pace.failed()
        feed(pace, 11, 150)
    assert feed(pace, 11, 5000) == 0.03


# ---------------------------------------------------------------- check and report
@pytest.mark.parametrize(
    ("measured", "processed", "usable", "words"),
    [
        (COLOR, BLACK, True, ("Measured: colors, 2 pixels (left 1, top 1, right 0, bottom 0), highest value 80, average 42, not changing", "Processed: only zeros")),
        (BLACK, 404, False, ("Measured: only zeros", "Processed: missing (HTTP 404)")),
        (401, requests.ReadTimeout(), False, ("Measured: refused (HTTP 401)", "Processed: no answer")),
    ],
)
def test_report_says_what_was_found_and_nothing_personal(answers, monkeypatch, measured, processed, usable, words):
    layer = lambda x: {"layer1": x} if isinstance(x, dict) else x
    answers({"1926/6/ambilight/measured": layer(measured), "1926/6/ambilight/processed": layer(processed), "1926/6/system": system("Linux <b>")})
    monkeypatch.setattr(tv_module.time, "sleep", lambda _: None)
    tv = Tv.from_data({**DATA, "tv_api": {"platform": "Linux", "experimental": True}})
    check = check_colors(tv, 0.1)
    assert has_colors(check) is usable
    for word in words:
        assert word in "\n".join(f"{k.capitalize()}: {report._source(c)}" for k, c in check.items())
    assert not any(s in check_details(check) for s in SECRETS)


async def test_the_report_is_complete_and_has_nothing_personal(hass, integration, answers, monkeypatch):
    info = system(nested="Linux")
    info["name"] = "Anna's 55PUS8108/12"
    answers({
        "1926/6/ambilight/measured": {"layer1": BLACK}, "1926/6/ambilight/processed": {"layer1": COLOR}, "1926/6/system": info,
        "1926/6/ambilight/currentconfiguration": {"styleName": "FOLLOW_VIDEO", "menuSetting": "STANDARD"},
        "1926/6/ambilight/power": {"power": "On"}, "1926/6/ambilight/mode": requests.ReadTimeout(),
        "1926/6/menuitems/settings/current": {"values": [
            {"value": {"Nodeid": 2130968783, "data": {"activenode_id": 2130968788}}}, {"value": {"Nodeid": 2130968788, "data": {"selected_item": 2}}}
        ]},
    })
    entry = make_entry(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "tv_name": "Anna's TV", "tv_api": {"platform": "Linux", "experimental": True}})
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    mgr.presets["game"]["name"] = "Anna plays"
    mgr.hue_channels = [{"id": 0, "x": 0, "z": 0, "key": "k", "name": "Anna's lamp"}]
    mgr.streamer.error = f"HTTPSConnectionPool(host='{DATA['hue_host']}', port=443): /clip/v2/resource/area-1 bridge refused deadbeefdeadbeefdeadbeef 403"
    monkeypatch.setattr(tv_module.time, "sleep", lambda _: None)
    bridge = {"model": "BSB002", "api": "1.78.0", "name": "Anna's bridge", "bridge_id": "SN123", "host": DATA["hue_host"]}
    with (
        patch(f"{PKG}.nettest._icmp", AsyncMock(return_value=[1.0] * 5)),
        patch(f"{PKG}.nettest._tcp_times", return_value=[1.0] * 5),
        patch(f"{PKG}.discovery.probe_bridge", return_value=bridge),
    ):
        result = await mgr.async_report()
        assert "colors" not in await mgr.async_connection_test(5)
    text = result["report"]
    for word in (
        "Model: 55PUS8108/12", "System: Linux, API 6.1", "paired with PIN", "Support: experimental", "Power: HTTP 404",
        "Ambilight: On, mode no answer, style FOLLOW_VIDEO STANDARD, in the TV's menu: video Cinema", "Measured: only zeros", "Processed: colors",
        "TV ping: 1.0 ms", "TV colors: ", "Hue bridge: 1.0 ms", "State: stopped", "refused", "403", "gain 2.2", "Hue channels 1, other lights 0",
        "BSB002, API 1.78.0", "Automatic start: off, TV source sensor: off",
    ):
        assert word in text, word
    for secret in (*SECRETS, "deadbeef", "plays", "lamp"):
        assert secret not in text, secret
    status = mgr.status()
    assert (status["experimental"], status["no_colors"]) == (True, False)


@pytest.mark.parametrize(
    ("name", "model"),
    [("55OLED806", "55OLED806"), ("65PUS8209/12", "65PUS8209/12"), ("55MLED920/12", "55MLED920/12"), ("Living 48OLED911/12 Anna", "48OLED911/12"), ("Anna 2019", "not told by the TV"), (None, "not told by the TV")],
)
def test_model_is_taken_out_of_a_name(name, model):
    assert report.model_of("", name) == model


# ---------------------------------------------------------------- setup
OLD = {"scheme": "http", "port": 1925, "version": 1, "platform": "", "experimental": True}
SEEN = {"status": "colors", "pixels": 21, "sides": [3, 7, 3, 8], "max": 80, "changing": True, "per_s": 25, "ms": 9}
DARK = {"status": "black", "pixels": 21, "max": 0, "changing": False}


async def test_an_older_tv_is_set_up_without_a_pin_and_with_a_last_screen(hass, devices):  # noqa: F811
    old = {"compatible": True, "needs_pin": False, "experimental": True, "tv_api": OLD}
    checks = [{"measured": DARK, "processed": DARK}, {"measured": SEEN, "processed": DARK}]
    flow = hass.config_entries.flow
    with patch(f"{PKG}.discovery.probe_tv", return_value=old), patch(f"{PKG}.config_flow.check_colors", side_effect=checks) as check:
        result = await to_pin(hass)
        assert not devices.request.called
        await hass.async_block_till_done(wait_background_tasks=True)
        result = await flow.async_configure(result["flow_id"])
        result = await flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
        assert result["step_id"] == "experimental" and result["errors"] == {"base": "only_black"}
        assert check.call_args.args[0].url("x") == f"http://{HOST}:1925/1/x"
        result = await flow.async_configure(result["flow_id"], {"check_again": True})
        assert not result["errors"] and "max 80" in result["description_placeholders"]["details"]
        result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"].endswith("Living room")
    assert result["data"]["tv_api"] == OLD and "tv_user" not in result["data"]


async def test_a_tv_that_cannot_be_used_is_refused_with_the_reason(hass, devices):  # noqa: F811
    with patch(f"{PKG}.discovery.probe_tv", return_value={"compatible": False, "reason": "no", "tv_api": OLD}):
        result = await to_pin(hass)
    assert result["step_id"] == "user" and result["errors"] == {"base": "tv_not_compatible"}
    result = await enter_pin(hass, await to_pin(hass))  # the next one is a Google TV again
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entertainment_id": "area-1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and "tv_api" not in result["data"]


async def test_reconfigure_finds_out_again_how_to_ask_the_tv(hass, devices):  # noqa: F811
    entry = make_entry(hass)

    async def change():
        result = await entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv_host": HOST, "hue_host": DATA["hue_host"]})
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()  # the reload

    await change()
    assert "tv_api" not in entry.data
    with patch(f"{PKG}.discovery.probe_tv", return_value={"compatible": True, "tv_api": OLD}):
        await change()
    assert entry.data["tv_api"] == OLD
    await change()
    assert entry.data["tv_api"] == {} and Tv.from_data(entry.data).port == 1926
