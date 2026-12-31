"""One connection and one login for everything the TV is asked while the sync runs, and when its menu is read."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import pytest
import requests

from custom_components.ambilight_hue_stream import const, tv as tv_module
from custom_components.ambilight_hue_stream.tv import Tv

from .conftest import PKG, make_entry, until


@pytest.fixture
def tv_server(socket_enabled):
    """A TV on this machine that wants a digest login. Records logins, connections and overlapping requests."""
    seen = {"logins": 0, "connections": set(), "paths": [], "together": 0, "tvs": []}
    busy = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 5  # a connection left open must not keep the test waiting

        def answer(self):
            free = busy.acquire(blocking=False)
            seen["together"] += not free
            try:
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                seen["connections"].add(self.client_address)
                known = "Digest" in self.headers.get("Authorization", "")
                body = b"{}" if known else b""
                self.send_response(200 if known else 401)
                if known:
                    seen["paths"].append(self.path)
                else:
                    seen["logins"] += 1
                    self.send_header("WWW-Authenticate", f'Digest realm="tv", nonce="n{seen["logins"]}", qop="auth"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:
                if free:
                    busy.release()

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False  # so that server_close waits for them
    threading.Thread(target=server.serve_forever, daemon=True).start()
    seen["port"] = server.server_address[1]
    yield seen
    for tv in seen["tvs"]:
        for line in (tv.line, tv.power._own, tv.menu._own):
            if line:
                line.close()
    server.shutdown()
    server.server_close()


def local_tv(seen, **kwargs):
    seen["tvs"].append(tv := Tv("127.0.0.1", "user", "pass", scheme="http", port=seen["port"], **kwargs))
    return tv


def ask_all(tv, rounds=8):
    """From several threads at once, as Home Assistant does."""
    with ThreadPoolExecutor(6) as pool:
        jobs = []
        for _ in range(rounds):
            jobs.append(pool.submit(tv.line.get, tv.url("ambilight/measured"), timeout=5))
            jobs.append(pool.submit(tv.power.ask, "get", "powerstate", timeout=5))
            jobs.append(pool.submit(tv.menu.ask, "post", "menuitems/settings/current", json={}, timeout=5))
        assert all(job.result().status_code == 200 for job in jobs)


@pytest.mark.parametrize(("experimental", "lines"), [(True, 1), (False, 2)])
def test_one_login_for_all_threads(tv_server, monkeypatch, experimental, lines):
    """A Titan OS TV has one connection for everything; the menu of a Google TV has its own."""
    monkeypatch.setattr(tv_module, "HOLDS_UP_S", 60)  # a busy computer must not count as a slow TV
    tv = local_tv(tv_server, experimental=experimental)
    ask_all(tv)
    assert tv_server["logins"] == len(tv_server["connections"]) == lines
    assert len(tv_server["paths"]) == 24
    if lines == 1:
        assert tv_server["together"] == 0


def test_a_new_start_connects_and_logs_in_again(tv_server):
    tv = local_tv(tv_server)
    for _ in range(2):
        tv.line.renew()
        for _ in range(3):
            assert tv.line.get(tv.url("ambilight/measured"), timeout=5).ok
    assert tv_server["logins"] == len(tv_server["connections"]) == 2


def test_slow_requests_do_not_hold_up_the_colors(monkeypatch):
    clock, took, used = [0.0], [0.01], []

    def get(self, url, **_):
        used.append(self)
        clock[0] += took[0]
        if took[0] > 1:
            raise requests.ReadTimeout
        return Mock()

    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tv_module, "time", Mock(monotonic=lambda: clock[0]))
    tv = Tv("192.0.2.10", "user", "pass")
    tv.power.ask("get", "powerstate")
    assert used.pop() is tv.line
    took[0] = 2
    for _ in range(3):  # only the first one can get in the way
        with pytest.raises(requests.ReadTimeout):
            tv.power.ask("get", "powerstate")
    assert [line is tv.line for line in used] == [True, False, False] and used[1] is used[2]
    used.clear()
    took[0] = 0.01
    for _ in range(tv_module.QUICK_AGAIN + 1):
        tv.power.ask("get", "powerstate")
    assert [line is tv.line for line in used] == [False] * tv_module.QUICK_AGAIN + [True]


# ---------------------------------------------------------------- the Ambilight menu
def menu(brightness):
    values = {
        const.TV_MENU_STYLE: {"activenode_id": const.TV_MENU_VIDEO_STYLE},
        const.TV_MENU_VIDEO_STYLE: {"selected_item": 2},
        const.TV_MENU_BRIGHTNESS: {"value": brightness},
        const.TV_MENU_SATURATION: {"value": 0},
    }
    return {"values": [{"value": {"Nodeid": node, "data": data}} for node, data in values.items()]}


async def test_the_menu_is_only_read_while_it_matters(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    asked, state = [], {"brightness": 10}

    def post(self, url, **_):
        asked.append(url)
        return Mock(json=Mock(return_value=menu(state["brightness"])))

    # The pauses are long here, so everything that is read below is read because it was needed at once.
    with (
        patch.object(requests.Session, "post", post),
        patch(f"{PKG}.manager.TV_STYLE_POLL_S", 60),
        patch(f"{PKG}.manager.TV_STYLE_QUICK_S", 60),
    ):
        mgr.activate("tv_style")
        task = hass.async_create_background_task(mgr._tv_style_loop(), "test")
        mgr.viewers = 1  # an open panel does not need it either
        await asyncio.sleep(0.1)
        assert not asked
        await mgr.async_start()
        await until(lambda: mgr.settings["tv"].get("style") == 2)
        await asyncio.sleep(0.1)
        assert len(asked) == 1
        mgr.set_tunable("tv_style", "brightness", 70)  # a slider in the panel is no reason
        await asyncio.sleep(0.1)
        assert len(asked) == 1
        mgr.activate("game")
        await asyncio.sleep(0.1)
        assert len(asked) == 1
        mgr.activate("tv_style")
        await until(lambda: len(asked) == 2)
        await mgr.async_stop()
        await asyncio.sleep(0.1)
        state["brightness"] = 5
        assert len(asked) == 2
        await mgr.async_start()
        await until(lambda: mgr.settings["tv"]["brightness_factor"] == 0.5)
        task.cancel()


async def test_the_menu_is_read_more_often_after_a_change(hass, integration):
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    mgr = entry.runtime_data
    asked, state = [], {"brightness": 10}
    pauses, timeout = [], asyncio.timeout

    def post(self, url, **_):
        asked.append(url)
        if len(asked) == 4:
            state["brightness"] = 5
        if len(asked) >= 9:
            raise requests.ReadTimeout
        return Mock(json=Mock(return_value=menu(state["brightness"])))

    clock = Mock(monotonic=lambda: 1000 + sum(p for p in pauses if p))

    def quick(seconds):
        pauses.append(seconds)
        return timeout(0 if len(pauses) < 12 else None)

    fast = Mock(wraps=asyncio, timeout=quick)
    mgr.activate("tv_style")
    await mgr.async_start()
    with (
        patch.object(requests.Session, "post", post),
        patch(f"{PKG}.manager.TV_STYLE_QUICK_FOR_S", 2),
        patch(f"{PKG}.manager.asyncio", fast),
        patch(f"{PKG}.manager.time", clock),
    ):
        task = hass.async_create_background_task(mgr._tv_style_loop(), "test")
        await until(lambda: len(pauses) == 12)
        task.cancel()
    # quick after the first read (Cinema instead of the default) and after the change, slower and slower without an answer
    assert pauses == [1, 1, 5, 1, 1, 5, 5, 5, 10, 15, 15, 15]
