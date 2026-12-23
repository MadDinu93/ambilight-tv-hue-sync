"""Active TV source (via ADB), e.g. hdmi2 / app; unavailable when ADB is not connected."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfFrequency, UnitOfTime

from .entity import AmbiHueEntity


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [
        TvColor(entry, "tv_color"),
        StreamStatus(entry, "stream_status"),
        TvReadLatency(entry, "tv_read_latency"),
        TvReadRate(entry, "tv_read_rate"),
    ]
    if entry.runtime_data.adb:
        entities.append(TvSource(entry, "tv_source"))
    async_add_entities(entities)


class TvColor(AmbiHueEntity, SensorEntity):
    """Average Ambilight color (#rrggbb, rgb_color attribute), updated every 10 seconds at most (see ws_colors for live ones)."""

    _attr_icon = "mdi:palette"
    _unrecorded_attributes = frozenset({"rgb_color"})  # the same value as the state

    def __init__(self, entry, key: str):
        super().__init__(entry, key)
        self._signal = self._mgr.color_signal

    @property
    def available(self) -> bool:
        return self._mgr.tv_color is not None

    @property
    def native_value(self) -> str | None:
        c = self._mgr.tv_color
        return "#{:02x}{:02x}{:02x}".format(*c) if c else None

    @property
    def extra_state_attributes(self) -> dict:
        return {"rgb_color": list(self._mgr.tv_color)} if self._mgr.tv_color else {}


class TvSource(AmbiHueEntity, SensorEntity):
    _attr_icon = "mdi:video-input-hdmi"

    @property
    def available(self) -> bool:
        return self._mgr.adb.source is not None

    @property
    def native_value(self) -> str | None:
        return self._mgr.adb.source


class StreamStatus(AmbiHueEntity, SensorEntity):
    """What the sync is doing; the error text, when there is one, is an attribute."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["streaming", "reconnecting", "stopped", "error"]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str:
        s = self._mgr.streamer
        if s.running:
            return "reconnecting" if s.reconnecting else "streaming"
        return "error" if s.error else "stopped"

    @property
    def extra_state_attributes(self) -> dict:
        return {"last_error": self._mgr.streamer.error}


class _StreamStat(AmbiHueEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _stat = ""

    @property
    def native_value(self) -> float | None:
        s = self._mgr.streamer
        return s.stats.get(self._stat) if s.running else None  # the numbers are measured while streaming


class TvReadLatency(_StreamStat):
    """Median time of the stream's Ambilight request, over the last 10 seconds."""

    _stat = "tv_read_median_ms"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS


class TvReadRate(_StreamStat):
    _stat = "tv_reads_per_s"
    _attr_device_class = SensorDeviceClass.FREQUENCY
    _attr_native_unit_of_measurement = UnitOfFrequency.HERTZ
