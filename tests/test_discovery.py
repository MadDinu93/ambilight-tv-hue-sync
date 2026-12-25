"""Recognising a Hue bridge from the answer it gives without a key."""

import http.server
import threading
from unittest.mock import Mock

import pytest
import requests

from custom_components.ambilight_hue_stream import discovery, hue_http
from custom_components.ambilight_hue_stream.tv import Tv

HOST = "192.0.2.20"


@pytest.fixture
def bridge(monkeypatch):
    """A bridge of the given model; `http` is what it does with plain HTTP: answer or redirect."""

    def build(model, https=True, http="answer"):
        def fingerprint(host, port=443, timeout=5.0):
            if not https:
                raise ConnectionRefusedError
            return "aa" * 32

        def request(self, method, url, allow_redirects=True, **_):
            if url.startswith("https://"):
                if not https:
                    raise requests.exceptions.ConnectionError
                # Only a session pinned to the certificate that was just read gets through.
                assert isinstance(self.get_adapter(url), hue_http._PinnedAdapter)
                assert "hue-application-key" not in self.headers
            elif http == "redirect":
                if allow_redirects:
                    raise requests.exceptions.SSLError("self-signed certificate")
                return Mock(json=Mock(side_effect=ValueError))
            return Mock(json=Mock(return_value={"bridgeid": "ab12", "modelid": model, "name": "Hue"}))

        monkeypatch.setattr(hue_http, "fetch_fingerprint", fingerprint)
        monkeypatch.setattr(requests.Session, "request", request)

    return build


def test_bridge_pro_that_redirects_to_https(bridge):
    bridge("BSB003", http="redirect")
    found = discovery.probe_bridge(HOST)
    assert found["compatible"] and found["model"] == "BSB003" and found["bridge_id"] == "AB12"


def test_v2_bridge(bridge):
    bridge("BSB002")
    assert discovery.probe_bridge(HOST)["compatible"]


def test_v1_bridge_is_refused_with_a_reason(bridge):
    bridge("BSB001", https=False)
    found = discovery.probe_bridge(HOST)
    assert not found["compatible"] and "BSB001" in found["reason"]


def test_no_bridge(bridge):
    bridge("BSB003", https=False, http="redirect")
    assert discovery.probe_bridge(HOST) is None


# ---------------------------------------------------------------- a TV with a new IP address
def digest_tv(user, password, protected=True):
    """A server that asks for a digest login like a paired TV, or lets anybody in."""
    import hashlib
    import re

    def md5(text):
        return hashlib.md5(text.encode()).hexdigest()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got = dict(re.findall(r'(\w+)="?([^",]+)"?', self.headers.get("Authorization", "")))
            ok = not protected
            if protected and got:
                a1, a2 = md5(f"{user}:XTV:{password}"), md5(f"GET:{self.path}")
                ok = got["username"] == user and got["response"] == md5(f"{a1}:n1:{got['nc']}:{got['cnonce']}:auth:{a2}")
            body = b'{"layer1": {}}' if ok else b""
            self.send_response(200 if ok else 401)
            if not ok:
                self.send_header("WWW-Authenticate", 'Digest realm="XTV", nonce="n1", qop="auth"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize(
    ("password", "protected", "known"), [("secret", True, True), ("another", True, False), ("secret", False, None)]
)
def test_only_the_paired_tv_is_recognized(socket_enabled, password, protected, known):
    server = digest_tv("me", password, protected)
    try:
        tv = Tv("192.0.2.1", "me", "secret", scheme="http", port=server.server_port)
        assert discovery.knows_pairing(tv, "127.0.0.1") is known
    finally:
        server.shutdown()
        server.server_close()
    assert discovery.knows_pairing(tv, "127.0.0.1") is None  # nothing there any more


async def test_the_tv_is_looked_for_among_philips_tvs_only(monkeypatch):
    def service(kind, ip, md=""):
        return {"type": f"_{kind}._tcp.local.", "addresses": [ip], "props": {"md": md}}

    found = [
        service("googlecast", "192.0.2.2", "Speaker"), service("hue", "192.0.2.3"), service("googlecast", "192.0.2.1", "Philips"),
        service("androidtvremote2", "192.0.2.4"), service("androidtvremote2", "192.0.2.5"), service("androidtvremote2", "192.0.2.6"),
        service("googlecast", "192.0.2.7", "55OLED909 Philips"),
    ]
    asked = []

    async def browse(*_):
        return found

    def knows(tv, ip):
        asked.append(ip)
        return {"192.0.2.5": False, "192.0.2.7": True}.get(ip)

    monkeypatch.setattr(discovery, "browse", browse)
    monkeypatch.setattr(discovery, "knows_pairing", knows)
    tv = Tv("192.0.2.1", "me", "secret")
    assert await discovery.async_find_tv(None, None, tv, {"192.0.2.4"}) == ("192.0.2.7", {"192.0.2.5"})
    assert asked == ["192.0.2.5", "192.0.2.6", "192.0.2.7"]
