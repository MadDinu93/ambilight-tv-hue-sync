# Ambilight TV + Hue Sync

Home Assistant integration that streams the colours of a **Philips Ambilight Android / Google TV** to the lights of a
**Philips Hue Entertainment area**, with low latency (50 Hz) and a sidebar panel with presets.

It reads the TV's own Ambilight measurement (the colours Ambilight sees at the screen edge) and drives the
Hue lights through the Hue **Entertainment API** (DTLS streaming), instead of sending one REST command per light.
That removes the ~1 s lag of REST-based setups, which are limited by the bridge to roughly 10 commands per second.

**Other lights can join in next to the Hue lights:** any light in Home Assistant (Zigbee, Matter, Wi-Fi and so on) can follow the TV too,
with its own place around the screen. They change less often than the Hue lights, and a Hue bridge is still needed.

**Does it work on your TV?** Confirmed so far: OLED909 and OLED806. Please [tell me your model](https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/2).

**What's new?** See the [notes of every version](https://github.com/MadDinu93/ambilight-tv-hue-sync/releases).

> Not affiliated with Philips, TP Vision, Signify or Home Assistant. Philips, Ambilight and Hue are trademarks of their owners.

## Features

- Streams to a Hue Entertainment area at 50 Hz over DTLS (own pure-Python DTLS 1.2 PSK client, no extra libraries).
- **Automatic discovery** in the setup screen: compatible Philips TVs and Hue bridges on your network are listed with their names, ready to
  pick; entering an IP address manually still works.
