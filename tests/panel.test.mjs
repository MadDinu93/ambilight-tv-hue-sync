// The panel's handling of unsaved changes. Run with: node --test tests/panel.test.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

let Panel;
const alerts = [];
globalThis.HTMLElement = class { attachShadow() { this.shadowRoot = { getElementById: () => null, querySelector: () => null }; } };
globalThis.customElements = { define: (_, cls) => { Panel = cls; } };
globalThis.alert = (m) => alerts.push(m);
globalThis.confirm = () => true;
(0, eval)(fs.readFileSync(new URL("../custom_components/ambilight_hue_stream/frontend/panel.js", import.meta.url), "utf8"));

const preset = (name, more = {}) => ({ name, brightness: 50, gain: 2, extra_lights: [], ...more });
const state = (presets = { a: preset("A"), b: preset("B") }, more = {}) => ({ running: true, active: "a", presets, ...more });

function open(answers = {}) {
  const p = new Panel();
  p.sent = [];
  p.drawn = [];
  for (const f of ["_render", "_renderEditor", "_renderLights", "_renderManage"]) p[f] = () => p.drawn.push(f);
  p._msg = async (type, extra) => {
    p.sent.push([type, structuredClone(extra)]);
    const a = answers[type];
    if (a instanceof Error) throw a;
    return structuredClone(typeof a === "function" ? a(extra) : a ?? state());
  };
  p._apply(state());
  return p;
}

test("Start / Stop keeps unsaved lights and saves a pending slider", async () => {
  let saved = state().presets;
  const p = open({
    save: (x) => { saved = { ...saved, [x.preset_id]: x.preset }; return state(saved); },
    run: () => state(saved, { running: false }),
  });
  p._extras.push({ entity_id: "light.new" });
  p._draft.brightness = 80;
  p._savePending = true;
  await p._toggleRun();
  assert.deepEqual(p.sent.map((x) => x[0]), ["save", "run"]);
  assert.equal(p._draft.brightness, 80);
  assert.equal(p._extras.length, 1);
  assert.equal(p._state.running, false);
});

test("activating the preset being edited keeps unsaved lights, another one does not", async () => {
  const p = open({ activate: (x) => state(undefined, { active: x.preset }) });
  p._extras.push({ entity_id: "light.new" });
  await p._activate("a");
  assert.equal(p._extras.length, 1);
  await p._activate("b");
  assert.equal(p._editId, "b");
  assert.equal(p._extras.length, 0);
});

test("a failed activate stays on the preset that was open", async () => {
  const p = open({ activate: new Error("gone") });
  await p._activate("b");
  assert.equal(p._editId, "a");
});

test("a change made elsewhere is taken over, not overwritten", async () => {
  const p = open({ save: (x) => state({ a: x.preset, b: preset("B") }) });
  p._draft.gain = 3;
  p._onUpdate(state({ a: preset("A", { brightness: 20, gain: 1 }), b: preset("B") }));
  assert.equal(p._draft.brightness, 20);
  assert.equal(p._draft.gain, 3); // changed here too: ours wins
  assert.ok(p.drawn.includes("_renderEditor"));
  await p._saveNow();
  assert.equal(p.sent[0][1].preset.brightness, 20);
});

test("an update without changes to this preset leaves the editor alone", () => {
  const p = open();
  p.drawn.length = 0;
  p._onUpdate(state(undefined, { stats: {} }));
  assert.deepEqual(p.drawn, []);
});

test("what the server made of a save is shown, newer changes are kept", async () => {
  const p = open();
  p._msg = async (_, x) => {
    p._draft.gain = 4; // moved while the save was on its way
    return state({ a: { ...x.preset, name: "B (2)" }, b: preset("B") });
  };
  p._draft.name = "B";
  await p._saveNow();
  assert.equal(p._draft.name, "B (2)");
  assert.equal(p._draft.gain, 4);
});

test("saved lights count as saved even if the server orders their fields differently", async () => {
  const p = open({ save: (x) => state({ a: { ...x.preset, extra_lights: [{ x: 1, entity_id: "light.a" }] }, b: preset("B") }) });
  p._extras.push({ entity_id: "light.a", x: 1 });
  await p._saveLights();
  assert.equal(p._lightsDirty(), false);
});

test("positions are described in words and sliders move the light", () => {
  const p = new Panel();
  const out = { textContent: "" };
  const slider = { dataset: { f: "z" }, value: "0.6" };
  const row = { dataset: { i: "0" }, classList: { toggle() {} }, querySelector: () => out, querySelectorAll: () => [slider] };
  const box = { innerHTML: "", querySelectorAll: () => [row] };
  p.shadowRoot = { getElementById: (id) => (id === "extras" ? box : null) };
  p._state = state();
  p._extras = [{ entity_id: "light.a", x: -1.2, z: 1.2 }];
  p._renderExtras();
  assert.match(box.innerHTML, /Above the TV, left of the TV/);
  assert.doesNotMatch(box.innerHTML, /<label>[XZ] /);
  slider.oninput();
  assert.equal(p._extras[0].z, 0.6);
  assert.equal(p._extras[0].x, -1.2);
  assert.equal(out.textContent, "Upper part, left of the TV");
});

test("a TV zone is saved for the light, not for its number", () => {
  const p = new Panel();
  const select = { dataset: { ch: "rid:0", id: "0" }, value: "7" };
  const box = { innerHTML: "", querySelectorAll: () => [select] };
  p.shadowRoot = { getElementById: () => box };
  p._queueSave = () => {};
  p._state = state(undefined, { hue_channels: [{ id: 0, x: 1, z: -0.8, key: "rid:0", name: "<Fado>" }] });
  p._draft = { zone_mode: "native", native_zones: { 0: 2 } };
  p._renderNativeZones();
  assert.match(box.innerHTML, /0 · &lt;Fado&gt;/);
  assert.match(box.innerHTML, /value="2" selected/);
  select.onchange();
  assert.deepEqual(p._draft.native_zones, { "rid:0": 7 });
});

test("automatic start is saved from the panel, and a refusal puts the old choice back", async () => {
  const auto = { mode: "off", has_adb: true, input: "hdmi1", presets: {} };
  const selects = [{ dataset: {}, value: "tv_on" }, { dataset: { input: "app" }, value: "" }];
  const box = { innerHTML: "", querySelectorAll: () => selects }, now = {};
  const p = open({ set_auto: (x) => (x.mode ? { auto: { ...auto, mode: x.mode } } : new Error("no")) });
  p.shadowRoot = { getElementById: (id) => ({ auto: box, "auto-now": now })[id] ?? null };
  p._state = state(undefined, { auto });
  p._renderAuto();
  assert.match(box.innerHTML, /HDMI 1 <span class="tag on">now/);
  await selects[0].onchange();
  assert.deepEqual(p.sent.at(-1), ["set_auto", { mode: "tv_on" }]);
  assert.equal(now.textContent, "· With the TV");
  p._msg = async () => { throw new Error("Unauthorized"); };
  box.innerHTML = "";
  await selects[1].onchange();
  assert.match(alerts.at(-1), /Unauthorized/);
  assert.match(box.innerHTML, /value="tv_on" selected/);
});
