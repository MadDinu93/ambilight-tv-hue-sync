// Ambilight TV + Hue Sync sidebar panel (vanilla web component, no build step).
const D = "ambilight_hue_stream";

const TUNABLES = [
  { key: "brightness", label: "Max brightness", min: 5, max: 100, step: 1, unit: "%",
    hint: "Ceiling for the lights. How bright typical scenes get is set by Gain and Curve." },
  { key: "gain", label: "Gain", min: 1, max: 4, step: 0.1, unit: "×", adv: true,
    hint: "Boosts the colors measured by the TV (they are usually only 10–25% of full scale)." },
  { key: "curve", label: "Curve", min: 0.4, max: 1, step: 0.05, unit: "", adv: true,
    hint: "1 = linear. Lower values lift dark scenes more than bright ones." },
  { key: "min_brightness", label: "Min brightness", min: 0, max: 30, step: 1, unit: "%", adv: true,
    hint: "Lowest level the lights use on lit scenes. Very dark scenes follow Ambilight on dark content above." },
  { key: "saturation", label: "Saturation", min: 0.5, max: 2, step: 0.05, unit: "×",
    hint: "Above 1 makes colors more vivid, below 1 more pastel." },
  { key: "smoothing_color", label: "Color smoothing", min: 0, max: 1500, step: 10, unit: "ms", when: (d) => d.smoothing_mode !== "native" || d.source === "tv_style",
    hint: "Time to follow a change of hue. Lower = snappier, higher = calmer." },
  { key: "smoothing_brightness", label: "Brightness smoothing", min: 0, max: 2000, step: 10, unit: "ms", when: (d) => d.smoothing_mode !== "native" || d.source === "tv_style",
    hint: "Time to follow a change of brightness. Higher hides flicker and jumps." },
  { key: "spread", label: "Spread", min: 0.2, max: 2, step: 0.05, unit: "", adv: true, when: (d) => d.zone_mode === "smooth",
    hint: "How much of the screen edge each light samples around its position." },
  { key: "zone_count", label: "Zones averaged", min: 1, max: 8, step: 1, unit: "", adv: true, when: (d) => d.zone_mode === "some",
    hint: "How many edge zones, counted outward from the nearest one along the side, each light averages." },
  { key: "native_delay", label: "Native delay", min: 0, max: 100, step: 5, unit: "%", adv: true,
    hint: "Emulates the lag of the TV's own Ambilight+Hue (slow Hue transitions, one light updated at a time). 0 % = as fast as possible, 100 % = like the TV." },
];

// Tunables that still apply when a preset follows the TV's own Ambilight style.
const TV_STYLE_KEYS = ["brightness", "min_brightness", "native_delay"];

