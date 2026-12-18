# Changelog

## 0.10.0

This release includes everything since 0.5.7. Restart Home Assistant after updating.

### New

- **Panel redesigned for phones**: presets are chosen from a list, with New, Duplicate, Save, Export and Delete. Light positions and non-Hue lights have their own section with a Save button, and you are warned before losing unsaved changes.
- **Start and stop automatically** when the TV turns on or shows an HDMI input, and pick a **preset per input**.
- **Share presets**: export and import them as JSON files.
- **Non-Hue lights**: per-light smoothing, maximum saturation and separate colour / brightness commands, plus **Auto-configure**, which measures how fast a light can follow.
- **New entities**: maximum brightness, average screen colour, sync status, TV read latency and rate, TV reachable.
- **New service** `set_preset_value` to change a preset setting from an automation.
- **Repairs, Reconfigure and Diagnostics**: renew a rejected pairing or change an IP address without removing the integration, and download a report with addresses and keys removed.
- **The Hue bridge's certificate is pinned**, so another device cannot pretend to be the bridge.
- Romanian, German, Dutch, French and Spanish texts. Corrections from native speakers are welcome.

### Improved

- **IKEA Zigbee lights no longer get colour and brightness in one command**, which made them pulse like a strobe. Big colour changes at a scene cut now fade instead of jumping.
- Non-Hue lights ignore changes too small to see and no longer switch off and on in short dark scenes.
- The stream reconnects by itself for up to two minutes when the Hue bridge restarts or ends the session.
- The Native preset is first in the list.

### Fixed

- The TV no longer shows the "Allow USB debugging?" prompt over and over.
- Tunable white Matter bulbs that also report colour support (such as IKEA KAJPLATS) are now sent a white temperature instead of colours.
