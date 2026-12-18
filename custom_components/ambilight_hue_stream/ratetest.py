"""Find how fast a non-Hue light accepts commands.

The light is sent brightness / color changes at increasing rates. Each step measures, from Home Assistant:
* how long `light.turn_on` takes until the integration reports it done (a light that is busy answers late),
* how many of the commands show up as a state change (a light that drops commands does not),
* how far the last state change trails the last command (a backlog builds up when the light cannot keep up).
The highest rate that stays clean is suggested. This only sees what Home Assistant sees: a light whose integration
reports the new state at once (e.g. Zigbee2MQTT) can still stutter on the radio, which cannot be measured from here.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback

_LOGGER = logging.getLogger(__name__)

RATES = (2.0, 3.0, 5.0, 8.0, 10.0)
STEP_S = 5.0  # how long each rate is tried
SETTLE_S = 1.5  # wait after the last command for late state changes
MIN_ECHO = 0.9  # share of commands that must show up as a state change
MAX_BACKLOG_S = 1.0  # the last state change may trail the last command by this much
FALLBACK_HZ = 1.0


def _p95(values: list[float]) -> float:
    s = sorted(values)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)] if s else float("inf")


async def run(
    hass: HomeAssistant, entity_id: str, caps: dict, command: Callable, scene_id: str, max_hz: float | None = None
) -> dict:
    """Test `entity_id` and restore it afterwards. `command(caps, rgb)` gives (key, service, data) like the stream does.

    `max_hz` caps the rates tried and suggested (lights behind a mesh stall at rates Home Assistant cannot see)."""
    state = hass.states.get(entity_id)
    if state is None or state.state == "unavailable":
        raise ValueError("The light is not available")
    if caps["kind"] == "onoff":
        raise ValueError("A plain on/off light has no brightness to follow, so its rate does not matter")

    await hass.services.async_call(
        "scene", "create", {"scene_id": scene_id, "snapshot_entities": [entity_id]}, blocking=True
    )
    steps: list[dict] = []
    try:
        await hass.services.async_call("light", "turn_on", {"entity_id": entity_id, "brightness": 128}, blocking=True)
        await asyncio.sleep(1.5)
        for rate in (r for r in RATES if max_hz is None or r <= max_hz):
            step = await _step(hass, entity_id, caps, command, rate)
            steps.append(step)
            _LOGGER.debug("rate test %s: %s", entity_id, step)
            if not step["ok"]:
                break  # a faster rate will not be better
    finally:
        try:
            await hass.services.async_call(
                "scene", "turn_on", {"entity_id": f"scene.{scene_id}", "transition": 0.8}, blocking=True
            )
        except Exception as exc:  # noqa: BLE001 - nothing more to do than say so
            _LOGGER.warning("Could not restore %s after the rate test: %s", entity_id, exc)
        try:
            await hass.services.async_call("scene", "delete", {"entity_id": f"scene.{scene_id}"}, blocking=True)
        except Exception:  # noqa: BLE001 - an old HA without scene.delete: the scene is harmless
            pass

    good = [s["rate"] for s in steps if s["ok"]]
    return {
        "entity_id": entity_id,
        "recommended": max(good) if good else FALLBACK_HZ,
        "limit_found": any(not s["ok"] for s in steps),
        "capped_at": max_hz,
        "steps": steps,
    }


async def _step(hass: HomeAssistant, entity_id: str, caps: dict, command: Callable, rate: float) -> dict:
    changes: list[float] = []

    @callback  # in the event loop: from the thread pool the times would be late and out of order
    def on_change(event) -> None:
        if event.data.get("entity_id") == entity_id and event.data.get("new_state"):
            changes.append(time.monotonic())

    unsub = hass.bus.async_listen("state_changed", on_change)
    acks: list[float] = []
    tasks: set[asyncio.Task] = set()
    sent = 0
    last_sent = 0.0

    async def send(data: dict, service: str) -> None:
        began = time.monotonic()
        try:
            await hass.services.async_call("light", service, data, blocking=True)
            acks.append(time.monotonic() - began)
        except Exception as exc:  # noqa: BLE001 - a failing call counts as a slow one
            _LOGGER.debug("rate test call failed: %s", exc)
            acks.append(float("inf"))

    try:
        t0 = time.monotonic()
        while (t := time.monotonic() - t0) < STEP_S:
            level = 0.55 + 0.4 * math.sin(2 * math.pi * t / 1.6)  # 15 % .. 95 %: visible steps, never off
            warm = 0.5 + 0.5 * math.sin(2 * math.pi * t / 3.1)
            _, service, fields = command(caps, [level, level * (0.55 + 0.35 * warm), level * (0.3 + 0.5 * (1 - warm))])
            if service != "turn_on":
                service, fields = "turn_on", {"brightness": 40}
            task = asyncio.create_task(send({"entity_id": entity_id, "transition": max(0.3, 1 / rate), **fields}, service))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            sent += 1
            last_sent = time.monotonic()
            await asyncio.sleep(max(0.0, t0 + sent / rate - time.monotonic()))
        await asyncio.sleep(SETTLE_S)
        if tasks:
            await asyncio.wait(tasks, timeout=5)
    finally:
        unsub()

    echo = min(1.0, len(changes) / sent) if sent else 0.0
    backlog = max(0.0, changes[-1] - last_sent) if changes else float("inf")
    ack_p95 = _p95(acks)
    ok = echo >= MIN_ECHO and backlog <= MAX_BACKLOG_S and ack_p95 <= max(0.25, 1.5 / rate)
    return {
        "rate": rate,
        "sent": sent,
        "echoed_pct": round(100 * echo),
        "ack_p95_ms": None if math.isinf(ack_p95) else round(ack_p95 * 1000),
        "backlog_ms": None if math.isinf(backlog) else round(backlog * 1000),
        "ok": ok,
    }
