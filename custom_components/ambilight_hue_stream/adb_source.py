"""Active TV input via one long-lived ADB shell (push, ~1 s latency).

The TV runs a small loop that prints the active source every second:
`hdmiN` / tuner source name while the TV input player is on screen, `app` otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable

from adb_shell.adb_device_async import AdbDeviceTcpAsync
from adb_shell.auth.keygen import keygen
from adb_shell.auth.sign_pythonrsa import PythonRSASigner

from .const import ADB_PORT

_LOGGER = logging.getLogger(__name__)

_LOOP = (
    "while true; do "
    "a=$(dumpsys activity activities 2>/dev/null | grep topResumedActivity); "
    'case "$a" in *PlayTvActivity*) getprop persist.odm.tpv.sys.lastsource;; *) echo app;; esac; '
    "sleep 1; done"
)


AUTH_WAIT_S = 120  # how long the "Allow USB debugging?" prompt may stay unanswered
AUTH_BACKOFF_S = (300, 900, 1800)  # pause after an unanswered prompt, so prompts do not pile up on the TV
RETRY_S = 5

_KEY_LOCK = threading.Lock()  # several entries share the key file; only one may create it


def _load_signer(key_path: str) -> PythonRSASigner:
    with _KEY_LOCK:
        if not os.path.isfile(key_path):
            keygen(key_path)
        with open(key_path) as priv, open(key_path + ".pub") as pub:
            return PythonRSASigner(pub.read(), priv.read())


class AdbSource:
    def __init__(self, hass, host: str, key_path: str, on_source: Callable[[str | None], None],
                 is_online: Callable[[], bool] | None = None):
        self.hass = hass
        self.host = host
        self.key_path = key_path
        self._on_source = on_source
        self._is_online = is_online
        self._task: asyncio.Task | None = None
        self.source: str | None = None

    def start(self) -> None:
        self._task = self.hass.async_create_background_task(self._run(), "ambilight_hue_stream_adb")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def _set(self, value: str | None) -> None:
        if value != self.source:
            self.source = value
            self._on_source(value)

    async def _run(self) -> None:
        signer = await self.hass.async_add_executor_job(_load_signer, self.key_path)
        unanswered = 0  # consecutive prompts nobody answered
        while True:
            if self._is_online is not None and not self._is_online():
                # TV off / standby: connecting would only queue "Allow USB debugging?" prompts for later.
                await asyncio.sleep(1)  # nothing is sent; the input should be known soon after the TV is switched on
                continue
            device = AdbDeviceTcpAsync(self.host, ADB_PORT, default_transport_timeout_s=10)
            started = time.monotonic()
            connected = False
            delay = RETRY_S
            try:
                # The first connection shows "Allow USB debugging?" on the TV.
                await device.connect(rsa_keys=[signer], auth_timeout_s=AUTH_WAIT_S)
                connected = True
                unanswered = 0
                async for chunk in device.streaming_shell(_LOOP, read_timeout_s=15):
                    for line in chunk.splitlines():
                        line = line.strip()
                        if line:
                            self._set(line)
            except asyncio.CancelledError:
                await device.close()
                raise
            except Exception as exc:  # noqa: BLE001 - TV off/standby/network: retry
                _LOGGER.debug("ADB source session ended: %s", exc)
                if not connected and time.monotonic() - started >= AUTH_WAIT_S - 5:
                    # The TV was reachable but the prompt was not answered: wait long before asking again.
                    delay = AUTH_BACKOFF_S[min(unanswered, len(AUTH_BACKOFF_S) - 1)]
                    unanswered += 1
                    _LOGGER.info(
                        "TV did not authorise ADB (accept 'Allow USB debugging?' and tick 'Always allow'); retrying in %d min",
                        delay // 60,
                    )
            await device.close()
            self._set(None)
            await asyncio.sleep(delay)
