"""The DTLS client against a small server, and the streaming thread against a fake TV and bridge."""

import hashlib
import os
import socket
import struct
import threading
import time
from unittest.mock import Mock, patch

import pytest
import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from custom_components.ambilight_hue_stream import const, dtls, hue_http, streamer

from .conftest import DATA, PKG
from .test_logic import ring

PSK = bytes(range(16))


# ---------------------------------------------------------------- DTLS
class Server(threading.Thread):
    """One DTLS 1.2 PSK handshake, then one application record. `lose`: how many ClientHellos are ignored first."""

    def __init__(self, lose=0, skip_hello=False):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.lose, self.skip_hello = lose, skip_hello
        self.identity = self.received = self.finished_ok = None
        self.start()

    @staticmethod
    def record(ctype, payload, epoch=0, seq=0):
        return bytes([ctype]) + dtls.VERSION + struct.pack(">H", epoch) + seq.to_bytes(6, "big") + struct.pack(">H", len(payload)) + payload

    @staticmethod
    def message(htype, seq, body):
        size = len(body).to_bytes(3, "big")
        return bytes([htype]) + size + struct.pack(">H", seq) + b"\0\0\0" + size + body

    @staticmethod
    def records(data):
        while data:
            size = struct.unpack(">H", data[11:13])[0]
            yield data[0], data[3:11], data[13 : 13 + size]
            data = data[13 + size :]

    def run(self):
        for _ in range(self.lose):
            self.sock.recvfrom(4096)
        _, addr = self.sock.recvfrom(4096)
        self.sock.sendto(self.record(22, self.message(3, 0, b"\xfe\xfd\x04cook")), addr)
        while True:
            _, _, hello = next(self.records(self.sock.recv(4096)))
            if b"cook" in hello:
                break
        client_random, server_random = hello[14:46], os.urandom(32)
        sh = self.message(2, 1, dtls.VERSION + server_random + b"\0" + dtls.SUITE + b"\0")
        done = self.message(14, 2, b"")
        self.sock.sendto((b"" if self.skip_hello else self.record(22, sh)) + self.record(22, done, seq=1), addr)
        if self.skip_hello:
            return
        cke, _, finished = self.records(self.sock.recv(4096))
        self.identity = cke[2][14:]
        zero, size = b"\0" * len(PSK), struct.pack(">H", len(PSK))
        master = dtls._prf(size + zero + size + PSK, b"master secret", client_random + server_random, 48)
        keys = dtls._prf(master, b"key expansion", server_random + client_random, 40)

        def decrypt(rec):
            ctype, seq, body = rec
            aad = seq + bytes([ctype]) + dtls.VERSION + struct.pack(">H", len(body) - 24)
            return AESGCM(keys[:16]).decrypt(keys[32:36] + body[:8], body[8:], aad)

        verify = dtls._prf(master, b"client finished", hashlib.sha256(hello + sh + done + cke[2]).digest(), 12)
        self.finished_ok = decrypt(finished)[12:] == verify
        self.sock.sendto(self.record(20, b"\1") + self.record(22, b"x" * 40, epoch=1), addr)
        self.received = decrypt(next(self.records(self.sock.recv(4096))))


@pytest.mark.parametrize("lose", [0, 1])
def test_dtls_handshake_and_data(socket_enabled, lose):
    server = Server(lose)
    client = dtls.DTLSClient("127.0.0.1", server.port, "appid", PSK)
    client.connect()
    client.send(b"HueStream")
    server.join(5)
    client.close()
    assert server.identity == b"appid"
    assert server.finished_ok
    assert server.received == b"HueStream"


def test_dtls_lost_server_hello_is_a_dtls_error(socket_enabled):
    server = Server(skip_hello=True)
    client = dtls.DTLSClient("127.0.0.1", server.port, "appid", PSK)
    with pytest.raises(dtls.DTLSError):
        client.connect()
    client.close()


# ---------------------------------------------------------------- streaming thread
AREA = {
    "channels": [{"channel_id": 0, "position": {"x": 0, "y": 0, "z": 0}, "members": [{"service": {"rid": "ent"}}]}],
    "light_services": [],
    "status": "active",
}


