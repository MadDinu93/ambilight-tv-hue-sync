"""HTTPS to the Hue bridge, pinned to the certificate saved at setup.

The bridge's certificate is not signed by a public CA, so it cannot be validated the usual way. Instead the
SHA-256 fingerprint of the certificate is stored when the integration is set up (trust on first use) and every
request has to present that same certificate.
"""

from __future__ import annotations

import hashlib
import socket
import ssl

import requests
from requests.adapters import HTTPAdapter

from .const import CONF_HUE_CERT, CONF_HUE_USER


class HueAuthError(Exception):
    """The bridge no longer accepts the application key (it was deleted in the Hue app, or the bridge was reset)."""


def fetch_fingerprint(host: str, port: int = 443, timeout: float = 5.0) -> str:
    """SHA-256 (hex) of the certificate the bridge presents. Blocking."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with context.wrap_socket(sock, server_hostname=host) as tls:
            return hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()


def is_cert_mismatch(exc: BaseException) -> bool:
    """True when a request failed because the bridge showed another certificate than the pinned one."""
    return isinstance(exc, requests.exceptions.SSLError) and "ingerprint" in str(exc)


class _PinnedAdapter(HTTPAdapter):
    def __init__(self, fingerprint: str, **kwargs) -> None:
        self._fingerprint = fingerprint
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs) -> None:
        kwargs["assert_fingerprint"] = self._fingerprint
        super().init_poolmanager(*args, **kwargs)


def session(user: str | None = None, fingerprint: str | None = None) -> requests.Session:
    """A session for the bridge: the application key as header and, when known, the certificate pinned."""
    http = requests.Session()
    http.verify = False  # the check below replaces the CA check
    if user:
        http.headers["hue-application-key"] = user
    if fingerprint:
        http.mount("https://", _PinnedAdapter(fingerprint))
    return http


def session_for(cfg: dict) -> requests.Session:
    return session(cfg.get(CONF_HUE_USER), cfg.get(CONF_HUE_CERT))


def check_auth(response: requests.Response) -> requests.Response:
    """Raise HueAuthError when the bridge rejected the application key."""
    if response.status_code in (401, 403):
        raise HueAuthError(f"the bridge rejected the application key ({response.status_code})")
    return response
