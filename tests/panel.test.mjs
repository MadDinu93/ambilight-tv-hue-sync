// The panel's handling of unsaved changes. Run with: node --test tests/panel.test.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

let Panel;
const alerts = [];
globalThis.HTMLElement = class { attachShadow() { this.shadowRoot = { getElementById: () => null, querySelector: () => null }; } };
globalThis.customElements = { get: () => undefined, define: (_, cls) => { Panel = cls; } };
globalThis.alert = (m) => alerts.push(m);
globalThis.confirm = () => true;
const FRONTEND = new URL("../custom_components/ambilight_hue_stream/frontend/", import.meta.url);
const source = fs.readFileSync(new URL("panel.js", FRONTEND), "utf8");
(0, eval)(source);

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

// Every text the panel can show: what tr() is called with, and the constants that are translated when they are drawn.
function shownTexts() {
  const text = String.raw`"((?:[^"\\\\]|\\\\.)*)"`.replaceAll("\\\\", "\\");
  const out = new Set();
  const add = (pattern) => { for (const m of source.matchAll(new RegExp(pattern, "g"))) m.slice(1).filter(Boolean).forEach((x) => out.add(JSON.parse(`"${x}"`))); };
  add(String.raw`(?:\btr\(|label: |hint: |short: |title: |text: )` + text);
  add(String.raw`_selectHtml\("\w+", ` + text + String.raw`(?:, DARK_CONTENT, d\.dark_content,\s*` + text + ")?");
  for (const m of source.matchAll(/const (?:PLACES_[XZ]|NATIVE_ZONE_NAMES) = (\[.*?\]);|\$\{(\["Replies".*?\])\.map/g)) JSON.parse(m[1] ?? m[2]).forEach((x) => out.add(x));
  for (const m of source.match(/const TV_INPUTS = \{(.*?)\};/)[1].matchAll(/"([^"]*)"/g)) out.add(m[1]);
  return [...out];
}

test("every text is translated, with the same placeholders", () => {
  const shown = shownTexts();
  assert.ok(shown.length > 200);
  const names = (s) => (s.match(/\{\w+\}/g) ?? []).sort();
  const files = fs.readdirSync(new URL("lang/", FRONTEND));
  assert.deepEqual(files.map((f) => f.slice(0, 2)), JSON.parse(source.match(/const LANGUAGES = (.*);/)[1]));
  for (const file of files) {
    const texts = JSON.parse(fs.readFileSync(new URL(`lang/${file}`, FRONTEND), "utf8"));
    assert.deepEqual(shown.filter((s) => !texts[s]), [], file);
    for (const [en, other] of Object.entries(texts)) {
      assert.deepEqual(names(other), names(en), `${file}: ${en}`);
      assert.doesNotMatch(other, /["<>]/, `${file}: ${en}`); // they are put into HTML and attributes
    }
  }
});

test("the panel speaks the user's language, and English when that is not there", async () => {
  const asked = [];
  globalThis.fetch = async (url) => {
    asked.push(url);
    return { ok: true, json: async () => JSON.parse(fs.readFileSync(new URL(url.split("_static/")[1], FRONTEND), "utf8")) };
  };
  const el = { ...{ querySelector: () => ({}) } };
  const p = open();
  p.shadowRoot = { getElementById: (id) => (id === "status" ? el : null), querySelector: () => null };
  const drawn = async (language) => {
    p._hass = { language };
    await p._setLanguage();
    p._renderStatus();
    return el.innerHTML;
  };
  p._state = state(undefined, { running: false, error: "TV stopped answering" });
  assert.match(await drawn("ro"), /▶ Pornește.*Oprită: televizorul nu mai răspunde/s);
  const stats = { tv_reads_per_s: 44.3, tv_read_median_ms: 8 };
  p._state = state(undefined, { running: true, stats });
  p._renderStatus();
  assert.match(el.innerHTML, /44\.3\/s · 8 ms/);
  p._state = state(undefined, { running: false, error: null, tv_off: true, stats });
  p._renderStatus();
  assert.doesNotMatch(el.innerHTML, /44\.3/);
  assert.match(el.innerHTML, /class="">Oprită: televizorul este oprit/);
  p._state = state(undefined, { running: false, error: "TV stopped answering" });
  assert.match(await drawn("de-CH"), /▶ Starten/);
  assert.match(await drawn("pl"), /▶ Start<.*Stopped: TV stopped answering/s);
  assert.deepEqual(asked, ["/ambilight_hue_stream_static/lang/ro.json", "/ambilight_hue_stream_static/lang/de.json"]);
});

test("another TV can be chosen, and is remembered", async () => {
  const store = {};
  globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
  const entries = [{ entry_id: "one", title: "Ambilight TV + Hue Sync: Living room" }, { entry_id: "two", title: "Den" }];
  const connect = (gone = []) => {
    const p = open();
    delete p._msg;
    p.asked = [];
    p.left = 0;
    p._hass = { connection: {
      sendMessagePromise: async (m) => {
        p.asked.push([m.type.split("/")[1], m.entry_id]);
        if (gone.includes(m.entry_id)) throw { code: "not_found", message: "gone" };
        if (m.type.endsWith("/pairs")) throw { code: "unauthorized", message: "Unauthorized" };
        return state(undefined, { entry_id: m.entry_id ?? "one", entries });
      },
      subscribeMessage: async (_, m) => { p.asked.push(["subscribe", m.entry_id]); return () => { p.left += 1; }; },
    } };
    return p;
  };
  const p = connect();
  await p._init();
  assert.deepEqual(p.asked, [["get", undefined], ["subscribe", "one"], ["pairs", "one"]]);
  const select = {}, box = { querySelector: () => select };
  p.shadowRoot = { getElementById: (id) => (id === "entries" ? box : null), querySelector: () => null };
  p._renderEntries();
  assert.match(box.innerHTML, /value="one" selected>Living room<.*value="two" >Den</);
  await select.onchange({ target: { value: "two" } });
  assert.equal(p.left, 1);
  assert.deepEqual(p.asked.slice(3), [["get", "two"], ["subscribe", "two"], ["pairs", "two"]]);
  await p._msg("run");
  assert.deepEqual(p.asked.at(-1), ["run", "two"]);

  const later = connect();
  await later._init();
  assert.equal(later._entryId, "two");
  const removed = connect(["two"]);
  await removed._init();
  assert.equal(removed._entryId, "one");
});

test("the panel shows which TV drives which area, and swaps them after asking", async () => {
  const areas = [{ id: "a1", name: "Living" }, { id: "a2", name: "<Bed>" }];
  const pairs = [{ entry_id: "one", tv: "Philips", host: "h1", area: "a1", areas }, { entry_id: "two", tv: "Philips", host: "h2", area: "a2", areas }];
  const p = open({ pairs: { pairs }, set_area: { pairs, entries: [] } });
  const select = { dataset: { entry: "one" }, value: "a2" };
  const add = {};
  const box = { querySelectorAll: () => [select], querySelector: () => add }, fold = {}, now = {};
  p.shadowRoot = { getElementById: (id) => ({ pairs: box, "pairs-fold": fold, "pairs-now": now })[id] ?? null };
  await p._loadPairs();
  assert.equal(fold.hidden, false);
  assert.equal(now.textContent, "· Philips (h1) → Living · Philips (h2) → <Bed>");
  assert.match(box.innerHTML, /&lt;Bed&gt; \(used by Philips \(h2\)\)/);
  globalThis.confirm = () => false;
  p.sent.length = 0;
  await select.onchange();
  assert.deepEqual(p.sent, []);
  globalThis.confirm = () => true;
  await select.onchange();
  assert.deepEqual(p.sent, [["set_area", { entry_id: "one", area: "a2", swap: true }]]);

  const went = [];
  globalThis.history = { pushState: (...a) => went.push(a[2]) };
  globalThis.window = { dispatchEvent: (e) => went.push(e.type) };
  await add.onclick();
  assert.deepEqual(went, ["/config/integrations/dashboard/add?domain=ambilight_hue_stream", "location-changed"]);
});

test("the report is shown in full before it is sent, and goes to GitHub only", () => {
  const p = open();
  const list = (status) => ({ status, pixels: 21, max: 80, changing: true });
  const report = "Method: https, port 1926 <b>";
  const html = p._reportHtml({ colors: { measured: list("black"), processed: list("colors") }, report });
  assert.match(html, /only gives the colors of its own Ambilight/);
  assert.match(html, /<pre id="report">Method: https, port 1926 &lt;b&gt;<\/pre>/);
  assert.match(html, /no passwords, PIN, keys, IP addresses/);
  const url = new URL(html.match(/href="([^"]*)"/)[1].replaceAll("&amp;", "&"));
  assert.equal(url.origin + url.pathname, "https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/new");
  assert.ok(url.searchParams.get("body").includes("```\n" + report + "\n```"));
  assert.match(p._reportHtml({ colors: { measured: list("black"), processed: list("black") }, report }), /everything is black/);
  assert.match(p._reportHtml({ colors: { measured: list("refused"), processed: list("no_answer") }, report }), /did not give its Ambilight colors/);
  assert.match(p._reportHtml({ colors: { measured: list("noise"), processed: list("black") }, report }), /random numbers/);
  const sources = p._reportHtml({ found: "noise", report }); // too long for a link
  assert.match(sources, /random numbers/);
  assert.doesNotMatch(sources, /issues\/new/);
  assert.match(p._reportHtml({ found: "colors", report }), /Colors arrive/);
  assert.equal((sources.match(/data-plain=/g) ?? []).length, 5);
  assert.doesNotMatch(html, /data-plain=/);
  const captured = { found: "noise", report, captures: { white: ["w 1"], black: ["b 1", "b 2"] } };
  assert.ok(p._reportText(captured).endsWith("[Plain colors on the screen]\nb 1\nb 2\nw 1"));
  assert.match(p._reportHtml(captured), /✓ White/);
  assert.doesNotMatch(sources, /show-run/);
  assert.match(p._reportHtml({ found: "noise", report, players: [{ entity_id: "media_player.a", name: "Living <b>" }] }), /show-run[\s\S]*Living &lt;b&gt;|Living &lt;b&gt;[\s\S]*show-run/);
});

test("the note about experimental support is only there for such a TV, and stays closed", () => {
  const p = open();
  const stored = {}, buttons = [{ dataset: { act: "close" } }];
  globalThis.localStorage = { getItem: (k) => stored[k] ?? null, setItem: (k, v) => { stored[k] = v; } };
  const el = { innerHTML: "", querySelectorAll: () => buttons };
  p.shadowRoot.getElementById = (id) => (id === "notes" ? el : null);
  p._renderNotes();
  assert.doesNotMatch(el.innerHTML, /note/);
  p._state = state(undefined, { experimental: true, no_colors: true, entry_id: "one" });
  p._renderNotes();
  assert.match(el.innerHTML, /is experimental/);
  buttons[0].onclick();
  assert.doesNotMatch(el.innerHTML, /is experimental/);
  assert.match(el.innerHTML, /not shown a single color/); // a problem is not hidden with it
  const later = open();
  later.shadowRoot.getElementById = p.shadowRoot.getElementById;
  later._state = p._state;
  later._renderNotes();
  assert.doesNotMatch(el.innerHTML, /is experimental/);
});

test("the panel tells that the TV waits for an answer, and can make it ask again", async () => {
  const p = open();
  const buttons = [{ dataset: { act: "adb" } }];
  const el = { innerHTML: "", querySelectorAll: () => buttons };
  p.shadowRoot.getElementById = (id) => (id === "notes" ? el : null);
  const show = (question, more = {}) => { p._state = state(undefined, { tv_online: true, auto: { question, fingerprint: "90:2F" }, ...more }); p._renderNotes(); };
  show(null);
  assert.doesNotMatch(el.innerHTML, /note/);
  show("asking", { tv_online: false });
  assert.doesNotMatch(el.innerHTML, /note/);
  show("asking");
  assert.match(el.innerHTML, /Allow USB debugging/);
  assert.match(el.innerHTML, /<code>90:2F<\/code>/);
  show("unanswered");
  assert.match(el.innerHTML, /was not allowed on the TV/);
  await buttons[0].onclick();
  assert.equal(p.sent.at(-1)[0], "ask_adb");
});

test("the panel says what a preset does, and which style the TV uses", () => {
  const p = open();
  const about = { innerHTML: "" }, chips = { innerHTML: "", querySelectorAll: () => [] };
  p.shadowRoot.getElementById = (id) => ({ about, presets: chips, edithead: { querySelector: () => null } })[id] ?? null;
  const presets = { tv_style: preset("Mine", { source: "tv_style" }), movie: preset("Movie"), game: preset("Renamed") };
  p._state = state(presets, { active: "tv_style", tv_style: { category: "video", name: "Game" } });
  p._renderPresets();
  assert.match(chips.innerHTML, /Follows the TV · Game/);
  const show = (id) => { p._editId = id; p._draft = presets[id]; p._renderEditorHead(); return about.innerHTML; };
  assert.match(show("tv_style"), /Change the style on the TV.*On the TV now: Follow video · Game/);
  assert.equal(show("movie"), "Calm changes, for films.");
  assert.equal(show("game"), "");
});

test("a preset that follows the TV's style shows everything of its own that applies, the delay too", () => {
  const p = open();
  const fields = (more) => {
    const el = { innerHTML: "", querySelector: (q) => (q === "#smode" ? null : {}), querySelectorAll: () => [] };
    p.shadowRoot.getElementById = (id) => (id === "editor" ? el : null);
    p._renderEditorHead = p._renderNativeZones = () => {};
    p._draft = preset("A", { zone_mode: "native", dark_content: "off", min_brightness: 0, native_delay: 40, ...more });
    Panel.prototype._renderEditor.call(p);
    return [...el.innerHTML.matchAll(/data-k="(\w+)"/g)].map((m) => m[1]);
  };
  assert.deepEqual(fields({ source: "tv_style" }).sort(), ["brightness", "min_brightness", "native_delay"]);
  assert.ok(fields({ source: "video" }).includes("native_delay"));
});

test("a light added to another preset keeps its settings", () => {
  const p = open();
  const known = { entity_id: "light.a", x: -1, z: 0, update_hz: 8, transition: 0.2, max_saturation: null, separate: "on" };
  p._state = state({ a: preset("A"), b: preset("B", { extra_lights: [known] }) });
  assert.deepEqual(p._lightSettings("light.a"), { update_hz: 8, transition: 0.2, smoothing: "auto", max_saturation: null, separate: "on", fine_steps: "auto" });
  assert.equal(p._lightSettings("light.other").update_hz, 5);
});

test("players for the pause reaction are chosen from a list and shown in the field", async () => {
  const pause = { players: ["media_player.a"], mode: "dim", brightness: 40, saturation: 80, kelvin: 2700, color: "#ff9650", paused: false, choices: [{ entity_id: "media_player.a", name: "A <b>", source: "Kodi" }, { entity_id: "media_player.b", name: "B", source: "Apple TV" }] };
  const p = open({ set_pause: (x) => state(undefined, { pause: { ...pause, ...x } }) });
  const els = Object.fromEntries(["pause-now", "pause-levels", "pause-chosen", "pause-list"].map((id) => [id, { querySelectorAll: () => [] }]));
  p.shadowRoot.getElementById = (id) => els[id] ?? null;
  p._hass = { states: { "media_player.b": { state: "paused" } } };
  p._state = { ...p._state, pause };
  p._renderPause();
  const field = () => els["pause-chosen"].innerHTML;
  assert.match(field(), /A &lt;b&gt; <span class="muted">· Kodi/);
  assert.doesNotMatch(field(), /Apple TV|<b>/); // only the chosen ones are in the field
  assert.match(els["pause-list"].innerHTML, /media_player\.a" aria-pressed="true".*media_player\.b" aria-pressed="false".*Apple TV.*paused now/s);
  await p._togglePlayer("media_player.b");
  assert.deepEqual(p.sent.at(-1), ["set_pause", { players: ["media_player.a", "media_player.b"] }]);
  assert.match(field(), /Kodi.*Apple TV.*paused now/s);
  assert.equal(els["pause-now"].textContent, "· On");
  await p._togglePlayer("media_player.a");
  assert.deepEqual(p.sent.at(-1), ["set_pause", { players: ["media_player.b"] }]);
  assert.match(els["pause-levels"].innerHTML, /data-pause="brightness"/);
  const controls = () => [...els["pause-levels"].innerHTML.matchAll(/data-pause="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(controls(), ["brightness", "saturation"]);
  await p._setPause({ mode: "white" });
  assert.deepEqual(controls(), ["kelvin", "brightness"]);
  await p._setPause({ mode: "color" });
  assert.deepEqual(controls(), ["color", "brightness"]);
  assert.match(els["pause-levels"].innerHTML, /type="color"[^>]* value="#ff9650"/);
  await p._setPause({ mode: "before" });
  assert.match(els["pause-levels"].innerHTML, /value="before" selected/);
  assert.doesNotMatch(els["pause-levels"].innerHTML, /data-pause/); // nothing to set for this choice
  p._state.pause.players = [];
  p._renderPause();
  assert.match(field(), /Choose players/);
  p._msg = async () => { throw new Error("no"); };
  await p._togglePlayer("media_player.a");
  assert.deepEqual(p._state.pause.players, []); // refused
  assert.match(field(), /Choose players/);
});

test("the question whether the sync works comes once, only for administrators", async () => {
  const p = open({ feedback: (x) => (x.answer === "yes" ? { model: "55OLED909", system: "Google TV", version: "1.2.3" } : {}) });
  const parts = { "#feedback-text": {}, "#feedback-send": {}, "#tv-model": null };
  let buttons = [];
  const el = { innerHTML: "", querySelectorAll: () => buttons, querySelector: (s) => parts[s] };
  p.shadowRoot.getElementById = (id) => (id === "notes" ? el : null);
  const show = (admin, more) => { p._hass = { user: { is_admin: admin } }; p._state = state(undefined, { feedback: true, ...more }); p._renderNotes(); };
  show(false);
  assert.doesNotMatch(el.innerHTML, /note/);
  show(true, { no_colors: true });
  assert.doesNotMatch(el.innerHTML, /work well/);
  show(true, { experimental: true });
  assert.match(el.innerHTML, /work well on your TV.*goes away for good/s);
  assert.doesNotMatch(el.innerHTML, /is experimental/); // one question at a time
  buttons = [{ dataset: { act: "answer", answer: "yes" } }];
  show(true);
  await buttons[0].onclick();
  assert.deepEqual(p.sent.at(-1), ["feedback", { answer: "yes" }]);
  assert.match(el.innerHTML, /Only this is sent/);
  assert.doesNotMatch(el.innerHTML, /work well on|tv-model/);
  const text = "TV: 55OLED909\nWorks: yes\nSystem: Google TV\nVersion: 1.2.3";
  assert.equal(parts["#feedback-text"].textContent, text);
  const url = new URL(parts["#feedback-send"].href);
  assert.equal(url.origin + url.pathname, "https://github.com/MadDinu93/ambilight-tv-hue-sync/issues/new");
  assert.equal(url.searchParams.get("title"), "TV report: 55OLED909 works");
  assert.equal(url.searchParams.get("body"), "```\n" + text + "\n```\n");
  buttons = [{ dataset: { act: "done" } }];
  p._renderNotes();
  el._html = null; p._renderNotes();
  buttons[0].onclick();
  assert.doesNotMatch(el.innerHTML, /note/);
});

test("a TV that does not tell its model is asked about, and what is typed stays", async () => {
  const p = open({ feedback: { model: null, system: "Linux", version: "1.2.3" } });
  const input = { value: "" }, parts = { "#feedback-text": {}, "#feedback-send": {}, "#tv-model": input };
  const el = { innerHTML: "", querySelectorAll: () => [], querySelector: (s) => parts[s] };
  p.shadowRoot.getElementById = (id) => (id === "notes" ? el : null);
  p._hass = { user: { is_admin: true } };
  p._state = state(undefined, { feedback: true });
  await p._answer("yes");
  assert.match(el.innerHTML, /tv-model/);
  assert.match(parts["#feedback-text"].textContent, /^TV: \(please add the model\)/);
  input.value = "43PUS8400 & <b>";
  input.oninput();
  assert.match(parts["#feedback-text"].textContent, /^TV: 43PUS8400 & <b>\n/);
  assert.equal(new URL(parts["#feedback-send"].href).searchParams.get("title"), "TV report: 43PUS8400 & <b> works");
  input.value = ""; // the page was drawn again
  p._renderNotes();
  assert.equal(input.value, "43PUS8400 & <b>");
});

test("\"Not really\" opens the report, and a failed answer keeps the question", async () => {
  const p = open({ feedback: new Error("Unauthorized") });
  let opened = 0;
  p._openReport = () => { opened += 1; };
  const el = { innerHTML: "", querySelectorAll: () => [] };
  p.shadowRoot.getElementById = (id) => (id === "notes" ? el : null);
  p._hass = { user: { is_admin: true } };
  p._state = state(undefined, { feedback: true });
  await p._answer("no");
  assert.equal(opened, 0);
  assert.match(el.innerHTML, /work well on your TV/);
  assert.doesNotMatch(el.innerHTML, /disabled/);
  p._msg = async () => ({});
  await p._answer("no");
  assert.equal(opened, 1);
  assert.doesNotMatch(el.innerHTML, /note/);
});
