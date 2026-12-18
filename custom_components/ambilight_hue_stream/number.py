"""Master brightness of the active preset."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE

from .const import TUNABLES
from .entity import AmbiHueEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([MaxBrightness(entry, "brightness")])


class MaxBrightness(AmbiHueEntity, NumberEntity):
    """The "Max brightness" slider of the panel, as an entity for dashboards and automations."""

    _attr_icon = "mdi:brightness-6"
    _attr_mode = NumberMode.SLIDER
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = TUNABLES["brightness"][0]
    _attr_native_max_value = TUNABLES["brightness"][1]
    _attr_native_step = TUNABLES["brightness"][2]

    @property
    def native_value(self) -> float:
        return self._mgr.presets[self._mgr.active]["brightness"]

    async def async_set_native_value(self, value: float) -> None:
        self._mgr.set_tunable(None, "brightness", value)