- Sidebar panel with **presets** (TV Ambilight Style, Native, Movie, Movie Intensive, Game, Game Intensive, Relax) and a live editor.
- **Lights follow** (per preset): smooth blend around the light, nearest edge zone on its side, average of several zones on its side, average of the whole side, or the TV's own 10 Ambilight zones.
- Tone controls: gain, curve, min/max brightness, saturation, "Ambilight on dark content" (Off / Low / Medium / High).
- **Smoothing** with separate time constants for colour and brightness, or an experimental filter that mimics the TV's own.
- **Native preset**: reproduces the look of the TV's built-in Ambilight+Hue, including an adjustable "native delay" that emulates its slower, REST-like behaviour.
- **TV Ambilight Style** preset: follows the style selected on the TV (Standard, Cinema, Sports, Game), its Ambilight brightness and saturation, with an optional delay.
- Optional **non-Hue lights** per preset (any `light.*` entity), driven with a rate-limited `light.turn_on` and restored to their previous state when the stream stops. Lights that cannot show colour are supported too: white-temperature lights follow the warmth of the scene, brightness-only lights its brightness, and plain on/off lights switch on bright scenes (at most once every 3 seconds).
- **Optional automatic start and stop** (off by default): start when the TV turns on, or only while it shows an HDMI input, and stop on standby. You can also choose a **preset for each TV input** (HDMI 1 to 4, apps, other). Both are in the panel under *Automatic start*, and in *Configure* on the integration (the input is read over ADB).
- **Pause reaction** (off by default): the colors of the screen at a brightness you choose, a white, a color, or the colors from before the sync while a film is paused, for the media players you choose.
- **Finds the TV again** when its IP address changes, and recognizes it by its pairing.
- **Presets can be shared**: export one preset or all of them as a JSON file in the panel, and import a file from someone else (imports never overwrite, and lights that do not exist in your Home Assistant are left out).
- Entities: a `switch` to start/stop the stream, a `select` for the active preset, a `number` for the maximum brightness, sensors for the average screen colour and the active TV input, a button to refresh the light positions, and diagnostic entities (sync status, TV read latency and rate, TV reachable).
- Survives trouble: if the Hue bridge ends the entertainment session or restarts, the stream reconnects by itself for up to two minutes. If the TV or the bridge stops accepting the integration (pairing revoked, key deleted), Home Assistant shows a **repair** that re-pairs without removing the integration, and *Reconfigure* changes the TV or bridge IP address, the entertainment area or the use of the ADB sensor, without losing your presets.
- The Hue bridge's certificate is **pinned** when the integration is set up, so a device pretending to be the bridge is refused.
- **More than one TV**: each TV drives its own entertainment area; you add TVs, choose their areas and switch between them in the same panel.
- Everything, including the panel, in English, Romanian, German, Dutch, French and Spanish.
- A built-in **connection test** (ping the TV, time the Ambilight request, probe the Hue bridge) that shows what delay to expect from your network.
- **Help when something does not work**: the setup says what is wrong and what to try, and a [report about your TV](#report-about-your-tv) without personal data can be copied or opened as an issue on GitHub.
- Services for automations: `activate_preset`, `start`, `stop` and `set_preset_value` (see below).

## Screenshots

The names in these pictures are examples.

Status, presets, and which TV drives which Hue area:

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/overview.png" width="560" alt="Status bar, preset cards, and the TV and Hue area section">

Preset settings, and what the lights follow (here: the TV's own zones, one zone per Hue light):

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/settings.png" width="560" alt="Preset editor: brightness, saturation, lights follow, TV zone per light">

Smoothing and the advanced sliders:

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/tuning.png" width="560" alt="Smoothing, gain, curve, minimum brightness and native delay">

Light positions around the screen, and a non-Hue light:

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/lights.png" width="560" alt="Light positions on a 16:9 screen and the settings of a non-Hue light">

Automatic start, and a preset per TV input:

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/automatic-start.png" width="560" alt="Automatic start and a preset for each input">

## Requirements

- A **Philips Ambilight TV running Android / Google TV** that exposes the JointSpace API over HTTPS on port 1926 (`/6/ambilight/measured`).
  Developed on an OLED909 (2024, Google TV), and [a user reports](https://toengel.net/philipsblog/supportforum/topic/philips-google-tv-ambilighthue-ist-zurueck-tpm231ww-hue-bridge-pro-https-und-vieles-mehr/page/4/#post-221311)
  that it works very well on an OLED806 (2021, Android TV). Other Android / Google TV models should work too, but have not been confirmed yet.
- **Titan OS and older Philips Ambilight TVs: experimental.** I only have a Google TV, so this was written from what owners of these TVs
  report and has not been tried on a real one. The setup finds out by itself how the TV can be asked for its colors (HTTPS on port 1926, or HTTP on
  port 1925 with the older versions of the interface, where most TVs need no PIN), uses the TV's second color list when the usual one stays empty,
  and shows at the end whether colors arrive. Some TVs may not give their colors to other devices at all. The TV source sensor (ADB) only works on
  Android / Google TV. Please tell me how it goes, also when it works: open **Report about your TV** in the panel and choose
  *Create the report* (see [Report about your TV](#report-about-your-tv)).
- TVs without Ambilight are **not supported** (they have no Ambilight measurement to read).
- A **Hue Bridge v2** or **Hue Bridge Pro** with an **Entertainment area** that contains the lights you want to stream to. Developed on a v2; the Pro is confirmed by a user ([#1](https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/1)). The round v1 bridge has no entertainment streaming over this API and is not supported.
- Home Assistant **2025.1** or newer (the automated tests run on 2025.1 and on a current release).
- Optional: ADB over network enabled on the TV, only used for the "TV source" sensor (HDMI input vs. apps).

## Installation

### Home Assistant Marketplace / HACS

1. Open the **Marketplace** (HACS on older Home Assistant versions) and search for **Ambilight TV + Hue Sync**.
2. Download it and restart Home Assistant.

### Manual

Copy `custom_components/ambilight_hue_stream` into your Home Assistant `config/custom_components` folder and restart.

## Setup

1. **Settings → Devices & services → Add integration → Ambilight TV + Hue Sync**.
2. The setup screen scans your network for a few seconds and lists the **compatible TVs and Hue bridges** it finds, with their names, so you
   can just pick them. **Switch the TV on first**, otherwise it does not answer. If something is missing or you prefer to, type the IP
   address instead, or tick *Scan the network again* and submit. A **PIN** then appears on the TV (some older TVs need none);
   enter it to pair.

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/setup-discovery.png" width="400" alt="Setup screen listing the discovered TV and Hue bridge">

   Discovery uses mDNS and a few unauthenticated requests on your local network (the TV's `/6/system` and the bridge's `/api/config`);
   nothing is sent to the internet. A TV that answers but cannot be used is listed with the reason.
3. Press the **link button** on the Hue bridge. The setup notices it and continues by itself (it waits up to 2 minutes). This step is skipped when the bridge is already linked for another TV.
4. Pick the **Entertainment area** to stream to. Position the lights in that area with the Hue app
   (the panel shows their positions and uses them to decide what each light follows).
5. Open **Ambilight TV + Hue Sync** in the sidebar, choose a preset and press **Start**.

## Network and delay

**A poor connection to the TV adds delay to the lights, and a wired (Ethernet) connection is the most responsive.**
The stream polls the TV's Ambilight data 25 to 40 times a second; every slow, retried or lost request shows up as lag or stutter
in the lights. Wi-Fi, especially 2.4 GHz or a crowded network, is the usual cause. Keep Home Assistant and the Hue bridge on wired connections too.

The panel has a **Connection test** that measures this from Home Assistant in about 10 seconds:

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/connection-test.png" width="560" alt="Connection test results">

| Probe | What it measures |
|---|---|
| TV ping | Round trip to the TV (ICMP; if the system does not allow it, the time to open a TCP connection). |
| TV Ambilight read | The exact request the stream makes 25 to 40 times a second. Its **95th percentile** is what matters for smoothness. |
| Hue bridge | Round trip to the bridge. |

The verdict is based on the TV Ambilight read and packet loss:

| Verdict | TV read, 95th percentile | Packet loss |
|---|---|---|
| Excellent | 20 ms or less | 0 % |
| Good | up to 50 ms | up to 1 % |
| Fair | up to 120 ms | up to 5 % |
| Poor | More than 120 ms | More than 5 % |

The "estimated delay added by the network" is one TV read plus half a bridge round trip. Example from the author's setup
(TV and bridge on Ethernet): TV ping 0.5 ms, TV Ambilight read 9 ms median (11 ms 95th percentile), bridge 0.7 ms, so about 9 ms.
The same TV on 2.4 GHz Wi-Fi measured roughly 280 ms ping with a 6 Mbit/s link, which is enough to make the lights visibly lag.

### Report about your TV

**Report about your TV** in the panel collects what helps to find out why something does not work, and shows it. *Send the report on GitHub* opens
a new issue with the report filled in, which you can still change before you submit it; *Copy the report* is for sending it in another way.
Nothing is sent by itself.

- **In the report:** the TV's model and system, its Ambilight mode, its colors and speed, a connection test, the settings and last error of the sync, the number of lights, the bridge model, and the versions of the integration and Home Assistant.
- **Not in the report:** passwords, PIN, keys, IP addresses, serial numbers, and the names of your TV, lights or bridge.

If the setup itself does not get on with your TV, it says what is wrong and what to try (TV not reachable, another device at this address, pairing
that does not start, no entertainment area yet). Where the TV may be the reason, tick *Show a report about this TV* on that screen: the report then
has where the setup stopped, the TV's model and system, and what it answered to each request, with the same things left out.

The report in the panel is most useful with a colorful picture on the TV, and helps most for TVs that are not a Google TV.

The panel also asks administrators once whether the sync works well on the TV. *Yes* shows the TV's model and system and the version of the
integration, which you can send on GitHub; *Not really* opens the report. The question goes away for good once you answer or close it.

## Presets and settings

| Setting | What it does |
|---|---|
| Lights follow | Which screen-edge pixels each light follows (see below). |
| Smoothing | Standard (two sliders) or the experimental TV filter. |
| Native delay | 0 % = as fast as possible, 100 % = like the TV's own Ambilight+Hue (slow Hue transitions, one light updated at a time; up to about 2 s behind the picture). Off by default. |
| Gain / Curve | How strongly the TV's (low) measured values are boosted, and the brightness response. |
| Min / Max brightness | The range the lights use on lit scenes. |
| Saturation | Above 1 = more vivid, below 1 = more pastel. If the Hue lights look more vivid than the LEDs behind the TV, try 0.55 to 0.8. |
| Ambilight on dark content | Glow kept on near-black scenes (Off / Low / Medium / High). Unless it is Off, no light is dimmed below the lowest level it can show. |
| Non-Hue lights | Extra `light.*` entities with their own position on the screen (see below). |

### Lights follow

- **Smooth (around the light):** each light blends the whole screen edge, weighted by distance (the *Spread* slider sets how wide).
- **Nearest zone on its side:** only the single edge zone closest to the light.
- **Average of several zones on its side:** the *N* zones nearest to the light along its side.
- **Average of the whole side:** the whole left, right, top or bottom edge.
- **TV zones:** the TV's own 10 Ambilight zones. By default each light uses the zone closest to its position; you can pick a zone per light in the panel. The choice belongs to the light, also when lights are added to the area later.

### Non-Hue lights

These lights get ordinary Home Assistant commands a few times per second, so they cannot be as fluid as Hue lights, which are streamed to at 50 Hz.
Each light has its own settings. They are the same in every preset that has the light; which lights a preset has, and where they are on the screen, can differ:

| Setting | What it does |
|---|---|
| Hz / Fade | Updates per second, and how long each one fades. |
| Smoothing | Fast, Normal or Slow (calmest, with more delay). Auto depends on the type of light. |
| Max saturation | Very saturated colours make some lights jump instead of fade. Auto limits lights that only accept xy colours (most Zigbee ones) to 80 %. |
| Separate commands | Sends colour and brightness one after the other, for lights that pulse because they can only fade one of them at a time. Auto does this for IKEA lights on Zigbee; choose *Yes* if another light pulses. |

**Auto-configure** flashes the light briefly, measures how fast it follows and fills in Hz, fade and smoothing (stop the sync first).
Add lights one by one: a Home Assistant light *group* is treated as a single light, and *Auto* does not recognise the IKEA lights in it.

### Automations

```yaml
action: ambilight_hue_stream.activate_preset
data:
  preset: Game
```

Switch the preset by name or id, then turn `switch.ambilight_tv_hue_sync_stream` on or off
(this is an example: the entity id usually contains the name of your entertainment area), or call the services directly:

```yaml
action: ambilight_hue_stream.start        # or .stop
```

```yaml
action: ambilight_hue_stream.set_preset_value
data:
  preset: Movie        # optional, the active preset when left out
  key: brightness      # brightness, gain, curve, min_brightness, saturation, smoothing_color, ...
  value: 60
```

**TV and Hue area** in the panel shows which TV drives which Hue entertainment area, and lets an administrator change it; two TVs can swap their areas. **Add TV** there opens the setup for another one: choose the TV, enter its PIN and pick its area. The link button is not needed for a bridge that is already linked.

With more than one TV, choose which one the panel controls at the top of the page. The actions are for all TVs unless you fill in the *TV* field (`config_entry_id`).

Changing presets (and importing them) needs an administrator; starting, stopping and switching presets does not.

### Pause reaction

Open **Pause reaction** in the panel and choose the media players that you watch on this TV, such as an Apple TV, Kodi or Plex. While one of them
is paused, the lights do what you choose there, and they go back when it plays again:

- **Colors of the screen:** they keep the colors of the picture, but all get the *Brightness* set there, so a dark scene gets
  brighter. Where the picture is black, the light is a warm white. *Saturation* sets how strong the colors are.
- **White light:** from warm (2000 K) to cool (6500 K), with its own brightness. Each light shows the closest white it can.
- **A color of your choice:** picked from a palette, with its own brightness.
- **Colors from before the sync:** they look as they did when the sync started; lights that were off go off. The sync itself keeps running. Hue colors
  can differ a little from the exact ones, and a gradient light shows a single color. Non-Hue lights go back to their exact earlier state.

Good to know:

- The TV does not know that a box on HDMI is paused, so this only works for players that Home Assistant can see and that report `paused`.
  The panel lists those that may and that can be reached now. To try one, pause it: the panel should say *paused now*.
- When one chosen player is paused and another one plays, the lights stay as usual. A Philips TV added over ADB (*Android Debug Bridge*)
  only counts while an app of the TV itself is open: while it shows an HDMI input, it cannot tell whether the film is paused.
- With the TV source sensor (ADB), a player that stays paused while you go to another input no longer counts, until it plays again.

### When the TV gets another IP address

After half a minute without an answer, the integration looks for the TV on the network (mDNS) and again every minute until it answers. It takes over
the new address only from a TV that accepts the pairing made at setup. TVs without a PIN and TVs in another network than Home Assistant are
not found this way; change their address with *Reconfigure*. A fixed address in your router avoids all this.

### Live colors for custom cards

<img src="https://raw.githubusercontent.com/MadDinu93/ambilight-tv-hue-sync/main/docs/images/live-colors.webp" width="760" alt="Animation: a 3D living room where the glow behind the TV and three lamps change color together, with the RGB values next to each lamp">

*Illustration of what a custom card can show with the live colors: the TV's glow and the color of each lamp. The card is not part of the integration.*

The integration gives dashboards the colors in two ways:

| | What you get | How often | Good for |
|---|---|---|---|
| **TV color** sensor | the average color of the TV: `#rrggbb`, and the `rgb_color` attribute | at most every 10 seconds | normal cards and automations |
| `ambilight_hue_stream/colors` WebSocket command | the color of each Hue light, and the colors along the edges of the TV | up to 5 times per second | your own custom cards |

While the stream runs, Home Assistant keeps showing the colors the Hue lights had before it. If you write your own dashboard card, it can subscribe to the real ones:

```js
const stop = await hass.connection.subscribeMessage(
  (colors) => console.log(colors),
  { type: "ambilight_hue_stream/colors" },
);
```

A message arrives at once, and then at most 5 times per second, only when something changed:

```json
{
  "running": true,
  "lights": [{ "name": "Left lamp", "rgb": [0.5, 0.2, 0.0] }],
  "tv": { "left": [[12, 40, 90]], "top": [[12, 40, 90]], "right": [[12, 40, 90]] }
}
```

- `lights`: the name of each Hue light in the Hue app and its RGB from 0 to 1, with the brightness applied. Empty while the stream is stopped.
- `tv`: the RGB values from 0 to 255 that the TV measures along each side, or `null` while the TV does not answer. They are also sent without the stream, but change only about once per second then.

With more than one TV, add `entry_id`. The *TV color* sensor changes less often to keep the database small.

### Optional: automatic start and stop, a preset per input

Both are off until you turn them on; without them you start and stop the sync yourself.
Open **Automatic start** in the panel, or the integration in **Settings → Devices & services** and choose **Configure** (the same options):

- *Start and stop automatically*: **Off** (default), **when the TV is on** (stop on standby), or **when the TV shows an HDMI input** (needs the TV source sensor over ADB).
  It acts when the TV or the input *changes*, so a sync you stopped by hand stays stopped until then. If an automatic start cannot reach the bridge, it is tried again.
- *Preset for HDMI 1 to 4, apps and other inputs*: the preset that is activated when the TV switches to that input.

An input counts once the TV stays on it: 2 seconds, or 15 seconds when it leaves HDMI for an app or another input. Opening the TV's home screen or menu for a moment therefore changes nothing.

### When the TV or the bridge has a new address, or stops accepting the integration

- **Reconfigure** (on the integration's menu) changes the TV and bridge IP addresses, the entertainment area (your presets are kept) and whether the TV source sensor (ADB) is used. Both addresses are checked first. If the bridge shows another certificate than the saved one, you are asked to confirm it.
- If the pairing with the TV, the Hue key, or the bridge's certificate stops being accepted, Home Assistant offers a repair that renews just that part.
- **Download diagnostics** (same menu) gives a report for bug reports; addresses, keys and passwords are removed from it.

## How it compares

Numbers marked as measured come from the author's own setup: a 2024 Philips Google TV on Ethernet, a Hue Bridge v2 and 6 lights.
Where I have no figure I could verify, the table says so instead of guessing.

The TV's own Ambilight+Hue is compared the way it is designed to work. Philips' firmware contains a Hue Entertainment streaming client,
so the table assumes that path works. On the tested TV it does not (see the note under the table), but the processing delay I decoded from
its firmware applies either way.

| | Ambilight TV + Hue Sync (this) | The TV's built-in Ambilight+Hue (assuming Entertainment streaming) | REST-based integrations | HDMI capture (HyperHDR / Hyperion) | Hue HDMI Sync Box |
|---|---|---|---|---|---|
| Colours come from | The TV's Ambilight measurement (25 to 40 reads/s) | The TV's own algorithm | The TV's Ambilight data | A capture card on the HDMI signal | The HDMI signal passing through the box |
| How lights are driven | Hue Entertainment (UDP), 50 Hz | Hue Entertainment; on the tested TV it falls back to one REST command per light† | One REST command per light | Hue Entertainment | Hue Entertainment |
| Update rate | About 50 frames/s to all lights, timed to the TV's answers | Streaming: not measured. REST fallback on the tested TV: about 5 commands/s in total† | About 10 commands/s for the whole bridge | Capture and software dependent | Not measured |
| Lag | About 10 ms network (measured), at most 40 ms sampling and 10 ms until the frame is sent (estimate), then the smoothing you pick: preset time constants range from 40 to 1200 ms. The Native preset applies the same filter as the TV (next column) | The TV's own processing: a temporal filter of about 140 ms when the light gets brighter and about 380 ms when it gets darker (decoded from the firmware, assuming a 50 Hz internal rate), plus the stream transport (not measured) | About 1 to 1.5 s with 6 lights at 3 updates/s (observed with the Ambilight Sync add-on) | Not measured; no published figure found. Includes the grabber's own latency | Not measured; launch material claims no lag, but I found no independent figure |
| Extra hardware | None | None | None | Capture card and HDMI splitter | The box itself |
| Works with other TVs and sources | Philips Ambilight TVs only: Android / Google TV, others experimental | Philips Ambilight TVs only | Philips Ambilight TVs only | Any HDMI source | Any HDMI source |
| HDR / copy protection | Not an issue (reads Ambilight data) | Not an issue | Not an issue | Needs tone mapping and an HDCP-free path | Handled by the box |

† On the tested firmware the TV's Entertainment client is switched off and out of date (the Ambilight+Hue menu entry is hidden and the
streaming call in the firmware is a stub), so the TV falls back to REST: about 5 commands per second in total, about 0.8 per light per
second, Hue transitions of 0.5 to 1.8 s, and about 1 s or more of lag was observed. Other models or newer firmware may stream properly,
in which case the processing delay above is what remains.

This integration's **Native** preset reproduces the TV's processing (zones, gain and the temporal filter). Its *native delay* slider adds the
lag of the REST fallback: 0 % is the processing alone, 100 % is what the tested TV does.

A post on the openHAB community forum, attributed to Philips, recommends staying at about 10 REST commands per second to the lights
([discussion](https://community.openhab.org/t/hue-lights-misbehaving/59156/9)); I could not verify the original document, but it matches why
REST-based approaches queue up with several lights. The bridge-to-light radio hop adds some delay to every approach and was not measured here.

## How it works

- The TV's JointSpace endpoint `/6/ambilight/measured` returns the colours at the screen edge (a ring of 21 pixels on the tested TV).
  It is polled at about 25 Hz; the raw values are low (often 10–25 % of full scale), hence the gain.
- Each light's colour is computed from that ring, smoothed, tone-mapped and sent as an Entertainment frame (50 Hz) to the bridge.
- The Native preset and the TV filter come from analysing the behaviour of one TV firmware (its zones, gain and temporal filter),
  validated against recordings of that TV. They reproduce measured behaviour; no Philips code or binaries are included.

## Security notes

- The Hue bridge's certificate is saved when the integration is set up (trust on first use) and every request to the bridge has to present the same one;
  integrations added before this was introduced pin the certificate the bridge shows the first time they start. After a bridge firmware update or reset the certificate can change; Home Assistant then asks you to confirm it.
- The TV uses a self-signed certificate and its pairing is not pinned.
- The sidebar panel is open to every Home Assistant user to start, stop and switch presets; changing or importing presets needs an administrator.

## Known limitations

- Only two TV models (one with Google TV, one with Android TV) are confirmed so far. Titan OS and older Philips TVs are experimental (see *Requirements*).
- The *TV Ambilight Style* preset reads the TV's settings menu by node id, which can differ between firmware versions; if it cannot be read the integration falls back to *Standard*.
- The *TV zones* layout assumes the 3 / 7 / 3 / 8 pixel ring of the tested TV; on a differently sized ring it falls back to the nearest zone on the light's side.
- On this firmware the TV's own Ambilight output is not exposed, so the style presets emulate it instead of copying it.
- With two TVs on one Hue bridge, expect only one of them to sync at a time: a bridge is reported to stream to a single entertainment area at once. Not tested here; separate bridges avoid it.
- A slow or unstable connection to the TV adds delay to the lights (see *Network and delay*); a TV that is short on memory can also answer slowly. The stream stops if the TV does not answer for 15 seconds.

## Development

```
pip install -r requirements_test.txt            # Home Assistant 2025.1, Python 3.12
# or: pip install -r requirements_test_current.txt   # the current Home Assistant, Python 3.14
pytest
node --test tests/panel.test.mjs
```

The tests run in a real Home Assistant core with a fake TV and bridge, so no devices are needed.

The panel's texts are in English in `frontend/panel.js`; `frontend/lang/<language>.json` maps each of them to another language. A test checks that none is missing.

## Thanks

- [@TjoekHK](https://github.com/TjoekHK): found and fixed the Hue Bridge Pro detection ([#1](https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/1))

## License

GNU General Public License v3.0, see [LICENSE](LICENSE).

Copyright (C) 2026 MadDinu93. This program is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, version 3. It is distributed in the hope that
it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the GNU General Public License for more details.