def answer(status=200, data=None):
    return Mock(status_code=status, ok=status < 400, text="", json=Mock(return_value=data))


class Bridge:
    """Stands in for every session to the Hue bridge."""

    def __init__(self, start_status=200):
        self.actions, self.start_status = [], start_status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    close = __exit__

    def get(self, url, **_):
        return answer(data={"data": [AREA] if "entertainment_configuration" in url else []})

    def put(self, url, json=None, **_):
        self.actions.append(json["action"])
        return answer(self.start_status if json["action"] == "start" else 200)


@pytest.fixture
def make(monkeypatch):
    made = []

    def build(bridge, client=None, tv=None):
        monkeypatch.setattr(hue_http, "session_for", lambda cfg: bridge)
        monkeypatch.setattr(streamer, "DTLSClient", client or Mock())
        monkeypatch.setattr(streamer, "OPEN_RETRY_S", 0.01)
        monkeypatch.setattr(requests.Session, "get", tv or (lambda *a, **k: answer(data={"layer1": ring()})))
        s = streamer.Streamer(DATA, {**const.DEFAULT_PRESETS["game"], "tv": const.TV_STYLE_DEFAULT}, Mock())
        made.append(s)
        return s

    yield build
    for s in made:
        s.stop(wait=True)


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def test_streams_and_stops(make):
    bridge, client = Bridge(), Mock()
    s = make(bridge, Mock(return_value=client))
    s.start()
    wait_for(lambda: client.send.called)
    assert client.send.call_args[0][0].startswith(b"HueStream") and s.established
    s.stop(wait=True)
    assert not s.running and s.error is None
    assert bridge.actions == ["start", "stop"]


def test_first_connection_is_tried_again(make):
    client = Mock()
    client.connect.side_effect = [dtls.DTLSError("timeout"), None]
    s = make(Bridge(), Mock(return_value=client))
    s.start()
    wait_for(lambda: client.send.called)
    assert s.error is None


def test_refused_start_does_not_stop_the_other_app(make):
    bridge = Bridge(start_status=409)
    s = make(bridge)
    s.start()
    wait_for(lambda: not s.running)
    assert "refused" in s.error and not s.established
    assert bridge.actions == ["start"] * streamer.OPEN_ATTEMPTS


def test_odd_tv_answers_do_not_end_the_reader(make):
    layers = iter([None, {"layer1": None}, {"layer1": {"left": {"0": None}}}, []])
    client = Mock()
    s = make(Bridge(), Mock(return_value=client), lambda *a, **k: answer(data=next(layers, {"layer1": ring()})))
    s.start()
    wait_for(lambda: client.send.called)
    assert s.running


def test_pinned_certificate_is_used():
    with patch(f"{PKG}.hue_http._PinnedAdapter") as adapter:
        hue_http.session_for(DATA)
    adapter.assert_called_once_with(DATA["hue_cert_sha256"])


def test_chosen_zone_reaches_the_light_whatever_its_number(make, monkeypatch):
    seen = []
    sample = streamer.ZoneSampler.sample

    def spy(self, layer, positions, mode, spread, count, zones, saturation):
        seen.append(list(zones))
        return sample(self, layer, positions, mode, spread, count, zones, saturation)

    monkeypatch.setattr(streamer.ZoneSampler, "sample", spy)
    s = make(Bridge())
    s.settings["native_zones"] = {"ent:0": 7, "0": 2}
    s.start()
    wait_for(lambda: [7] in seen)
    s.stop(wait=True)
    assert [2] not in seen


def test_light_names_are_read_once_and_are_optional(make):
    bridge = Bridge()
    s = make(bridge)
    assert s.channels() == [{"id": 0, "x": 0, "z": 0, "key": "ent:0", "name": ""}]
    asked = []
    device = {"metadata": {"name": "Fado"}, "services": [{"rid": "ent", "rtype": "entertainment"}]}

    def get(url, **_):
        asked.append(url)
        return answer(data={"data": [AREA] if "entertainment_configuration" in url else [device]})

    bridge.get, s._light_names = get, {}
    assert s.channels()[0]["name"] == "Fado" and s.channels()[0]["name"] == "Fado"
    assert sum(url.endswith("/device") for url in asked) == 1
