"""The TV's "Allow USB debugging?" question, with a TV that is only simulated."""

import asyncio
from unittest.mock import Mock, patch

import pytest

from custom_components.ambilight_hue_stream import adb_source, websocket
from custom_components.ambilight_hue_stream.adb_source import ASKING, UNANSWERED, AdbSource

from .conftest import PKG, make_entry, until


class Tv:
    """Counts how often the question was shown. `allowed`: somebody accepts it; `refuse`: the TV says no at once."""

    def __init__(self):
        self.asked = self.closed = self.open = 0
        self.known = self.refuse = False
        self.allowed = asyncio.Event()

    def __call__(self, *_args, **_kwargs):
        tv = self

        class Device:
            async def connect(self, rsa_keys, auth_timeout_s, auth_callback):
                tv.open += 1
                assert tv.open == 1, "two connections at once"
                try:
                    if tv.known:
                        return
                    tv.asked += 1
                    auth_callback(self)
                    if tv.refuse:
                        raise ConnectionResetError
                    await asyncio.wait_for(tv.allowed.wait(), auth_timeout_s)
                    tv.known = True
                finally:
                    tv.open -= 1

            async def streaming_shell(self, *_args, **_kwargs):
                yield "hdmi1\n"
                await asyncio.Event().wait()

            async def close(self):
                tv.closed += 1

        return Device()


@pytest.fixture
async def tv():
    fake = Tv()
    with patch.object(adb_source, "AdbDeviceTcpAsync", fake), patch.object(adb_source, "_load_signer", return_value=Mock(GetPublicKey=lambda: "QUJD me@home")):
        yield fake


@pytest.fixture
async def source(hass, tv):
    questions = []
    adb = AdbSource(hass, "192.0.2.1", "key", Mock(), None, lambda: questions.append(adb.question))
    adb.questions = questions
    yield adb
    await adb.stop()


async def test_the_question_can_be_shown_again_after_it_went_away(tv, source):
    source.start()
    await until(lambda: source.question == ASKING)
    source.ask_again()
    await until(lambda: tv.asked == 2)
    assert tv.closed == 1  # the first connection was given up
    tv.allowed.set()
    await until(lambda: source.source == "hdmi1")
    assert source.question is None
    assert source.fingerprint == "90:2F:BD:D2:B1:DF:0C:4F:70:B4:A5:D2:35:25:E9:32"  # MD5 of "ABC"
    assert source.questions == [ASKING, None]


async def test_an_unanswered_question_is_not_repeated_until_asked_for(tv, source):
    with patch.object(adb_source, "AUTH_WAIT_S", 0.02), patch.object(adb_source, "RETRY_S", 0.01):
        source.start()
        await until(lambda: source.question == UNANSWERED)
        await asyncio.sleep(0.1)
        assert tv.asked == 1
    source.ask_again()
    await until(lambda: tv.asked == 2 and source.question == ASKING)


async def test_a_tv_that_says_no_is_not_asked_every_few_seconds(tv, source):
    tv.refuse = True
    with patch.object(adb_source, "RETRY_S", 0.01):
        source.start()
        await until(lambda: source.question == UNANSWERED)
        await asyncio.sleep(0.1)
    assert tv.asked == 1


async def test_a_tv_that_knows_the_key_shows_no_question(tv, source):
    tv.known = True
    source.start()
    await until(lambda: source.source == "hdmi1")
    assert source.questions == [] and tv.asked == 0


async def test_the_panel_sees_the_question_and_can_repeat_it(hass, integration, tv):
    entry = make_entry(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "adb_source": True})
    with patch(f"{PKG}.AdbSource", side_effect=lambda h, host, key, on_source, _online, on_question: AdbSource(
        h, host, key, on_source, None, on_question
    )):
        assert await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    await until(lambda: mgr.auto_status()["question"] == ASKING)
    connection = Mock()
    websocket.ws_ask_adb.__wrapped__(hass, connection, {"id": 1})
    auto = connection.send_result.call_args[0][1]["auto"]
    assert auto["question"] == ASKING and auto["fingerprint"].startswith("90:2F:")
    await until(lambda: tv.asked == 2)
    assert await hass.config_entries.async_unload(entry.entry_id)
