"""Active TV input via one long-lived ADB shell (push, ~1 s latency).

The TV runs a small loop that prints the active source every second:
`hdmiN` / tuner source name while the TV input player is on screen, `app` otherwise.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import threading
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

# What the TV was asked and did not answer yet (`AdbSource.question`).
ASKING = "asking"  # "Allow USB debugging?" should be on the TV now
UNANSWERED = "unanswered"  # nobody accepted it; asked again later, or at once with `ask_again`

_KEY_LOCK = threading.Lock()  # several entries share the key file; only one may create it


def _load_signer(key_path: str) -> PythonRSASigner:
    with _KEY_LOCK:
        if not os.path.isfile(key_path):
            keygen(key_path)
        with open(key_path) as priv, open(key_path + ".pub") as pub:
            return PythonRSASigner(pub.read(), priv.read())


def fingerprint(public_key: str) -> str:
    """The key as Android shows it in the question: the TV has no name for who is asking, only this."""
    digest = hashlib.md5(base64.b64decode(public_key.split()[0]), usedforsecurity=False).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


class AdbSource:
    def __init__(self, hass, host: str, key_path: str, on_source: Callable[[str | None], None],
                 is_online: Callable[[], bool] | None = None, on_question: Callable[[], None] | None = None):
        self.hass = hass
        self.host = host
        self.key_path = key_path
        self._on_source = on_source
        self._is_online = is_online
        self._task: asyncio.Task | None = None
        self.source: str | None = None
        self._on_question = on_question
        self.question: str | None = None
        self.fingerprint = ""  # of the key that asks
        self._again = asyncio.Event()

    def start(self) -> None:
        self._task = self.hass.async_create_background_task(self._run(), "ambilight_hue_stream_adb")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    def _set(self, value: str | None) -> None:
        if value != self.source:
            self.source = value
            self._on_source(value)

    def _set_question(self, value: str | None) -> None:
        if value != self.question:
            self.question = value
            if self._on_question:
                self._on_question()

    def ask_again(self) -> None:
        """Show "Allow USB debugging?" on the TV anew: it goes away without an answer when the input is changed."""
        self._again.set()

    async def _connect(self, device: AdbDeviceTcpAsync, signer: PythonRSASigner) -> bool:
        """False: `ask_again` was called while the TV waited for an answer, so this connection is to be given up."""
        self._again.clear()
        connecting = asyncio.ensure_future(device.connect(
            rsa_keys=[signer], auth_timeout_s=AUTH_WAIT_S, auth_callback=lambda _device: self._set_question(ASKING)
        ))
        again = asyncio.ensure_future(self._again.wait())
        try:
            await asyncio.wait({connecting, again}, return_when=asyncio.FIRST_COMPLETED)
            if not connecting.done():
                return False
            connecting.result()
            return True
        finally:
            connecting.cancel()
            again.cancel()
            await asyncio.gather(connecting, again, return_exceptions=True)

    async def _run(self) -> None:
        signer = await self.hass.async_add_executor_job(_load_signer, self.key_path)
        self.fingerprint = fingerprint(signer.GetPublicKey())
        unanswered = 0  # consecutive prompts nobody answered
        while True:
            if self._is_online is not None and not self._is_online():
                # TV off / standby: connecting would only queue "Allow USB debugging?" prompts for later.
                await asyncio.sleep(1)  # nothing is sent; the input should be known soon after the TV is switched on
                continue
            device = AdbDeviceTcpAsync(self.host, ADB_PORT, default_transport_timeout_s=10)
            delay = RETRY_S
            try:
                # The first connection shows "Allow USB debugging?" on the TV.
                if not await self._connect(device, signer):
                    await device.close()
                    continue
                self._set_question(None)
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
                if self.question == ASKING:
                    # The TV was reachable but nobody accepted: wait long before asking again.
                    self._set_question(UNANSWERED)
                    delay = AUTH_BACKOFF_S[min(unanswered, len(AUTH_BACKOFF_S) - 1)]
                    unanswered += 1
                    _LOGGER.info(
                        "TV did not authorise ADB (accept 'Allow USB debugging?' and tick 'Always allow'); retrying in %d min",
                        delay // 60,
                    )
            await device.close()
            self._set(None)
            try:
                await asyncio.wait_for(self._again.wait(), delay)
            except TimeoutError:
                pass
