"use strict";
// SPEC-0413: the dashboard phone page logic (static/app.js) against a fake DOM, an injected
// clock and a scripted fetch. Run by `node --test` from tests/test_dashboard_page_logic.py.
// NW_DASH_FIXTURE (a JSON path written by that pytest file from the real snapshot builder on the
// SPEC-0401 fixture) enables the "real snapshot" test; the rest use small hand-made documents.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Element, Clock, checkGeometry, flatten, overlayEdges } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const APP = require(path.join(STATIC, "app.js"));
const IDS = [...fs.readFileSync(path.join(STATIC, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
const DATA_IDS = ["flow", "needs", "spend", "done", "health", "events"];

// every attribute the page sets; of the SVG ones (SPEC-0610) only aria-label is data-derived
const ATTRS = ["max", "aria-valuenow", "aria-valuemax", "title", "data-esc", "type", "open",
  "viewBox", "width", "height", "role", "data-k", "data-box", "data-from", "stroke-width", "text-anchor", "r", "cx", "cy", "aria-label", "x", "y", "rx", "height", "d",
  "tabindex", "aria-pressed", "aria-expanded", "data-node", "data-mark-x", "data-edge", "data-loop", "aria-hidden"];

const GEN = Date.parse("2026-11-04T10:00:00+00:00");
const settle = () => new Promise((r) => setImmediate(r));
const httpDate = (ms) => new Date(ms).toUTCString();

function resp(status, body, { date, etag } = {}) {
  const h = {};
  if (date !== undefined) h.date = date;
  if (etag) h.etag = etag;
  return { status, headers: { get: (k) => (h[k.toLowerCase()] === undefined ? null : h[k.toLowerCase()]) }, json: async () => body };
}

function snap(over = {}) {
  return {
    schema: "nw.dashboard.v1", generated_at: "2026-11-04T10:00:00+00:00", rev: "r1",
    health: {
      runner: { lease: { held: true, pid: 11, host: "box", stale: false, heartbeat_age_s: 4 }, runner_code: { stale: false }, draining: false },
      conductor: { pid: 22, lag: 0 }, stewards: [], herdr_watch: null,
    },
    totals: { active: 1, ready: 2, attention: 3, waiting: 4, backlog: 5, conductor_handling: 6, spend_today_usd: 3.5 },
    active: [{ campaign: "C1", spec_id: "SPEC-1", label: "SPEC-1", state: "IMPLEMENTING", loops: "1/3", cost_usd: 1.25, cap_usd: 10, age_s: 10, activity: { kind: "idle" } }],
    needs_you: [], recent_events: [], inbox: { escalations: [], parks: [] },
    ...over,
  };
}

// "HH:MM:SS" in the local zone, as the page writes its "data as of" stamp (SPEC-0434)
const hms = (ms) => { const d = new Date(ms); const p = (n) => String(n).padStart(2, "0"); return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`; };

function setup({ t0 = GEN + 5000, hash = "", stored = {}, visible = true } = {}) {
  const doc = new Document(IDS);
  doc.hidden = !visible;
  doc.frames = [];
  const clock = new Clock(t0);
  const calls = [];
  const script = [];
  const state = { inflight: 0, max: 0 };
  const store = new Map(Object.entries(stored));
  const replaced = [];
  const env = {
    document: doc,
    now: () => clock.now(),
    setTimeout: (f, ms) => clock.setTimeout(f, ms),
    clearTimeout: (id) => clock.clearTimeout(id),
    visibility: () => doc.visibilityState,
    innerHeight: () => doc.innerHeight,
    scrollBy: (x, y) => doc.scrollBy(x, y),
    onResize: (fn) => { doc.resize = fn; },
    frame: (fn) => { doc.frames.push(fn); },
    storage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) },
    location: { hash, pathname: "/", search: "" },
    history: { replaceState: (...a) => replaced.push(a) },
    fetch: async (url, opts) => {
      calls.push({ url, opts, at: clock.now() });
      state.inflight += 1;
      state.max = Math.max(state.max, state.inflight);
      try {
        const h = script.length ? script.shift() : () => resp(304, null, { date: httpDate(clock.now()) });
        return await h();
      } finally {
        state.inflight -= 1;
      }
    },
  };
  const app = APP.createApp(env);
  const text = (id) => doc.getElementById(id).textContent;
  const writes = () => DATA_IDS.reduce((n, id) => n + doc.getElementById(id).replaced, 0);
  return { app, env, doc, clock, calls, script, state, store, replaced, text, writes, location: env.location };
}

const ok = (body, date) => () => resp(200, body, { date: date === undefined ? undefined : httpDate(date), etag: `"${body.rev}"` });

test("formatters", () => {
  assert.equal(APP.formatUsd(1.256), "$1.26");
  assert.equal(APP.formatUsd(null), "$0.00");
  assert.equal(APP.formatAge(15), "15s");
  assert.equal(APP.formatAge(65), "1m");
  assert.equal(APP.formatAge(3700), "1h 1m");
  assert.equal(APP.formatAge(null), "?");
  assert.equal(APP.displayAge(10, GEN, GEN + 5000), 15);
  assert.equal(APP.displayAge(10, GEN, GEN - 99999), 10);
});

test("real snapshot on the SPEC-0401 fixture renders the page", { skip: !process.env.NW_DASH_FIXTURE }, async () => {
  const fx = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8"));
  const s = fx.snapshot;
  const g = Date.parse(s.generated_at);
  const t = setup({ t0: g + 1000 });
  t.script.push(ok(s, g + 1000));
  t.app.start();
  await t.app.idle();
  assert.equal(t.text("spend"), `spend today $${s.totals.spend_today_usd.toFixed(2)}`);
  assert.equal(t.text("statusline"), APP.homeModel(s).line);
  const model = APP.homeModel(s);
  const rows = t.doc.getElementById("flow").children;
  assert.equal(rows.length, model.inflight.length);
  const i = model.inflight.findIndex((e) => e.list === "active");
  const a = model.inflight[i].row;
  assert.ok(rows[i].textContent.includes(`$${a.cost_usd.toFixed(2)} of $${a.cap_usd.toFixed(2)}`));
  const needs = t.text("needs");
  assert.ok(needs.includes("ESC-0001") && needs.includes("main_not_on_base"), needs);
  assert.ok(t.text("health").includes("runner") && t.text("health").includes("herdr watch"));
  const evs = t.doc.getElementById("events").children;
  assert.ok(evs.length <= 20 && evs.length === Math.min(20, s.recent_events.length));
  const last = s.recent_events[s.recent_events.length - 1];
  assert.ok(evs[0].textContent.includes(last.summary));
});

test("markup in snapshot values renders literally", async () => {
  const bad = "<img src=x onerror=alert(1)>";
  const s = snap({
    active: [{ ...snap().active[0], label: bad, spec_id: bad }],
    inbox: { escalations: [{ id: "ESC-9", campaign: "C", spec_id: "S", question: bad }], parks: [] },
    recent_events: [{ id: 1, ts: "2026-11-04T10:00:00+00:00", type: "parked", campaign: "C", spec_id: "S", summary: bad }],
    flow_definition: DEF,
    waiting: [flowRow("C9", { label: bad, why: bad })],
  });
  const t = setup();
  t.script.push(ok(s, GEN));
  t.app.start();
  await t.app.idle();
  assert.ok(t.text("needs").includes(bad));
  assert.ok(t.text("flow").includes(bad));
  assert.ok(t.text("events").includes(bad));
  const tags = new Set(t.doc.created.map((e) => e.tag));
  assert.ok(!tags.has("img"), [...tags].join());
  // SPEC-0429/0430 add the inbox controls' attributes (all constant or an escaped id / route)
  for (const [, k] of t.doc.attrWrites) assert.ok(ATTRS.includes(k), k);
});

test("polling: conditional, 15 s apart, 304 keeps the tree, 200 re-renders, one in flight", async () => {
  const t = setup();
  t.script.push(ok(snap(), GEN + 5000));
  t.app.start();
  await t.app.idle();
  assert.equal(t.calls.length, 1);
  assert.equal(t.calls[0].url, "/api/snapshot");
  assert.equal(t.calls[0].opts.cache, "no-store");
  assert.equal(t.calls[0].opts.credentials, "same-origin");
  assert.equal(t.calls[0].opts.headers["If-None-Match"], undefined);
  const created = t.doc.created.length;
  const writes = t.writes();
  await t.clock.advance(15000, settle);
  assert.equal(t.calls.length, 2);
  assert.equal(t.calls[1].opts.headers["If-None-Match"], '"r1"');
  assert.equal(t.calls[1].opts.cache, "no-store");
  assert.equal(t.calls[1].at - t.calls[0].at, 15000);
  assert.equal(t.doc.created.length, created);          // 304: no element built
  assert.equal(t.writes(), writes);                      // 304: no data section re-rendered
  t.script.push(ok(snap({ rev: "r2", totals: { ...snap().totals, spend_today_usd: 9 } }), GEN + 5000 + 30000));
  await t.clock.advance(15000, settle);
  assert.equal(t.calls.length, 3);
  assert.equal(t.calls[2].at - t.calls[1].at, 15000);
  assert.ok(t.writes() > writes);
  assert.equal(t.text("spend"), "spend today $9.00");
  await t.clock.advance(15000, settle);
  assert.equal(t.calls[3].opts.headers["If-None-Match"], '"r2"');
  assert.equal(t.state.max, 1);
});

test("a slow request is never overlapped: later polls are dropped until it settles", async () => {
  const t = setup();
  let release;
  t.script.push(() => new Promise((r) => { release = () => r(resp(200, snap(), { date: httpDate(GEN) })); }));
  t.app.start();
  await settle();
  t.app.poll();
  t.app.poll();
  await t.clock.advance(9000, settle);
  assert.equal(t.calls.length, 1);
  release();
  await t.app.idle();
  assert.equal(t.state.max, 1);
  await t.clock.advance(15000, settle);
  assert.equal(t.calls.length, 2);
});

test("SPEC-0434: a hung request is abandoned after 10 s and polling carries on", async () => {
  const t = setup();
  t.script.push(ok(snap(), GEN + 5000));
  t.app.start();
  await t.app.idle();
  t.script.push(() => new Promise(() => {}));            // never answers (a half-open phone link)
  await t.clock.advance(15000, settle);
  assert.equal(t.calls.length, 2);
  t.app.poll();                                          // joins the hung one, no overlap
  await t.clock.advance(9000, settle);
  assert.equal(t.calls.length, 2);
  assert.equal(t.text("banner"), "");
  await t.clock.advance(1000, settle);                   // 10 s: aborted
  assert.equal(t.text("banner"), "Can't reach the dashboard.");
  assert.equal(t.text("live"), "offline");
  assert.ok(t.calls[1].opts.signal === undefined || t.calls[1].opts.signal.aborted !== false);
  await t.clock.advance(15000, settle);                  // the poll chain is alive
  assert.equal(t.calls.length, 3);
  assert.equal(t.text("banner"), "");
  assert.equal(t.text("live"), "polling");
});

test("visibility: no request or timer while hidden; visible polls at once and re-arms", async () => {
  const t = setup();
  t.script.push(ok(snap(), GEN + 5000));
  t.app.start();
  await t.app.idle();
  assert.equal(t.clock.armed.length, 2);                 // poll + age tick
  t.doc.setHidden(true);
  assert.equal(t.clock.armed.length, 0);
  await t.clock.advance(120000, settle);
  assert.equal(t.calls.length, 1);
  t.script.push(ok(snap({ rev: "r2" }), GEN + 125000));
  t.doc.setHidden(false);
  await t.app.idle();
  assert.equal(t.calls.length, 2);                       // immediately, no waiting for 15 s
  assert.equal(t.calls[1].opts.headers["If-None-Match"], '"r1"');
  assert.deepEqual(t.clock.armed.map((x) => x.ms).sort((a, b) => a - b), [1000, 15000]);
  t.doc.setHidden(true);
  assert.equal(t.clock.armed.length, 0);
  // a request still pending when the tab hides arms nothing when it settles
  let release;
  t.script.push(() => new Promise((r) => { release = () => r(resp(304, null, { date: httpDate(t.clock.now()) })); }));
  t.doc.setHidden(false);
  await settle();
  t.doc.setHidden(true);
  release();
  await t.app.idle();
  assert.equal(t.clock.armed.length, 0);
});

test("ages tick from the server clock", async () => {
  const run = { ...snap().active[0], activity: { kind: "run", persona: "implementer", elapsed_s: 50 } };
  const s = snap({ active: [run] });
  const t = setup();
  t.script.push(ok(s, GEN + 5000));
  t.app.start();
  await t.app.idle();
  assert.ok(t.text("flow").includes("age 15s"), t.text("flow"));
  assert.ok(t.text("flow").includes("Implementer"), t.text("flow"));
  assert.ok(t.text("health").includes("heartbeat ok"), t.text("health"));             // healthy: no age
  assert.equal(t.text("updated"), `data as of ${hms(GEN + 5000)} · checked 0s ago`);
  await t.clock.advance(10000, settle);                                                // no request yet? one 304 at 15 s only
  assert.equal(t.calls.length, 1);
  assert.ok(t.text("flow").includes("age 25s"));
  // across a 304 whose Date moved on: 20 s after the first response shows 35 s
  t.script.push(() => resp(304, null, { date: httpDate(GEN + 20000) }));
  await t.clock.advance(10000, settle);
  assert.equal(t.calls.length, 2);
  assert.ok(t.text("flow").includes("age 35s"), t.text("flow"));
});

test("quiet queue: 304s for 10 minutes never show a growing heartbeat age; the header tracks the last poll", async () => {
  const t = setup();
  t.script.push(ok(snap(), GEN + 5000));                 // heartbeat_age_s = 4, lease healthy
  t.app.start();
  await t.app.idle();
  assert.ok(t.text("health").includes("heartbeat ok"), t.text("health"));
  await t.clock.advance(600000, settle);                 // 40 polls, all 304
  assert.ok(t.calls.length >= 40, String(t.calls.length));
  assert.ok(t.text("health").includes("heartbeat ok"), t.text("health"));
  assert.ok(!/heartbeat \d/.test(t.text("health")), t.text("health"));
  assert.ok(/^data as of \d\d:\d\d:\d\d · checked ([0-9]|1[0-5])s ago$/.test(t.text("updated")), t.text("updated"));   // last poll <= 15 s ago
  // a stale lease arrives as a 200 (stale is part of rev) and then shows the ticking age
  const stale = snap({ rev: "r2", generated_at: new Date(GEN + 600000).toISOString() });
  stale.health.runner.lease = { held: true, pid: 11, host: "box", stale: true, heartbeat_age_s: 120 };
  t.script.push(ok(stale, GEN + 600000));
  await t.clock.advance(15000, settle);
  assert.ok(/heartbeat 2m/.test(t.text("health")) && t.text("health").includes("stale lease"), t.text("health"));
});

test("ages: a Date earlier than generated_at is never negative; no Date falls back to the local clock", async () => {
  const early = setup();
  early.script.push(ok(snap(), GEN - 3600000));
  early.app.start();
  await early.app.idle();
  assert.ok(early.text("flow").includes("age 10s"), early.text("flow"));
  assert.equal(early.text("updated"), `data as of ${hms(GEN - 3600000)} · checked 0s ago`);
  const none = setup({ t0: GEN + 5000 });
  none.script.push(ok(snap()));                          // no Date header
  none.app.start();
  await none.app.idle();
  assert.ok(none.text("flow").includes("age 15s"), none.text("flow"));
  await none.clock.advance(3000, settle);
  assert.ok(none.text("flow").includes("age 18s"));
});

test("banners and the dot: 401, 403, unreachable, stale, and clearing", async () => {
  const banner = (t) => (t.doc.getElementById("banner").classList.contains("hidden") ? "" : t.text("banner"));
  const dot = (t) => ["green", "amber", "red", "grey"].filter((c) => t.doc.getElementById("dot").classList.contains(c));
  const t401 = setup();
  t401.script.push(() => resp(401, { error: "no" }));
  t401.app.start();
  await t401.app.idle();
  assert.equal(banner(t401), "The dashboard refused this request (401).");
  assert.deepEqual(dot(t401), ["grey"]);
  t401.script.push(() => resp(403, { error: "no" }));
  await t401.clock.advance(15000, settle);               // polling continues at 15 s
  assert.equal(banner(t401), "This device is not allowed to view the dashboard.");
  assert.deepEqual(dot(t401), ["grey"]);
  t401.script.push(ok(snap(), GEN + 30000));
  await t401.clock.advance(15000, settle);
  assert.equal(banner(t401), "");
  assert.deepEqual(dot(t401), ["green"]);

  const net = setup();
  net.script.push(ok(snap(), GEN + 5000));
  net.app.start();
  await net.app.idle();
  net.script.push(() => { throw new Error("offline"); });
  await net.clock.advance(15000, settle);
  assert.equal(banner(net), "Can't reach the dashboard.");
  assert.ok(net.text("flow").includes("SPEC-1"));      // the last snapshot stays
  assert.ok(net.doc.getElementById("main").classList.contains("greyed"));
  assert.deepEqual(dot(net), ["grey"]);
  net.script.push(() => resp(500, {}));
  await net.clock.advance(15000, settle);
  assert.equal(banner(net), "Can't reach the dashboard.");
  await net.clock.advance(15000, settle);                // default 304
  assert.equal(banner(net), "");
  assert.ok(!net.doc.getElementById("main").classList.contains("greyed"));

  const stale = setup();
  stale.script.push(ok(snap(), GEN + 5000));
  stale.app.start();
  await stale.app.idle();
  // SPEC-0434: a hung poll is aborted at 10 s (an error, not a silent stale); stale is the
  // backstop for a device that slept with no timer running: 60 s is not yet stale, 61 s is
  stale.script.push(() => new Promise(() => {}));
  stale.clock.t += 59000;
  await stale.clock.advance(1000, settle);
  assert.equal(banner(stale), "");
  await stale.clock.advance(1000, settle);
  assert.equal(banner(stale), `No update for 61 s: data as of ${hms(GEN + 5000)}.`);
  assert.deepEqual(dot(stale), ["grey"]);
  await stale.clock.advance(30000, settle);              // the hung poll aborted, the next one answers
  assert.equal(banner(stale), "");
  assert.deepEqual(dot(stale), ["green"]);
});

test("healthLevel across the four levels", () => {
  const H = APP.healthLevel;
  const withRunner = (r) => snap({ health: { ...snap().health, runner: { ...snap().health.runner, ...r } } });
  const err = { error: "RuntimeError: boom" };
  assert.equal(H(snap(), "ok"), "green");
  // amber
  assert.equal(H(withRunner({ lease: { held: true, pid: 1, stale: true } }), "ok"), "amber");
  assert.equal(H(withRunner({ draining: true }), "ok"), "amber");
  assert.equal(H(withRunner({ runner_code: { stale: true } }), "ok"), "amber");
  assert.equal(H(snap({ inbox: { escalations: [{ id: "ESC-1" }], parks: [] } }), "ok"), "amber");
  assert.equal(H(snap({ inbox: { escalations: [], parks: [{ label: "x" }] } }), "ok"), "amber");
  assert.equal(H(snap({ totals: err }), "ok"), "amber");
  assert.equal(H(snap({ recent_events: err }), "ok"), "amber");
  assert.equal(H(snap({ health: { ...snap().health, herdr_watch: err } }), "ok"), "amber");
  assert.equal(H(snap({ health: { ...snap().health, stewards: err } }), "ok"), "amber");
  // red wins over amber
  assert.equal(H(withRunner({ lease: { held: false } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: { pid: null } } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, runner: err } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: err } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: { pid: null } }, inbox: { escalations: [{}], parks: [] } }), "ok"), "red");
  // grey
  for (const c of ["stale", "error", "denied"]) assert.equal(H(snap(), c), "grey");
  assert.equal(H(null, "ok"), "grey");
  assert.equal(H(null, "none"), "grey");
});

test("SPEC-0618: the health line counts parked campaigns, whoever owns them", async () => {
  const base = snap();
  const inbox = (parks) => ({ escalations: [], parks });
  const row = { campaign: "C9", label: "SPEC-9" };
  const down = { ...base.health, runner: { ...base.health.runner, lease: { held: false } } };
  const cases = [
    [{ conductor_handling: [row] }, "amber", "1 parked"],
    [{ needs_you: [row] }, "amber", "1 need you"],
    [{ needs_you: [row], inbox: inbox([row]) }, "amber", "1 need you"],
    [{ needs_you: [row], inbox: inbox([row]), conductor_handling: [row] }, "amber", "1 need you, 1 parked"],
    [{ conductor_handling: [], waiting: [row], totals: { ...base.totals, conductor_handling: 6 } }, "green", "all good"],
    [{ conductor_handling: [row], health: down }, "red", "runner down"],
  ];
  for (const [over, level, reason] of cases) {
    const s = snap(over);
    assert.equal(APP.healthLevel(s, "ok"), level, JSON.stringify(over));
    const t = setup();
    t.script.push(ok(s, GEN));
    t.app.start();
    await t.app.idle();
    assert.equal(t.text("reason"), reason, JSON.stringify(over));
  }
});

test("an error section renders as one muted line and the others still render", async () => {
  const s = snap({ active: { error: "RuntimeError: bad active" }, health: { ...snap().health, stewards: { error: "KeyError: x" } } });
  const t = setup();
  t.script.push(ok(s, GEN));
  t.app.start();
  await t.app.idle();
  assert.equal(t.text("flow"), "active: RuntimeError: bad active");
  assert.ok(t.doc.getElementById("flow").children[0].classList.contains("muted"));
  assert.ok(t.text("health").includes("stewards: KeyError: x"));
  assert.ok(t.text("health").includes("conductor"));
  assert.ok(t.text("spend").includes("$3.50"));
  assert.ok(t.text("needs").includes("Nothing needs you."));
});

test("recent events: newest first, at most 20, time in a title attribute", async () => {
  const evs = Array.from({ length: 30 }, (_, i) => ({ id: i + 1, ts: `2026-11-04T10:${String(i).padStart(2, "0")}:00+00:00`, type: "parked", campaign: "C", spec_id: "S", summary: `ev-${i + 1}` }));
  const t = setup();
  t.script.push(ok(snap({ recent_events: evs }), GEN));
  t.app.start();
  await t.app.idle();
  const rows = t.doc.getElementById("events").children;
  assert.equal(rows.length, 20);
  assert.ok(rows[0].textContent.includes("ev-30"));
  assert.ok(rows[19].textContent.includes("ev-11"));
  assert.equal(rows[0].children[0].attrs.title, evs[29].ts);
});

test("SPEC-0428: no token: an old #token= fragment is dropped and never sent; no Authorization header", async () => {
  const t = setup({ hash: "#token=abc", stored: { "nw-dashboard-token": "old" } });
  t.script.push(ok(snap(), GEN));
  t.app.start();
  await t.app.idle();
  assert.deepEqual(t.replaced, [[null, "", "/"]]);               // the fragment leaves the address bar
  assert.ok(!t.store.has("nw-dashboard-token"));                 // an old stored token is deleted
  assert.ok(!("Authorization" in t.calls[0].opts.headers));
  await t.clock.advance(15000, settle);
  assert.ok(!("Authorization" in t.calls[1].opts.headers));
  for (const c of t.calls) assert.ok(!c.url.includes("abc"), c.url);
  const all = IDS.map((id) => t.doc.getElementById(id).dump()).join("");
  assert.ok(!all.includes("abc"));

  const none = setup();
  none.script.push(ok(snap(), GEN));
  none.app.start();
  await none.app.idle();
  assert.deepEqual(none.replaced, []);
  assert.ok(!("Authorization" in none.calls[0].opts.headers));
});

// ---- SPEC-0640: the in-flight rows -------------------------------------------------------

const rowsOf = (t) => t.doc.getElementById("flow").children;
// each in-flight row's drilldown control; an error or empty line stands for itself
const cardsOf = (t) => rowsOf(t).map((c) => (c.classList.contains("flight-row") ? c.children[0].children[0] : c));
const byClass = (node, cls) => node.find((e) => e.classList.contains(cls));
const textOf = (card, cls) => byClass(card, cls).map((e) => e.textContent).join("|");
const svgOf = (card) => card.find((e) => e.tag === "svg")[0];
const titled = (t, text) => rowsOf(t).find((c) => textOf(c, "flight-id").includes(text));
const trackOf = (node) => node.find((e) => e.tag === "ol")[0];
const factsOf = (t) => rowsOf(t).map((r) => r.children[1].children.map((c) => c.textContent));

async function show(body, opts) {
  const t = setup(opts);
  t.script.push(ok(body, GEN));
  t.app.start();
  await t.app.idle();
  return t;
}

const att = (n, end = null, score = null, toFix = null) => ({ n, end, score, to_fix: toFix });
const back = (n, score = 50, toFix = 2) => att(n, "review", score, toFix);
const ALL = ["spec", "build", "tests", "review", "close", "delivered"];
const prog = (over = {}) => ({ stages: ALL, spec_rounds: 1, pass_score: 80, fix_rounds_left: 2,
  at: "build", park_reason: null, attempts: [att(1)], ...over });

test("in-flight rows on real snapshot output", { skip: !process.env.NW_DASH_FIXTURE }, async () => {
  const s = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).flow_snapshot;
  const t = await show(s);
  const lists = ["needs_you", "active", "conductor_handling", "waiting"];
  const want = [...new Set(lists.flatMap((k) => s[k].map((r) => r.campaign)))];
  assert.equal(rowsOf(t).length, want.length);
  const rowOf = (cid) => lists.flatMap((k) => s[k]).find((r) => r.campaign === cid);
  rowsOf(t).forEach((row, i) => {
    const r = rowOf(want[i]);
    const head = cardsOf(t)[i];
    assert.equal(head.tag, "button");
    assert.ok(textOf(head, "flight-id").includes(r.label));
    assert.equal(textOf(head, "row-title"), r.spec_title || "");     // SPEC-0627
    const model = APP.progressModel(r);
    assert.ok(model.available, r.campaign);
    assert.equal(head.find((e) => e.tag === "strong")[0].textContent, model.headline);
    assert.ok(trackOf(row).getAttribute("aria-label").includes(r.label));
    assert.equal(head.find((e) => e.tag === "ol").length, 0);         // never inside the button
    assert.equal(row.find((e) => e.classList.contains("flow-graph")).length, 0);
  });
  const loop = titled(t, "SPEC-0921");
  assert.equal(textOf(loop, "say-back"), "Sent back once");
  assert.ok(loop.textContent.includes("Second attempt, building"), loop.textContent);
  assert.ok(titled(t, "SPEC-0902").textContent.includes("Parked: human decision"));
  assert.equal(factsOf(t)[want.indexOf(rowOf(want.find((c) => c.startsWith("SPEC-0922"))).campaign)][0],
    "Conductor");
  assert.ok(titled(t, "SPEC-0923").textContent.includes("Waiting for a campaign slot"));
  assert.ok(titled(t, "IDEA-0924").textContent.includes("Show what each campaign is about"));
  assert.equal(titled(t, "SPEC-0904"), undefined);
  const done = t.doc.getElementById("done").children.find((c) => c.textContent.includes("SPEC-0904"));
  assert.ok(done && done.textContent.includes("delivered"), t.text("done"));
});

const DEF = {
  schema: "nw.flow.v1", id: "default",
  nodes: [{ id: "a", label: "Alpha" }, { id: "b", label: "Beta" }],
  edges: [{ id: "a>b", from: "a", to: "b", kind: "forward" }, { id: "b>a", from: "b", to: "a", kind: "loop" }],
  layout: { compact: { a: [0, 0], b: [1, 0] } },
};

function flowRow(campaign, over = {}) {
  return { campaign, spec_id: "SPEC-1", label: "SPEC-1", state: "IMPLEMENTING", why: "why " + campaign,
    progress: prog(), ...over };
}

const model = (state, progress = {}, over = {}) =>
  APP.progressModel(flowRow("C", { state, progress: prog(progress), ...over }));
const drawnBox = (m) => m.track.find((i) => i.kind === "box");
const specOf = (m) => m.track.find((i) => i.kind === "spec");
const endOf = (m) => m.track.find((i) => i.kind === "end");
const statuses = (item) => (item.steps || []).map((s) => s.status);

test("SPEC-0640 progressModel: the headline table", () => {
  const two = [back(1), att(2)];
  const cases = [
    ["SPEC_WRITING", {}, "Spec, being written"], ["SPEC_REVIEW", {}, "Spec, in review"],
    ["QUEUED", {}, "Queued"], ["OPENING", {}, "Opening"],
    ["IMPLEMENTING", { attempts: two }, "Second attempt, building"],
    ["GATING", { attempts: two }, "Second attempt, running tests"],
    ["TRIAGING", { attempts: two }, "Second attempt, in triage"],
    ["REVIEWING", { attempts: two }, "Second attempt, in review"],
    ["CLOSING", { attempts: two }, "Second attempt, closing"],
    ["DIVERGENCE_TRIAGE", { attempts: [back(1)] }, "After 1 attempt, in triage"],
    ["WAITING", { attempts: [back(1)] }, "Second attempt, waiting"],
    ["WAITING", { at: "spec", attempts: [] }, "Spec, waiting"],
    ["PARKED", { attempts: [back(1), back(2)] }, "Parked after 2 attempts"],
    ["PARKED", { attempts: [] }, "Parked before the first attempt"],
    ["ABANDONED", { attempts: two }, "Abandoned after 2 attempts"],
    ["CLOSING", { attempts: [] }, "Closing"],
    ["CLOSING", { stages: ["close", "delivered"], attempts: [] }, "Closing"],
    ["PARKED", { stages: ["close", "delivered"], attempts: [] }, "Parked"],
    ["WAITING", { stages: ["close", "delivered"], attempts: [], at: "close" }, "Waiting"],
    ["IMPLEMENTING", { attempts: Array.from({ length: 11 }, (_, i) => (i < 10 ? back(i + 1) : att(11))) },
      "Attempt 11, building"],
    ["IMPLEMENTING", { attempts: Array.from({ length: 10 }, (_, i) => (i < 9 ? back(i + 1) : att(10))) },
      "Tenth attempt, building"],
  ];
  for (const [state, progress, want] of cases) assert.equal(model(state, progress).headline, want, state);
  for (const state of ["GATING", "CLOSING"]) {
    assert.equal(model(state, { attempts: two }, { wait_text: "waiting" }).headline, "Second attempt, waiting");
  }
});

test("SPEC-0640 progressModel: send-back phrase, trend and fix rounds", () => {
  const say = (attempts, over = {}) => {
    const m = model("IMPLEMENTING", { attempts, ...over });
    return [m.phrase && m.phrase.text, m.phrase && m.phrase.back, m.rounds];
  };
  assert.deepEqual(say([]), [null, null, null]);
  assert.deepEqual(say([att(1)]), ["Not sent back", false, null]);
  assert.deepEqual(say([back(1), att(2)]), ["Sent back once", true, "2 fix rounds left"]);
  assert.deepEqual(say([back(1, 29), back(2, 72), att(3)], { fix_rounds_left: 1 }),
    ["Sent back twice, getting better", true, "1 fix round left"]);
  assert.deepEqual(say([back(1, 29), back(2, 72), back(3, 85), att(4)], { fix_rounds_left: 0 }),
    ["Sent back 3 times, getting better", true, "no fix rounds left"]);
  assert.deepEqual(say([back(1, 29), back(2, 72), back(3, 85), back(4, 70)], { fix_rounds_left: null }),
    ["Sent back 4 times, not getting better", true, null]);
  assert.equal(say([back(1, 0), back(2, 0), att(3)])[0], "Sent back twice, not getting better");
  // the open attempt has a score: it passed review, so no trend
  assert.equal(say([back(1, 29), att(2, null, 90, 0)])[0], "Sent back once");
});

test("SPEC-0640 progressModel: chips and their folding", () => {
  const chips = (attempts, over = {}) => model("IMPLEMENTING", { attempts, ...over }).track
    .filter((i) => i.kind === "chip" || i.kind === "old").map((c) => [c.title, c.sub, c.score ?? null]);
  assert.deepEqual(chips([back(1, 44), back(2, 72, 0), att(3, "tests"), att(4, "closing", 81, 0), att(5)]), [
    ["Review 44", "2 to fix", 44], ["Review 72", "below 80", 72], ["Tests failed", "sent back", null],
    ["Closing check failed", "sent back", null]]);
  assert.equal(chips([back(1, 72, 0), att(2)], { pass_score: null })[0][1], "sent back");
  assert.equal(chips([back(1, 60, 0), att(2)], { pass_score: 70 })[0][1], "below 70");
  assert.deepEqual(chips([att(1, "limit"), att(2)]), [["Sent back", "limit reached", null]]);
  assert.deepEqual(chips([att(1, "review"), att(2)]), [["Review", "sent back", null]]);
  const seven = [1, 2, 3, 4, 5, 6, 7].map((n) => back(n, n * 10));
  assert.deepEqual(chips([...seven, att(8)]).map((c) => c[0]),
    ["4 earlier", "Review 50", "Review 60", "Review 70"]);
});

test("SPEC-0640 progressModel: the current box, parked and waiting", () => {
  const open = model("GATING", { at: "tests" });
  assert.deepEqual([drawnBox(open).n, statuses(drawnBox(open))], [1, ["done", "current", "todo"]]);
  assert.deepEqual(statuses(endOf(open)), ["todo", "todo"]);
  assert.equal(specOf(open).step.status, "done");
  assert.equal(specOf(open).step.rounds, undefined);
  assert.equal(specOf(model("GATING", { spec_rounds: 2 })).step.rounds, "2 rounds");
  assert.deepEqual(statuses(endOf(model("CLOSING", { at: "close" }))), ["current", "todo"]);

  // a spec rework after the chips: an idle box, Spec current
  const rework = model("SPEC_WRITING", { at: "spec", attempts: [back(1)] });
  assert.ok(drawnBox(rework).idle && drawnBox(rework).n === null);
  assert.deepEqual(statuses(drawnBox(rework)), ["todo", "todo", "todo"]);
  assert.equal(specOf(rework).step.status, "current");
  assert.ok(drawnBox(model("QUEUED", { at: null, attempts: [] })).idle);

  // parked with every attempt sent back: the line alone
  const spent = model("PARKED", { attempts: [back(1)], at: "build", park_reason: "loop_exhausted" });
  assert.deepEqual(drawnBox(spent).steps, []);
  assert.deepEqual(drawnBox(spent).line, { text: "Parked: no fix rounds left", status: "parked" });

  // held in the queue after a send-back: still the idle box, with the line
  const queued = model("QUEUED", { attempts: [back(1)], at: null }, { wait_text: "waiting on X" });
  assert.ok(drawnBox(queued).idle);
  assert.deepEqual(statuses(drawnBox(queued)), ["todo", "todo", "todo"]);
  assert.equal(drawnBox(queued).line.text, "Waiting on X");
  for (const state of ["GATING", "CLOSING"]) {
    const spentWait = model(state, { attempts: [back(1)] }, { wait_text: "waiting" });
    assert.deepEqual(drawnBox(spentWait).steps, [], state);
  }

  const merge = model("PARKED", { stages: ["close", "delivered"], attempts: [], at: "close",
    park_reason: "rebase_conflict" });
  assert.equal(drawnBox(merge), undefined);
  assert.equal(statuses(endOf(merge))[0], "parked");
  assert.equal(endOf(merge).line.text, "Parked: rebase conflict");

  const atClose = model("PARKED", { at: "close", park_reason: "spec_status" });
  assert.equal(statuses(endOf(atClose))[0], "parked");
  assert.equal(drawnBox(atClose).line.text, "Parked: spec status");
  assert.equal(endOf(atClose).line, null);

  const train = model("CLOSING", { at: "close" }, { wait_text: "waiting to close behind SPEC-9" });
  assert.equal(train.headline, "First attempt, waiting");
  assert.equal(statuses(endOf(train))[0], "waiting");
  assert.equal(drawnBox(train).line.text, "Waiting to close behind SPEC-9");

  const slot = model("GATING", { at: "tests" }, { wait_text: "waiting for a gate slot (1/1 held)" });
  assert.deepEqual(statuses(drawnBox(slot)), ["done", "waiting", "todo"]);
  assert.equal(drawnBox(slot).line.text, "Waiting for a gate slot (1/1 held)");
  assert.equal(model("WAITING", { attempts: [back(1)] }).track.find((i) => i.line).line.text, "Waiting");

  const split = model("PARKED", { stages: ["spec", "close", "delivered"], attempts: [], at: "spec",
    park_reason: "cost_cap" });
  assert.equal(specOf(split).line.text, "Parked: cost cap");
  assert.equal(specOf(split).step.status, "parked");

  assert.equal(drawnBox(model("DIVERGENCE_TRIAGE", { attempts: [back(1)] })).note,
    "Triage: fix rounds not converging");
  const gone = model("ABANDONED", { at: "tests" });
  assert.deepEqual(statuses(drawnBox(gone)), ["done", "todo", "todo"]);
  assert.equal(drawnBox(gone).note, "Abandoned");
  assert.equal(drawnBox(model("ABANDONED", { attempts: [back(1)] })).note, "Abandoned");

  const fix = model("GATING", { stages: ["build", "tests", "close", "delivered"], at: "tests" });
  assert.deepEqual(drawnBox(fix).steps.map((s) => s.label), ["Build", "Tests"]);
  assert.equal(specOf(fix), undefined);
});

test("SPEC-0640 rows: the track is a list beside the button, with glyphs, hidden words and a gauge", async () => {
  const progress = prog({ at: "tests", attempts: [back(1, 44), att(2, "tests"), att(3)] });
  const t = await show(snap({ active: [flowRow("C 1", { state: "GATING", progress,
    activity: { kind: "gates" }, cost_usd: 15, cap_usd: 15, age_s: 60 })] }));
  const [row] = rowsOf(t);
  const [main] = row.children;
  assert.deepEqual(main.children.map((c) => c.tag), ["button", "ol"]);
  const track = trackOf(row);
  assert.equal(track.getAttribute("aria-label"), "Progress of SPEC-1");
  assert.deepEqual(track.children.map((li) => li.classList.toString()),
    ["tk-spec", "tk-chip", "tk-chip", "tk-box", "tk-end"]);
  assert.equal(track.children[1].textContent, "Attempt 1Review 442 to fix");
  assert.equal(track.children[2].textContent, "Attempt 2Tests failedsent back");
  const [full, empty] = byClass(track, "tk-gauge");
  for (const g of [full, empty]) assert.equal(g.getAttribute("aria-hidden"), "true");
  const [fill, pass] = full.children;
  assert.deepEqual([fill.tag, fill.getAttribute("y"), fill.getAttribute("height")], ["rect", "56", "44"]);
  assert.deepEqual([pass.tag, pass.getAttribute("y1")], ["line", "20"]);
  assert.ok(empty.classList.contains("is-none") && empty.children.length === 0);
  assert.equal(track.children[3].textContent, "Attempt 3\u2713Build doneTests currentReview not started");
  assert.ok(track.find((e) => e.tag === "i").every((i) => i.getAttribute("aria-hidden") === "true"));
  assert.ok(!t.doc.attrWrites.some(([, k]) => k === "style" || k === "href"));
  assert.ok(t.doc.created.every((e) => Object.keys(e.style).length === 0));
  assert.deepEqual(factsOf(t), [["Tests", "$15.00 of $15.00, at cap", "age 1m"]]);
  track.click();
  assert.equal(t.location.hash, "#/c/C%201");
  assert.equal(t.app.drill().cid, "C 1");
  cardsOf(t)[0].click();
  assert.equal(t.location.hash, "#/c/C%201");
});

test("SPEC-0640 rows: a gauge without a pass line, and a review send-back without a score", async () => {
  const progress = prog({ pass_score: null, attempts: [back(1, 44), att(2, "review"), att(3)] });
  const t = await show(snap({ active: [flowRow("C 1", { progress })] }));
  const track = trackOf(rowsOf(t)[0]);
  const [scored, unscored] = byClass(track, "tk-gauge");
  assert.deepEqual(scored.children.map((c) => c.tag), ["rect"]);
  assert.ok(unscored.classList.contains("is-none") && unscored.children.length === 0);
  assert.equal(track.children[2].textContent, "Attempt 2Reviewsent back");
});

test("SPEC-0640 rows: facts say who, what was spent and how old", async () => {
  const run = { kind: "run", persona: "review_collator", elapsed_s: 5 };
  const active = (c, over) => flowRow(c, { cost_usd: 2.63, cap_usd: 15, age_s: 5, activity: run, ...over });
  const t = await show(home({
    needs_you: [flowRow("N", { state: "PARKED", cost_usd: 1, cap_usd: 10, park_age_s: 5 })],
    active: [active("A"), active("T", { state: "CLOSING", activity: { kind: "gates" }, cap_usd: null }),
      active("I", { activity: { kind: "idle" } }),
      active("S", { state: "GATING", activity: { kind: "gates" }, wait_text: "waiting for a gate slot" })],
    conductor_handling: [flowRow("H", { state: "PARKED", cost_usd: 0, park_age_s: 5 })],
  }));
  assert.deepEqual(factsOf(t).map((f) => f[0]),
    ["Needs you", "Review collator", "Closing", "Idle", "Waiting", "Conductor"]);
  assert.equal(factsOf(t)[1][1], "$2.63 of $15.00");
  assert.equal(factsOf(t)[2][1], "$2.63 \u00b7 no cap");
  assert.equal(t.doc.created.filter((e) => e.tag === "progress").length, 0);
});

test("SPEC-0640 rows: one redraw per change, keeping focus otherwise", async () => {
  const body = (rev, over) => snap({ rev, active: [flowRow("C 1", over)] });
  const t = await show(body("r1"));
  const first = cardsOf(t)[0];
  first.focus();
  t.script.push(ok(body("r2", { cost_usd: 9 }), GEN));
  await t.app.poll();
  assert.ok(cardsOf(t)[0] === first && t.doc.activeElement === first);
  const steps = [{ progress: prog({ at: "tests" }) }, { wait_text: "waiting for a gate slot" },
    { state: "GATING" }, { why: "another why" }, { label: "SPEC-2" }, { spec_title: "A title" }];
  let shown = {};
  for (const [i, step] of steps.entries()) {
    const rev = `r${i + 3}`;
    const over = shown = { ...shown, ...step };           // one field changes each time
    const before = cardsOf(t)[0];
    t.script.push(ok(body(rev, over), GEN));
    await t.app.poll();
    assert.ok(cardsOf(t)[0] !== before, rev);
  }
});

test("SPEC-0640 rows: flow not available, no campaign, failed section and empty page", async () => {
  const err = await show(snap({ active: [flowRow("E", { progress: { error: "boom" }, cost_usd: 1 }),
    flowRow("G", { state: "GATING", progress: undefined, wait_text: "waiting for a gate slot" }),
    flowRow(undefined)], waiting: { error: "nope" } }));
  const [bad, gone, plain, line] = rowsOf(err);
  for (const want of ["SPEC-1", "IMPLEMENTING", "flow not available"]) {
    assert.ok(bad.textContent.includes(want), want);
  }
  assert.equal(trackOf(bad), undefined);
  assert.equal(svgOf(bad), undefined);
  assert.ok(bad.textContent.includes("$1.00"));
  assert.ok(gone.textContent.includes("Waiting for a gate slot"));
  assert.equal(plain.children[0].children[0].tag, "div");        // no campaign id: not a button
  assert.equal(line.textContent, "waiting: nope");
  const empty = await show(snap({ active: [] }));
  assert.equal(empty.text("flow"), "Nothing in flight.");
});

// ---- SPEC-0621: the home page -----------------------------------------------------------

const row = (campaign, over = {}) => ({ campaign, label: `L-${campaign}`, spec_id: `L-${campaign}`,
  state: "PARKED", cost_usd: 2, cap_usd: 10, ...over });
const totals = (over = {}, by = {}) => ({ ready: 0, blocked: 0, spend_today_usd: 0,
  finished_by_state: { MERGED: 0, HANDED_OFF: 0, ABANDONED: 0, ...by }, ...over });
const home = (over = {}) => snap({ active: [], waiting: [], conductor_handling: [], delivered: [],
  totals: totals(), ...over });

test("SPEC-0621 homeModel: buckets, order and one row per campaign", () => {
  const m = APP.homeModel(home({
    needs_you: [row("N")], active: [row("A"), row("R")], conductor_handling: [row("R"), row("H")],
    waiting: [row("W")], delivered: [row("D2", { state: "MERGED" }), row("D1", { state: "ABANDONED" })],
  }));
  assert.deepEqual(m.inflight.map((e) => [e.list, e.row.campaign]),
    [["needs_you", "N"], ["active", "A"], ["active", "R"], ["conductor_handling", "H"], ["waiting", "W"]]);
  assert.deepEqual(m.done.map((r) => r.campaign), ["D2", "D1"]);
  assert.deepEqual(m.failed, []);
  // a park only requested (R) stays running
  assert.equal(m.line, "2 running \u00b7 1 waiting \u00b7 2 parked (1 needs you) \u00b7 none delivered in the last 24 h");
});

test("SPEC-0621 homeModel: the status line's parts", () => {
  const line = (over) => APP.homeModel(home(over)).line;
  const err = { error: "boom" };
  const end = "none delivered in the last 24 h";
  assert.equal(line(), `Nothing in flight \u00b7 ${end}`);
  assert.equal(line({ needs_you: [row("1"), row("2")] }), `2 parked (2 need you) \u00b7 ${end}`);
  assert.equal(line({ conductor_handling: [row("1")] }), `1 parked \u00b7 ${end}`);
  assert.equal(line({ totals: totals({ ready: 2, blocked: 1 }, { MERGED: 6, HANDED_OFF: 1, ABANDONED: 3 }) }),
    "Nothing in flight \u00b7 2 queued \u00b7 1 blocked \u00b7 7 delivered in the last 24 h");
  assert.equal(line({ active: err }), `Running unknown \u00b7 ${end}`);
  assert.equal(line({ waiting: err, active: [row("1")] }), `1 running \u00b7 waiting unknown \u00b7 ${end}`);
  assert.equal(line({ needs_you: err }), `Parked unknown \u00b7 ${end}`);
  assert.equal(line({ conductor_handling: err, needs_you: [row("1")] }), `Parked unknown \u00b7 ${end}`);
  assert.equal(line({ totals: err }), "Nothing in flight \u00b7 delivered unknown");
  assert.equal(line({ delivered: err }), `Nothing in flight \u00b7 ${end}`);
});

test("SPEC-0621 homeModel: the delivered strip's summary", () => {
  const sum = (over) => APP.homeModel(home(over)).doneSummary;
  const two = [row("1", { state: "MERGED" }), row("2", { state: "ABANDONED" })];
  assert.equal(sum(), "Delivered in the last 24 h: 0");
  assert.equal(sum({ delivered: two, totals: totals({}, { MERGED: 1, ABANDONED: 1 }) }),
    "Delivered in the last 24 h: 1 \u00b7 1 abandoned");
  assert.equal(sum({ delivered: two, totals: totals({}, { MERGED: 6, HANDED_OFF: 1 }) }),
    "Delivered in the last 24 h: 7 \u00b7 latest 2 shown");
  assert.equal(sum({ delivered: two, totals: { error: "x" } }), "Delivered: latest 2 shown");
  assert.equal(sum({ delivered: { error: "x" } }), "Delivered: unavailable");
});

test("SPEC-0621 rows: facts by list, ages tick, cards and focus survive a facts-only render", async () => {
  const body = (rev, park, run, waited) => home({ rev, flow_definition: DEF,
    needs_you: [flowRow("N", { state: "PARKED", cost_usd: 2, cap_usd: 10, park_age_s: park })],
    active: [flowRow("A", { state: "GATING", ...run })],
    waiting: [flowRow("W", { state: "WAITING", cost_usd: 3, cap_usd: null, waiting_s: waited })] });
  const t = await show(body("r1", 100, { cost_usd: 1, cap_usd: 10, age_s: 10, activity: { kind: "gates" } }, 20));
  const facts = () => rowsOf(t).map((r) => r.children[1].textContent);
  assert.deepEqual(facts(), ["Needs you$2.00 of $10.00parked 1m", "Tests$1.00 of $10.00age 10s",
    "Waiting$3.00 \u00b7 no capwaiting 20s"]);
  const nodes = rowsOf(t).slice();
  const card = cardsOf(t)[0];
  card.focus();
  // every field the facts alone show changes: none of them may rebuild a row or a card
  t.script.push(ok(body("r2", 200, { cost_usd: 4, cap_usd: 20, age_s: 30,
    activity: { kind: "run", persona: "implementer", elapsed_s: 50 } }, 45), GEN));
  await t.app.poll();
  // booleans: a failing assert.equal on two nodes would spend minutes diffing the whole fake DOM
  assert.ok(rowsOf(t).length === nodes.length && rowsOf(t).every((r, i) => r === nodes[i]), "rows rebuilt");
  assert.ok(cardsOf(t)[0] === card, "card rebuilt");
  assert.ok(t.doc.activeElement === card, "focus lost");
  assert.deepEqual(facts(), ["Needs you$2.00 of $10.00parked 3m", "Implementer$4.00 of $20.00age 30s",
    "Waiting$3.00 \u00b7 no capwaiting 45s"]);
  await t.clock.advance(14000, settle);
  assert.ok(facts()[1].endsWith("age 44s"), facts()[1]);
});

test("SPEC-0621 strip: entries without a graph, an open strip stays open, empty and error states", async () => {
  const done = [row("D", { state: "MERGED", cost_usd: 1.5, flow: { current: null } })];
  const t = await show(home({ flow_definition: DEF, delivered: done, totals: totals({}, { MERGED: 1 }) }));
  const card = t.doc.getElementById("done-card");
  assert.equal(card.getAttribute("open"), null);          // the page never opens it
  card.setAttribute("open", "");                          // the reader does
  const host = t.doc.getElementById("done");
  assert.equal(host.textContent, "L-Ddelivered$1.50");
  assert.equal(svgOf(host), undefined);
  assert.equal(t.text("done-summary"), "Delivered in the last 24 h: 1");
  assert.equal(rowsOf(t)[0].textContent, "Nothing in flight.");
  host.find((e) => e.tag === "button")[0].click();
  assert.equal(t.location.hash, "#/c/D");
  const open = await show(home());
  open.doc.getElementById("done-card").setAttribute("open", "");
  assert.equal(open.text("done"), "Nothing finished.");
  open.script.push(ok(home({ rev: "r2", delivered: done, totals: totals({}, { MERGED: 1 }) }), GEN));
  await open.app.poll();
  assert.equal(open.doc.getElementById("done-card").getAttribute("open"), "");
  assert.equal(open.doc.getElementById("done-card").replaced, 0);
  assert.equal(open.text("done"), "L-Ddelivered$1.50");
  const bad = await show(home({ delivered: { error: "nope" } }));
  assert.equal(bad.text("done"), "delivered: nope");
  assert.equal(bad.text("done-summary"), "Delivered: unavailable");
});

test("SPEC-0621 failed totals: the error line in #spend, and the wording that does without them", async () => {
  const t = await show(home({ totals: { error: "boom" }, delivered: [row("D", { state: "MERGED" })] }));
  assert.equal(t.text("spend"), "totals: boom");
  assert.ok(t.doc.getElementById("spend").children[0].classList.contains("muted"));
  assert.equal(t.text("statusline"), "Nothing in flight \u00b7 delivered unknown");
  assert.equal(t.text("done-summary"), "Delivered: latest 1 shown");
});

test("SPEC-0621 events: the summary once, or type and label without one", async () => {
  const ev = { id: 1, ts: "2026-11-04T10:00:00+00:00", type: "parked", campaign: "C", spec_id: "SPEC-9" };
  const t = await show(home({ recent_events: [{ ...ev, summary: "" }, { ...ev, id: 2, summary: "parked SPEC-9 rate_limited" }] }));
  const [a, b] = t.doc.getElementById("events").children;
  assert.deepEqual(a.children.slice(1).map((c) => c.textContent), ["parked SPEC-9 rate_limited"]);
  assert.deepEqual(b.children.slice(1).map((c) => c.textContent), ["parked SPEC-9"]);
});

// ---- SPEC-0611: the drilldown's flow graph ----------------------------------------------

const DRILL_SKIP = { skip: !process.env.NW_DASH_FIXTURE };
const drillDoc = () => JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).drill;
const flowCardOf = (t) => t.doc.getElementById("drill-draw");
/* SPEC-0648: the box of the drawing that selects this flow node */
const BOX_OF = { implement: "implement", reviewers: "rev:conformance_reviewer", gate_run: "gates", close: "close", review_packet: "packet", collator: "collator" };
const runBox = (t, id) => flowCardOf(t).find((e) => e.attrs["data-box"] === id)[0];
const nodeOf = (t, id) => runBox(t, BOX_OF[id]);
/* SPEC-0658: everything opened is in the pane */
const paneText = (t) => t.doc.getElementById("drill-pane").textContent;
const opened = (t) => { const e = t.app.drill().stack.at(-1); return e ? e.item : null; };
const runsOf = (t) => byClass(t.doc.getElementById("drill-pane"), "pane-run").map((r) => r.children[0].textContent);
const openAll = (t) => {
  while (t.app.drill().stack.length) byKey(t, "drill-pane", "back").click();
  byKey(t, "drill-pane", "all").click();
};
const tailOf = (t) => byClass(t.doc.getElementById("drill-pane"), "tail")[0];
const buttonOf = (t, id, text) => t.doc.getElementById(id).find((e) => e.tag === "button" && e.textContent === text)[0];

async function openDrill(doc) {
  const t = setup({ hash: "#/c/" + doc.campaign });
  const answer = (url) => (url.includes("/tail") ? resp(404, {}) : url.includes("/api/campaigns/")
    ? resp(200, t.current) : resp(200, snap(), { date: httpDate(GEN) }));
  t.current = doc;
  for (let i = 0; i < 20; i += 1) t.script.push(() => answer(t.calls[t.calls.length - 1].url));
  t.app.start();
  await settle();
  await settle();
  await t.app.idle();
  await settle();
  return t;
}

// the node table, written out again from the spec
// ---- SPEC-0648: the identity line, rounds and drawing on the campaign page ----------------

test("SPEC-0658 All events: every run, older ones too, then the story with its raw toggle, unfiltered", DRILL_SKIP, async () => {
  const d = drillDoc();
  const t = await openDrill(d);
  assert.equal(paneOf(t).find((e) => e.tag === "button" && e.textContent === "All events").length, 1);
  nodeOf(t, "implement").click();                           // a box filters nothing
  openAll(t);
  assert.deepEqual(runsOf(t), d.runs.concat(d.older_runs).map((r) => r.run));
  assert.ok(paneText(t).includes("review open") && !paneText(t).includes("Showing:"), paneText(t));
  assert.equal(byKey(t, "drill-pane", "back").textContent, "← Findings");
  const inPane = (cls) => byClass(paneOf(t), cls);
  inPane("tl-group")[0].click();
  assert.ok(inPane("tl-group")[0].textContent.startsWith("▸ "));
  buttonOf(t, "drill-pane", "raw").click();
  assert.equal(inPane("tl").length, Object.keys(d.raw).length);
  buttonOf(t, "drill-pane", "story").click();
  assert.ok(inPane("tl-group")[0].textContent.startsWith("▸ "), "the reader's fold is kept");
});

test("SPEC-0649 a step that did not run opens by click and Enter and says what it does", DRILL_SKIP, async () => {
  const d = drillDoc();
  const t = await openDrill(d);
  const said = () => byClass(paneOf(t), "step-about").map((e) => e.textContent);
  assert.deepEqual(said(), []);
  for (const [id, label, line] of [["spec_review", "Spec review", "Reviews the spec before it is accepted."],
    ["gate_triage", "Gate triage", "Runs when a check fails, to find out why."],
    ["review_triage", "Review triage", "Decides which review findings to waive and which go back."],
    ["divergence", "Divergence", "Steps in when fix rounds keep raising new findings."]]) {
    for (const open of [(b) => b.click(), (b) => b.key("Enter")]) {
      assert.ok(runBox(t, id).classList.contains("is-off"), id);
      open(runBox(t, id));
      assert.equal(t.app.drill().sel, id);
      assert.deepEqual(said(), [line]);
      // SPEC-0657: a whole stage's heading names no round; the drawn line does
      assert.ok(paneText(t).includes(label) && paneText(t).includes("round 3"), paneText(t));
      runBox(t, id).click();                                // again: the list
      assert.equal(opened(t), null);
      assert.deepEqual(said(), []);
    }
  }
});

test("SPEC-0649 other transitions: no heading and no none unless there is something to list", DRILL_SKIP, async () => {
  const detail = async (flow) => {
    const d = drillDoc();
    d.artifacts = { error: "none" };
    Object.assign(d.flow, { other: [], unplaced: { runs: 0, cost_usd: 0 }, gaps: [] }, flow);
    const t = await openDrill(d);
    const button = byKey(t, "drill-notes", "ident-notes");
    if (!button) return "";
    button.click();
    const said = paneText(t).replace("\u2190 FindingsNotes", "");
    assert.equal(button.textContent, "Notes (1)");
    byKey(t, "drill-notes", "ident-notes").click();         // again: the list
    assert.equal(opened(t), null);
    return said;
  };
  assert.equal(await detail({}), "");
  assert.equal(await detail({ gaps: ["one line unreadable"] }), "gap: one line unreadable");
  const listed = await detail({ other: [{ from: "GATING", to: "IMPLEMENTING", count: 2 }] });
  assert.ok(listed.startsWith("Other transitions") && listed.includes("GATING → IMPLEMENTING ×2"), listed);
  const unplaced = await detail({ unplaced: { runs: 1, cost_usd: 0.25 } });
  assert.ok(unplaced.startsWith("Other transitionsUnplaced runs: 1"), unplaced);
});

const roundsOf = (t) => t.doc.getElementById("drill-rounds").find((e) => e.tag === "button");
const identOf = (t, cls) => byClass(t.doc.getElementById("drill-ident"), cls)[0];
const svgIn = (t) => flowCardOf(t).children[0];

test("SPEC-0648 rounds: a button per round redraws the drawing; the newest is followed unless an older one was picked", DRILL_SKIP, async () => {
  const t = await openDrill(drillDoc());
  assert.deepEqual(roundsOf(t).map((b) => b.textContent), ["1 ↩", "2 ↩", "3"]);
  const pressed = () => roundsOf(t).map((b) => b.attrs["aria-pressed"]);
  assert.deepEqual(pressed(), ["false", "false", "true"]);
  roundsOf(t)[0].click();
  assert.deepEqual(pressed(), ["true", "false", "false"]);
  assert.ok(svgIn(t).textContent.includes("sent back"));
  assert.equal(t.app.drill().round, 1);
  roundsOf(t)[2].click();
  assert.equal(t.app.drill().round, null);
});

test("SPEC-0648 identity line: figures on hover, and by activating the time and the cost", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.flow.gaps = ["one line unreadable"];
  const t = await openDrill(d);
  const line = t.doc.getElementById("drill-ident").textContent;
  assert.ok(line.includes(d.state.label) && line.includes(d.state.state), line);
  const more = () => (opened(t) ? paneText(t) : "");
  const gaps = () => byKey(t, "drill-ident", "ident-gaps");
  gaps().click();
  assert.ok(more().includes("ledger incomplete: one line unreadable"), more());
  assert.ok(identOf(t, "ident-time").attrs.title.startsWith("Spec "));
  assert.ok(identOf(t, "ident-cost").attrs.title.startsWith("$"));
  identOf(t, "ident-time").click();
  assert.ok(more().includes("Implement") && more().includes("Parked") && more().includes("not in the total"), more());
  assert.equal(identOf(t, "ident-time").attrs["aria-expanded"], "true");
  identOf(t, "ident-cost").click();
  assert.ok(more().includes("$") && !more().includes("Implement"), more());
  assert.equal(t.app.drill().stack.length, 1, "an outside opener replaces");
  identOf(t, "ident-cost").click();
  assert.equal(opened(t), null);
  assert.equal(identOf(t, "ident-cost").attrs["aria-expanded"], "false");
});

test("SPEC-0648 reload: round, selection, toggle, scroll, opened finding and focus are kept; no redraw without a change", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.state.state = "IMPLEMENTING";
  d.flow.findings = [{ key: "k1", title: "a finding", severity: "major", loops: [3], personas: ["conformance_reviewer"], node: "reviewers", detail: "why", lead: "why" }];
  const t = await openLive(d);
  const mark = () => flowCardOf(t).find((e) => e.attrs["data-k"] === "mark:conformance_reviewer:k1")[0];
  mark().key("Enter");
  assert.equal(t.app.drill().sel, "rev:conformance_reviewer");
  const pane = () => t.doc.getElementById("drill-pane").textContent;
  assert.deepEqual(opened(t), { type: "finding", key: "k1" });
  assert.ok(pane().includes("a finding") && pane().includes("why"), pane());
  flowCardOf(t).scrollLeft = 77;
  mark().focus();
  const svg = svgIn(t), hosts = ["drill-draw", "drill-rounds", "drill-ident"].map((id) => t.doc.getElementById(id));
  const counts = hosts.slice(0, 2).map((h) => h.replaced);
  await t.pass(10000);
  assert.equal(svgIn(t), svg);
  assert.deepEqual(hosts.slice(0, 2).map((h) => h.replaced), counts);
  t.current.flow.findings[0].title = "renamed";
  await t.pass(10000);
  assert.notEqual(svgIn(t), svg);
  assert.equal(flowCardOf(t).scrollLeft, 77);
  assert.equal(t.doc.activeElement, mark());
  assert.equal(t.app.drill().sel, "rev:conformance_reviewer");
  assert.ok(pane().includes("again") || pane().includes("renamed"));   // the item stays open
  roundsOf(t)[0].click();
  roundsOf(t)[0].focus();
  t.current.flow.findings[0].title = "again";
  await t.pass(10000);
  assert.equal(t.app.drill().round, 1);
  assert.equal(t.doc.activeElement, roundsOf(t)[0]);
  assert.equal(roundsOf(t)[0].attrs["aria-pressed"], "true");
  t.location.hash = "#/c/OTHER";
  t.app.route();
  assert.deepEqual([t.app.drill().sel, t.app.drill().round, t.app.drill().stack], [null, null, []]);
});

test("SPEC-0648 artifacts: the packet, collator and reviewer show the round's dataflow", DRILL_SKIP, async () => {
  const d = leanDoc();
  d.facts.rounds = [{ loop: 1, passed: true, score: 90, pass_score: 80, reviewers: [{ persona: "conformance_reviewer", run_id: "001-conf", verdict: "pass", score: 90, findings: 1 }] }];
  const t = await openDrill(d);
  const detail = () => t.doc.getElementById("drill-pane").textContent;
  assert.ok(!detail().includes("dataflow"));
  nodeOf(t, "review_packet").click();
  assert.ok(detail().includes("Review packet, round 1") && detail().includes("Acceptance criteria"), detail());
  nodeOf(t, "collator").click();
  assert.ok(detail().includes("Out of scope"), detail());
});

test("SPEC-0648 degraded documents say so and keep the rest of the page", DRILL_SKIP, async () => {
  for (const breakIt of [(d) => { d.flow = { error: "boom" }; }, (d) => { d.facts = { error: "boom" }; },
    (d) => { delete d.flow; }, (d) => { delete d.facts; }]) {
    const d = drillDoc();
    breakIt(d);
    const t = await openDrill(d);
    assert.equal(flowCardOf(t).textContent, "flow not available");
    openAll(t);
    assert.deepEqual(runsOf(t), d.runs.concat(d.older_runs).map((r) => r.run));
    assert.ok(paneText(t).includes("review open"));
    assert.ok(t.doc.getElementById("drill-ident").textContent.includes(d.state.label));
  }
  const older = drillDoc();
  older.older_runs = { error: "boom" };
  const o = await openDrill(older);
  openAll(o);
  assert.ok(paneText(o).includes("older runs not available") && runsOf(o).length > 0, paneText(o));

  const bare = drillDoc();                                  // no story: the last 40 events
  bare.story = bare.raw = { error: "no story" };
  const b = await openDrill(bare);
  openAll(b);
  assert.equal(byClass(paneOf(b), "tl").length, bare.timeline.length);
});

test("SPEC-0648 an unchanged item is not rebuilt and a focused run row keeps the focus", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  openAll(t);
  const key = "run:" + t.current.runs[0].run;
  const row = () => byKey(t, "drill-pane", key);
  row().focus();
  const before = row(), n = paneOf(t).replaced;
  await t.pass(10000);
  assert.equal(paneOf(t).replaced, n);
  assert.ok(t.doc.activeElement === before);
  for (const change of [() => { t.current.story.lines += 1; }, () => { t.current.runs[0].status = "changed"; }]) {
    const old = row();
    old.focus();
    change();
    await t.pass(10000);
    assert.ok(row() !== old && t.doc.activeElement === row());
  }
});

/* ---- the queue roadmap (SPEC-0635), on real endpoint output ---- */

const ROAD_SKIP = { skip: !process.env.NW_DASH_FIXTURE };
const roadDocs = () => JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).roadmap;
const settled = async (t) => { for (let i = 0; i < 4; i += 1) { await settle(); await t.app.idle(); } };
const roadCalls = (t) => t.calls.filter((c) => c.url.startsWith("/api/roadmap"));
const inId = (t, id) => t.doc.getElementById(id);
const roadList = (t) => inId(t, "road-list");
const roadBlocks = (t) => byClass(roadList(t), "road-block");
const numOf = (id) => String(id).replace(/^SPEC-/, "");
const roadRow = (t, id) => roadBlocks(t).find((r) => byClass(r, "road-id")[0].textContent === numOf(id));
const roadMsg = (t) => inId(t, "road-msg").textContent;
const words = (node, cls) => byClass(node, cls).map((e) => e.textContent);
const lanesOf = (t) => byClass(roadList(t), "road-lane");
const roadCards = (t) => byClass(roadList(t), "road-card");
const namesOf = (t) => byClass(roadList(t), "road-name");
const panelOf = (t) => byClass(roadList(t), "road-panel")[0];
const idsIn = (node) => byClass(node, "road-block").map((b) => words(b, "road-id")[0]);
const shown = (t) => roadList(t).all().map((e) => e.textContent).join("|");
const flatRows = (rows) => rows.flatMap((r) => [r, ...flatRows(r.children)]);
const choose = (t, id) => {
  const b = roadRow(t, id);
  if (b.attrs["aria-pressed"] !== "true") b.click();
  return b;
};
const pressEscape = (t) => t.doc.listeners.keydown.forEach((fn) => fn({ key: "Escape" }));
/* writes to the roadmap's own elements (the snapshot's page writes elsewhere) */
const allWrites = (t) => [roadList(t), ...roadList(t).all()].reduce((n, e) => n + e.written, 0);

const mkRow = (t, id, over = {}) => ({ ...t.docs.doc.sections[0].rows[0], id, key: `Meta-Tools/${id}`,
  title: `title ${id}`, project: "Meta-Tools", spec_status: "accepted", campaign: null, state: null,
  needs: [], frees: 0, frees_ids: [], parent: null, also_needs: [], after: [], cycle: [], blocked_by: [],
  park_reason: null, hold: null, ticked_not_closed: false, parts: null, note: null, action: null,
  short_title: null, section: "can_start", started: false, progress: null, kind: "feature",
  children: [], ...over });
const mkDoc = (t, ...sections) => ({ ...t.docs.doc,
  sections: sections.map(([key, rows]) => ({ key, title: key.toUpperCase(), rows })) });
/* a changed 200 with this document */
async function redraw(t, body) {
  t.seq = (t.seq || 0) + 1;
  t.body = body;
  t.tag = `t${t.seq}`;
  await t.bump(`s${t.seq}`);
}
/* a page whose fetches are answered by URL; `t.road(opts)` may be replaced */
async function openRoad(hash = "#/roadmap", road) {
  const t = setup({ hash });
  t.docs = roadDocs();
  t.rev = "r1";
  t.body = t.docs.doc;
  t.tag = "a";
  t.serve = (opts) => {
    const etag = `"${t.tag}"`;
    return opts.headers["If-None-Match"] === etag ? resp(304, null) : resp(200, t.body, { etag });
  };
  t.road = road || t.serve;
  const answer = () => {
    const { url, opts } = t.calls[t.calls.length - 1];
    if (url.startsWith("/api/roadmap")) return t.road(opts);
    if (url.startsWith("/api/campaigns/")) return resp(404, {});
    return resp(200, snap({ rev: t.rev }), { etag: `"${t.rev}"`, date: httpDate(GEN) });
  };
  for (let i = 0; i < 300; i += 1) t.script.push(answer);
  t.go = async (h) => { t.location.hash = h; t.app.route(); await settled(t); };
  t.bump = async (rev) => { t.rev = rev; await t.app.poll(); await settled(t); };
  t.wait = (ms) => t.clock.advance(ms, () => settled(t));
  t.app.start();
  await settled(t);
  return t;
}

test("roadmap: every row of the document is shown once, with campaign links in the panel", ROAD_SKIP, async () => {
  const t = await openRoad();
  assert.ok(!inId(t, "road").classList.contains("hidden") && inId(t, "main").classList.contains("hidden"));
  const rows = flatRows(t.docs.doc.sections.flatMap((s) => s.rows));
  assert.equal(roadBlocks(t).length + namesOf(t).length + roadCards(t).length, rows.length);
  assert.equal(roadBlocks(t).length, rows.filter((r) => r.kind !== "epic").length);
  assert.equal(roadMsg(t), "");
  for (const e of [...roadBlocks(t), ...namesOf(t), ...roadCards(t)]) {
    assert.equal(e.tag, "button");
    assert.equal(e.attrs["aria-pressed"], "false");
  }
  choose(t, "SPEC-0931");
  const open = byClass(panelOf(t), "camp")[0];
  assert.ok(open.textContent.startsWith("Open campaign "));
  open.click();
  await settled(t);
  assert.ok(t.location.hash.startsWith("#/c/"));
});

test("roadmap: lanes, cards, counts and the first and last lines", ROAD_SKIP, async () => {
  const t = await openRoad();
  const epic = (id, over = {}) => mkRow(t, id, { kind: "epic", short_title: `name ${id}`,
    section: "open_projects", parts: { finished: 0, rejected: 0, total: 1, closable: false },
    progress: { finished: 0, started: 0, not_started: 1, total: 1 }, ...over });
  const of = (id) => ({ parent: { id, title: id } });
  await redraw(t, mkDoc(t, ["can_start", [
    epic("E1", { parts: { finished: 2, rejected: 0, total: 5, closable: false },
      progress: { finished: 1, started: 2, not_started: 1, total: 4 } }),
    epic("E2", of("E1")), epic("E3"),
    epic("E4", { ...of("E3"), section: "to_close", parts: { finished: 2, rejected: 0, total: 2, closable: true },
      progress: { finished: 1, started: 0, not_started: 0, total: 1 } }),
    epic("E5", { parts: { finished: 0, rejected: 0, total: 0, closable: false }, progress: { finished: 0, started: 0, not_started: 0, total: 0 } }),
    mkRow(t, "A", of("E1")), mkRow(t, "B", { ...of("E1"), needs: ["A"], section: "blocked" }),
    mkRow(t, "C", of("E2")), mkRow(t, "L"), mkRow(t, "O", { project: "other" }),
    mkRow(t, "P", of("E9"))]]));
  const [e1, e2, loose, closing] = lanesOf(t);
  assert.equal(lanesOf(t).length, 4);
  assert.deepEqual([idsIn(e1), idsIn(e2), idsIn(loose).sort()], [["A", "B"], ["C"], ["L", "O", "P"]]);
  assert.deepEqual(words(e1, "road-name"), ["name E1 "]);
  assert.deepEqual(words(e1, "road-count"), ["1 of 4 finished", "2 started, 1 not started"]);
  assert.equal(byClass(e1, "road-bar")[0].attrs["aria-label"], "1 finished, 2 started, 1 not started");
  assert.equal(byClass(e1, "road-bar")[0].attrs.role, "img");
  assert.deepEqual(byClass(e1, "road-bar")[0].children.map((c) => String(c.classList)),
                   ["is-finished", "is-started", "is-started", "is-rest"]);
  assert.equal(byClass(e1, "road-also")[0].textContent, "Also waits for name E2");
  assert.deepEqual(words(e2, "road-count"), ["0 of 1 finished", "1 not started"]);
  assert.ok(loose.textContent.includes("Not in a project") && loose.textContent.includes("other"));
  assert.ok(closing.textContent.includes("Ready to close"));
  assert.deepEqual(roadCards(t).map((c) => [words(c, "road-title")[0], words(c, "road-words-card")[0]]), [
    ["name E4", "1 of 1 finished"], ["name E3", "0 of 1 finished. Waits for name E4 to close"],
    ["name E5", "No parts yet"]]);
  assert.equal(byClass(closing, "road-counts")[0].textContent, "1 project, 1 waiting, 1 not ready");
  assert.equal(roadList(t).children[0].textContent.split(". ")[0],
    "5 specs have nothing in their way, 1 is waiting, 1 project is ready to close");
  assert.match(roadList(t).children[0].textContent, /free slots?\.$/);
  assert.match(roadList(t).children[roadList(t).children.length - 1].textContent, /finished \u00b7 open ideas: /);

  await redraw(t, mkDoc(t, ["open_projects", [epic("E1"), mkRow(t, "A", of("E1"))]]));
  assert.equal(lanesOf(t).length, 1);
  assert.deepEqual(idsIn(lanesOf(t)[0]), ["A"]);

  /* SPEC-0639: zero groups are left out, the project count never */
  const closingCount = () => byClass(lanesOf(t).at(-1), "road-counts")[0].textContent;
  const done = { parts: { finished: 1, rejected: 0, total: 1, closable: true } };
  await redraw(t, mkDoc(t, ["to_close", [epic("E1", done), epic("E2", done)]]));
  assert.equal(closingCount(), "2 projects");
  await redraw(t, mkDoc(t, ["open_projects", [epic("E1", { parts: null })]]));
  assert.equal(closingCount(), "0 projects, 1 not ready");
  assert.equal(roadCards(t).length, 1);
});

test("roadmap: rejected parts are counted apart, and closing follows parts.closable", ROAD_SKIP, async () => {
  const t = await openRoad();
  const epic = (id, parts, progress) => mkRow(t, id, { kind: "epic", short_title: `name ${id}`,
    section: parts.closable ? "to_close" : "open_projects",
    parts: { finished: 0, rejected: 0, total: 0, closable: false, ...parts },
    progress: { finished: 0, started: 0, not_started: 0, total: 0, rejected: 0, ...progress } });
  await redraw(t, mkDoc(t, ["open_projects", [
    epic("E1", { finished: 1, rejected: 1, total: 3 }, { finished: 1, not_started: 1, total: 2, rejected: 1 }),
    mkRow(t, "A", { parent: { id: "E1", title: "E1" } }),
    epic("E2", { finished: 1, rejected: 2, total: 3, closable: true }, { finished: 1, total: 1, rejected: 2 }),
    epic("E3", { rejected: 2, total: 2 }, { rejected: 2 }),
    /* equal numbers are not enough: only the document says an epic may be closed */
    epic("E4", { finished: 1, total: 1 }, { finished: 1, total: 1 }),
    epic("E5", { rejected: 1, total: 2 }, { not_started: 1, total: 1, rejected: 1 }),
    { ...epic("E6", { total: 1 }, { not_started: 1, total: 1 }), parent: { id: "E5", title: "E5" } }]]));
  const [project, closing] = lanesOf(t);
  assert.deepEqual(words(project, "road-count"), ["1 of 2 finished", "1 not started", "1 rejected"]);
  const card = (id) => roadCards(t).find((c) => words(c, "road-title")[0] === `name ${id}`);
  assert.deepEqual(["E2", "E3", "E4"].map((id) => words(card(id), "road-words-card")[0]),
    ["1 of 1 finished, 2 rejected", "All parts rejected", "1 of 1 finished"]);
  assert.deepEqual(["E2", "E3", "E4"].map((id) => card(id).classList.contains("is-go")),
    [true, false, false]);
  assert.equal(words(card("E5"), "road-words-card")[0],
    "0 of 1 finished, 1 rejected. Waits for name E6 to close");
  assert.equal(byClass(closing, "road-counts")[0].textContent, "1 project, 1 waiting, 3 not ready");
});

test("roadmap: state words, marks, Holds up, heights and colours", ROAD_SKIP, async () => {
  const t = await openRoad();
  const table = [
    [{ section: "parked", state: "PARKED" }, "Parked", "is-parked"],
    [{ section: "queued", state: "QUEUED" }, "Queued", "is-queued"],
    [{ section: "running", state: "IMPLEMENTING", started: true }, "Running: implementing", "is-running"],
    [{ section: "blocked", cycle: ["SPEC-0007"] }, "In a cycle with 0007"],
    [{ section: "blocked", ticked_not_closed: true }, "Built, not closed", null, ["Z"]],
    [{ section: "can_start", ticked_not_closed: true }, "Built, needs closing", "is-go"],
    [{ section: "blocked", started: true }, "Started, nobody on it", null, ["Z"]],
    [{ section: "blocked", spec_status: "draft" }, "Not started, needs acceptance", null, ["Z"]],
    [{ section: "blocked" }, "Blocked"],
    [{ section: "stopped" }, "Stopped earlier", "is-go"],
    [{ section: "unattended", started: true }, "Started, nobody on it", "is-go"],
    [{ section: "unattended", state: "MERGED" }, "Campaign merged, not closed", "is-go"],
    [{ section: "can_start" }, "Can start", "is-go"],
    [{ section: "needs_acceptance", spec_status: "proposed" }, "Needs acceptance", "is-go"],
  ];
  const rows = table.map(([over, , , needs], i) => mkRow(t, `R${i}`, { ...over, needs: needs || [] }));
  await redraw(t, mkDoc(t, ["can_start", rows]));
  table.forEach(([over, want, cls], i) => {
    const b = roadRow(t, `R${i}`);
    assert.deepEqual(words(b, "road-state"), [want], `R${i}`);
    for (const c of ["is-go", "is-running", "is-parked", "is-queued"]) {
      assert.equal(b.classList.contains(c), c === cls, `R${i} ${c}`);
    }
    assert.equal(b.classList.contains("is-new"), !over.started, `R${i} dashed`);
  });

  const ids = ["B", "C", "D", "F", "G", "H", "I"];
  await redraw(t, mkDoc(t, ["queued", [
    mkRow(t, "A", { state: "QUEUED", section: "queued", needs: ["SPEC-0001"], project: "other",
      cycle: ["SPEC-0003"], park_reason: "budget_cap", hold: "held by human: wait",
      blocked_by: ["a", "b"], ticked_not_closed: true, parts: { finished: 1, rejected: 1, total: 3, closable: false },
      note: "campaign merged", action: { kind: "close", requested_at: "2026-12-23T10:00:00+00:00" },
      frees_ids: ids }),
    mkRow(t, "K", { project: "other", frees_ids: ["B"] }),
    ...ids.map((id) => mkRow(t, id, { project: "other" }))]]));
  const a = roadRow(t, "A");
  assert.deepEqual(words(a, "road-mark"), ["other", "queued", "cycle with SPEC-0003", "parked: budget_cap",
    "held by human: wait", "blocked: a; b", "ticked, not closed", "1/3 parts finished, 1 rejected",
    "close requested", "campaign merged"]);
  assert.deepEqual(words(a, "road-holds"), ["Holds up 7"]);
  assert.ok(a.classList.contains("road-h6"));
  const k = roadRow(t, "K");
  assert.deepEqual(words(k, "road-holds"), []);
  assert.ok(k.classList.contains("road-h1"));
});

test("roadmap: the epic table", ROAD_SKIP, async () => {
  const t = await openRoad();
  const table = [
    [{ section: "parked", state: "PARKED" }, ["Parked"]],
    [{ section: "queued", state: "QUEUED" }, ["Queued"]],
    [{ section: "running", state: "DESIGNING" }, ["Running: designing"]],
    [{ section: "blocked", cycle: ["SPEC-0007"] }, ["In a cycle with 0007"]],
    [{ section: "blocked", needs: ["SPEC-0008"] }, ["Not started"]],
    [{ section: "blocked", spec_status: "draft" }, ["Not started, needs acceptance"]],
    [{ section: "open_projects", spec_status: "proposed" }, ["Needs acceptance"]],
    [{ section: "open_projects", spec_status: "accepted" }, []],
    [{ section: "to_close", parts: { finished: 1, rejected: 0, total: 1, closable: true } }, []],
  ];
  await redraw(t, mkDoc(t, ["open_projects", table.map(([over], i) => mkRow(t, `E${i}`, {
    kind: "epic", short_title: `E${i}`, parts: { finished: 0, rejected: 0, total: 1, closable: false },
    progress: { finished: 0, started: 0, not_started: 1, total: 1 }, ...over }))]));
  const card = (i) => roadCards(t).find((c) => words(c, "road-title")[0] === `E${i}`);
  table.forEach(([, want], i) => assert.deepEqual(words(card(i), "road-state"), want, `E${i}`));
  assert.deepEqual(words(card(4), "road-wait"), ["Waits for 0008"]);
  assert.ok(!card(0).textContent.includes("parts finished"));
});

test("roadmap: selecting lights the chain, dims the rest and fills the panel", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["can_start", [
    mkRow(t, "A", { short_title: "first", frees_ids: ["B", "C"], section: "can_start",
      parent: { id: "E", title: "Epic" } }),
    mkRow(t, "B", { short_title: "second", needs: ["A"], also_needs: [], frees_ids: ["C"],
      parent: { id: "E", title: "Epic" }, section: "blocked", spec_status: "accepted" }),
    mkRow(t, "C", { needs: ["B"], section: "blocked", parent: { id: "E", title: "Epic" } }),
    mkRow(t, "D", { also_needs: ["A"], note: "a note" }),
    mkRow(t, "F"), mkRow(t, "G", { needs: ["F"], section: "blocked" }),
    mkRow(t, "E", { kind: "epic", short_title: "Epic", section: "open_projects",
      parts: { finished: 0, rejected: 0, total: 1, closable: false }, progress: { finished: 0, started: 0, not_started: 1, total: 1 } })]]));
  const b = roadRow(t, "B");
  b.focus();
  b.click();
  assert.equal(b.attrs["aria-pressed"], "true");
  assert.ok(roadList(t).classList.contains("is-picking"));
  assert.deepEqual(roadBlocks(t).filter((x) => x.classList.contains("is-lit"))
    .map((x) => words(x, "road-id")[0]).sort(), ["A", "B", "C"]);
  assert.ok(t.doc.activeElement === b, "a pointer click leaves the focus");
  const lit = () => byClass(roadList(t), "road-lines").flatMap((s) => s.children)
    .map((path) => path.classList.contains("is-lit"));
  assert.deepEqual([lit().length, lit().filter(Boolean).length], [6, 4]);   // a line and its arrow
  const text = panelOf(t).textContent;
  for (const part of ["B Not started", "title B", "Status: accepted", "Waits for A first",
    "Holds up C", "Part of: E Epic", "Close"]) assert.ok(text.includes(part), `${part}: ${text}`);
  pressEscape(t);
  assert.ok(!panelOf(t), "no panel");
  assert.equal(b.attrs["aria-pressed"], "false");
  assert.ok(!roadList(t).classList.contains("is-picking"));
  assert.ok(t.doc.activeElement === b, "focus on b");

  b.click({ detail: 0 });                               // the keyboard
  assert.ok(t.doc.activeElement === panelOf(t), "focus on p");
  byClass(panelOf(t), "road-close")[0].click();
  assert.ok(t.doc.activeElement === b, "focus on b");
  assert.ok(!panelOf(t), "no panel");
  b.click();
  b.click();                                            // selecting again clears
  assert.ok(!panelOf(t), "no panel");

  assert.ok(!lit().some(Boolean));
  choose(t, "D");
  assert.ok(panelOf(t).textContent.includes("Nothing in its way"));
  assert.ok(panelOf(t).textContent.includes("Also needs A first"));
  assert.deepEqual(words(panelOf(t), "road-mark"), ["a note"]);
  /* SPEC-0639: an id `Waits for` lists is not repeated under `Also needs` */
  const alsoLines = () => byClass(panelOf(t), "road-info")[0].children.map((c) => c.textContent)
    .filter((x) => x.startsWith("Also needs"));
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "N"),
    mkRow(t, "D", { needs: ["A"], also_needs: ["A"], section: "blocked" })]]));
  choose(t, "A"); choose(t, "D");
  assert.ok(panelOf(t).textContent.includes("Waits for A"));
  assert.deepEqual(alsoLines(), []);
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "N"),
    mkRow(t, "D", { needs: ["A"], also_needs: ["A", "N"], section: "blocked" })]]));
  assert.deepEqual(alsoLines(), ["Also needs N N"]);
  await redraw(t, mkDoc(t, ["open_projects", [
    mkRow(t, "E", { kind: "epic", short_title: "Epic", section: "open_projects",
      progress: { finished: 0, started: 0, not_started: 0, total: 0 } }),
    mkRow(t, "D")]]));
  namesOf(t).concat(roadCards(t))[0].click();                                // an epic dims nothing
  assert.ok(panelOf(t).textContent.includes("title E"));
  assert.ok(!roadList(t).classList.contains("is-picking"));
});

test("roadmap: lanes fold, and blocks say all they wait for", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"),
    mkRow(t, "B", { needs: ["A", "SPEC-0009"], section: "blocked" })]]));
  const b = roadRow(t, "B");
  assert.deepEqual(byClass(b, "road-wait").map((e) => [e.classList.contains("is-wide"), e.textContent]),
    [[true, "Waits for 0009"], [false, "Waits for A, 0009"]]);
  const lane = lanesOf(t)[0];
  const fold = byClass(lane, "road-fold")[0];
  assert.deepEqual([fold.tag, fold.textContent, fold.attrs["aria-expanded"]], ["button", "Show", "false"]);
  fold.click();
  assert.deepEqual([fold.textContent, fold.attrs["aria-expanded"]], ["Hide", "true"]);
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "C")]]));
  assert.ok(lanesOf(t)[0].classList.contains("is-open"), "an open lane stays open");
});

test("roadmap: a chain of six renders in its own box; a line over columns goes through gaps", ROAD_SKIP, async () => {
  const t = await openRoad();
  const chain = ["A", "B", "C", "D", "F", "G"].map((id, i, all) => mkRow(t, id, i ? { needs: [all[i - 1]] } : {}));
  await redraw(t, mkDoc(t, ["can_start", chain]));
  const graph = byClass(roadList(t), "road-graph")[0];
  assert.equal(byClass(graph, "road-col").length, 6);
  assert.ok(graph.parentNode.classList.contains("road-scroll"));

  const box = (e) => {
    const col = e.parentNode && e.parentNode.classList.contains("road-col") ? e.parentNode : null;
    if (!col) return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 };
    const x = byClass(col.parentNode, "road-col").indexOf(col) * 200;
    const y = col.children.indexOf(e) * 100 + t.shift;
    const height = e.classList.contains("road-gap") ? 6 : 60;
    return { left: x, right: x + 100, width: 100, top: y, bottom: y + height, height };
  };
  t.shift = 0;
  t.doc.layout = box;
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"] }),
    mkRow(t, "C", { needs: ["B"] }), mkRow(t, "E"), mkRow(t, "F", { needs: ["C", "E"] })]]));
  const g = byClass(roadList(t), "road-graph")[0];
  assert.equal(byClass(g, "road-col").length, 4);
  const gaps = byClass(g, "road-gap");
  assert.equal(gaps.length, 2);                          // E to F skips the second and third
  const paths = () => byClass(g, "road-lines")[0].children.map((p) => p.attrs.d);
  for (const gap of gaps) {
    const z = box(gap);
    assert.ok(paths().some((d) => d.includes(`${z.left} ${z.top + 3}L${z.right} ${z.top + 3}`)), paths().join());
  }
  const before = paths();
  t.shift = 7;
  t.doc.resize();
  t.doc.resize();
  assert.equal(t.doc.frames.length, 1, "once a frame");
  t.doc.frames.pop()();
  assert.notDeepEqual(paths(), before);
});

test("roadmap: coming back from a drilldown fetches without the old ETag and redraws", ROAD_SKIP, async () => {
  const t = await openRoad();
  await t.wait(6000);                                      // past any retry of the first load
  const before = shown(t);
  choose(t, "SPEC-0931");
  byClass(panelOf(t), "camp")[0].click();
  await settled(t);
  const n = roadCalls(t).length;
  await t.go("#/roadmap");
  assert.equal(roadCalls(t).length, n + 1);
  assert.equal(roadCalls(t)[n].opts.headers["If-None-Match"], undefined);
  assert.equal(shown(t), before);                          // nothing selected again
});

test("roadmap: loading, no unfinished work, and the old project route", ROAD_SKIP, async () => {
  let release;
  const t = await openRoad("#/roadmap/Meta-Tools", () => new Promise((r) => { release = r; }));
  assert.equal(roadMsg(t), "Loading the roadmap\u2026");
  assert.equal(roadCalls(t)[0].url, "/api/roadmap");
  release(resp(200, { ...t.docs.doc, sections: [] }, { etag: '"e"' }));
  await settled(t);
  assert.equal(roadMsg(t), "");
  assert.ok(roadList(t).textContent.includes("No unfinished work."));
  assert.equal(lanesOf(t).length, 0);
  const n = roadCalls(t).length;
  await t.go("#/roadmap");                                 // the same view: no reload
  assert.equal(roadCalls(t).length, n);
});

test("roadmap: a new rev refetches, a 200 and a 304 are each retried once, then every 60 s", ROAD_SKIP, async () => {
  const t = await openRoad();
  await t.wait(6000);                                      // past any retry of the first load
  choose(t, "SPEC-0931");
  for (const [rev, tag, status] of [["r2", "a", 304], ["r3", "b", 200]]) {
    t.tag = tag;
    let n = roadCalls(t).length;
    const writes = allWrites(t);
    await t.bump(rev);
    assert.equal(roadCalls(t).length, ++n);
    assert.equal(allWrites(t), writes);                    // an equal 200 writes nothing
    await t.wait(6000);
    assert.equal(roadCalls(t).length, ++n, `the one retry after a ${status}`);
    await t.wait(59000);
    assert.equal(roadCalls(t).length, n);
    await t.wait(1000);
    assert.equal(roadCalls(t).length, ++n);
    assert.equal(allWrites(t), writes);                    // 304s write nothing
  }
});

test("roadmap: a rev change during a request causes one more after it", ROAD_SKIP, async () => {
  let release;
  const t = await openRoad("#/roadmap", () => new Promise((r) => { release = r; }));
  await t.bump("r2");
  await t.bump("r3");
  assert.equal(roadCalls(t).length, 1);
  t.road = t.serve;
  release(resp(200, t.body, { etag: '"a"' }));
  await settled(t);
  assert.equal(roadCalls(t).length, 2);
});

test("roadmap: a response after 10 s is shown, one after 30 s is a failure", ROAD_SKIP, async () => {
  let release;
  const slow = () => new Promise((r) => { release = r; });
  const t = await openRoad("#/roadmap", slow);
  await t.wait(25000);
  assert.equal(roadMsg(t), "Loading the roadmap\u2026");
  release(resp(200, t.body, { etag: '"a"' }));
  await settled(t);
  assert.equal(roadMsg(t), "");
  const before = shown(t);
  assert.ok(roadBlocks(t).length);

  t.road = slow;
  await t.wait(60000 + 30000);
  assert.ok(roadMsg(t).includes("unreachable"), roadMsg(t));
  assert.equal(shown(t), before);
});

test("roadmap: a failed fetch keeps the page; a later 304 or 200 clears the message", ROAD_SKIP, async () => {
  const t = await openRoad();
  const writes = allWrites(t);
  const before = shown(t);
  for (const [rev, tag] of [["r2", "a"], ["r4", "b"]]) {
    t.road = () => resp(503, { error: "ValueError: no roadmap" });
    await t.bump(rev);
    assert.ok(roadMsg(t).includes("503: ValueError: no roadmap"), roadMsg(t));
    assert.equal(shown(t), before);
    t.road = t.serve;
    t.tag = tag;
    await t.bump(rev + "x");
    assert.equal(roadMsg(t), "");
  }
  assert.equal(allWrites(t), writes);                      // nothing differed

  await t.wait(6000);                                      // past the retry of the last 200
  t.road = () => resp(503, { error: "ValueError: no roadmap" });
  await t.bump("r5");
  const n = roadCalls(t).length;
  await t.wait(59000);                                     // a failure waits 60 s, not 6 s
  assert.equal(roadCalls(t).length, n);
  await t.wait(1000);
  assert.equal(roadCalls(t).length, n + 1);
});

/* ---- refreshes patch the page; selection, focus and the reading position stay ---- */
test("roadmap: a changed key keeps the block selected and focused; a vanished one closes", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["running", [mkRow(t, "A", { key: "c-1", campaign: "c-1" })]]));
  const a = choose(t, "A");
  a.focus();
  await redraw(t, mkDoc(t, ["running", [mkRow(t, "A", { campaign: "c-1", note: "changed" }), mkRow(t, "B")]]));
  assert.ok(roadRow(t, "A") === a, "the same element");
  assert.equal(a.attrs["aria-pressed"], "true");
  assert.ok(t.doc.activeElement === a, "focus on a");
  assert.ok(panelOf(t).textContent.includes("changed"));
  await redraw(t, mkDoc(t, ["running", [mkRow(t, "B")]]));
  assert.ok(!panelOf(t), "no panel");
});

test("roadmap: the selected block, else the first that keeps its place, stays put", ROAD_SKIP, async () => {
  const t = await openRoad();
  t.doc.innerHeight = 600;
  t.doc.layout = (e) => {
    if (e === inId(t, "topbar")) return { top: 0, bottom: 50 };
    const i = roadBlocks(t).indexOf(e);
    if (i < 0) return null;
    return { top: 50 + i * 50 - t.doc.scrollY, bottom: 100 + i * 50 - t.doc.scrollY };
  };
  const rows = (...ids) => mkDoc(t, ["can_start", ids.map((id) => mkRow(t, id))]);
  await redraw(t, rows("B", "C"));
  t.doc.scrolls.length = 0;
  await redraw(t, rows("A", "B", "C"));
  assert.deepEqual(t.doc.scrolls, [[0, 50]]);              // B stays
  choose(t, "C");
  t.doc.scrolls.length = 0;
  await redraw(t, rows("0", "A", "B", "C"));
  assert.deepEqual(t.doc.scrolls, [[0, 50]]);              // the selected one stays
});

test("roadmap: no request while closed or hidden; a late response is dropped", ROAD_SKIP, async () => {
  const t = await openRoad("");
  await t.bump("r2");
  await t.wait(130000);
  assert.equal(roadCalls(t).length, 0);

  let release;
  t.road = () => new Promise((r) => { release = r; });
  await t.go("#/roadmap");
  assert.equal(roadCalls(t).length, 1);
  await t.go("");
  release(resp(200, t.body, { etag: '"late"' }));
  await settled(t);
  assert.equal(roadList(t).children.length, 0);
  t.road = t.serve;
  await t.bump("r3");
  await t.wait(130000);
  assert.equal(roadCalls(t).length, 1);
  assert.ok(inId(t, "road").classList.contains("hidden") && !inId(t, "main").classList.contains("hidden"));

  await t.go("#/roadmap");
  t.doc.setHidden(true);
  const n = roadCalls(t).length;
  await t.wait(130000);
  assert.equal(roadCalls(t).length, n);
  t.doc.setHidden(false);
  await settled(t);
  assert.ok(roadCalls(t).length > n);
});

const epicRow = (t, id, over = {}) => mkRow(t, id, { kind: "epic", short_title: `name ${id}`,
  section: "open_projects", parts: { finished: 0, rejected: 0, total: 1, closable: false },
  progress: { finished: 0, started: 0, not_started: 1, total: 1 }, ...over });
const partOf = (id) => ({ parent: { id, title: id } });

test("roadmap: the project with the most rows comes first, then by id", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["can_start", [epicRow(t, "E2"), epicRow(t, "E3"), epicRow(t, "E1"),
    mkRow(t, "A", partOf("E2")), mkRow(t, "B", partOf("E1")), mkRow(t, "C", partOf("E3")),
    mkRow(t, "D", partOf("E3"))]]));
  assert.deepEqual(lanesOf(t).map((l) => words(l, "road-name")[0]), ["name E3 ", "name E1 ", "name E2 "]);
});

test("roadmap: in the loose lane rows with a line form a graph, the rest a grid", ROAD_SKIP, async () => {
  const t = await openRoad();
  const cycle = (id, other) => mkRow(t, id, { cycle: [other], needs: [other], section: "blocked" });
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"] }), mkRow(t, "C"),
    cycle("D", "F"), cycle("F", "D"), mkRow(t, "G", { needs: ["F"] }),
    cycle("H", "I"), cycle("I", "H")]]));
  const lane = lanesOf(t)[0];
  const graph = byClass(lane, "road-graph")[0];
  assert.deepEqual(idsIn(graph).sort(), ["A", "B", "D", "F", "G"], "a tied cycle stays together");
  assert.deepEqual(idsIn(byClass(lane, "road-solo")[0]).sort(), ["C", "H", "I"]);
  assert.equal(idsIn(lane).length, 8, "each once");
});

test("roadmap: a project head has its epic's words, marks and waits", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["blocked", [
    epicRow(t, "E1", { section: "blocked", spec_status: "draft", needs: ["SPEC-0009"], note: "a note" }),
    epicRow(t, "E2"), mkRow(t, "A", partOf("E1")), mkRow(t, "B", partOf("E2"))]]));
  const [e1, e2] = lanesOf(t);
  const head = byClass(e1, "road-words")[0];
  assert.deepEqual(words(head, "road-state"), ["Not started, needs acceptance"]);
  assert.deepEqual(words(head, "road-mark"), ["a note"]);
  assert.deepEqual(words(head, "road-wait"), ["Waits for 0009"]);
  assert.equal(byClass(e2, "road-words")[0].textContent, "", "an accepted open epic has no words");
});

test("roadmap: a dependency on another project's same id is written, and counts for nothing",
     ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["blocked", [mkRow(t, "X", { frees_ids: ["B", "C"] }), mkRow(t, "C"),
    mkRow(t, "B", { key: "other/B", project: "other", needs: ["X"], section: "blocked" })]]));
  const b = roadRow(t, "B");
  assert.deepEqual(byClass(b, "road-wait").map((e) => [e.classList.contains("is-wide"), e.textContent]),
    [[true, "Waits for X"], [false, "Waits for X"]]);
  const x = roadRow(t, "X");                       // frees only C: B is another project's
  assert.ok(x.classList.contains("road-h1"));
  assert.deepEqual(words(x, "road-holds"), []);
});

test("roadmap: an epic is not counted in Holds up, the height or the order", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A", { frees_ids: ["C"] }),
    mkRow(t, "B", { frees_ids: ["C", "D", "E1"] }), mkRow(t, "F", { frees_ids: ["C", "D", "G"] }),
    mkRow(t, "C"), mkRow(t, "D"), mkRow(t, "G"), epicRow(t, "E1")]]));
  assert.deepEqual(words(roadRow(t, "B"), "road-holds"), ["Holds up 2"]);
  assert.ok(roadRow(t, "B").classList.contains("road-h2"));
  assert.deepEqual(idsIn(lanesOf(t)[0]).slice(0, 3), ["F", "B", "A"]);
});

test("roadmap: a lane box keeps its sideways scroll across a refresh that moves it", ROAD_SKIP, async () => {
  const t = await openRoad();
  const rows = [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"] })];
  await redraw(t, mkDoc(t, ["can_start", rows]));
  const scroll = byClass(roadList(t), "road-scroll")[0];
  scroll.scrollLeft = 120;
  await redraw(t, mkDoc(t, ["can_start", [epicRow(t, "E1"), mkRow(t, "C", partOf("E1")), ...rows]]));
  assert.ok(byClass(lanesOf(t)[1], "road-scroll")[0] === scroll, "the loose lane moved down");
  assert.equal(scroll.scrollLeft, 120);
});

/* ---- SPEC-0638: the lane layout (lanes.js) ---- */
const LANES = require(path.join(STATIC, "lanes.js"));
const laneRows = (spec) => Object.entries(spec).map(([id, needs]) =>
  ({ key: id, id, project: "p", needs, frees_ids: [] }));
const laneLayout = (spec, ids = Object.keys(spec)) => {
  const out = LANES.layout(laneRows(spec), ids);
  return { columns: out.columns.map((c) => c.map((x) => (x.key === undefined ? `gap ${x.gap}` : x.key))),
           edges: out.edges.map((e) => `${e.from}>${e.to}`) };
};

test("lanes: only direct dependencies are drawn, in dependency columns", () => {
  assert.deepEqual(laneLayout({ a: [], b: ["a"], c: ["a", "b"] }),
                   { columns: [["a"], ["b"], ["c"]], edges: ["a>b", "b>c"] });
  assert.deepEqual(laneLayout({}), { columns: [], edges: [] });
  assert.deepEqual(laneLayout({ a: [] }), { columns: [["a"]], edges: [] });
  const six = laneLayout({ a: [], b: ["a"], c: ["b"], d: ["c"], e: ["d"], f: ["e"] });
  assert.equal(six.columns.length, 6);
  assert.equal(six.edges.length, 5);
});

test("lanes: a dependency implied only through another lane is drawn and sets the column", () => {
  const rows = { a: [], x: ["a"], c: ["a", "x"] };
  assert.deepEqual(laneLayout(rows, ["a", "c"]), { columns: [["a"], ["c"]], edges: ["a>c"] });
  assert.deepEqual(laneLayout({ a: [], x: ["a"], c: ["x"] }, ["a", "c"]),
                   { columns: [["a"], ["c"]], edges: [] });
});

test("lanes: the most held up come first, and a long line gets a gap in each column", () => {
  const rows = laneRows({ a: [], b: [], c: [] });
  rows[2].frees_ids = ["a"];
  assert.deepEqual(LANES.layout(rows, ["a", "b", "c"]).columns[0].map((x) => x.key), ["c", "a", "b"]);
  assert.deepEqual(laneLayout({ a: [], e: [], b: ["a"], d: [], c: ["b", "e"] }),
                   { columns: [["a", "d", "e"], ["b", "gap 2"], ["c"]], edges: ["a>b", "b>c", "e>c"] });
});

test("lanes: needs and holds match rows of their own project", () => {
  const row = (key, id, project, needs, frees = []) => ({ key, id, project, needs, frees_ids: frees });
  const rows = [row("p/a", "a", "p", [], ["b"]), row("q/a", "a", "q", []), row("q/b", "b", "q", ["a"]),
                row("p/c", "c", "p", ["a"])];
  const out = LANES.layout(rows, rows.map((r) => r.key));
  assert.deepEqual(out.edges.map((e) => `${e.from}>${e.to}`), ["q/a>q/b", "p/a>p/c"]);
  assert.equal(LANES.holds(rows)["p/a"], 0, "b is a row of q only");
});

test("lanes: a cycle shares a column; a row depending on its members gets one line", () => {
  assert.deepEqual(laneLayout({ b: ["c"], c: ["b"] }), { columns: [["b", "c"]], edges: [] });
  assert.deepEqual(laneLayout({ a: ["b"], b: ["c"], c: ["a"] }), { columns: [["a", "b", "c"]], edges: [] });
  assert.deepEqual(laneLayout({ b: ["c"], c: ["b"], d: ["c", "b"] }),
                   { columns: [["b", "c"], ["d"]], edges: ["b>d"] });
  assert.deepEqual([...LANES.chain(laneRows({ a: [], b: ["a"], c: ["b"], d: [] }), "b")].sort(), ["a", "b", "c"]);
});

const leanDoc = () => JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).lean;
// the artifact labels sit centred under their source node, clear of everything (SPEC-0615)
// ---- SPEC-0617: the drilldown refreshes itself -----------------------------------------

const copy = (v) => JSON.parse(JSON.stringify(v));

// an open drilldown whose answers the test controls: `current` is the document, `campaign(url)`
// the whole response, `rev` the snapshot's
async function openLive(d) {
  const t = setup({ hash: "#/c/" + d.campaign });
  Object.assign(t, { cid: d.campaign, current: copy(d), rev: "r1", campaign: null, tail: null });
  const answer = () => {
    const url = t.calls[t.calls.length - 1].url;
    if (url.includes("/tail")) return t.tail ? t.tail(url) : resp(404, {});
    if (!url.includes("/api/campaigns/")) return resp(200, snap({ rev: t.rev }), { date: httpDate(t.clock.now() - 5000) });   // a server clock that runs
    return t.campaign ? t.campaign(url) : resp(200, copy(t.current));
  };
  for (let i = 0; i < 400; i += 1) t.script.push(answer);
  t.got = (cid = t.cid) => t.calls.filter((c) => c.url === "/api/campaigns/" + cid).length;
  t.pass = async (ms) => { await t.clock.advance(ms, settle); await settle(); };
  t.stamp = () => t.text("drill-updated");
  t.app.start();
  await settle();
  await settle();
  return t;
}

const inState = (state) => { const d = drillDoc(); d.state.state = state; return d; };
const setVisible = (t, v) => { t.doc.setHidden(!v); return settle(); };
// a response the test releases by hand
function held() {
  let release;
  const promise = new Promise((r) => { release = r; });
  return { handler: () => promise, release };
}

test("SPEC-0617: an unfinished campaign is requested again 10 s after each load", DRILL_SKIP, async () => {
  for (const state of ["IMPLEMENTING", "HANDED_OFF", "PARKED", "WAITING"]) {
    const t = await openLive(inState(state));
    assert.equal(t.got(), 1, state);
    await t.pass(9999);
    assert.equal(t.got(), 1, state);
    t.current.state.title = "a newer title";
    await t.pass(1);
    assert.equal(t.got(), 2, state);
    assert.ok(t.text("drill-ident").includes("a newer title"), state);
    assert.equal(t.app.rev(), "r1");
    await t.pass(20000);
    assert.equal(t.got(), 4, state);
  }
});

test("SPEC-0617: a merged or abandoned campaign gets no timed request, a new rev still reloads", DRILL_SKIP, async () => {
  for (const state of ["MERGED", "ABANDONED"]) {
    const t = await openLive(inState(state));
    await t.pass(60000);
    assert.equal(t.got(), 1, state);
    t.rev = "r2";
    await t.app.poll();
    await settle();
    assert.equal(t.got(), 2, state);
    await t.pass(60000);
    assert.equal(t.got(), 2, state);
    await setVisible(t, false);
    await setVisible(t, true);
    assert.equal(t.got(), 3, state);
  }
  const t = await openLive(inState("HANDED_OFF"));
  t.current.state.state = "MERGED";
  await t.pass(10000);
  assert.equal(t.got(), 2);
  await t.pass(60000);
  assert.equal(t.got(), 2);
});

test("SPEC-0617: nothing timed while hidden or after leaving; visible resumes", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  await setVisible(t, false);
  await t.pass(60000);
  assert.equal(t.got(), 1);
  await setVisible(t, true);
  assert.equal(t.got(), 2);
  await t.pass(10000);
  assert.equal(t.got(), 3);

  const slow = held();                                       // hidden while a load is in flight
  t.campaign = slow.handler;
  await t.pass(10000);
  await setVisible(t, false);
  slow.release(resp(200, t.current));
  await settle();
  await t.pass(60000);
  assert.equal(t.got(), 4);
  t.campaign = null;
  await setVisible(t, true);

  t.location.hash = "#";
  t.app.route();
  await t.pass(60000);
  assert.equal(t.got(), 5);
});

test("SPEC-0617: a new rev restarts the period; one load is in flight at most", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  await t.pass(6000);
  t.rev = "r2";
  await t.app.poll();
  await settle();
  assert.equal(t.got(), 2);
  await t.pass(9999);
  assert.equal(t.got(), 2);
  await t.pass(1);
  assert.equal(t.got(), 3);

  const slow = held();
  t.campaign = slow.handler;
  await t.pass(10000);
  assert.equal(t.got(), 4);
  t.rev = "r3";
  await t.app.poll();
  await setVisible(t, false);
  await setVisible(t, true);
  assert.equal(t.got(), 4);
  await t.pass(4000);                                        // still held (READ_MS is 10 s)
  t.campaign = null;
  slow.release(resp(200, t.current));
  await settle();
  await t.pass(9999);
  assert.equal(t.got(), 4);
  await t.pass(1);
  assert.equal(t.got(), 5);
});

test("SPEC-0617: switching campaign during a load loads the new one when the old settles", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  const slow = held();
  t.campaign = slow.handler;
  await t.pass(10000);
  assert.notEqual(t.stamp(), "");
  const other = drillDoc();
  Object.assign(other, { campaign: "OTHER", current_run: null });
  Object.assign(other.state, { label: "the other one", title: "other title" });
  const stale = copy(t.current);
  stale.state.title = "stale title";
  const next = held();
  t.campaign = next.handler;
  t.location.hash = "#/c/OTHER";
  t.app.route();
  await settle();
  assert.equal(t.stamp(), "");
  assert.equal(t.got("OTHER"), 0);
  slow.release(resp(200, stale));
  await settle();
  await settle();
  assert.equal(t.got("OTHER"), 1);
  assert.ok(!t.text("drill-ident").includes("stale title"));
  t.campaign = () => resp(200, other);
  next.release(resp(200, other));
  await settle();
  await settle();
  assert.ok(t.text("drill-ident").includes("other title") && !t.text("drill-ident").includes("stale title"));
  await t.pass(10000);
  assert.equal(t.got("OTHER"), 2);
  assert.equal(t.got(), 2);
});

test("SPEC-0617: the stamp is the time of the last successful load; a failure keeps what is shown", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  await t.pass(10000);
  const at = "updated " + hms(GEN + 10000);                  // the server clock: t0 is GEN + 5 s
  assert.equal(t.stamp(), at);
  openAll(t);
  const ids = ["drill-ident", "drill-state", "drill-draw", "drill-pane"];
  const shown = () => ids.map((id) => t.doc.getElementById(id).dump());
  const before = shown();
  const failures = [
    [503, () => resp(503, {})],
    [0, () => { throw new Error("offline"); }],
    [200, () => resp(200, null)],
  ];
  for (const [status, handler] of failures) {
    t.campaign = handler;
    const n = t.got();
    await t.pass(10000);
    assert.equal(t.got(), n + 1, String(status));
    assert.equal(t.stamp(), `${at} · last reload failed (${status})`);
    assert.deepEqual(shown(), before);
  }
  t.campaign = () => new Promise(() => {});                  // never answers: READ_MS gives up
  const n = t.got();
  await t.pass(20000);
  assert.equal(t.stamp(), `${at} · last reload failed (0)`);
  t.campaign = null;
  await t.pass(10000);
  assert.equal(t.got(), n + 2);
  assert.ok(!t.stamp().includes("failed") && t.stamp() !== at, t.stamp());

  t.current.state = { error: "boom" };
  await t.pass(10000);
  await t.pass(10000);
  assert.equal(t.got(), n + 4);
});

test("SPEC-0617: 401, 403 and 404 arm no timer; a failed first load shows the error", DRILL_SKIP, async () => {
  for (const status of [401, 403, 404]) {
    const t = await openLive(inState("IMPLEMENTING"));
    t.campaign = () => resp(status, {});
    await t.pass(10000);
    await t.pass(60000);
    assert.equal(t.got(), 2, String(status));
    assert.ok(t.text("drill-state").includes(status === 404 ? "No such campaign." : `(${status})`));
  }
  const t = setup({ hash: "#/c/C1" });
  const answer = () => (t.calls[t.calls.length - 1].url.includes("/api/campaigns/") ? resp(503, {})
    : resp(200, snap(), { date: httpDate(GEN) }));
  for (let i = 0; i < 10; i += 1) t.script.push(answer);
  t.app.start();
  await settle();
  await settle();
  assert.equal(t.text("drill-state"), "Can't load the campaign (503).");
  assert.equal(t.text("drill-updated"), "");
  await t.clock.advance(10000, settle);
  assert.equal(t.calls.filter((c) => c.url === "/api/campaigns/C1").length, 2);
});

test("SPEC-0617: a focused story line, details and raw toggle keep the focus across a rebuild", DRILL_SKIP, async () => {
  const t = await openLive(inState("IMPLEMENTING"));
  t.current.story.loops.at(-1).groups.at(-1).lines.push(
    { id: "focus-line", text: "a line to focus", seqs: [] },
    { id: "focus-quiet", text: "a quiet line", quiet: true, seqs: [] });
  await t.pass(10000);
  openAll(t);
  for (const label of ["▸ a line to focus", "▸ details (", "raw"]) {
    const find = () => t.doc.getElementById("drill-pane")
      .find((e) => e.tag === "button" && e.textContent.startsWith(label))[0];
    const before = find();
    assert.ok(before, label);
    before.focus();
    t.current.story.lines += 1;                              // the timeline is rebuilt
    await t.pass(10000);
    assert.notEqual(find(), before, label);
    assert.equal(t.doc.activeElement, find(), label);
    assert.deepEqual(find().focused, { preventScroll: true }, label);
  }
});

test("SPEC-0617: a refresh leaves the tail of the same run alone; a new run switches it", DRILL_SKIP, async () => {
  const d = inState("IMPLEMENTING");
  d.current_run = null;
  const t = await openLive(d);
  t.env.abort = () => new AbortController();
  t.tail = () => ({ status: 200, body: { getReader: () => ({ read: () => new Promise(() => {}) }) } });
  const tails = () => t.calls.filter((c) => c.url.includes("/tail?run=")).map((c) => c.url.split("run=")[1]);
  t.current.current_run = "001-implementer";
  await t.pass(10000);
  assert.deepEqual(tails(), ["001-implementer"]);
  openAll(t);
  byKey(t, "drill-pane", "back").click();
  openAll(t);
  const n = paneOf(t).replaced;
  await t.pass(30000);
  assert.deepEqual(tails(), ["001-implementer"]);
  assert.equal(paneOf(t).replaced, n);
  t.current.current_run = "002-reviewer";
  await t.pass(10000);
  assert.deepEqual(tails(), ["001-implementer", "002-reviewer"]);
});

// ---- SPEC-0622: the flow graph has no time tint (SPEC-0658) ------------------------------

const FLOW = require(path.join(STATIC, "flow.js"));
test("SPEC-0622 renderFlow tags the longest node and tints none", DRILL_SKIP, () => {
  const d = drillDoc();
  const t = setup();
  const svg = FLOW.renderFlow(t.doc, d.flow_definition, d.flow, d.flow.caption,
    { view: "full", selected: null, onSelect: () => {} });
  assert.equal(byClass(svg, "is-slow").length, 0);
  assert.equal(byClass(svg, "flow-node").filter((g) => /is-t\d/.test(String(g.classList))).length, 0);
  assert.ok(!svg.textContent.includes("% of work") && !svg.textContent.includes("most work"));
  assert.ok(svg.textContent.includes("most time"));
});

// ---- SPEC-0623: repetition on nodes and loop-back edges ------------------------------------

function loopedDoc() {
  const d = drillDoc();
  const visits = { spec_write: 2, spec_review: 3, implement: 3, gate_run: 2, gate_triage: 2, reviewers: 1,
    review_triage: 2, divergence: 3, close: 1, delivered: 2 };
  for (const [id, v] of Object.entries(visits)) d.flow.nodes[id].visits = v;
  d.flow.edges = { "spec_write>spec_review": 3, "spec_review>spec_write": 1, "implement>gate_run": 3,
    "gate_run>gate_triage": 3, "gate_triage>gate_run": 2, "gate_triage>implement": 1,
    "review_triage>implement": 2, "review_triage>divergence": 1 };
  Object.assign(d.flow, { loops: 2, loop_max: 3 });
  return d;
}
// ---- SPEC-0624: the node cost gauge, the most-cost tag and the header's cost bar ------------

function costDoc() {
  const d = loopedDoc();
  Object.values(d.flow.nodes).forEach((n) => { n.budget_frac = null; n.cost_usd = null; });
  const set = (id, frac, cost) => Object.assign(d.flow.nodes[id],
    { budget_frac: frac, cost_usd: cost, runs: 1, cost_unrecorded_runs: 0 });
  set("spec_write", 0.004, 0.1); set("implement", 0.79, 4); set("gate_triage", 0.8, 1);
  set("review_triage", 1.04, 2); set("divergence", null, 1);
  return d;
}
test("SPEC-0624 cards and the aggregate view have no gauge and no cost tag", DRILL_SKIP, () => {
  const d = costDoc();
  const t = setup();
  const full = FLOW.renderFlow(t.doc, d.flow_definition, d.flow, "c",    // the aggregate passes no `cost`
    { view: "full", selected: null, onSelect: () => {} });
  const snapshot = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).flow_snapshot;
  const cards = snapshot.active.filter((r) => r.flow && !r.flow.error)
    .map((r) => FLOW.renderFlow(t.doc, snapshot.flow_definition, r.flow, "c"));
  for (const svg of [full, ...cards]) {
    assert.equal(byClass(svg, "flow-gauge").length + byClass(svg, "flow-gauge-track").length +
      byClass(svg, "is-near-cap").length + byClass(svg, "is-costliest").length, 0);
    assert.ok(!svg.textContent.includes("of cap") && !svg.textContent.includes("most cost"));
  }
});

const drillState = (t) => t.doc.getElementById("drill-state");
const costOf = (t) => byClass(t.doc.getElementById("drill-pane"), "cost")[0];
const gaugeIn = (t) => byClass(t.doc.getElementById("drill-ident"), "ident-gauge")[0];
const partsOf = (bar) => bar.children.map((e) => [[...e.classList.set][0], e.style.width || e.style.left]);
const linesIn = (t) => costOf(t).children.filter((e) => e.tag === "p").map((e) => e.textContent);
async function header({ cost = 4, cap = 10, loop = 1, median = 5, medians, flow } = {}) {
  const d = drillDoc();
  Object.assign(d.state, { cost_usd: cost, cap_usd: cap });
  d.flow.loop_cost_usd = loop;
  d.flow_medians = medians !== undefined ? medians : { project: "P", window_days: 30, nodes: {},
    cost: median === null ? null : { median_usd: median, samples: 7 } };
  if (flow !== undefined) d.flow = flow;
  return openDrill(d);
}
const TYPICAL = "typical campaign $5.00 (median of 7 delivered in 30 days)";

const costButton = (t) => byClass(t.doc.getElementById("drill-ident"), "ident-cost")[0];

test("SPEC-0648 identity gauge: the fill, the typical tick, and the cost, cap and typical cost in words", DRILL_SKIP, async () => {
  const t = await header();
  assert.equal(costButton(t).textContent, "$4.00 of $10.00");
  assert.ok(gaugeIn(t).classList.contains("cost-bar") && !gaugeIn(t).classList.contains("is-near"));
  assert.deepEqual(partsOf(gaugeIn(t)), [["cost-first", "40%"], ["cost-tick", "50%"]]);
  assert.equal(costButton(t).attrs.title, "$4.00 of $10.00 \u00b7 typical campaign $5.00");
  costButton(t).click();
  assert.deepEqual(linesIn(t), ["$4.00 of $10.00 cap \u00b7 40%", "fix loops $1.00 \u00b7 " + TYPICAL]);
});

test("SPEC-0648 identity gauge: near the cap, no cap, no median and errored sections", DRILL_SKIP, async () => {
  const near = await header({ cost: 8 });
  assert.ok(gaugeIn(near).classList.contains("is-near"));
  assert.equal(costButton(near).textContent, "\u25b2 $8.00 of $10.00");

  const uncapped = await header({ cap: null });
  assert.equal(gaugeIn(uncapped), undefined);
  assert.equal(costButton(uncapped).textContent, "$4.00 \u00b7 no cap");
  costButton(uncapped).click();
  assert.equal(linesIn(uncapped)[0], "$4.00 \u00b7 no cap");

  const none = await header({ median: null });
  assert.deepEqual(partsOf(gaugeIn(none)), [["cost-first", "40%"]]);

  const medians = await header({ medians: { error: "boom" } });
  assert.deepEqual(partsOf(gaugeIn(medians)), [["cost-first", "40%"]]);
  costButton(medians).click();
  assert.equal(linesIn(medians)[0], "$4.00 of $10.00 cap \u00b7 40%");
  assert.ok(svgOf(flowCardOf(medians)));

  const d = drillDoc();
  d.state = { error: "boom" };
  const broken = await openDrill(d);
  const line = broken.doc.getElementById("drill-ident").textContent;
  assert.ok(line.includes("state not available") && line.includes("cost not available"), line);
  assert.equal(gaugeIn(broken), undefined);
  costButton(broken).click();
  assert.equal(byClass(paneOf(broken), "pane-scroll")[0].children.at(-1).textContent, "boom");
  assert.ok(svgOf(flowCardOf(broken)));
});

test("SPEC-0648 +N keeps an already selected reviewer open", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.flow.findings = Array.from({ length: 20 }, (_, k) => ({ key: "k" + k, title: "finding " + k, severity: "minor",
    loops: [3], personas: ["conformance_reviewer"], node: "reviewers", detail: "why" }));
  const t = await openDrill(d);
  nodeOf(t, "reviewers").click();
  const more = () => flowCardOf(t).find((e) => e.attrs["data-k"] === "more:conformance_reviewer")[0];
  more().click();
  assert.equal(t.app.drill().sel, "rev:conformance_reviewer");
  const listed = byClass(t.doc.getElementById("drill-pane"), "pane-row").length - runsOf(t).length;
  assert.equal(listed, 20);
  more().key("Enter");
  assert.equal(t.app.drill().sel, "rev:conformance_reviewer");
});

test("SPEC-0648 a resize redraws the campaign drawing", DRILL_SKIP, async () => {
  const t = await openDrill(drillDoc());
  const svg = svgOf(flowCardOf(t));
  flowCardOf(t).clientWidth = 1600;
  t.doc.resize();
  assert.notEqual(svgOf(flowCardOf(t)), svg);
  assert.equal(svgOf(flowCardOf(t)).attrs.width, "1600");
});

/* ---- SPEC-0625: gate counts, timeouts, unreached and no-data marks, the park's findings ---- */

const parkDoc = (detail, findings) => {
  const d = drillDoc();
  d.state = { ...d.state, state: "PARKED", park: { reason: "loop_exhausted", detail } };
  d.flow.findings = findings;
  return d;
};
const parkLine = (t) => byClass(drillState(t), "row").find((r) => r.children[0].textContent === "park").children[1].textContent;
const group = (over) => ({ key: "k1", title: "Race <b>x</b>", severity: "major", personas: ["test_reviewer"],
  node: "reviewers", files: ["a.py"], detail: "why", loops: [1, 2, 3], status: "open", ...over });

test("SPEC-0625 park block: headline, collapsed text, finding rows and open state", DRILL_SKIP, async () => {
  const short = await openDrill(parkDoc("boom: it broke", []));
  assert.equal(parkLine(short), "loop_exhausted: boom: it broke");
  assert.equal(byClass(drillState(short), "park-full").length, 0);
  assert.equal(byClass(drillState(short), "findings").length, 0);

  const long = "review loops exhausted: " + "x".repeat(400);
  const t = await openDrill(parkDoc(long, [group(),
    group({ key: "k2", title: "second", severity: "nit", loops: [1], status: "fixed", personas: ["a", "b"] }),
    group({ key: "k3", title: "third", status: null })]));
  assert.equal(parkLine(t), "loop_exhausted: review loops exhausted");
  const full = byClass(drillState(t), "park-full")[0];
  assert.ok(!full.open);
  assert.equal(full.children[0].textContent, "full park text");
  assert.equal(full.children[1].textContent, long);
  const rows = byClass(drillState(t), "finding");
  assert.deepEqual(rows.map((r) => byClass(r, "finding-title")[0].textContent),
    ["Race <b>x</b>", "second", "third"]);                  // markup stays text, server order
  assert.deepEqual(rows.map((r) => byClass(r, "finding-loops")[0].textContent),
    ["seen in loops 1,2,3", "seen in loop 1", "seen in loops 1,2,3"]);
  assert.deepEqual(rows.map((r) => byClass(r, "finding-status").map((e) => e.textContent)),
    [["open"], ["fixed"], []]);
  assert.deepEqual(rows.map((r) => r.classList.contains("is-resolved")), [false, true, false]);
  assert.ok(byClass(rows[0], "sev")[0].classList.contains("sev-high"));
  assert.ok(byClass(rows[1], "sev")[0].classList.contains("sev-low"));
  assert.equal(byClass(rows[1], "sev")[0].textContent, "nit");
  assert.ok(rows[1].textContent.includes("a, b") && rows[0].textContent.includes("why") &&
    rows[0].textContent.includes("a.py"));

  const none = await openDrill(parkDoc("y".repeat(300), []));
  assert.equal(parkLine(none), `loop_exhausted: ${"y".repeat(200)}\u2026`);

  // the headline's boundaries: 200 characters are whole, and a ": " counts up to there
  for (const [detail, head, shortened] of [
    ["y".repeat(200), "y".repeat(200), 0],
    [`${"y".repeat(200)}: tail`, "y".repeat(200), 1],
    [`${"y".repeat(201)}: tail`, `${"y".repeat(200)}\u2026`, 1]]) {
    const at = await openDrill(parkDoc(detail, []));
    assert.equal(parkLine(at), `loop_exhausted: ${head}`);
    assert.equal(byClass(drillState(at), "park-full").length, shortened);
  }

  for (const d of [full, byClass(rows[1], "finding-more")[0]]) {
    d.open = true;
    d.fire("toggle");
  }
  t.current = { ...t.current, state: { ...t.current.state, loop: 9 } };
  await t.clock.advance(10000, settle);
  await t.app.idle();
  await settle();
  assert.notEqual(byClass(drillState(t), "park-full")[0], full, "redrawn");
  assert.ok(byClass(drillState(t), "park-full")[0].open);
  assert.deepEqual(byClass(drillState(t), "finding-more").map((d) => d.open), [false, true, false]);

  const broken = parkDoc(long, []);
  broken.flow = { error: "boom" };
  const e = await openDrill(broken);
  assert.equal(parkLine(e), "loop_exhausted: review loops exhausted");
  assert.equal(byClass(drillState(e), "park-full").length, 1);
  assert.equal(byClass(drillState(e), "findings").length, 0);
});

// ---- SPEC-0627: the spec title beside the id on home rows ---------------------------------

test("SPEC-0627 rowLabel: the id as before, the title whole, on one line, or empty", () => {
  const spec = { campaign: "C", label: "SPEC-1", spec_id: "SPEC-1" };
  assert.deepEqual(APP.rowLabel({ ...spec, spec_title: "A title" }), { id: "SPEC-1", title: "A title" });
  assert.equal(APP.rowLabel(spec).title, "");
  for (const bad of [null, undefined, "", "  \n\t ", 7, ["x"], { a: 1 }, "SPEC-1", " SPEC-1 "]) {
    assert.equal(APP.rowLabel({ ...spec, spec_title: bad }).title, "", JSON.stringify(bad));
  }
  assert.equal(APP.rowLabel({ ...spec, spec_title: "  two\n\n  words\there " }).title, "two words here");
  const long = "word ".repeat(100).trim() + "!";
  assert.equal(long.length, 500);
  assert.equal(APP.rowLabel({ ...spec, spec_title: long }).title, long);
  assert.equal(APP.rowLabel({ campaign: "I", label: "IDEA-7", spec_id: null, spec_title: "x" }).id, "IDEA-7");
  assert.equal(APP.rowLabel({ label: "IDEA-7", spec_id: "SPEC-2" }).id, "IDEA-7 SPEC-2");
  assert.equal(APP.rowLabel({ campaign: "C" }).id, "C");
  assert.equal(APP.rowLabel({}).id, "-");
});

const headOf = (node) => byClass(node, "row-head")[0];
const titleSpan = (node) => byClass(node, "row-title")[0];
const assertTitle = (node, id, title) => {
  const span = titleSpan(node);
  assert.equal(span.tag, "span");
  assert.equal(span.textContent, title);
  assert.equal(span.getAttribute("title"), title);
  assert.ok(headOf(node).children.includes(span));
  assert.equal(headOf(node).textContent, id + title);
};
const doneOf = (t) => t.doc.getElementById("done").children;

test("SPEC-0627 rows: every in-flight list and the delivered strip show the title", async () => {
  const titledRow = (c, title, over = {}) => flowRow(c, { label: `L-${c}`, spec_id: `L-${c}`, spec_title: title, ...over });
  const long = "x".repeat(600);
  const bad = "<img src=x onerror=alert(1)>";
  const t = await show(home({
    flow_definition: DEF,
    needs_you: [titledRow("N", "needs title")],
    active: [titledRow("A", long), titledRow("B", undefined), titledRow("M", bad)],
    conductor_handling: [titledRow("H", "handled title")],
    waiting: [titledRow("W", "waiting title")],
    delivered: [titledRow("D", "done title", { state: "MERGED", cost_usd: 1.5 }),
      titledRow(undefined, "unlinked title", { label: "L-U", spec_id: "L-U", state: "HANDED_OFF", cost_usd: 2 }),
      titledRow("P", " ", { state: "ABANDONED", cost_usd: 3 })],
  }));
  const card = (c) => cardsOf(t).find((x) => textOf(x, "flight-id").includes(`L-${c}`));
  for (const [c, title] of [["N", "needs title"], ["A", long], ["H", "handled title"], ["W", "waiting title"], ["M", bad]]) {
    assertTitle(card(c), `L-${c}`, title);
    assert.equal(card(c).children[0], headOf(card(c)));
  }
  assert.equal(titleSpan(card("B")), undefined);
  assert.equal(headOf(card("B")).textContent, "L-B");
  assert.ok(!t.doc.created.some((e) => e.tag === "img"));

  const [linked, plain, untitled] = doneOf(t);
  assertTitle(linked, "L-D", "done title");
  assertTitle(plain, "L-U", "unlinked title");
  for (const item of [linked, plain, untitled]) assert.equal(item.children[0], headOf(item));
  assert.equal(linked.children[0].tag, "button");
  assert.equal(plain.children[0].tag, "span");
  assert.deepEqual([linked, plain, untitled].map((i) => i.children.slice(1).map((c) => c.textContent)),
    [["delivered", "$1.50"], ["handed off", "$2.00"], ["abandoned", "$3.00"]]);
  assert.equal(titleSpan(untitled), undefined);
  assert.equal(untitled.textContent, "L-Pabandoned$3.00");

  linked.children[0].click();                                 // the title is inside the button
  assert.equal(t.location.hash, "#/c/D");
});

test("SPEC-0627 rows: a snapshot that changes only spec_title redraws the row", async () => {
  const body = (rev, title) => home({ rev, flow_definition: DEF, active: [flowRow("A", { spec_title: title })],
    delivered: [flowRow("D", { state: "MERGED", cost_usd: 1, spec_title: title })] });
  const t = await show(body("r1", "the idea heading"));
  const [card] = cardsOf(t);
  const [item] = doneOf(t);
  t.script.push(ok(body("r2", "the idea heading"), GEN));
  await t.app.poll();
  assert.equal(cardsOf(t)[0], card);
  assert.equal(doneOf(t)[0], item);
  t.script.push(ok(body("r3", "the spec title"), GEN));
  await t.app.poll();
  assertTitle(cardsOf(t)[0], "SPEC-1", "the spec title");
  assertTitle(doneOf(t)[0], "SPEC-1", "the spec title");
});

/* ---- add to queue / ask to close (SPEC-0637) ---- */

const PLAN = { summary: "Add A to the queue", effects: ["Profile balanced.", "A slot is free."], plan_token: "9.tok" };
const ADD = { action: { kind: "add" } };
const CLOSE = (over = {}) => ({ action: { kind: "close", requested_at: null, answer: null, ...over } });
/* the action area is the panel's, for the chosen row */
const actOf = (t, id) => { choose(t, id); return byClass(panelOf(t), "road-act")[0]; };
const actButtons = (t, id) => actOf(t, id).find((e) => e.tag === "button");
const actText = (t, id) => actOf(t, id).textContent;
const press = async (t, id, label) => {
  const b = actButtons(t, id).find((e) => e.textContent === label);
  assert.ok(b, `no ${label}: ${actText(t, id)}`);
  b.focus();
  b.click();
  await settled(t);
  return b;
};
const posts = (t) => t.calls.filter((c) => c.opts.method === "POST");

/* rows A (add), B (close), C (none); `t.reply(url, body)` answers the POSTs */
async function actRoad(rows) {
  const t = setup({ hash: "#/roadmap" });
  t.env.csrf = () => "c1";
  t.docs = roadDocs();
  t.rev = "r1";
  t.tag = "a";
  t.body = mkDoc(t, ["can_start", rows ? rows(t)
    : [mkRow(t, "A", ADD), mkRow(t, "B", CLOSE()), mkRow(t, "C")]]);
  t.reply = (url) => resp(200, url.endsWith("/plan") ? PLAN : { summary: "ok", campaign: "A-20261223-0001" });
  const answer = () => {
    const { url, opts } = t.calls[t.calls.length - 1];
    if (opts.method === "POST") return t.reply(url, JSON.parse(opts.body));
    if (url === "/api/roadmap") {
      return opts.headers["If-None-Match"] === `"${t.tag}"` ? resp(304, null) : resp(200, t.body, { etag: `"${t.tag}"` });
    }
    return resp(200, snap({ rev: t.rev }), { etag: `"${t.rev}"`, date: httpDate(GEN) });
  };
  for (let i = 0; i < 300; i += 1) t.script.push(answer);
  t.go = async (h) => { t.location.hash = h; t.app.route(); await settled(t); };
  t.bump = async (rev) => { t.rev = rev; await t.app.poll(); await settled(t); };
  t.wait = (ms) => t.clock.advance(ms, () => settled(t));
  t.app.start();
  await settled(t);
  return t;
}

test("roadmap actions: a button per action, the sent mark and the answer", ROAD_SKIP, async () => {
  const t = await actRoad((t) => [mkRow(t, "A", ADD), mkRow(t, "B", CLOSE()), mkRow(t, "C"),
    mkRow(t, "D", CLOSE({ requested_at: "2026-12-23T10:00:00+00:00" })),
    mkRow(t, "E", CLOSE({ answer: { at: "x", text: "one <box> open" } }))]);
  assert.deepEqual(actButtons(t, "A").map((b) => b.textContent), ["Add to queue"]);
  assert.deepEqual(actButtons(t, "B").map((b) => b.textContent), ["Ask the conductor to check and close"]);
  assert.equal(actText(t, "C"), "");
  assert.match(actText(t, "D"), /^Close requested 2026-12-23 \d\d:\d\d, not answered yet$/);
  assert.equal(actButtons(t, "D").length, 0);
  assert.ok(roadRow(t, "D").textContent.includes("close requested"));
  assert.ok(!roadRow(t, "B").textContent.includes("close requested"));
  assert.ok(actText(t, "E").startsWith("Conductor answered: one <box> open"));
  assert.equal(actButtons(t, "E").length, 1);
});

test("roadmap actions: preview, Cancel without an apply, Confirm with the token, then a refetch", ROAD_SKIP, async () => {
  const t = await actRoad();
  await press(t, "A", "Add to queue");
  assert.equal(posts(t)[0].url, "/api/roadmap/A/plan");
  assert.deepEqual(JSON.parse(posts(t)[0].opts.body), { form: "add" });
  assert.equal(posts(t)[0].opts.headers["X-NW-CSRF"], "c1");
  for (const line of [PLAN.summary, ...PLAN.effects]) assert.ok(actText(t, "A").includes(line), line);
  assert.ok(t.doc.activeElement.classList.contains("road-preview"));
  await press(t, "A", "Cancel");
  assert.equal(posts(t).length, 1);
  assert.equal(t.doc.activeElement.textContent, "Add to queue");
  await press(t, "A", "Add to queue");
  const gets = roadCalls(t).filter((c) => !c.opts.method).length;
  await press(t, "A", "Confirm");
  const apply = posts(t)[posts(t).length - 1];
  assert.equal(apply.url, "/api/roadmap/A/apply");
  assert.deepEqual(JSON.parse(apply.opts.body), { form: "add", plan_token: "9.tok" });
  assert.equal(apply.opts.headers["X-NW-CSRF"], "c1");
  assert.ok(actText(t, "A").startsWith("Added to queue as A-20261223-0001"));
  assert.ok(t.doc.activeElement.classList.contains("msg"));
  assert.ok(roadCalls(t).filter((c) => !c.opts.method).length > gets);
  await redraw(t, mkDoc(t, ["queued", [mkRow(t, "A", { state: "QUEUED" })]]));
  assert.equal(actText(t, "A"), "Added to queue as A-20261223-0001");     // the result stays
  const msg = byClass(actOf(t, "A"), "msg")[0];                 // and keeps the focus:
  assert.equal(t.doc.activeElement, msg);
  assert.equal(msg.attrs.tabindex, "-1");                                // a browser needs this
});

test("roadmap actions: a close request, its mail error, a refusal and a timeout", ROAD_SKIP, async () => {
  const t = await actRoad();
  t.reply = (url) => resp(200, url.endsWith("/plan") ? PLAN : { summary: "ok", mail_error: "not woken" });
  await press(t, "B", "Ask the conductor to check and close");
  await press(t, "B", "Confirm");
  assert.ok(actText(t, "B").startsWith("Request sent to the conductor. The mail reported an error: not woken"));
  t.reply = () => resp(409, { error: "A has a live campaign", status: "not_applied" });
  await press(t, "A", "Add to queue");
  assert.ok(actText(t, "A").includes("A has a live campaign"));
  assert.ok(!actText(t, "A").includes("Confirm"));
  t.reply = (url) => (url.endsWith("/plan") ? resp(200, PLAN) : new Promise(() => {}));
  await press(t, "A", "Add to queue");
  await press(t, "A", "Confirm");
  await t.wait(30001);
  assert.ok(actText(t, "A").includes("within 30 s"), actText(t, "A"));
  assert.ok(actText(t, "A").includes("may have been applied: check the row"));
});

test("roadmap actions: an epic card acts from the panel", ROAD_SKIP, async () => {
  const t = await actRoad((t) => [mkRow(t, "E", { ...CLOSE(), kind: "epic", short_title: "Epic",
    section: "to_close", parts: { finished: 1, rejected: 0, total: 1, closable: true },
    progress: { finished: 1, started: 0, not_started: 0, total: 1 } })]);
  t.reply = (url) => resp(200, url.endsWith("/plan") ? PLAN : { summary: "ok" });
  roadCards(t)[0].click();
  const button = (label) => byClass(panelOf(t), "road-act")[0].find((e) => e.textContent === label && e.tag === "button")[0];
  button("Ask the conductor to check and close").click();
  await settled(t);
  button("Confirm").click();
  await settled(t);
  assert.equal(posts(t)[1].url, "/api/roadmap/E/apply");
  assert.ok(panelOf(t).textContent.includes("Request sent to the conductor"));
});

test("roadmap actions: an open preview is there again when its row is selected again", ROAD_SKIP, async () => {
  const t = await actRoad();
  await press(t, "A", "Add to queue");
  assert.ok(!actText(t, "B").includes(PLAN.summary));
  assert.ok(actText(t, "A").includes(PLAN.summary));
});

test("roadmap actions: a second activation while busy sends nothing", ROAD_SKIP, async () => {
  const t = await actRoad();
  let release;
  t.reply = () => new Promise((r) => { release = r; });
  await press(t, "A", "Add to queue");
  const busy = actButtons(t, "A")[0];
  assert.equal(busy.attrs["aria-disabled"], "true");
  assert.equal(busy.attrs.disabled, undefined);
  assert.equal(t.doc.activeElement, busy);
  busy.click();
  assert.equal(posts(t).length, 1);
  release(resp(200, PLAN));
  await settled(t);
  await press(t, "A", "Confirm");
  for (const b of actButtons(t, "A")) b.click();
  assert.equal(posts(t).length, 2);
});

test("roadmap actions: a 200 keeps the preview and focus; a lost action drops it", ROAD_SKIP, async () => {
  const t = await actRoad();
  await press(t, "A", "Add to queue");
  const confirm = actButtons(t, "A")[0];
  confirm.focus();
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "B", CLOSE()), mkRow(t, "A", { ...ADD, frees: 2 })]]));
  assert.equal(actButtons(t, "A")[0], confirm);
  assert.equal(t.doc.activeElement, confirm);
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A")]]));
  assert.equal(actText(t, "A"), "");
});

// ---- SPEC-0650: the time chart, the findings pane, preview, open and highlight --------------

const paneDoc = () => {
  const d = drillDoc();
  d.state.state = "IMPLEMENTING";
  d.flow.findings = [
    { key: "k1", title: "open one", severity: "major", status: "open", loops: [2, 3], personas: ["conformance_reviewer"], node: "reviewers", detail: "why" },
    { key: "k2", title: "let go", severity: "nit", status: "waived", waived_by: "human", waive_reason: "known and fine", loops: [3], personas: ["test_reviewer"], node: "reviewers", detail: "d2", lead: "d2" },
    { key: "k3", title: "from the spec", severity: "minor", status: null, loops: [1], personas: ["spec_reviewer"], node: "spec_review", detail: "d3" }];
  return d;
};
const byKey = (t, id, key) => t.doc.getElementById(id).find((e) => e.attrs["data-k"] === key || e.nwKey === key)[0];
const paneOf = (t) => t.doc.getElementById("drill-pane");
const barsOf = (t) => t.doc.getElementById("drill-chart").find((e) => e.classList.contains("tc-bar"));

test("SPEC-0650 open: rows, bars, diamonds and boxes open in the pane; Escape and the button return", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.facts.decisions = [{ seq: 9, ts: d.facts.visits[1].start, by: "human", kind: "override", text: "go on\nthen" }];
  const t = await openDrill(d);
  const pane = () => paneOf(t).textContent;
  assert.ok(pane().includes("Still open 1") && pane().includes("Waived 1") && pane().includes("From the spec review 1"), pane());
  // a row: click, then the back button
  byKey(t, "drill-pane", "f:k2").click();
  assert.ok(pane().includes("Waived by the human") && pane().includes("known and fine") && pane().includes("d2"), pane());
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "back"));
  byKey(t, "drill-pane", "back").click();
  assert.ok(pane().includes("Still open 1"));
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "f:k2"));
  // previous and next keep the focus; the way back still leads to the first row
  byKey(t, "drill-pane", "f:k2").click();
  byKey(t, "drill-pane", "nav-next").focus();
  byKey(t, "drill-pane", "nav-next").click();
  assert.notEqual(opened(t).key, "k2");
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "nav-next"));
  pressEscape(t);
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "f:k2"));
  // a bar by Enter, then Escape
  const bar = barsOf(t).find((b) => b.attrs["data-k"].startsWith("visit:1:implement:")), key = bar.attrs["data-k"];
  bar.key("Enter");
  assert.equal(opened(t).type, "bar");
  assert.ok(pane().includes("Implement, round 1") && pane().includes("cost"), pane());
  assert.equal(t.app.drill().round, 1, "opening a bar of another round picks it");
  pressEscape(t);
  assert.equal(opened(t), null);
  assert.equal(t.doc.activeElement, byKey(t, "drill-chart", key));
  // a diamond
  t.doc.getElementById("drill-chart").find((e) => e.classList.contains("tc-mark"))[0].click();
  assert.ok(pane().includes("Decision: override") && pane().includes("human") && pane().includes("go on\nthen"), pane());
  pressEscape(t);
  // a band picks its round
  byKey(t, "drill-chart", "band:2").click();
  assert.equal(t.app.drill().round, 2);
});

test("SPEC-0650 boxes: every kind states its content; a second activation returns; not yet opens nothing", DRILL_SKIP, async () => {
  const d = paneDoc();
  const t = await openDrill(d);
  const pane = () => paneOf(t).textContent;
  for (const [box, words] of [["spec", ["Spec", "From the spec review"]], ["implement", ["Implement, round 3", "cost"]],
    ["gates", ["Gates, round 3", "time"]]]) {
    const node = byKey(t, "drill-draw", "box:" + box);
    assert.ok(!node.classList.contains("is-off"), box);
    node.key("Enter");
    for (const w of words) assert.ok(pane().includes(w), box + ": " + pane());
    assert.equal(t.app.drill().sel, box);
    assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "back"));
    byKey(t, "drill-draw", "box:" + box).click();          // again: the list
    assert.equal(opened(t), null);
  }
  // an item of round 3 is open and round 1 is shown: activating the box opens round 1's
  byKey(t, "drill-draw", "box:implement").click();
  t.doc.listeners.keydown.forEach((fn) => fn({ key: "Escape", target: { tag: "textarea" } }));
  assert.equal(opened(t).type, "box", "Escape in a form field is left alone");
  byKey(t, "drill-rounds", "round:1").click();
  byKey(t, "drill-draw", "box:implement").click();
  assert.equal(opened(t).round, 1);
  assert.ok(pane().includes("Implement, round 1"), pane());
  byKey(t, "drill-draw", "box:implement").click();
  byKey(t, "drill-rounds", "round:3").click();
  const off = t.doc.getElementById("drill-draw").find((e) => e.attrs["data-box"] && e.classList.contains("is-off"))[0];
  assert.ok(off, "a box that was not reached");
  off.click();
  assert.equal(opened(t), null);
  assert.equal(t.app.drill().sel, null);
});

test("SPEC-0650 preview and highlight: on hover and focus, in the drawing and the list", DRILL_SKIP, async () => {
  const d = paneDoc();
  const first = d.facts.visits[0].start;
  d.facts.visits.unshift({ phase: "spec", round: 1, start: first, end: first, runs: ["901-sr"] });
  d.flow.run_nodes["901-sr"] = "spec_review";
  d.flow.findings.push(
    { key: "k4", title: "gone by now", severity: "minor", status: "fixed", loops: [1], personas: ["conformance_reviewer"], node: "reviewers", detail: "d4" },
    { key: "k5", title: "no box of theirs", severity: "minor", status: "fixed", loops: [1], personas: ["nobody"], node: "reviewers", detail: "d5" });
  const t = await openDrill(d);
  const tip = () => t.doc.getElementById("drill-tip");
  const row = byKey(t, "drill-pane", "f:k1"), mark = byKey(t, "drill-draw", "mark:conformance_reviewer:k1");
  row.fire("mouseenter");
  assert.ok(row.classList.contains("is-hl") && mark.classList.contains("is-hl"));
  assert.ok(!tip().classList.contains("hidden") && tip().textContent.includes("open one") && tip().textContent.includes("major"));
  row.fire("mouseleave");
  assert.ok(!row.classList.contains("is-hl") && !mark.classList.contains("is-hl") && tip().classList.contains("hidden"));
  mark.fire("focus");
  assert.ok(row.classList.contains("is-hl"));
  mark.fire("blur");
  // no mark for it: the box of its node; for a reviewer's, its persona's box, else every reviewer's
  const lit = () => t.doc.getElementById("drill-draw").find((e) => e.attrs["data-box"] && e.classList.contains("is-hl"))
    .map((e) => e.attrs["data-box"]);
  assert.equal(t.app.drill().round, null);                  // the newest, round 3, is shown
  for (const key of ["k4", "k5"]) {
    byKey(t, "drill-pane", "f:" + key).fire("focus");
    assert.deepEqual(lit(), ["rev:conformance_reviewer"], key);
    byKey(t, "drill-pane", "f:" + key).fire("blur");
    assert.deepEqual(lit(), []);
  }
  byKey(t, "drill-rounds", "round:1").click();              // the only round with a Spec review box
  byKey(t, "drill-pane", "f:k3").fire("focus");
  assert.deepEqual(lit(), ["spec_review"]);
  barsOf(t).find((b) => b.attrs["data-k"].startsWith("visit:1:implement:")).fire("mouseenter");
  assert.ok(tip().textContent.includes("Implement, round 1"), tip().textContent);
});

test("SPEC-0650 All events is not open by default; the chart has no event text", DRILL_SKIP, async () => {
  const t = await openDrill(paneDoc());
  assert.equal(opened(t), null);
  assert.ok(!paneText(t).includes("review open"));
  assert.ok(!t.doc.getElementById("drill-chart").textContent.includes("Review round"), "no event text in the chart");
});

// AC9: a reload keeps the opened item (not rebuilt when it says the same), its scroll position,
// the focus and an open `All events`
test("SPEC-0650 reload: the opened item, its scroll and the focus are kept", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.state.state = "IMPLEMENTING";
  const t = await openLive(d);
  byKey(t, "drill-pane", "f:k1").click();
  const scroll = () => paneOf(t).find((e) => e.classList.contains("pane-scroll"))[0];
  const old = scroll();
  old.scrollTop = 33;
  byKey(t, "drill-pane", "back").focus();
  await t.pass(10000);
  assert.equal(scroll(), old, "the same words: not rebuilt");
  t.current.flow.findings[0].lead = "more";
  await t.pass(10000);
  assert.notEqual(scroll(), old);
  assert.equal(scroll().scrollTop, 33);
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "back"));
  t.current.flow.findings = [];
  await t.pass(10000);
  assert.equal(opened(t), null, "gone: back to the list");
  assert.ok(paneOf(t).textContent.includes("No findings recorded."));
});

const findingDoc = () => {
  const d = paneDoc();
  Object.assign(d.flow.findings[0], { lead: "lead", rest: "the rest", files: ["src/a/b.py"],
                                      fix_blocks: [{ type: "prose", text: "a long fix" }] });
  return d;
};
const hasClass = (t, cls) => paneOf(t).find((e) => e.classList.contains(cls))[0];

test("SPEC-0657 reload: Why, Show all and a file tag stay open through a live redraw", DRILL_SKIP, async () => {
  const t = await openLive(findingDoc());
  byKey(t, "drill-pane", "f:k1").click();
  const why = hasClass(t, "it-why");
  why.open = true;
  why.fire("toggle");
  byKey(t, "drill-pane", "showall").click();
  byKey(t, "drill-pane", "file:src/a/b.py").click();
  t.current.flow.findings[0].lead = "changed";
  await t.pass(10000);
  assert.notEqual(hasClass(t, "it-why"), why, "redrawn");
  assert.equal(hasClass(t, "it-why").open, true);
  assert.ok(hasClass(t, "it-fix").classList.contains("is-open"));
  assert.ok(byKey(t, "drill-pane", "file:src/a/b.py").classList.contains("is-open"));
});

test("SPEC-0657 reload: an open item is not rebuilt when only a bar's length moved", DRILL_SKIP, async () => {
  const d = paneDoc();
  const t = await openLive(d);
  const items = require(path.join(STATIC, "runitems.js"));
  barsOf(t).find((b) => b.attrs["data-k"].startsWith("visit:1:implement:")).click();
  const item = opened(t);
  const back = byKey(t, "drill-pane", "back");
  const before = items.itemModel(t.current, item);
  t.current.facts.visits.forEach((v) => { v.end = new Date(Date.parse(v.end) + 1).toISOString(); });
  assert.notDeepEqual(items.itemModel(t.current, item), before, "a length moved");
  await t.pass(10000);
  assert.equal(byKey(t, "drill-pane", "back"), back);
});

test("SPEC-0657 resize: Show all appears once the narrowed pane cuts the fix", DRILL_SKIP, async () => {
  const t = await openDrill(findingDoc());
  byKey(t, "drill-pane", "f:k1").click();
  const clamp = hasClass(t, "it-clamp");
  assert.ok(byKey(t, "drill-pane", "showall").classList.contains("hidden"));
  clamp.clientHeight = 45;
  clamp.scrollHeight = 90;
  t.doc.resize();
  assert.ok(!byKey(t, "drill-pane", "showall").classList.contains("hidden"));
  clamp.scrollHeight = 45;
  t.doc.resize();
  assert.ok(byKey(t, "drill-pane", "showall").classList.contains("hidden"));
});

test("SPEC-0650 boxes: spec review, gate triage, triage, divergence, closing and the review's boxes", DRILL_SKIP, async () => {
  const d = paneDoc();
  const of = (phase, round) => d.facts.visits.find((v) => v.phase === phase && (!round || v.round === round));
  const add = (visit, run, node) => {
    visit.runs = visit.runs.concat(run);
    d.flow.run_nodes[run] = node;
    d.runs.push({ run, persona: node, status: "done", verdict_status: "done", cost_usd: 0.5, duration_s: 60 });
  };
  const last = Math.max(...d.facts.visits.map((v) => v.round));
  const first = d.facts.visits[0].start;
  d.facts.visits.unshift({ phase: "spec", round: 1, start: first, end: first, runs: [] });
  add(of("spec"), "901-sr", "spec_review");
  add(of("review", last), "902-gt", "gate_triage");
  add(of("review", last), "903-rt", "review_triage");
  add(of("review", last), "904-dg", "divergence");
  const end = d.facts.visits[d.facts.visits.length - 1].end;
  d.facts.visits.push({ phase: "close", round: last, start: end, end, runs: [] });
  d.flow.findings[0].loops = [1];
  const t = await openDrill(d);
  const open = (box) => {
    byKey(t, "drill-draw", "box:" + box).click();
    return paneOf(t).textContent;
  };
  const closing = open("close");
  assert.ok(closing.includes("Closing") && closing.includes("outcome"), closing);
  for (const [box, words] of [["gate_triage", ["Gate triage, round " + last, "No triage is recorded", "$0.50"]],
    ["divergence", ["Divergence, round " + last, "$0.50"]],
    ["review_triage", ["Review triage, round " + last, "Waived", "let go", "known and fine"]],
    ["packet", ["artifacts"]], ["collator", ["artifacts"]]]) {
    const got = open(box);
    for (const w of words) assert.ok(got.includes(w), box + ": " + got);
  }
  byKey(t, "drill-rounds", "round:1").click();
  const spec = open("spec_review");
  assert.ok(spec.includes("Spec review") && spec.includes("from the spec"), spec);
});

// AC6, AC7: a finding folded into `+N` marks that control, and what `+N` opened returns to it
test("SPEC-0650 +N: highlighted for a folded finding; Escape and the button focus it again", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.flow.findings = Array.from({ length: 20 }, (_, k) => ({ key: "n" + k, title: "finding " + k, severity: "minor",
    status: "open", loops: [3], personas: ["conformance_reviewer"], node: "reviewers", detail: "why" }));
  const t = await openDrill(d);
  const more = () => byKey(t, "drill-draw", "more:conformance_reviewer");
  byKey(t, "drill-pane", "f:n19").fire("focus");
  assert.ok(more().classList.contains("is-hl"));
  byKey(t, "drill-pane", "f:n19").fire("blur");
  assert.ok(!more().classList.contains("is-hl"));
  for (const back of [() => pressEscape(t), () => byKey(t, "drill-pane", "back").click()]) {
    more().key("Enter");
    assert.equal(opened(t).type, "box");
    back();
    assert.equal(opened(t), null);
    // the key first: a failed node comparison would try to print the whole fake page
    assert.equal(t.doc.activeElement.attrs["data-k"], "more:conformance_reviewer");
    assert.ok(t.doc.activeElement === more());
  }
});

// AC6, AC9: the list's own scroll position, after an open and across a reload
test("SPEC-0650 list scroll: kept on return by Escape and the button, and on a live reload", DRILL_SKIP, async () => {
  const d = paneDoc();
  const t = await openLive(d);
  const scroll = () => paneOf(t).find((e) => e.classList.contains("pane-scroll"))[0];
  for (const [at, back] of [[57, () => pressEscape(t)], [91, () => byKey(t, "drill-pane", "back").click()]]) {
    scroll().scrollTop = at;
    byKey(t, "drill-pane", "f:k1").click();
    assert.equal(scroll().scrollTop, 0);
    back();
    assert.equal(scroll().scrollTop, at);
  }
  scroll().scrollTop = 44;
  const old = scroll();
  t.current.flow.findings[0].title = "renamed";
  await t.pass(10000);
  assert.notEqual(scroll(), old, "redrawn");
  assert.equal(scroll().scrollTop, 44);
});

// AC6: what an opened parked bar and gate bar say
test("SPEC-0650 bars: a parked bar says why; a gate bar lists its checks and runs", DRILL_SKIP, async () => {
  const d = paneDoc();
  const parked = d.facts.visits.find((v) => v.phase === "parked");
  const gate = d.facts.visits.filter((v) => v.phase === "gate").pop();
  d.facts.parks = [{ seq: 1, ts: parked.start, reason: "budget_cap", detail: "out of money" }];
  d.facts.gates = [{ seq: 2, ts: gate.start, ok: false, checks: [{ name: "unit", result: "fail", seconds: 90 },
    { name: "lint", result: "pass", seconds: 5 }] }];
  gate.runs = gate.runs.concat("902-gt");
  d.runs.push({ run: "902-gt", persona: "gate_triager", status: "done", cost_usd: 0.5, duration_s: 60 });
  const t = await openDrill(d);
  const open = (v) => {
    barsOf(t).find((b) => b.attrs["data-k"] === "visit:" + v.round + ":" + v.phase + ":" + v.start).click();
    return paneOf(t).textContent;
  };
  const times = /\d\d:\d\d to \d\d:\d\d/;
  const stopped = open(parked);
  assert.match(stopped, times);
  assert.ok(stopped.includes("Parked: budget cap") && stopped.includes("out of money"), stopped);
  const checked = open(gate);
  for (const w of ["Gates, round 3", "✗ failed", "Checks", "✗ unit", "1m · fail", "✓ lint", "5s"]) {
    assert.ok(checked.includes(w), w + ": " + checked);
  }
  assert.ok(!checked.includes("Parked"));
});

// ---- SPEC-0658: the pane holds everything opened -------------------------------------------

const backOf = (t) => byKey(t, "drill-pane", "back");
const depth = (t) => t.app.drill().stack.length;

test("SPEC-0658 stack: outside openers replace, inside openers push, back and Escape go one level", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.facts.decisions = [{ seq: 9, ts: d.facts.visits[1].start, by: "human", kind: "override", text: "go on\nthen" }];
  d.flow.gaps = ["one line unreadable"];
  d.state.state = "IMPLEMENTING";
  const t = await openLive(d);
  const bar = () => barsOf(t).find((b) => b.attrs["data-k"].startsWith("visit:1:implement:"));
  const outside = [() => byKey(t, "drill-draw", "box:implement").click(), () => bar().click(),
    () => t.doc.getElementById("drill-chart").find((e) => e.classList.contains("tc-mark"))[0].click(),
    () => byKey(t, "drill-ident", "ident-time").click(), () => byKey(t, "drill-ident", "ident-cost").click(),
    () => byKey(t, "drill-ident", "ident-gaps").click(), () => byKey(t, "drill-notes", "ident-notes").click()];
  for (const open of outside) {
    open();
    assert.equal(depth(t), 1);
  }
  // inside: a run row on a box item, then the run; All events pushes onto the list
  byKey(t, "drill-draw", "box:implement").click();
  const run = byClass(paneOf(t), "pane-run")[0], key = run.attrs["data-k"];
  const scroll = () => byClass(paneOf(t), "pane-scroll")[0];
  scroll().scrollTop = 21;
  run.click();
  assert.equal(depth(t), 2);
  assert.equal(opened(t).type, "run");
  assert.equal(backOf(t).textContent, "\u2190 Back");
  assert.ok(paneText(t).includes("Run " + key.slice(4)) && paneText(t).includes("persona"), paneText(t));
  await t.pass(10000);
  assert.equal(depth(t), 2, "a reload keeps the stack");
  pressEscape(t);
  assert.equal(opened(t).type, "box");
  assert.equal(scroll().scrollTop, 21);
  assert.ok(t.doc.activeElement === byKey(t, "drill-pane", key));
  backOf(t).click();
  assert.equal(depth(t), 0);
  assert.ok(t.doc.activeElement === byKey(t, "drill-draw", "box:implement"));
  byKey(t, "drill-pane", "all").click();
  assert.equal(depth(t), 1);
  byClass(paneOf(t), "pane-run")[0].click();
  assert.equal(depth(t), 2);
  byKey(t, "drill-draw", "box:gates").click();
  assert.equal(depth(t), 1, "from outside: replaced");
  // the second activation of a button or box clears
  for (const [host, k] of [["drill-ident", "ident-time"], ["drill-notes", "ident-notes"], ["drill-draw", "box:gates"]]) {
    byKey(t, host, k).click();
    byKey(t, host, k).click();
    assert.equal(depth(t), 0, k);
  }
});

test("SPEC-0658 not-run boxes: with about they open, without it the pane stays", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.state.state = "IMPLEMENTING";
  d.flow.finished = false;
  d.flow.current_leaf = "implement";
  d.facts.visits = d.facts.visits.filter((v) => v.round < 2 && ["spec", "implement"].includes(v.phase));
  const t = await openDrill(d);
  const box = (id) => runBox(t, id);
  byKey(t, "drill-pane", "all").click();
  for (const id of ["gates", "packet", "rev:none", "close"]) {       // not yet / not reached, no about
    box(id).click();
    assert.equal(opened(t).type, "all", id);
  }
  const tip = (id) => {
    box(id).fire("mouseenter");
    return t.doc.getElementById("drill-tip").children.map((e) => e.textContent);
  };
  assert.deepEqual(tip("gates"), ["Gates", "not yet"]);
  assert.deepEqual(tip("rev:none"), ["Reviewers", "not reached"]);
  assert.deepEqual(tip("review_triage"), ["Review triage", "round 1", "not yet"]);
  box("review_triage").click();
  assert.ok(paneText(t).includes("Review triage, round 1") && paneText(t).includes("not yet"), paneText(t));
  assert.ok(paneText(t).includes("Decides which review findings to waive and which go back."), paneText(t));
});

test("SPEC-0658 previews: on hover and focus, and every preview line is in the opened item", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.facts.decisions = [{ seq: 9, ts: d.facts.visits[1].start, by: "human", kind: "override", text: "go on\nthen" }];
  const t = await openDrill(d);
  const tip = () => t.doc.getElementById("drill-tip");
  const targets = [
    () => barsOf(t).find((b) => b.attrs["data-k"].startsWith("visit:3:implement:")),
    () => t.doc.getElementById("drill-chart").find((e) => e.classList.contains("tc-mark"))[0],
    () => byKey(t, "drill-draw", "box:implement"), () => byKey(t, "drill-draw", "box:packet"),
    () => byKey(t, "drill-draw", "box:spec_review"),
    () => byKey(t, "drill-draw", "mark:conformance_reviewer:k1"), () => byKey(t, "drill-pane", "f:k1")];
  for (const target of targets) {
    while (depth(t)) backOf(t).click();
    for (const [on, off] of [["mouseenter", "mouseleave"], ["focus", "blur"]]) {
      target().fire(off);
      assert.ok(tip().classList.contains("hidden"));
      target().fire(on);
      assert.ok(!tip().classList.contains("hidden"), target().attrs["data-k"]);
    }
    const lines = tip().children.map((e) => e.textContent);
    assert.ok(lines.length > 1);
    target().click();
    for (const line of lines) {
      for (const part of line.split(" \u00b7 ")) assert.ok(paneText(t).includes(part), `${part} in ${paneText(t)}`);
    }
  }
});

test("SPEC-0658 stage items: runs, total cost and the typical against project median figures", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.flow_medians = { project: "P", window_days: 30, cost: null, nodes: {
    implement: { own_s: 900, median_s: 300, samples: 7, slow: true },
    reviewers: { own_s: 120, median_s: 180, samples: 7, slow: false } } };
  d.runs.concat(d.older_runs).forEach((r) => { r.cost_usd = 1.25; });
  const visit = d.facts.visits.filter((v) => v.round === 3 && v.phase === "implement")[0];
  d.facts.visits.push({ ...visit });                        // two visits name the same runs
  const mine = [...new Set(d.facts.visits.filter((v) => v.round === 3 && v.phase === "implement")
    .flatMap((v) => v.runs).filter((id) => d.flow.run_nodes[id] === "implement"))];
  assert.ok(mine.length);
  const t = await openDrill(d);
  byKey(t, "drill-draw", "box:implement").click();
  assert.equal(byClass(paneOf(t), "pane-run").length, mine.length);
  assert.ok(paneText(t).includes(`total cost$${(1.25 * mine.length).toFixed(2)}`), paneText(t));
  assert.ok(paneText(t).includes("Whole campaign: typical 15m \u00b7 project median 5m \u00b7 slower than typical"), paneText(t));
  byKey(t, "drill-draw", "box:rev:conformance_reviewer").click();
  assert.ok(paneText(t).includes("All reviewers, whole campaign: typical 2m \u00b7 project median 3m"), paneText(t));
  assert.ok(!paneText(t).includes("slower than typical"));
  const bare = paneDoc();
  delete bare.flow_medians;
  bare.runs.concat(bare.older_runs).forEach((r) => { r.cost_usd = null; });
  const b = await openDrill(bare);
  byKey(b, "drill-draw", "box:implement").click();
  assert.ok(paneText(b).includes("total costnot recorded") && !paneText(b).includes("project median"), paneText(b));
});

test("SPEC-0658 live output: the current step and run, kept across reloads without a rebuild", DRILL_SKIP, async () => {
  const d = inState("IMPLEMENTING");
  d.flow.finished = false;
  d.flow.current_leaf = "implement";
  d.current_run = d.runs.find((r) => r.persona === "implementer").run;
  d.running = true;
  const t = await openLive(d);
  byKey(t, "drill-draw", "box:gates").click();
  assert.equal(tailOf(t), undefined, "not the current step");
  byKey(t, "drill-draw", "box:implement").click();
  const tail = tailOf(t);
  assert.ok(tail && paneText(t).includes("Live output \u00b7 " + d.current_run), paneText(t));
  Object.assign(tail, { clientHeight: 100, scrollHeight: 500, scrollTop: 40 });
  const host = byClass(paneOf(t), "pane-scroll")[0];
  tail.focus();
  await t.pass(10000);
  assert.ok(byClass(paneOf(t), "pane-scroll")[0] === host, "not rebuilt");
  t.current.current_run = d.current_run;
  t.current.runs.concat(t.current.older_runs).forEach((r) => { if (r.run === d.current_run) r.cost_usd = 99; });
  await t.pass(10000);
  assert.ok(byClass(paneOf(t), "pane-scroll")[0] !== host, "rebuilt for the new cost");
  assert.ok(tailOf(t) === tail);
  assert.ok(t.doc.activeElement === tail, "the rebuild keeps the focus on the output");
  assert.equal(tail.scrollTop, 40, "the reader's place is kept");
  byClass(paneOf(t), "pane-run")[0].click();
  assert.equal(!!tailOf(t), opened(t).id === d.current_run);
  const none = inState("MERGED");
  none.current_run = null;
  const n = await openDrill(none);
  openAll(n);
  assert.equal(tailOf(n), undefined);
});

test("SPEC-0658 a finding row in an item pushes; output stays when the run ends; none says so", DRILL_SKIP, async () => {
  const p = await openDrill(paneDoc());
  byKey(p, "drill-draw", "box:rev:conformance_reviewer").click();
  byKey(p, "drill-pane", "f:k1").click();
  assert.equal(depth(p), 2);
  pressEscape(p);
  assert.equal(opened(p).type, "box");
  assert.ok(p.doc.activeElement === byKey(p, "drill-pane", "f:k1"));

  const d = inState("IMPLEMENTING");
  d.flow.finished = false;
  d.flow.current_leaf = "implement";
  d.current_run = null;
  const t = await openLive(d);
  byKey(t, "drill-draw", "box:implement").click();
  assert.equal(tailOf(t).textContent, "no live output");
  t.current.current_run = d.runs.find((r) => r.persona === "implementer").run;
  await t.pass(10000);
  assert.ok(tailOf(t));
  t.current.flow.current_leaf = "gate_run";                 // the step is over, the run is still the last
  await t.pass(10000);
  assert.ok(tailOf(t), "the text stays");
  t.current.current_run = d.runs.find((r) => r.persona !== "implementer").run;
  await t.pass(10000);
  assert.equal(tailOf(t), undefined, "another run's output is not this step's");
});

test("SPEC-0658 live output: the open bar shows it, a parked bar does not", DRILL_SKIP, async () => {
  const d = inState("IMPLEMENTING");
  d.current_run = d.runs.find((r) => r.persona === "implementer").run;
  const last = d.facts.visits.filter((v) => v.phase === "implement").at(-1);
  last.open = true;
  last.runs = [d.current_run];
  d.facts.visits.push({ ...last, phase: "parked", runs: [], start: last.end });
  const t = await openLive(d);
  const bar = (phase, start) => barsOf(t).find((b) => b.attrs["data-k"] === `visit:${last.round}:${phase}:${start}`);
  bar("implement", last.start).click();
  const tail = tailOf(t);
  assert.ok(tail && paneText(t).includes("Live output \u00b7 " + d.current_run), paneText(t));
  tail.focus();
  const host = byClass(paneOf(t), "pane-scroll")[0];
  t.current.runs.concat(t.current.older_runs).forEach((r) => { r.cost_usd = 99; });
  await t.pass(10000);
  assert.ok(byClass(paneOf(t), "pane-scroll")[0] !== host, "the bar item was rebuilt");
  assert.ok(t.doc.activeElement === tail, "a reload of the bar item keeps the focus");
  bar("parked", last.end).click();
  assert.equal(opened(t).type, "bar");
  assert.equal(tailOf(t), undefined);
});

test("SPEC-0658 live output follows new lines at its end and holds when scrolled back", DRILL_SKIP, async () => {
  const d = inState("IMPLEMENTING");
  d.flow.finished = false;
  d.flow.current_leaf = "implement";
  d.current_run = null;
  const t = await openLive(d);
  const enc = new TextEncoder(), queue = [];
  let wake = null;
  const push = async (line) => {
    queue.push(enc.encode(`event: lines\ndata: {"lines":["${line}"]}\n\n`));
    if (wake) wake();
    await settle();
  };
  t.env.abort = () => new AbortController();
  t.tail = () => ({ status: 200, body: { getReader: () => ({ read: async () => {
    while (!queue.length) await new Promise((r) => { wake = r; });
    return { done: false, value: queue.shift() };
  } }) } });
  t.current.current_run = d.runs.find((r) => r.persona === "implementer").run;
  await t.pass(10000);
  byKey(t, "drill-draw", "box:implement").click();
  const tail = tailOf(t);
  Object.defineProperty(tail, "scrollHeight", { get: () => tail.children.length * 50 });
  tail.clientHeight = 100;
  for (const line of ["a", "b", "c", "d"]) await push(line);
  tail.scrollTop = tail.scrollHeight - tail.clientHeight;   // at its end
  await push("e");
  assert.ok(tail.textContent.endsWith("e"), tail.textContent);
  assert.equal(tail.scrollTop, tail.scrollHeight, "it follows");
  tail.scrollTop = 40;
  await push("f");
  assert.ok(tail.textContent.endsWith("f"));
  assert.equal(tail.scrollTop, 40, "it stays");
});

/* ---- SPEC-0663: the server is still building its first document ---- */

const LOADING = { loading: true, error: "building the first document" };
const loading = () => resp(503, LOADING);
const chip = (t) => t.doc.getElementById("reason").textContent;
const banner = (t) => t.doc.getElementById("banner").textContent;

test("SPEC-0663: before the first snapshot a loading answer shows loading and polls after 2 s", async () => {
  const t = setup();
  t.script.push(loading, loading, ok(snap(), GEN + 9000));
  t.app.start();
  await t.app.idle();
  assert.equal(chip(t), "loading");
  assert.equal(banner(t), "");                              // never "offline"
  await t.clock.advance(1999, settle);
  assert.equal(t.calls.length, 1);
  await t.clock.advance(1, settle);
  assert.equal(t.calls.length, 2);
  assert.equal(chip(t), "loading");
  await t.clock.advance(2000, settle);
  assert.equal(t.calls.length, 3);
  assert.equal(t.text("spend"), "spend today $3.50");
  assert.notEqual(chip(t), "loading");
  await t.clock.advance(14999, settle);
  assert.equal(t.calls.length, 3);                          // back to 15 s
  await t.clock.advance(1, settle);
  assert.equal(t.calls.length, 4);
});

test("SPEC-0663: an older snapshot stays on screen as loading, also with the stream refused", async () => {
  const t = setup();
  t.env.live = true;
  t.env.abort = () => new AbortController();
  let answer = () => resp(200, snap(), { date: httpDate(t.clock.now()), etag: '"r1"' });
  /* the stream is refused throughout */
  const route = () => (t.calls[t.calls.length - 1].url.startsWith("/api/stream") ? loading() : answer());
  for (let i = 0; i < 200; i += 1) t.script.push(route);
  t.app.start();
  await t.app.idle();
  await settle();
  assert.equal(t.text("spend"), "spend today $3.50");
  answer = loading;
  await t.app.poll();
  await settle();
  for (let i = 0; i < 40; i += 1) {                          // past the stale bound
    await t.clock.advance(2000, settle);
    assert.equal(chip(t), "loading", `after ${i}`);
    assert.equal(banner(t), "");
  }
  assert.equal(t.text("spend"), "spend today $3.50");
  assert.ok(t.calls.some((c) => c.url.startsWith("/api/stream")), "the stream was tried");
  answer = () => resp(304, null, { date: httpDate(t.clock.now()) });
  await t.clock.advance(2000, settle);
  assert.notEqual(chip(t), "loading");
});

test("SPEC-0663: any other 503 is offline, as before", async () => {
  const t = setup();
  t.script.push(() => resp(503, { error: "ValueError: boom" }));
  t.app.start();
  await t.app.idle();
  assert.equal(chip(t), "offline");
  await t.clock.advance(2000, settle);
  assert.equal(t.calls.length, 1);
});

test("SPEC-0663: the roadmap says it is loading, retries after 2 s and recovers", ROAD_SKIP, async () => {
  const t = await openRoad("#/roadmap", loading);
  assert.equal(roadMsg(t), "Loading the roadmap\u2026");
  const n = roadCalls(t).length;
  await t.wait(1999);
  assert.equal(roadCalls(t).length, n);
  t.road = t.serve;
  await t.wait(1);
  assert.equal(roadCalls(t).length, n + 1);
  assert.equal(roadMsg(t), "");
  assert.ok(roadBlocks(t).length > 0);
  const before = shown(t);
  t.road = loading;                                         // a restart under an open page
  await t.bump("r2");
  assert.equal(roadMsg(t), "Loading the roadmap\u2026");
  assert.equal(shown(t), before);                           // the list stays
  t.road = t.serve;
  await t.wait(2000);
  assert.equal(roadMsg(t), "");
});

test("SPEC-0663: a 503 whose body does not parse is a failed poll", async () => {
  const t = setup();
  t.script.push(() => ({ ...resp(503), json: async () => { throw new SyntaxError("not JSON"); } }));
  t.app.start();
  await t.app.idle();
  assert.equal(chip(t), "offline");
  await t.clock.advance(2000, settle);
  assert.equal(t.calls.length, 1);
});

test("SPEC-0663: an open stream outranks a loading poll answer", async () => {
  const t = setup();
  t.env.live = true;
  t.env.abort = () => new AbortController();
  let answer = () => resp(200, snap(), { date: httpDate(t.clock.now()), etag: '"r1"' });
  const open = { status: 200, headers: { get: () => null },
                 body: { getReader: () => ({ read: () => new Promise(() => {}) }) } };
  const route = () => (t.calls[t.calls.length - 1].url.startsWith("/api/stream") ? open : answer());
  for (let i = 0; i < 20; i += 1) t.script.push(route);
  t.app.start();
  await t.app.idle();
  await settle();
  assert.equal(t.text("live"), "live");
  const before = chip(t);
  answer = loading;
  await t.app.poll();
  await settle();
  assert.equal(chip(t), before);
  assert.equal(t.text("live"), "live");
});
