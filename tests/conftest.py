"""Shared fixtures. The tests run inside a real Home Assistant core; only the TV, the bridge and the browser are faked."""

import asyncio
import sys
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_socket
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ambilight_hue_stream.const import DOMAIN

if sys.platform == "win32":
    # The event loop itself needs a socket pair on Windows. Connections stay limited to this machine.
    pytest_socket.disable_socket = lambda *args, **kwargs: None

PKG = "custom_components.ambilight_hue_stream"
DATA = {
    "tv_host": "192.0.2.10",
    "tv_user": "tvuser",
    "tv_pass": "tvpass",
    "hue_host": "192.0.2.20",
    "hue_user": "hueuser",
    "hue_clientkey": "00" * 16,
    "hue_appid": "appid",
    "entertainment_id": "area-1",
    "adb_source": False,
    "hue_cert_sha256": "aa" * 32,
}


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from this repository."""


async def until(condition, timeout: float = 5.0) -> None:
    """Wait until `condition()` is true."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


def make_entry(hass, area: str = "area-1", **kwargs) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data={**DATA, "entertainment_id": area}, unique_id=area, version=1, minor_version=2, **kwargs
    )
    entry.add_to_hass(hass)
    return entry


def _start(self) -> None:
    self.running, self.error, self.established = True, None, True
    self._on_change()


def _stop(self, wait=False) -> None:
    if self.running:
        self.running = False
        self._on_change()


@pytest.fixture
def integration(hass):
    """Everything outside Home Assistant core is replaced; the streamer only switches its `running` flag."""
    hass.config.components.update({"http", "frontend", "panel_custom", "websocket_api"})
    hass.http = Mock(async_register_static_paths=AsyncMock())
    with (
        patch(f"{PKG}.panel_custom.async_register_panel", AsyncMock()),
        patch("homeassistant.components.frontend.async_remove_panel"),
        patch(f"{PKG}.manager.Manager.start_color_poll"),
        patch(f"{PKG}.manager.Manager.async_refresh_channels", AsyncMock()),
        patch(f"{PKG}.manager.Manager._look_for_tv", AsyncMock()),  # no search on the real network
        patch(f"{PKG}.manager.Streamer.start", _start),
        patch(f"{PKG}.manager.Streamer.stop", _stop),
    ):
        yield
