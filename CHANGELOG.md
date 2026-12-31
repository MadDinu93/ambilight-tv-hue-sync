# Changelog

## 0.14.0b1

**A test version for Titan OS TVs whose lights do not follow the picture ([#8](https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/8)).** If your lights follow the TV well, stay on 0.13.1.

Restart Home Assistant after updating, then reload the browser page. Your settings and the pairing stay.

- **Test the TV's color sources**, next to *Create the report*: tries every known way to read the colors (each list, older versions of the interface, HTTP, without the pairing, asking less often) and tells real colors from random values. Stop the sync first and play a colorful video; it takes about 2 minutes. It only reads, and changes nothing on the TV. The result has a few raw color values, but no passwords, addresses or names.
- **Show the colors and read them**, below that result: the integration shows five plain colors on the TV through a Google Cast or DLNA player and notes the TV's raw answers for each. That tells whether the values are scrambled colors that follow a rule. Without such a player, the colors can be shown and noted by hand.
- **Random values are recognized** in the report and at the end of the setup, instead of being called colors.
- **A single refused request** (HTTP 401) no longer asks for a new pairing. Only several in a row over 10 seconds do.

## 0.13.1

Restart Home Assistant after updating, then reload the browser page.

### Fixed: the model of the TV was not found

- Many TVs tell their model only in encrypted form. The setup, the report and *Does the sync work well on your TV?* now read it, so it no longer has to be typed.

### New in 0.13.0, if you come from an older version

- **Pause reaction:** the lights can get brighter, turn white or a color you pick, or go back to their earlier colors while a film is paused.
- **The TV is found again** when its IP address changes.
- **Quicker lights:** new colors are sent right away, and a quick Google TV or Android TV is read about 40 times a second.
- **Dark scenes:** with *Ambilight on dark content* on, dimmed lights no longer go out, and they flicker less in a still picture.
- **Non-Hue lights:** smoother with *Small steps*, and their settings count for all presets.
- **Does it work on your TV?** The panel asks once. Confirmed so far: OLED909 and OLED806.

All details are in the [notes of 0.13.0](https://github.com/MadDinu93/ambilight-tv-hue-sync/releases/tag/v0.13.0).

## 0.13.0

Restart Home Assistant after updating, then reload the browser page.

**Does it work on your TV?** Confirmed so far: OLED909 and OLED806. Please [tell me your model](https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/2).

### New: the TV is found again when its IP address changes

- When the TV has not answered for half a minute, the integration looks for it on the network, and again every minute until it answers. It saves the new address and connects again by itself. A TV is only accepted when it knows the pairing made at setup, so another Philips TV is never used by mistake. A sync that was started by hand has to be started again.
- This needs a TV that was paired with a PIN and that can be found by mDNS (the same network as Home Assistant). In other cases, use *Reconfigure* as before.

### New: the lights can react to a pause

- *Pause reaction* in the panel: choose which media players of Home Assistant to follow, and what the lights do while one of them is paused: keep the colors of the screen at a brightness and saturation of your choice (dark scenes get brighter), show a warm or cool white or a color you pick, or go back to the colors from before the sync. Off until you choose a player. The panel lists the players that can tell that they are paused; a box that is not in Home Assistant cannot be followed.

### New: the panel asks once whether the sync works on your TV

- The panel asks whether the sync works well on your TV. *Yes* shows the model, system and version that you can send on GitHub, *Not really* opens the report about your TV. Nothing is sent by itself, and the question goes away for good once you answer or close it.

### Improved: Ambilight on dark content

- With *Low*, *Medium* or *High*, no light is dimmed below what it can show, so that it does not go out on dark scenes. The lowest level of each Hue light is read from the bridge; other lights stay just above the level at which they are switched off. This matters most with a low *Max brightness*. *Off* still turns the lights off.
- With *Off*, a Hue light now gets either black or a level it can show, nothing in between, and does not blink around that level. Colors too dark for a lamp could make it go out and flash blue or green when it came back.

### Fixed: dimmed lights that flicker slightly in a still picture

- The TV's colors go up and down by the smallest step even when the picture does not move. These changes are now ignored, because some Hue lights flicker slightly with every change when they are dimmed.

### Improved: quicker lights

- New colors of the TV are sent to the Hue bridge right away instead of with the next regular frame: about 5 ms sooner on average, and 10 ms in the slowest cases (measured with a simulated TV). The bridge does not get more frames than before.
- A Google TV or Android TV that answers quickly is read about 40 times a second instead of 25, because it can have about 48 new colors a second (measured on a 55OLED909). It starts with 25, and goes back to that for some minutes when the TV answers slowly or not at all. Titan OS and other experimental TVs are read as before.

### Improved: smoother non-Hue lights

- New option *Small steps* for each non-Hue color light: changes that are hardly visible are sent too, instead of only steps of about 7 % or more. *Auto* does this for ESPHome lights only, because many Zigbee lights flicker with it. Try *Yes* for another fast light, such as WLED (not tested).
- An ESPHome light that has an effect called *Smooth* now uses it during the sync by itself.

### Changed: settings of a non-Hue light count for all presets

- Hz, fade, smoothing and the other settings of a non-Hue light (also those found by *Auto-configure*) are now saved for every preset that has the light, not only for the one being edited. Adding the light to another preset fills them in. Which lights a preset has, and their positions, stay separate for each preset. Presets that differ now stay as they are until you change the light's settings.

### Improved: what the presets do

- The panel now says in a sentence what each built-in preset is for. *TV Ambilight Style* explains that its look is chosen in the Ambilight menu of the TV, and shows which style the TV uses now.

### Fixed: "TV stopped answering" after the TV was switched off

- The panel now says that the TV is off or cannot be reached, not as an error, and the message goes away when the TV is back. The sync status sensor shows *stopped* instead of *error* then.

### Fixed: old numbers while the sync is stopped

- The reads per second and the answer time in the panel are shown only while the sync runs. They stayed there from the last time.

### Changed: order of the presets

- *TV Ambilight Style* is now the first preset in the list, followed by *Native*. The others keep their order.

### Fixed: "Allow USB debugging?" could not be answered any more

- The question on the TV goes away when the input is changed, and it came back only minutes later. The panel now tells that the TV waits for an answer, and *Ask again on the TV* shows the question again at once. The TV does not say who is asking, only the fingerprint of a key; the panel shows that fingerprint too, to compare. This is about the TV source sensor (ADB) only.

## 0.12.0

Restart Home Assistant after updating, then reload the browser page.

### New: experimental support for Titan OS and older Philips TVs

Google TV / Android TV works as before. None of this could be tried on a real Titan OS or older TV yet, so **reports are very welcome**, also when everything works.

- **The setup finds out by itself how a TV can be asked for its colors**: the way of a Google TV first, then the older versions of the interface. TVs that do not use a PIN are set up without one. *Reconfigure* checks it again.
- **The other color list of the TV is used when the usual one stays empty**, as reported for some Titan OS TVs. If both stay empty, the panel says so.
- **Pairing uses the PIN format that Titan OS TVs accept.**
- These TVs are asked slowly at first, and never more than about 10 times a second: some Titan OS TVs are reported to refuse everything after too many requests, until they are unplugged. The panel says so when that happens.
- For these TVs the setup ends with a check of the colors.
- Already using the integration with such a TV? Open *Reconfigure* once and submit it, so that the TV is recognized.

### Improved: older Android TVs

- Some of them (for example 65OLED934) do not tell whether they are switched on, and answer with black in standby. They now count as off after 3 minutes of black, so that *Automatic start* works for them too.
- A TV that is slow to answer is asked less often.

### Improved: the setup tells what is wrong

- Instead of one general message, the setup finds out why it does not get on with a TV and says what to try: nothing answers at the address, another device is there, the TV cannot be used, or the pairing does not work.
- A TV that seems to be the reason can be reported right there: the setup shows a report to copy or to open on GitHub. Nothing is sent by itself.
- After a wrong address was typed, picking a device from the list or emptying the field works; before, the typed address came back and was still used.
- A wrong or unsupported Hue bridge is noticed before you type the PIN of the TV.
- If the bridge has no entertainment area yet, you can create one and go on, instead of starting over.
- *Reconfigure* and pairing with the TV again explain problems in the same way.
- The report of the setup contains where it stopped, the TV's model and system, what it answered to each request, and the versions of the integration and Home Assistant. It contains no passwords, PIN, keys, IP addresses, serial numbers or names.

### New: a report about your TV

- *Report about your TV* in the panel checks the colors of the TV and collects what helps to find out why something does not work. You can copy it or open it as a new issue on GitHub; nothing is sent by itself.
- The report contains the TV's model and system, its Ambilight mode, its colors and speed, a connection test, the settings and last error of the sync, the number of lights, the bridge model, and the versions of the integration and Home Assistant. It contains no passwords, PIN, keys, IP addresses, serial numbers, or names of your TV, lights or bridge.

### Improved: TV Ambilight Style

- *Native delay* can now be set for this mode too, under *Advanced settings*. A delay that was set before switching a preset to this mode was still used, but not shown.

### Fixed

- After a wrong PIN, some TVs keep showing the same one and refuse a new pairing. The PIN can now simply be entered again; before, the setup got stuck.
- An error in the log of Home Assistant when the panel was opened after an update without reloading the page.

## 0.11.1

Restart Home Assistant after updating, then reload the browser page.

The integration itself works the same as 0.11.0.

- **New description**: current pictures, more than one TV, Hue Bridge Pro, and how to use the live colors in dashboards.
- **Installed from a zip file** that comes with each release, so that the number of downloads can be shown.

### New in 0.11.0, if you update from an older version

- The panel speaks Romanian, German, Dutch, French and Spanish, besides English.
- *TV and Hue area* in the panel: see and change which TV drives which Hue entertainment area. Presets are kept.
- More than one TV: add them with *Add TV* in the panel and choose there which one it controls.
- *Reconfigure* can change the entertainment area and switch the TV source sensor (ADB) on or off.
- Automatic start reacts quicker, and a short look at the TV's home screen no longer stops the sync or changes the preset.
- The *TV color* sensor changes at most every 10 seconds, to keep the database small.
- Fixes for the Hue Bridge Pro, and for lights added to or removed from the entertainment area while the sync runs.

All details, also of earlier versions, are in the [changelog](https://github.com/MadDinu93/ambilight-tv-hue-sync/blob/main/CHANGELOG.md).

## 0.11.0

Restart Home Assistant after updating.

### New

- **The panel speaks your language**: Romanian, German, Dutch, French and Spanish, besides English. It follows the language of your Home Assistant profile.
- **TV and Hue area in the panel**: see which TV drives which Hue entertainment area and change it there, or swap the areas of two TVs. Presets are kept.
- **Adding another TV is simpler**: *Add TV* in the panel opens the setup, a Hue bridge that is already linked needs no button press, and areas that another TV uses are marked.
- **More than one TV**: the panel lets you choose which TV it controls, and the actions have an optional *TV* field. Without it they are for all TVs, as before; a preset that only one TV has no longer makes the action fail.
- **Reconfigure** can now also choose another entertainment area, without losing your presets, and switch the TV source sensor (ADB) on or off.

### Changed

- The **device** is named after its entertainment area, so that the devices of two TVs can be told apart. Entity ids that already exist, and a device name you chose yourself, stay as they are.
- **Automatic start is quicker**: while it is on, a TV that was off is looked for every few seconds instead of up to every 15.
- **A short look at the TV's home screen or menu no longer stops the sync or changes the preset.** With *Only on HDMI inputs* or a preset per input, the TV now has to stay on an app or another input for 15 seconds after leaving HDMI. Going to an HDMI input counts after 2 seconds.
- The **TV color** sensor changes at most every 10 seconds, because every change was stored in the database. Dashboards that need live colors can use the WebSocket command from 0.10.5.

### Fixed

- **Lights added to or removed from the entertainment area while the sync runs** no longer swap colors until it is restarted.
- An entertainment area that was deleted in the Hue app is now reported as such, instead of "list index out of range". Linking the bridge again also asks for another area if the old one is gone.
- Names of the Hue lights that could not be read once are read again, so they no longer stay missing in the panel and in live color cards.
- Deleting the integration also deletes its saved presets.
- **Hue Bridge Pro**: *Reconfigure* no longer says "No compatible Hue bridge answers at this address", and the setup lists the bridge. It only answers over HTTPS, which the check did not expect. Thanks to @TjoekHK for the report and the tested fix (#1).

## 0.10.5

Restart Home Assistant after updating.

### New

- **Live colors for dashboards**: custom cards can now follow the colors the Hue lights and the edges of the TV show during the sync, which Home Assistant itself does not see. They are sent by the read-only WebSocket command `ambilight_hue_stream/colors`, described in the README under *Live colors for custom cards*. Nothing changes if you do not use it.

## 0.10.4

Restart Home Assistant after updating.

### New

- **Automatic start in the panel**: start and stop with the TV or on HDMI inputs, and a preset per input, can now be set in the panel too. They are the same options as under *Configure* on the integration.

### Fixed

- Choosing another preset for an input no longer restarts a sync that you stopped yourself.

## 0.10.3

Restart Home Assistant after updating.

### Fixed

- **TV zones chosen per Hue light stay with that light** when lights are added to or removed from the entertainment area. Before, they could move to another light, which then followed the wrong part of the screen. If you added or removed lights earlier, check the zones once under *TV zone per Hue light*.

### Improved

- The panel shows the names of the Hue lights, not only their numbers.
- The Native preset starts with *Saturation* at 1.0 again (0.55 in 0.10.2), for vivid colors. Lower it if you want them closer to the LEDs behind the TV. Presets you already have keep their value.

## 0.10.2

Restart Home Assistant after updating.

### Fixed

- **Diagnostics no longer contain the TV's address** (it was part of the entry's unique id) or addresses inside error texts. If you shared a diagnostics file before, it may show your TV's local IP address.
- **Non-Hue lights no longer flash back to their own state** whenever a slider is moved during the sync; that now only happens when the lights themselves are changed.
- **Lights are put back when Home Assistant stops or restarts** during the sync.
- Starting or stopping from the panel, or activating the preset being edited, no longer discards unsaved lights and sliders.
- The panel takes over changes made elsewhere (for example by an automation) instead of overwriting them, and keeps working after the integration reloads.
- The automatic stop also works for TVs that keep answering in standby.
- A minimum brightness above the maximum no longer makes bright scenes darker than dark ones.
- With two TVs set up, each one restores its own non-Hue lights.
- Presets always have different names; a duplicate becomes "Movie (2)". Before, the preset selector could only reach the first one.
- An unexpected answer from the TV no longer ends the sync or the automatic start.
- When the bridge refuses a start because another app is streaming, that app's session is no longer stopped.
- Setup: after a wrong PIN the TV shows a new one, and a bridge that does not answer no longer loses the TV pairing.
- Setup: the "press the link button" picture is part of the message now, so it no longer shows up as a broken image.
- Setup: waiting for the link button no longer holds up a shutdown of Home Assistant.
- A failed delete no longer makes later slider changes create new presets.

### Improved

- The Native preset starts with *Native delay* at 0 % instead of 100 %, so the lights follow the picture right away, and *Saturation* at 0.55 instead of 1.0, closer to the colors of the LEDs behind the TV. Presets you already have keep their values.
- Placing a non-Hue light: *Left ↔ Right* and *Low ↔ High* sliders and a description such as "Upper part, left side" replace the X and Z numbers. Saved positions stay the same.
- An automatic start that does not reach the bridge is tried again, and a start survives a lost packet.
- Plain on/off lights no longer switch back and forth when a scene hovers around the threshold: they have separate on and off levels, and at least 3 seconds between switches.
- *Reconfigure* asks for confirmation when the Hue bridge's new address shows another certificate.
- Auto-configure measures more precisely.
- Less traffic: light positions are only read while the sync runs or the panel is open, and the panel is not redrawn every second.

### Changed

- An entertainment area can only be set up once (before: once per TV address). Existing entries keep working.

## 0.10.1

### Improved

- **Setup continues by itself when you press the link button on the Hue bridge**: there is no need to submit within 30 seconds any more, and a picture shows which button to press. The same goes for linking the bridge again in a repair.

## 0.10.0

This release includes everything since 0.5.7. Restart Home Assistant after updating.

### New

- **Panel redesigned for phones**: presets are chosen from a list, with New, Duplicate, Save, Export and Delete. Light positions and non-Hue lights have their own section with a Save button, and you are warned before losing unsaved changes.
- **Optional automatic start and stop** (off by default): in *Configure* you can choose to start the sync when the TV turns on, or only when it shows an HDMI input. If you leave it off, you start and stop the sync yourself, as before.
- **Optional preset per input** (not set by default): choose which preset is activated when the TV switches to an input.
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
