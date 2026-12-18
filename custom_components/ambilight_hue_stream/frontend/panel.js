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
const TV_STYLE_KEYS = ["brightness", "min_brightness"];

const SOURCES = [
  { value: "video", label: "Custom (from video)", hint: "Colors come from the screen edges and are shaped by the sliders below." },
  { value: "tv_style", label: "TV Ambilight Style", hint: "Follows the Ambilight style chosen on the TV (Standard, Cinema, Sports, Game), its Ambilight brightness and saturation, and turns off when the TV's Ambilight is off. Only min/max brightness are set here. Music (audio) styles fall back to Standard; a fixed color shows as warm white." },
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
// A position in words, as seen from the sofa. The screen's edges are at -1 and 1.
const placeName = (x, z) => {
  const step = (v) => (v < -1.05 ? 0 : v < -0.33 ? 1 : v <= 0.33 ? 2 : v <= 1.05 ? 3 : 4);
  return `${["Below the TV", "Lower part", "Middle height", "Upper part", "Above the TV"][step(z)]}, ${["left of the TV", "left side", "center", "right side", "right of the TV"][step(x)]}`;
};
const AUTO_MODES = [
  { value: "off", label: "Off (start and stop yourself)", short: "Off" },
  { value: "tv_on", label: "When the TV turns on", short: "With the TV", hint: "Starts with any input or app, and stops when the TV goes to standby. If you stop it yourself, it stays stopped until the TV has been off." },
  { value: "hdmi", label: "Only on HDMI inputs", short: "On HDMI inputs", hint: "Stops on standby, and when the TV shows an app or another input. If you stop it yourself, it stays stopped until the TV leaves HDMI or has been off." },
];
const TV_INPUTS = { hdmi1: "HDMI 1", hdmi2: "HDMI 2", hdmi3: "HDMI 3", hdmi4: "HDMI 4", app: "Apps (Google TV, streaming)", other: "Other inputs (TV tuner)" };
const lightName = (c) => (c.name ? `${c.id} · ${c.name}` : `Light ${c.id}`);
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
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = hass;
  }
  set narrow(v) { this._narrow = v; const mb = this.shadowRoot?.querySelector("ha-menu-button"); if (mb) mb.narrow = v; }
  set panel(p) { this._entryId = p?.config?.entry_id; }

  _msg(type, extra = {}) {
    return this._hass.connection.sendMessagePromise({ type: `${D}/${type}`, entry_id: this._entryId, ...extra });
  }

  async _init() {
    try {
      this._apply(await this._msg("get"));
      this._unsub = await this._hass.connection.subscribeMessage((ev) => {
        this._onUpdate({ ...this._state, ...ev, lights: this._state?.lights });
      }, { type: `${D}/subscribe`, entry_id: this._entryId });
    } catch (e) {
      this.shadowRoot.innerHTML = `<p style="padding:24px">Ambilight TV + Hue Sync: ${esc(e.message || e)}</p>`;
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
    this._renderAuto();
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
    return confirm(`You have unsaved changes (${this._lightsDirty() ? "lights" : "name"}). Discard them?`);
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
      alert(e.message || String(e));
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
    } catch (e) { alert(e.message || String(e)); }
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
      alert(`Could not save: ${e.message || e}`);  // e.g. a user who is not an administrator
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

  async _createPreset(base, label) {
    const name = prompt(label, base);
    if (!name || !name.trim()) return;
    if (!this._confirmDiscard()) return;
    await this._flush();
    const preset = base === "New preset" ? { name: name.trim(), source: "video" } : { ...this._draft, extra_lights: structuredClone(this._extras), name: name.trim() };
    const r = await this._msg("save", { preset_id: null, preset });
    this._editId = r.preset_id;
    this._apply(r);
  }
  _newPreset() { return this._createPreset("New preset", "Name of the new preset (starts from the default settings):"); }
  _duplicatePreset() { return this._createPreset(`${this._draft.name} copy`, "Name of the copy:"); }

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
      if (!list || !list.length) throw new Error("This file contains no presets.");
      if (!this._confirmDiscard()) return;
      await this._flush();
      const r = await this._msg("import", { presets: list });
      this._editId = r.added[r.added.length - 1];
      this._apply(r);
      alert(`Imported ${r.added.length} preset(s).` + (r.dropped_lights ? ` ${r.dropped_lights} non-Hue light(s) were left out because they do not exist in this Home Assistant.` : ""));
    } catch (e) {
      alert(`Import failed: ${e.message || e}`);
    }
  }

  async _reset() {
    if (!confirm("Reset all presets to the built-in defaults?")) return;
    this._cancelSave();
    try {
      const state = await this._msg("reset");
      this._editId = state.active;
      this._apply(state);
    } catch (e) { alert(e.message || String(e)); }
  }

  // ---------- render ----------
  // The page is built once; later updates only redraw the parts that changed, so the scroll position and the
  // open / closed sections survive.
  _render() {
    if (!this._built) {
      this.shadowRoot.innerHTML = `
        <style>${CSS}</style>
        <div class="toolbar"><ha-menu-button></ha-menu-button><div class="title">Ambilight TV + Hue Sync</div></div>
        <div class="wrap">
          <div class="card ctl" id="status"></div>
          <div class="card"><div class="h">Presets</div><div class="chips" id="presets"></div></div>
          <details class="card fold" id="auto-fold"><summary><span>Automatic start <span class="muted" id="auto-now"></span></span></summary><div id="auto"></div></details>
          <div class="card" id="editor"></div>
          <details class="card fold" id="lights-fold"><summary>Light positions &amp; non-Hue lights</summary><div id="lights"></div></details>
          <details class="card fold" id="manage"><summary>Manage presets</summary><div id="manage-body"></div></details>
          <details class="card fold" id="nettest-fold"><summary>Connection test</summary><div id="nettest"></div></details>
        </div>`;
      const mb = this.shadowRoot.querySelector("ha-menu-button");
      mb.hass = this._hass; mb.narrow = this._narrow;
      this._built = true;
    }
    this._renderStatus();
    this._renderAuto();
    this._renderNetTest();
    this._renderPresets();
    this._renderEditor();
    this._renderLights();
    this._renderManage();
    const lf = this.shadowRoot.getElementById("lights-fold");
    lf.open = this._lightsOpen;
    lf.ontoggle = () => { this._lightsOpen = lf.open; if (lf.open) this._renderDiagram(); };
  }

  _renderStatus() {
    const el = this.shadowRoot.getElementById("status");
    if (!el) return;
    const s = this._state;
    const st = s.stats || {};
    const text = s.running ? (s.reconnecting ? "Reconnecting to the Hue bridge…" : "Streaming") : s.error ? "Stopped: " + s.error : "Stopped";
    const tvAmb = s.tv_style
      ? s.tv_style.category === "off" ? "TV Ambilight off" : s.tv_style.category === "video" ? "Follow video · " + s.tv_style.name : s.tv_style.category === "audio" ? "Music (shown as Standard)" : "Fixed color (shown as warm white)"
      : "";
    const facts = [`Preset: ${s.presets[s.active]?.name ?? "—"}`, s.tv_source ? `Source: ${s.tv_source}` : "", tvAmb, st.tv_reads_per_s ? `${st.tv_reads_per_s}/s · ${st.tv_read_median_ms} ms` : ""].filter(Boolean);
    this._setHtml(el, `
      <div class="ctl-main">
        <button class="run ${s.running ? "on" : ""}" id="run" ${this._runBusy ? "disabled" : ""}>${s.running ? "■ Stop" : "▶ Start"}</button>
        <div class="ctl-text"><b class="${s.error && !s.running ? "err" : ""}">${esc(text)}</b>
          <span class="muted">${facts.map(esc).join(" · ")}</span></div>
      </div>`);
    el.querySelector("#run").onclick = () => this._toggleRun();
  }

  // The same options as under Configure on the integration; every choice is saved right away.
  _renderAuto() {
    const el = this.shadowRoot.getElementById("auto");
    const a = this._state.auto;
    if (!el || !a) return;
    const mode = AUTO_MODES.find((m) => m.value === a.mode) || AUTO_MODES[0];
    this.shadowRoot.getElementById("auto-now").textContent = `· ${mode.short}`;
    const off = a.has_adb ? "" : "disabled";
    this._setHtml(el, `
      <div class="field"><label for="auto-mode">Start and stop automatically</label>
        <select id="auto-mode">${AUTO_MODES.map((m) => `<option value="${m.value}" ${m === mode ? "selected" : ""} ${m.value === "hdmi" ? off : ""}>${m.label}</option>`).join("")}</select>
        <small>${mode.hint ?? ""}</small></div>
      <div class="sub">Preset per input <span class="muted">(activated when the TV switches to that input)</span></div>
      ${a.has_adb ? "" : `<div class="muted">The TV source sensor (ADB) is switched off, so the TV's input is not known. HDMI inputs and a preset per input need it; it is chosen when the integration is added.</div>`}
      ${Object.entries(TV_INPUTS).map(([k, name]) => `<div class="field"><label for="auto-${k}">${name}${a.input === k ? ` <span class="tag on">now</span>` : ""}</label>
        <select id="auto-${k}" data-input="${k}" ${off}><option value="">Keep the active preset</option>${Object.entries(this._state.presets).map(([id, p]) => `<option value="${esc(id)}" ${a.presets[k] === id ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></div>`).join("")}`);
    el.querySelectorAll("select").forEach((s) => {
      s.onchange = () => this._setAuto(s.dataset.input ? { presets: { [s.dataset.input]: s.value || null } } : { mode: s.value });
    });
  }

  async _setAuto(change) {
    try {
      this._state = { ...this._state, auto: (await this._msg("set_auto", change)).auto };
    } catch (e) {
      this.shadowRoot.getElementById("auto")._html = null; // put the old choice back
      alert(`Could not save: ${e.message || e}`);
    }
    this._renderAuto();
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
      <div class="muted">Measures how quickly the TV and the Hue bridge answer from Home Assistant. A slow or unstable connection adds delay to the lights; a wired (Ethernet) connection to the TV is the most responsive.</div>
      <div class="row btns"><button id="nettest-run" ${busy ? "disabled" : ""}>${busy ? "Testing… (about 10 s)" : "Run test"}</button>
        ${this._netErr ? `<span class="err">${esc(this._netErr)}</span>` : ""}</div>
      ${r ? `<div class="net">
        <div class="verdict ${esc(r.rating)}"><b>${verdict.title}</b> ${verdict.text}${r.added_delay_ms != null ? ` Estimated delay added by the network: about <b>${Math.round(r.added_delay_ms)} ms</b>.` : ""}</div>
        <div class="scrollx"><table><thead><tr><th></th><th>Replies</th><th>Loss</th><th>Min ms</th><th>Median ms</th><th>95% ms</th><th>Max ms</th><th>Jitter ms</th></tr></thead><tbody>
          ${row(r.tv_ping.method === "icmp" ? "TV ping" : "TV connect time", r.tv_ping)}
          ${row("TV Ambilight read", r.tv_read)}
          ${row("Hue bridge", r.bridge)}
        </tbody></table></div>
        <div class="muted">Tested ${new Date(r.finished * 1000).toLocaleTimeString()}. "TV Ambilight read" is the request the stream makes about 25 times a second; its 95th percentile matters most for smoothness.</div>
      </div>` : ""}`;
    el.querySelector("#nettest-run").onclick = () => this._runNetTest();
  }

  async _runNetTest() {
    this._netBusy = true; this._netErr = null; this._renderNetTest();
    try { this._net = await this._msg("connection_test"); } catch (e) { this._netErr = e.message || String(e); }
    this._netBusy = false; this._renderNetTest();
  }

  _presetMeta(p) {
    if (p.source === "tv_style") return `TV style · ${p.min_brightness}–${p.brightness}%`;
    return `${p.min_brightness}–${p.brightness}%${p.extra_lights.length ? ` · +${p.extra_lights.length} non-Hue` : ""}`;
  }

  _renderPresets() {
    const el = this.shadowRoot.getElementById("presets");
    if (!el) return;
    const s = this._state;
    this._setHtml(el, Object.entries(s.presets).map(([id, p]) => `
      <div class="chip ${id === s.active ? "active" : ""} ${id === this._editId ? "editing" : ""}" data-id="${esc(id)}">
        <button class="chip-main" data-act="activate"><span class="pname">${esc(p.name)}</span><span class="pmeta">${esc(this._presetMeta(p))}</span></button>
        <button class="chip-edit" data-act="edit" title="Edit this preset without activating it" aria-label="Edit ${esc(p.name)}">✎</button>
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
    el.innerHTML = `<span>Settings · <b>${esc(this._draft.name)}</b></span>${active ? `<span class="tag on">active</span>` : `<button class="small" id="activate-edited">Activate</button>`}`;
    const b = el.querySelector("#activate-edited");
    if (b) b.onclick = () => this._activate(this._editId);
  }

  _sliderHtml(t, d) {
    return `<div class="slider">
      <div class="top"><span>${t.label}</span><output>${d[t.key]}${t.unit ? " " + t.unit : ""}</output></div>
      <input type="range" data-k="${t.key}" min="${t.min}" max="${t.max}" step="${t.step}" value="${d[t.key]}" aria-label="${t.label}">
      <small>${t.hint}</small></div>`;
  }

  _selectHtml(id, label, options, value, hint) {
    return `<div class="field"><label for="${id}">${label}</label>
      <select id="${id}">${options.map((o) => `<option value="${o.value}" ${o.value === value ? "selected" : ""}>${o.label}</option>`).join("")}</select>
      <small>${hint ?? ""}</small></div>`;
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
      ${basic.map((t) => this._sliderHtml(t, d)).join("")}
      ${this._selectHtml("darkc", "Ambilight on dark content", DARK_CONTENT, d.dark_content,
        "Glow kept on very dark scenes: Off turns the lights off, Low / Medium / High keep a dim glow in the scene color. Same values as the TV setting of the same name.")}
      <details class="adv" id="adv" ${this._advOpen ? "open" : ""}>
        <summary>Advanced settings</summary>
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
      <div class="sub first">Light positions <span class="muted">(as seen from the sofa; tap the diagram to move the selected non-Hue light)</span></div>
      <svg id="diagram" viewBox="-2.84 -1.6 5.69 3.2"></svg>
      <small class="muted" id="huenames"></small>
      <div class="row btns"><button class="ghost" id="refreshpos">Refresh Hue light positions</button></div>
      <div class="sub">Non-Hue lights <span class="muted">(regular light commands, ~0.3–0.5 s latency)</span></div>
      <div id="extras"></div>
      <div class="row btns"><button class="ghost" id="addlight">+ Add light</button></div>
      <div class="savebar" id="lightsbar"></div>`;
    el.querySelector("#addlight").onclick = () => {
      const lights = this._state.lights || [];
      this._extras.push({ entity_id: lights[0]?.entity_id || "", x: 1, z: 0, update_hz: 5, transition: 0.3, smoothing: "auto", max_saturation: null, separate: "auto" });
      this._selLight = this._extras.length - 1;
      this._renderExtras(); this._renderDiagram(); this._renderLightsBar();
    };
    el.querySelector("#refreshpos").onclick = async () => this._apply(await this._msg("refresh_positions"), true);
    this._renderExtras();
    this._renderDiagram();
    this._renderLightsBar();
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
      for (const row of this._extras.filter((x) => x.entity_id === id)) Object.assign(row, { update_hz: sg.update_hz, transition: sg.transition, smoothing: sg.smoothing, max_saturation: sg.max_saturation });
      const applied = `Set: ${sg.update_hz} Hz, fade ${sg.transition} s, smoothing ${sg.smoothing === "auto" ? "Auto" : "Normal"}, max saturation Auto${r.gamut_limited ? " (80 % for this light)" : " (no limit)"}. Save to keep it.`;
      const worst = r.steps[r.steps.length - 1];
      this._detect[id] = { msg: r.limit_found
        ? `Keeps up at ${r.recommended} Hz; at ${worst.rate} Hz it fell behind (${worst.echoed_pct}% of commands confirmed, ${worst.ack_p95_ms ?? "no"} ms answer). ${applied}`
        : r.capped_at
          ? `Kept up at ${r.recommended} Hz, the most tried for this kind of light (Zigbee or another mesh): Home Assistant cannot see when the mesh falls behind, and 10 Hz has been seen to. ${applied}`
          : `Kept up at every rate tried, up to ${r.recommended} Hz. ${applied} This only measures what Home Assistant sees; if the light still flickers, lower the rate.` };
    } catch (e) {
      this._detect[id] = { err: true, msg: e.message || String(e) };
    }
  }

  _renderLightsBar() {
    const el = this.shadowRoot.getElementById("lightsbar");
    if (!el) return;
    const dirty = this._lightsDirty();
    el.innerHTML = `<span class="${dirty ? "dirty" : "muted"}">${dirty ? "Unsaved changes" : "All changes saved"}</span>
      <button class="ghost" id="lights-discard" ${dirty ? "" : "disabled"}>Discard</button>
      <button id="lights-save" ${dirty ? "" : "disabled"}>Save</button>`;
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
      <div class="field"><label for="pick">Preset being edited</label>
        <select id="pick">${presets.map(([id, p]) => `<option value="${esc(id)}" ${id === this._editId ? "selected" : ""}>${esc(p.name)}${id === this._state.active ? " (active)" : ""}</option>`).join("")}</select></div>
      <div class="field"><label for="pname">Name</label>
        <div class="inline"><input id="pname" data-id="${esc(this._editId)}" data-saved="${esc(d.name)}" value="${esc(d.name)}" maxlength="40"><button id="rename" disabled>Save</button></div></div>
      <div class="row btns wrapbtns">
        <button id="new">+ New</button>
        <button class="ghost" id="dup">Duplicate…</button>
        <button class="ghost" id="export">Export</button>
        <button class="danger" id="del">Delete</button>
      </div>
      <div class="sub">All presets</div>
      <div class="row btns wrapbtns">
        <button class="ghost" id="import">Import…</button>
        <button class="ghost" id="exportall">Export all</button>
        <button class="ghost" id="reset">Reset to defaults</button>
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
      if (!confirm(`Delete preset "${d.name}"?`)) return;
      this._cancelSave(); // a late save would bring the preset back
      try { this._apply(await this._msg("delete", { preset_id: this._editId })); }
      catch (e) { alert(e.message || String(e)); }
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
    el.innerHTML = `<div class="sub">TV zone per Hue light</div>` + chans.map((c) => {
      const auto = defaultZone(c.x, c.z);
      const key = c.key || String(c.id);
      const cur = d.native_zones[key] ?? d.native_zones[String(c.id)];
      return `<div class="field"><label>${esc(lightName(c))} <small>${placeName(c.x, c.z)}</small></label>
        <select data-ch="${esc(key)}" data-id="${c.id}"><option value="" ${cur === undefined ? "selected" : ""}>Auto – ${NATIVE_ZONE_NAMES[auto]}</option>
        ${NATIVE_ZONE_NAMES.map((n, k) => `<option value="${k}" ${cur === k ? "selected" : ""}>${n}</option>`).join("")}</select></div>`;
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
    if (!this._extras.length) { el.innerHTML = `<div class="muted">None in this preset.</div>`; return; }
    el.innerHTML = this._extras.map((l, i) => `
      <div class="extra ${i === this._selLight ? "sel" : ""}" data-i="${i}">
        <div class="extra-top">
          <select data-f="entity_id">${lights.some((o) => o.entity_id === l.entity_id) ? "" : `<option value="${esc(l.entity_id)}" selected>${esc(l.entity_id || "—")} (not available)</option>`}${lights.map((o) => `<option value="${esc(o.entity_id)}" ${o.entity_id === l.entity_id ? "selected" : ""}>${esc(o.name)}</option>`).join("")}</select>
          <button class="ghost icon" data-f="remove" aria-label="Remove this light">✕</button>
        </div>
        <div class="place">
          <div>Position: <output>${placeName(l.x, l.z)}</output></div>
          <label><span>Left</span><input type="range" data-f="x" aria-label="Position from left to right" min="-1.5" max="1.5" step="0.05" value="${l.x}"><span>Right</span></label>
          <label><span>Low</span><input type="range" data-f="z" aria-label="Position from low to high" min="-1.5" max="1.5" step="0.05" value="${l.z}"><span>High</span></label>
        </div>
        <div class="extra-nums">
          <label>Hz <input type="number" inputmode="decimal" data-f="update_hz" min="0.2" max="10" step="0.5" value="${l.update_hz}"></label>
          <label>Fade s <input type="number" inputmode="decimal" data-f="transition" min="0" max="5" step="0.1" value="${l.transition}"></label>
          <label>Smoothing <select data-f="smoothing">${SMOOTHING_LEVELS.map((o) => `<option value="${o.value}" ${(l.smoothing || "auto") === o.value ? "selected" : ""}>${o.label}</option>`).join("")}</select></label>
          <label>Max saturation % <input type="number" inputmode="decimal" data-f="max_saturation" min="40" max="100" step="5" placeholder="Auto" value="${l.max_saturation == null ? "" : Math.round(l.max_saturation * 100)}"></label>
          <label>Separate commands <select data-f="separate">${SEPARATE_MODES.map((o) => `<option value="${o.value}" ${(l.separate || "auto") === o.value ? "selected" : ""}>${o.label}</option>`).join("")}</select></label>
        </div>
        <small class="muted">Max saturation: Auto limits Zigbee-style (xy) lights to 80 %, whose colors would otherwise jump instead of fading; other lights are not limited. Smoothing: Slow is calmest, with more delay. Separate commands: sends color and brightness one after the other, for lights that pulse because they can only fade one of them at a time. Auto does this for IKEA lights on Zigbee; try Yes if another light pulses.</small>
        <div class="detect">
          <button class="ghost small" data-f="detect" ${this._detect[l.entity_id]?.busy || this._state.running || !l.entity_id ? "disabled" : ""}>${this._detect[l.entity_id]?.busy ? "Testing… (up to 30 s)" : "Auto-configure"}</button>
          <small class="${this._detect[l.entity_id]?.err ? "err" : "muted"}">${esc(this._detect[l.entity_id]?.msg || (this._state.running ? "Stop the sync to test this light." : "Briefly flashes the light, measures how fast it follows and sets Hz, fade and smoothing to match."))}</small>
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
        inp.onchange = () => { this._extras[i][f] = f === "entity_id" || f === "smoothing" || f === "separate" ? inp.value : f === "max_saturation" ? (inp.value === "" ? null : Math.max(40, Math.min(100, Number(inp.value))) / 100) : Number(inp.value); this._renderDiagram(); this._renderLightsBar(); };
      });
    });
  }

  _renderDiagram() {
    const svg = this.shadowRoot.getElementById("diagram");
    if (!svg) return;
    const chans = this._state.hue_channels || [];
    const names = this.shadowRoot.getElementById("huenames");
    if (names) names.textContent = chans.some((c) => c.name) ? `Hue lights: ${chans.map(lightName).join(", ")}` : "";
    const A = 16 / 9; // TVs are wide: x in -1..1 spans the screen width, z in -1..1 its height
    svg.setAttribute("viewBox", `${-1.6 * A} -1.6 ${3.2 * A} 3.2`);
    // SVG y grows downward; Hue/our z grows upward.
    svg.innerHTML = `
      <rect x="${-A}" y="-1" width="${2 * A}" height="2" rx="0.05" class="tv"/>
      <text x="0" y="0.05" class="tvlabel">TV</text>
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
  .field label { display:block; margin-bottom:6px; }
  select, input:not([type=range]):not([type=file]) { width:100%; min-height:44px; font:inherit; font-size:16px; padding:0 10px; border:1px solid var(--divider-color); border-radius:8px; background: var(--card-background-color); color: var(--primary-text-color); }

  details > summary { cursor:pointer; min-height:44px; display:flex; align-items:center; font-weight:500; list-style:none; }
  details > summary::-webkit-details-marker { display:none; }
  details > summary::before { content:"▸"; display:inline-block; width:20px; transition: transform .15s; }
  details[open] > summary::before { transform: rotate(90deg); }
  details.adv { margin-top:8px; border-top:1px solid var(--divider-color); padding-top:4px; }
  .fold { padding-top:4px; padding-bottom:4px; }
  .fold[open] { padding-bottom:14px; }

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
  .place label span { width:32px; flex:none; } .place label span:last-child { text-align:right; }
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

customElements.define("ambilight-hue-panel", AmbilightHuePanel);