// What the presets that come with the integration are for. Not shown once such a preset has another name.
const ABOUT = {
  native: ["Native", "Imitates the TV's own Ambilight+Hue: the same zones and the same kind of transitions."],
  movie: ["Movie", "Calm changes, for films."],
  movie_intensive: ["Movie Intensive", "Stronger colors and quicker changes, for action films."],
  game: ["Game", "Quick reactions, for games."],
  game_intensive: ["Game Intensive", "The quickest reactions and the strongest colors."],
  relax: ["Relax", "Slow, soft and dimmed, for the background."],
};
const SOURCES = [
  { value: "video", label: "Custom (from video)", hint: "Colors come from the screen edges and are shaped by the sliders below." },
  { value: "tv_style", label: "TV Ambilight Style", hint: "Follows the Ambilight style chosen on the TV (Standard, Cinema, Sports, Game), its Ambilight brightness and saturation, and turns off when the TV's Ambilight is off. Only min/max brightness and an optional delay are set here. Music (audio) styles fall back to Standard; a fixed color shows as warm white." },
];
const ZONE_MODES = [
  { value: "smooth", label: "Smooth (around the light)", hint: "Each light blends the screen edge around its position (the Spread slider sets how wide)." },
  { value: "nearest", label: "Nearest zone on its side", hint: "Each light follows only the single edge zone closest to it on the nearest side of the screen." },
  { value: "some", label: "Average of several zones on its side", hint: "Each light averages the zones nearest to it along its side of the screen (set how many below)." },
  { value: "side", label: "Average of the whole side", hint: "Each light follows the average colour of its entire side of the screen (left, right, top or bottom)." },
  { value: "native", label: "TV zones (like the TV's own Ambilight+Hue)", hint: "Uses the TV's 10 edge zones. By default each light takes the zone closest to its position; you can choose the zone per light below." },
];
// The TV's own 10 zones: ring indices of the 3/7/3/8 pixel ring (see zones.py), used for the default zone per light.
const NATIVE_ZONES = { 0: [18, 19, 20], 1: [0, 1], 2: [2], 3: [3, 4], 4: [5, 6, 7], 5: [8, 9], 6: [10], 7: [11, 12], 8: [13, 14, 15], 9: [15, 16, 17, 18] };
const NATIVE_ZONE_NAMES = ["Bottom left", "Left lower", "Left upper", "Top left", "Top middle", "Top right", "Right upper", "Right lower", "Bottom right", "Bottom middle"];
const ringPos = (() => {
  const out = [];
  for (const [side, n] of [["left", 3], ["top", 7], ["right", 3], ["bottom", 8]]) {
    for (let i = 0; i < n; i++) {
      const f = (2 * i + 1) / n;
      out.push({ left: [-1, -1 + f], top: [-1 + f, 1], right: [1, 1 - f], bottom: [1 - f, -1] }[side]);
    }
  }
  return out;
})();
const zoneCenter = (k) => { const ix = NATIVE_ZONES[k]; return [ix.reduce((a, i) => a + ringPos[i][0], 0) / ix.length, ix.reduce((a, i) => a + ringPos[i][1], 0) / ix.length]; };
const defaultZone = (x, z) => Object.keys(NATIVE_ZONES).map(Number).sort((a, b) => {
  const [ax, az] = zoneCenter(a), [bx, bz] = zoneCenter(b);
  return (ax - x) ** 2 + (az - z) ** 2 - ((bx - x) ** 2 + (bz - z) ** 2);
})[0];
const PLACES_Z = ["Below the TV", "Lower part", "Middle height", "Upper part", "Above the TV"];
const PLACES_X = ["left of the TV", "left side", "center", "right side", "right of the TV"];
// A position in words, as seen from the sofa. The screen's edges are at -1 and 1.
const placeName = (x, z) => {
  const step = (v) => (v < -1.05 ? 0 : v < -0.33 ? 1 : v <= 0.33 ? 2 : v <= 1.05 ? 3 : 4);
  return `${tr(PLACES_Z[step(z)])}, ${tr(PLACES_X[step(x)])}`;
};
const PAUSE_MODES = [
  { value: "dim", label: "Colors of the screen", hint: "The lights keep the colors of the picture, with the brightness and saturation below." },
  { value: "white", label: "White light" },
  { value: "color", label: "A color of your choice" },
  { value: "before", label: "Colors from before the sync", hint: "The lights look as they did when the sync started, so lights that were off go off." },
];
const AUTO_MODES = [
  { value: "off", label: "Off (start and stop yourself)", short: "Off" },
  { value: "tv_on", label: "When the TV turns on", short: "With the TV", hint: "Starts with any input or app, and stops when the TV goes to standby. If you stop it yourself, it stays stopped until the TV has been off." },
  { value: "hdmi", label: "Only on HDMI inputs", short: "On HDMI inputs", hint: "Stops on standby, and when the TV stays on an app or another input for about 15 seconds. If you stop it yourself, it stays stopped until the TV leaves HDMI or has been off." },
];
const TV_INPUTS = { hdmi1: "HDMI 1", hdmi2: "HDMI 2", hdmi3: "HDMI 3", hdmi4: "HDMI 4", app: "Apps (Google TV, streaming)", other: "Other inputs (TV tuner)" };
const lightName = (c) => (c.name ? `${c.id} · ${c.name}` : tr("Light {id}", { id: c.id }));
const SMOOTHING_MODES = [
  { value: "standard", label: "Standard (sliders below)", hint: "Colour and brightness smoothing follow the two sliders below." },
  { value: "native", label: "TV filter (experimental)", hint: "Uses the TV's own temporal filter (gamma, a filter in luminance/colour space, then a square root): brightness reacts quickly when a scene gets brighter (~0.15 s) and fades slowly when it gets darker (~0.4 s); colour settles in ~0.15 s. The smoothing sliders are ignored; Gain is also used by the filter." },
];
const RATING = {
  excellent: { title: "Excellent.", text: "The network adds almost no delay." },
  good: { title: "Good.", text: "Only a small delay, rarely noticeable." },
  fair: { title: "Fair.", text: "Some delay and jitter; the lights may lag behind fast scenes. A wired connection would help." },
  poor: { title: "Poor.", text: "Expect noticeable lag and stutter. Connect the TV with an Ethernet cable if you can." },
  unreachable: { title: "No answer.", text: "The TV did not answer the Ambilight request." },
};
const COLOR_CHECK = {
  measured: { mark: "good", title: "Colors arrive.", text: "The TV gives the colors of the picture." },
  processed: { mark: "good", title: "Colors arrive.", text: "This TV only gives the colors of its own Ambilight, so its Ambilight style also changes the lights." },
  black: { mark: "fair", title: "No color.", text: "The TV answers, but everything is black. Put a colorful picture on the TV, make sure Ambilight is on and run the test again." },
  noise: { mark: "poor", title: "Random values.", text: "The TV sends random numbers instead of the colors of the picture, so the lights cannot follow it." },
  none: { mark: "poor", title: "No colors.", text: "The TV did not give its Ambilight colors." },
};
const PLAIN_COLORS = [
  { value: "black", label: "Black" },
  { value: "white", label: "White" },
  { value: "red", label: "Red" },
  { value: "green", label: "Green" },
  { value: "blue", label: "Blue" },
];
const ISSUES = "https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/new";
const SMOOTHING_LEVELS = [
  { value: "auto", label: "Auto" },
  { value: "fast", label: "Fast" },
  { value: "normal", label: "Normal" },
  { value: "slow", label: "Slow" },
];
const SEPARATE_MODES = [
  { value: "auto", label: "Auto" },
  { value: "on", label: "Yes" },
  { value: "off", label: "No" },
];
const DARK_CONTENT = [
  { value: "off", label: "Off" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
];

// The texts in this file are English; lang/<language>.json maps them to another language. A text that is missing there
// stays English. {name} in a text is replaced by vars.name.
let texts = {};
const tr = (s, vars = {}) => (texts[s] ?? s).replace(/\{(\w+)\}/g, (all, k) => vars[k] ?? all);
const LANGUAGES = ["de", "es", "fr", "nl", "ro"];
async function loadTexts(language) {
  const lang = String(language || "en").split("-")[0].toLowerCase();
  if (!LANGUAGES.includes(lang)) return {};
  try {
    const r = await fetch(`/${D}_static/lang/${lang}.json`, { cache: "no-cache" });
    return r.ok ? await r.json() : {};
  } catch { return {}; }
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

class AmbilightHuePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._state = null;
    this._editId = null;
    this._draft = null;
    this._selLight = 0;
    this._saveTimer = null;
    this._advOpen = false; // "Advanced settings" stays closed unless the user opens it
    this._lightsOpen = false;
    this._detect = {}; // per light entity: result / progress of the "Detect best Hz" test
    this._extras = []; // working copy of the preset's non-Hue lights; only written by its own Save button
    this._built = false;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._init();
    else if (this._lang !== undefined && hass.language !== this._lang) this._setLanguage();
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = hass;
    if (!first && this._built) this._renderPausePlayers(); // shows whether they play or are paused now
  }
  set narrow(v) { this._narrow = v; const mb = this.shadowRoot?.querySelector("ha-menu-button"); if (mb) mb.narrow = v; }

  _msg(type, extra = {}) {
    return this._hass.connection.sendMessagePromise({ type: `${D}/${type}`, entry_id: this._entryId, ...extra });
  }

  async _setLanguage() {
    const lang = this._lang = this._hass.language;
    const loaded = await loadTexts(lang);
    if (lang !== this._lang) return; // changed again meanwhile
    texts = loaded;
    if (this._draft) this._render();
  }

  // The TV chosen last in this browser, if it is still there; otherwise the first one.
  async _getState() {
    let saved = null;
    try { saved = localStorage.getItem(`${D}_entry`); } catch { /* storage is blocked */ }
    this._entryId = this._entryId || saved || undefined;
    try { return await this._msg("get"); } catch (e) {
      if (!this._entryId || e.code !== "not_found") throw e;
      this._entryId = undefined;
      return await this._msg("get");
    }
  }

  // Which TV drives which entertainment area; only an administrator may see and change it.
  async _loadPairs() {
    try { this._pairs = (await this._msg("pairs")).pairs; } catch { this._pairs = null; }
    this._renderPairs(); this._renderEntries();
  }

  // Home Assistant's own dialog for adding this integration: every TV is an entry of its own.
  async _addTv() {
    if (!this._confirmDiscard()) return;
    await this._flush();
    history.pushState(null, "", `/config/integrations/dashboard/add?domain=${D}`);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  _tvName(p) {
    const twins = this._pairs.filter((o) => o.tv === p.tv).length > 1;
    return !p.tv ? p.host : twins ? `${p.tv} (${p.host})` : p.tv;
  }

  async _setArea(entryId, area) {
    const pair = this._pairs.find((p) => p.entry_id === entryId);
    const other = this._pairs.find((p) => p !== pair && p.area === area);
    const name = pair.areas.find((a) => a.id === area)?.name;
    if (other && !confirm(tr("{area} is used by {tv}. Swap the areas of the two TVs?", { area: name, tv: this._tvName(other) }))) { this._renderPairs(); return; }
    this._pairsBusy = true; this._renderPairs();
    try {
      await this._flush();
      const r = await this._msg("set_area", { entry_id: entryId, area, swap: !!other });
      this._pairs = r.pairs;
      this._state = { ...this._state, entries: r.entries };
    } catch (e) { alert(tr("Could not save: {error}", { error: tr(String(e.message || e)) })); }
    this._pairsBusy = false;
    this._renderPairs(); this._renderEntries();
  }

  _renderPairs() {
    const el = this.shadowRoot.getElementById("pairs");
    if (!el) return;
    const all = this._pairs || [];
    this.shadowRoot.getElementById("pairs-fold").hidden = !all.length;
    const areaName = (p) => p.areas.find((a) => a.id === p.area)?.name;
    this.shadowRoot.getElementById("pairs-now").textContent = all.map((p) => `· ${this._tvName(p)} → ${areaName(p) ?? "?"}`).join(" ");
    el.innerHTML = `<div class="muted">${tr("Each TV drives the Hue lights of its own entertainment area. Areas are made in the Hue app.")}</div>
      ${all.map((p) => `<div class="field"><label for="area-${esc(p.entry_id)}">${esc(this._tvName(p))}</label>
        <select id="area-${esc(p.entry_id)}" data-entry="${esc(p.entry_id)}" ${this._pairsBusy || !p.areas.length ? "disabled" : ""}>
          ${areaName(p) ? "" : `<option value="" selected>${p.areas.length ? tr("The area used so far is gone, choose another one") : tr("The Hue bridge does not answer")}</option>`}
          ${p.areas.map((a) => {
            const other = all.find((o) => o !== p && o.area === a.id);
            return `<option value="${esc(a.id)}" ${a.id === p.area ? "selected" : ""}>${esc(a.name)}${other ? ` (${esc(tr("used by {tv}", { tv: this._tvName(other) }))})` : ""}</option>`;
          }).join("")}</select></div>`).join("")}
      <div class="row btns"><button class="ghost" id="addtv">+ ${tr("Add TV")}</button></div>
      <small class="muted">${tr("Switch the TV on first. It shows a PIN to enter; a Hue bridge that is already linked needs no button press.")}</small>`;
    el.querySelector("#addtv").onclick = () => this._addTv();
    el.querySelectorAll("select").forEach((s) => { s.onchange = () => { if (s.value) this._setArea(s.dataset.entry, s.value); }; });
  }

  // Another TV was chosen at the top.
  async _switchEntry(id) {
    if (id === this._entryId) return;
    if (!this._confirmDiscard()) { this._renderEntries(); return; }
    await this._flush();
    if (this._unsub) this._unsub();
    this._unsub = this._editId = this._draft = this._net = this._netErr = this._report = this._reportErr = this._feedback = null;
    this._detect = {};
    this._built = false; // presets of two TVs can have the same id: keep nothing of what was typed
    this._entryId = id;
    try { localStorage.setItem(`${D}_entry`, id); } catch { /* storage is blocked */ }
    await this._init();
  }

  async _init() {
    try {
      if (this._lang !== this._hass.language) await this._setLanguage();
      const state = await this._getState();
      this._entryId = state.entry_id; // everything below is about this TV
      this._apply(state);
      this._unsub = await this._hass.connection.subscribeMessage((ev) => {
        this._onUpdate({ ...this._state, ...ev, lights: this._state?.lights });
      }, { type: `${D}/subscribe`, entry_id: this._entryId });
      this._loadPairs();
    } catch (e) {
      this._built = false;
      this.shadowRoot.innerHTML = `<p style="padding:24px">Ambilight TV + Hue Sync: ${esc(tr(String(e.message || e)))}</p>`;
    }
  }

  disconnectedCallback() { if (this._savePending) this._saveNow(); if (this._unsub) this._unsub(); this._unsub = null; this._hass = null; }

  // `keep`: the same preset stays open, so what was changed here and not saved yet survives.
  _apply(state, keep = false) {
    this._state = state;
    if (keep && this._draft && state.presets[this._editId]) this._merge(state.presets[this._editId]);
    else this._load(state.presets[this._editId] ? this._editId : state.active);
    this._render();
  }

  // Open a preset in the editor.
  _load(id) {
    this._editId = id;
    this._base = structuredClone(this._state.presets[id]); // as last seen on the server
    this._draft = structuredClone(this._base);
    this._extras = structuredClone(this._base.extra_lights);
    this._selLight = 0;
  }

  // Something changed on the server, here or elsewhere (an automation, another browser).
  _onUpdate(state) {
    if (!this._draft || !state.presets[this._editId]) { this._apply(state); return; }
    this._state = state;
    const changed = this._merge(state.presets[this._editId]);
    this._renderStatus();
    this._renderNotes();
    this._renderAuto();
    this._renderPause();
    this._renderPresets();
    this._renderEditorHead();
    if (changed.some((k) => k !== "extra_lights" && k !== "name")) this._renderEditor();
    if (changed.includes("extra_lights")) this._renderLights();
    if (changed.includes("name")) this._renderManage();
  }

  // Take over the settings that changed on the server, except those also changed here. Without this, saving one slider
  // would put everything else back to what it was when the panel was opened. Returns the settings taken over.
  // The draft is updated in place: the controls on the page hold on to it.
  _merge(remote) {
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    const changed = [];
    const lightsClean = same(this._extras, this._draft.extra_lights);
    for (const k of Object.keys(remote)) {
      if (!same(remote[k], this._draft[k]) && same(this._draft[k], this._base[k])) {
        this._draft[k] = structuredClone(remote[k]);
        changed.push(k);
      }
    }
    if (lightsClean && changed.includes("extra_lights")) { this._extras = structuredClone(this._draft.extra_lights); this._selLight = 0; }
    this._base = structuredClone(remote);
    return changed;
  }

  _lightsDirty() { return JSON.stringify(this._extras) !== JSON.stringify(this._draft.extra_lights); }
  _nameDirty() { const n = this.shadowRoot.getElementById("pname"); return !!n && n.value.trim() !== this._draft.name; }
  _confirmDiscard() {
    if (!this._lightsDirty() && !this._nameDirty()) return true;
    return confirm(this._lightsDirty() ? tr("You have unsaved changes to the lights. Discard them?") : tr("You have not saved the new name. Discard it?"));
  }
  // A slider change is saved ~0.3 s later; make sure it lands on the preset it was made on before switching.
  async _flush() { if (this._savePending) await this._saveNow(); }

  // ---------- actions ----------
  async _toggleRun() {
    if (this._runBusy) return;
    this._runBusy = true; this._renderStatus();
    try {
      await this._flush();
      const state = await this._msg("run", { running: !this._state.running });
      this._runBusy = false;
      this._apply(state, true);
    } catch (e) {
      this._runBusy = false; this._renderStatus();
      alert(tr(e.message || String(e)));
    }
  }
  async _activate(id) {
    const same = id === this._editId;
    if (!same && !this._confirmDiscard()) return;
    await this._flush();
    try {
      const state = await this._msg("activate", { preset: id });
      if (!same) this._editId = id;
      this._apply(state, same);
    } catch (e) { alert(tr(e.message || String(e))); }
  }
  async _edit(id) {
    if (id !== this._editId && !this._confirmDiscard()) { this._renderManage(); return; }
    await this._flush();
    this._load(id); this._render();
  }

  // Sliders and selects save themselves a moment after the last change.
  _queueSave() {
    clearTimeout(this._saveTimer);
    this._savePending = true;
    this._saveTimer = setTimeout(() => this._saveNow(), 300);
  }

  _cancelSave() { clearTimeout(this._saveTimer); this._savePending = false; }

  async _saveNow() {
    this._cancelSave();
    const id = this._editId, sent = structuredClone(this._draft);
    try {
      const r = await this._msg("save", { preset_id: id, preset: sent });
      this._state = { ...this._state, presets: r.presets, active: r.active };
      if (id === this._editId && r.presets[id]) this._settle(sent, r.presets[id]);
      this._renderAuto(); this._renderPresets(); this._renderManage(); this._renderEditorHead(); this._renderLightsBar();
      return true;
    } catch (e) {
      alert(tr("Could not save: {error}", { error: tr(String(e.message || e)) }));  // e.g. a user who is not an administrator
      return false;
    }
  }

  // The server may tidy up what it was sent (a name already in use, for example): show what it really saved, unless it
  // was changed again meanwhile.
  _settle(sent, saved) {
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    if (same(this._extras, sent.extra_lights)) this._extras = structuredClone(saved.extra_lights);
    for (const k of Object.keys(saved)) if (same(this._draft[k], sent[k])) this._draft[k] = structuredClone(saved[k]);
    this._base = structuredClone(saved);
  }

  async _saveLights() {
    this._draft.extra_lights = structuredClone(this._extras);
    if (!(await this._saveNow())) this._draft.extra_lights = structuredClone(this._state.presets[this._editId].extra_lights);
    this._renderLightsBar();
  }

  _discardLights() {
    this._extras = structuredClone(this._draft.extra_lights);
    this._selLight = 0;
    this._renderLights();
  }

  async _saveName() {
    const v = this.shadowRoot.getElementById("pname").value.trim();
    if (!v) return;
    const old = this._draft.name;
    this._draft.name = v;
    if (await this._saveNow()) this._renderManage(false);
    else this._draft.name = old;
  }

  async _createPreset(base, label, fresh = false) {
    const name = prompt(label, base);
    if (!name || !name.trim()) return;
    if (!this._confirmDiscard()) return;
    await this._flush();
    const preset = fresh ? { name: name.trim(), source: "video" } : { ...this._draft, extra_lights: structuredClone(this._extras), name: name.trim() };
    const r = await this._msg("save", { preset_id: null, preset });
    this._editId = r.preset_id;
    this._apply(r);
  }
  _newPreset() { return this._createPreset(tr("New preset"), tr("Name of the new preset (starts from the default settings):"), true); }
  _duplicatePreset() { return this._createPreset(tr("{name} copy", { name: this._draft.name }), tr("Name of the copy:")); }

  _download(name, presets) {
    const blob = new Blob([JSON.stringify({ format: "ambilight_hue_stream.presets", version: 1, presets }, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${name}.json`;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  _exportOne() { const p = { ...structuredClone(this._draft), extra_lights: structuredClone(this._extras) }; this._download(p.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "preset", [p]); }
  _exportAll() { this._download("ambilight-hue-presets", Object.values(this._state.presets)); }

  async _import(file) {
    try {
      const data = JSON.parse(await file.text());
      const list = Array.isArray(data) ? data : Array.isArray(data?.presets) ? data.presets : data && typeof data === "object" && data.name ? [data] : null;
      if (!list || !list.length) throw new Error(tr("This file contains no presets."));
      if (!this._confirmDiscard()) return;
      await this._flush();
      const r = await this._msg("import", { presets: list });
      this._editId = r.added[r.added.length - 1];
      this._apply(r);
      alert(tr("Presets imported: {n}.", { n: r.added.length }) + (r.dropped_lights ? ` ${tr("Non-Hue lights left out because they do not exist in this Home Assistant: {n}.", { n: r.dropped_lights })}` : ""));
    } catch (e) {
      alert(tr("Import failed: {error}", { error: tr(String(e.message || e)) }));
    }
  }

  async _reset() {
    if (!confirm(tr("Reset all presets to the built-in defaults?"))) return;
    this._cancelSave();
    try {
      const state = await this._msg("reset");
      this._editId = state.active;
      this._apply(state);
    } catch (e) { alert(tr(e.message || String(e))); }
  }

  // ---------- render ----------
  // The page is built once; later updates only redraw the parts that changed, so the scroll position and the
  // open / closed sections survive.
  _render() {
    if (!this._built || this._builtWith !== texts) {
      this._builtWith = texts;
      this.shadowRoot.innerHTML = `
        <style>${CSS}</style>
        <div class="toolbar"><ha-menu-button></ha-menu-button><div class="title">Ambilight TV + Hue Sync</div><div id="entries"></div></div>
        <div class="wrap">
          <div class="card ctl" id="status"></div>
          <div id="notes"></div>
          <div class="card"><div class="h">${tr("Presets")}</div><div class="chips" id="presets"></div></div>
          <details class="card fold" id="pairs-fold" hidden><summary><span>${tr("TV and Hue area")} <span class="muted" id="pairs-now"></span></span></summary><div id="pairs"></div></details>
          <details class="card fold" id="auto-fold"><summary><span>${tr("Automatic start")} <span class="muted" id="auto-now"></span></span></summary><div id="auto"></div></details>
          <details class="card fold" id="pause-fold"><summary><span>${tr("Pause reaction")} <span class="muted" id="pause-now"></span></span></summary><div id="pause">
            <div class="muted">${tr("The lights change while a player chosen here is paused, and go back when it plays again. Choose only players that you watch on this TV.")}</div>
            <div class="field"><label id="pause-label">${tr("Players to follow")}</label>
              <details class="picker" id="pause-picker"><summary aria-labelledby="pause-label"><span id="pause-chosen"></span></summary><div id="pause-list"></div></details>
              <small>${tr("Only players that can be reached now and can tell that they are paused are in the list. To try one, pause it and look here for “paused now”. A box that is not in Home Assistant cannot be followed.")}</small></div>
            <div id="pause-levels"></div></div></details>
          <div class="card" id="editor"></div>
          <details class="card fold" id="lights-fold"><summary>${tr("Light positions and non-Hue lights")}</summary><div id="lights"></div></details>
          <details class="card fold" id="manage"><summary>${tr("Manage presets")}</summary><div id="manage-body"></div></details>
          <details class="card fold" id="nettest-fold"><summary>${tr("Connection test")}</summary><div id="nettest"></div></details>
          <details class="card fold" id="report-fold"><summary>${tr("Report about your TV")}</summary><div id="report-body"></div></details>
        </div>`;
      const mb = this.shadowRoot.querySelector("ha-menu-button");
      mb.hass = this._hass; mb.narrow = this._narrow;
      this._built = true;
    }
    this._renderEntries();
    this._renderPairs();
    this._renderStatus();
    this._renderNotes();
    this._renderAuto();
    this._renderPause();
    this._renderNetTest();
    this._renderReport();
    this._renderPresets();
    this._renderEditor();
    this._renderLights();
    this._renderManage();
    const lf = this.shadowRoot.getElementById("lights-fold");
    lf.open = this._lightsOpen;
    lf.ontoggle = () => { this._lightsOpen = lf.open; if (lf.open) this._renderDiagram(); };
    const pf = this.shadowRoot.getElementById("pause-fold");
    pf.ontoggle = () => { if (pf.open) this._loadPause(); };
    const picker = this.shadowRoot.getElementById("pause-picker");
    picker.ontoggle = () => { if (picker.open) this._loadPause(); };
    picker.onkeydown = (e) => { if (e.key === "Escape") picker.open = false; };
    this.shadowRoot.onclick = (e) => { if (picker.open && !e.composedPath().includes(picker)) picker.open = false; };
  }

  // Which TV this page is about; only shown when more than one is set up.
  _renderEntries() {
    const el = this.shadowRoot.getElementById("entries");
    if (!el) return;
    const all = this._state.entries || [];
    if (all.length < 2) { el.innerHTML = ""; return; }
    const label = (e) => {
      const pair = this._pairs?.find((p) => p.entry_id === e.entry_id);
      const title = e.title.replace(/^Ambilight TV \+ Hue Sync: /, "");
      return pair ? `${this._tvName(pair)} → ${pair.areas.find((a) => a.id === pair.area)?.name ?? title}` : title;
    };
    el.innerHTML = `<select aria-label="${tr("TV")}">${all.map((e) => `<option value="${esc(e.entry_id)}" ${e.entry_id === this._entryId ? "selected" : ""}>${esc(label(e))}</option>`).join("")}</select>`;
    el.querySelector("select").onchange = (e) => this._switchEntry(e.target.value);
  }

  _renderStatus() {
    const el = this.shadowRoot.getElementById("status");
    if (!el) return;
    const s = this._state;
    const st = (s.running && s.stats) || {}; // when stopped they are from the last time
    const text = s.running ? (s.reconnecting ? tr("Reconnecting to the Hue bridge…") : tr("Streaming")) : s.error ? tr("Stopped: {error}", { error: tr(s.error) }) : s.tv_off ? tr("Stopped: {error}", { error: tr("the TV is off or cannot be reached") }) : tr("Stopped");
    const tvAmb = this._tvStyle();
    const facts = [tr("Preset: {name}", { name: s.presets[s.active]?.name ?? "—" }), s.tv_source ? tr("Source: {name}", { name: s.tv_source }) : "", tvAmb, st.tv_reads_per_s ? `${st.tv_reads_per_s}/s · ${st.tv_read_median_ms} ms` : ""].filter(Boolean);
    this._setHtml(el, `
      <div class="ctl-main">
        <button class="run ${s.running ? "on" : ""}" id="run" ${this._runBusy ? "disabled" : ""}>${s.running ? `■ ${tr("Stop")}` : `▶ ${tr("Start")}`}</button>
        <div class="ctl-text"><b class="${s.error && !s.running ? "err" : ""}">${esc(text)}</b>
          <span class="muted">${facts.map(esc).join(" · ")}</span></div>
      </div>`);
    el.querySelector("#run").onclick = () => this._toggleRun();
  }

  // Short messages about this TV: no colors at all, that support for it is experimental (can be closed for good), and the
  // question whether the sync works well. That one is there until it is answered or closed, once per TV, and only for those who can answer it.
  _renderNotes() {
    const el = this.shadowRoot.getElementById("notes");
    if (!el) return;
    const s = this._state, key = `${D}_note_${s.entry_id ?? this._entryId}`;
    let closed = this._noteClosed === key;
    try { closed = closed || localStorage.getItem(key) === "closed"; } catch { /* storage is blocked */ }
    const report = `<button class="small ghost" data-act="report">${tr("Send a report")}</button>`;
    const question = s.tv_online && s.auto?.question;
    const ask = s.feedback && !s.no_colors && !this._feedback && this._hass?.user?.is_admin;
    this._setHtml(el, `
      ${question ? `<div class="card note"><span>${question === "asking" ? tr("The TV asks “Allow USB debugging?”. Accept it there and tick “Always allow”, so that the TV's input is known. The question goes away when the input is changed.") : tr("The TV source sensor (ADB) was not allowed on the TV, so its input is not known. Let the TV ask again, or switch the sensor off with Reconfigure.")}${question === "asking" && s.auto.fingerprint ? `<br><small>${tr("It comes from this integration if the TV shows this fingerprint: {key}", { key: `<code>${esc(s.auto.fingerprint)}</code>` })}</small>` : ""}</span><button class="small ghost" data-act="adb">${tr("Ask again on the TV")}</button></div>` : ""}
      ${s.no_colors ? `<div class="card note bad"><span>${tr("The TV has not shown a single color for a while. Is Ambilight switched on, and is there a picture? If so, this TV may not give its colors to other devices.")}</span>${report}</div>` : ""}
      ${ask ? this._askHtml() : this._feedback ? this._feedbackHtml(this._feedback) : ""}
      ${s.experimental && !closed && !ask ? `<div class="card note"><span>${tr("Support for this TV is experimental.")}</span>${report}<button class="small ghost" data-act="close" aria-label="${tr("Close")}" title="${tr("Close")}">✕</button></div>` : ""}`);
    el.querySelectorAll("button").forEach((b) => {
      const act = { adb: () => this._askAdb(b), report: () => this._openReport(), close: () => this._closeNote(key), answer: () => this._answer(b.dataset.answer),
        copy: async () => { b.textContent = (await this._copy(this._feedbackText())) ? tr("Copied") : tr("Select the text and copy it"); },
        done: () => { this._feedback = null; this._renderNotes(); } }[b.dataset.act];
      b.onclick = act;
    });
    if (this._feedback) this._fillFeedback(el);
  }

  _askHtml() {
    const button = (answer, text, more = "") => `<button class="small ${answer === "yes" ? "" : "ghost"}" data-act="answer" data-answer="${answer}" ${this._answering ? "disabled" : ""} ${more}>${text}</button>`;
    return `<div class="card note ask"><span><b>${tr("Does the sync work well on your TV?")}</b><br><small class="muted">${tr("Your answer helps others to know which TVs work. This question goes away for good once you answer or close it.")}</small></span>
      <div class="answers">${button("yes", tr("Yes, it works"))}${button("no", tr("Not really"))}${button("close", "✕", `aria-label="${tr("Close")}" title="${tr("Close")}"`)}</div></div>`;
  }

  async _answer(answer) {
    if (this._answering) return;
    const entry = this._entryId;
    this._answering = true; this._renderNotes();
    let result = null;
    try { result = await this._msg("feedback", { answer }); } catch (e) { alert(tr(String(e.message || e))); }
    this._answering = false;
    if (result && entry === this._entryId) {
      this._state = { ...this._state, feedback: false };
      if (answer === "yes") this._feedback = { ...result, asked: !result.model, model: result.model ?? "" };
    }
    this._renderNotes();
    if (result && entry === this._entryId && answer === "no") this._openReport();
  }

  // After "Yes": all that would be sent, and the way to send it. The model is asked for when the TV does not tell it.
  _feedbackHtml(f) {
    return `<div class="card note thanks"><div class="h"><span>${tr("Thank you! Please share your TV's model")}</span><button class="small ghost" data-act="done" aria-label="${tr("Close")}" title="${tr("Close")}">✕</button></div>
      ${f.asked ? `<div class="field"><label for="tv-model">${tr("Model (on the sticker at the back of the TV, for example 55OLED806)")}</label><input id="tv-model" maxlength="30" autocomplete="off"></div>` : ""}
      <div class="muted">${tr("Only this is sent:")}</div>
      <pre class="sent" id="feedback-text"></pre>
      <div class="row btns wrapbtns"><a class="button" id="feedback-send" target="_blank" rel="noopener noreferrer">${tr("Send on GitHub")}</a>
        <button class="ghost" data-act="copy">${tr("Copy")}</button></div>
      <div class="muted">${tr("GitHub opens with the text filled in. Nothing is sent before you submit it there. It needs a GitHub account, and the issue is public.")}</div></div>`;
  }

  // Always English, like the report.
  _feedbackText() {
    const f = this._feedback;
    return `TV: ${f.model.trim() || "(please add the model)"}\nWorks: yes\nSystem: ${f.system}\nVersion: ${f.version}`;
  }

  _fillFeedback(el) {
    const input = el.querySelector("#tv-model");
    const fill = () => {
      const text = this._feedbackText(), model = this._feedback.model.trim();
      el.querySelector("#feedback-text").textContent = text;
      el.querySelector("#feedback-send").href = this._newIssue(`TV report: ${model ? `${model} works` : ""}`, `\`\`\`\n${text}\n\`\`\`\n`);
    };
    if (input) {
      if (input.value !== this._feedback.model) input.value = this._feedback.model;
      input.oninput = () => { this._feedback.model = input.value; fill(); };
    }
    fill();
  }

  async _askAdb(button) {
    button.disabled = true;
    try { await this._msg("ask_adb"); } catch (e) { alert(tr(String(e.message || e))); }
    setTimeout(() => { button.disabled = false; }, 3000); // the TV needs a moment to show it
  }

  _closeNote(key) {
    this._noteClosed = key;
    try { localStorage.setItem(key, "closed"); } catch { /* storage is blocked: closed until the page is loaded again */ }
    this._renderNotes();
  }

  _openReport() {
    const fold = this.shadowRoot.getElementById("report-fold");
    fold.open = true;
    fold.scrollIntoView({ behavior: "smooth", block: "center" });
    if (!this._reportBusy && !this._report) this._makeReport();
  }

  // The same options as under Configure on the integration; every choice is saved right away.
  _renderAuto() {
    const el = this.shadowRoot.getElementById("auto");
    const a = this._state.auto;
    if (!el || !a) return;
    const mode = AUTO_MODES.find((m) => m.value === a.mode) || AUTO_MODES[0];
    this.shadowRoot.getElementById("auto-now").textContent = `· ${tr(mode.short)}`;
    const off = a.has_adb ? "" : "disabled";
    this._setHtml(el, `
      <div class="field"><label for="auto-mode">${tr("Start and stop automatically")}</label>
        <select id="auto-mode">${AUTO_MODES.map((m) => `<option value="${m.value}" ${m === mode ? "selected" : ""} ${m.value === "hdmi" ? off : ""}>${tr(m.label)}</option>`).join("")}</select>
        <small>${mode.hint ? tr(mode.hint) : ""}</small></div>
      <div class="sub">${tr("Preset per input")} <span class="muted">${tr("(activated when the TV stays on that input for a moment)")}</span></div>
      ${a.has_adb ? "" : `<div class="muted">${tr("The TV source sensor (ADB) is switched off, so the TV's input is not known. HDMI inputs and a preset per input need it. Switch it on under Settings, Devices & services, Ambilight TV + Hue Sync, with Reconfigure in the menu (⋮).").replace("&", "&amp;")}</div>`}
      ${Object.entries(TV_INPUTS).map(([k, name]) => `<div class="field"><label for="auto-${k}">${tr(name)}${a.input === k ? ` <span class="tag on">${tr("now")}</span>` : ""}</label>
        <select id="auto-${k}" data-input="${k}" ${off}><option value="">${tr("Keep the active preset")}</option>${Object.entries(this._state.presets).map(([id, p]) => `<option value="${esc(id)}" ${a.presets[k] === id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></div>`).join("")}`);
    el.querySelectorAll("select").forEach((s) => {
      s.onchange = () => this._setAuto(s.dataset.input ? { presets: { [s.dataset.input]: s.value || null } } : { mode: s.value });
    });
  }

  async _setAuto(change) {
    try {
      this._state = { ...this._state, auto: (await this._msg("set_auto", change)).auto };
    } catch (e) {
      this.shadowRoot.getElementById("auto")._html = null; // put the old choice back
      alert(tr("Could not save: {error}", { error: tr(String(e.message || e)) }));
    }
    this._renderAuto();
  }

  // What the lights do while a film is paused; every choice is saved right away.
  _renderPause() {
    const el = this.shadowRoot.getElementById("pause-levels");
    const p = this._state.pause;
    if (!el || !p) return;
    this.shadowRoot.getElementById("pause-now").textContent = `· ${p.paused ? tr("paused now") : p.players.length ? tr("On") : tr("Off")}`;
    this._renderPausePlayers();
    const slider = (key, label, hint, min, max, step = 5, unit = "%") => `<div class="slider"><div class="top"><span>${label}</span><output>${p[key]} ${unit}</output></div>
      <input type="range" class="${key}" data-pause="${key}" data-unit="${unit}" min="${min}" max="${max}" step="${step}" value="${p[key]}" aria-label="${label}">${hint ? `<small>${hint}</small>` : ""}</div>`;
    const mode = PAUSE_MODES.find((m) => m.value === p.mode) || PAUSE_MODES[0];
    const brightness = slider("brightness", tr("Brightness while paused"), "", 5, 100);
    const controls = {
      dim: () => slider("brightness", tr("Brightness while paused"), tr("All lights get this bright, also when the picture is dark. Their colors come from the screen."), 5, 100)
        + slider("saturation", tr("Saturation while paused"), tr("100 % is the saturation of the preset, 0 % is white light."), 0, 150),
      white: () => slider("kelvin", tr("Warm or cool white"), tr("Left is warm like candlelight, right is cool like daylight."), 2000, 6500, 100, "K") + brightness,
      color: () => `<div class="field"><label for="pausecolor">${tr("Color")}</label><input type="color" id="pausecolor" data-pause="color" value="${esc(p.color)}"><small>${tr("Tap to choose from the palette. How bright it is, is set below.")}</small></div>` + brightness,
      before: () => "",
    };
    this._setHtml(el, this._selectHtml("pausemode", "While paused", PAUSE_MODES, mode.value, mode.hint) + controls[mode.value]());
    el.querySelectorAll("select").forEach((s) => { s.onchange = () => this._setPause({ mode: s.value }); });
    el.querySelectorAll("input").forEach((i) => {
      const range = i.type === "range";
      if (range) i.oninput = () => { i.closest(".slider").querySelector("output").textContent = `${i.value} ${i.dataset.unit}`; };
      i.onchange = () => this._setPause({ [i.dataset.pause]: range ? Number(i.value) : i.value });
    });
  }

  // The chosen players in the field, and the list that opens below it.
  _renderPausePlayers() {
    const chosen = this.shadowRoot.getElementById("pause-chosen"), list = this.shadowRoot.getElementById("pause-list");
    const p = this._state?.pause;
    if (!chosen || !list || !p) return;
    const name = (c) => `${esc(c.name)}${c.source ? ` <span class="muted">· ${esc(c.source)}</span>` : ""}`;
    const now = (id) => {
      const state = this._hass?.states?.[id]?.state;
      return state === "paused" ? `<span class="tag on">${tr("paused now")}</span>` : state === "playing" ? `<span class="tag">${tr("playing")}</span>` : "";
    };
    const picked = p.choices.filter((c) => p.players.includes(c.entity_id));
    this._setHtml(chosen, picked.map((c) => `<span class="pick"><span>${name(c)}</span>${now(c.entity_id)}<button type="button" data-id="${esc(c.entity_id)}" aria-label="${tr("Remove")}: ${esc(c.name)}" title="${tr("Remove")}">✕</button></span>`).join("")
      || `<span class="muted">${tr("Choose players…")}</span>`);
    this._setHtml(list, p.choices.map((c) => {
      const on = p.players.includes(c.entity_id);
      return `<button type="button" class="${on ? "on" : ""}" data-id="${esc(c.entity_id)}" aria-pressed="${on}"><span class="check">${on ? "✓" : ""}</span><span class="who">${name(c)}<small>${esc(c.entity_id)}</small></span>${now(c.entity_id)}</button>`;
    }).join("") || `<div class="muted">${tr("No player found that tells Home Assistant when it is paused.")}</div>`);
    for (const b of [...chosen.querySelectorAll("button"), ...list.querySelectorAll("button")]) {
      b.onclick = (e) => { e.preventDefault(); e.stopPropagation(); this._togglePlayer(b.dataset.id); }; // and leave the list as it is
    }
  }

  _togglePlayer(id) {
    const now = this._state.pause.players;
    return this._setPause({ players: now.includes(id) ? now.filter((x) => x !== id) : [...now, id] });
  }

  // The players to choose from change without a message from the server, so they are read when the section is opened.
  async _loadPause() {
    try { this._state = { ...this._state, pause: (await this._getState()).pause }; } catch { return; } // what is shown stays
    this._renderPause();
  }

  async _setPause(change) {
    const old = this._state.pause;
    this._state = { ...this._state, pause: { ...old, ...change } }; // shown at once
    this._renderPause();
    try {
      this._state = { ...this._state, pause: (await this._msg("set_pause", change)).pause };
    } catch (e) {
      this._state = { ...this._state, pause: old };
      this.shadowRoot.getElementById("pause-levels")._html = null; // put the old choice back
      alert(tr("Could not save: {error}", { error: tr(String(e.message || e)) }));
    }
    this._renderPause();
  }

  // Replace the content of `el`, but only when it differs: a click is lost if its button is replaced halfway.
  _setHtml(el, html) {
    if (el._html === html) return;
    el._html = html;
    el.innerHTML = html;
  }

  _renderNetTest() {
    const el = this.shadowRoot.getElementById("nettest");
    if (!el) return;
    const r = this._net, busy = this._netBusy;
    const f = (v) => (v === undefined || v === null ? "—" : v);
    const row = (name, s) => (!s ? "" : `<tr><td>${name}</td><td>${s.received}/${s.sent}</td><td>${s.loss_pct}%</td><td>${f(s.min)}</td><td><b>${f(s.median)}</b></td><td>${f(s.p95)}</td><td>${f(s.max)}</td><td>${f(s.jitter)}</td></tr>`);
    const verdict = r && RATING[r.rating];
    el.innerHTML = `
      <div class="muted">${tr("Measures how quickly the TV and the Hue bridge answer from Home Assistant. A slow or unstable connection adds delay to the lights; a wired (Ethernet) connection to the TV is the most responsive.")}</div>
      <div class="row btns"><button id="nettest-run" ${busy ? "disabled" : ""}>${busy ? tr("Testing… (about 10 s)") : tr("Run test")}</button>
        ${this._netErr ? `<span class="err">${esc(this._netErr)}</span>` : ""}</div>
      ${r ? `<div class="net">
        <div class="verdict ${esc(r.rating)}"><b>${tr(verdict.title)}</b> ${tr(verdict.text)}${r.added_delay_ms != null ? ` ${tr("Estimated delay added by the network: about {ms} ms.", { ms: `<b>${Math.round(r.added_delay_ms)}</b>` })}` : ""}</div>
        <div class="scrollx"><table><thead><tr><th></th>${["Replies", "Loss", "Min ms", "Median ms", "95% ms", "Max ms", "Jitter ms"].map((h) => `<th>${tr(h)}</th>`).join("")}</tr></thead><tbody>
          ${row(r.tv_ping.method === "icmp" ? tr("TV ping") : tr("TV connect time"), r.tv_ping)}
          ${row(tr("TV Ambilight read"), r.tv_read)}
          ${row(tr("Hue bridge"), r.bridge)}
        </tbody></table></div>
        <div class="muted">${tr("Tested at {time}.", { time: new Date(r.finished * 1000).toLocaleTimeString() })} ${tr("The TV Ambilight read is the request the stream makes 25 to 40 times a second; its 95th percentile matters most for smoothness.")}</div>
      </div>` : ""}`;
    el.querySelector("#nettest-run").onclick = () => this._runNetTest();
  }

  _renderReport() {
    const el = this.shadowRoot.getElementById("report-body");
    if (!el) return;
    const r = this._report, busy = this._reportBusy;
    el.innerHTML = `
      <div class="muted">${tr("Does something behave oddly, or does everything work well? A report shows the developer how the integration works on your TV. It is most useful with a colorful picture on the TV.")}</div>
      <div class="row btns"><button id="report-run" ${busy ? "disabled" : ""}>${busy === "report" ? tr("Collecting… (about 20 s)") : tr("Create the report")}</button>
        <button class="ghost" id="sources-run" ${busy ? "disabled" : ""}>${busy === "sources" ? tr("Testing… (about 2 minutes)") : tr("Test the TV's color sources")}</button>
        ${this._reportErr ? `<span class="err">${esc(this._reportErr)}</span>` : ""}</div>
      ${r ? this._reportHtml(r) : ""}`;
    el.querySelector("#report-run").onclick = () => this._makeReport();
    el.querySelector("#sources-run").onclick = () => this._makeReport(true);
    el.querySelectorAll("[data-plain]").forEach((b) => { b.onclick = () => this._capture(b.dataset.plain); });
    const show = el.querySelector("#show-run");
    if (show) show.onclick = () => this._capture(null, el.querySelector("#show-on").value);
    const copy = el.querySelector("#report-copy");
    if (copy) copy.onclick = async () => { copy.textContent = (await this._copy(this._reportText(r))) ? tr("Copied") : tr("Select the text and copy it"); };
  }

  // With the raw answers for the plain colors that were captured after it.
  _reportText(r) {
    const lines = PLAIN_COLORS.flatMap((c) => r.captures?.[c.value] ?? []);
    return lines.length ? `${r.report}\n\n[Plain colors on the screen]\n${lines.join("\n")}` : r.report;
  }

  // The colors are shown by the integration when a Cast or DLNA player on the TV can do that; by hand otherwise.
  _capturesHtml(r) {
    const off = this._reportBusy ? "disabled" : "", done = (c) => (r.captures?.[c.value] ? "✓ " : "");
    const players = r.players ?? [];
    return `<div class="sub">${tr("What do the values mean?")}</div>
      ${players.length ? `<div class="muted">${tr("The integration can show five plain colors on the TV and note its answers. Choose the player that is on the TV now. This interrupts what it plays.")}</div>
      <div class="field"><label for="show-on">${tr("Player on the TV")}</label><select id="show-on" ${off}>${players.map((p) => `<option value="${esc(p.entity_id)}" ${p.entity_id === this._showOn ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></div>
      <div class="row btns"><button id="show-run" ${off}>${this._reportBusy === "show" ? tr("Showing the colors… (about 1 minute)") : tr("Show the colors and read them")}</button></div>` : ""}
      <div class="muted">${tr("By hand: fill the whole TV screen with one of these colors, for example with a video of it. Wait 5 seconds, then press that color here. Do this for all five.")}</div>
      <div class="row btns wrapbtns">${PLAIN_COLORS.map((c) => `<button class="small ghost" data-plain="${c.value}" ${off}>${done(c)}${tr(c.label)}</button>`).join("")}</div>`;
  }

  async _capture(color, player) {
    const entry = this._entryId, r = this._report;
    if (player) this._showOn = player;
    this._reportBusy = player ? "show" : "capture"; this._reportErr = null; this._renderReport();
    let found = null, error = null;
    try {
      const answer = await this._msg("report", player ? { show_on: player } : { capture: color });
      found = answer.captures ?? { [color]: answer.lines };
    } catch (e) { error = tr(e.message || String(e)); }
    this._reportBusy = false;
    if (entry === this._entryId) {
      if (found) r.captures = { ...r.captures, ...found };
      this._reportErr = error;
    }
    this._renderReport();
  }

  _reportHtml(r) {
    const c = r.colors || {}, seen = r.found ? [r.found] : Object.values(c).map((x) => x.status);
    const v = COLOR_CHECK[seen.includes("colors") ? (["measured", "processed"].find((k) => c[k]?.status === "colors") ?? "measured") : ["noise", "black"].find((x) => seen.includes(x)) ?? "none"];
    return `<div class="net">
      <div class="verdict ${v.mark}"><b>${tr(v.title)}</b> ${tr(v.text)}</div>
      ${r.found ? this._capturesHtml(r) : ""}
      <pre id="report">${esc(this._reportText(r))}</pre>
      <div class="muted">${tr("This is all that is sent. It contains no passwords, PIN, keys, IP addresses, serial numbers, or names of your TV, lights or bridge.")}</div>
      <div class="row btns wrapbtns">${r.found ? "" : `<a class="button" href="${esc(this._issueUrl(r.report))}" target="_blank" rel="noopener noreferrer">${tr("Send the report on GitHub")}</a>`}
        <button class="${r.found ? "" : "ghost"}" id="report-copy">${tr("Copy the report")}</button></div>
      ${r.found ? "" : `<div class="muted">${tr("GitHub opens with the report filled in. You can still change it, and nothing is sent before you submit it there. It needs a GitHub account, and the issue is public.")}</div>`}
    </div>`;
  }

  async _makeReport(sources = false) {
    const entry = this._entryId;
    this._reportBusy = sources ? "sources" : "report"; this._reportErr = null; this._renderReport();
    let result = null, error = null;
    try { result = await this._msg("report", sources ? { sources } : {}); } catch (e) { error = tr(e.message || String(e)); }
    this._reportBusy = false;
    if (entry === this._entryId) { this._report = result ?? this._report; this._reportErr = error; } // not that of another TV
    this._renderReport();
  }

  // Always English: it is what the developer and other users read.
  _issueUrl(report) {
    const body = `TV model (on the sticker at the back, for example 55OLED806):\n\nWhat works well or behaves oddly:\n\n\`\`\`\n${report}\n\`\`\`\n`;
    return this._newIssue("TV report: ", body);
  }

  _newIssue(title, body) { return `${ISSUES}?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`; }

  async _copy(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* only allowed over HTTPS */ }
    const area = document.createElement("textarea");
    area.value = text;
    this.shadowRoot.appendChild(area);
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { /* the text can still be selected by hand */ }
    area.remove();
    return ok;
  }

  async _runNetTest() {
    const entry = this._entryId;
    this._netBusy = true; this._netErr = null; this._renderNetTest();
    let result = null, error = null;
    try { result = await this._msg("connection_test"); } catch (e) { error = tr(e.message || String(e)); }
    this._netBusy = false;
    if (entry === this._entryId) { this._net = result ?? this._net; this._netErr = error; } // not the result of another TV
    this._renderNetTest();
  }

  // The style chosen on the TV; only known while a preset that follows it is active.
  _tvStyle() {
    const t = this._state.tv_style;
    if (!t) return "";
    if (t.category === "off") return tr("TV Ambilight off");
    if (t.category === "video") return `${tr("Follow video")} · ${t.name}`;
    return t.category === "audio" ? tr("Music (shown as Standard)") : tr("Fixed color (shown as warm white)");
  }

  // One or two sentences on what a preset does; empty for the user's own ones.
  _presetAbout(id, p) {
    if (p.source === "tv_style") return tr("The lights follow the style chosen in the TV's own Ambilight menu: its colors, speed and brightness. Change the style on the TV, not here. The other presets keep the look set here, whatever style the TV uses.");
    return ABOUT[id]?.[0] === p.name ? tr(ABOUT[id][1]) : "";
  }

  _presetMeta(p, active) {
    if (p.source === "tv_style") {
      const style = active && this._state.tv_style;
      return `${tr("Follows the TV")}${style ? ` · ${style.category === "video" ? style.name : this._tvStyle()}` : ""}`;
    }
    return `${p.min_brightness}–${p.brightness}%${p.extra_lights.length ? ` · ${tr("+{n} non-Hue", { n: p.extra_lights.length })}` : ""}`;
  }

  _renderPresets() {
    const el = this.shadowRoot.getElementById("presets");
    if (!el) return;
    const s = this._state;
    this._setHtml(el, Object.entries(s.presets).map(([id, p]) => `
      <div class="chip ${id === s.active ? "active" : ""} ${id === this._editId ? "editing" : ""}" data-id="${esc(id)}">
        <button class="chip-main" data-act="activate" title="${esc(this._presetAbout(id, p))}"><span class="pname">${esc(p.name)}</span><span class="pmeta">${esc(this._presetMeta(p, id === s.active))}</span></button>
        <button class="chip-edit" data-act="edit" title="${tr("Edit this preset without activating it")}" aria-label="${esc(tr("Edit {name}", { name: p.name }))}">✎</button>
      </div>`).join(""));
    el.querySelectorAll(".chip").forEach((card) => {
      card.querySelector('[data-act="activate"]').onclick = () => this._activate(card.dataset.id);
      card.querySelector('[data-act="edit"]').onclick = () => this._edit(card.dataset.id);
    });
  }

  // "Settings for <preset>" line; redrawn alone when only the active preset changes.
  _renderEditorHead() {
    const el = this.shadowRoot.getElementById("edithead");
    if (!el) return;
    const active = this._editId === this._state.active;
    el.innerHTML = `<span>${tr("Settings")} · <b>${esc(this._draft.name)}</b></span>${active ? `<span class="tag on">${tr("active")}</span>` : `<button class="small" id="activate-edited">${tr("Activate")}</button>`}`;
    const about = this.shadowRoot.getElementById("about");
    const style = active && this._draft.source === "tv_style" ? this._tvStyle() : "";
    if (about) about.innerHTML = `${esc(this._presetAbout(this._editId, this._draft))}${style ? `<br><b>${esc(tr("On the TV now: {style}", { style }))}</b>` : ""}`;
    const b = el.querySelector("#activate-edited");
    if (b) b.onclick = () => this._activate(this._editId);
  }

  _sliderHtml(t, d) {
    return `<div class="slider">
      <div class="top"><span>${tr(t.label)}</span><output>${d[t.key]}${t.unit ? " " + t.unit : ""}</output></div>
      <input type="range" data-k="${t.key}" min="${t.min}" max="${t.max}" step="${t.step}" value="${d[t.key]}" aria-label="${tr(t.label)}">
      <small>${tr(t.hint)}</small></div>`;
  }

  _selectHtml(id, label, options, value, hint) {
    return `<div class="field"><label for="${id}">${tr(label)}</label>
      <select id="${id}">${options.map((o) => `<option value="${o.value}" ${o.value === value ? "selected" : ""}>${tr(o.label)}</option>`).join("")}</select>
      <small>${hint ? tr(hint) : ""}</small></div>`;
  }

  _renderEditor() {
    const el = this.shadowRoot.getElementById("editor");
    const d = this._draft;
    const lights = this._state.lights || [];
    const shown = (t) => (d.source !== "tv_style" || TV_STYLE_KEYS.includes(t.key)) && (!t.when || t.when(d));
    const basic = TUNABLES.filter((t) => !t.adv && shown(t));
    const advanced = TUNABLES.filter((t) => t.adv && shown(t));
    const smode = d.smoothing_mode || "standard";
    el.innerHTML = `
      <div class="h" id="edithead"></div>
      <div class="muted about" id="about"></div>
      ${basic.map((t) => this._sliderHtml(t, d)).join("")}
      ${this._selectHtml("darkc", "Ambilight on dark content", DARK_CONTENT, d.dark_content,
        "Glow kept on very dark scenes: Off turns the lights off, Low / Medium / High keep a dim glow in the scene color. Same values as the TV setting of the same name.")}
      <details class="adv" id="adv" ${this._advOpen ? "open" : ""}>
        <summary>${tr("Advanced settings")}</summary>
        <div class="advbody">
          ${this._selectHtml("source", "Mode", SOURCES, d.source, SOURCES.find((o) => o.value === d.source)?.hint)}
          ${this._selectHtml("zmode", "Lights follow", ZONE_MODES, d.zone_mode, ZONE_MODES.find((o) => o.value === d.zone_mode)?.hint)}
          <div id="nativezones"></div>
          ${d.source === "video" ? this._selectHtml("smode", "Smoothing", SMOOTHING_MODES, smode, SMOOTHING_MODES.find((o) => o.value === smode)?.hint) : ""}
          ${advanced.map((t) => this._sliderHtml(t, d)).join("")}
        </div>
      </details>`;
    this._renderEditorHead();
    el.querySelector("#adv").ontoggle = (e) => { this._advOpen = e.target.open; };
    el.querySelector("#source").onchange = (e) => { d.source = e.target.value; this._queueSave(); this._renderEditor(); };
    const sm = el.querySelector("#smode");
    if (sm) sm.onchange = (e) => { d.smoothing_mode = e.target.value; this._queueSave(); this._renderEditor(); };
    el.querySelector("#zmode").onchange = (e) => { d.zone_mode = e.target.value; this._queueSave(); this._renderEditor(); };
    this._renderNativeZones();
    el.querySelector("#darkc").onchange = (e) => { d.dark_content = e.target.value; this._queueSave(); };
    el.querySelectorAll('input[type="range"]').forEach((inp) => {
      inp.oninput = () => {
        const t = TUNABLES.find((x) => x.key === inp.dataset.k);
        d[t.key] = Number(inp.value);
        inp.closest(".slider").querySelector("output").textContent = `${inp.value}${t.unit ? " " + t.unit : ""}`;
        this._queueSave();
      };
    });
  }

  // ---------- light positions + non-Hue lights (own section, own Save) ----------
  _renderLights() {
    const el = this.shadowRoot.getElementById("lights");
    if (!el) return;
    el.innerHTML = `
      <div class="sub first">${tr("Light positions")} <span class="muted">${tr("(as seen from the sofa; tap the diagram to move the selected non-Hue light)")}</span></div>
      <svg id="diagram" viewBox="-2.84 -1.6 5.69 3.2"></svg>
      <small class="muted" id="huenames"></small>
      <div class="row btns"><button class="ghost" id="refreshpos">${tr("Refresh Hue light positions")}</button></div>
      <div class="sub">${tr("Non-Hue lights")} <span class="muted">${tr("(regular light commands, ~0.3–0.5 s latency)")}</span></div>
      <small class="muted">${tr("Each preset has its own lights and their positions. The other settings belong to the light and are the same in every preset.")}</small>
      <div id="extras"></div>
      <div class="row btns"><button class="ghost" id="addlight">+ ${tr("Add light")}</button></div>
      <div class="savebar" id="lightsbar"></div>`;
    el.querySelector("#addlight").onclick = () => {
      const lights = this._state.lights || [];
      const id = lights[0]?.entity_id || "";
      this._extras.push({ entity_id: id, x: 1, z: 0, ...this._lightSettings(id) });
      this._selLight = this._extras.length - 1;
      this._renderExtras(); this._renderDiagram(); this._renderLightsBar();
    };
    el.querySelector("#refreshpos").onclick = async () => this._apply(await this._msg("refresh_positions"), true);
    this._renderExtras();
    this._renderDiagram();
    this._renderLightsBar();
  }

  // The settings a light already has in some preset (they are the same in all of them), or the usual ones.
  _lightSettings(id) {
    const usual = { update_hz: 5, transition: 0.3, smoothing: "auto", max_saturation: null, separate: "auto", fine_steps: "auto" };
    const { presets, active } = this._state;
    const known = [presets[active], ...Object.values(presets)].flatMap((p) => p?.extra_lights || []).find((l) => l.entity_id === id) || {};
    return Object.fromEntries(Object.entries(usual).map(([k, v]) => [k, known[k] ?? v]));
  }

  // Each light has its own test; several can run at the same time.
  async _detectRate(i) {
    const id = this._extras[i]?.entity_id;
    if (!id || this._detect[id]?.busy) return;
    await this._detectOne(id);
    this._renderExtras(); this._renderLightsBar();
  }

  async _detectOne(id) {
    this._detect[id] = { busy: true };
    this._renderExtras();
    try {
      const r = await this._msg("detect_rate", { entity_id: id });
      const sg = r.suggested;
      for (const row of this._extras.filter((x) => x.entity_id === id)) Object.assign(row, { update_hz: sg.update_hz, transition: sg.transition, smoothing: sg.smoothing, max_saturation: sg.max_saturation, share: true });
      const applied = tr("Set: {hz} Hz, fade {fade} s, smoothing {smoothing}, max saturation {saturation}. Save to keep it.", {
        hz: sg.update_hz, fade: sg.transition, smoothing: sg.smoothing === "auto" ? tr("Auto") : tr("Normal"),
        saturation: r.gamut_limited ? tr("Auto (80 % for this light)") : tr("Auto (no limit)") });
      const worst = r.steps[r.steps.length - 1];
      this._detect[id] = { msg: r.limit_found
        ? `${tr("Keeps up at {hz} Hz; at {rate} Hz it fell behind ({pct}% of commands confirmed, answer in {ms} ms).", { hz: r.recommended, rate: worst.rate, pct: worst.echoed_pct, ms: worst.ack_p95_ms ?? "—" })} ${applied}`
        : r.capped_at
          ? `${tr("Kept up at {hz} Hz, the most tried for this kind of light (Zigbee or another mesh): Home Assistant cannot see when the mesh falls behind, and 10 Hz has been seen to.", { hz: r.recommended })} ${applied}`
          : `${tr("Kept up at every rate tried, up to {hz} Hz.", { hz: r.recommended })} ${applied} ${tr("This only measures what Home Assistant sees; if the light still flickers, lower the rate.")}` };
    } catch (e) {
      this._detect[id] = { err: true, msg: tr(e.message || String(e)) };
    }
  }

  _renderLightsBar() {
    const el = this.shadowRoot.getElementById("lightsbar");
    if (!el) return;
    const dirty = this._lightsDirty();
    el.innerHTML = `<span class="${dirty ? "dirty" : "muted"}">${dirty ? tr("Unsaved changes") : tr("All changes saved")}</span>
      <button class="ghost" id="lights-discard" ${dirty ? "" : "disabled"}>${tr("Discard")}</button>
      <button id="lights-save" ${dirty ? "" : "disabled"}>${tr("Save")}</button>`;
    el.querySelector("#lights-save").onclick = () => this._saveLights();
    el.querySelector("#lights-discard").onclick = () => this._discardLights();
  }

  _renderManage(keepName = true) {
    const el = this.shadowRoot.getElementById("manage-body");
    if (!el) return;
    // A name typed but not saved yet survives a redraw for the same preset.
    const old = el.querySelector("#pname");
    const typed = keepName && old && old.dataset.id === this._editId && old.value !== old.dataset.saved ? old.value : null;
    const d = this._draft;
    const presets = Object.entries(this._state.presets);
    el.innerHTML = `
      <div class="field"><label for="pick">${tr("Preset being edited")}</label>
        <select id="pick">${presets.map(([id, p]) => `<option value="${esc(id)}" ${id === this._editId ? "selected" : ""}>${esc(p.name)}${id === this._state.active ? ` (${tr("active")})` : ""}</option>`).join("")}</select></div>
      <div class="field"><label for="pname">${tr("Name")}</label>
        <div class="inline"><input id="pname" data-id="${esc(this._editId)}" data-saved="${esc(d.name)}" value="${esc(d.name)}" maxlength="40"><button id="rename" disabled>${tr("Save")}</button></div></div>
      <div class="row btns wrapbtns">
        <button id="new">+ ${tr("New")}</button>
        <button class="ghost" id="dup">${tr("Duplicate…")}</button>
        <button class="ghost" id="export">${tr("Export")}</button>
        <button class="danger" id="del">${tr("Delete")}</button>
      </div>
      <div class="sub">${tr("All presets")}</div>
      <div class="row btns wrapbtns">
        <button class="ghost" id="import">${tr("Import…")}</button>
        <button class="ghost" id="exportall">${tr("Export all")}</button>
        <button class="ghost" id="reset">${tr("Reset to defaults")}</button>
        <input type="file" id="importfile" accept=".json,application/json" hidden>
      </div>`;
    const name = el.querySelector("#pname"), rename = el.querySelector("#rename");
    el.querySelector("#pick").onchange = (e) => { this._edit(e.target.value); };
    name.oninput = () => { rename.disabled = !name.value.trim() || name.value.trim() === d.name; };
    if (typed !== null) { name.value = typed; name.oninput(); }
    name.onkeydown = (e) => { if (e.key === "Enter" && !rename.disabled) this._saveName(); };
    rename.onclick = () => this._saveName();
    el.querySelector("#new").onclick = () => this._newPreset();
    el.querySelector("#dup").onclick = () => this._duplicatePreset();
    el.querySelector("#export").onclick = () => this._exportOne();
    el.querySelector("#del").onclick = async () => {
      if (!confirm(tr("Delete the preset {name}?", { name: d.name }))) return;
      this._cancelSave(); // a late save would bring the preset back
      try { this._apply(await this._msg("delete", { preset_id: this._editId })); }
      catch (e) { alert(tr(e.message || String(e))); }
    };
    const file = el.querySelector("#importfile");
    el.querySelector("#import").onclick = () => file.click();
    file.onchange = () => { if (file.files[0]) this._import(file.files[0]); file.value = ""; };
    el.querySelector("#exportall").onclick = () => this._exportAll();
    el.querySelector("#reset").onclick = () => this._reset();
  }

  _renderNativeZones() {
    const el = this.shadowRoot.getElementById("nativezones");
    const d = this._draft;
    const chans = this._state.hue_channels || [];
    if (!el) return;
    if (d.zone_mode !== "native" || !chans.length) { el.innerHTML = ""; return; }
    d.native_zones = d.native_zones || {};
    el.innerHTML = `<div class="sub">${tr("TV zone per Hue light")}</div>` + chans.map((c) => {
      const auto = defaultZone(c.x, c.z);
      const key = c.key || String(c.id);
      const cur = d.native_zones[key] ?? d.native_zones[String(c.id)];
      return `<div class="field"><label>${esc(lightName(c))} <small>${placeName(c.x, c.z)}</small></label>
        <select data-ch="${esc(key)}" data-id="${c.id}"><option value="" ${cur === undefined ? "selected" : ""}>${tr("Auto")} – ${tr(NATIVE_ZONE_NAMES[auto])}</option>
        ${NATIVE_ZONE_NAMES.map((n, k) => `<option value="${k}" ${cur === k ? "selected" : ""}>${tr(n)}</option>`).join("")}</select></div>`;
    }).join("");
    el.querySelectorAll("select[data-ch]").forEach((s) => {
      s.onchange = () => {
        delete d.native_zones[s.dataset.id]; // saved per number, before 0.10.3
        if (s.value === "") delete d.native_zones[s.dataset.ch]; else d.native_zones[s.dataset.ch] = Number(s.value);
        this._queueSave();
      };
    });
  }

  _renderExtras() {
    const el = this.shadowRoot.getElementById("extras");
    const lights = this._state.lights || [];
    if (!this._extras.length) { el.innerHTML = `<div class="muted">${tr("None in this preset.")}</div>`; return; }
    el.innerHTML = this._extras.map((l, i) => `
      <div class="extra ${i === this._selLight ? "sel" : ""}" data-i="${i}">
        <div class="extra-top">
          <select data-f="entity_id">${lights.some((o) => o.entity_id === l.entity_id) ? "" : `<option value="${esc(l.entity_id)}" selected>${esc(l.entity_id || "—")} (${tr("not available")})</option>`}${lights.map((o) => `<option value="${esc(o.entity_id)}" ${o.entity_id === l.entity_id ? "selected" : ""}>${esc(o.name)}</option>`).join("")}</select>
          <button class="ghost icon" data-f="remove" aria-label="${tr("Remove this light")}">✕</button>
        </div>
        <div class="place">
          <div>${tr("Position:")} <output>${placeName(l.x, l.z)}</output></div>
          <label><span>${tr("Left")}</span><input type="range" data-f="x" aria-label="${tr("Position from left to right")}" min="-1.5" max="1.5" step="0.05" value="${l.x}"><span>${tr("Right")}</span></label>
          <label><span>${tr("Down")}</span><input type="range" data-f="z" aria-label="${tr("Position from low to high")}" min="-1.5" max="1.5" step="0.05" value="${l.z}"><span>${tr("Up")}</span></label>
        </div>
        <div class="extra-nums">
          <label>Hz <input type="number" inputmode="decimal" data-f="update_hz" min="0.2" max="10" step="0.5" value="${l.update_hz}"></label>
          <label>${tr("Fade s")} <input type="number" inputmode="decimal" data-f="transition" min="0" max="5" step="0.1" value="${l.transition}"></label>
          <label>${tr("Smoothing")} <select data-f="smoothing">${SMOOTHING_LEVELS.map((o) => `<option value="${o.value}" ${(l.smoothing || "auto") === o.value ? "selected" : ""}>${tr(o.label)}</option>`).join("")}</select></label>
          <label>${tr("Max saturation %")} <input type="number" inputmode="decimal" data-f="max_saturation" min="40" max="100" step="5" placeholder="${tr("Auto")}" value="${l.max_saturation == null ? "" : Math.round(l.max_saturation * 100)}"></label>
          <label>${tr("Separate commands")} <select data-f="separate">${SEPARATE_MODES.map((o) => `<option value="${o.value}" ${(l.separate || "auto") === o.value ? "selected" : ""}>${tr(o.label)}</option>`).join("")}</select></label>
          <label>${tr("Small steps")} <select data-f="fine_steps">${SEPARATE_MODES.map((o) => `<option value="${o.value}" ${(l.fine_steps || "auto") === o.value ? "selected" : ""}>${tr(o.label)}</option>`).join("")}</select></label>
        </div>
        <small class="muted">${tr("Max saturation: Auto limits Zigbee-style (xy) lights to 80 %, whose colors would otherwise jump instead of fading; other lights are not limited.")} ${tr("Smoothing: Slow is calmest, with more delay.")} ${tr("Separate commands: sends color and brightness one after the other, for lights that pulse because they can only fade one of them at a time. Auto does this for IKEA lights on Zigbee; try Yes if another light pulses.")} ${tr("Small steps: also sends changes that are hardly visible, for a smoother look. Auto does this for ESPHome lights; try Yes for another fast light, and No if the light flickers.")}</small>
        <div class="detect">
          <button class="ghost small" data-f="detect" ${this._detect[l.entity_id]?.busy || this._state.running || !l.entity_id ? "disabled" : ""}>${this._detect[l.entity_id]?.busy ? tr("Testing… (up to 30 s)") : tr("Auto-configure")}</button>
          <small class="${this._detect[l.entity_id]?.err ? "err" : "muted"}">${esc(this._detect[l.entity_id]?.msg || (this._state.running ? tr("Stop the sync to test this light.") : tr("Briefly flashes the light, measures how fast it follows and sets Hz, fade and smoothing to match.")))}</small>
        </div>
      </div>`).join("");
    el.querySelectorAll(".extra").forEach((row) => {
      const i = Number(row.dataset.i);
      row.onclick = (e) => { if (!e.target.closest("select,input,button")) { this._selLight = i; this._renderExtras(); this._renderDiagram(); } };
      row.querySelectorAll("[data-f]").forEach((inp) => {
        const f = inp.dataset.f;
        if (f === "detect") { inp.onclick = () => this._detectRate(i); return; }
        if (f === "remove") { inp.onclick = () => { this._extras.splice(i, 1); this._selLight = 0; this._renderExtras(); this._renderDiagram(); this._renderLightsBar(); }; return; }
        const select = () => { if (this._selLight !== i) { this._selLight = i; el.querySelectorAll(".extra").forEach((r, k) => r.classList.toggle("sel", k === i)); this._renderDiagram(); } };
        inp.onfocus = select;
        if (f === "x" || f === "z") {
          inp.oninput = () => { // the diagram and the description follow while dragging
            select(); // not every phone browser focuses a slider
            const l = this._extras[i];
            l[f] = Number(inp.value);
            row.querySelector(".place output").textContent = placeName(l.x, l.z);
            this._renderDiagram(); this._renderLightsBar();
          };
          return;
        }
        inp.onchange = () => { this._extras[i][f] = f === "entity_id" || f === "smoothing" || f === "separate" || f === "fine_steps" ? inp.value : f === "max_saturation" ? (inp.value === "" ? null : Math.max(40, Math.min(100, Number(inp.value))) / 100) : Number(inp.value); if (f === "entity_id") { Object.assign(this._extras[i], this._lightSettings(inp.value)); this._renderExtras(); } this._renderDiagram(); this._renderLightsBar(); };
      });
    });
  }

  _renderDiagram() {
    const svg = this.shadowRoot.getElementById("diagram");
    if (!svg) return;
    const chans = this._state.hue_channels || [];
    const names = this.shadowRoot.getElementById("huenames");
    if (names) names.textContent = chans.some((c) => c.name) ? tr("Hue lights: {names}", { names: chans.map(lightName).join(", ") }) : "";
    const A = 16 / 9; // TVs are wide: x in -1..1 spans the screen width, z in -1..1 its height
    svg.setAttribute("viewBox", `${-1.6 * A} -1.6 ${3.2 * A} 3.2`);
    // SVG y grows downward; Hue/our z grows upward.
    svg.innerHTML = `
      <rect x="${-A}" y="-1" width="${2 * A}" height="2" rx="0.05" class="tv"/>
      <text x="0" y="0.05" class="tvlabel">${tr("TV")}</text>
      ${chans.map((c) => `<circle cx="${c.x * A}" cy="${-c.z}" r="0.09" class="hue"/><text x="${c.x * A}" y="${-c.z - 0.13}" class="lbl">${c.id}</text>`).join("")}
      ${this._extras.map((l, i) => `<rect x="${l.x * A - 0.09}" y="${-l.z - 0.09}" width="0.18" height="0.18" class="extra ${i === this._selLight ? "sel" : ""}"/>`).join("")}`;
    svg.onclick = (e) => {
      if (!this._extras.length) return;
      const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY;
      const p = pt.matrixTransform(svg.getScreenCTM().inverse());
      const l = this._extras[this._selLight] || this._extras[0];
      l.x = Math.round(Math.max(-1.5, Math.min(1.5, p.x / A)) * 20) / 20;
      l.z = Math.round(Math.max(-1.5, Math.min(1.5, -p.y)) * 20) / 20;
      this._renderExtras(); this._renderDiagram(); this._renderLightsBar();
    };
  }
}

// Built for a phone first (one column, large touch targets, no horizontal scrolling); wider screens just get more room.
const CSS = `
  * { box-sizing: border-box; }
  :host { display:block; background: var(--primary-background-color); min-height:100vh; color: var(--primary-text-color); font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); overflow-x:hidden; }
  .toolbar { display:flex; align-items:center; height:56px; padding:0 8px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); position:sticky; top:0; z-index:6; }
  .title { font-size:20px; margin-left:8px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .title { flex:1; }
  #entries { margin:0 8px; min-width:0; }
  #entries select { max-width:46vw; min-height:40px; }
  .wrap { max-width:820px; margin:0 auto; padding:10px; display:grid; gap:12px; }
  .card { min-width:0; background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); box-shadow: var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.2)); padding:14px; }
  .ctl { position:sticky; top:56px; z-index:5; padding:10px 12px; }
  .ctl-main { display:flex; align-items:center; gap:12px; }
  .ctl-text { display:flex; flex-direction:column; min-width:0; flex:1; }
  .ctl-text b { font-size:16px; overflow-wrap:anywhere; }
  .ctl-text .muted { font-size:12px; overflow-wrap:anywhere; }
  .h { font-size:17px; font-weight:500; margin-bottom:6px; display:flex; gap:8px; align-items:center; justify-content:space-between; flex-wrap:wrap; }
  .sub { font-weight:500; margin:18px 0 8px; color: var(--secondary-text-color); }
  .muted { color: var(--secondary-text-color); }
  .about { margin:-4px 0 12px; }
  .about:empty { display:none; }
  .err { color: var(--error-color); }
  .tag { font-size:12px; padding:2px 10px; border-radius:99px; border:1px solid var(--divider-color); color: var(--secondary-text-color); }
  .tag.on { border-color: var(--primary-color); color: var(--primary-color); }

  button { font: inherit; border:none; border-radius:10px; padding:0 16px; min-height:44px; cursor:pointer; background: var(--primary-color); color: var(--text-primary-color, #fff); }
  button.small { min-height:34px; padding:0 12px; font-size:14px; }
  button.ghost { background: transparent; color: var(--primary-color); border:1px solid var(--divider-color); }
  button.danger { background: var(--error-color); }
  button.icon { padding:0; width:44px; flex:none; }
  button.run { font-size:17px; min-width:112px; min-height:52px; flex:none; }
  button.run.on { background: var(--error-color); }
  button[disabled] { opacity:.6; cursor:wait; }
  .row.btns { display:flex; gap:8px; margin-top:12px; align-items:center; }
  .row.wrapbtns { flex-wrap:wrap; }

  .chips { display:flex; gap:10px; overflow-x:auto; padding:2px 2px 8px; margin:0 -2px; scroll-snap-type:x proximity; -webkit-overflow-scrolling:touch; }
  .chip { flex:none; scroll-snap-align:start; display:flex; align-items:stretch; border:2px solid var(--divider-color); border-radius:12px; overflow:hidden; background: var(--card-background-color); }
  .chip.active { border-color: var(--primary-color); background: color-mix(in srgb, var(--primary-color) 12%, var(--card-background-color)); }
  .chip.editing:not(.active) { border-style:dashed; border-color: var(--secondary-text-color); }
  .chip-main { display:flex; flex-direction:column; align-items:flex-start; gap:2px; background:none; color: var(--primary-text-color); border-radius:0; padding:8px 12px; min-height:56px; min-width:110px; text-align:left; }
  .chip-edit { background:none; color: var(--secondary-text-color); border-radius:0; padding:0 12px; min-height:56px; border-left:1px solid var(--divider-color); }
  .pname { font-weight:500; font-size:15px; white-space:nowrap; }
  .pmeta { font-size:11px; color: var(--secondary-text-color); white-space:nowrap; }

  .slider { margin:12px 0; }
  .slider .top { display:flex; justify-content:space-between; align-items:baseline; gap:8px; }
  .slider output { font-variant-numeric: tabular-nums; font-weight:500; white-space:nowrap; }
  .slider input[type=range] { width:100%; height:34px; margin:0; accent-color: var(--primary-color); touch-action: pan-y; }
  .slider small, .field small { display:block; font-size:12px; color: var(--secondary-text-color); margin-top:2px; }
  .field { margin:12px 0; }
  #pausecolor { padding:4px; cursor:pointer; }
  .slider input.kelvin { appearance:none; -webkit-appearance:none; height:14px; margin:10px 0; border-radius:99px; background:linear-gradient(to right,#ff8a12,#ffb46b,#ffd9b0,#fff1e4,#fff9fd,#dfe8ff); }
  .slider input.kelvin::-webkit-slider-thumb { -webkit-appearance:none; width:24px; height:24px; border-radius:50%; background:#fff; border:3px solid var(--primary-color); }
  .slider input.kelvin::-moz-range-thumb { width:18px; height:18px; border-radius:50%; background:#fff; border:3px solid var(--primary-color); }
  .picker { position:relative; }
  .picker > summary { min-height:44px; box-sizing:border-box; padding:6px 10px; border:1px solid var(--divider-color); border-radius:8px; font-weight:400; }
  .picker > summary::before { content:none; }
  .picker > summary::after { content:"▾"; margin-left:auto; padding-left:8px; color: var(--secondary-text-color); }
  .picker[open] > summary { border-color: var(--primary-color); }
  #pause-chosen { display:flex; flex-wrap:wrap; gap:6px; min-width:0; }
  .pick { display:inline-flex; align-items:center; gap:6px; max-width:100%; padding-left:12px; border-radius:99px; background: var(--secondary-background-color); overflow-wrap:anywhere; }
  .pick .tag, #pause-list .tag { white-space:nowrap; flex:none; }
  .pick button { background:none; color: var(--secondary-text-color); min-height:32px; padding:0 12px 0 6px; flex:none; }
  #pause-list { position:absolute; z-index:5; left:0; right:0; top:calc(100% + 4px); max-height:300px; overflow-y:auto; padding:4px; border:1px solid var(--divider-color); border-radius:8px; background: var(--card-background-color); box-shadow:0 4px 16px rgba(0,0,0,.35); }
  #pause-list > .muted { padding:10px; }
  #pause-list button { display:flex; align-items:center; gap:10px; width:100%; min-height:48px; padding:6px 10px; text-align:left; background:none; color: var(--primary-text-color); border-radius:6px; }
  #pause-list button:hover { background: var(--secondary-background-color); }
  .check { width:18px; flex:none; color: var(--primary-color); font-weight:700; }
  .who { flex:1; min-width:0; overflow-wrap:anywhere; }
  .who small { margin:0; }
  .field label { display:block; margin-bottom:6px; }
  select, input:not([type=range]):not([type=file]) { width:100%; min-height:44px; font:inherit; font-size:16px; padding:0 10px; border:1px solid var(--divider-color); border-radius:8px; background: var(--card-background-color); color: var(--primary-text-color); }

  details > summary { cursor:pointer; min-height:44px; display:flex; align-items:center; font-weight:500; list-style:none; }
  details > summary::-webkit-details-marker { display:none; }
  details > summary::before { content:"▸"; display:inline-block; width:20px; transition: transform .15s; }
  details[open] > summary::before { transform: rotate(90deg); }
  details.adv { margin-top:8px; border-top:1px solid var(--divider-color); padding-top:4px; }
  .fold { padding-top:4px; padding-bottom:4px; }
  .fold[open] { padding-bottom:14px; }

  #notes { display:grid; gap:12px; } #notes:not(:has(.note)) { display:none; }
  .note { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:8px 12px; font-size:14px; }
  .note span { flex:1 1 200px; } .note.bad { border-left:4px solid var(--error-color); }
  .note.ask span { flex-basis:300px; } .answers { display:flex; gap:8px; } .thanks { display:block; padding:14px; }
  #report, .sent { white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; line-height:1.5; padding:10px 12px; margin:8px 0; border-radius:8px; background: var(--secondary-background-color); user-select:text; }
  .btns + .muted { margin-top:8px; }
  a.button { display:inline-flex; align-items:center; min-height:44px; padding:0 16px; border-radius:10px; text-decoration:none; background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .scrollx { overflow-x:auto; }
  .net { margin-top:12px; } .net table { border-collapse:collapse; width:100%; min-width:460px; margin:8px 0; font-variant-numeric: tabular-nums; }
  .net th, .net td { padding:6px 8px; text-align:right; border-bottom:1px solid var(--divider-color); } .net th:first-child, .net td:first-child { text-align:left; }
  .net th { font-size:12px; font-weight:500; color: var(--secondary-text-color); }
  .verdict { padding:8px 12px; border-radius:8px; border-left:4px solid var(--divider-color); background: var(--secondary-background-color); }
  .verdict.excellent, .verdict.good { border-left-color: #43a047; } .verdict.fair { border-left-color: #fb8c00; } .verdict.poor, .verdict.unreachable { border-left-color: var(--error-color); }

  svg { display:block; width:100%; max-width:520px; aspect-ratio:16 / 9; background: var(--secondary-background-color); border-radius:10px; cursor: crosshair; touch-action: manipulation; }
  svg .tv { fill: #222; stroke: var(--divider-color); stroke-width:0.02; }
  svg .tvlabel { fill:#888; font-size:0.2px; text-anchor:middle; }
  svg .hue { fill: #4a90e2; } svg .lbl { fill: var(--primary-text-color); font-size:0.14px; text-anchor:middle; }
  svg .extra { fill: #f5a623; } svg .extra.sel { stroke: var(--primary-text-color); stroke-width:0.03; }
  div.extra { padding:10px; border-radius:10px; border:1px solid var(--divider-color); margin-bottom:8px; }
  div.extra.sel { border-color: var(--primary-color); }
  .extra-top { display:flex; gap:8px; align-items:center; }
  .detect { margin-top:10px; display:flex; flex-direction:column; align-items:flex-start; gap:6px; }
  .detect small { font-size:12px; overflow-wrap:anywhere; }
  .place { margin-top:10px; font-size:14px; }
  .place output { font-weight:500; }
  .place label { display:flex; align-items:center; gap:8px; font-size:12px; color: var(--secondary-text-color); }
  .place label span { width:54px; flex:none; } .place label span:last-child { text-align:right; }
  .place input[type=range] { flex:1; min-width:0; height:38px; margin:0; accent-color: var(--primary-color); touch-action: pan-y; }
  .extra-nums { display:grid; grid-template-columns: repeat(2, 1fr); gap:8px; margin-top:8px; }
  .extra-nums label.wide { grid-column: 1 / -1; }
  .extra-nums label { font-size:12px; color: var(--secondary-text-color); display:flex; flex-direction:column; gap:4px; }

  .inline { display:flex; gap:8px; } .inline input { flex:1; min-width:0; } .inline button { flex:none; }
  .sub.first { margin-top:4px; }
  .savebar { display:flex; align-items:center; gap:8px; margin-top:16px; padding-top:12px; border-top:1px solid var(--divider-color); }
  .savebar span { flex:1; font-size:14px; } .savebar .dirty { color: var(--primary-color); font-weight:500; }
  button[disabled]:not(.run) { opacity:.45; cursor:default; }

  @media (min-width: 700px) {
    .wrap { padding:16px; gap:16px; }
    .extra-nums { grid-template-columns: repeat(4, 1fr); }
    .chips { flex-wrap:wrap; overflow:visible; }
  }
`;

// After an update the page may still have the old panel; the new one is used once the page is loaded again.
if (!customElements.get("ambilight-hue-panel")) customElements.define("ambilight-hue-panel", AmbilightHuePanel);
