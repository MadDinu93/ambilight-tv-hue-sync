"""Recognising a Hue bridge from the answer it gives without a key."""

from unittest.mock import Mock

import pytest
import requests

from custom_components.ambilight_hue_stream import discovery, hue_http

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
