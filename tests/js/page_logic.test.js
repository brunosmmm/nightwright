"use strict";
// SPEC-0413: the dashboard phone page logic (static/app.js) against a fake DOM, an injected
// clock and a scripted fetch. Run by `node --test` from tests/test_dashboard_page_logic.py.
// NW_DASH_FIXTURE (a JSON path written by that pytest file from the real snapshot builder on the
// SPEC-0401 fixture) enables the "real snapshot" test; the rest use small hand-made documents.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const APP = require(path.join(STATIC, "app.js"));
const IDS = [...fs.readFileSync(path.join(STATIC, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
const DATA_IDS = ["flow", "needs", "counts", "spend", "active", "health", "events"];

// every attribute the page sets; of the SVG ones (SPEC-0610) only aria-label is data-derived
const ATTRS = ["max", "aria-valuenow", "aria-valuemax", "title", "data-esc", "type", "open",
  "viewBox", "width", "role", "aria-label", "x", "y", "rx", "height", "d"];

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
  return { app, doc, clock, calls, script, state, store, replaced, text, writes, location: env.location };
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
  assert.equal(t.text("counts"), fx.counts_line);
  const cards = t.doc.getElementById("active").children;
  assert.equal(cards.length, s.active.length);
  const a = s.active[0];
  assert.ok(cards[0].textContent.includes(`$${a.cost_usd.toFixed(2)} / $${a.cap_usd.toFixed(2)}`));
  const bar = t.doc.created.find((e) => e.tag === "progress");
  assert.equal(bar.attrs["aria-valuenow"], String(Math.min(100, Math.round((a.cost_usd / a.cap_usd) * 100))));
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
  assert.ok(t.text("active").includes(bad));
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
  assert.ok(t.text("active").includes("age 15s"), t.text("active"));
  assert.ok(t.text("active").includes("implementer · 55s"), t.text("active"));   // elapsed_s, not age_s
  assert.ok(t.text("health").includes("heartbeat ok"), t.text("health"));             // healthy: no age
  assert.equal(t.text("updated"), `data as of ${hms(GEN + 5000)} · checked 0s ago`);
  await t.clock.advance(10000, settle);                                                // no request yet? one 304 at 15 s only
  assert.equal(t.calls.length, 1);
  assert.ok(t.text("active").includes("age 25s"));
  assert.ok(t.text("active").includes("implementer · 1m"));
  // across a 304 whose Date moved on: 20 s after the first response shows 35 s
  t.script.push(() => resp(304, null, { date: httpDate(GEN + 20000) }));
  await t.clock.advance(10000, settle);
  assert.equal(t.calls.length, 2);
  assert.ok(t.text("active").includes("age 35s"), t.text("active"));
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
  assert.ok(early.text("active").includes("age 10s"), early.text("active"));
  assert.equal(early.text("updated"), `data as of ${hms(GEN - 3600000)} · checked 0s ago`);
  const none = setup({ t0: GEN + 5000 });
  none.script.push(ok(snap()));                          // no Date header
  none.app.start();
  await none.app.idle();
  assert.ok(none.text("active").includes("age 15s"), none.text("active"));
  await none.clock.advance(3000, settle);
  assert.ok(none.text("active").includes("age 18s"));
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
  assert.ok(net.text("active").includes("SPEC-1"));      // the last snapshot stays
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

test("an error section renders as one muted line and the others still render", async () => {
  const s = snap({ active: { error: "RuntimeError: bad active" }, health: { ...snap().health, stewards: { error: "KeyError: x" } } });
  const t = setup();
  t.script.push(ok(s, GEN));
  t.app.start();
  await t.app.idle();
  assert.equal(t.text("active"), "active: RuntimeError: bad active");
  assert.ok(t.doc.getElementById("active").children[0].classList.contains("muted"));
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

test("no cap shows the cost with no bar; bar classes follow the ratio", async () => {
  const mk = (cost, cap) => ({ ...snap().active[0], cost_usd: cost, cap_usd: cap });
  const t = setup();
  t.script.push(ok(snap({ active: [mk(1, null), mk(8, 10), mk(12, 10), mk(1, 10)] }), GEN));
  t.app.start();
  await t.app.idle();
  const bars = t.doc.created.filter((e) => e.tag === "progress");
  assert.equal(bars.length, 3);
  assert.ok(t.text("active").includes("$1.00 · no cap"));
  assert.ok(bars[0].classList.contains("warn"));
  assert.ok(bars[1].classList.contains("crit"));
  assert.equal(bars[1].attrs["aria-valuenow"], "100");
  assert.equal(bars[1].value, 100);
  assert.equal(bars[2].classList.toString(), "");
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

// ---- SPEC-0610: the flow cards ----------------------------------------------------------

const cardsOf = (t) => t.doc.getElementById("flow").children;
const byClass = (node, cls) => node.find((e) => e.classList.contains(cls));
const textOf = (card, cls) => byClass(card, cls).map((e) => e.textContent).join("|");
const svgOf = (card) => card.find((e) => e.tag === "svg")[0];
const markedOf = (card) => byClass(card, "flow-node").filter((g) => g.classList.set.size > 1);
const titled = (t, text) => cardsOf(t).find((c) => textOf(c, "flow-title").includes(text));

async function show(body, opts) {
  const t = setup(opts);
  t.script.push(ok(body, GEN));
  t.app.start();
  await t.app.idle();
  return t;
}

test("flow cards on real snapshot output", { skip: !process.env.NW_DASH_FIXTURE }, async () => {
  const s = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).flow_snapshot;
  const t = await show(s);
  const lists = ["needs_you", "active", "conductor_handling", "waiting", "delivered"];
  const want = [...new Set(lists.flatMap((k) => s[k].map((r) => r.campaign)))];
  const cards = cardsOf(t);
  assert.equal(cards.length, want.length);
  const rowOf = (cid) => lists.flatMap((k) => s[k]).find((r) => r.campaign === cid);
  cards.forEach((card, i) => {
    const r = rowOf(want[i]);
    assert.equal(card.tag, "button");
    assert.ok(textOf(card, "flow-title").includes(r.label));
    const svg = svgOf(card);
    const caption = r.why || r.flow.caption;
    assert.equal(textOf(card, "flow-caption"), caption);
    assert.equal(svg.attrs["aria-label"], caption);
    assert.equal(svg.attrs.role, "img");
    assert.equal(svg.attrs.width, "100%");
    const width = Number(svg.attrs.viewBox.split(" ")[2]);
    assert.ok(width <= 270);
    assert.equal(byClass(card, "flow-node").length, s.flow_definition.nodes.length);
    assert.equal(byClass(card, "flow-edge").length, s.flow_definition.edges.length);
    assert.equal(byClass(card, "is-taken").length, Object.keys(r.flow.edges).length);
    // labels: two baselines, neighbours never share one, and same-baseline ones are far apart
    const labels = byClass(card, "flow-label");
    const xs = labels.map((l) => Number(l.attrs.x));
    const ys = labels.map((l) => Number(l.attrs.y));
    assert.equal(new Set(ys).size, 2);
    // a generous 6 units a character at 10 units of font: no overlap, nothing clipped
    const half = labels.map((l) => l.textContent.length * 3);
    labels.forEach((l, a) => {
      assert.ok(xs[a] - half[a] >= 0 && xs[a] + half[a] <= width, l.textContent);
      labels.forEach((m, b) => {
        if (a < b && ys[a] === ys[b]) assert.ok(Math.abs(xs[a] - xs[b]) >= half[a] + half[b]);
      });
    });
  });
  assert.deepEqual(cards.map((c) => c.classList.contains("is-delivered")),
    want.map((cid) => s.delivered.some((r) => r.campaign === cid)));

  const loop = titled(t, "SPEC-0921");
  assert.equal(markedOf(loop).length, 1);
  assert.ok(markedOf(loop)[0].classList.contains("is-current"));
  assert.ok(markedOf(loop)[0].textContent.includes("Implement"));
  assert.equal(byClass(loop, "flow-ring").length, 1);
  assert.equal(textOf(loop, "flow-badge"), "");
  assert.equal(byClass(loop, "is-taken").length, 2);    // implement>gates and the fix loop back
  assert.match(textOf(loop, "flow-loop"), /^loop 2\/\d+( \(at limit\))?$/);

  const human = titled(t, "SPEC-0902");
  assert.ok(markedOf(human)[0].classList.contains("owner-human"));
  assert.ok(markedOf(human)[0].classList.contains("is-parked"));
  assert.equal(textOf(markedOf(human)[0], "flow-marker"), "!");
  assert.equal(textOf(human, "flow-badge"), "parked: needs you \u00b7 human_decision");

  const handled = titled(t, "SPEC-0922");
  assert.ok(markedOf(handled)[0].classList.contains("owner-conductor"));
  assert.equal(textOf(markedOf(handled)[0], "flow-marker"), "C");
  assert.equal(textOf(handled, "flow-badge"), "parked: conductor \u00b7 loop_exhausted");

  const paused = titled(t, "SPEC-0923");
  assert.ok(markedOf(paused)[0].classList.contains("is-waiting"));
  assert.equal(textOf(markedOf(paused)[0], "flow-marker"), "\u2026");
  assert.equal(textOf(paused, "flow-badge"), "waiting");

  const dirty = titled(t, "SPEC-0903");                 // no ledger: no node, still the badge
  assert.equal(markedOf(dirty).length, 0);
  assert.equal(textOf(dirty, "flow-badge"), "parked: conductor \u00b7 main_dirty");

  assert.equal(textOf(titled(t, "SPEC-0904"), "flow-done"), "delivered");
});

const DEF = {
  schema: "nw.flow.v1", id: "default",
  nodes: [{ id: "a", label: "Alpha" }, { id: "b", label: "Beta" }],
  edges: [{ id: "a>b", from: "a", to: "b", kind: "forward" }, { id: "b>a", from: "b", to: "a", kind: "loop" }],
  layout: { compact: { a: [0, 0], b: [1, 0] } },
};

function flowRow(campaign, over = {}, flow = {}) {
  return { campaign, spec_id: "SPEC-1", label: "SPEC-1", state: "IMPLEMENTING", why: "why " + campaign,
    flow: { current: "a", badge: null, edges: {}, loops: 1, loop_max: 3, caption: "cap", ...flow }, ...over };
}

test("flow cards: order, dedupe, loop text, badges and dimming", async () => {
  const badge = (kind, node) => ({ kind, node, owner: null, reason: null });
  const t = await show(snap({
    flow_definition: DEF,
    needs_you: [flowRow("N")],
    active: [flowRow("A", {}, { loops: 3 }), flowRow("N")],
    conductor_handling: [flowRow("A"), flowRow("H", {}, { loop_max: null })],
    waiting: [flowRow("Q", { state: "QUEUED" }, { current: null }),
      flowRow("U", { state: "NEW_STATE" }, { current: null })],
    delivered: [flowRow("X", { state: "ABANDONED", why: undefined }, { current: null, badge: badge("abandoned", "b") }),
      flowRow("H2", { state: "HANDED_OFF" })],
  }));
  const cards = cardsOf(t);
  assert.deepEqual(cards.map((c) => textOf(c, "flow-caption")),
    ["why N", "why A", "why H", "why Q", "why U", "cap", "why H2"]);
  assert.deepEqual(cards.map((c) => textOf(c, "flow-loop")), ["loop 1/3", "loop 3/3 (at limit)",
    "loop 1 (limit not recorded)", "loop 1/3", "loop 1/3", "loop 1/3", "loop 1/3"]);
  assert.equal(textOf(cards[3], "flow-badge"), "not started");
  assert.equal(markedOf(cards[3]).length, 0);
  assert.equal(textOf(cards[4], "flow-badge"), "NEW_STATE");
  assert.equal(markedOf(cards[4]).length, 0);
  assert.equal(textOf(cards[5], "flow-badge"), "abandoned");
  assert.ok(svgOf(cards[5]).classList.contains("is-dim"));
  assert.equal(textOf(markedOf(cards[5])[0], "flow-marker"), "\u00d7");
  assert.equal(svgOf(cards[5]).attrs["aria-label"], "cap");
  assert.equal(textOf(cards[6], "flow-done"), "handed off");
  assert.ok(cards[5].classList.contains("is-delivered") && cards[6].classList.contains("is-delivered"));
});

test("flow cards: activation sets the hash, a new snapshot redraws, an equal one does not", async () => {
  const body = (rev, row) => snap({ rev, flow_definition: DEF, active: [row] });
  const t = await show(body("r1", flowRow("C 1")));
  const first = cardsOf(t)[0];
  t.script.push(ok(body("r2", flowRow("C 1", { cost_usd: 9 })), GEN));
  await t.app.poll();
  assert.equal(cardsOf(t)[0], first);                    // unchanged input keeps the node
  t.script.push(ok(body("r3", flowRow("C 1", {}, { current: "b" })), GEN));
  await t.app.poll();
  assert.notEqual(cardsOf(t)[0], first);
  assert.ok(markedOf(cardsOf(t)[0])[0].textContent.includes("Beta"));
  cardsOf(t)[0].click();
  assert.equal(t.location.hash, "#/c/C%201");
  assert.equal(t.app.drill().cid, "C 1");
  assert.ok(!t.doc.attrWrites.some(([, k]) => k === "href"));
});

test("flow cards: row error, missing definition, failed section and empty grid", async () => {
  const err = await show(snap({ flow_definition: DEF, active: [flowRow("E", { flow: { error: "boom" } })],
    waiting: { error: "nope" } }));
  const [card, line] = cardsOf(err);
  assert.ok(card.textContent.includes("flow not available") && card.textContent.includes("why E"));
  assert.ok(card.textContent.includes("IMPLEMENTING"));
  assert.equal(svgOf(card), undefined);
  assert.equal(line.textContent, "waiting: nope");
  const nodef = await show(snap({ active: [flowRow("D"), flowRow(undefined)] }));
  assert.ok(nodef.text("flow").includes("flow not available"));
  assert.equal(cardsOf(nodef)[1].tag, "div");            // no campaign id: not a button
  const broken = await show(snap({ flow_definition: { error: "boom" }, active: [flowRow("B")] }));
  assert.ok(broken.text("flow").includes("flow not available") && broken.text("flow").includes("why B"));
  assert.equal(svgOf(cardsOf(broken)[0]), undefined);
  const empty = await show(snap({ flow_definition: DEF, active: [] }));
  assert.equal(empty.text("flow"), "No campaigns to show.");
});
