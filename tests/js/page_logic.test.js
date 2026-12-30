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
const IDS = [...fs.readFileSync(path.join(STATIC, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1])
  .filter((id) => id !== "h-away"); /* SPEC-0975: without it the load reads no story data */
const DATA_IDS = ["h-strip", "h-alarm", "h-body"];

// every attribute the page sets; of the SVG ones (SPEC-0610) only aria-label is data-derived
const ATTRS = ["data-pv", "aria-label", "role", "max", "aria-valuenow", "aria-valuemax", "title", "data-esc", "type", "open",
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
      develops_nw: true,                /* SPEC-0861: the code notices show */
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
  const s = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).snapshot;
  const t = await homePage(s);
  assert.ok(t.text("h-strip").includes("today $" + s.totals.spend_today_usd.toFixed(2)), t.text("h-strip"));
  assert.ok(t.text("h-body").includes("$" + s.active[0].cost_usd.toFixed(2)));
  const keys = HOME.homeView(s).needs.map((n) => n.key);
  assert.ok(keys.includes("esc:ESC-0001") && keys.some((k) => k.startsWith("park:")), keys.join());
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
  assert.ok(t.text("h-body").includes(bad));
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
  assert.ok(t.text("h-strip").includes("today $9.00"));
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
  const run = { campaign: "C1", label: "SPEC-1", spec_id: "SPEC-1", state: "IMPLEMENTING", state_since: new Date(GEN - 10000).toISOString(),
    activity: { kind: "run", persona: "implementer", elapsed_s: 10, timeout_s: 2700 }, cost_usd: 1 };
  const t = setup();
  t.script.push(ok(snap({ active: [run] }), GEN + 5000));
  t.app.start();
  await settle();
  assert.ok(t.text("h-body").includes("15s in this state"), t.text("h-body"));
  assert.ok(t.text("h-body").includes("Implementer"), t.text("h-body"));
  assert.equal(t.text("updated"), `data as of ${hms(GEN + 5000)} · checked 0s ago`);
  const drawn = t.doc.getElementById("h-body").replaced;
  await t.clock.advance(10000, settle);
  assert.ok(t.text("h-body").includes("25s in this state"), t.text("h-body"));
  assert.equal(t.doc.getElementById("h-body").replaced, drawn);
});

test("quiet queue: 304s never show a growing heartbeat age; the header tracks the last poll", async () => {
  const s = snap();
  s.health.runner.last_heartbeat_at = new Date(GEN - 4000).toISOString();
  const t = setup();
  t.script.push(ok(s, GEN + 5000));
  t.app.start();
  await settle();
  t.app.open("runner:");
  await t.clock.advance(600000, settle);
  assert.ok(t.text("h-pv").includes("4s before the last change"), t.text("h-pv"));
  assert.ok(/^data as of \d\d:\d\d:\d\d · checked ([0-9]|1[0-5])s ago$/.test(t.text("updated")), t.text("updated"));
});

test("ages: a Date earlier than generated_at is never negative; no Date falls back to the local clock", async () => {
  const early = setup();
  early.script.push(ok(snap({ active: [{ ...snap().active[0], state_since: new Date(GEN - 10000).toISOString() }] }), GEN - 3600000));
  early.app.start();
  await early.app.idle();
  assert.ok(early.text("h-body").includes("10s in this state"), early.text("h-body"));
  assert.equal(early.text("updated"), `data as of ${hms(GEN - 3600000)} · checked 0s ago`);
  const none = setup({ t0: GEN + 5000 });
  none.script.push(ok(snap({ active: [{ ...snap().active[0], state_since: new Date(GEN - 10000).toISOString() }] })));                          // no Date header
  none.app.start();
  await none.app.idle();
  assert.ok(none.text("h-body").includes("15s in this state"), none.text("h-body"));
  await none.clock.advance(3000, settle);
  assert.ok(none.text("h-body").includes("18s in this state"));
});

test("SPEC-0836: a push note stays in the banner while the page has nothing to say", async () => {
  const t = setup();                                     // before `window`: app.js looks for one
  globalThis.window = { nwPushNote: "Open https://box.ts.net:8792 to turn on notifications." };
  try {
    t.script.push(ok(snap(), GEN));
    t.app.start();
    await t.app.idle();
    assert.equal(t.text("banner"), globalThis.window.nwPushNote);
    assert.ok(!t.doc.getElementById("banner").classList.contains("hidden"));
    globalThis.window.nwPushNote = "";
    await t.clock.advance(15000, settle);
    assert.equal(t.text("banner"), "");
    assert.ok(t.doc.getElementById("banner").classList.contains("hidden"));
  } finally {
    delete globalThis.window;
  }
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
  assert.ok(net.text("h-body").includes("SPEC-1"));      // the last snapshot stays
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
  assert.equal(H(withRunner({ runner_code: { stale: true } }), "ok"), "grey");      /* SPEC-0971 */
  assert.equal(H(withRunner({ runner_code: { stale: true }, update: { late: true, line: "x" } }), "ok"), "amber");
  assert.equal(H(snap({ inbox: { escalations: [{ id: "ESC-1" }], parks: [] } }), "ok"), "amber");
  assert.equal(H(snap({ inbox: { escalations: [], parks: [{ label: "x" }] } }), "ok"), "amber");
  assert.equal(H(snap({ totals: err }), "ok"), "amber");
  assert.equal(H(snap({ recent_events: err }), "ok"), "amber");
  assert.equal(H(snap({ health: { ...snap().health, herdr_watch: err } }), "ok"), "amber");
  assert.equal(H(snap({ health: { ...snap().health, stewards: err } }), "ok"), "amber");
  // red wins over amber
  assert.equal(H(withRunner({ lease: { held: false } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: { pid: null, cursor_age_s: 5 } } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, runner: err } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: err } }), "ok"), "red");
  assert.equal(H(snap({ health: { ...snap().health, conductor: { pid: null, cursor_age_s: 5 } }, inbox: { escalations: [{}], parks: [] } }), "ok"), "red");
  // grey
  for (const c of ["stale", "error", "denied"]) assert.equal(H(snap(), c), "grey");
  assert.equal(H(null, "ok"), "grey");
  assert.equal(H(null, "none"), "grey");
  assert.equal(H(snap({ health: { ...snap().health, conductor: { pid: null, cursor_age_s: null } } }), "ok"), "green");  // none ever ran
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
    /* the shared header of the other routes (the home header has its own words, SPEC-0661) */
    t.location.hash = "#/flow";
    t.app.route();
    await t.clock.advance(1000, settle);
    assert.equal(t.text("reason"), reason, JSON.stringify(over));
  }
});

test("an error section renders as unavailable and the others still render", async () => {
  const s = snap({ active: { error: "RuntimeError: bad active" }, health: { ...snap().health, stewards: { error: "KeyError: x" } } });
  const t = setup();
  t.script.push(ok(s, GEN + 5000));
  t.app.start();
  await settle();
  assert.ok(t.text("h-body").includes("Running items are unavailable"), t.text("h-body"));
  assert.ok(t.text("h-body").includes("Nothing is queued."));
  assert.ok(t.text("h-strip").includes("today $3.50"));
  assert.ok(t.text("reason").includes("2 sections in error"), t.text("reason"));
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
  at: "build", park_reason: null, attempts: [att(1)], ran: ["spec", "build"], tests_passed: false, ...over });

function flowRow(campaign, over = {}) {
  return { campaign, spec_id: "SPEC-1", label: "SPEC-1", state: "IMPLEMENTING", why: "why " + campaign,
    progress: prog(), ...over };
}

test("item cards and previews on real snapshot output", { skip: !process.env.NW_DASH_FIXTURE }, async () => {
  const s = JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).flow_snapshot;
  const view = HOME.homeView(s);
  const want = [...new Set(["active", "waiting", "conductor_handling"].flatMap((k) => s[k].map((r) => r.campaign)))];
  assert.deepEqual(view.cards.map((c) => c.campaign).sort(), want.sort());
  const t = await homePage(s, 1920);
  for (const c of view.cards) {
    t.app.open(c.key);
    assert.ok(t.text("h-pv").includes(c.title) && t.text("h-pv").includes("Last moves"), c.campaign);
  }
});

const DEF = {
  schema: "nw.flow.v1", id: "default",
  nodes: [{ id: "a", label: "Alpha" }, { id: "b", label: "Beta" }],
  edges: [{ id: "a>b", from: "a", to: "b", kind: "forward" }, { id: "b>a", from: "b", to: "a", kind: "loop" }],
  layout: { compact: { a: [0, 0], b: [1, 0] } },
};

// ---- SPEC-0621: the home page -----------------------------------------------------------

const row = (campaign, over = {}) => ({ campaign, label: `L-${campaign}`, spec_id: `L-${campaign}`,
  state: "PARKED", cost_usd: 2, cap_usd: 10, ...over });
const totals = (over = {}, by = {}) => ({ ready: 0, blocked: 0, spend_today_usd: 0,
  finished_by_state: { MERGED: 0, HANDED_OFF: 0, ABANDONED: 0, ...by }, ...over });
const home = (over = {}) => snap({ active: [], waiting: [], conductor_handling: [], delivered: [],
  totals: totals(), ...over });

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
  // SPEC-0672: each says what the mockup says of a step that did not run
  for (const [id, label, line] of [["spec_review", "Spec review", /No spec review is recorded|accepted before this campaign/],
    ["gate_triage", "Gate triage", /Runs when a gate fails/],
    ["review_triage", "Review triage", /The triager sorts small findings|Decides which review findings/],
    ["divergence", "Divergence", /Steps in when fix rounds keep raising new (problems|findings)/]]) {
    for (const open of [(b) => b.click(), (b) => b.key("Enter")]) {
      assert.ok(runBox(t, id).classList.contains("is-off"), id);
      open(runBox(t, id));
      assert.equal(t.app.drill().sel, id);
      assert.match(paneText(t), line);
      assert.ok(paneText(t).includes(label), paneText(t));
      runBox(t, id).click();                                // again: the list
      assert.equal(opened(t), null);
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
  assert.deepEqual(roundsOf(t).map((b) => b.textContent), ["↩ 1", "↩ 2", "3"]);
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
  assert.ok(line.includes(d.state.label) && line.includes(d.state.state.charAt(0) + d.state.state.slice(1).toLowerCase().replace(/_/g, " ")), line);
  const more = () => (opened(t) ? paneText(t) : "");
  const gaps = () => byKey(t, "drill-ident", "ident-gaps");
  gaps().click();
  assert.ok(more().includes("ledger incomplete: one line unreadable"), more());
  // SPEC-0672: the time and the cost have the mockup's previews, not a title
  for (const [name, said] of [["ident-time", "Where the time went"], ["ident-cost", "$"]]) {
    identOf(t, name).fire("mouseenter");
    assert.ok(t.doc.getElementById("drill-tip").textContent.includes(said), name);
    identOf(t, name).fire("mouseleave");
  }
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
const LANES = require(path.join(STATIC, "lanes.js"));
const roadDocs = () => JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).roadmap;
const settled = async (t) => { for (let i = 0; i < 4; i += 1) { await settle(); await t.app.idle(); } };
const roadCalls = (t) => t.calls.filter((c) => c.url.startsWith("/api/roadmap"));
const inId = (t, id) => t.doc.getElementById(id);
const roadList = (t) => inId(t, "road-list");
const roadBlocks = (t) => byClass(roadList(t), "road-block");
/* the last of a block's numbers: the spec's, in every block these tests ask for by id */
const lastNo = (b) => byClass(b, "road-id")[0].textContent.split(" / ").pop();
const roadRow = (t, id) => roadBlocks(t).find((r) => lastNo(r) === id);
const roadMsg = (t) => inId(t, "road-msg").textContent;
const words = (node, cls) => byClass(node, cls).map((e) => e.textContent);
const lanesOf = (t) => byClass(roadList(t), "road-lane");
const roadCards = (t) => byClass(roadList(t), "road-card");
const namesOf = (t) => byClass(roadList(t), "road-name");
const panelOf = (t) => byClass(roadList(t), "road-panel")[0];
const idsIn = (node) => byClass(node, "road-block").map(lastNo);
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
/* rows only, as when the map could not be built: every block and epic comes from them */
const mkDoc = (t, ...sections) => ({ ...t.docs.doc, map: undefined, projects: undefined,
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
    return resp(200, snap({ rev: t.rev, ...t.over }), { etag: `"${t.rev}"`, date: httpDate(GEN) });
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
  const doc = t.docs.doc, rows = flatRows(doc.sections.flatMap((s) => s.rows));
  const named = new Set(doc.map.items.map((i) => i.row));
  const extra = rows.filter((r) => r.kind !== "epic" && !named.has(r.key));
  assert.equal(roadBlocks(t).length, doc.map.items.length + extra.length);
  assert.equal(namesOf(t).length + roadCards(t).length >= doc.map.epics.length, true);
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
  /* C is quiet, so its epic has no lane: No dependencies, and a card for E2 */
  const [e1, quiet, closing, other] = lanesOf(t);
  assert.equal(lanesOf(t).length, 4);
  assert.deepEqual([idsIn(e1), idsIn(quiet).sort(), idsIn(other)], [["A", "B"], ["C", "L", "P"], ["O"]]);
  assert.deepEqual(words(roadRow(t, "C"), "road-epic"), ["Epic name E2, 0 of 1"]);
  assert.deepEqual(words(e1, "road-name"), ["Epic E1 name E1 "]);
  assert.deepEqual(words(e1, "road-count"), ["2 of 5 finished"]);
  assert.deepEqual(words(e1, "road-rest"), ["2 started, 1 not started"]);
  assert.equal(byClass(e1, "road-bar")[0].attrs["aria-label"], "2 finished, 2 started, 1 not started");
  assert.equal(byClass(e1, "road-bar")[0].attrs.role, "img");
  assert.deepEqual(byClass(e1, "road-bar")[0].children.map((c) => String(c.classList)),
                   ["is-finished", "is-finished", "is-started", "is-started", "is-rest"]);
  assert.equal(byClass(e1, "road-also")[0].textContent, "Also waits for name E2");
  assert.ok(quiet.textContent.includes("No dependencies"));
  assert.ok(closing.textContent.includes("Epics to close"));
  assert.deepEqual(words(roadList(t), "road-group-head").map((x) => x.trim()),
    ["Meta-Tools nothing running", "other nothing running"]);
  assert.deepEqual(roadCards(t).map((c) => [words(c, "road-title")[0], words(c, "road-words-card")[0]]), [
    ["name E4", "1 of 1 finished"], ["name E2", "0 of 1 finished"],
    ["name E3", "0 of 1 finished. Waits for name E4 to close"],
    ["name E5", "No parts yet"]]);
  assert.equal(byClass(closing, "road-counts")[0].textContent, "1 epic ready, 1 waiting, 2 not ready");
  assert.equal(one(roadList(t), "road-first").textContent.split(". ")[0],
    "5 items have nothing in their way, 1 is waiting, 1 epic is ready to close");
  assert.match(one(roadList(t), "road-first").textContent, /free slots?\.$/);
  assert.match(byClass(roadList(t), "road-last")[0].textContent, /finished \u00b7 open ideas: /);
  const uncounted = mkDoc(t, ["can_start", [epic("E1")]]);      /* SPEC-0861: no index, no 0 */
  await redraw(t, { ...uncounted, summary: { ...uncounted.summary, finished: null } });
  assert.match(byClass(roadList(t), "road-last")[0].textContent, /^unknown finished \u00b7 open ideas: /);

  await redraw(t, mkDoc(t, ["open_projects", [epic("E1"), mkRow(t, "A", { ...of("E1"), needs: ["Z"] })]]));
  assert.equal(lanesOf(t).length, 1);
  assert.deepEqual(idsIn(lanesOf(t)[0]), ["A"]);

  /* SPEC-0639: zero groups are left out, the project count never */
  const closingCount = () => byClass(lanesOf(t).at(-1), "road-counts")[0].textContent;
  const done = { parts: { finished: 1, rejected: 0, total: 1, closable: true } };
  await redraw(t, mkDoc(t, ["to_close", [epic("E1", done), epic("E2", done)]]));
  assert.equal(closingCount(), "2 epics ready");
  await redraw(t, mkDoc(t, ["open_projects", [epic("E1", { parts: null })]]));
  assert.equal(closingCount(), "0 epics ready, 1 not ready");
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
    mkRow(t, "A", { parent: { id: "E1", title: "E1" }, needs: ["Z"] }),
    epic("E2", { finished: 1, rejected: 2, total: 3, closable: true }, { finished: 1, total: 1, rejected: 2 }),
    epic("E3", { rejected: 2, total: 2 }, { rejected: 2 }),
    /* equal numbers are not enough: only the document says an epic may be closed */
    epic("E4", { finished: 1, total: 1 }, { finished: 1, total: 1 }),
    epic("E5", { rejected: 1, total: 2 }, { not_started: 1, total: 1, rejected: 1 }),
    { ...epic("E6", { total: 1 }, { not_started: 1, total: 1 }), parent: { id: "E5", title: "E5" } }]]));
  const [project, closing] = lanesOf(t);
  assert.deepEqual(words(project, "road-count"), ["1 of 2 finished, 1 dropped"]);
  const card = (id) => roadCards(t).find((c) => words(c, "road-title")[0] === `name ${id}`);
  assert.deepEqual(["E2", "E3", "E4"].map((id) => words(card(id), "road-words-card")[0]),
    ["1 of 1 finished, 2 rejected", "All parts rejected", "1 of 1 finished"]);
  assert.deepEqual(["E2", "E3", "E4"].map((id) => card(id).classList.contains("is-go")),
    [true, false, false]);
  assert.equal(words(card("E5"), "road-words-card")[0],
    "0 of 1 finished, 1 rejected. Waits for name E6 to close");
  assert.equal(byClass(closing, "road-counts")[0].textContent, "1 epic ready, 1 waiting, 3 not ready");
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
    [{ section: "stopped" }, "Stopped earlier"],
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
      note: "campaign merged", action: { kind: "close", requested_at: "2026-12-23T10:00:00+00:00" } }),
    mkRow(t, "K", { project: "other" }),
    ...ids.map((id) => mkRow(t, id, { project: "other", needs: ["K"] }))]]));
  const a = roadRow(t, "A");
  assert.deepEqual(words(a, "road-mark"), ["queued", "In a cycle with 0003", "parked: budget_cap",
    "held by human: wait", "blocked: a; b", "ticked, not closed", "1/3 parts finished, 1 rejected",
    "close requested", "campaign merged"]);
  assert.deepEqual(words(a, "road-holds"), []);
  const k = roadRow(t, "K");
  assert.deepEqual(words(k, "road-holds"), ["Holds up 7"]);
  assert.ok(k.classList.contains("is-blocker"));
  assert.ok(byClass(roadList(t), "road-lines").some((l) => l.children.every((p) => p.classList.contains("is-heavy"))));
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
    .map(lastNo).sort(), ["A", "B", "C"]);
  assert.ok(t.doc.activeElement === b, "a pointer click leaves the focus");
  const lit = () => byClass(roadList(t), "road-lines").flatMap((s) => s.children)
    .map((path) => path.classList.contains("is-lit"));
  assert.deepEqual([lit().length, lit().filter(Boolean).length], [6, 4]);   // a line and its arrow
  const text = panelOf(t).textContent;
  for (const part of ["idea not recorded / B Not started", "title B", "Status: accepted", "Waits for A first",
    "Holds up idea not recorded / C", "Part of: E Epic", "Close"]) assert.ok(text.includes(part), `${part}: ${text}`);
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
  assert.deepEqual(byClass(b, "road-wait").map((e) => [e.classList.contains("is-narrow"), e.textContent]),
    [[true, "Waits for idea not recorded / A"], [false, "Waits for SPEC-0009 (not on the map)"]]);
  const lane = lanesOf(t)[0];
  const fold = byClass(lane, "road-fold")[0];
  assert.deepEqual([fold.tag, fold.textContent, fold.attrs["aria-expanded"]], ["button", "Show", "false"]);
  fold.click();
  assert.deepEqual([fold.textContent, fold.attrs["aria-expanded"]], ["Hide", "true"]);
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "C", { needs: ["A"] })]]));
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

/* a graph's cells where the stylesheet puts them: 200 px a column, a band every `per` columns */
const bandBox = (per) => (e) => {
  const rect = (left, top, height) => ({ left, right: left + 100, width: 100, top, bottom: top + height, height });
  const at = (col) => {
    const i = byClass(col.parentNode, "road-col").indexOf(col);
    return { x: (i % per) * 200, y: Math.floor(i / per) * 500 };
  };
  if (e.classList.contains("road-col")) {
    const p = at(e);
    return rect(p.x, p.y, e.children.length * 100);
  }
  if (!e.parentNode || !e.parentNode.classList.contains("road-col")) return null;
  const p = at(e.parentNode), y = p.y + e.parentNode.children.indexOf(e) * 100;
  return rect(p.x, y, e.classList.contains("road-gap") ? 6 : 60);
};
/* the points of each drawn line, arrowheads left out */
const linesOf = (graph) => byClass(graph, "road-lines")[0].children.filter((_, i) => i % 2 === 0)
  .map((p) => p.attrs.d.match(/-?[\d.]+ -?[\d.]+/g).map((s) => s.split(" ").map(Number)));
const chainRows = (t, ids, extra = {}) =>
  ids.map((id, i) => mkRow(t, id, { needs: (i ? [ids[i - 1]] : []).concat(extra[id] || []) }));

test("roadmap: SPEC-0691 AC4 AC7 a chain of nine wraps, and every line is drawn around the blocks", ROAD_SKIP, async () => {
  const t = await openRoad();
  t.doc.layout = bandBox(5);
  const nine = "ABCDEFGHI".split("");
  await redraw(t, mkDoc(t, ["can_start", chainRows(t, nine)]));
  let graph = byClass(roadList(t), "road-graph")[0];
  assert.ok(graph.classList.contains("is-wrapped"));
  assert.equal(byClass(graph, "road-col").length, 9);
  assert.equal(linesOf(graph).length, 8);
  const over = linesOf(graph)[4];                          // E, column five, to F, column six
  const [start, end] = [over[0], over.at(-1)];
  assert.ok(start[0] === 900 && end[0] === -2, JSON.stringify(over));
  const xs = over.map((p) => p[0]), ys = over.map((p) => p[1]);
  assert.ok(Math.max(...xs) > 900, "right of the fifth column");
  assert.ok(Math.min(...xs) < 0, "left of the sixth");
  const middle = over.filter((p) => p[1] > 60 && p[1] < 500);
  assert.equal(middle.length, 2, ys.join());              // the run between the two bands
  assert.ok(middle[0][1] === middle[1][1] && middle[0][0] > 900 && middle[1][0] < 0, JSON.stringify(over));
  assert.ok(linesOf(graph).filter((l) => l.length === 4).length === 7, "the others are drawn as before");

  /* two sources wrap at one boundary (E, and X in column one through a long line over it) */
  const rows = chainRows(t, nine, { G: ["X"] }).concat(mkRow(t, "X"));
  await redraw(t, mkDoc(t, ["can_start", rows]));
  graph = byClass(roadList(t), "road-graph")[0];
  assert.equal(byClass(graph, "road-gap").length, 5);      // X to G passes columns two to six
  const drawn = linesOf(graph);
  assert.equal(drawn.length, 9);
  const turns = drawn.filter((l) => l.some((p) => p[0] < 0 && p[1] > 60 && p[1] < 500));
  assert.equal(turns.length, 2);
  const margin = (l) => Math.min(...l.map((p) => p[0]));
  const middleOf = (l) => l.find((p) => p[0] === margin(l) && p[1] > 60 && p[1] < 500)[1];
  assert.notEqual(margin(turns[0]), margin(turns[1]), "one track each on the left");
  assert.notEqual(middleOf(turns[0]), middleOf(turns[1]), "and between the bands");
  assert.notEqual(Math.max(...turns[0].map((p) => p[0])), Math.max(...turns[1].map((p) => p[0])));
  for (const l of drawn) {                                 // nothing runs behind a block
    for (const block of roadBlocks(t)) {
      const r = bandBox(5)(block);
      for (let i = 1; i < l.length; i += 1) {
        const [[x1, y1], [x2, y2]] = [l[i - 1], l[i]];
        if (x1 !== x2 && y1 !== y2) continue;              // the curves and first points
        assert.ok(!(Math.max(x1, x2) > r.left && Math.min(x1, x2) < r.right &&
                    Math.max(y1, y2) > r.top && Math.min(y1, y2) < r.bottom), `${l[i - 1]} to ${l[i]}`);
      }
    }
  }

  /* a transitive wait has no line of its own; five columns do not wrap, and the class goes */
  await redraw(t, mkDoc(t, ["can_start", chainRows(t, nine, { G: ["A"] })]));
  assert.equal(linesOf(byClass(roadList(t), "road-graph")[0]).length, 8);
  await redraw(t, mkDoc(t, ["can_start", chainRows(t, nine.slice(0, 5))]));
  graph = byClass(roadList(t), "road-graph")[0];
  assert.ok(!graph.classList.contains("is-wrapped") && graph.classList.contains("road-graph"));
  assert.ok(linesOf(graph).every((l) => l.length === 4));
});

test("roadmap: SPEC-0691 AC4 a long line goes around at every band boundary it passes", ROAD_SKIP, async () => {
  const t = await openRoad();
  t.doc.layout = bandBox(5);
  const twelve = "ABCDEFGHIJKL".split("");                 // bands: A to E, F to J, K and L
  await redraw(t, mkDoc(t, ["can_start", chainRows(t, twelve, { K: ["X"] }).concat(mkRow(t, "X"))]));
  const graph = byClass(roadList(t), "road-graph")[0];
  assert.equal(byClass(graph, "road-col").length, 12);
  const drawn = linesOf(graph);
  assert.equal(drawn.length, 12);
  /* the leftward runs: from right of a band's last column to left of its first */
  const runs = (l) => l.slice(1).filter((p, i) => p[1] === l[i][1] && l[i][0] > 900 && p[0] < 0).map((p) => p[1]);
  const wrapping = drawn.filter((l) => runs(l).length);
  assert.deepEqual(wrapping.map((l) => runs(l).length).sort(), [1, 1, 2]);   // E to F, J to K, X to K
  const long = wrapping.find((l) => runs(l).length === 2);
  /* the bands end at 200 and 700 and start at 500 and 1000; two tracks, 6 px apart, at each */
  const at = (k) => wrapping.flatMap((l) => runs(l).filter((y) => (y < 500) === (k === 0))).sort((a, b) => a - b);
  assert.deepEqual(at(0), [347, 353]);
  assert.deepEqual(at(1), [847, 853]);
  const x = bandBox(5)(roadRow(t, "X")), k = bandBox(5)(roadRow(t, "K"));
  assert.ok(long[0][0] === x.right && long[0][1] > x.top && long[0][1] < x.bottom, `from X: ${long[0]}`);
  const end = long.at(-1);
  assert.ok(end[0] === k.left - 2 && end[1] > k.top && end[1] < k.bottom, `into K: ${end}`);
});

test("roadmap: SPEC-0691 AC4 one track a source, and many sources stay inside the padding", ROAD_SKIP, async () => {
  const t = await openRoad();
  t.doc.layout = bandBox(5);
  const nine = "ABCDEFGHI".split(""), extra = ["V", "W", "X", "Y", "Z"];
  const rows = chainRows(t, nine, { G: extra }).concat(extra.map((id) => mkRow(t, id)),
                                                      mkRow(t, "M", { needs: ["E"] }));
  await redraw(t, mkDoc(t, ["can_start", rows]));
  const turns = linesOf(byClass(roadList(t), "road-graph")[0]).filter((l) => l.some((p) => p[0] < 0 && p[1] > 60));
  assert.equal(turns.length, 7);                           // E to F, E to M and the five to G
  const left = turns.map((l) => Math.min(...l.map((p) => p[0])));
  const right = turns.map((l) => Math.max(...l.map((p) => p[0])));
  assert.equal(new Set(left).size, 6, `E's two lines share a track: ${left}`);
  assert.equal(new Set(right).size, 6, `${right}`);
  assert.ok(Math.min(...left) >= -28 && Math.max(...right) <= 928, `${left} ${right}`);
});

test("roadmap: SPEC-0691 AC4 line ends on a shared block follow the next or previous point", ROAD_SKIP, async () => {
  const t = await openRoad();
  /* the gap of S to Q is above P and R, while Q is below P and S below R */
  const tops = { S: 500, T: 0, P: 200, R: 300, Q: 400 };
  t.doc.layout = (e) => {
    const gap = e.classList.contains("road-gap");
    if (!gap && !e.classList.contains("road-block")) return null;
    const left = byClass(e.parentNode.parentNode, "road-col").indexOf(e.parentNode) * 200;
    const top = gap ? 100 : tops[lastNo(e)], height = gap ? 6 : 60;
    return { left, right: left + 100, width: 100, top, bottom: top + height, height };
  };
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "S"), mkRow(t, "T"), mkRow(t, "P", { needs: ["S"] }),
    mkRow(t, "R", { needs: ["T"] }), mkRow(t, "Q", { needs: ["S", "R"] })]]));
  const graph = byClass(roadList(t), "road-graph")[0];
  assert.equal(byClass(graph, "road-gap").length, 1);
  const ends = linesOf(graph).map((l) => [l[0], l.at(-1)]);
  const line = (from, to) => ends.find(([a, b]) => Math.abs(a[1] - tops[from] - 30) < 30 &&
                                                   Math.abs(b[1] - tops[to] - 30) < 30);
  assert.equal(line("S", "Q")[0][1], 520, "out of S: toward the gap, above the line to P");
  assert.equal(line("S", "P")[0][1], 540);
  assert.equal(line("S", "Q")[1][1], 420, "into Q: from the gap, above the line from R");
  assert.equal(line("R", "Q")[1][1], 440);
});

test("roadmap: SPEC-0691 AC6 a parked, a queued and a running block in a cycle say so", ROAD_SKIP, async () => {
  const t = await openRoad();
  const states = [["P", "parked", "PARKED"], ["Q", "queued", "QUEUED"], ["R", "running", "IMPLEMENTING"]];
  await redraw(t, mkDoc(t, ...states.map(([id, section, state]) =>
    [section, [mkRow(t, id, { section, state, campaign: `c-${id}`, cycle: ["SPEC-0003"] })]])));
  for (const [id] of states) {
    const b = roadRow(t, id);
    assert.ok(!words(b, "road-state")[0].includes("In a cycle"), id);
    assert.deepEqual(words(b, "road-mark").filter((m) => m.includes("cycle")), ["In a cycle with 0003"], id);
  }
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
  release(resp(200, { ...t.docs.doc, sections: [], projects: [], map: { items: [], epics: [] } },
               { etag: '"e"' }));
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
  const part = (id, epic, over = {}) => mkRow(t, id, { ...partOf(epic), needs: ["Z"], ...over });
  await redraw(t, mkDoc(t, ["can_start", [epicRow(t, "E2"), epicRow(t, "E3"), epicRow(t, "E1"),
    part("A", "E2"), part("B", "E1"), part("C", "E3"), part("D", "E3")]]));
  assert.deepEqual(lanesOf(t).map((l) => words(l, "road-name")[0]), ["Epic E3 name E3 ", "Epic E2 name E2 ", "Epic E1 name E1 "]);
  await redraw(t, mkDoc(t, ["running", [epicRow(t, "E2"), epicRow(t, "E3"),
    part("A", "E2", { section: "running" }), part("B", "E3"), part("C", "E3")]]));
  assert.deepEqual(lanesOf(t).map((l) => words(l, "road-name")[0]), ["Epic E2 name E2 ", "Epic E3 name E3 "], "hottest first");
});

test("roadmap: linked blocks without an epic are lanes, the rest has no dependencies", ROAD_SKIP, async () => {
  const t = await openRoad();
  const cycle = (id, other) => mkRow(t, id, { cycle: [other], needs: [other], section: "blocked" });
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"] }), mkRow(t, "C"),
    cycle("D", "F"), cycle("F", "D"), mkRow(t, "G", { needs: ["F"] }),
    cycle("H", "I"), cycle("I", "H")]]));
  const [first, second, third, quiet] = lanesOf(t);
  assert.deepEqual([first, second, third].map((l) => idsIn(l).sort()), [["D", "F", "G"], ["A", "B"], ["H", "I"]]);
  assert.ok([first, second, third].every((l) => l.textContent.startsWith("No epic")));
  assert.deepEqual(idsIn(byClass(quiet, "road-solo")[0]), ["C"]);
  /* a cycle's member that no line shows is written */
  assert.ok(byClass(roadRow(t, "H"), "road-wait")[0].classList.contains("is-wide"));
});

test("roadmap: a project head has its epic's words, marks and waits", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["blocked", [
    epicRow(t, "E1", { section: "blocked", spec_status: "draft", needs: ["SPEC-0009"], note: "a note" }),
    epicRow(t, "E2"), mkRow(t, "A", { ...partOf("E1"), needs: ["Z"] }),
    mkRow(t, "B", { ...partOf("E2"), needs: ["Z"] })]]));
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
  await redraw(t, mkDoc(t, ["blocked", [mkRow(t, "X"), mkRow(t, "C", { needs: ["X"] }),
    mkRow(t, "B", { key: "other/B", project: "other", needs: ["X"], section: "blocked" })]]));
  const b = roadRow(t, "B");
  assert.deepEqual(words(b, "road-wait"), ["Waits for X (not on the map)"]);
  assert.deepEqual(words(roadRow(t, "X"), "road-holds"), ["Holds up 1"]);      // B is another project's
});

test("roadmap: Holds up counts everything that waits, directly or not", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"], section: "blocked" }),
    mkRow(t, "C", { needs: ["B"], section: "blocked" })]]));
  assert.deepEqual(words(roadRow(t, "A"), "road-holds"), ["Holds up 2"]);
  assert.deepEqual(words(roadRow(t, "B"), "road-holds"), [], "a block that waits is no blocker");
  choose(t, "B");                                                // without a row's frees_ids
  assert.ok(panelOf(t).textContent.includes("Holds up idea not recorded / C"));
  choose(t, "A");
  assert.equal(words(panelOf(t), "road-frees")[0],
    "Holds up idea not recorded / B B; idea not recorded / C C");
});

test("roadmap: a lane box keeps its sideways scroll across a refresh that moves it", ROAD_SKIP, async () => {
  const t = await openRoad();
  const rows = [mkRow(t, "A"), mkRow(t, "B", { needs: ["A"] })];
  await redraw(t, mkDoc(t, ["can_start", rows]));
  const scroll = byClass(roadList(t), "road-scroll")[0];
  scroll.scrollLeft = 120;
  await redraw(t, mkDoc(t, ["can_start", [epicRow(t, "E1"),
    mkRow(t, "C", { ...partOf("E1"), section: "running", needs: ["Z"] }), ...rows]]));
  assert.ok(byClass(lanesOf(t)[1], "road-scroll")[0] === scroll, "the linked lane moved down");
  assert.equal(scroll.scrollLeft, 120);
});

/* ---- SPEC-0690: the page by project, from the real builder's map ---- */
const MT = "Meta-Tools", BW = "boardwright";
const mapped = () => roadDocs().mapped;
async function openMapped(hash = "#/roadmap", doc = mapped()) {
  const t = await openRoad(hash, () => resp(200, doc, { etag: '"m"' }));
  t.full = doc;
  return t;
}
const projectsOf = (t) => byClass(roadList(t), "road-group");
const projectBox = (t, name) => projectsOf(t).find((p) => byClass(p, "pj")[0].textContent === shownName(name));
const blockNo = (t, no) => roadBlocks(t).find((b) => byClass(b, "road-id")[0].textContent.endsWith(no));
const byTitle = (nodes, title) => nodes.find((n) => words(n, "road-title")[0] === title);
const laneWith = (t, no) => lanesOf(t).find((l) => l.contains(blockNo(t, no)));
const shownName = (name) => (name === "not recorded" ? "No project" : name);
const tabs = (t) => byClass(roadList(t), "road-tab");

test("model: every item and row once, the lane rules and the order", ROAD_SKIP, () => {
  const d = mapped(), m = LANES.model(d, null);
  assert.equal(m.blocks.size, d.map.items.length, "every row here is named by an item");
  const seen = [];
  m.views.forEach((v) => {
    v.lanes.forEach((l) => seen.push(...l.ids));
    seen.push(...v.quiet);
  });
  assert.deepEqual(seen.slice().sort(), Array.from(m.blocks.keys()).sort(), "each block in one place");
  assert.deepEqual(m.views.map((v) => v.name), m.projects.map((p) => p.name));
  const bw = m.views.find((v) => v.name === BW), mt = m.views.find((v) => v.name === MT);
  const lane = (v, key) => v.lanes.find((l) => l.ids.includes(key));
  /* an item of no epic that waits on an epic's item is in its lane */
  const epicLane = lane(bw, `${BW}/BOARDWRIGHT-0002`);
  assert.deepEqual(epicLane.ids.slice().sort(), [1, 2, 3].map((n) => `${BW}/BOARDWRIGHT-000${n}`));
  assert.deepEqual(epicLane.epics.map((e) => e.key), [`${MT}/SPEC-0100`]);
  /* held only by another project: the shared lane, not "No dependencies" */
  const loose = lane(bw, `${BW}/BOARDWRIGHT-0004`);
  assert.deepEqual([loose.epics.length, loose.graph, bw.quiet], [0, null, []]);
  assert.deepEqual(mt.quiet, [`${MT}/SPEC-0130`]);
  assert.equal(m.blocks.get(`${BW}/BOARDWRIGHT-0001`).holds, 5);
  assert.deepEqual(mt.lanes.map((l) => l.ids.length), [3, 2, 1], "by size within one heat");
  const running = JSON.parse(JSON.stringify(d));
  running.map.items.find((i) => i.id === "SPEC-0105").section = "running";
  assert.deepEqual(LANES.model(running, MT).views[0].lanes.map((l) => l.ids.length), [1, 3, 2]);
});

test("model: each epic once in its own project, and in another project's lane head", ROAD_SKIP, () => {
  const d = mapped();
  for (const name of [null, MT, BW, "jerome"]) {
    const m = LANES.model(d, name);
    d.map.epics.filter((e) => name === null || e.project === name).forEach((e) => {
      const v = m.views.find((x) => x.name === e.project);
      const times = v.lanes.filter((l) => l.epics.some((x) => x.key === e.key)).length +
                    v.cards.filter((c) => c.epic.key === e.key).length;
      assert.equal(times, 1, `${e.key} in ${name}`);
    });
  }
  const heads = (name, project) => LANES.model(d, name).views.find((v) => v.name === project).lanes
    .flatMap((l) => l.epics.map((e) => e.key));
  for (const name of [null, BW]) assert.ok(heads(name, BW).includes(`${MT}/SPEC-0100`));
  /* the Breakdown-only idea member heads its project's lane; its own project has the card */
  assert.ok(heads(null, "not recorded").includes(`${MT}/SPEC-0120`));
  assert.ok(LANES.model(d, MT).views[0].cards.some((c) => c.epic.id === "SPEC-0120"));
  /* a project with an epic card and nothing else */
  const last = LANES.model(d, null).projects.at(-1);
  assert.deepEqual([last.name, last.slot, last.items], ["jerome", "none", 0]);
  assert.deepEqual(LANES.model(d, "jerome").views[0].cards.map((c) => c.words), ["No parts yet"]);
  assert.equal(LANES.model(d, "nobody").project, null);
});

test("model: without a map, and a row that no item names", ROAD_SKIP, () => {
  const d = mapped();
  const bare = LANES.model({ ...d, map: undefined, projects: undefined }, null);
  assert.ok(bare.unmapped);
  const flat = flatRows(d.sections.flatMap((s) => s.rows));
  assert.equal(bare.blocks.size, flat.filter((r) => r.kind !== "epic").length);
  assert.ok(bare.projects.every((p) => p.slot === "none"));
  const left = { ...d, map: { ...d.map, items: d.map.items.filter((i) => i.id !== "SPEC-0103") } };
  const b = LANES.model(left, null).blocks.get(`${MT}/SPEC-0103`);
  assert.deepEqual([b.needs, b.spec_id, b.idea_id], [["SPEC-0101"], "SPEC-0103", "not recorded"]);
});

test("roadmap: headings, tags, numbers, written waits, the cross-project link and blockers",
     ROAD_SKIP, async () => {
  const t = await openMapped();
  const head = (name) => byClass(projectBox(t, name), "road-group-head")[0];
  assert.equal(head(MT).textContent.trim(), "Meta-Tools nothing running");
  assert.equal(String(byClass(head(MT), "pj")[0].classList), "pj pj-s1");
  assert.equal(String(byClass(head("jerome"), "pj")[0].classList), "pj pj-none");
  /* no tag on a block; another project's epic keeps its tag in a lane head */
  assert.ok(roadBlocks(t).every((b) => !byClass(b, "pj").length));
  assert.deepEqual(byClass(projectBox(t, BW), "road-name").map((n) => words(n, "pj")), [[MT]]);
  const across = blockNo(t, "SPEC-0101");
  assert.deepEqual(words(across, "road-id"), ["idea not recorded / SPEC-0101"]);
  assert.deepEqual(words(across, "road-no"), ["idea not recorded", "SPEC-0101"]);
  assert.deepEqual(words(across, "road-holds"), [], "it waits, so it is no blocker");
  assert.ok(!across.classList.contains("is-go"));
  const cross = byClass(projectBox(t, MT), "road-cross")
    .find((c) => c.textContent.includes("BOARDWRIGHT-0001"));
  assert.ok(cross.parentNode.contains(across) && !across.contains(cross), "beside the button");
  assert.deepEqual([cross.tag, words(cross, "pj")], ["button", [BW]]);
  const blocker = blockNo(t, "BOARDWRIGHT-0001");
  assert.deepEqual(words(blocker, "road-holds"), ["Holds up 5"]);
  assert.ok(blocker.classList.contains("is-blocker"));
  assert.deepEqual(words(blocker, "road-epic"), ["epic not recorded"]);
  assert.deepEqual(words(blockNo(t, "SPEC-0103"), "road-wait"),
    ["Waits for idea not recorded / SPEC-0101"]);
  assert.ok(byClass(blockNo(t, "SPEC-0103"), "road-wait")[0].classList.contains("is-narrow"));
  assert.ok(blockNo(t, "IDEA-2011 / no spec yet").classList.contains("is-idea"));
  assert.ok(!blockNo(t, "IDEA-2011 / no spec yet").classList.contains("is-go"));
  assert.match(one(roadList(t), "road-first").textContent,
    /^\d+ items have nothing in their way, \d+ are waiting, 0 epics are ready to close\. /);

  await t.go("#/roadmap/boardwright");
  assert.deepEqual(projectsOf(t).length, 1);
  assert.deepEqual(byClass(roadList(t), "road-name").map((n) => words(n, "pj")), [[MT]]);
});

test("roadmap: a row that misses a remote wait is not green and does not read Can start",
     ROAD_SKIP, async () => {
  const doc = mapped();
  const row = flatRows(doc.sections.flatMap((s) => s.rows)).find((r) => r.id === "SPEC-0101");
  Object.assign(row, { needs: [], section: "can_start", started: false });
  const t = await openMapped("#/roadmap", doc);
  const b = blockNo(t, "SPEC-0101");
  assert.deepEqual(words(b, "road-state"), ["Not started"]);
  assert.ok(!b.classList.contains("is-go"));
  b.click();
  assert.match(panelOf(t).textContent, /Waits for boardwright idea not recorded \/ BOARDWRIGHT-0001/);
  Object.assign(row, { section: "stopped" });
  const u = await openMapped("#/roadmap", doc);
  assert.ok(!blockNo(u, "SPEC-0101").classList.contains("is-go"));
});

test("roadmap: the panel with and without a row, for blocks, epics and cards", ROAD_SKIP, async () => {
  const t = await openMapped();
  const chain = blockNo(t, "BOARDWRIGHT-0001");                  // no row
  chain.click();
  let text = panelOf(t).textContent;
  for (const part of [BW, "Board base", "Can start", "Nothing in its way"]) assert.ok(text.includes(part), text);
  const holds = words(panelOf(t), "road-frees")[0];
  assert.equal(holds.split(";").length, 5, holds);
  assert.ok(holds.includes("Meta-Tools idea not recorded / SPEC-0101"), "tagged, and transitive");
  assert.ok(!byClass(panelOf(t), "camp").length);
  blockNo(t, "SPEC-0103").click();                               // a row, equal waits
  text = panelOf(t).textContent;
  assert.ok(text.includes("Status: accepted") && text.includes("Waits for 0101 "), text);
  assert.equal(words(panelOf(t), "road-frees")[0], "Holds up idea not recorded / SPEC-0104 Last");
  blockNo(t, "SPEC-0101").click();                               // a row whose waits differ: the item's
  assert.ok(panelOf(t).textContent.includes("Waits for boardwright idea not recorded / BOARDWRIGHT-0001"));
  assert.equal(words(panelOf(t), "road-frees")[0].split(";").length, 2, "Holds up 2: a three-item chain");

  const card = byTitle(roadCards(t), "Board epic");              // an epic with no row
  card.click();
  text = panelOf(t).textContent;
  for (const part of ["BOARDWRIGHT-0005", "Board epic", "No parts yet", BW]) assert.ok(text.includes(part), text);
  assert.equal(byClass(panelOf(t), "road-act")[0].children.length, 0);
  const shared = byTitle(roadCards(t), "Shared epic");           // a card and a head, with a row
  assert.equal(words(shared, "road-words-card")[0], "No parts yet", "a row's card uses the row's counts");
  const named = byTitle(namesOf(t), "Shared epic");
  named.click();
  assert.deepEqual([shared.attrs["aria-pressed"], named.attrs["aria-pressed"]], ["true", "true"]);
  assert.ok(panelOf(t).textContent.includes("Status: accepted"));
});

test("roadmap: a wait between two epics is an arrow, and their buttons share one panel",
     ROAD_SKIP, async () => {
  const t = await openMapped();
  const block = blockNo(t, "SPEC-0110"), name = byTitle(namesOf(t), "First epic");
  const lane = laneWith(t, "SPEC-0110");
  assert.ok(lane.contains(blockNo(t, "SPEC-0111")) && lane.contains(name));
  assert.equal(byClass(lane, "road-lines")[0].children.length, 2, "a line and its arrow");
  name.focus();
  name.click();
  assert.deepEqual([block.attrs["aria-pressed"], name.attrs["aria-pressed"]], ["true", "true"]);
  assert.equal(byClass(roadList(t), "road-panel").length, 1);
  assert.equal(byClass(roadList(t), "road-act").length, 1);
  assert.ok(panelOf(t).textContent.includes("Holds up "), "the block's lines");
  byClass(panelOf(t), "road-close")[0].click();
  assert.ok(t.doc.activeElement === name, "focus on the activated button");
  name.click();
  block.click();                                                 // either closes it
  assert.ok(!panelOf(t));
});

test("roadmap: the route picks the project, without a fetch", ROAD_SKIP, async () => {
  const t = await openMapped("#/roadmap/boardwright");           // set before the first load
  assert.equal(projectsOf(t).length, 1);
  const n = roadCalls(t).length;
  const current = () => tabs(t).filter((a) => a.attrs["aria-current"] === "page").map((a) => a.textContent.trim());
  assert.deepEqual(tabs(t).map((a) => a.textContent.trim()),
    ["All projects", MT, BW, "No project", "jerome"]);
  assert.deepEqual(current(), [BW]);
  tabs(t)[4].click();
  assert.equal(t.location.hash, "#/roadmap/jerome");
  await t.go(t.location.hash);
  assert.deepEqual([projectsOf(t).length, roadCards(t).length, current()], [1, 1, ["jerome"]]);
  const pick = byClass(roadList(t), "road-pick")[0];
  assert.equal(pick.tag, "select");
  pick.value = "not recorded";
  pick.fire("change");
  assert.equal(t.location.hash, "#/roadmap/not%20recorded");
  for (const hash of ["#/roadmap/nobody", "#/roadmap/%E0%A4%A", "#/roadmap"]) {
    await t.go(hash);
    assert.equal(projectsOf(t).length, 4, hash);
    assert.deepEqual(current(), ["All projects"]);
  }
  blockNo(t, "SPEC-0130").click();
  await t.go("#/roadmap/Meta-Tools");
  assert.ok(!panelOf(t), "a route change clears the selection");
  byClass(roadList(t), "road-cross").find((c) => c.textContent.includes("BOARDWRIGHT-0004")).click();
  await t.go(t.location.hash);
  const target = blockNo(t, "BOARDWRIGHT-0004");
  assert.equal(t.location.hash, "#/roadmap/boardwright");
  assert.equal(target.attrs["aria-pressed"], "true");
  assert.ok(t.doc.activeElement === target && panelOf(t), "selected and focused");
  assert.ok(laneWith(t, "BOARDWRIGHT-0004").classList.contains("is-open"), "a folded lane is opened");
  assert.equal(roadCalls(t).length, n, "no fetch");
});

test("roadmap: a document without a map says what is missing", ROAD_SKIP, async () => {
  const t = await openMapped("#/roadmap", { ...mapped(), map: undefined, projects: undefined });
  assert.equal(roadMsg(t),
    "Some projects, waits and counts are missing: the project map could not be built.");
  assert.ok(blockNo(t, "SPEC-0130"));
});

/* a browser gives every block a box, so the reading position has an anchor during an action */
function onScreenBoxes(t) {
  t.doc.innerHeight = 600;
  t.doc.layout = (e) => {
    if (e === inId(t, "topbar")) return { top: 0, bottom: 50 };
    const i = roadBlocks(t).indexOf(e);
    return i < 0 ? null : { top: 50 + i * 50 - t.doc.scrollY, bottom: 100 + i * 50 - t.doc.scrollY };
  };
}

test("roadmap actions: plan, Cancel and Confirm work with a block on the screen", ROAD_SKIP, async () => {
  const t = await actRoad();
  onScreenBoxes(t);
  await press(t, "A", "Add to queue");
  assert.equal(posts(t)[0].url, "/api/roadmap/A/plan");
  assert.ok(actText(t, "A").includes(PLAN.summary));
  await press(t, "A", "Cancel");
  assert.deepEqual(actButtons(t, "A").map((b) => b.textContent), ["Add to queue"]);
  await press(t, "A", "Add to queue");
  await press(t, "A", "Confirm");
  assert.equal(posts(t)[posts(t).length - 1].url, "/api/roadmap/A/apply");
  assert.ok(actText(t, "A").startsWith("Added to queue as A-20261223-0001"));
});

test("roadmap actions: a project switch during a request keeps its result", ROAD_SKIP, async () => {
  const t = await actRoad((t) => [mkRow(t, "A", ADD), mkRow(t, "O", { project: "other" })]);
  onScreenBoxes(t);
  let release;
  const held = () => new Promise((r) => { release = r; });
  t.reply = held;
  await press(t, "A", "Add to queue");                        // the plan is in flight
  await t.go("#/roadmap/other");
  release(resp(200, PLAN));
  await settled(t);
  await t.go("#/roadmap");
  assert.ok(actText(t, "A").includes(PLAN.summary), "the preview is there");
  t.reply = held;
  await press(t, "A", "Confirm");                             // the apply is in flight
  await t.go("#/roadmap/other");
  await redraw(t, t.body);                                    // a refresh while it is hidden
  await t.go("#/roadmap");
  assert.ok(actButtons(t, "A").every((b) => b.attrs["aria-disabled"] === "true"), "not offered again");
  await t.go("#/roadmap/other");
  release(resp(200, { summary: "ok", campaign: "A-20261223-0001" }));
  await settled(t);
  await t.go("#/roadmap");
  assert.ok(actText(t, "A").startsWith("Added to queue as A-20261223-0001"));
});

/* ---- SPEC-0690: counts, number words and state words ---- */
test("roadmap: parked, running and queued in the selector, the headings and the first line",
     ROAD_SKIP, async () => {
  const doc = mapped();
  const counts = { [MT]: [2, 1, 3], [BW]: [0, 4, 0], "not recorded": [5, 0, 0], jerome: [0, 0, 0] };
  doc.projects.forEach((p) => { [p.parked, p.running, p.queued] = counts[p.name]; });
  doc.summary = { ...doc.summary, running: 9, queued: 8, slots: { ...doc.summary.slots, free: 7 } };
  const t = await openMapped("#/roadmap", doc);
  const names = [MT, BW, "not recorded", "jerome"];
  const tab = (name) => tabs(t).find((a) => words(a, "road-tab-name")[0] === shownName(name));
  assert.deepEqual(names.map((n) => (tab(n) ? words(tab(n), "road-tab-count") : [])),
    [["2 parked"], [], ["5 parked"], []]);
  assert.deepEqual(byClass(roadList(t), "road-pick")[0].children.map((o) => o.textContent),
    ["All projects", "Meta-Tools, 2 parked, 1 running", "boardwright, 4 running", "No project, 5 parked",
     "jerome"]);
  const heading = (name) => words(projectBox(t, name), "road-group-counts");
  assert.deepEqual(names.map(heading),
    [["1 running, 2 parked, 3 queued"], ["4 running"], ["5 parked"], ["nothing running"]]);
  const first = () => one(roadList(t), "road-first").textContent.split("ready to close. ")[1];
  assert.equal(first(), "9 running, 8 queued, 7 free slots.");
  await t.go("#/roadmap/Meta-Tools");
  assert.equal(first(), "1 running, 3 queued, 7 free slots.");
  await t.go("#/roadmap/boardwright");
  assert.equal(first(), "4 running, nothing queued, 7 free slots.");
});

test("roadmap: the words for missing and conflicting numbers and epics", ROAD_SKIP, async () => {
  const doc = mapped();
  const set = (id, over) => Object.assign(doc.map.items.find((i) => i.id === id), over);
  set("SPEC-0101", { idea_id: "none", spec_id: "conflict" });
  set("SPEC-0103", { idea_id: "conflict", spec_id: "not recorded" });
  set("SPEC-0130", { kind: "campaign", idea_id: "none", spec_id: "none", id: "c-alone" });
  set("BOARDWRIGHT-0001", { epic: "conflict" });
  const t = await openMapped("#/roadmap", doc);
  const all = roadBlocks(t).map((b) => words(b, "road-id")[0]);
  for (const want of ["no idea / spec conflict", "idea conflict / spec not recorded", "c-alone"]) {
    assert.ok(all.includes(want), `${want}: ${all.join("; ")}`);
  }
  assert.deepEqual(words(blockNo(t, "BOARDWRIGHT-0001"), "road-epic"), ["epic conflict"]);
});

test("roadmap: the state words and green of blocks without a row", ROAD_SKIP, async () => {
  const table = [                       // [item, the state words, the colour class]
    [{ section: "parked", state: "PARKED", started: true }, ["Parked"], "is-parked"],
    [{ section: "queued", state: "QUEUED" }, ["Queued"], "is-queued"],
    [{ section: "running", state: "IMPLEMENTING", started: true }, ["Running: implementing"], "is-running"],
    [{ section: "stopped", started: true }, ["Stopped earlier"]],
    [{ section: "can_start" }, ["Can start"], "is-go"],
    [{ section: "can_start", kind: "campaign" }, ["Can start"]],
    [{ section: "needs_acceptance" }, ["Needs acceptance"]],
    [{ section: "idea", kind: "idea" }, ["Idea"], "is-idea"],
    [{ section: "blocked" }, ["Not started"]],
    [{ section: "blocked", started: true }, ["Started, nobody on it"]],
    [{ section: "unattended", started: true }, ["Started, nobody on it"]],
    [{ section: "open_projects" }, []],
    [{ section: "can_start", other_waits: [{ ref: "x", why: "not found" }] }, ["Not started"]],
    [{ section: "can_start", started: true, other_waits: [{ ref: "x", why: "not found" }] },
      ["Started, nobody on it"]],
  ];
  const full = mapped();
  const items = table.map(([over], i) => mapItem(`S${i}`, over));
  const t = await openMapped("#/roadmap", { ...full, sections: [], map: { items, epics: [] } });
  table.forEach(([, want, cls], i) => {
    const b = blockNo(t, `/ S${i}`);
    assert.deepEqual(words(b, "road-state"), want, `S${i}`);
    for (const c of ["is-go", "is-running", "is-parked", "is-queued", "is-idea"]) {
      assert.equal(b.classList.contains(c), c === cls, `S${i} ${c}`);
    }
  });
});

test("roadmap: a waiting draft keeps `needs acceptance` when the row would read Blocked",
     ROAD_SKIP, async () => {
  for (const [started, want] of [[false, "Not started, needs acceptance"],
                                 [true, "Started, nobody on it, needs acceptance"]]) {
    const doc = mapped();
    const row = flatRows(doc.sections.flatMap((s) => s.rows)).find((r) => r.id === "SPEC-0101");
    Object.assign(row, { needs: [], section: "blocked", spec_status: "draft", started });
    const t = await openMapped("#/roadmap", doc);
    assert.deepEqual(words(blockNo(t, "SPEC-0101"), "road-state"), [want]);
  }
});

/* ---- SPEC-0752: waits without campaign ids, and running states as words ---- */
const CID = "IDEA-1790-20261227-4dbf";
const waitingOn = (id) => `waiting on ${id} (after: campaign ${id} is QUEUED)`;
const marksOf = (node) => words(node, "road-mark");
const epicHead = (t) => byClass(lanesOf(t)[0], "road-words")[0];
/* map items, each with the row of its own id when there is one */
const itemsDoc = (t, rows, items, epics = []) => ({ ...mapped(), ideas: [], map: { items, epics },
  sections: mkDoc(t, ["blocked", rows]).sections });
const rowed = (id, over = {}) => mapItem(id, { row: `Meta-Tools/${id}`, ...over });

test("roadmap: SPEC-0752 a block drops the ordinary waits it shows, by any of their names",
     ROAD_SKIP, async () => {
  const t = await openMapped();
  const doc = itemsDoc(t, [mkRow(t, "B", { section: "blocked", needs: ["SPEC-0001"],
    blocked_by: [waitingOn("IDEA-1700-20261227-aaaa"), waitingOn(CID),
      "waiting on IDEA-1800 (after: no campaign queued for IDEA-1800)"] })],
    [mapItem("SPEC-0001", { idea_id: "IDEA-1700" }), rowed("B", { needs: ["SPEC-0001"],
      remote_waits: [{ key: "other/x", project: "other", ref: CID }],
      other_waits: [{ ref: "IDEA-1800", why: "not found" }] })]);
  const u = await openMapped("#/roadmap", doc);
  const b = blockNo(u, "/ B");
  assert.deepEqual(marksOf(b), []);
  assert.ok(!b.textContent.includes("waiting on"), b.textContent);
  b.click();
  assert.deepEqual(marksOf(panelOf(u)), []);
});

test("roadmap: SPEC-0752 a remote wait also counts under its target's id, idea id and spec id",
     ROAD_SKIP, async () => {
  const t = await openMapped();
  const far = mapItem("far", { key: "other/far", project: "other", idea_id: "IDEA-1850", spec_id: "OTHER-0007" });
  const doc = itemsDoc(t, [mkRow(t, "B", { section: "blocked",
    blocked_by: [waitingOn("far"), waitingOn("IDEA-1850-20261227-bbbb"), "waiting on OTHER-0007 (accepted)"] })],
    [far, rowed("B", { remote_waits: [{ key: far.key, project: "other", ref: "OTHER-0009" }] })]);
  const u = await openMapped("#/roadmap", doc);
  const b = blockNo(u, "/ B");
  assert.deepEqual(marksOf(b), []);
  assert.ok(!b.textContent.includes("waiting on"), b.textContent);
  b.click();
  assert.deepEqual(marksOf(panelOf(u)), []);
});

test("roadmap: SPEC-0752 a wait the block does not show is named once by its number", ROAD_SKIP, async () => {
  const t = await openRoad();
  await redraw(t, mkDoc(t, ["blocked", [mkRow(t, "A", { section: "blocked",
    blocked_by: [waitingOn(CID), waitingOn("IDEA-1790-20261227-0000"),
      waitingOn("3M-0001-20261227-4dbf")] })]]));
  assert.deepEqual(marksOf(roadRow(t, "A")), ["Waits for IDEA-1790, 3M-0001"]);
});

test("roadmap: SPEC-0752 a shown wait does not hide another, on the block, head, card and panel",
     ROAD_SKIP, async () => {
  const t = await openRoad();
  const mixed = { section: "blocked", needs: ["SPEC-0001"],
    blocked_by: ["waiting on SPEC-0001 (accepted)", waitingOn(CID),
      `after IDEA-1790: campaign ${CID} abandoned`] };
  const want = ["Waits for IDEA-1790", "blocked: after IDEA-1790: campaign IDEA-1790 abandoned"];
  await redraw(t, mkDoc(t, ["blocked", [
    epicRow(t, "E1", mixed), epicRow(t, "E2", { ...mixed, parts: { finished: 0, rejected: 0, total: 0 } }),
    mkRow(t, "SPEC-0001"), mkRow(t, "A", { ...partOf("E1"), ...mixed })]]));
  const block = roadRow(t, "A"), head = epicHead(t), card = byTitle(roadCards(t), "name E2");
  for (const [name, node] of [["block", block], ["head", head], ["card", card]]) {
    assert.deepEqual(marksOf(node), want, name);
  }
  block.click();
  assert.deepEqual(marksOf(panelOf(t)), want, "panel");
});

test("roadmap: SPEC-0752 a head, a card and a panel without a block drop only the waits in their needs",
     ROAD_SKIP, async () => {
  const t = await openRoad();
  const over = { section: "blocked", needs: ["SPEC-0009"],
    blocked_by: ["waiting on SPEC-0009 (accepted)", waitingOn(CID)] };
  await redraw(t, mkDoc(t, ["blocked", [
    epicRow(t, "E1", over), epicRow(t, "E2", { ...over, parts: { finished: 0, rejected: 0, total: 0 } }),
    mkRow(t, "A", { ...partOf("E1"), needs: ["Z"] })]]));
  const card = byTitle(roadCards(t), "name E2");
  assert.deepEqual(marksOf(epicHead(t)), ["Waits for IDEA-1790"]);
  assert.deepEqual(marksOf(card), ["Waits for IDEA-1790"]);
  card.click();
  assert.deepEqual(marksOf(panelOf(t)), ["Waits for IDEA-1790", "0/0 parts finished"]);
});

test("roadmap: SPEC-0752 a hold line and wait lines show no campaign suffix", ROAD_SKIP, async () => {
  const t = await openMapped();
  const doc = itemsDoc(t, [mkRow(t, "B", { section: "blocked", hold: `held behind ${CID}`,
    park_reason: `after ${CID}`, note: `see ${CID}` })],
    [rowed("B", { remote_waits: [{ key: "other/x", project: "other", ref: "IDEA-1795-20261227-4dbf" }],
      other_waits: [{ ref: CID, why: `campaign ${CID} is gone` }] })]);
  const u = await openMapped("#/roadmap", doc);
  const b = blockNo(u, "/ B");
  assert.deepEqual(marksOf(b), ["parked: after IDEA-1790", "held behind IDEA-1790", "see IDEA-1790"]);
  assert.deepEqual(words(b, "road-wait"), ["Waits for IDEA-1790 (campaign IDEA-1790 is gone)"]);
  assert.deepEqual(words(one(roadList(u), "road-cross"), "road-id"), ["IDEA-1795"]);
  b.fire("mouseenter");
  assert.equal(tipLines(u)[2], "Waits for: other IDEA-1795, IDEA-1790");
  b.click();
  const panel = panelOf(u).textContent;
  assert.ok(panel.includes("Waits for IDEA-1795; IDEA-1790 (campaign IDEA-1790 is gone)"), panel);
  assert.ok(!panel.includes("20261227"), panel);
});

test("roadmap: SPEC-0752 a running state reads as words, with and without a row", ROAD_SKIP, async () => {
  const t = await openMapped();
  const over = { section: "running", state: "SPEC_REVIEW", started: true };
  const doc = itemsDoc(t, [mkRow(t, "R", over)], [rowed("R", over), mapItem("S", over)]);
  const u = await openMapped("#/roadmap", doc);
  for (const no of ["/ R", "/ S"]) {
    assert.deepEqual(words(blockNo(u, no), "road-state"), ["Running: spec review"], no);
  }
});

/* ---- SPEC-0690: epic chains, epic words, empty projects, heat order and line weight ---- */
const mapItem = (id, over = {}) => ({ key: `${MT}/${id}`, project: MT, id, kind: "spec", idea_id: "none",
  spec_id: id, title: id, short_title: id, epic: "none", state: "none", started: false, row: "none",
  needs: [], remote_waits: [], other_waits: [], section: "blocked", ...over });

test("roadmap: selecting an epic block lights its wait chain, by either of its buttons", ROAD_SKIP, async () => {
  const t = await openMapped();
  const lit = () => roadBlocks(t).filter((b) => b.classList.contains("is-lit")).map(lastNo).sort();
  const lines = (no) => byClass(laneWith(t, no), "road-lines")[0].children.map((p) => p.classList.contains("is-lit"));
  for (const button of [blockNo(t, "SPEC-0110"), byTitle(namesOf(t), "First epic")]) {
    button.click();
    assert.ok(roadList(t).classList.contains("is-picking"));
    assert.deepEqual(lit(), ["SPEC-0110", "SPEC-0111"]);
    assert.deepEqual(lines("SPEC-0110"), [true, true]);
    button.click();
    assert.ok(!roadList(t).classList.contains("is-picking"));
  }
  byTitle(roadCards(t), "Board epic").click();                   // an epic that is no block
  assert.ok(!roadList(t).classList.contains("is-picking"));
});

test("roadmap: only a blocker's lines are heavy", ROAD_SKIP, async () => {
  const t = await openMapped();
  const heavy = (no) => byClass(laneWith(t, no), "road-lines")[0].children.map((p) => p.classList.contains("is-heavy"));
  assert.deepEqual(heavy("SPEC-0101"), [false, false, false, false], "both blocks a line leaves wait");
  assert.deepEqual(heavy("SPEC-0110"), [true, true]);
});

test("roadmap: an item of no epic in an epic lane reads `no epic`", ROAD_SKIP, async () => {
  const doc = mapped();
  doc.map.items.filter((i) => i.project === BW && i.epic === "not recorded")
    .forEach((i) => { i.epic = "none"; });
  const t = await openMapped("#/roadmap", doc);
  const after = blockNo(t, "BOARDWRIGHT-0003");                 // it waits on the epic's item
  assert.ok(laneWith(t, "BOARDWRIGHT-0003").contains(blockNo(t, "BOARDWRIGHT-0002")));
  assert.deepEqual(words(after, "road-epic"), ["no epic"]);
  assert.deepEqual(words(blockNo(t, "BOARDWRIGHT-0004"), "road-epic"), [], "its lane has no epic");
});

test("roadmap: a project with no block and no card has no heading, and says so when selected",
     ROAD_SKIP, async () => {
  const doc = mapped();
  doc.projects.push({ name: "ideas-only", slot: 3, parked: 0, running: 0, queued: 0, items: 0, ideas: 2 });
  const t = await openMapped("#/roadmap", doc);
  assert.ok(tabs(t).some((a) => words(a, "road-tab-name")[0] === "ideas-only"), "it is in the selector");
  assert.ok(!projectBox(t, "ideas-only"));
  assert.ok(!roadList(t).textContent.includes("Nothing running or queued."));
  await t.go("#/roadmap/ideas-only");
  assert.equal(projectsOf(t).length, 0);
  assert.ok(roadList(t).textContent.includes("Nothing running or queued."));
});

test("model: lanes and No dependencies go parked, running, queued, then the rest", ROAD_SKIP, () => {
  const pair = (a, b, section) => [mapItem(a, { section }), mapItem(b, { needs: [a] })];
  const items = [
    ...pair("B1", "B2", "blocked"), ...pair("A1", "A2", "blocked"), ...pair("Q1", "Q2", "queued"),
    ...pair("R1", "R2", "running"), ...pair("P1", "P2", "parked"),
    mapItem("q1", { section: "can_start" }), mapItem("q2", { section: "queued" }),
    mapItem("q3", { section: "parked" }), mapItem("q4", { section: "running" }),
    mapItem("q0", { section: "stopped" })];
  const view = LANES.model({ ...mapped(), sections: [], map: { items, epics: [] } }, MT).views[0];
  const id = (key) => key.split("/")[1];
  assert.deepEqual(view.lanes.map((l) => id(l.first)), ["P1", "R1", "Q1", "A1", "B1"],
    "equal heat and size: the first key");
  assert.deepEqual(view.quiet.map(id), ["q3", "q4", "q2", "q0", "q1"]);
});

test("model: an epic's idea is in its lane, else in No dependencies as its own", ROAD_SKIP, () => {
  const epic = (id) => ({ key: `${MT}/${id}`, project: MT, id, title: id, short_title: id,
    finished: 0, started: 0, dropped: 0, total: 2, row: "none" });
  const of = (id) => ({ epic: `${MT}/${id}` });
  const idea = (id, e) => mapItem(id, { kind: "idea", section: "idea", idea_id: id, spec_id: "none", ...of(e) });
  const items = [mapItem("S1", of("E1")), mapItem("S2", { needs: ["S1"], ...of("E1") }), idea("I1", "E1"),
    mapItem("S3", { section: "can_start", ...of("E2") }), idea("I2", "E2")];
  const m = LANES.model({ ...mapped(), sections: [], map: { items, epics: [epic("E1"), epic("E2")] } }, MT);
  const view = m.views[0], keys = (...ids) => ids.map((id) => `${MT}/${id}`);
  assert.deepEqual(view.lanes.map((l) => l.ids.slice().sort()), [keys("I1", "S1", "S2")]);
  assert.deepEqual(view.quiet.slice().sort(), keys("I2", "S3"));
  assert.deepEqual(keys("I1", "I2").map((k) => m.blocks.get(k).own), keys("E1", "E2"));
  assert.deepEqual(view.cards.map((c) => c.epic.id), ["E2"], "the quiet epic keeps its card");
});

/* ---- SPEC-0706: ideas without a spec, folded idea chains, the hover card and the key ---- */

const ideasDoc = () => roadDocs().ideas;
/* every refresh is a 200 with the document the test gave last */
async function openIdeas(hash = "#/roadmap", first = ideasDoc()) {
  let body = first, n = 0;
  const t = await openRoad(hash, () => resp(200, body, { etag: `"i${n}"` }));
  t.refresh = async (next) => { body = next; n += 1; await t.bump(`s${n}`); };
  return t;
}
const groupOf = (t, name) => byClass(projectBox(t, name), "road-ideas")[0];
const groups = (t) => byClass(roadList(t), "road-ideas");
const ideaItems = (g) => byClass(g, "road-idea").filter((i) => !i.classList.contains("is-gap"));
const ideaIds = (g) => ideaItems(g).map((i) => words(i, "road-id")[0]);
const gaps = (g) => byClass(g, "road-idea").filter((i) => i.classList.contains("is-gap"));
const one = (node, cls) => byClass(node, cls)[0];
const isHidden = (node, cls) => one(node, cls).classList.contains("hidden");
const ideaTab = (g, word) => byClass(g, "road-idea-tab").find((b) => b.textContent.startsWith(word));
const step = (g, word) => byClass(g, "road-idea-step").find((b) => b.textContent === word);
const search = (g, text) => { const f = one(g, "road-idea-find"); f.value = text; f.fire("input"); };
const numbered = (from, to) => Array.from({ length: from - to + 1 }, (_, i) => `IDEA-${from - i}`);
const resizeTo = (t, width) => {
  t.env.innerWidth = () => width;
  t.doc.resize();
  t.doc.frames.splice(0).forEach((f) => f());
};

test("model: ideas per project, `bare`, and a document without a map", ROAD_SKIP, () => {
  const d = ideasDoc(), all = LANES.model(d, null);
  const mine = all.views.find((v) => v.name === MT).ideas;
  assert.deepEqual(mine.map((i) => i.id), d.ideas.filter((i) => i.project === MT).map((i) => i.id));
  assert.deepEqual(mine.filter((i) => !i.follow_up).map((i) => i.id),
    [...numbered(3017, 3001), "IDEA-3050", "IDEA-3051"], "newest first");
  assert.ok(!all.blocks.has(`${MT}/IDEA-3001`), "an idea of the group is no block");
  assert.deepEqual(all.bare.map((v) => v.name).sort(), ["quill", "vellum"]);
  assert.deepEqual(all.bare.map((v) => v.name),
    all.projects.map((p) => p.name).filter((n) => n === "quill" || n === "vellum"), "in project order");
  assert.ok(!all.views.some((v) => v.name === "quill"));
  assert.deepEqual([all.clear, all.waiting], [1, 0], "ideas are not counted and add no wait");
  const quill = LANES.model(d, "quill");
  assert.deepEqual([quill.views.map((v) => v.name), quill.bare], [["quill"], []]);
  const only = LANES.model({ ...d, projects: d.projects.filter((p) => p.name !== "quill") }, null);
  assert.ok(only.projects.some((p) => p.name === "quill"), "a project only `ideas` names");
  assert.deepEqual(only.bare.map((v) => v.name).sort(), ["quill", "vellum"]);
  const unmapped = LANES.model({ ...d, map: undefined, projects: undefined }, null);
  assert.deepEqual([unmapped.bare, unmapped.views.flatMap((v) => v.ideas)], [[], []]);
});

test("model: lanes that are only ideas come after the other lanes of their heat", ROAD_SKIP, () => {
  const idea = (id, needs = []) => mapItem(id, { kind: "idea", section: "idea", needs });
  const items = [idea("a"), idea("b", ["a"]), idea("c", ["b"]), mapItem("y"), mapItem("z", { needs: ["y"] })];
  const lanes = LANES.model({ ...mapped(), sections: [], ideas: [], map: { items, epics: [] } }, MT).views[0].lanes;
  assert.deepEqual(lanes.map((l) => [l.ids.length, l.ideas]), [[2, false], [3, true]]);
});

test("roadmap: the idea group, its fold in each view and its head", ROAD_SKIP, async () => {
  const t = await openIdeas();
  const g = () => groupOf(t, MT);
  assert.deepEqual([one(g(), "road-ideas-head").children[0].textContent, words(g(), "road-counts"),
    words(g(), "road-ideas-fold")], ["Ideas without a spec", ["19, no order recorded"], ["Show"]]);
  assert.equal(projectBox(t, MT).children.at(-1), g(), "the last part under the heading");
  assert.equal(byClass(g(), "road-idea").length, 0, "a folded group builds no blocks");
  assert.ok(isHidden(g(), "road-ideas-body"));
  assert.doesNotMatch(roadList(t).textContent, /independent|only ideas/i);
  one(g(), "road-ideas-fold").click();
  assert.equal(ideaItems(g()).length, 15);
  assert.equal(one(g(), "road-ideas-fold").attrs["aria-expanded"], "true");
  await t.go(`#/roadmap/${MT}`);
  assert.equal(one(g(), "road-ideas-fold").textContent, "Hide", "open in a project's view");
  one(g(), "road-ideas-fold").click();
  assert.equal(byClass(g(), "road-idea").length, 0);
  await t.refresh(ideasDoc());
  assert.equal(one(g(), "road-ideas-fold").textContent, "Show", "kept by a refresh");
  await t.go("#/roadmap");
  assert.equal(one(g(), "road-ideas-fold").textContent, "Hide", "the two views keep theirs apart");
});

test("roadmap: the three filters and the search within one", ROAD_SKIP, async () => {
  const t = await openIdeas(`#/roadmap/${MT}`);
  const g = groupOf(t, MT);
  assert.deepEqual(words(g, "road-idea-tab"), ["Ideas 19", "Explored 2", "Review follow-ups 3"]);
  const pressed = () => byClass(g, "road-idea-tab").map((b) => b.attrs["aria-pressed"]);
  assert.deepEqual(pressed(), ["true", "false", "false"]);
  const first = ideaItems(g)[0];
  assert.deepEqual(words(first, "road-title"), ["Noted thought 17"]);
  assert.equal(first.attrs.title, "Noted thought 17. Just noted, last changed [2026-12-17 Tue 10:00]");
  assert.ok(!first.classList.contains("is-explored") && first.tag === "li");
  assert.equal(one(g, "road-idea-find").attrs["aria-label"], `Find an idea in ${MT}`);
  assert.equal(one(g, "road-idea-find").attrs.type, "search");

  ideaTab(g, "Explored").click();
  assert.deepEqual([pressed(), ideaIds(g)], [["false", "true", "false"], ["IDEA-3050", "IDEA-3051"]]);
  assert.ok(ideaItems(g).every((i) => i.classList.contains("is-explored")));
  assert.match(ideaItems(g)[0].attrs.title, /^Looked into gliders\. Explored, last changed /);
  assert.ok(ideasDoc().ideas.some((i) => i.id === "IDEA-3062" && i.explored && i.follow_up),
    "the fixture has an explored follow-up");
  search(g, "tidy");
  assert.deepEqual([ideaIds(g), words(g, "muted").includes("No idea matches.")], [[], true],
    "an explored follow-up is not under Explored, also while searching");
  search(g, "");
  await t.refresh(ideasDoc());
  assert.deepEqual([pressed(), ideaIds(g)], [["false", "true", "false"], ["IDEA-3050", "IDEA-3051"]],
    "the chosen filter survives a refresh");
  ideaTab(g, "Review").click();
  assert.deepEqual(ideaIds(g).sort(), ["IDEA-3060", "IDEA-3061", "IDEA-3062"]);
  assert.deepEqual(ideaItems(g).filter((i) => i.classList.contains("is-explored"))
    .map((i) => words(i, "road-id")[0]), ["IDEA-3062"]);
  search(g, "PART 2");
  assert.deepEqual(ideaIds(g), ["IDEA-3061"]);
  ideaTab(g, "Ideas").click();                                 /* the text stays, the filter turns */
  assert.equal(one(g, "road-idea-grid").classList.contains("hidden"), true);
  assert.deepEqual([ideaIds(g), words(g, "muted").includes("No idea matches.")], [[], true],
    "a follow-up shows under its own filter only");
  search(g, "idea-3050");
  assert.deepEqual(ideaIds(g), ["IDEA-3050"], "by id");
  search(g, "tidy");
  assert.deepEqual(ideaIds(g), []);

  const bare = ideasDoc();
  bare.ideas = bare.ideas.filter((i) => !i.explored && !i.follow_up);
  search(g, "");
  ideaTab(g, "Ideas").click();
  await t.refresh(bare);
  assert.deepEqual(byClass(g, "road-idea-tab").map((b) => !!b.disabled), [false, true, true]);
  const none = ideasDoc();
  none.ideas = none.ideas.filter((i) => i.project !== MT || i.follow_up);
  await t.refresh(none);
  assert.ok(words(g, "muted").includes("No ideas here."));
  assert.equal(ideaTab(g, "Ideas").disabled, false);
});

test("roadmap: 15 ideas a page, 6 on a phone, and what a refresh keeps", ROAD_SKIP, async () => {
  const t = await openIdeas(`#/roadmap/${MT}`);
  const g = groupOf(t, MT), range = () => one(g, "road-idea-foot").children[1].textContent;
  const ends = () => [!!step(g, "Newer").disabled, !!step(g, "Older").disabled];
  assert.deepEqual([ideaIds(g), range(), ends()], [numbered(3017, 3003), "1 to 15 of 19", [true, false]]);
  assert.equal(gaps(g).length, 0);
  step(g, "Older").focus();
  step(g, "Older").click();
  assert.deepEqual([ideaIds(g), range(), ends()],
    [["IDEA-3002", "IDEA-3001", "IDEA-3050", "IDEA-3051"], "16 to 19 of 19", [false, true]]);
  assert.equal(t.doc.activeElement, step(g, "Newer"), "the focus leaves a disabled button");
  assert.equal(gaps(g).length, 11, "a short last page keeps the height");
  assert.ok(gaps(g).every((i) => i.attrs["aria-hidden"] === "true"));

  const find = one(g, "road-idea-find");
  search(g, "thought");
  assert.equal(range(), "1 to 15 of 17", "typing goes to the first page");
  step(g, "Older").click();
  find.focus();
  await t.refresh(ideasDoc());
  assert.equal(one(groupOf(t, MT), "road-idea-find"), find, "the same node");
  assert.deepEqual([find.value, range(), t.doc.activeElement === find],
    ["thought", "16 to 17 of 17", true]);

  resizeTo(t, 390);
  assert.equal(ideaItems(g).length + gaps(g).length, 6);
  assert.equal(range(), "7 to 12 of 17", "the page number stays");
  step(g, "Older").click();
  assert.deepEqual([range(), ideaIds(g).length, gaps(g).length], ["13 to 17 of 17", 5, 1]);
  ideaTab(g, "Ideas").click();
  assert.equal(range(), "1 to 6 of 17", "changing the filter goes to the first page");
  search(g, "");
  for (let i = 0; i < 3; i += 1) step(g, "Older").click();
  assert.deepEqual([range(), ideaIds(g)], ["19 to 19 of 19", ["IDEA-3051"]], "every idea is reached");
  resizeTo(t, 1440);
  assert.equal(range(), "16 to 19 of 19", "the page is clamped to what there is");

  const fewer = ideasDoc();
  fewer.ideas = fewer.ideas.filter((i) => i.project !== MT || i.id <= "IDEA-3003");
  await t.refresh(fewer);
  assert.deepEqual(ideaIds(g), ["IDEA-3003", "IDEA-3002", "IDEA-3001"]);
  assert.ok(isHidden(g, "road-idea-foot") && !gaps(g).length, "one page has no buttons");
});

test("roadmap: the projects with nothing but ideas share one line", ROAD_SKIP, async () => {
  const t = await openIdeas();
  const bare = one(roadList(t), "road-bare");
  assert.equal(bare.children[0].textContent, "Nothing running or queued");
  const entry = (name) => byClass(bare, "road-bare-project")
    .find((x) => words(x, "pj")[0] === name);
  assert.equal(entry("quill").children[1].textContent, "2 ideas");
  assert.equal(entry("vellum").children[1].textContent, "1 follow-up");
  const kids = roadList(t).children;
  assert.equal(kids[kids.indexOf(bare) - 1].classList.contains("road-group"), true, "after the last project");
  assert.ok(!projectBox(t, "quill"));
  const tagButton = one(entry("quill"), "road-bare-tag");
  assert.equal(tagButton.tag, "button");
  tagButton.click();
  assert.equal(t.location.hash, "#/roadmap/quill");
  await t.go(t.location.hash);
  assert.deepEqual(words(projectBox(t, "quill"), "road-group-counts"), ["nothing running"]);
  assert.ok(words(projectBox(t, "quill"), "muted").includes("Nothing running or queued."));
  assert.equal(ideaItems(groupOf(t, "quill")).length, 2, "the group is open");
  assert.ok(!byClass(roadList(t), "road-bare").length);

  const only = ideasDoc();
  only.sections = [];
  only.map = { items: [], epics: [] };
  only.ideas = only.ideas.filter((i) => i.project === "quill").slice(1);
  await t.go("#/roadmap");
  await t.refresh(only);
  assert.equal(one(roadList(t), "road-bare-project").children[1].textContent, "1 idea");
  assert.ok(!roadList(t).textContent.includes("No unfinished work."));
  await t.refresh({ ...only, ideas: [] });
  assert.ok(roadList(t).textContent.includes("No unfinished work."));
  assert.ok(!byClass(roadList(t), "road-bare").length && !groups(t).length);
});

test("roadmap: idea chains are drawn in All projects and in their own", ROAD_SKIP, async () => {
  const t = await openIdeas();
  for (const hash of ["#/roadmap", `#/roadmap/${MT}`]) {
    await t.go(hash);
    const box = projectBox(t, MT), ideas = byClass(box, "road-block").filter((b) => lastNo(b) === "no spec yet");
    assert.equal(ideas.length, 5, hash);
    assert.ok(byClass(box, "road-lines").some((l) => l.children.length > 0), hash);
  }
});

test("roadmap: the selector is above the first line, a button per project in its color", ROAD_SKIP, async () => {
  const t = await openIdeas();
  assert.ok(roadList(t).children[0].classList.contains("road-nav"));
  assert.ok(roadList(t).children[1].classList.contains("road-first"));
  const tab = (name) => tabs(t).find((a) => words(a, "road-tab-name")[0] === name);
  assert.ok(tab(MT).classList.contains("is-s1") && !tab(MT).classList.contains("is-quiet"));
  assert.ok(tab("quill").classList.contains("is-plain") && tab("quill").classList.contains("is-quiet"));
});

test("roadmap: Epics to close is folded until shown", ROAD_SKIP, async () => {
  const t = await openMapped("#/roadmap");
  const lane = () => byClass(roadList(t), "is-closing")[0];
  assert.ok(lane().textContent.includes("Epics to close") && !lane().classList.contains("is-open"));
  byClass(lane(), "road-fold")[0].click();
  assert.ok(lane().classList.contains("is-open"));
});

test("roadmap: the key names the six styles", ROAD_SKIP, async () => {
  const t = await openIdeas();
  const key = one(roadList(t), "road-key");
  assert.equal(roadList(t).children[2], key, "after the selector and the first line");
  assert.deepEqual(words(key, "road-key-item"),
    ["must finish first", "running", "parked", "nothing in its way", "not started", "idea"]);
  assert.ok(byClass(key, "road-swatch").every((s) => s.attrs["aria-hidden"] === "true"));
});

const roadTip = (t) => one(roadList(t), "road-tip");
const tipLines = (t) => roadTip(t).children.filter((c) => c.nodeType === 1).map((c) => c.textContent);
const litNos = (t) => roadBlocks(t).filter((b) => b.classList.contains("is-lit")).map(lastNo).sort();

test("roadmap: hover and focus show the card and light the chain", ROAD_SKIP, async () => {
  const t = await openMapped();
  const b = blockNo(t, "SPEC-0105");
  b.fire("mouseenter");
  const tip = roadTip(t);
  assert.equal(tip.attrs.role, "tooltip");
  assert.equal(tip.id, "road-tip");
  assert.equal(b.attrs["aria-describedby"], "road-tip");
  assert.equal(tipLines(t)[0], "Waits afar");
  assert.match(tipLines(t)[1], /, (no epic|epic not recorded)$/);
  assert.equal(tipLines(t)[2], `Waits for: ${BW} idea not recorded / BOARDWRIGHT-0004`);
  assert.equal(tipLines(t)[3], "Holds up: nothing");
  assert.ok(!roadList(t).classList.contains("is-picking"), "a wait on another project lights no chain");
  b.fire("mouseleave");
  blockNo(t, "SPEC-0103").fire("mouseenter");
  assert.ok(roadList(t).classList.contains("is-picking"));
  assert.deepEqual(litNos(t), ["SPEC-0101", "SPEC-0103", "SPEC-0104"]);
  blockNo(t, "SPEC-0103").fire("mouseleave");
  assert.ok(!roadTip(t) && !roadList(t).classList.contains("is-picking") && !litNos(t).length);
  assert.equal(b.attrs["aria-describedby"], undefined);

  blockNo(t, "BOARDWRIGHT-0001").fire("focus");
  assert.equal(tipLines(t)[2], "Waits for: nothing");
  assert.match(tipLines(t)[3], /^Holds up: .*BOARDWRIGHT-0002/);
  assert.match(tipLines(t)[3], new RegExp(`${MT} idea not recorded / SPEC-0101`));
  blockNo(t, "BOARDWRIGHT-0001").fire("blur");
  assert.ok(!roadTip(t));

  blockNo(t, "SPEC-0130").fire("mouseenter");
  assert.ok(roadTip(t) && !roadList(t).classList.contains("is-picking"), "a chain of one dims nothing");
  pressEscape(t);
  assert.ok(!roadTip(t), "Escape");

  b.fire("mouseenter");
  b.click();
  assert.ok(!roadTip(t) && panelOf(t), "a click selects");
  blockNo(t, "SPEC-0130").fire("mouseenter");
  assert.ok(!roadTip(t), "none while something is selected");
  pressEscape(t);
  assert.ok(!panelOf(t) && !roadTip(t), "closing the panel shows none");

  namesOf(t)[0].fire("mouseenter");
  namesOf(t)[0].fire("focus");
  if (roadCards(t).length) roadCards(t)[0].fire("mouseenter");
  assert.ok(!roadTip(t), "not on a head name or a card");
  t.env.innerWidth = () => 760;
  b.fire("mouseenter");
  assert.ok(!roadTip(t), "no hover on a narrow screen");
});

test("roadmap: the card's second line says the state and the epic", ROAD_SKIP, async () => {
  const items = [
    mapItem("inside", { section: "can_start", epic: `${MT}/E` }),
    mapItem("away", { section: "running", state: "IMPLEMENTING", epic: `${MT}/SPEC-0999` }),
    mapItem("split", { section: "parked", epic: "conflict" }),
    mapItem("lost", { section: "queued", epic: "not recorded" }),
    mapItem("plain", { section: "stopped" }),
    mapItem("after", { needs: ["plain"] })];
  const epics = [{ key: `${MT}/E`, project: MT, id: "E", title: "The shared epic", short_title: "Shared epic",
                   finished: 0, dropped: 0, total: 1, row: "none" }];
  const t = await openIdeas("#/roadmap", { ...mapped(), sections: [], ideas: [], map: { items, epics } });
  const line = (id) => {
    const b = blockNo(t, id);
    b.fire("mouseenter");
    const said = tipLines(t)[1];
    b.fire("mouseleave");
    return said;
  };
  assert.deepEqual(["inside", "away", "split", "lost", "plain"].map(line), [
    "Can start, in epic Shared epic",
    "Running: implementing, in epic SPEC-0999",
    "Parked, epic conflict",
    "Queued, epic not recorded",
    "Stopped earlier, no epic"]);

  blockNo(t, "after").fire("mouseenter");
  assert.ok(roadTip(t) && roadList(t).classList.contains("is-picking"));
  resizeTo(t, 760);
  assert.ok(!roadTip(t) && !roadList(t).classList.contains("is-picking") && !litNos(t).length,
    "a narrow screen keeps no card and no light");
});

test("roadmap: the card names at most six waiters, keeps through a refresh and is placed", ROAD_SKIP, async () => {
  const held = ["h1", "h2", "h3", "h4", "h5", "h6", "h7", "h8"];
  const items = [mapItem("root", { section: "can_start", title: "Root block",
    other_waits: [{ ref: "EXT-1", why: "gone" }] }), ...held.map((id) => mapItem(id, { needs: ["root"] }))];
  const doc = { ...mapped(), sections: [], ideas: [], map: { items, epics: [] } };
  const t = await openIdeas("#/roadmap", doc);
  const root = () => blockNo(t, "root");
  root().focus();
  root().fire("focus");
  assert.equal(tipLines(t)[2], "Waits for: EXT-1");
  assert.equal(tipLines(t)[3], `Holds up: ${held.slice(0, 6).map((id) => `no idea / ${id}`).join(", ")}, and 2 more`);
  assert.equal(litNos(t).length, 9);
  await t.refresh({ ...doc, map: { items: items.map((i) => ({ ...i, title: `${i.title}!` })), epics: [] } });
  assert.ok(roadTip(t), "the block is still drawn");
  assert.equal(tipLines(t)[0], "Root block!");
  assert.equal(litNos(t).length, 9);
  await t.refresh({ ...doc, map: { items: items.slice(1).map((i) => ({ ...i, needs: [] })), epics: [] } });
  assert.ok(!roadTip(t) && !roadList(t).classList.contains("is-picking"), "the block is gone");

  t.doc.innerHeight = 600;
  let at = { top: 100, bottom: 160, left: 900, right: 1100 };
  t.doc.layout = (e) => {
    if (e === roadList(t)) return { top: 20, bottom: 2000, left: 100, right: 1100, width: 1000 };
    if (e.classList.contains("road-tip")) return { width: 336, height: 120 };
    return e.classList.contains("road-block") ? at : null;
  };
  const b = roadBlocks(t)[0];
  b.fire("mouseenter");
  assert.deepEqual([roadTip(t).style.left, roadTip(t).style.top], ["664px", "148px"], "below, inside the right");
  b.fire("mouseleave");
  at = { top: 500, bottom: 560, left: 40, right: 240 };
  b.fire("mouseenter");
  assert.deepEqual([roadTip(t).style.left, roadTip(t).style.top], ["0px", "352px"], "above, inside the left");
});

/* ---- SPEC-0638: the lane layout (lanes.js) ---- */
const laneRows = (spec) => Object.entries(spec).map(([id, needs]) =>
  ({ key: id, id, project: "p", needs, holds: 0 }));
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
  rows[2].holds = 1;
  assert.deepEqual(LANES.layout(rows, ["a", "b", "c"]).columns[0].map((x) => x.key), ["c", "a", "b"]);
  assert.deepEqual(laneLayout({ a: [], e: [], b: ["a"], d: [], c: ["b", "e"] }),
                   { columns: [["a", "d", "e"], ["b", "gap 2"], ["c"]], edges: ["a>b", "b>c", "e>c"] });
});

test("lanes: needs match blocks of their own project, and holds is the block's", () => {
  const row = (key, id, project, needs, holds = 0) => ({ key, id, project, needs, holds });
  const rows = [row("p/a", "a", "p", [], 1), row("q/a", "a", "q", []), row("q/b", "b", "q", ["a"]),
                row("p/c", "c", "p", ["a"])];
  const out = LANES.layout(rows, rows.map((r) => r.key));
  assert.deepEqual(out.edges.map((e) => `${e.from}>${e.to}`), ["q/a>q/b", "p/a>p/c"]);
  assert.equal(LANES.holds(rows)["p/a"], 1);
});

test("lanes: a cycle shares a column; a row depending on its members gets one line", () => {
  assert.deepEqual(laneLayout({ b: ["c"], c: ["b"] }), { columns: [["b", "c"]], edges: [] });
  assert.deepEqual(laneLayout({ a: ["b"], b: ["c"], c: ["a"] }), { columns: [["a", "b", "c"]], edges: [] });
  assert.deepEqual(laneLayout({ b: ["c"], c: ["b"], d: ["c", "b"] }),
                   { columns: [["b", "c"], ["d"]], edges: ["b>d"] });
  assert.deepEqual([...LANES.chain(laneRows({ a: [], b: ["a"], c: ["b"], d: [] }), "b")].sort(), ["a", "b", "c"]);
});

/* ---- SPEC-0691: fewer crossings ---- */
const TWO_COLUMNS = {
  "interleaved chains": { a: [], b: [], c: [], d: [], w: ["a", "c"], y: ["c"], x: ["b", "d"], z: ["d"] },
  "fan-out with fan-in": { a: [], b: [], c: [], d: [], e: ["a"], g: ["a"], h: ["a"], f: ["b", "c", "d"] },
  boardwright: { 1608: [], 1611: [], 1613: [], 1615: [], 1609: ["1608"], 1612: ["1608", "1611"],
                 1618: ["1608", "1613"], 1619: ["1611"], 1620: ["1615"], 1621: ["1611"], 1624: ["1611"] },
};
/* both orders of one input, and their crossings */
const both = (spec, ids = Object.keys(spec)) => {
  const start = LANES.layout(laneRows(spec), ids, { order: false });
  const out = LANES.layout(laneRows(spec), ids);
  return { start, out, before: LANES.crossings(start.columns, start.edges),
           after: LANES.crossings(out.columns, out.edges) };
};
const cellsOf = (columns) => columns.map((c) => c.map((x) => JSON.stringify(x)).sort());
/* a small seeded generator (mulberry32) */
const seeded = (seed) => () => {
  seed = (seed + 0x6D2B79F5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
const shuffled = (list, rnd) => {
  const out = list.slice();
  for (let i = out.length - 1; i > 0; i -= 1) {
    const j = Math.floor(rnd() * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
};

test("lanes: SPEC-0691 AC1 the two-column fixtures cross in the starting order and not in the result", () => {
  for (const [name, spec] of Object.entries(TWO_COLUMNS)) {
    const { out, before, after } = both(spec);
    assert.equal(out.columns.length, 2, name);
    assert.ok(before > 0, `${name}: ${before}`);
    assert.equal(after, 0, name);
  }
});

test("lanes: SPEC-0691 AC2 never more crossings than before, the same cells, the same answer twice", () => {
  for (let seed = 1; seed <= 200; seed += 1) {
    const rnd = seeded(seed), n = 4 + Math.floor(rnd() * 20), spec = {};
    for (let i = 0; i < n; i += 1) {
      const needs = new Set();
      for (let k = Math.floor(rnd() * 3); k > 0 && i; k -= 1) needs.add(`r${Math.floor(rnd() * i)}`);
      spec[`r${i}`] = [...needs];
    }
    if (seed % 4 === 0) spec.r0 = [`r${n - 1}`];                       // some with a cycle
    const { start, out, before, after } = both(spec);
    assert.ok(after <= before, `seed ${seed}: ${after} > ${before}`);
    if (after === before) assert.deepEqual(out, start, `seed ${seed}`);   // a tie moves nothing
    assert.deepEqual(LANES.layout(laneRows(spec), Object.keys(spec)), out, `seed ${seed}`);
    assert.deepEqual(cellsOf(out.columns), cellsOf(start.columns), `seed ${seed}`);
    assert.deepEqual(out.edges, start.edges, `seed ${seed}`);
  }
  const full = { ...TWO_COLUMNS.boardwright, 1616: ["1609"], 1624: ["1611", "1613"] };
  const { before, after } = both(full);
  assert.ok(after <= before && after > 0, `${before} to ${after}`);
  const flat = both({ a: [], b: [], c: ["a"], d: ["b"] });
  assert.equal(flat.before, 0);
  assert.deepEqual(flat.out, flat.start);
  const tied = both({ a: [], b: [], c: ["a", "b"], d: ["a", "b"] });   // one crossing in any order
  assert.deepEqual([tied.before, tied.after], [1, 1]);
  assert.deepEqual(tied.out, tied.start);
});

test("lanes: SPEC-0691 AC2 two-column forests of caterpillar trees end without a crossing", () => {
  let crossed = 0;
  for (let seed = 1; seed <= 100; seed += 1) {
    const rnd = seeded(seed), needs = [], sides = [];
    const add = (side) => { sides.push(side); needs.push([]); return sides.length - 1; };
    const link = (a, b) => (sides[a] ? needs[a].push(b) : needs[b].push(a));
    for (let tree = 1 + Math.floor(rnd() * 3); tree > 0; tree -= 1) {
      let spine = add(Math.floor(rnd() * 2));
      for (let length = 2 + Math.floor(rnd() * 5); length > 0; length -= 1) {
        for (let leaves = Math.floor(rnd() * 3); leaves > 0; leaves -= 1) link(add(1 - sides[spine]), spine);
        const next = add(1 - sides[spine]);
        link(next, spine);
        spine = next;
      }
    }
    const name = shuffled(needs.map((_, i) => `n${String(i).padStart(2, "0")}`), rnd);
    const spec = {};
    shuffled(needs.map((_, i) => i), rnd).forEach((i) => { spec[name[i]] = needs[i].map((d) => name[d]); });
    const { out, before, after } = both(spec);
    assert.equal(out.columns.length, 2, `seed ${seed}`);
    assert.equal(after, 0, `seed ${seed}: ${before} to ${after}`);
    crossed += before > 0 ? 1 : 0;
  }
  assert.ok(crossed > 50, `only ${crossed} crossed to begin with`);
});

test("lanes: SPEC-0691 crossings counts a long line through its gap and ignores shared ends", () => {
  const edges = [{ from: "a", to: "d" }, { from: "b", to: "c" }, { from: "a", to: "c" }];
  const columns = [[{ key: "a" }, { key: "b" }], [{ key: "c" }, { gap: 0 }], [{ key: "d" }]];
  assert.equal(LANES.crossings(columns, edges), 1);     // a to the gap crosses b to c, not a to c
  columns[1].reverse();
  assert.equal(LANES.crossings(columns, edges), 0);
});

test("lanes: SPEC-0691 AC5 implied waits get no line, and a cycle keeps one column and one line each way", () => {
  assert.deepEqual(laneLayout({ a: [], b: ["a"], c: ["a", "b"] }).edges, ["a>b", "b>c"]);
  const ids = "abcdefghi".split(""), spec = {};
  ids.forEach((id, i) => { spec[id] = ids.slice(Math.max(0, i - 2), i); });
  assert.deepEqual(laneLayout(spec).edges, ids.slice(1).map((id, i) => `${ids[i]}>${id}`));
  assert.deepEqual(laneLayout({ a: [], b: ["a", "c"], c: ["b"], d: ["b", "c"] }),
                   { columns: [["a"], ["b", "c"], ["d"]], edges: ["a>b", "b>d"] });
  assert.equal(LANES.WRAP, 5);
});

const leanDoc = () => JSON.parse(fs.readFileSync(process.env.NW_DASH_FIXTURE, "utf8")).lean;
// the artifact labels sit centred under their source node, clear of everything (SPEC-0615)
// ---- SPEC-0617: the drilldown refreshes itself -----------------------------------------

test("SPEC-0673 preview list: the queue, needs-you and running lists say it too", async () => {
  const q = (n) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`, project: "P",
    blocked_by: [], ready: true, why: "x" });
  const bodies = {
    "list:q": hsnap({ backlog: { rows: Array.from({ length: 90 }, (_, i) => q(i + 1)) } }),
    "list:needs": hsnap({ inbox: { escalations: Array.from({ length: 20 }, (_, i) => E1("e" + i)), parks: [] } }),
    "list:cards": hsnap({ active: Array.from({ length: 40 }, (_, i) => item("N" + i, { hold: "h" })) }),
  };
  for (const [key, body] of Object.entries(bodies)) {
    const t = await homePage(body);
    const proto = Object.getPrototypeOf(t.doc.getElementById("h-pv"));
    Object.defineProperty(proto, "clientHeight", { configurable: true, get: () => 90 });
    t.doc.layout = (e) => {
      const list = e.parentNode && e.parentNode.classList.contains("ls") ? e.parentNode : null;
      return { top: 0, bottom: list ? (list.children.indexOf(e) + 1) * 30 : 0, left: 0, right: 0, width: 0, height: 0 };
    };
    try {
      t.trigger(key).click();
      const rows = t.cls("h-pv", "ls")[0].children.length;
      assert.ok(rows > 3, `${key}: ${rows} rows`);
      assert.equal(t.cls("h-pv", "ls-more")[0].textContent, `${rows - 3} more below, scroll to see them`, key);
    } finally {
      delete proto.clientHeight;
    }
  }
});

test("SPEC-0673 before the first answer: a shown tab has its grace, and no data time is named", async () => {
  const banner = (t) => (t.doc.getElementById("banner").classList.contains("hidden") ? "" : t.text("banner"));
  const t = setup({ visible: false });
  t.script.push(() => new Promise(() => {}));
  t.app.start();
  await t.clock.advance(120000, settle);
  t.doc.setHidden(false);
  assert.equal(banner(t), "", "not stale yet");
  assert.equal(t.text("h-alarm"), "");
  const failed = setup();
  failed.script.push(() => resp(500, {}));
  failed.app.start();
  await failed.app.idle();
  assert.equal(failed.text("h-alarm"), "\u2016 No new data for 0s.What you see is old.Retry");
});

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
  assert.equal(t.stamp(), "");                              // SPEC-0672: said only after a failure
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
  assert.equal(t.stamp(), "");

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
  assert.equal(costButton(t).textContent, "$4.00of $10");  // SPEC-0672: figure, gauge, cap
  assert.ok(gaugeIn(t).classList.contains("cost-bar") && !gaugeIn(t).classList.contains("is-near"));
  assert.deepEqual(partsOf(gaugeIn(t)), [["cost-first", "40%"], ["cost-tick", "50%"]]);
  costButton(t).fire("mouseenter");
  assert.ok(t.doc.getElementById("drill-tip").textContent.includes("Typical campaign: $5.00"));
  costButton(t).fire("mouseleave");
  costButton(t).click();
  assert.deepEqual(linesIn(t), ["$4.00 of $10.00 cap \u00b7 40%", "fix loops $1.00 \u00b7 " + TYPICAL]);
});

test("SPEC-0648 identity gauge: near the cap, no cap, no median and errored sections", DRILL_SKIP, async () => {
  const near = await header({ cost: 8 });
  assert.ok(gaugeIn(near).classList.contains("is-near"));
  assert.equal(costButton(near).textContent, "\u25b2 $8.00of $10");

  const uncapped = await header({ cap: null });
  assert.equal(gaugeIn(uncapped), undefined);
  assert.equal(costButton(uncapped).textContent, "$4.00no cap");         // SPEC-0672: figure, then cap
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
  assert.ok(rows[1].textContent.includes("A, B") && rows[0].textContent.includes("why") &&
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
  assert.ok(pane().includes("Still open, 1") && pane().includes("Waived, 1") && pane().includes("From the spec review, 1"), pane());
  // a row: click, then the back button
  byKey(t, "drill-pane", "f:k2").click();
  assert.ok(pane().includes("Waived by the human") && pane().includes("known and fine") && pane().includes("d2"), pane());
  assert.equal(t.doc.activeElement, byKey(t, "drill-pane", "back"));
  byKey(t, "drill-pane", "back").click();
  assert.ok(pane().includes("Still open, 1"));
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
  assert.ok(pane().includes("Implement, round 1") && pane().includes("spent"), pane());
  assert.equal(t.app.drill().round, 1, "opening a bar of another round picks it");
  pressEscape(t);
  assert.equal(opened(t), null);
  assert.equal(t.doc.activeElement, byKey(t, "drill-chart", key));
  // a diamond: SPEC-0672, at desktop width its preview says it and activating opens nothing
  const diamond = t.doc.getElementById("drill-chart").find((e) => e.classList.contains("tc-mark"))[0];
  diamond.fire("mouseenter");
  assert.ok(t.doc.getElementById("drill-tip").textContent.includes("go on\nthen"));
  diamond.fire("mouseleave");
  diamond.click();
  assert.equal(opened(t), null);
  // a band picks its round
  byKey(t, "drill-chart", "band:2").click();
  assert.equal(t.app.drill().round, 2);
});

test("SPEC-0650 boxes: every kind states its content; a second activation returns; not yet opens nothing", DRILL_SKIP, async () => {
  const d = paneDoc();
  const t = await openDrill(d);
  const pane = () => paneOf(t).textContent;
  for (const [box, words] of [["spec", ["Spec", "The spec review raised"]], ["implement", ["Implement, round 3", "spent"]],
    ["gates", ["Gates, round 3"]]]) {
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
  // the fixture's `open` event carries the real clock, so it may or may not share `end`'s second
  d.facts.steps = d.facts.steps.filter((s) => Date.parse(s.ts) < Date.parse(end));
  const said = "the step this test adds inside Closing";
  d.facts.steps.push({ seq: 9000, ts: end, kind: "close", text: said });
  d.flow.findings[0].loops = [1];
  const t = await openDrill(d);
  const open = (box) => {
    byKey(t, "drill-draw", "box:" + box).click();
    return paneOf(t).textContent;
  };
  const closing = open("close");
  for (const w of ["Closing", "What happened", said]) assert.ok(closing.includes(w), w + ": " + closing);
  const listed = paneOf(t).find((e) => e.classList.contains("it-steps")).flatMap((e) => e.children);
  assert.equal(listed.length, 1, closing);                 // the added step alone is inside the visit
  for (const [box, words] of [["gate_triage", ["Gate triage, round " + last, "No triage is recorded", "$0.50"]],
    ["divergence", ["Divergence check", "$0.50"]],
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
  d.facts.parks = [{ seq: 90, ts: parked.start, reason: "budget_cap", detail: "out of money" }];
  d.facts.steps = (d.facts.steps || []).concat({ seq: 90, ts: parked.start, kind: "park", text: "Parked: budget cap: out of money" });
  d.facts.gates = [{ seq: 2, ts: gate.start, ok: false, checks: [{ name: "unit", result: "fail", seconds: 90 },
    { name: "lint", result: "pass", seconds: 5 }] }];
  gate.runs = gate.runs.concat("902-gt");
  d.runs.push({ run: "902-gt", persona: "gate_triager", status: "done", cost_usd: 0.5, duration_s: 60 });
  const t = await openDrill(d);
  const open = (v) => {
    barsOf(t).find((b) => b.attrs["data-k"] === "visit:" + v.round + ":" + v.phase + ":" + v.start).click();
    return paneOf(t).textContent;
  };
  const stopped = open(parked);
  assert.ok(stopped.includes("parked"), stopped);           // SPEC-0672: its tiles, no from-to line
  assert.ok(stopped.includes("Parked: budget cap") && stopped.includes("out of money"), stopped);
  const checked = open(gate);
  for (const w of ["Gates, round 3", "failed", "Checks", "✗ unit", "2m · fail", "✓ lint", "5s"]) {   // SPEC-0672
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
  assert.deepEqual(tip("review_triage"), ["Review triage", "Decides which review findings to waive and which go back.", "not yet"]);
  box("review_triage").click();
  assert.ok(paneText(t).includes("Review triage, round 1") && paneText(t).includes("not yet"), paneText(t));
  assert.ok(paneText(t).includes("Decides which review findings to waive and which go back."), paneText(t));
});

test("SPEC-0658 previews: on hover and focus, and every target's preview opens and closes", DRILL_SKIP, async () => {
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
    // SPEC-0672: a preview is worded as the mockup's, not as the item's text
    const lines = tip().children.map((e) => e.textContent);
    assert.ok(lines.length > 1 && lines[0]);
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
  assert.ok(t.text("h-strip").includes("today $3.50"), t.text("h-strip"));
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
  assert.ok(t.text("h-strip").includes("today $3.50"), t.text("h-strip"));
  answer = loading;
  await t.app.poll();
  await settle();
  for (let i = 0; i < 40; i += 1) {                          // past the stale bound
    await t.clock.advance(2000, settle);
    const old = (i + 1) * 2 > 60;                            // SPEC-0673: then it reads stale
    assert.equal(chip(t), old ? "stale" : "loading", `after ${i}`);
    assert.equal(/^No update for /.test(banner(t)), old, banner(t));
  }
  assert.ok(t.text("h-strip").includes("today $3.50"), t.text("h-strip"));
  assert.ok(t.calls.some((c) => c.url.startsWith("/api/stream")), "the stream was tried");
  answer = () => resp(304, null, { date: httpDate(t.clock.now()) });
  await t.clock.advance(2000, settle);
  assert.notEqual(chip(t), "loading");
});

const restored = () => ({ ...snap(), rev: "last-r1", restored: true, saved_at: GEN / 1000 });
const HHMM = (ms) => new Date(ms).toTimeString().slice(0, 5);

test("SPEC-0705: a restored snapshot is shown at once as old and updating, then replaced", async () => {
  const t = setup();
  t.script.push(ok(restored(), GEN + 9000), () => resp(304, null, { date: httpDate(GEN + 11000) }),
                ok(snap(), GEN + 13000));
  t.app.start();
  await t.app.idle();
  const from = `Data from ${HHMM(Date.parse(restored().generated_at))}, updating.`;
  for (let i = 0; i < 2; i += 1) {                          // also after a 304
    assert.ok(t.text("h-strip").includes("today $3.50"), t.text("h-strip"));
    assert.equal(chip(t), "updating");
    assert.equal(banner(t), `The dashboard restarted. ${from}`);            // elsewhere
    assert.equal(t.text("h-alarm"), `The dashboard restarted.${from}`);      // the main page
    assert.ok(t.doc.getElementById("main").classList.contains("greyed"));
    await t.clock.advance(2000, settle);                    // asks again soon
  }
  assert.equal(t.calls.length, 3);
  assert.equal(banner(t), "");
  assert.equal(t.text("h-alarm"), "");
  assert.notEqual(chip(t), "updating");
  assert.ok(!t.doc.getElementById("main").classList.contains("greyed"));
});

test("SPEC-0705: a restored roadmap says when it is from until the new one arrives", ROAD_SKIP, async () => {
  const t = await openRoad("#/roadmap", loading);
  t.road = () => resp(200, { ...t.body, restored: true, saved_at: GEN / 1000 }, { etag: '"last-a"' });
  await t.wait(2000);
  assert.equal(roadMsg(t), `Data from ${HHMM(GEN)}, updating\u2026`);
  assert.ok(roadBlocks(t).length > 0);
  t.road = t.serve;
  await t.wait(2000);
  assert.equal(roadMsg(t), "");
});

// ---- SPEC-0716: after a quiet spell ------------------------------------------------------

const heldSnap = (over = {}) => ({ ...snap(), rev: "held-1-r1", held: true, saved_at: GEN / 1000, ...over });

test("SPEC-0716: a held snapshot says from when, never that the dashboard restarted", async () => {
  const t = setup();
  t.script.push(ok(heldSnap(), GEN + 9000), () => resp(304, null, { date: httpDate(GEN + 11000) }),
                ok(snap(), GEN + 13000));
  t.app.start();
  await t.app.idle();
  const words = `Data from ${HHMM(Date.parse(heldSnap().generated_at))}, updating.`;
  for (let i = 0; i < 2; i += 1) {                          // also after a 304
    assert.equal(t.text("h-alarm"), words);                 // the main page
    assert.equal(banner(t), words);                         // elsewhere
    assert.equal(chip(t), "updating");
    assert.ok(t.doc.getElementById("main").classList.contains("greyed"));
    await t.clock.advance(2000, settle);
  }
  assert.equal(t.text("h-alarm"), "");
  assert.equal(banner(t), "");
  assert.notEqual(chip(t), "updating");
  assert.ok(!t.doc.getElementById("main").classList.contains("greyed"));
});

for (const mark of ["held", "restored"]) {
  test(`SPEC-0716: a ${mark} snapshot then an error: the data's time stays its build's`, async () => {
    const built = GEN - 5 * 3600000;
    const body = { ...snap(), rev: "m-r1", [mark]: true, saved_at: built / 1000,
                   generated_at: new Date(built).toISOString() };
    const t = setup();
    t.script.push(ok(body, GEN + 5000), () => resp(500, null));
    t.app.start();
    await t.app.idle();
    await t.clock.advance(2000, settle);
    assert.equal(chip(t), "offline");
    assert.match(t.text("h-alarm"), /No new data for 5h/);
    assert.ok(t.text("h-alarm").includes(`data as of ${hms(built)}.`), t.text("h-alarm"));
    assert.ok(t.text("updated").startsWith(`data as of ${hms(built)} \u00b7`), t.text("updated"));
    assert.equal(banner(t), `Can't reach the dashboard. Data from ${HHMM(built)}.`);
    for (const id of ["h-alarm", "updated", "banner"]) {
      assert.ok(!t.text(id).includes(HHMM(GEN)), `${id}: ${t.text(id)}`);
    }
  });

  test(`SPEC-0716: a ${mark} snapshot gone stale gives its build's time`, async () => {
    const built = GEN - 5 * 3600000;
    const body = { ...snap(), rev: "m-r1", [mark]: true, saved_at: built / 1000,
                   generated_at: new Date(built).toISOString() };
    const t = setup();
    t.script.push(ok(body, GEN + 5000));
    for (let i = 0; i < 80; i += 1) t.script.push(() => resp(503, { loading: true }));
    t.app.start();
    await t.app.idle();
    await t.clock.advance(90000, settle);
    assert.match(banner(t), new RegExp(`^No update for \\d+ s: data as of ${hms(built)}\\.$`));
    assert.ok(t.text("h-alarm").includes(`Data from ${HHMM(built)}`), t.text("h-alarm"));
    assert.ok(!t.text("h-alarm").includes(HHMM(GEN)), t.text("h-alarm"));
  });
}

test("SPEC-0716: a held roadmap says from when, also next to an error or loading", ROAD_SKIP, async () => {
  const t = await openRoad("#/roadmap", loading);
  const built = GEN - 5 * 3600000;
  const old = () => resp(200, { ...t.body, held: true, saved_at: built / 1000 }, { etag: '"held-1-a"' });
  t.road = old;
  await t.wait(2000);
  assert.equal(roadMsg(t), `Data from ${HHMM(built)}, updating\u2026`);
  const shown = roadBlocks(t).length;
  assert.ok(shown > 0);
  t.road = () => resp(500, null);
  await t.wait(2000);                                       // asked again after 2 s
  assert.equal(roadMsg(t), `Can't load the roadmap (500).Data from ${HHMM(built)}`);
  assert.equal(roadBlocks(t).length, shown);
  t.road = loading;
  await t.bump("r2");
  assert.equal(roadMsg(t), `Loading the roadmap\u2026Data from ${HHMM(built)}`);
  t.road = t.serve;
  await t.wait(2000);
  assert.equal(roadMsg(t), "");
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


// ---- SPEC-0661: the one-screen home page (home.js) ----
const HOME = require(path.join(STATIC, "home.js"));
const at = (s) => new Date(GEN - s * 1000).toISOString();
const item = (campaign, over = {}) => ({ campaign, spec_id: `S-${campaign}`, label: `S-${campaign}`, spec_title: `Title ${campaign}`,
  project: "P", state: "IMPLEMENTING", created_at: at(900), state_since: at(60), cost_usd: 1, cap_usd: 15, runs: 2, loops: "0/3",
  activity: { kind: "run", persona: "implementer", model: "claude-x", effort: "high", run_id: "003", elapsed_s: 30, timeout_s: 2700 },
  progress: prog(), moves: [{ ts: at(60), from: "SPEC_REVIEW", to: "IMPLEMENTING" }], ...over });
const hsnap = (over = {}) => snap({ active: [], waiting: [], conductor_handling: [], delivered: [], main: { red: [] },
  slots: { busy: 0, total: 4 }, gate_pools: null, gate_slots: { total: 2, held: ["a"], waiting: [] }, spec_reviews: [],
  backlog: { count: 0, rows: [] }, totals: { spend_today_usd: 1 }, ...over });
/* SPEC-0846: a `snap.main.projects` row */
const prow = (project, state, over = {}) => ({ project, state, checked_at: null, reason: null, ...over });
const failRow = (project, ageS, over = {}) => prow(project, "failing", { since: at(ageS), fix_campaign: null,
  recheck: null, escalation: null, held: true, untouched_may_merge: false, ...over });
const card = (over, kind = "active", ctx = {}) => HOME.cardModel(item("C", over), kind, { genMs: GEN, ...ctx });

test("home gridLayout and dockLayout: everything fits at every size of AC1", () => {
  for (const [w, h] of [[1280, 680], [1440, 900], [1920, 1080]]) {
    for (const n of [0, 1, 4, 8, 12, 20]) for (const needs of [false, true]) for (const alarm of [false, true]) {
      const g = HOME.gridLayout(n, w, h, needs, alarm);
      const grid = g.rows * (g.cardHeight + 8) - 8;
      assert.ok(grid + 10 + 145 <= g.height + 10, `${w}x${h} n=${n} ${needs} ${alarm}: ${JSON.stringify(g)}`);
      assert.equal(g.shown + g.folded, n);
      if (n) assert.ok(g.shown + (g.folded ? 1 : 0) <= g.cols * g.rows);
      for (const q of [0, 15]) {
        const d = HOME.dockLayout(g.dockHeight, w, q, 30, false);
        assert.ok(d.rows * d.rowH <= g.dockHeight - 36, `dock ${w}x${h} n=${n}`);
        assert.equal(d.queueShown + d.queueMore, q);
        assert.ok(d.doneShown * d.rowH <= g.dockHeight - 36);
      }
    }
  }
  const of = (n) => HOME.gridLayout(n, 1920, 1080, false, false);
  assert.deepEqual([of(4).cols, of(4).rows, of(12).cols, of(12).rows, of(12).folded], [2, 2, 4, 3, 0]);
  const dens = [4, 12, 20].map((n) => HOME.gridLayout(n, 1280, 680, true, false).density);
  assert.deepEqual(dens, ["L", "S", "S"]);
  assert.equal(HOME.gridLayout(8, 1440, 900, true, true).density, "M");
});

test("home foldCalm: those sent back least, cheapest first, leave; order stays", () => {
  const c = [{ campaign: "a", backs: 2, cost: 1 }, { campaign: "b", backs: 0, cost: 5 }, { campaign: "c", backs: 0, cost: 2 }, { campaign: "d", backs: 1, cost: 1 }];
  const [shown, rest] = HOME.foldCalm(c, 2);
  assert.deepEqual([shown.map((x) => x.campaign), rest.map((x) => x.campaign)], [["a", "d"], ["c", "b"]]);
});

test("home cardModel: words, send-backs, hold, waiting, parked, held, frozen and untitled rows", () => {
  const sent = prog({ at: "build", fix_rounds_left: 1, attempts: [back(1, 50), back(2, 40), back(3, 45), att(4)] });
  const m = card({ progress: sent, hold: "park requested by human: x" });
  assert.deepEqual([m.say, m.sayLong, m.backs, m.sentWords, m.rounds, m.why, !!m.hold],
    ["Building", "Fourth attempt, building", 3, "Sent back 3 times, not getting better", "1 fix round left", "Review scored 45 of 80, 2 to fix", true]);
  assert.equal(card({ state: "OPENING" }).say, "Opening");
  assert.equal(card({ state: "DIVERGENCE_TRIAGE" }).say, "Triage");
  assert.equal(card({ state: "WAITING", wait_text: "a slot" }, "waiting").why, "A slot");
  const parked = card({ park: { overdue: true, reason: "loop_exhausted" }, hold: "h" }, "conductor");
  assert.deepEqual([parked.say, parked.hold, parked.parkText], ["Parked, the conductor has it, overdue", null, "Loop exhausted"]);
  assert.equal(card({ park: { reason: "loop_exhausted" }, waits_for_text: "steward:Demo (nobody following)" }, "conductor").say,
    "Parked, waits for steward:Demo (nobody following)");
  const red = { red: [{ project: "P", fix_campaign: "F" }] };
  const held = card({ state: "CLOSING", progress: prog({ at: "close" }) }, "active", red);
  assert.deepEqual([held.say, held.why], ["Held, main is red", "Merges wait for a green main"]);
  assert.equal(card({ campaign: "F", progress: prog({ at: "close" }) }, "active", red).held, false);
  assert.equal(card({ state: "GATING" }, "active", { dead: true }).say, "Frozen: testing");
  const fix = card({ kind: "fixforward", spec_id: null, label: "fixforward:P#29", spec_title: null });
  assert.deepEqual([fix.id, fix.title], ["fixforward #29", "Repair the failing check on main"]);
  const merge = card({ kind: "merge", spec_id: null, label: "merge:docs/x", merge_branch: "docs/x" });
  assert.deepEqual([merge.id, merge.title], ["merge", "Merge docs/x"]);
  assert.equal(card({ gate_hold: { pool: "box2", progress: { percent: 23 } }, activity: { kind: "gates" } }).now.who, "Checks, box2");
  assert.equal(card({ activity: { kind: "idle" } }).now.who, "Between steps");
  assert.equal(card({ reviews: [{ persona: "test_reviewer", status: "running" }, { persona: "adversarial_reviewer", status: "running" }] }).now.who, "tests, adversarial");
});

test("home queueWaits: each kind, several blockers, the same id in another project", () => {
  const q = (n, blocked_by = [], over = {}) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`, project: "P", blocked_by, ready: !blocked_by.length, why: `why ${n}`, ...over });
  const s = hsnap({ slots: { busy: 3, total: 4 }, active: [item("R", { spec_id: "SPEC-1" })],
    needs_you: [item("Y", { spec_id: "SPEC-2", state: "PARKED" })],
    backlog: { rows: [q(1, ["waiting on SPEC-1 (x)"]), q(2, ["SPEC-1, then SPEC-2"]), q(3, ["SPEC-91"]), q(4), q(5),
      q(6, ["something else"]), q(7, ["SPEC-1"], { project: "Other" })] } });
  assert.deepEqual(HOME.queueWaits(s).map((r) => r.kind), ["run", "you", "queue", "next", "slot", "why", "why"]);
  assert.equal(HOME.queueWaits(s)[5].say, "why 6");
  assert.equal(HOME.queueWaits(s, true)[3].say, "runner stopped");
});

test("home queueWaits: SPEC-0772 a row its project's cap holds is not next and takes no free slot", () => {
  const q = (n, over = {}) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`, project: "P", blocked_by: [], ready: true, ...over });
  const s = hsnap({ slots: { busy: 3, total: 4 }, backlog: { rows: [q(1, { project_cap: true }), q(2)] } });
  assert.deepEqual(HOME.queueWaits(s).map((r) => [r.kind, r.say]),
    [["why", "P has too much finished work to merge"], ["next", "starts next"]]);
});

test("home troubleModel: each state", () => {
  const t = (over, conn = "ok") => HOME.troubleModel(hsnap(over), conn);
  const h = hsnap().health;
  assert.deepEqual([t({}).dot, t({}).msg], ["ok", "all good"]);
  const down = t({ health: { ...h, runner: { lease: { held: false } } }, main: { red: [{ project: "P" }] } });
  assert.deepEqual([down.dot, down.msg, down.dead], ["r", "runner down, main red", true]);
  assert.equal(t({ health: { ...h, runner: { lease: { held: true, stale: true } } } }).staleLease, true);
  assert.equal(t({ health: { ...h, conductor: { pid: null, cursor_age_s: 9 } } }).msg, "parked items not handled");
  assert.equal(t({ health: { ...h, conductor: { pid: null, cursor_age_s: null } } }).msg, "all good");
  assert.equal(t({ health: { ...h, stewards: [{ address: "steward:x", pid: null }] } }).stewardText, "project helper stopped");
  assert.equal(t({ health: { ...h, stewards: [{ address: "human", pid: null }] } }).stewardText, null);
  assert.deepEqual([t({ inbox: { escalations: [{ id: "E" }], parks: [] } }).dot, t({ health: { ...h, runner: { ...h.runner, draining: true } } }).msg], ["w", "runner stopping, no new work"]);
  assert.deepEqual([t({}, "stale").dot, t({}, "stale").msg, t({}, "denied").msg], ["g", "stale", "no access"]);
  assert.equal(HOME.troubleModel(null, "none").msg, "loading");
});

async function homePage(body, width = 1280, height = 800) {
  const t = setup();
  t.env.innerWidth = () => width;
  t.env.innerHeight = () => height;
  t.script.push(ok(body, GEN + 5000));
  t.app.start();
  await settle();
  const find = (id, pred) => t.doc.getElementById(id).find(pred);
  const trigger = (key, id = "h-body") => find(id, (e) => e.attrs["data-pv"] === key)[0];
  return { ...t, find, trigger, cls: (id, c) => find(id, (e) => e.classList.contains(c)) };
}
const E1 = (id) => ({ id, campaign: `C-${id}`, question: `Q ${id}?`, question_text: `Q ${id}?`, options: [{ n: 1, label: "go" }, { n: 2, label: "stop" }],
  recommendation: 2, forms: ["choose"], answerable: true, effects: {} });

test("home needs bars: one, two, and three or more", async () => {
  for (const [n, bars] of [[1, 1], [2, 2], [3, 2]]) {
    const t = await homePage(hsnap({ inbox: { escalations: ["a", "b", "c"].slice(0, n).map(E1), parks: [] } }));
    assert.equal(t.cls("h-body", "need-bar").length, bars);
    assert.equal(t.text("h-body").includes("+ 2 more need you"), n === 3);
    assert.ok(t.text("h-body").includes("stopAnswer"), "the recommended option and Answer");
    assert.equal(t.text("reason"), `${n} need you`);
  }
});

test("SPEC-1005: a click in the picture popup leaves a pinned home preview open", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  t.trigger("item:A").click();
  assert.ok(t.doc.getElementById("h-pv").classList.contains("pin"));
  const popup = t.doc.createElement("dialog");
  popup.classList.add("picview");
  const inside = popup.appendChild(t.doc.createElement("button"));
  t.doc.body.appendChild(popup);
  t.doc.fire("click", { target: inside });
  t.doc.fire("click", { target: popup });
  assert.ok(t.text("h-pv").includes("Title A"), "still open");
  t.doc.fire("click", { target: t.doc.body.appendChild(t.doc.createElement("div")) });
  assert.equal(t.text("h-pv"), "");
});

test("home previews: hover, pin, close, survive a refresh, and the three item forms", async () => {
  const body = hsnap({ active: [item("A")], waiting: [item("W", { state: "WAITING", wait_text: "a free slot", activity: null })],
    conductor_handling: [item("K", { state: "PARKED", park: { detail: "out of loops" }, activity: null })] });
  const t = await homePage(body);
  const pv = () => t.text("h-pv");
  t.trigger("item:A").fire("mouseenter");
  await t.clock.advance(150, settle);
  assert.ok(pv().includes("Title A") && pv().includes("Now") && pv().includes("x, high effort, run 003") && pv().includes("spec review \u2192 build"), pv());
  t.trigger("item:A").fire("mouseleave");
  await t.clock.advance(150, settle);
  assert.equal(pv(), "");
  t.trigger("item:W").click();
  assert.ok(t.doc.getElementById("h-pv").classList.contains("pin"));
  assert.ok(pv().includes("A free slot") && !pv().includes("effort") && pv().includes("Last moves"), pv());
  t.trigger("item:W").fire("mouseleave");
  await t.clock.advance(150, settle);
  assert.ok(pv().includes("Title W"), "pinned stays");
  (t.doc.listeners.keydown || []).forEach((f) => f({ key: "Escape" }));
  assert.equal(pv(), "");
  assert.equal(t.doc.activeElement, t.trigger("item:W"), "focus returns");
  t.trigger("item:K").click();
  assert.ok(pv().includes("out of loops") && pv().includes("Last moves") && !pv().includes("effort"), pv());
  t.script.push(ok({ ...body, rev: "r2" }, GEN + 20000));
  await t.clock.advance(15000, settle);
  assert.ok(pv().includes("Title K"), "kept across a refresh");
  t.script.push(ok({ ...body, rev: "r3", conductor_handling: [] }, GEN + 40000));
  await t.clock.advance(15000, settle);
  assert.equal(pv(), "", "its item is gone");
});

test("home clock: ages and the run gauge move with no new snapshot; an estimated percent stays", async () => {
  const gating = item("G", { state: "GATING", activity: { kind: "gates" }, gate_hold: { pool: "local", progress: { percent: 40, estimated: true } } });
  const t = await homePage(hsnap({ active: [item("A"), gating] }));
  const fill = () => t.cls("h-body", "gauge")[0].children[0].style.width;
  const [width, drawn] = [fill(), t.doc.getElementById("h-body").replaced];
  await t.clock.advance(12000, settle);
  assert.notEqual(fill(), width);
  assert.ok(t.text("h-body").includes("40%"));
  assert.equal(t.doc.getElementById("h-body").replaced, drawn);
});

test("home trouble on the page: dead runner, red main, dead steward, no conductor, and no style or innerHTML", async () => {
  const h = hsnap().health;
  const t = await homePage(hsnap({ active: [item("A")], health: { ...h, runner: { lease: { held: false }, last_heartbeat_at: at(840) }, conductor: { pid: null, cursor_age_s: null }, stewards: [{ address: "steward:s", pid: null }] },
    main: { red: [{ project: "P", opened_at: at(2520), fix_campaign: null, failing: [] }], projects: [failRow("P", 2520)] }, spec_reviews: [{ spec_id: "SPEC-5", status: "running", started_at: at(60) }] }));
  const page = t.text("h-strip") + t.text("h-alarm") + t.text("h-body");
  for (const words of ["\u25a0 main failing: P, 42m", "\u25a0 runner stopped", "! project helper stopped", "spec reviews 1", "The runner stopped 14m ago", "1 running item is frozen", "Frozen while building"]) {
    assert.ok(page.includes(words), words + " in " + page);
  }
  assert.ok(!page.includes("parked items not handled"));
  assert.equal(t.text("live"), "stopped");
  assert.ok(!t.doc.attrWrites.some(([, k]) => k === "style"));
});

test("home: stale data keeps the page under a grey bar with Retry", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  t.script.push(() => { throw new Error("net"); });
  await t.clock.advance(15000, settle);
  assert.ok(t.text("h-alarm").includes("No new data for") && t.text("h-alarm").includes("Retry"), t.text("h-alarm"));
  assert.ok(t.text("h-body").includes("Title A"));
  assert.equal(t.text("live"), "offline");
});

test("SPEC-0640 attempt rules on cardModel: words, trend, fix rounds and state verbs", () => {
  const say = (attempts, over = {}) => {
    const m = card({ progress: prog({ attempts, ...over }) });
    return [m.backs, m.sentWords, m.rounds];
  };
  assert.deepEqual(say([], {}), [0, "", ""]);
  assert.deepEqual(say([att(1)]), [0, "Not sent back", "2 fix rounds left"]);
  assert.deepEqual(say([back(1), att(2)], { fix_rounds_left: 1 }), [1, "Sent back once", "1 fix round left"]);
  assert.deepEqual(say([back(1, 29), back(2, 20), att(3)], { fix_rounds_left: null }), [2, "Sent back 2 times", ""]);
  assert.equal(say([back(1, 29), back(2, 72), back(3, 85)])[1], "Sent back 3 times");
  assert.equal(say([back(1, 50), back(2, 72), back(3, 50)])[1], "Sent back 3 times, not getting better");
  assert.equal(say([att(1, "tests"), att(2, "closing"), att(3, "limit")])[1], "Sent back 3 times");
  const why = (end) => card({ progress: prog({ attempts: [att(1, end), att(2)] }) }).why;
  assert.deepEqual([why("tests"), why("closing")], ["The tests failed", "The closing check failed"]);
  const verbs = ["SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "GATING", "TRIAGING", "REVIEWING", "CLOSING"];
  assert.deepEqual(verbs.map((state) => card({ state }).say),
    ["Writing the spec", "Spec in review", "Building", "Testing", "Triage", "In review", "Closing"]);
  assert.equal(card({ state: "CLOSING", progress: prog({ at: "close" }) }, "active",
    { dead: true, red: [{ project: "P" }] }).say, "Frozen: closing", "a dead runner wins over a held merge");
});

const fireDoc = (t, key, target) => (t.doc.listeners[key] || []).forEach((f) => f({ key: "Escape", target }));
const buttons = (t, text) => t.find("h-pv", (e) => e.tag === "button" && e.textContent === text);

test("home cards: step dots, send-back bars, hold, no cap, and one card a campaign", async () => {
  const sent = prog({ attempts: [back(1, 50), back(2, 60), att(3)] });
  const t = await homePage(hsnap({ active: [item("A", { progress: sent, hold: "park requested by human: x" }),
    item("B", { cap_usd: null })], conductor_handling: [item("A", { state: "PARKED" })] }), 1920);
  const [a, b] = ["item:A", "item:B"].map((k) => t.trigger(k));
  const all = (node, cls) => node.find((e) => e.classList.contains(cls));
  assert.equal(t.cls("h-body", "it").length, 2, "A appears once");
  assert.ok(a.classList.contains("pk") && !b.classList.contains("pk"));
  assert.ok(a.textContent.includes("\u2016 parks after this step") && a.textContent.includes("Sent back 2 times"), a.textContent);
  const steps = all(a, "steps")[0];
  assert.deepEqual(steps.find((e) => e.tag === "u").map((e) => e.classList.toString()), ["d", "c", "", "", "", ""]);
  const rects = a.find((e) => e.tag === "rect").map((e) => e.attrs.class);
  assert.equal(rects.filter((c) => c === "bar-sent").length, 2);
  assert.equal(all(a, "gauge").length, 2, "run and cost");
  assert.ok(b.textContent.includes("no cap"));
  assert.equal(all(b, "gauge").length, 1, "no cost gauge without a cap");

  const small = await homePage(hsnap({ active: Array.from({ length: 40 }, (_, i) => item("N" + i, { hold: "h" })) }));
  assert.ok(small.text("h-body").includes("\u2016 parks next"));
  assert.ok(/\+ \d+ more runningthose sent back least/.test(small.text("h-body")), small.text("h-body"));
  small.trigger("list:cards").click();
  const entry = small.find("h-pv", (e) => e.attrs["data-pv"] !== undefined)[0];
  entry.click();
  assert.ok(small.text("h-pv").includes("Last moves"), "an entry of the list opens its item");
  fireDoc(small, "keydown");
  assert.equal(small.doc.activeElement, small.trigger("list:cards"), "anchored to the page, not the removed entry");
});

const qrow = (n, over = {}) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`,
  spec_title: `Queued ${n}`, project: "P", blocked_by: [], ready: true, why: `why ${n}`, age_s: 120, ...over });
const drow = (n, over = {}) => ({ campaign: `D${n}`, label: `SPEC-8${n}`, spec_id: `SPEC-8${n}`, spec_title: `Done ${n}`,
  project: "P", state: "MERGED", merged_sha: "abcdef0123", finished_age_s: 600, duration_s: 3600, cost_usd: 3,
  flow: { loops: 2 }, ...over });
const worker = (name, over = {}) => ({ name, enabled: true, slots: 3, held: 1, ...over });

test("home strip and dock: heading, facts, checks per machine, rows and more links", async () => {
  const body = hsnap({ active: [item("A")], waiting: [item("W", { state: "WAITING" })], slots: { busy: 1, total: 4 },
    backlog: { rows: Array.from({ length: 90 }, (_, i) => qrow(i + 1)) },
    delivered: Array.from({ length: 30 }, (_, i) => drow(i + 1)),  // more than fit
    totals: { spend_today_usd: 12.5, finished_by_state: { MERGED: 29, HANDED_OFF: 1 } },
    main: { red: [], projects: [prow("P", "passing", { checked_at: at(60) })] } });
  const t = await homePage({ ...body, active: [item("A", { gate_hold: { pool: "local" } })] });
  const strip = t.text("h-strip");
  for (const words of ["1 running", "1 waiting", "90 queued", "30 delivered today", "\u2713 main: 1 passing", "runner",
    "slots  1/4", "checks 1/2", "today $12.50"]) assert.ok(strip.includes(words), words + " in " + strip);
  assert.ok(!/laptop|server|local/.test(strip), "one machine: no place named");
  t.trigger("gates:", "h-strip").click();
  assert.ok(t.text("h-pv").includes("Where checks run1 of 2"), "an empty name cell: " + t.text("h-pv"));
  assert.deepEqual(t.cls("h-pv", "wname").map((e) => e.textContent), ["", ""],
    "neither the main machine's row nor the running item names a place");
  const dock = t.text("h-body");
  assert.ok(dock.includes("Queued 1") && dock.includes("Done 1") && /\d+ more/.test(dock), dock);
  t.trigger("list:q").click();
  assert.ok(t.text("h-pv").includes("The whole queue") && t.text("h-pv").includes("Queued 90"));
  t.trigger("list:d").click();
  assert.ok(t.text("h-pv").includes("30 delivered in the last 24 hours") && t.text("h-pv").includes("Done 30"));

  const pools = { local: { name: "studio", slots: 2, held: 2 }, workers: [worker("w1"), worker("w2", { slots: 4, held: 4 }),
    worker("off", { enabled: false }), worker("hot", { cooldown: true, enabled: false })],
    gate_jobs: [{ job: "7", project: "P", branch: "b", where: "w1" }] };
  const w = await homePage({ ...body, gate_pools: pools,
    active: [item("A", { gate_hold: { pool: "w1", progress: { percent: 55 } } }),
      item("B", { gate_hold: { pool: "local" } })] });
  assert.ok(w.text("h-strip").includes("checks: studio 2/2, w1 1/3, w2 4/4"), w.text("h-strip"));
  assert.ok(!/laptop|server|local/.test(w.text("h-strip")), w.text("h-strip"));
  w.trigger("gates:", "h-strip").click();
  for (const words of ["Where checks run", "studio2 of 2", "w11 of 3", "off (disabled)", "hot (disabled, cooldown)",
    "55%", "gate job 7"]) assert.ok(w.text("h-pv").includes(words), words + " in " + w.text("h-pv"));
  assert.ok(!/laptop|server|local/.test(w.text("h-pv")), w.text("h-pv"));
});

test("SPEC-0862 a running item's machine: named with several, none with one", () => {
  const who = (pool, main) => HOME.cardModel(item("C", { activity: null, gate_hold: { pool } }), "active", { genMs: GEN, main }).now.who;
  assert.equal(who("local", null), "Checks");
  assert.equal(who(undefined, null), "Checks");
  assert.equal(who("local", "studio"), "Checks, studio");
  assert.equal(who(undefined, "studio"), "Checks, studio");
  assert.equal(who("alpha", "studio"), "Checks, alpha");
  assert.equal(who("alpha", null), "Checks, alpha");
});

test("SPEC-0686 fix merged, re-checking: strip, headline and Main panel", async () => {
  const waiting = { job: "integration", sha: "a".repeat(40), started_at: at(300) };
  const idle = { job: "sentinel", sha: null, started_at: null };
  const red = (recheck, project = "P") => ({ project, opened_at: at(2520), fix_campaign: null, recheck });
  const model = (rows) => HOME.troubleModel(hsnap({ main: { red: rows } }), "ok");
  assert.deepEqual([model([red(waiting)]).dot, model([red(waiting)]).msg], ["w", "main re-checking"]);
  assert.deepEqual([model([red(waiting), red(null, "Z")]).dot, model([red(waiting), red(null, "Z")]).msg], ["r", "main red"]);
  assert.equal(model([red(null)]).msg, "main red");
  const page = async (rows) => {
    const t = await homePage(hsnap({ main: { red: [], projects: rows } }));
    t.trigger("main:", "h-strip").click();
    return { strip: t.text("h-strip"), panel: t.text("h-pv"), fact: t.trigger("main:", "h-strip") };
  };
  const row = (recheck, project = "P") => failRow(project, 2520, { recheck });
  const all = await page([row(waiting), row(idle, "Z")]);
  assert.ok(all.strip.includes("main re-checking: P, +1 more"), all.strip);
  assert.ok(!all.strip.includes("main failing"), all.strip);
  assert.ok(all.fact.classList.contains("warn") && !all.fact.classList.contains("bad"));
  for (const words of ["cadence job integration, started 5 minutes ago", "sentinel, not started yet"]) {
    assert.ok(all.panel.includes(words), words + " in " + all.panel);
  }
  assert.ok(!all.panel.includes("no fix yet"), all.panel);
  const mixed = await page([row(null, "Z"), row(waiting)]);
  assert.ok(mixed.strip.includes("\u25a0 main failing: Z, 42m") && !mixed.strip.includes("re-checking"), mixed.strip);
  assert.ok(!mixed.strip.includes("more"), "a re-checking project is not counted in +N");
  for (const words of ["cadence job integration, started 5 minutes ago", "no fix yet"]) {
    assert.ok(mixed.panel.includes(words), words + " in " + mixed.panel);
  }
});

test("SPEC-0846 the main fact: each row of the table, and a tick only when every project passes", async () => {
  const fact = async (main) => {
    const t = await homePage(hsnap({ main }));
    const b = t.trigger("main:", "h-strip");
    return [b.textContent, ["bad", "warn"].filter((c) => b.classList.contains(c)).join()];
  };
  const of = (...projects) => fact({ red: [], projects });
  const pass = prow("A", "passing", { checked_at: at(60) });
  assert.deepEqual(await fact({ error: "ValueError: x" }), ["main unavailable", ""]);
  assert.deepEqual(await of(failRow("Old", 7200), failRow("New", 60), pass), ["\u25a0 main failing: Old, 2h, +1 more", "bad"]);
  assert.deepEqual(await of(failRow("Old", 7200, { recheck: { job: "sentinel" } }), failRow("New", 60)),
    ["\u25a0 main failing: New, 1m", "bad"]);
  assert.deepEqual(await of(failRow("R", 60, { recheck: { job: "sentinel" } }), pass), ["main re-checking: R", "warn"]);
  assert.deepEqual(await of(), ["main: no projects", ""]);
  assert.deepEqual(await of(pass, prow("B", "passing")), ["\u2713 main: 2 passing", ""]);
  for (const state of ["not_checked", "never", "not_set_up"]) {
    assert.deepEqual(await of(prow("B", state), pass), ["main: 1 passing, 1 not checked", ""], state);
  }
  // SPEC-0860: a project being checked is counted apart; empty parts are left out, no tick
  assert.deepEqual(await of(prow("B", "checking"), pass), ["main: 1 passing, 1 checking", ""]);
  assert.deepEqual(await of(prow("B", "checking"), prow("C", "checking")), ["main: 0 passing, 2 checking", ""]);
  assert.deepEqual(await of(prow("B", "never"), prow("C", "not_checked")), ["main: 0 passing, 2 not checked", ""]);
  assert.deepEqual(await of(prow("B", "never"), prow("C", "checking"), prow("D", "not_set_up"), prow("E", "checking"),
    prow("F", "not_checked"), pass), ["main: 1 passing, 2 checking, 3 not checked", ""]);
});

test("SPEC-0846 the Main popover: a row per project in order, words, details and green marks", async () => {
  const fix = item("F", { kind: "fixforward", progress: prog() });
  const rows = [failRow("Fixing", 7200, { fix_campaign: "F" }), failRow("Asking", 3600, { escalation: "ESC-4" }),
    failRow("Queued", 60, { fix_campaign: "G" }),
    prow("Moved", "not_checked", { checked_at: at(10800), reason: "main has changed" }),
    prow("Broken", "not_checked", { reason: "could not be read" }),
    prow("Fresh", "never"), prow("Cut", "never", { reason: "the last check did not finish" }),
    prow("Bare", "not_set_up", { reason: "no tests" }), prow("Lost", "not_set_up", { reason: "no repository" }),
    prow("Busy", "checking"), prow("Good", "passing", { checked_at: at(7200) })];
  const t = await homePage(hsnap({ active: [fix], main: { red: [], projects: rows } }));
  t.trigger("main:", "h-strip").click();
  const drawn = t.find("h-pv", (e) => e.classList.contains("mrow"));
  const want = [["Fixing failing", "since 2h"], ["Asking failing", "since 1h", "waiting for your answer: ESC-4"],
    ["Queued failing", "since 1m", "G"], ["Moved not checked since 3h ago", "main has changed"],
    ["Broken not checked", "could not be read"], ["Fresh never checked"],
    ["Cut never checked", "the last check did not finish"], ["Bare not set up (no tests)"],
    ["Lost not set up", "no repository"], ["Busy checking now"], ["Good passing", "checked 2h ago"]];
  assert.equal(drawn.length, rows.length);
  want.forEach((words, i) => {
    for (const word of words) assert.ok(drawn[i].textContent.includes(word), word + " in " + drawn[i].textContent);
  });
  assert.ok(t.text("h-pv").startsWith("Main"), t.text("h-pv"));
  const say = HOME.cardModel(fix, "active", { genMs: GEN }).say;
  assert.ok(say && drawn[0].textContent.includes(say), say + " in " + drawn[0].textContent);
  const stepped = (e) => !!(e.classList && e.classList.contains("steps")) || (e.children || []).some(stepped);
  assert.deepEqual(drawn.map(stepped), rows.map((r) => r.fix_campaign === "F"), "the fix item's steps");
  assert.ok(!drawn[0].textContent.includes("no fix yet"), drawn[0].textContent);
  assert.ok(!drawn[7].textContent.includes("no repository") && !drawn[7].textContent.endsWith("no tests"));
  const green = drawn.map((r) => r.children[0].children.some((c) => c.classList && c.classList.contains("gd")));
  assert.deepEqual(green, rows.map((r) => r.state === "passing"));
});

test("SPEC-0846 the Main popover with no project, and with the section in error", async () => {
  const panel = async (main) => {
    const t = await homePage(hsnap({ main }));
    t.trigger("main:", "h-strip").click();
    return t.text("h-pv");
  };
  assert.ok((await panel({ red: [], projects: [] })).includes("No projects are registered."));
  assert.ok((await panel({ error: "ValueError: x" })).includes("Main: unavailable"));
});

test("SPEC-0846 a failing row says which merges are held", async () => {
  const only = "Only P's merges are held. Fixes for this failure and docs-only merges still go through.";
  const also = "So does a change that does not touch the failing scheduled check's area.";
  const panel = async (over) => {
    const t = await homePage(hsnap({ main: { red: [], projects: [failRow("P", 60, over)] } }));
    t.trigger("main:", "h-strip").click();
    return t.text("h-pv");
  };
  const held = await panel({});
  assert.ok(held.includes(only) && !held.includes(also) && !held.includes("not held"), held);
  const untouched = await panel({ untouched_may_merge: true });
  assert.ok(untouched.includes(only + " " + also), untouched);
  const free = await panel({ held: false, untouched_may_merge: false });
  assert.ok(free.includes("P's merges are not held.") && !free.includes("Only P") && !free.includes(also), free);
});

test("home previews: slots, today, main, queue rows, delivered, park and needs list", async () => {
  const fix = item("F", { kind: "fixforward", progress: prog() });
  const t = await homePage(hsnap({ active: [item("A", { spec_id: "SPEC-1" }), fix], slots: { busy: 2, total: 4 },
    main: { red: [], projects: [failRow("P", 2520, { fix_campaign: "F" }), failRow("Z", 60)] },
    backlog: { rows: [qrow(1, { blocked_by: ["SPEC-1"], ready: false }), qrow(2, { blocked_by: ["SPEC-91"], ready: false }), qrow(3)] },
    delivered: [drow(1), drow(2, { state: "ABANDONED", flow: { loops: 0 } })],
    inbox: { escalations: ["a", "b"].map(E1), parks: [{ campaign: "PK", spec_id: "SPEC-7", spec_title: "Parked one",
      park: { reason: "rebase_conflict", detail: "conflict in x" }, fix: "nw campaign retry PK" }] },
    totals: { spend_today_usd: 9 } }));
  const see = (key, id, ...words) => {
    t.trigger(key, id).click();
    for (const word of words) assert.ok(t.text("h-pv").includes(word), key + ": " + word + " in " + t.text("h-pv"));
  };
  see("slots:", "h-strip", "2 of 4 campaign slots busy", "SPEC-1Building", "Flow across campaigns");
  see("cost:", "h-strip", "$9.00 today", "$3.00", "$1.00");
  see("main:", "h-strip", "Main", "P failing", "since 42m", "Z failing", "Only Z's merges are held",
    "no fix yet", "Open the failing check");
  see("q:Q1", "h-body", "Waits for", "Title A", "Place in the queue", "1 of 3", "queued 2m", "Open on the roadmap");
  see("q:Q2", "h-body", "Number 1 in the queue");
  see("q:Q3", "h-body", "A slot is free. It starts on the next pass.");
  see("done:D1", "h-body", "\u2713 Merged abcdef01", "1h", "$3.00", "\u21a9 2", "Open campaign page");
  see("done:D2", "h-body", "\u2717 Abandoned", "None");
  see("list:needs", "h-body", "3 need you", "Q a?", "rebase_conflict");
  t.find("h-pv", (e) => e.attrs["data-pv"] === "park:PK")[0].click();
  for (const word of ["Rebase conflict", "conflict in x", "nw campaign retry PK"]) assert.ok(t.text("h-pv").includes(word), word);
});

test("home item previews: every part for an active, a waiting and a conductor-parked card", async () => {
  const over = { progress: prog({ attempts: [back(1, 50), att(2)] }), size: "M" };
  const t = await homePage(hsnap({ active: [item("A", over)],
    waiting: [item("W", { ...over, state: "WAITING", wait_text: "a free slot", activity: null })],
    conductor_handling: [item("K", { ...over, state: "PARKED", park: { detail: "out of loops" }, activity: null })],
    backlog: { rows: ["A", "W", "K"].map((c, i) => qrow(i + 1, { spec_title: `After ${c}`, blocked_by: [`S-${c}`] })) } }));
  for (const [c, words] of [["A", ["Now", "Implementer", "35s of 45m", "x, high effort, run 003"]],
    ["W", ["Waiting for", "A free slot"]], ["K", ["Parked", "out of loops"]]]) {
    t.trigger("item:" + c).click();
    const pv = t.text("h-pv");
    for (const word of words.concat("Title " + c, "size M", "1m in this state", "Attempts: review score, pass line at 80",
      "Cost", "$1.00", "of $15, 2 runs", "Last moves", "1m ago", "spec review \u2192 build", "Queued behind it", "After " + c)) {
      assert.ok(pv.includes(word), c + ": " + word + " in " + pv);
    }
    assert.ok(t.find("h-pv", (e) => e.tag === "rect").length, "score bars");
  }
});

test("home preview: keyboard focus opens, Close and an outside click close and focus returns", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  t.trigger("item:A").fire("focus");
  await t.clock.advance(150, settle);
  assert.ok(t.text("h-pv").includes("Title A"));
  buttons(t, "Close")[0].click();
  assert.equal(t.text("h-pv"), "");
  assert.equal(t.doc.activeElement, t.trigger("item:A"));
  t.trigger("item:A").fire("mouseenter");
  await t.clock.advance(150, settle);
  t.doc.getElementById("h-pv").fire("click");
  t.doc.getElementById("h-pv").fire("mouseleave");
  await t.clock.advance(150, settle);
  assert.ok(t.text("h-pv").includes("Title A"), "a preview that is used stays");
  fireDoc(t, "click", t.doc.getElementById("h-strip"));
  assert.equal(t.text("h-pv"), "");
});

test("home trouble forms: runner preview alive and dead, stale lease, no heartbeat, reviews", async () => {
  const h = hsnap().health;
  const alive = await homePage(hsnap({ health: { ...h, runner: { ...h.runner, last_heartbeat_at: at(4) }, stewards: [{ address: "steward:x", pid: 3 }] },
    spec_reviews: [{ spec_id: "SPEC-6", status: "failed", duration_s: 90 }] }));
  alive.trigger("runner:", "h-strip").click();
  for (const word of ["Runner is alive", "4s before the last change", "Conductoron", "Project steward1 on", "up to date", "Takes new work", "herdr watch"]) {
    assert.ok(alive.text("h-pv").includes(word), word + " in " + alive.text("h-pv"));
  }
  assert.ok(alive.text("h-strip").includes("spec reviews 1"));
  alive.trigger("reviews:", "h-strip").click();
  assert.ok(alive.text("h-pv").includes("SPEC-6failed1m"), alive.text("h-pv"));

  const dead = (runner) => homePage(hsnap({ active: [item("A")], health: { ...h, runner } }));
  const t = await dead({ lease: { held: false }, last_heartbeat_at: at(840), command: "nw queue run --detach" });
  const copied = [], selected = [];
  t.env.copy = (text) => { copied.push(text); return true; };
  t.env.select = (node) => selected.push(node.textContent);
  t.trigger("runner:", "h-alarm").click();
  assert.ok(t.text("h-pv").includes("nw queue run --detach") && t.text("h-pv").includes("The runner stopped 14 minutes ago"));
  buttons(t, "Copy the command")[0].click();
  assert.deepEqual([copied.length, buttons(t, "Copied").length], [1, 1]);
  t.env.copy = () => false;
  t.trigger("runner:", "h-strip").click();
  buttons(t, "Copy the command")[0].click();
  assert.deepEqual(selected, ["nw queue run --detach"]);

  const stale = await dead({ lease: { held: true, stale: true }, last_heartbeat_at: at(600) });
  assert.ok(stale.text("h-alarm").includes("has not answered for 10m"), stale.text("h-alarm"));
  const silent = await dead({ lease: { held: false }, last_heartbeat_at: null });
  assert.ok(silent.text("h-alarm").includes("The runner is stopped") && !/\d[smh] ago/.test(silent.text("h-alarm")));
});

test("home: no access says so, and Retry polls again", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  t.script.push(() => resp(403, {}));
  await t.clock.advance(15000, settle);
  assert.ok(t.text("h-alarm").includes("This device may not see the dashboard."), t.text("h-alarm"));
  const calls = t.calls.length;
  t.find("h-alarm", (e) => e.tag === "button" && e.textContent === "Retry")[0].click();
  await settle();
  assert.ok(t.calls.length > calls);
});

test("home: a failed section says unavailable in its place", async () => {
  const bad = { error: "x" };
  const need = await homePage(hsnap({ inbox: { escalations: bad, parks: bad } }));
  assert.ok(need.text("h-body").includes("Escalations unavailable") && need.text("h-body").includes("Parked campaigns unavailable"));
  const t = await homePage(hsnap({ active: [item("A")], waiting: bad, conductor_handling: bad, backlog: bad, totals: bad }));
  assert.ok(t.text("h-body").includes("Waiting items are unavailable") && t.text("h-body").includes("Items the conductor has are unavailable"), t.text("h-body"));
  assert.ok(t.text("h-strip").includes("? queued") && t.text("h-strip").includes("? delivered today"), t.text("h-strip"));
  const none = await homePage(hsnap({ active: bad }));
  assert.ok(none.text("h-strip").includes("? running") && none.text("h-body").includes("Running items are unavailable"));
});

test("home clock: text ages advance under an open preview, which is not rebuilt", async () => {
  const h = hsnap().health;
  const t = await homePage(hsnap({ active: [item("A")], health: { ...h, runner: { lease: { held: false }, last_heartbeat_at: at(50) } },
    main: { red: [], projects: [failRow("P", 50)] }, spec_reviews: [{ spec_id: "SPEC-5", status: "running", started_at: at(50) }],
    backlog: { rows: [qrow(1, { age_s: 50 })] }, delivered: [drow(1, { finished_age_s: 50 })] }));
  t.trigger("reviews:", "h-strip").click();
  const [pv, drawn] = [t.doc.getElementById("h-pv"), t.doc.getElementById("h-pv").replaced];
  await t.clock.advance(12000, settle);
  assert.ok(pv.textContent.includes("SPEC-5running1m"), pv.textContent);
  assert.equal(pv.replaced, drawn);
  assert.ok(t.text("h-strip").includes("main failing: P, 1m") && t.text("h-alarm").includes("stopped 1m ago"), t.text("h-strip"));
  assert.ok(t.text("h-body").includes("1m in this state") || t.text("h-body").includes("2m"), t.text("h-body"));
  for (const key of ["q:Q1", "done:D1"]) {
    t.trigger(key).click();
    assert.ok(/(queued )?1m/.test(t.text("h-pv")), key + " " + t.text("h-pv"));
  }
});

test("home: keyboard focus stays on the same button of a needs bar across a refresh", async () => {
  const body = hsnap({ inbox: { escalations: [E1("a")], parks: [] } });
  const t = await homePage(body);
  const answer = () => t.find("h-body", (e) => e.tag === "button" && e.textContent === "Answer")[0];
  answer().focus();
  t.script.push(ok({ ...body, rev: "r2" }, GEN + 20000));
  await t.clock.advance(15000, settle);
  assert.equal(t.doc.activeElement, answer());
});

// ---- SPEC-0662: the one-screen campaign page -------------------------------------------------

const RUNPAGE = require(path.join(STATIC, "runpage.js"));
const stateOf = (t) => identOf(t, "ident-state").textContent;

test("SPEC-0662 the body has is-run while a campaign is shown; the state is plain sentence case", DRILL_SKIP, async () => {
  for (const [state, loop, said] of [["MERGED", null, "Merged"], ["HANDED_OFF", null, "Handed off"], ["PARKED", 3, "Parked"]]) {
    const d = drillDoc();
    d.state = { ...d.state, state, loop, park: null };
    d.handover = null;
    const t = await openDrill(d);
    assert.ok(t.doc.body.classList.contains("is-run"));
    assert.equal(stateOf(t), said);
    t.location.hash = "";
    t.app.route();
    assert.ok(!t.doc.body.classList.contains("is-run"));
  }
});

test("SPEC-0672 the campaign page has no Legend button", DRILL_SKIP, async () => {
  const t = await openDrill(drillDoc());
  assert.equal(t.doc.getElementById("drill-ident").find((e) => e.attrs["data-k"] === "ident-legend").length, 0);
  assert.ok(!paneText(t).includes("Legend") && !t.text("drill-ident").includes("Legend"));
});

test("SPEC-0662 the parked card has its actions, no title and no gauge", DRILL_SKIP, async () => {
  const d = parkDoc("boom: it broke", []);
  d.handover = { parked_at: "2026-09-23T10:00:00+00:00", owner: "conductor", waits_on: "conductor", rounds: [], loops: 3,
    loop_max: 3, estimated_usd: 0, resume_to: "IMPLEMENTING", modes: ["continue"], last_review: [], question: null,
    resume_at: null, word: null, decision: null, hold: null };
  const t = await openDrill(d);
  assert.equal(byClass(drillState(t), "handover").length, 1);
  assert.equal(byClass(drillState(t), "park-title").length, 0);
  assert.equal(byClass(drillState(t), "cost").length, 0);
  assert.equal(byClass(drillState(t), "park-cause").length, 1);
  assert.equal(byClass(drillState(t), "acts-bar").length, 1);
});

test("SPEC-0662 narrow: chart rows are the targets; their items push bar and decision items", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.state = { ...d.state, state: "GATING", park: null };
  d.handover = null;
  d.facts.decisions = [{ ts: d.facts.visits[0].start, seq: 1, by: "conductor", kind: "resume", text: "go on" }];
  const t = await openDrill(d);
  t.env.innerWidth = () => 390;
  t.doc.resize();
  const chart = () => t.doc.getElementById("drill-chart");
  const focusable = (cls) => chart().find((e) => e.classList.contains(cls) && e.attrs.tabindex !== undefined);
  for (const cls of ["tc-bar", "tc-mark", "tc-band"]) assert.equal(focusable(cls).length, 0, cls);
  assert.equal(flowCardOf(t).find((e) => e.classList.contains("run-mark") && e.attrs.tabindex !== undefined).length, 0);
  const rows = chart().find((e) => e.classList.contains("tc-row"));
  assert.ok(rows.length >= 2);
  rows[0].click();
  assert.equal(opened(t).type, "row");
  const entries = () => byClass(t.doc.getElementById("drill-pane"), "pane-row");
  assert.match(entries()[0].textContent, /^Round \d+ · \S/);
  entries()[0].click();
  assert.equal(opened(t).type, "bar");
  assert.equal(t.app.drill().stack.length, 2);
  const decisions = rows.at(-1);
  decisions.click();
  assert.equal(t.app.drill().stack.length, 1);
  assert.match(entries()[0].textContent, /· resume$/);
  entries()[0].click();
  assert.equal(opened(t).type, "decision");
  decisions.click();                                        // over a pushed entry: clears
  assert.equal(t.app.drill().stack.length, 0);
});

test("SPEC-0662 reviewer names: the three short ones, another persona spaced and capitalised", () => {
  assert.deepEqual(["conformance_reviewer", "test_reviewer", "adversarial_reviewer", "spec_fit"].map(RUNPAGE.personaName),
    ["Conformance", "Tests", "Adversarial", "Spec fit"]);
});

test("SPEC-0672 lines: blue along the main row, grey into Closing and to a step that did not run", () => {
  const ids = ["spec", "implement", "gates", "packet", "rev:test_reviewer", "collator", "close",
               "spec_review", "gate_triage", "review_triage", "divergence"];
  const boxes = ids.map((id) => ({ id, title: id, lines: ["x"], marks: [], time: null, off: id === "gate_triage" }));
  const svg = RUNPAGE.drawFlow(new Document([]), { boxes, kept: 5, back: null, letThrough: null, regate: null },
                               { width: 1200, height: 292 });
  const lines = svg.find((e) => e.classList.contains("run-line"));
  const into = lines.filter((e) => e.classList.contains("run-kept"))[0];
  assert.ok(into.classList.contains("is-carried"));
  assert.equal(into.attrs["stroke-width"], String(RUNPAGE.lineWidth(5)));
  assert.equal(lines.filter((e) => !e.classList.contains("is-carried")).length, 3);   // into Closing, two stems
});

const THREE = ["conformance_reviewer", "test_reviewer", "adversarial_reviewer"];
const NAMED = ["Conformance", "Tests", "Adversarial"];
/* a merged campaign with the three reviewers, one round for each { kept, triage } */
function reviewDoc(rounds) {
  const d = drillDoc();
  const visits = [], runs = [], reviews = [], loops = [], nodes = {};
  let minute = 0;
  const at = () => new Date(GEN + 60000 * (minute += 1)).toISOString();
  const visit = (phase, round, ids) => visits.push({ phase, round, start: at(), end: at(), runs: ids });
  const run = (id, persona, node) => {
    nodes[id] = node;
    runs.push({ run: id, persona, status: "done", verdict_status: "done" });
    return id;
  };
  rounds.forEach(({ kept, triage }, k) => {
    const n = k + 1;
    visit("implement", n, [run("i" + n, "implementer", "implement")]);
    const ids = THREE.map((p) => run(p + n, p, "reviewers"));
    if (triage) ids.push(run("rt" + n, "review_triager", "review_triage"));
    visit("review", n, ids);
    visit("close", n, []);
    const theirs = THREE.map((p) => ({ persona: p, run_id: p + n, verdict: "pass", score: 90, findings: 1,
                                       in_scope: 1, out_of_scope: 0 }));
    reviews.push({ loop: n, passed: true, score: 90, pass_score: 80, reviewers: theirs });
    loops.push({ loop: n, reviewers: theirs,
      packet: { acs: [], covered: 0, partial: 0, none: 0, prior: { open: 0, fixed: 0, waived: 0 } },
      collation: { raised: kept, in_scope: kept, merged: 0, out_of_scope: 0, out: [] } });
  });
  d.state = { ...d.state, state: "MERGED", park: null };
  d.handover = null;
  d.facts = { visits, rounds: reviews, gates: [] };
  d.flow = { ...d.flow, run_nodes: nodes, current_leaf: null, finished: true, findings: [
    { key: "k1", title: "one finding", severity: "major", status: "open", loops: [1], personas: THREE,
      node: "reviewers", detail: "d", files: [] }] };
  d.runs = runs;
  d.older_runs = [];
  d.artifacts = { loops, gaps: [] };
  return d;
}

test("SPEC-0672 a reviewer's preview shows the shown round's score, also after a round without a review", DRILL_SKIP, async () => {
  const d = reviewDoc([{ kept: 1 }, { kept: 1 }, { kept: 1 }]);
  d.facts.rounds.shift();                                   /* round 1 failed its gates: no review */
  d.facts.rounds.forEach((r, k) => r.reviewers.forEach((x) => { x.score = [71, 93][k]; }));
  const t = await openDrill(d);
  const says = () => {
    const node = runBox(t, "rev:" + THREE[0]);
    node.fire("mouseenter");
    return t.doc.getElementById("drill-tip").children.map((e) => e.textContent);
  };
  assert.equal(says()[1], "Score 93, pass");
  byKey(t, "drill-rounds", "round:2").fire("click");
  assert.equal(says()[0], "Conformance reviewer, round 2");
  assert.equal(says()[1], "Score 71, pass");
});

test("SPEC-0662 the three reviewers read by their short names in the drawing, the pane and previews", DRILL_SKIP, async () => {
  const t = await openDrill(reviewDoc([{ kept: 3 }]));
  const box = (p) => runBox(t, "rev:" + p);
  assert.deepEqual(THREE.map((p) => byClass(box(p), "run-title")[0].textContent), NAMED);
  const tip = (node) => {
    node.fire("mouseenter");
    const said = t.doc.getElementById("drill-tip").children.map((e) => e.textContent);
    node.fire("mouseleave");
    return said;
  };
  const all = NAMED.join(", ");
  assert.equal(tip(box(THREE[0]))[0], "Conformance reviewer, round 1");   // SPEC-0672
  const mark = flowCardOf(t).find((e) => e.attrs["data-k"] === "mark:test_reviewer:k1")[0];
  // SPEC-0672: the list's preview names the reviewers, a mark's says the status, as the mockup's
  assert.ok(tip(byKey(t, "drill-pane", "f:k1")).join("|").includes(all), tip(mark).join("|"));
  assert.ok(!tip(mark).join("|").includes(all), tip(mark).join("|"));
  const bar = t.doc.getElementById("drill-chart")
    .find((e) => (e.attrs["data-k"] || "").startsWith("visit:1:review:"))[0];
  // SPEC-0672: a bar's preview says its round, times and event lines, as the mockup's; no names
  assert.ok(!/_reviewer/.test(tip(bar).join("|")), tip(bar).join("|"));
  THREE.forEach((p, k) => {
    box(p).click();
    assert.deepEqual(runsOf(t), [NAMED[k]]);                // the reviewer item's run row
    assert.ok(paneText(t).includes(NAMED[k] + " reviewer, round 1"), paneText(t));   // SPEC-0672: the heading
    assert.ok(!/_reviewer|conformance reviewer|test reviewer|adversarial reviewer/.test(paneText(t)), paneText(t));
  });
  byKey(t, "drill-pane", "f:k1").click();                   // the finding's row, then its item
  assert.ok(paneText(t).includes("from " + NAMED.join(" and ")), paneText(t));   // SPEC-0672: the sub-line
});

// SPEC-0672: the width follows the collation; the line is always carried, as the mockup draws it.
test("SPEC-0662 the Collator to Triage line takes its width from the campaign's collation and is always carried", DRILL_SKIP, async () => {
  const t = await openDrill(reviewDoc([{ kept: 6, triage: true }, { kept: 4 }, { kept: 0 }]));
  const line = () => svgIn(t).find((e) => e.classList.contains("run-kept"))[0];
  const seen = () => [line().attrs["stroke-width"], line().classList.contains("is-carried")];
  assert.deepEqual(seen(), ["1.5", true]);                  // none kept, Triage not needed
  roundsOf(t)[1].click();
  assert.ok(runBox(t, "review_triage").textContent.includes("no waivers"));   // SPEC-0672: the idle box
  assert.deepEqual(seen(), [String(RUNPAGE.lineWidth(4)), true]);
  roundsOf(t)[0].click();
  assert.deepEqual(seen(), [String(RUNPAGE.lineWidth(6)), true]);
});

test("SPEC-0662 a redraw on resize keeps the scroll positions and focus of the drawing and the chart", DRILL_SKIP, async () => {
  const t = await openDrill(reviewDoc([{ kept: 3 }]));
  const chart = () => t.doc.getElementById("drill-chart");
  for (const [host, key] of [[flowCardOf(t), "box:implement"], [chart(), "visit:1:implement:"]]) {
    /* a browser that lays the host out empty forgets where it was */
    const real = host.replaceChildren.bind(host);
    host.replaceChildren = (...nodes) => { real(...nodes); host.scrollLeft = 0; host.scrollTop = 0; };
    const find = () => host.find((e) => (e.attrs["data-k"] || "").startsWith(key))[0];
    const before = find();
    before.focus();
    host.scrollLeft = 77;
    host.scrollTop = 33;
    host.clientWidth = 1600;
    host.clientHeight = 400;
    t.doc.resize();
    assert.notEqual(find(), before, key);                   // it was redrawn
    assert.deepEqual([host.scrollLeft, host.scrollTop], [77, 33], key);
    assert.equal(t.doc.activeElement, find(), key);
  }
});

test("SPEC-0672: no back link, Legend or Round label; the campaign page's markup says the hint", () => {
  const read = (n) => require("node:fs").readFileSync(require("node:path").join(
    __dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static", n), "utf8");
  const html = read("index.html"), app = read("app.js");
  assert.ok(!html.includes("drill-back") && !html.includes("drill-legend"));
  assert.ok(html.includes("hover a bar for what happened, click it for the runs"));
  assert.ok(!app.includes('"Round")') && !app.includes("renderLegend"));
  assert.ok(app.includes("if (!bar && !narrow()) return;"));        // a decision opens nothing on a computer
});

test("SPEC-0672: the cost as figure and cap, rounded times, the idle Triage and Merged's checks", () => {
  assert.deepEqual([59.4, 89, 297, 2701, 5636].map(RUNPAGE.dur), ["59s", "1m", "5m", "45m", "1h 34m"]);
  const id = RUNPAGE.runModel({ campaign: "c", state: { state: "MERGED", cost_usd: 2.87, cap_usd: 15 } }).identity;
  assert.deepEqual([id.spent, id.of, id.costTip[0]], ["$2.87", "of $15", "$2.87 of the $15.00 cap"]);
});

test("SPEC-0672: a diamond at desktop width leaves the opened item and its way back alone", DRILL_SKIP, async () => {
  const d = drillDoc();
  d.facts.decisions = [{ ts: d.facts.visits[0].start, seq: 1, by: "conductor", kind: "resume", text: "go on" }];
  const t = await openDrill(d);
  const chart = () => t.doc.getElementById("drill-chart");
  chart().find((e) => e.classList.contains("tc-bar"))[0].click();
  assert.equal(t.app.drill().stack.length, 1);
  chart().find((e) => e.classList.contains("tc-mark") && e.attrs.tabindex !== undefined)[0].click();
  assert.equal(t.app.drill().stack.length, 1);
  assert.equal(opened(t).type, "bar");
  byKey(t, "drill-pane", "back").click();                   // the way back still works
  assert.equal(t.app.drill().stack.length, 0);
});

/* SPEC-0672: every kind of preview in the mockup's words, on hand-made values */
function previewDoc() {
  const d = reviewDoc([{ kept: 2 }, { kept: 1, triage: true }]);
  const ms = (iso, plus = 0) => new Date(Date.parse(iso) + plus * 1000).toISOString();
  const V = d.facts.visits, find = (phase, n) => V.find((v) => v.phase === phase && v.round === n);
  const run = (id, more) => Object.assign(d.runs.find((r) => r.run === id), more);
  V.unshift({ phase: "spec", round: 1, start: ms(new Date(GEN).toISOString()), end: ms(new Date(GEN).toISOString(), 60), runs: ["sw", "sr"] });
  for (const [id, node] of [["sw", "spec_write"], ["sr", "spec_review"], ["gt", "gate_triage"]]) {
    d.flow.run_nodes[id] = node;
    d.runs.push({ run: id, status: "done", verdict_status: "approve", duration_s: 60, cost_usd: 0.25 });
  }
  for (const n of [1, 2]) {
    const built = find("implement", n);
    V.splice(V.indexOf(built) + 1, 0, { phase: "gate", round: n, start: built.end, end: ms(built.end, 60), runs: n === 1 ? ["gt"] : [] });
    d.facts.gates.push({ ts: ms(built.end, 30), ok: n === 2, checks: [] });
    run("i" + n, { duration_s: 60, cost_usd: 1.5, timed_out: n === 2 });
  }
  run("rt2", { duration_s: 60, cost_usd: 0.5 });
  d.artifacts.loops[0].packet.prior = { open: 3, fixed: 2, waived: 1 };
  d.artifacts.loops[0].collation = { raised: 7, in_scope: 2, merged: 4, out_of_scope: 1, out: [] };
  const built = find("implement", 1);
  d.facts.lines = [
    { ts: built.start, kind: "spec_accepted", text: "the spec was accepted" },
    ...["first", "second", "third"].map((t, k) => ({ ts: ms(built.start, 1 + k), kind: "note", text: t })),
    { ts: ms(built.start, 9), kind: "note", text: "unused", line: "y".repeat(131) }];
  return d;
}
const tipOf = (t, node) => {
  node.fire("mouseenter");
  const said = t.doc.getElementById("drill-tip").children.map((e) => e.textContent);
  node.fire("mouseleave");
  return said;
};

test("SPEC-0672 previews: the mockup's words for each box", DRILL_SKIP, async () => {
  const t = await openDrill(previewDoc());
  const rounds = {
    1: [["spec", ["Spec", /^1m, \$0\.50$/]],
        ["implement", ["Implement, round 1", "1m, $1.50", "done"]],
        ["gates", ["Gates, round 1", "Failed after 1m"]],
        ["packet", [/^Review packet, /, "What every reviewer is given", "Earlier findings: 3 open, 2 fixed, 1 waived"]],
        ["collator", [/, round 1$/, "7 findings came in", "4 merged as duplicates", "1 out of scope", "2 kept"]],
        ["gate_triage", [/, round 1$/, "The final checks failed, so it worked out why", "1m, $0.25"]],
        ["review_triage", ["Review triage, round 1", "The triager had nothing to sort, so findings passed straight on"]],
        ["divergence", ["Divergence check", "Steps in when fix rounds keep raising new problems. It did not here"]],
        ["close", ["Closing", "1m of final checks, rebase and merge"]]],
    2: [["gates", ["Gates, round 2", "Passed in 1m"]],
        ["gate_triage", ["Gate triage", "Runs when a gate fails. No gate failed in this round"]],
        ["review_triage", ["Review triage, round 2", /, each with a reason$/]]],
  };
  for (const [n, rows] of Object.entries(rounds)) {
    roundsOf(t)[n - 1].click();
    for (const [id, want] of rows) {
      const said = tipOf(t, byKey(t, "drill-draw", "box:" + id));
      assert.equal(said.length, want.length, id + ": " + said.join(" | "));
      want.forEach((w, k) => (w instanceof RegExp ? assert.match(said[k], w, id) : assert.equal(said[k], w, id)));
    }
  }
});

test("SPEC-0672 previews: a finding's second line in the list and on a mark; a bar's event lines", DRILL_SKIP, async () => {
  const t = await openDrill(previewDoc());
  assert.deepEqual(tipOf(t, byKey(t, "drill-pane", "f:k1")), ["one finding", "major, " + NAMED.join(", ")]);
  roundsOf(t)[0].click();
  const mark = flowCardOf(t).find((e) => e.attrs["data-k"] === "mark:test_reviewer:k1")[0];
  assert.deepEqual(tipOf(t, mark), ["one finding", "major, open"]);
  const bar = (start) => tipOf(t, barsOf(t).find((b) => b.attrs["data-k"].startsWith(start)));
  const built = bar("visit:1:implement:");
  assert.equal(built[0], "Implement, round 1");
  assert.match(built[1], / to .*, 1m$/);
  assert.deepEqual(built.slice(2), ["second", "third", "y".repeat(130) + "…"]);    // last three, cut at 130
  const spec = bar("visit:1:spec:");
  assert.ok(spec.includes("the spec was accepted") && !built.includes("the spec was accepted"), spec.join(" | "));
  assert.ok(bar("visit:2:implement:").includes("Timed out"));
});

test("SPEC-0673 card text: a step is named only when it ran or passed", () => {
  const why = (over, row = {}) => card({ progress: prog({ attempts: [], ...over }), ...row }).why;
  assert.equal(why({ at: null, ran: [] }), "No step has run yet");
  assert.equal(why({ at: null, ran: ["spec"] }), "");
  assert.equal(why({ at: "build", ran: ["spec", "build"] }), "The spec was accepted");
  assert.equal(why({ at: "build", ran: ["build"] }), "");
  assert.equal(why({ at: "tests", ran: ["build", "tests"] }), "The build is ready");
  assert.equal(why({ at: "tests", ran: ["tests"] }), "");
  assert.equal(why({ at: "review", tests_passed: true }), "The tests passed");
  assert.equal(why({ at: "review" }), "");
  assert.equal(why({ at: "close" }), "");
  assert.equal(why({ at: "close", tests_passed: true }), "The tests passed");
  const passed = [att(1, null, 88)];
  assert.equal(why({ at: "close", ran: ["build", "review", "close"], attempts: passed }), "Review passed with 88");
  assert.equal(why({ at: "close", ran: ["build", "close"], attempts: passed }), "");
  assert.equal(why({ at: "close", ran: ["review"], attempts: [att(1, "closing", 88)] }), "");
  for (const progress of [{ error: "RuntimeError: boom" }, null]) assert.equal(card({ progress }).why, "");
});

test("SPEC-0673 medium card with no text: the queued count stands alone", async () => {
  const mute = (id) => item(id, { spec_id: `SPEC-${id}`, progress: prog({ at: "review", attempts: [] }) });
  const rows = ["1", "2", "3", "4", "5", "6", "7", "8"].map(mute);
  const q = (n) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`, project: "P",
    blocked_by: ["SPEC-1"], ready: false, why: "x" });
  const t = await homePage(hsnap({ active: rows, backlog: { rows: [q(1), q(2)] } }), 1440);
  const lines = t.cls("h-body", "it").map((c) => c.find((e) => e.classList.contains("full") && e.classList.contains("mu"))[0])
    .filter(Boolean).map((e) => e.textContent);
  assert.equal(lines.length, 8, "medium cards");
  assert.deepEqual(lines.filter(Boolean), ["2 queued behind it"]);
});

test("SPEC-0673 delivered preview: the title counts its rows and every item is a row", async () => {
  const t = await homePage(hsnap({ delivered: Array.from({ length: 23 }, (_, i) => drow(i + 1)) }));
  t.trigger("list:d").click();
  assert.ok(t.text("h-pv").includes("23 delivered in the last 24 hours"), t.text("h-pv"));
  assert.equal(t.cls("h-pv", "ls")[0].children.length, 23);
});

test("SPEC-0673 preview list: how many rows are below, on opening and on scroll", async () => {
  assert.equal(HOME.rowsBelow([30, 60, 90], 0, 90), 0, "all fit");
  assert.equal(HOME.rowsBelow([30, 60, 90, 120], 0, 60), 2);
  assert.equal(HOME.rowsBelow([30, 60, 90, 120], 60, 60), 0, "at the bottom");
  const t = await homePage(hsnap({ delivered: Array.from({ length: 23 }, (_, i) => drow(i + 1)) }));
  const proto = Object.getPrototypeOf(t.doc.getElementById("h-pv"));
  let height = 390;
  Object.defineProperty(proto, "clientHeight", { configurable: true, get() { return height; } });
  t.doc.layout = (e) => {
    const list = e.parentNode && e.parentNode.classList.contains("ls") ? e.parentNode : null;
    const bottom = list ? (list.children.indexOf(e) + 1) * 30 - (list.scrollTop || 0) : 0;
    return { top: 0, bottom, left: 0, right: 0, width: 0, height: 0 };
  };
  try {
    t.trigger("list:d").click();
    const ls = () => t.cls("h-pv", "ls")[0];
    const line = () => t.cls("h-pv", "ls-more")[0];
    assert.equal(line().textContent, "10 more below, scroll to see them");
    assert.ok(!line().classList.contains("none") && !line().classList.contains("end"));
    ls().scrollTop = 270;
    ls().fire("scroll");
    assert.equal(line().textContent, "1 more below, scroll to see it");
    ls().scrollTop = 300;
    ls().fire("scroll");
    assert.equal(line().textContent, "");
    assert.ok(line().classList.contains("end") && !line().classList.contains("none"), "keeps its height");
    ls().scrollTop = 270;                                    // a new document: the list is rebuilt
    ls().fire("scroll");
    const before = ls();
    t.script.push(ok(hsnap({ rev: "r2", delivered: Array.from({ length: 24 }, (_, i) => drow(i + 1)) }), GEN + 20000));
    await t.clock.advance(15000, settle);
    assert.notEqual(ls(), before);
    assert.equal(ls().scrollTop, 270, "the position is kept");
    assert.equal(line().textContent, "2 more below, scroll to see them", "counted at that position");
    height = 2000;                                           // every row fits
    ls().scrollTop = 0;
    ls().fire("scroll");
    assert.ok(line().classList.contains("none"));
  } finally {
    delete proto.clientHeight;
  }
});

test("SPEC-0673 a tab shown again is marked old until a check succeeds", async () => {
  const banner = (t) => (t.doc.getElementById("banner").classList.contains("hidden") ? "" : t.text("banner"));
  const greyed = (t) => t.doc.getElementById("main").classList.contains("greyed");
  const loading = () => resp(503, { loading: true });
  for (const answer of [ok(snap({ rev: "r2" }), GEN + 130000), () => resp(304, null, { date: GEN + 130000 })]) {
    const t = setup();
    t.script.push(ok(snap(), GEN + 5000));
    t.app.start();
    await t.app.idle();
    t.doc.setHidden(true);
    await t.clock.advance(120000, settle);
    let release;
    t.script.push(() => new Promise((r) => { release = r; }));
    t.doc.setHidden(false);
    const old = `No update for 120 s: data as of ${hms(GEN + 5000)}.`;
    assert.equal(banner(t), old, "before any answer");
    assert.ok(greyed(t));
    release(loading());
    await settle();
    assert.equal(banner(t), old, "still, while loading");
    assert.ok(greyed(t));
    t.script.push(answer);
    await t.clock.advance(2000, settle);
    assert.equal(banner(t), "");
    assert.ok(!greyed(t));
  }
});

test("SPEC-0673 the main page's alarm bar says the data's time", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  t.doc.setHidden(true);
  await t.clock.advance(120000, settle);
  t.script.push(() => resp(503, { loading: true }));
  t.doc.setHidden(false);
  const want = `\u2016 No new data for 2m.What you see is old: data as of ${hms(GEN + 5000)}.Retry`;
  assert.equal(t.text("h-alarm"), want);
  await settle();
  assert.equal(t.text("h-alarm"), want);
  await t.clock.advance(2000, settle);                       // the default answer is a 304
  assert.equal(t.text("h-alarm"), "");
});

// ---- SPEC-0692: the project tag and both numbers on every item ----------------------------

const NAMES = require(path.join(STATIC, "worknames.js"));
const ident = (project, idea, spec, more = {}) => ({ project, kind: "work", idea_id: idea, spec_id: spec, ...more });
const SLOTS = { "Meta-Tools": 1, boardwright: 2, "comfort-assistant": 3 };

test("SPEC-0692 names: the parts are separate and a row without a project reads no project", () => {
  const doc = new Document([]);
  assert.equal(NAMES.workName(ident("P", "IDEA-1132", "none")), "IDEA-1132 / no spec yet");
  assert.equal(NAMES.workName(ident("P", "none", "none", { kind: "repair" }), "revert #4"), "revert #4");
  const name = NAMES.nameNode(doc, ident("P", "IDEA-1630", "SPEC-0655"));
  assert.deepEqual(name.children.filter((c) => c.nodeType === 1).map((c) => c.textContent), ["IDEA-1630 /", "SPEC-0655"]);
  const tag = NAMES.tagNode(doc, "boardwright", SLOTS);
  assert.ok(tag.classList.contains("pj-s2") && tag.textContent === "boardwright");
  const none = NAMES.tagNode(doc, "not recorded", SLOTS);
  assert.equal(none.textContent, "no project");
  assert.equal(none.classList.toString(), "pj");
});

test("SPEC-0692 waits: each kind reads from the ref keys, a target of another project tagged", () => {
  const q = (campaign, position, refs, over = {}) => ({ campaign, position, project: "comfort-assistant",
    ready: false, why: "spec status is draft", blocked_by: refs ? ["waiting on x (y)"] : ["spec status is draft"],
    identity: ident("comfort-assistant", "IDEA-9", "none", refs ? { refs } : {}), ...over });
  const bw = ident("boardwright", "IDEA-2", "BOARDWRIGHT-0002");
  const own = ident("comfort-assistant", "IDEA-3", "SPEC-3");
  const view = HOME.homeView(hsnap({
    active: [item("R", { spec_id: "BOARDWRIGHT-0002", project: "boardwright", identity: bw })],
    needs_you: [item("Y", { spec_id: "SPEC-3", project: "comfort-assistant", identity: own })],
    backlog: { count: 4, rows: [q("a", 1, { "BOARDWRIGHT-0002": bw }), q("b", 2, { "SPEC-3": own }),
                                q("c", 3, { "SPEC-77": ident("comfort-assistant", "not recorded", "SPEC-77") }),
                                q("d", 4, null)] },
  }));
  assert.deepEqual(view.queue.map((x) => [x.kind, x.say]), [["run", "IDEA-2 / BOARDWRIGHT-0002"],
    ["you", "waits for you"], ["why", "no idea / SPEC-77"], ["why", "spec status is draft"]]);
  assert.deepEqual(view.queue.map((x) => x.target && x.target.tag), ["boardwright", null, null, null]);
});

test("SPEC-0692 home: cards, rows and hover cards show the tag and both numbers", async () => {
  const who = ident("Meta-Tools", "IDEA-1630", "SPEC-0655");
  const t = await homePage(hsnap({ project_slots: SLOTS,
    active: [item("A", { project: "Meta-Tools", identity: who })],
    delivered: [item("D", { state: "MERGED", finished_age_s: 100, identity: who })],
    backlog: { count: 1, rows: [{ campaign: "Q", position: 1, project: "boardwright", blocked_by: [], ready: true,
                                  identity: ident("boardwright", "IDEA-2", "none") }] },
    spec_reviews: [{ spec_id: "SPEC-0655", status: "failed", identity: who }],
    main: { red: [{ project: "boardwright", fix_campaign: null, opened_at: at(60), failing: [] }] } }));
  const body = t.doc.getElementById("h-body");
  assert.deepEqual(byClass(body, "pj").map((e) => e.textContent), ["Meta-Tools", "boardwright", "Meta-Tools"]);
  assert.deepEqual(byClass(body, "nm").map((e) => e.textContent),
                   ["IDEA-1630 / SPEC-0655", "IDEA-2 / no spec yet", "IDEA-1630 / SPEC-0655"]);
  assert.doesNotMatch(body.textContent, /ago|S-A|S-D/);
});

test("SPEC-0692 home: a row without identity shows what it showed", async () => {
  const t = await homePage(hsnap({ active: [item("A")] }));
  const body = t.doc.getElementById("h-body");
  assert.equal(byClass(body, "pj").length, 0);
  assert.match(body.textContent, /S-A/);
});

test("SPEC-0692 tab title: named once the campaign loads, restored on leaving", async () => {
  for (const [identity, label, want] of [
    [ident("Meta-Tools", "IDEA-1630", "SPEC-0655"), "SPEC-0655", "IDEA-1630 / SPEC-0655"],
    [ident("Meta-Tools", "IDEA-1132", "none"), "IDEA-1132", "IDEA-1132 / no spec yet"],
    [ident("Meta-Tools", "none", "none", { kind: "repair" }), "fixforward:abc#31", "fixforward #31"],
  ]) {
    const t = setup({ hash: "#/c/C1" });
    const doc = { schema: "nw.dashboard.campaign.v1", campaign: "C1", project_slots: SLOTS,
                  state: { state: "MERGED", label, identity } };
    const answer = (url) => (url.includes("/api/campaigns/") ? resp(200, doc, {}) : resp(200, snap(), {}));
    for (let i = 0; i < 8; i++) t.script.push((() => { const at = i; return () => answer(t.calls[at].url); })());
    t.app.start();
    assert.equal(t.doc.title, "C1 \u00b7 nightwright");
    for (let i = 0; i < 4; i++) await settle();
    assert.equal(t.doc.title, `${want} \u00b7 Meta-Tools \u00b7 nightwright`);
    t.location.hash = "";
    t.env.document.title = t.doc.title;
    t.app.route();
    assert.equal(t.doc.title, "nightwright");
  }
});

test("SPEC-0692 inbox card and campaign header: tag and name, the link unchanged", async () => {
  const who = ident("Meta-Tools", "IDEA-1630", "SPEC-0655");
  const t = await homePage(hsnap({ project_slots: SLOTS, inbox: { parks: [], escalations: [
    { ...E1("ESC-1"), label: "SPEC-0655", identity: who }] } }));
  t.trigger("esc:ESC-1").click();
  const pv = t.doc.getElementById("h-pv");
  assert.deepEqual(byClass(pv, "nm").map((e) => e.textContent).slice(0, 1), ["IDEA-1630 / SPEC-0655"]);
  assert.equal(byClass(pv, "pj")[0].textContent, "Meta-Tools");
});

/* every surface of the spec's table, each item with its own numbers so a missing one is seen */
const SURF = (n, project = "Meta-Tools") => ident(project, `IDEA-${n}`, `SPEC-${n}`);
const NAME_OF = (n) => `IDEA-${n} / SPEC-${n}`;
const pairsIn = (node) => ({ tags: byClass(node, "pj").map((e) => e.textContent),
                             names: byClass(node, "nm").map((e) => e.textContent) });

function surfaces() {
  const wait = { blocked_by: ["waiting on SPEC-11 (accepted)"], ready: false,
                 identity: ident("Meta-Tools", "IDEA-15", "SPEC-15", { refs: { "SPEC-11": SURF(11) } }) };
  const park = item("P", { state: "PARKED", park: { reason: "human" }, identity: SURF(13) });
  const esc = { ...E1("ESC-1"), identity: SURF(12) };
  return hsnap({ project_slots: SLOTS,
    active: [item("A", { spec_id: "SPEC-11", project: "Meta-Tools", identity: SURF(11), gate_hold: { pool: "local", progress: { percent: 5 } } })],
    waiting: [item("W", { identity: SURF(14) })],
    needs_you: [park],
    inbox: { escalations: [esc], parks: [park],
             auto_applied: [{ ...E1("ESC-9"), campaign: "C-9", auto_answer: "go", identity: SURF(19) }] },
    backlog: { count: 1, rows: [{ campaign: "Q", position: 1, project: "Meta-Tools", ...wait }] },
    delivered: [item("D", { state: "MERGED", finished_age_s: 100, cost_usd: 2, identity: SURF(16) })],
    spec_reviews: [{ spec_id: "SPEC-17", status: "failed", identity: SURF(17) }],
    main: { red: [{ project: "boardwright", fix_campaign: "A", opened_at: at(60), failing: [] }],
            projects: [failRow("boardwright", 60, { fix_campaign: "A" })] },
    gate_pools: { local: { slots: 2, held: 1 }, workers: [], gate_jobs: [{ job: "j1", project: "comfort-assistant", branch: "b", where: "local" }] },
    totals: { spend_today_usd: 3 } });
}

test("SPEC-0692 surfaces: the page, every hover card and every list name the item and its project", async () => {
  const t = await homePage(surfaces());
  const body = t.doc.getElementById("h-body");
  const bar = byClass(body, "need-bar")[0];
  assert.deepEqual(pairsIn(bar), { tags: ["Meta-Tools"], names: [NAME_OF(12)] });
  const cards = byClass(body, "it").map((c) => pairsIn(c).names.join());
  assert.ok(cards.includes(NAME_OF(11)) && cards.includes(NAME_OF(14)), cards.join("|"));
  byClass(body, "it").forEach((c) => assert.deepEqual(pairsIn(c).tags.length, 1));

  const shown = (key) => { t.app.open(key); return pairsIn(t.doc.getElementById("h-pv")); };
  const has = (key, tags, names) => {
    const got = shown(key);
    names.forEach((n) => assert.ok(got.names.includes(NAME_OF(n)), `${key}: ${NAME_OF(n)} not in ${got.names}`));
    tags.forEach((p) => assert.ok(got.tags.includes(p), `${key}: ${p} not in ${got.tags}`));
    /* a wait target of the same project carries no tag */
    assert.equal(got.tags.length >= got.names.length, key !== "list:q", `${key}: ${got.tags} / ${got.names}`);
  };
  has("item:A", ["Meta-Tools"], [11, 15]);                       // its own, and what is queued behind it
  has("park:P", ["Meta-Tools"], [13]);
  has("esc:ESC-1", ["Meta-Tools"], [12]);
  has("q:Q", ["Meta-Tools"], [15, 11]);                          // itself and what it waits on
  has("done:D", ["Meta-Tools"], [16]);
  has("main:", ["boardwright", "Meta-Tools"], [11]);             // the red project and its fix
  has("reviews:", ["Meta-Tools"], [17]);
  has("list:q", ["Meta-Tools"], [15, 11]);
  has("list:d", ["Meta-Tools"], [16]);
  has("list:needs", ["Meta-Tools"], [12, 13]);
  has("cost:", ["Meta-Tools"], [11, 14, 16]);
  has("slots:", ["Meta-Tools"], [11]);
  has("gates:", ["Meta-Tools", "comfort-assistant"], [11]);
  const gates = shown("gates:");
  assert.equal(gates.tags.length, gates.names.length + 1);       // the gate job: a tag only
});

test("SPEC-0692 surfaces: the running 'more' list names each folded card", async () => {
  const rows = Array.from({ length: 30 }, (_, i) => item(`M${i}`, { identity: SURF(100 + i) }));
  const t = await homePage(hsnap({ project_slots: SLOTS, active: rows }));
  t.app.open("list:cards");
  const got = pairsIn(t.doc.getElementById("h-pv"));
  assert.ok(got.names.length > 0 && got.names.every((n) => /^IDEA-1\d\d \/ SPEC-1\d\d$/.test(n)), got.names.join());
  assert.equal(got.tags.length, got.names.length);
});

test("SPEC-0692 inbox card: tag and name in the head, the link opens the same campaign", async () => {
  const t = await homePage(surfaces());
  t.app.open("auto:");
  const head = byClass(t.doc.getElementById("h-pv"), "head")[0];
  assert.deepEqual(pairsIn(head), { tags: ["Meta-Tools"], names: [NAME_OF(19)] });
  const link = byClass(head, "camp")[0];
  assert.equal(link.textContent, NAME_OF(19));
  link.click();
  assert.equal(t.location.hash, "#/c/C-9");
});

test("SPEC-0692 waits: queued, idea and cross-project targets; another project's id is not it", async () => {
  const q = (campaign, position, refs, over = {}) => ({ campaign, position, project: "comfort-assistant",
    ready: false, why: "w", blocked_by: ["waiting on x (y)"],
    identity: ident("comfort-assistant", `IDEA-${position}`, "none", { refs }), ...over });
  const elsewhere = ident("boardwright", "IDEA-30", "SPEC-30");
  const theirs = ident("Meta-Tools", "IDEA-31", "SPEC-30");
  const ahead = ident("comfort-assistant", "IDEA-1", "none");
  const byIdea = ident("comfort-assistant", "IDEA-40", "SPEC-40");
  const body = hsnap({ project_slots: SLOTS, slots: { busy: 0, total: 1 },
    active: [item("R", { spec_id: "SPEC-30", project: "Meta-Tools", identity: theirs }),
             item("I", { project: "comfort-assistant", identity: byIdea })],
    backlog: { count: 6, rows: [
      q("first", 1, {}, { identity: ahead, blocked_by: [], ready: true }),
      q("b", 2, { first: ahead }),
      q("c", 3, { "SPEC-30": elsewhere }),
      q("d", 4, { "IDEA-40": byIdea }),
      q("e", 5, {}, { blocked_by: [], ready: true }),
    ] } });
  const view = HOME.homeView(body);
  assert.deepEqual(view.queue.map((x) => [x.kind, x.on, x.say]), [
    ["next", null, "starts next"],
    ["queue", "first", "IDEA-1 / no spec yet"],
    ["why", null, "IDEA-30 / SPEC-30"],                 // R holds SPEC-30 in another project
    ["run", "I", "IDEA-40 / SPEC-40"],
    ["slot", null, "a free slot"]]);
  assert.deepEqual(view.queue.map((x) => x.target && x.target.tag), [null, null, "boardwright", null, null]);
  const t = await homePage(body);
  const rows = ["q:first", "q:b", "q:c", "q:e"].map((k) => t.trigger(k).textContent);
  assert.ok(rows[0].includes("starts next"), rows[0]);
  assert.ok(rows[1].includes("waits for IDEA-1 / no spec yet"), rows[1]);
  assert.ok(rows[2].includes("waits for boardwrightIDEA-30 / SPEC-30"), rows[2]);
  assert.ok(/free slot/.test(rows[3]), rows[3]);
});

test("SPEC-0692 fitDock: a preview's anchor is on the page after rows are replaced and trimmed", async () => {
  const oneLine = (e) => e.classList.contains("q") && !e.find((c) => c.classList.contains("tx")).length;
  const sizes = {
    clientWidth() { return this.classList.contains("cols") || this.classList.contains("q") ? 300 : 0; },
    scrollWidth() { return oneLine(this) ? 500 : 300; },
    clientHeight() { return this.classList.contains("cols") ? 100 : 0; },
    scrollHeight() { return this.classList.contains("cols") ? this.children.length * 60 : 0; },
  };
  Object.keys(sizes).forEach((k) => Object.defineProperty(Element.prototype, k, { get: sizes[k], configurable: true }));
  try {
    const rows = Array.from({ length: 30 }, (_, i) => ({ campaign: `Q${i}`, position: i + 1, project: "Meta-Tools",
      blocked_by: [], ready: true, identity: SURF(200 + i) }));
    const done = Array.from({ length: 30 }, (_, i) => item(`D${i}`, { state: "MERGED", finished_age_s: i, identity: SURF(300 + i) }));
    const running = Array.from({ length: 8 }, (_, i) => item(`A${i}`));
    const t = await homePage(hsnap({ project_slots: SLOTS, active: running, delivered: done,
                                     backlog: { count: 30, rows } }));
    const body = t.doc.getElementById("h-body");
    const drawn = byClass(body, "q");
    assert.ok(drawn.length && drawn.every((r) => !oneLine(r)), "the two-line path ran");
    const last = byClass(body, "cols")[0].children.length;
    assert.ok(last < 30 && !body.find((e) => e.attrs["data-pv"] === `q:Q${last}`).length, "the trim ran");
    for (const key of ["list:q", "list:d", "q:Q0", "done:D0"]) {
      t.app.open(key);
      const on = body.find((e) => e.classList.contains("on"));
      assert.deepEqual(on.map((e) => e.attrs["data-pv"]), [key], key);
    }
    /* a row trimmed off the page, opened from the list, keeps the list's anchor */
    t.app.open("list:q");
    byClass(t.doc.getElementById("h-pv"), "ls")[0].find((e) => e.attrs["data-pv"] === `q:Q29`)[0].click();
    assert.deepEqual(body.find((e) => e.classList.contains("on")).map((e) => e.attrs["data-pv"]), ["list:q"]);
  } finally {
    Object.keys(sizes).forEach((k) => delete Element.prototype[k]);
  }
});

/* ---- SPEC-0717: Add to queue on idea blocks and group ideas ---- */

const QPLAN = { summary: "Add the idea to the queue", effects: ["A slot is free."], plan_token: "7.tok" };
const QDONE = "IDEA-3017-20261226-aaaa";
const QMSG = `Added to queue as ${QDONE}`;
const addOf = (id) => ({ action: { kind: "add", idea: id } });
/* the ideas fixture, only `ids` of the group's ideas offered; `unknown` ones have no project */
function queueDoc({ ids = ["IDEA-3017", "IDEA-3016"], unknown = [], items = [] } = {}) {
  const d = ideasDoc();
  d.ideas.forEach((i) => {
    delete i.action;
    if (ids.includes(i.id)) Object.assign(i, addOf(i.id));
    if (unknown.includes(i.id)) Object.assign(i, { project: "unknown", key: `unknown/${i.id}` });
  });
  d.map.items.forEach((i) => { delete i.action; });
  d.map.items.push(...items);
  return d;
}
const ideaBlock = (id, over = {}) => mapItem(id, { kind: "idea", section: "idea", idea_id: id, ...over });
const elsewhereBlock = () => mapItem("SPEC-0700", { project: "unknown", key: "unknown/SPEC-0700" });
/* the document once `id` is queued: gone from the group, a block without an action */
function addedDoc(from, id, over = {}) {
  const d = copy(from);
  d.ideas = d.ideas.filter((i) => i.id !== id);
  d.map.items = d.map.items.filter((i) => i.idea_id !== id);
  d.map.items.push(ideaBlock(id, over));
  return d;
}
/* the page with its POSTs answered by `t.reply(url, body)`; `t.body` is the document served */
async function openQueue(hash, doc) {
  const t = setup({ hash });
  t.env.csrf = () => "c1";
  Object.assign(t, { body: doc, tag: "a", rev: "r1", seq: 0 });
  t.reply = (url) => resp(200, url.endsWith("/plan") ? QPLAN : { summary: "ok", campaign: QDONE });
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
  t.refresh = async (next) => { t.seq += 1; t.body = next; t.tag = `q${t.seq}`; await t.bump(`s${t.seq}`); };
  t.app.start();
  await settled(t);
  return t;
}
const btn = (node, label) => node.find((e) => e.tag === "button" && e.textContent === label)[0];
const use = async (t, b) => { assert.ok(b, "no such button"); b.focus(); b.click(); await settled(t); };
const entry = (t, name, id) => byClass(groupOf(t, name), "road-idea-open").find((b) => words(b, "road-id")[0] === id);
const cardsIn = (t) => byClass(roadList(t), "road-idea-card");
const qcard = (t) => cardsIn(t)[0];
const blockOf = (t, key) => roadBlocks(t).find((b) => b.nwEntry.key === key);
const chosen = (t) => roadBlocks(t).filter((b) => b.attrs["aria-pressed"] === "true").map((b) => b.nwEntry.key);
const addButtons = (t) => roadList(t).find((e) => e.tag === "button" && e.textContent === "Add to queue");
const openCardOf = async (t, id, name = MT) => { await use(t, entry(t, name, id)); return qcard(t); };
/* preview, then Confirm, in the card or panel `where()` gives */
const addIn = async (t, where) => {
  await use(t, btn(where(), "Add to queue"));
  await use(t, btn(where(), "Confirm"));
};

test("idea queue: the control alone, per idea, with preview, cancel, busy and the refusals", async () => {
  const t = setup();
  t.env.csrf = () => "c1";
  const c = t.app.ideaQueueControl("IDEA-1", () => {});
  const applied = [];
  assert.equal(t.app.ideaQueueControl("IDEA-1", (added) => applied.push(added)), c);
  assert.notEqual(t.app.ideaQueueControl("IDEA-2"), c);
  assert.equal(c.node.textContent, "");
  assert.ok(!c.shows() && c.node.classList.contains("road-act"));
  roadList(t).appendChild(c.node);
  c.offer(true);
  assert.ok(c.shows());
  const posted = () => posts(t).map((p) => [p.url, JSON.parse(p.opts.body)]);
  const say = (status, body) => t.script.push(() => resp(status, body));
  const go = () => use(t, btn(c.node, "Add to queue"));

  say(200, QPLAN);
  await go();
  assert.deepEqual(posted(), [["/api/ideas/IDEA-1/plan", {}]]);
  assert.equal(t.doc.activeElement, byClass(c.node, "road-preview")[0]);
  assert.match(c.node.textContent, /Add the idea to the queue.*A slot is free\./);
  const written = c.node.written;
  c.offer(true);
  assert.equal(c.node.written, written, "a paint that changes nothing writes nothing");
  await use(t, btn(c.node, "Cancel"));
  assert.equal(t.doc.activeElement, btn(c.node, "Add to queue"));
  assert.equal(posts(t).length, 1);

  say(403, { reason: "bad_csrf" });
  t.script.push(() => ({ status: 200, headers: { get: () => null }, text: async () => '<meta name="nw-csrf" content="c2">' }));
  say(200, QPLAN);
  await go();
  assert.equal(posts(t).length, 3, "one retry after bad_csrf");

  let release;
  t.script.push(() => new Promise((r) => { release = r; }));
  const confirm = btn(c.node, "Confirm");
  confirm.click();
  confirm.click();
  btn(c.node, "Confirm").click();
  await settle();
  assert.equal(posts(t).length, 4, "one request per action");
  assert.equal(btn(c.node, "Confirm").attrs["aria-disabled"], "true");
  c.offer(false);
  assert.ok(btn(c.node, "Confirm"), "nothing is dropped in flight");
  c.offer(true);
  release(resp(409, { error: "no slot" }));
  await settled(t);
  assert.deepEqual(posted()[3], ["/api/ideas/IDEA-1/apply", { plan_token: "7.tok" }]);
  assert.match(c.node.textContent, /No longer applicable: no slot/);
  assert.equal(t.doc.activeElement, byClass(c.node, "msg")[0]);
  assert.ok(btn(c.node, "Add to queue") && !btn(c.node, "Confirm"));
  assert.deepEqual(applied, [false]);

  for (const [answer, words] of [[() => resp(500, { error: "boom" }), "boom (500) It may have been applied: check the row."],
    [() => { throw new Error("gone"); }, "It may have been applied: check the row."]]) {
    say(200, QPLAN);
    await go();
    t.script.push(answer);
    await use(t, btn(c.node, "Confirm"));
    assert.ok(c.node.textContent.includes(words), c.node.textContent);
  }

  t.script.push(() => new Promise((r) => { release = r; }));
  btn(c.node, "Add to queue").click();
  c.offer(false);
  release(resp(200, QPLAN));
  await settled(t);
  assert.equal(c.node.textContent, "", "a plan answered while not offered is discarded");

  c.offer(true);
  say(200, QPLAN);
  await go();
  c.offer(false);
  assert.equal(c.node.textContent, "", "offer(false) drops an open preview");
  c.offer(true);

  say(200, QPLAN);
  await go();
  say(200, { campaign: QDONE, mail_error: "not woken" });
  await use(t, btn(c.node, "Confirm"));
  assert.equal(c.node.textContent, `${QMSG}. The mail reported an error: not woken`);
  c.offer(true);
  assert.equal(btn(c.node, "Add to queue"), undefined, "never again after a 200");
  assert.equal(applied.at(-1), true);
});

test("idea queue: the panel of an idea block with an action, and of no other", ROAD_SKIP, async () => {
  const doc = queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000")), ideaBlock("IDEA-4001")] });
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  assert.ok(btn(panelOf(t), "Add to queue"));
  await use(t, blockOf(t, `${MT}/IDEA-4001`));
  assert.equal(btn(panelOf(t), "Add to queue"), undefined);
  await use(t, blockOf(t, `${MT}/SPEC-0130`));
  assert.equal(btn(panelOf(t), "Add to queue"), undefined);
});

test("idea queue: an entry with an action is a button, and its card", ROAD_SKIP, async () => {
  const doc = queueDoc({ items: [ideaBlock("IDEA-4001")] });
  const long = "A very long title ".repeat(20);
  doc.ideas.find((i) => i.id === "IDEA-3017").title = long;
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  const g = () => groupOf(t, MT);
  assert.deepEqual(byClass(g(), "road-idea-open").map((b) => words(b, "road-id")[0]), ["IDEA-3017", "IDEA-3016"]);
  const li = () => ideaItems(g()).find((i) => words(i, "road-id")[0] === "IDEA-3015");
  assert.ok(li().children.every((c) => c.tag === "span"), "without an action, as before");
  const open = () => entry(t, MT, "IDEA-3017");
  assert.equal(open().tag, "button");
  assert.equal(open().attrs.type, "button");
  assert.equal(open().attrs["aria-expanded"], "false");

  await openCardOf(t, "IDEA-3017");
  assert.equal(open().attrs["aria-expanded"], "true");
  assert.equal(g().find((e) => e.classList.contains("road-ideas-body"))[0].children.at(-1), qcard(t));
  assert.equal(t.doc.activeElement, qcard(t));
  assert.equal(qcard(t).attrs.tabindex, "-1");
  assert.equal(qcard(t).attrs["aria-label"], "Idea IDEA-3017");
  assert.deepEqual([words(qcard(t), "road-id"), words(qcard(t), "road-title-full")], [["IDEA-3017"], [long]]);
  assert.ok(btn(qcard(t), "Add to queue") && btn(qcard(t), "Close"));

  await openCardOf(t, "IDEA-3016");
  assert.equal(cardsIn(t).length, 1, "one card per group");
  assert.deepEqual(words(qcard(t), "road-id"), ["IDEA-3016"]);
  await use(t, entry(t, MT, "IDEA-3016"));
  assert.equal(cardsIn(t).length, 0, "activating it again closes it");
  assert.equal(t.doc.activeElement, entry(t, MT, "IDEA-3016"));

  await openCardOf(t, "IDEA-3016");
  await use(t, btn(qcard(t), "Close"));
  assert.equal(cardsIn(t).length, 0);
  assert.equal(t.doc.activeElement, entry(t, MT, "IDEA-3016"));

  await use(t, blockOf(t, `${MT}/IDEA-4001`));
  await openCardOf(t, "IDEA-3016");
  pressEscape(t);
  assert.ok(!cardsIn(t).length && panelOf(t), "Escape closes the card only");
  assert.equal(t.doc.activeElement, entry(t, MT, "IDEA-3016"));
  await openCardOf(t, "IDEA-3016");
  entry(t, MT, "IDEA-3016").focus();
  pressEscape(t);
  assert.ok(!cardsIn(t).length && panelOf(t), "also from its entry");
  pressEscape(t);
  assert.ok(!panelOf(t), "elsewhere as before");

  await openCardOf(t, "IDEA-3016");
  search(g(), "nothing such");
  btn(qcard(t), "Close").click();
  assert.equal(t.doc.activeElement, one(g(), "road-idea-find"), "no entry: the search field");
});

test("idea queue: the card and its preview are kept, and go with the action", ROAD_SKIP, async () => {
  const doc = queueDoc();
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  const g = () => groupOf(t, MT);
  await openCardOf(t, "IDEA-3016");
  await use(t, btn(qcard(t), "Add to queue"));
  const kept = qcard(t), preview = byClass(qcard(t), "road-preview")[0];
  const same = () => qcard(t) === kept && byClass(qcard(t), "road-preview")[0] === preview;
  const next = copy(doc);
  next.ideas.find((i) => i.id === "IDEA-3016").title = "Retitled";
  await t.refresh(next);
  assert.ok(same(), "through a changed document");
  assert.deepEqual(words(qcard(t), "road-title-full"), ["Retitled"]);
  search(g(), "gliders");
  assert.ok(same(), "through a search");
  search(g(), "");
  ideaTab(g(), "Explored").click();
  assert.ok(same(), "through a tab");
  ideaTab(g(), "Ideas").click();
  step(g(), "Older").click();
  assert.ok(same() && !entry(t, MT, "IDEA-3016"), "through paging");
  step(g(), "Newer").click();
  one(g(), "road-ideas-fold").click();
  assert.ok(same() && isHidden(g(), "road-ideas-body"), "folding hides it");
  one(g(), "road-ideas-fold").click();
  await t.go("#/roadmap");
  if (one(g(), "road-ideas-fold").textContent === "Show") one(g(), "road-ideas-fold").click();
  assert.ok(same(), "through a project filter change");

  const focused = entry(t, MT, "IDEA-3017");
  focused.focus();
  const renamed = copy(next);
  renamed.ideas.find((i) => i.id === "IDEA-3017").title = "Another";
  await t.refresh(renamed);
  assert.notEqual(entry(t, MT, "IDEA-3017"), focused);
  assert.equal(t.doc.activeElement, entry(t, MT, "IDEA-3017"), "the new item of the same idea");

  await t.refresh(queueDoc({ ids: ["IDEA-3017"] }));
  assert.equal(cardsIn(t).length, 0, "no action, no message: no card");
  assert.equal(addButtons(t).length, 0);
});

for (const hash of ["#/roadmap", "#/roadmap/unknown"]) {
  test(`idea queue: the added idea's block is selected once a document shows it (${hash})`, ROAD_SKIP, async () => {
    const doc = queueDoc({ unknown: ["IDEA-3017", "IDEA-3016"], items: [elsewhereBlock()] });
    const t = await openQueue(hash, doc);
    if (hash === "#/roadmap") one(groupOf(t, "unknown"), "road-ideas-fold").click();
    await openCardOf(t, "IDEA-3017", "unknown");
    await addIn(t, () => qcard(t));
    assert.equal(qcard(t).textContent.includes(QMSG), true, "the old document: the message");
    assert.equal(addButtons(t).length, 0);
    assert.deepEqual(chosen(t), []);
    await t.refresh(addedDoc(doc, "IDEA-3017"));
    if (hash !== "#/roadmap") {
      assert.equal(t.location.hash, `#/roadmap/${MT}`, "the filter hid the block");
      t.app.route();
    }
    assert.deepEqual(chosen(t), [`${MT}/IDEA-3017`]);
    assert.ok(panelOf(t).textContent.includes(QMSG));
    assert.equal(cardsIn(t).length, 0);
    assert.equal(addButtons(t).length, 0);
    assert.equal(t.doc.activeElement, blockOf(t, `${MT}/IDEA-3017`));
  });

  test(`idea queue: focus elsewhere stays put (${hash})`, ROAD_SKIP, async () => {
    const doc = queueDoc({ unknown: ["IDEA-3017", "IDEA-3016"], items: [elsewhereBlock()] });
    const t = await openQueue(hash, doc);
    if (hash === "#/roadmap") one(groupOf(t, "unknown"), "road-ideas-fold").click();
    await openCardOf(t, "IDEA-3017", "unknown");
    await addIn(t, () => qcard(t));
    const elsewhere = inId(t, "topbar");
    elsewhere.focus();
    await t.refresh(addedDoc(doc, "IDEA-3017"));
    t.app.route();
    assert.deepEqual(chosen(t), [`${MT}/IDEA-3017`]);
    assert.equal(t.doc.activeElement, elsewhere);
  });
}

for (const [what, from, to, key] of [
  ["found only by idea_id", {}, () => mapItem("SPEC-0999", { idea_id: "IDEA-4000" }), `${MT}/SPEC-0999`],
  ["whose project changed", { project: "unknown", key: "unknown/IDEA-4000" }, () => ideaBlock("IDEA-4000"),
    `${MT}/IDEA-4000`],
]) {
  test(`idea queue: a lane block whose key changed, ${what}`, ROAD_SKIP, async () => {
    const doc = queueDoc({ items: [ideaBlock("IDEA-4000", { ...addOf("IDEA-4000"), ...from })] });
    const t = await openQueue("#/roadmap", doc);
    await use(t, blockOf(t, from.key || `${MT}/IDEA-4000`));
    await addIn(t, () => panelOf(t));
    const next = copy(doc);
    next.map.items = next.map.items.filter((i) => i.idea_id !== "IDEA-4000");
    next.map.items.push(to());
    await t.refresh(next);
    assert.deepEqual(chosen(t), [key]);
    assert.ok(panelOf(t).textContent.includes(QMSG));
    assert.equal(btn(panelOf(t), "Add to queue"), undefined);
    assert.equal(t.doc.activeElement, blockOf(t, key));
  });
}

test("idea queue: the add painted while the apply was in flight", ROAD_SKIP, async () => {
  const doc = queueDoc();
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  await openCardOf(t, "IDEA-3016");
  await use(t, btn(qcard(t), "Add to queue"));
  let release;
  t.reply = () => new Promise((r) => { release = r; });
  await use(t, btn(qcard(t), "Confirm"));
  await t.refresh(addedDoc(doc, "IDEA-3016"));
  assert.deepEqual(chosen(t), []);
  assert.ok(btn(qcard(t), "Confirm"), "still in flight");
  const reads = roadCalls(t).length;
  release(resp(200, { campaign: QDONE }));
  await settled(t);
  assert.ok(roadCalls(t).length > reads, "a read that answers 304");
  assert.deepEqual(chosen(t), [`${MT}/IDEA-3016`]);
  assert.equal(cardsIn(t).length, 0);
  assert.ok(panelOf(t).textContent.includes(QMSG));
});

test("idea queue: the reader's last choice wins", ROAD_SKIP, async () => {
  const doc = queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000")), ideaBlock("IDEA-4001")] });
  const added = async (first) => {
    const t = await openQueue(`#/roadmap/${MT}`, doc);
    await first(t);
    return t;
  };
  const inCard = async (t) => { await openCardOf(t, "IDEA-3017", MT); await addIn(t, () => qcard(t)); };
  const inPanel = async (t) => { await use(t, blockOf(t, `${MT}/IDEA-4000`)); await addIn(t, () => panelOf(t)); };

  let t = await added(async (t) => { await inCard(t); });
  await use(t, btn(qcard(t), "Close"));
  await t.refresh(addedDoc(doc, "IDEA-3017"));
  assert.deepEqual(chosen(t), [], "the card was closed first");

  t = await added(inPanel);
  await use(t, btn(panelOf(t), "Close"));
  await t.refresh(addedDoc(doc, "IDEA-4000"));
  assert.deepEqual(chosen(t), [], "the panel was closed first");

  t = await added(inPanel);
  await use(t, blockOf(t, `${MT}/IDEA-4001`));
  await t.refresh(addedDoc(doc, "IDEA-4000"));
  assert.deepEqual(chosen(t), [`${MT}/IDEA-4001`], "another block was selected first");

  t = await added(inPanel);
  await t.go("#/");
  await t.go(`#/roadmap/${MT}`);
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  assert.ok(panelOf(t).textContent.includes(QMSG) && !btn(panelOf(t), "Add to queue"),
    "re-entered with the old document");
  pressEscape(t);
  await t.refresh(addedDoc(doc, "IDEA-4000"));
  assert.deepEqual(chosen(t), [], "the roadmap was left");

  t = await added(async (t) => {
    await use(t, blockOf(t, `${MT}/IDEA-4000`));
    await use(t, btn(panelOf(t), "Add to queue"));
  });
  let release;
  t.reply = () => new Promise((r) => { release = r; });
  await use(t, btn(panelOf(t), "Confirm"));
  await t.go("#/");
  await t.go(`#/roadmap/${MT}`);
  release(resp(200, { campaign: QDONE }));
  await settled(t);
  await t.refresh(addedDoc(doc, "IDEA-4000"));
  assert.deepEqual(chosen(t), [], "left between Confirm and the answer");

  t = await added(async (t) => { await inPanel(t); await inCard(t); });
  await t.refresh(addedDoc(addedDoc(doc, "IDEA-4000"), "IDEA-3017"));
  assert.deepEqual(chosen(t), [`${MT}/IDEA-3017`], "the later add wins");
});

test("idea queue: the hover card says an idea can be added, and has no control", ROAD_SKIP, async () => {
  const doc = queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000")), ideaBlock("IDEA-4001")] });
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  blockOf(t, `${MT}/IDEA-4000`).fire("mouseenter");
  assert.equal(tipLines(t).at(-1), "Select to add to the queue");
  assert.equal(roadTip(t).find((e) => e.tag === "button").length, 0);
  blockOf(t, `${MT}/IDEA-4000`).fire("mouseleave");
  blockOf(t, `${MT}/IDEA-4001`).fire("mouseenter");
  assert.ok(!tipLines(t).includes("Select to add to the queue"));
});

/* each of the reader's choices that ends the wish: how the add starts, the choice, what stays chosen */
const inCardAdd = async (t) => { await openCardOf(t, "IDEA-3017"); await use(t, btn(qcard(t), "Add to queue")); };
const inPanelAdd = async (t) => {
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  await use(t, btn(panelOf(t), "Add to queue"));
};
const CHOICES = [
  ["the card is closed", inCardAdd, "IDEA-3017", (t) => use(t, btn(qcard(t), "Close")), []],
  ["another idea's card replaces it", inCardAdd, "IDEA-3017", (t) => use(t, entry(t, MT, "IDEA-3016")), []],
  ["the panel is closed", inPanelAdd, "IDEA-4000", (t) => use(t, btn(panelOf(t), "Close")), []],
  ["the block is toggled off", inPanelAdd, "IDEA-4000", (t) => use(t, blockOf(t, `${MT}/IDEA-4000`)), []],
  ["another block is selected", inPanelAdd, "IDEA-4000", (t) => use(t, blockOf(t, `${MT}/IDEA-4001`)),
    [`${MT}/IDEA-4001`]],
  ["a cross-project wait link is followed", inPanelAdd, "IDEA-4000", async (t) => {
    await use(t, byClass(roadList(t), "road-cross")[0]);
    await t.go(t.location.hash);
  }, ["unknown/SPEC-0700"]],
];
const choicesDoc = () => queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000")), ideaBlock("IDEA-4001"),
  elsewhereBlock(), mapItem("SPEC-0800", { remote_waits: [{ project: "unknown", ref: "SPEC-0700",
    key: "unknown/SPEC-0700" }] })] });

for (const when of ["after the answer", "in flight, the add painted later", "in flight, the add already painted"]) {
  test(`idea queue: the reader's choice ${when} wins`, ROAD_SKIP, async () => {
    for (const [what, start, id, choose, kept] of CHOICES) {
      const doc = choicesDoc(), t = await openQueue(`#/roadmap/${MT}`, doc);
      await start(t);
      let release = () => {};
      if (when !== "after the answer") t.reply = () => new Promise((r) => { release = r; });
      const where = () => (id === "IDEA-4000" ? panelOf(t) : qcard(t));
      await use(t, btn(where(), "Confirm"));
      if (when.endsWith("already painted")) await t.refresh(addedDoc(doc, id));
      await choose(t);
      const hash = t.location.hash;
      release(resp(200, { campaign: QDONE }));
      await settled(t);
      await t.refresh(addedDoc(doc, id));
      assert.deepEqual(chosen(t), kept, what);
      assert.equal(t.location.hash, hash, what);
    }
  });
}

test("idea queue: the hover card line comes from a row's add action, not its close action", ROAD_SKIP, async () => {
  const withRow = (kind) => {
    const d = queueDoc();
    flatRows(d.sections.flatMap((s) => s.rows)).find((r) => r.key === `${MT}/SPEC-0130`).action =
      { kind, requested_at: null, answer: null };
    return d;
  };
  const t = await openQueue(`#/roadmap/${MT}`, withRow("add"));
  blockOf(t, `${MT}/SPEC-0130`).fire("mouseenter");
  assert.equal(tipLines(t).at(-1), "Select to add to the queue");
  await t.refresh(withRow("close"));
  assert.ok(roadTip(t) && !tipLines(t).includes("Select to add to the queue"));
});

test("idea queue: the new block takes the focus from the idea's entry, and from nowhere", ROAD_SKIP, async () => {
  for (const [what, leave] of [["the entry", (t) => entry(t, MT, "IDEA-3017").focus()],
    ["the body", (t) => t.doc.body.focus()], ["nothing", (t) => { t.doc.activeElement = null; }]]) {
    const doc = queueDoc(), t = await openQueue(`#/roadmap/${MT}`, doc);
    await openCardOf(t, "IDEA-3017");
    await addIn(t, () => qcard(t));
    leave(t);
    await t.refresh(addedDoc(doc, "IDEA-3017"));
    assert.deepEqual(chosen(t), [`${MT}/IDEA-3017`], what);
    assert.ok(t.doc.activeElement === blockOf(t, `${MT}/IDEA-3017`), what);   /* no DOM diff */
  }
});

test("idea queue: the card stays when its group empties before the block appears", ROAD_SKIP, async () => {
  const doc = queueDoc();
  doc.ideas = doc.ideas.filter((i) => i.project !== MT || i.id === "IDEA-3017");
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  await openCardOf(t, "IDEA-3017");
  await addIn(t, () => qcard(t));
  const gone = copy(doc);
  gone.ideas = gone.ideas.filter((i) => i.id !== "IDEA-3017");
  await t.refresh(gone);
  assert.equal(ideaItems(groupOf(t, MT)).length, 0);
  assert.ok(qcard(t).textContent.includes(QMSG));
  assert.deepEqual(chosen(t), []);
  await t.refresh(addedDoc(doc, "IDEA-3017"));
  assert.deepEqual(chosen(t), [`${MT}/IDEA-3017`]);
  assert.equal(cardsIn(t).length, 0);
});

/* ---- SPEC-0724: the first line's free slots while an add preview is on screen ---- */

const freeWords = (t) => one(roadList(t), "road-first").textContent.split(", ").at(-1);
const withFree = (doc, free) => {
  const d = copy(doc);
  d.summary.slots = { ...d.summary.slots, free };
  return d;
};
const FULL = { total: 2, busy: 2, free: 0 };
const fullPlan = (plan) => (url) => resp(200, url.endsWith("/plan") ? { ...plan, slots: FULL }
  : { summary: "ok", campaign: QDONE });

test("free slots: an idea preview's answer is in the first line while it is open", ROAD_SKIP, async () => {
  const doc = withFree(queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000"))] }), 1);
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  t.reply = fullPlan(QPLAN);
  const card = () => qcard(t);
  await openCardOf(t, "IDEA-3017");
  assert.equal(freeWords(t), "1 free slot.");
  await use(t, btn(card(), "Add to queue"));
  assert.equal(freeWords(t), "0 free slots.");
  await t.refresh(copy(doc));
  assert.equal(freeWords(t), "0 free slots.", "a repaint from the document keeps it");
  await t.go("#/roadmap");
  assert.equal(freeWords(t), "1 free slot.", "All projects folds the group, so it is not on screen");
  await t.go(`#/roadmap/${MT}`);
  await use(t, btn(card(), "Cancel"));
  assert.equal(freeWords(t), "1 free slot.");

  await use(t, btn(card(), "Add to queue"));
  await use(t, byClass(groupOf(t, MT), "road-ideas-fold")[0]);
  assert.equal(freeWords(t), "1 free slot.", "a folded group's preview is not on screen");
  await use(t, byClass(groupOf(t, MT), "road-ideas-fold")[0]);
  assert.equal(freeWords(t), "0 free slots.");
  await use(t, btn(card(), "Close"));
  assert.equal(freeWords(t), "1 free slot.", "nor is a closed card's");

  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  await use(t, btn(panelOf(t), "Add to queue"));
  assert.equal(freeWords(t), "0 free slots.");
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  assert.equal(freeWords(t), "1 free slot.", "nor is a deselected block's");
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  assert.equal(freeWords(t), "0 free slots.");
  await use(t, btn(panelOf(t), "Confirm"));
  assert.equal(freeWords(t), "1 free slot.");
});

test("free slots: a refresh that withdraws an idea's offer gives the first line back", ROAD_SKIP, async () => {
  const offered = withFree(queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000"))] }), 1);
  const gone = withFree(queueDoc({ ids: ["IDEA-3016"], items: [ideaBlock("IDEA-4000")] }), 1);
  const t = await openQueue(`#/roadmap/${MT}`, offered);
  t.reply = fullPlan(QPLAN);

  await openCardOf(t, "IDEA-3017");
  await use(t, btn(qcard(t), "Add to queue"));
  assert.equal(freeWords(t), "0 free slots.");
  await t.refresh(gone);
  assert.equal(cardsIn(t).length, 0);
  assert.equal(freeWords(t), "1 free slot.", "the card's offer is gone");

  await t.refresh(copy(offered));
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  await use(t, btn(panelOf(t), "Add to queue"));
  assert.equal(freeWords(t), "0 free slots.");
  await t.refresh(copy(gone));
  assert.equal(btn(panelOf(t), "Confirm"), undefined);
  assert.equal(freeWords(t), "1 free slot.", "the block's offer is gone");
});

test("free slots: of two previews on screen, the later answer's", ROAD_SKIP, async () => {
  const doc = withFree(queueDoc({ items: [ideaBlock("IDEA-4000", addOf("IDEA-4000"))] }), 1);
  const t = await openQueue(`#/roadmap/${MT}`, doc);
  const free = { "IDEA-3017": 0, "IDEA-4000": 5 };
  t.reply = (url) => resp(200, { ...QPLAN, slots: { total: 9, busy: 0, free: free[url.split("/")[3]] } });
  await openCardOf(t, "IDEA-3017");
  await use(t, btn(qcard(t), "Add to queue"));
  await use(t, blockOf(t, `${MT}/IDEA-4000`));
  await use(t, btn(panelOf(t), "Add to queue"));
  assert.equal(freeWords(t), "5 free slots.");
  await use(t, btn(panelOf(t), "Cancel"));
  assert.equal(freeWords(t), "0 free slots.");
});

test("free slots: a spec row's add preview, and not a close preview", ROAD_SKIP, async () => {
  const t = await actRoad();
  t.body = withFree(t.body, 1);
  await redraw(t, t.body);
  t.reply = fullPlan(PLAN);
  await press(t, "A", "Add to queue");
  assert.equal(freeWords(t), "0 free slots.");
  await redraw(t, copy(t.body));
  assert.equal(freeWords(t), "0 free slots.", "a repaint from the document keeps it");
  await press(t, "A", "Cancel");
  assert.equal(freeWords(t), "1 free slot.");

  await press(t, "A", "Add to queue");
  choose(t, "C");
  assert.equal(freeWords(t), "1 free slot.", "a deselected row's preview is not on screen");
  choose(t, "A");
  assert.equal(freeWords(t), "0 free slots.");
  await press(t, "A", "Confirm");
  assert.equal(freeWords(t), "1 free slot.");

  await press(t, "A", "Add to queue");
  assert.equal(freeWords(t), "0 free slots.");
  await redraw(t, withFree(mkDoc(t, ["can_start", [mkRow(t, "A"), mkRow(t, "B", CLOSE())]]), 1));
  assert.equal(freeWords(t), "1 free slot.", "a refresh took the action away");

  t.reply = () => resp(200, PLAN);                     /* a close answer carries no slots */
  await press(t, "B", "Ask the conductor to check and close");
  assert.ok(actText(t, "B").includes(PLAN.summary));
  assert.equal(freeWords(t), "1 free slot.");
});

// ---- SPEC-0777: the forecast on the home page and the roadmap ------------------------------

const hmOf = (ts) => { const d = new Date(ts); return [d.getHours(), d.getMinutes()].map((n) => String(n).padStart(2, "0")).join(":"); };
const LOW = "2026-12-27T13:05:00Z", HIGH = "2026-12-27T14:40:00Z";
const SPAN = `${hmOf(LOW)} to ${hmOf(HIGH)}`;
const TIMED = { low: LOW, high: HIGH, no_time: null };
const untimed = (reason, more = {}) => ({ low: null, high: null, no_time: { reason, text: `text of ${reason}`, ...more } });
const PARKED_AHEAD = untimed("blocker_no_time", { parked: true });

test("SPEC-0777 words: the range in local time, or null", () => {
  assert.equal(NAMES.landsText(TIMED), SPAN);
  for (const f of [null, undefined, {}, { low: LOW }, { high: HIGH }, { low: "soon", high: HIGH }, { low: LOW, high: "" },
                   untimed("held")]) assert.equal(NAMES.landsText(f), null, JSON.stringify(f));
});

test("SPEC-0777 words: why there is no time, every row of the table", () => {
  const table = [["parked", {}, "it is parked"], ["held", {}, "it is held"],
    ["blocker_no_time", { parked: true }, "something ahead of it is parked"],
    ["blocker_no_time", { parked: false }, "something ahead of it has no time yet"],
    ["blocker_no_time", {}, "something ahead of it has no time yet"],
    ["blocker_not_scheduled", {}, "it waits for work that is not queued"],
    ["no_slot", {}, "no campaign slot frees up for it"],
    ["too_little_history", {}, "too few past campaigns to judge by"],
    ["main_red_beyond_history", {}, "main has been red longer than usual"],
    ["runner_not_running", {}, "no runner is running"],
    ["beyond_history", {}, "text of beyond_history"], ["toString", {}, "text of toString"]];
  for (const [reason, more, want] of table) assert.equal(NAMES.noTimeText(untimed(reason, more)), want, reason);
  for (const f of [null, undefined, {}, TIMED]) assert.equal(NAMES.noTimeText(f), null, JSON.stringify(f));
});

/* holds text only */
const leaf = (e) => e.children.every((c) => c.nodeType !== 1);
/* one running, one waiting and one parked card, and two queued rows with `identity` */
const forecastBody = (forecast, cards = 1) => {
  const own = forecast === undefined ? {} : { forecast };
  const queued = (campaign, position) => ({ campaign, position, label: `S-${campaign}`, spec_id: `S-${campaign}`,
    spec_title: `Title ${campaign}`, project: "P", blocked_by: [], ready: true,
    identity: ident("P", `IDEA-${position}`, "none"), ...own });
  return hsnap({ active: Array.from({ length: cards }, (_, i) => item(i ? `A${i}` : "A", own)),
    backlog: { count: 2, rows: [queued("Q", 1), queued("R", 2)] } });
};
/* every element of the home page: its tag, classes and own text */
const drawn = (t) => t.doc.getElementById("h-body").all().map((e) => `${e.tagName || e.tag}.${e.classList}:${leaf(e) ? e.textContent : ""}`);
/* the first card still in the grid: many cards fold some out of it */
const cardOf = (t) => t.find("h-body", (e) => e.classList.contains("it"))[0];

test("SPEC-0777 cards: L, M on desktop and phone show the time on the third line, S none", async () => {
  for (const [density, width, height, n] of [["L", 1280, 800, 1], ["M", 1440, 900, 8], ["M", 390, 800, 1], ["S", 1280, 680, 20]]) {
    if (width > 820) assert.equal(HOME.gridLayout(n, width, height, false, false).density, density, `${width}x${height} n=${n}`);
    const t = await homePage(forecastBody(TIMED, n), width, height);
    const plain = await homePage(forecastBody(null, n), width, height);
    const found = cardOf(t).find((e) => e.textContent === `lands ${SPAN}` && leaf(e));
    assert.equal(found.length, density === "S" ? 0 : 1, `${density} ${width}`);
    if (density === "S") {
      assert.deepEqual(cardOf(t).all().map((e) => e.textContent), cardOf(plain).all().map((e) => e.textContent));
      continue;
    }
    const third = byClass(cardOf(t), "r").find((r) => r.children.includes(found[0]));
    assert.equal(third.children[1], found[0], "at the right");
    assert.ok(found[0].classList.contains("sp"));
    assert.ok(third.children[0].textContent.startsWith("The spec"), third.textContent);
    assert.equal(cardOf(t).classList.contains("L"), density === "L");
  }
});

test("SPEC-0777 queued rows: the two-line and the one-line form show the time", async () => {
  for (const [width, two] of [[390, true], [1280, false]]) {
    const body = forecastBody(TIMED);
    if (!two) body.backlog = { count: 30, rows: Array.from({ length: 30 }, (_, i) => ({ ...body.backlog.rows[0], campaign: i ? `Q${i}` : "Q", position: i + 1 })) };
    const t = await homePage(body, width, two ? 800 : 500);
    const q = t.trigger("q:Q");
    assert.equal(byClass(q, "tx").length, two ? 1 : 0, `${width}`);
    const found = q.find((e) => e.textContent === `lands ${SPAN}` && leaf(e));
    assert.equal(found.length, 1, `${width}`);
    assert.ok(found[0].classList.contains("mu"));
    assert.equal(found[0].classList.contains("land"), two);
    const line = two ? byClass(q, "meta")[0] : q;
    assert.equal(line.children[line.children.length - 1], found[0], "after the wait words");
  }
});

test("SPEC-0777 hovers: Expected to land with the range or why there is none, or no heading", async () => {
  for (const [forecast, want] of [[TIMED, SPAN], [PARKED_AHEAD, "No time yet: something ahead of it is parked"],
                                  [null, null], [undefined, null], [{ low: null, high: null, no_time: null }, null]]) {
    for (const [key, before, after] of [["item:A", "Now", "Cost"], ["q:Q", "Waits for", "Place in the queue"]]) {
      const t = await homePage(forecastBody(forecast));
      t.trigger(key).click();
      const pv = t.doc.getElementById("h-pv");
      const heads = pv.find((e) => (e.tagName || e.tag).toLowerCase() === "h4").map((e) => e.textContent);
      const at_ = heads.indexOf("Expected to land");
      assert.equal(at_ >= 0, want !== null, `${key} ${want}: ${heads}`);
      if (want === null) continue;
      assert.equal(heads[at_ + 1], after, `${key}: ${heads}`);
      assert.ok(heads.indexOf(before) >= 0 && heads.indexOf(before) < at_, `${key}: ${heads}`);
      const said = pv.find((e) => e.textContent === want && leaf(e));
      assert.equal(said.length, 1, `${key} ${want}: ${pv.textContent}`);
      assert.equal((said[0].tagName || said[0].tag).toLowerCase() === "b", want === SPAN);
      assert.equal(said[0].classList.contains("mu"), want !== SPAN);
    }
  }
});

test("SPEC-0777 home: a null or absent forecast draws what an older server's page draws", async () => {
  for (const width of [390, 1280]) {
    const absent = await homePage(forecastBody(undefined), width);
    for (const forecast of [null, untimed("held")]) {
      const t = await homePage(forecastBody(forecast), width);
      assert.deepEqual(drawn(t), drawn(absent), `${width} ${JSON.stringify(forecast)}`);
    }
    assert.doesNotMatch(absent.text("h-body"), /lands/);
  }
});

test("SPEC-0777 roadmap: a block with state words and a time says when it lands", ROAD_SKIP, async () => {
  const t = await openRoad();
  const over = { section: "running", state: "IMPLEMENTING", started: true };
  const rows = [["T", { ...over, forecast: TIMED }], ["N", { ...over, forecast: PARKED_AHEAD }],
    ["Z", { ...over, forecast: null }], ["A", over]];
  await redraw(t, mkDoc(t, ["can_start", rows.map(([id, o]) => mkRow(t, id, o))]));
  const plain = ["Running: implementing"];
  assert.deepEqual(words(roadRow(t, "T"), "road-state"), [`Running: implementing, lands ${SPAN}`]);
  for (const id of ["N", "Z", "A"]) assert.deepEqual(words(roadRow(t, id), "road-state"), plain, id);
});

// ---- SPEC-0781: why a landing time moved and how past forecasts did ------------------------

/* local times, so the words are the same in every time zone */
const localMs = (month, day, h, m) => new Date(2026, month - 1, day, h, m).getTime();
const changedAt = (ms, ...codes) => ({ at: new Date(ms).toISOString(), reasons: codes.map((code) => ({ code, text: `text of ${code}` })) });
const figures = (more = {}) => ({ compared: 8, within: 7, median_abs_error_s: 720, ...more });

test("SPEC-0781 words: the change line, every row of the table, the date and every null case", () => {
  const now = localMs(12, 27, 4, 0), at_ = localMs(12, 27, 2, 14);
  const table = [["blockers_changed", "what it waits for changed"], ["blocker_moved", "something it waits for moved"],
    ["estimate_lost", "the time was lost"], ["estimate_appeared", "there is a time now"],
    ["no_time_changed", "the reason for no time changed"], ["sent_back", "text of sent_back"], ["toString", "text of toString"]];
  for (const [code, want] of table) assert.equal(NAMES.changedText(changedAt(at_, code), now), `Changed 02:14: ${want}`, code);
  assert.equal(NAMES.changedText(changedAt(at_, "sent_back", "blocker_moved", "queue_order"), now),
    "Changed 02:14: text of sent_back, something it waits for moved, text of queue_order", "in their order");
  for (const [ms, when] of [[localMs(12, 27, 0, 0), "00:00"], [localMs(12, 26, 23, 59), "12-26 23:59"],
                            [localMs(11, 27, 2, 14), "11-27 02:14"], [localMs(1, 5, 9, 7), "01-05 09:07"]]) {
    assert.equal(NAMES.changedText(changedAt(ms, "sent_back"), now), `Changed ${when}: text of sent_back`);
  }
  const good = changedAt(at_, "sent_back");
  for (const c of [null, undefined, {}, { at: good.at }, { at: good.at, reasons: [] }, { at: good.at, reasons: null },
                   { reasons: good.reasons }, { at: "soon", reasons: good.reasons }, { at: "", reasons: good.reasons },
                   { at: null, reasons: good.reasons }]) {
    assert.equal(NAMES.changedText(c, now), null, JSON.stringify(c));
  }
});

test("SPEC-0781 words: the project's past forecasts, minutes and hours, and every null case", () => {
  const acc = (more) => ({ summary: figures({ compared: 99, within: 1 }), projects: { P: figures(more), O: figures({ compared: 3, within: 0 }) } });
  for (const [seconds, want] of [[0, "0m"], [720, "12m"], [3569, "59m"], [3570, "1h00m"], [3600, "1h00m"], [3900, "1h05m"], [45000, "12h30m"]]) {
    assert.equal(NAMES.pastText(acc({ median_abs_error_s: seconds }), "P"),
      `Past forecasts: 7 of 8 in range, typically ${want} off`, `${seconds}`);
  }
  assert.equal(NAMES.pastText(acc(), "O"), "Past forecasts: 0 of 3 in range, typically 12m off", "that project's own");
  for (const [a, project] of [[null, "P"], [undefined, "P"], [{}, "P"], [{ projects: null }, "P"], [{ summary: figures() }, "P"],
      [acc(), "Q"], [acc(), "toString"], [acc(), undefined], [acc({ compared: 0, within: 0 }), "P"],
      [acc({ median_abs_error_s: null }), "P"], [acc({ median_abs_error_s: undefined }), "P"]]) {
    assert.equal(NAMES.pastText(a, project), null, `${JSON.stringify(a)} ${project}`);
  }
});

const CHANGE = { at: at(0), reasons: [{ code: "sent_back", text: "sent back to build" }] };
const CHANGE_LINE = `Changed ${hmOf(at(0))}: sent back to build`;
const ACCURACY = { projects: { P: figures(), "Meta-Tools": figures({ compared: 20, within: 13, median_abs_error_s: 3900 }) } };
const PAST_LINE = "Past forecasts: 7 of 8 in range, typically 12m off";
const changedBody = (forecast, accuracy, cards = 1) => ({ ...forecastBody(forecast, cards),
  ...(accuracy === undefined ? {} : { forecast: { accuracy } }) });
/* the hover's section: what follows its heading up to the next one, as [text, classes]; null without it */
const landSection = (t, key) => {
  t.trigger(key).click();
  const pv = t.doc.getElementById("h-pv");
  const isHead = (e) => (e.tagName || e.tag || "").toLowerCase() === "h4";
  const head = pv.find((e) => isHead(e) && e.textContent === "Expected to land")[0];
  if (!head) return null;
  const all = head.parentNode.children, out = [];
  for (let i = all.indexOf(head) + 1; i < all.length && !isHead(all[i]); i += 1) {
    out.push([all[i].textContent, String(all[i].classList)]);
  }
  return out;
};
const texts = (section) => section && section.map((x) => x[0]);

test("SPEC-0781 hovers: the change line with a range and with no time, the past line only with a range", async () => {
  const noTime = "No time yet: something ahead of it is parked";
  for (const [forecast, want] of [
    [{ ...TIMED, changed: CHANGE }, [SPAN, CHANGE_LINE, PAST_LINE]],
    [{ ...TIMED, changed: null }, [SPAN, PAST_LINE]],
    [{ ...PARKED_AHEAD, changed: CHANGE }, [noTime, CHANGE_LINE]],
    [{ ...PARKED_AHEAD, changed: null }, [noTime]],
    [{ low: null, high: null, no_time: null, changed: CHANGE }, null]]) {
    const t = await homePage(changedBody(forecast, ACCURACY));
    for (const key of ["item:A", "q:Q"]) {
      const section = landSection(t, key);
      assert.deepEqual(texts(section), want, `${key} ${JSON.stringify(forecast)}`);
      for (const [text, cls] of (section || []).slice(1)) assert.equal(cls, "sm mu", text);
    }
  }
});

test("SPEC-0781 hovers: every card density, and the figures of the row's own project", async () => {
  const forecast = { ...TIMED, changed: CHANGE };
  for (const [width, height, n] of [[1280, 800, 1], [1440, 900, 8], [1280, 680, 20]]) {
    const t = await homePage(changedBody(forecast, ACCURACY, n), width, height);
    assert.deepEqual(texts(landSection(t, cardOf(t).attrs["data-pv"])), [SPAN, CHANGE_LINE, PAST_LINE], `${width}x${height} n=${n}`);
  }
  const body = changedBody(forecast, ACCURACY);
  body.active[0].project = "Meta-Tools";
  body.backlog.rows[0].project = "nothing delivered yet";
  const t = await homePage(body);
  assert.deepEqual(texts(landSection(t, "item:A")), [SPAN, CHANGE_LINE, "Past forecasts: 13 of 20 in range, typically 1h05m off"]);
  assert.deepEqual(texts(landSection(t, "q:Q")), [SPAN, CHANGE_LINE]);
});

test("SPEC-0781 hovers: with no change and no figures, as an older server's page", async () => {
  for (const changed of [null, undefined]) {
    for (const accuracy of [null, undefined]) {
      for (const [forecast, want] of [[TIMED, SPAN], [PARKED_AHEAD, "No time yet: something ahead of it is parked"]]) {
        const t = await homePage(changedBody(changed === undefined ? forecast : { ...forecast, changed }, accuracy));
        for (const key of ["item:A", "q:Q"]) {
          assert.deepEqual(texts(landSection(t, key)), [want], `${key} changed=${changed} accuracy=${accuracy}`);
        }
      }
    }
  }
});

test("SPEC-0781 home: cards and queue rows draw the same with and without change reasons and figures", async () => {
  for (const [width, height, n] of [[390, 800, 1], [1280, 800, 1], [1440, 900, 8], [1280, 680, 20]]) {
    for (const forecast of [TIMED, PARKED_AHEAD]) {
      const plain = await homePage(changedBody(forecast, undefined, n), width, height);
      const full = await homePage(changedBody({ ...forecast, changed: CHANGE }, ACCURACY, n), width, height);
      assert.deepEqual(drawn(full), drawn(plain), `${width}x${height} n=${n}`);
    }
  }
});

/* the panel's lines, in order */
const panelLines = (t) => byClass(panelOf(t), "road-info")[0].children.map((e) => e.textContent);
/* what the panel says about the landing time */
const landLines = (t) => panelLines(t).filter((s) => /^(Expected to land|No time yet|Changed |Past forecasts)/.test(s));
const changedRoad = (t, forecast, accuracy) => ({ ...mkDoc(t, ["can_start", [mkRow(t, "T",
  { section: "running", state: "IMPLEMENTING", started: true, campaign: "T-20261227-0001",
    ...(forecast === undefined ? {} : { forecast }) })]]), forecast: accuracy === undefined ? undefined : { accuracy } });
const ROAD_PAST = "Past forecasts: 13 of 20 in range, typically 1h05m off";

test("SPEC-0781 roadmap: the panel's time, change and past lines, and an open panel follows", ROAD_SKIP, async () => {
  const t = await openRoad();
  const why = "No time yet: something ahead of it is parked";
  await redraw(t, changedRoad(t, { ...TIMED, changed: CHANGE }, ACCURACY));
  choose(t, "T");
  assert.deepEqual(landLines(t), [`Expected to land: ${SPAN}`, CHANGE_LINE, ROAD_PAST]);
  assert.deepEqual(panelLines(t).slice(-4), [`Expected to land: ${SPAN}`, CHANGE_LINE, ROAD_PAST,
    "Open campaign T-20261227-0001"], "after the other lines, before the link");

  const moved = { at: at(0), reasons: [{ code: "blocker_moved", text: "T-1 moved" }] };
  const movedLine = `Changed ${hmOf(at(0))}: something it waits for moved`;
  await redraw(t, changedRoad(t, { ...TIMED, changed: moved }, ACCURACY));
  assert.deepEqual(landLines(t), [`Expected to land: ${SPAN}`, movedLine, ROAD_PAST], "a new change");
  await redraw(t, changedRoad(t, { ...TIMED, changed: moved }, { projects: { "Meta-Tools": figures() } }));
  assert.deepEqual(landLines(t), [`Expected to land: ${SPAN}`, movedLine, PAST_LINE], "new figures");
  await redraw(t, changedRoad(t, { ...PARKED_AHEAD, changed: moved }, ACCURACY));
  assert.deepEqual(landLines(t), [why, movedLine], "no time: no past line");
  await redraw(t, changedRoad(t, PARKED_AHEAD, ACCURACY));
  assert.deepEqual(landLines(t), [why]);
  await redraw(t, changedRoad(t, { ...TIMED, changed: CHANGE }, { projects: { P: figures() } }));
  assert.deepEqual(landLines(t), [`Expected to land: ${SPAN}`, CHANGE_LINE], "no figures for this project");
  for (const forecast of [{ low: null, high: null, no_time: null, changed: CHANGE }, null, undefined]) {
    await redraw(t, changedRoad(t, forecast, ACCURACY));
    assert.deepEqual(landLines(t), [], JSON.stringify(forecast));
  }
});

test("SPEC-0781 roadmap: an older server gives no change or past line, and blocks do not change", ROAD_SKIP, async () => {
  const t = await openRoad();
  const block = () => roadRow(t, "T").all().map((e) => `${e.classList}:${leaf(e) ? e.textContent : ""}`);
  await redraw(t, changedRoad(t, TIMED, undefined));
  choose(t, "T");
  const plain = block();
  for (const changed of [null, undefined]) {
    for (const accuracy of [null, undefined]) {
      await redraw(t, changedRoad(t, changed === undefined ? TIMED : { ...TIMED, changed }, accuracy));
      assert.deepEqual(landLines(t), [`Expected to land: ${SPAN}`], `changed=${changed} accuracy=${accuracy}`);
    }
  }
  await redraw(t, changedRoad(t, { ...TIMED, changed: CHANGE }, ACCURACY));
  assert.equal(landLines(t).length, 3);
  assert.deepEqual(block(), plain);
});

/* ---- SPEC-0789: idea ids lead to the ideas page ------------------------------------------ */
const ideaLinks = (node) => node.find((e) => e.tag === "a" && e.classList.contains("idea-ref"));
const linkedIdeas = (node) => [...new Set(ideaLinks(node).map((a) => {
  assert.equal(a.href, `#/ideas/${a.textContent.replace("Open ", "")}`);
  return a.textContent;
}))].sort();
const noNesting = (root) => root.find((e) => e.tag === "a" || e.tag === "button").forEach((e) =>
  assert.equal(e.find((x) => x.tag === "a" || x.tag === "button").length, 0, `nested in ${e.tag}: ${e.textContent}`));
const IDEAS_OF = (...n) => n.map((x) => `IDEA-${x}`).sort();

test("SPEC-0789 main page: every card of a row links the idea, the rows stay text, nothing nests", async () => {
  const t = await homePage(surfaces());
  const body = t.doc.getElementById("h-body"), pv = t.doc.getElementById("h-pv");
  noNesting(body);
  assert.deepEqual(linkedIdeas(byClass(body, "need-bar")[0]), IDEAS_OF(12));       // outside any control
  for (const cls of ["it", "q"]) byClass(body, cls).forEach((row) => assert.equal(ideaLinks(row).length, 0));
  for (const [key, ideas] of [["item:A", [11, 15]], ["park:P", [13]], ["esc:ESC-1", [12]], ["q:Q", [11, 15]],
                              ["done:D", [16]], ["main:", [11]], ["reviews:", [17]], ["cost:", [11, 14, 16]],
                              ["slots:", [11]], ["gates:", [11]]]) {
    t.app.open(key);
    const got = linkedIdeas(pv);
    IDEAS_OF(...ideas).forEach((id) => assert.ok(got.includes(id), `${key}: ${id} not in ${got}`));
    noNesting(pv);
  }
  for (const key of ["list:q", "list:d", "list:needs"]) {       // the entries are buttons
    t.app.open(key);
    assert.equal(ideaLinks(pv).length, 0, key);
    noNesting(pv);
  }
  t.app.open("item:A");
  assert.ok(pv.classList.contains("show"));
  t.location.hash = "#/ideas/IDEA-11";                        // the card does not stay over the ideas page
  t.app.route();
  assert.ok(!pv.classList.contains("show"));
  assert.equal(pv.textContent, "");
});

test("SPEC-0789 main page: a queued row's card links what it waits for and waits behind", async () => {
  const q = (campaign, position, idea, refs) => ({ campaign, position, project: "Meta-Tools", ready: false,
    why: "waits", blocked_by: ["x"], identity: ident("Meta-Tools", `IDEA-${idea}`, "none", { refs }) });
  const other = ident("Meta-Tools", "IDEA-30", "SPEC-30"), own = ident("Meta-Tools", "IDEA-31", "SPEC-31");
  const t = await homePage(hsnap({ project_slots: SLOTS,
    needs_you: [item("Y", { spec_id: "SPEC-31", project: "Meta-Tools", identity: own })],
    backlog: { count: 4, rows: [q("a", 1, 21, {}), q("b", 2, 22, { a: ident("Meta-Tools", "IDEA-21", "none") }),
                                q("c", 3, 23, { "SPEC-30": other }), q("d", 4, 24, { "SPEC-31": own })] } }));
  const pv = t.doc.getElementById("h-pv");
  for (const [key, ideas] of [["q:a", [21]], ["q:b", [21, 22]], ["q:c", [23, 30]], ["q:d", [24, 31]]]) {
    t.app.open(key);
    const got = linkedIdeas(pv);
    IDEAS_OF(...ideas).forEach((id) => assert.ok(got.includes(id), `${key}: ${id} not in ${got}`));
    noNesting(pv);
  }
});

test("SPEC-0789 run page: the header links the idea, and a name without one is not a link", async () => {
  for (const [idea, want] of [["IDEA-1630", ["IDEA-1630"]], ["none", []]]) {
    const t = await openDrill({ campaign: "C1", project_slots: SLOTS,
      state: { state: "MERGED", label: "SPEC-0655", identity: ident("Meta-Tools", idea, "SPEC-0655") } });
    const head = t.doc.getElementById("drill-ident");
    assert.ok(head.textContent.includes("SPEC-0655"), head.textContent);
    assert.deepEqual(linkedIdeas(head), want);
    noNesting(head);
  }
});

/* the mapped document, each epic and one spec item given an idea */
function withIdeas() {
  const doc = mapped();
  doc.map.epics.forEach((e) => { e.idea_id = `IDEA-7${e.id.slice(-3)}`; });
  doc.map.items.find((i) => i.key === `${MT}/SPEC-0101`).idea_id = "IDEA-555";
  return doc;
}
const pressed = (t) => roadList(t).find((e) => e.attrs["aria-pressed"] === "true" && /road-(block|name|card)/.test(e.classList.toString()));
const panelLinks = (t) => (panelOf(t) ? ideaLinks(panelOf(t)).map((a) => [a.textContent, a.href]) : null);

test("SPEC-0789 roadmap: the panel of a block and of an epic has `Open IDEA-n`", ROAD_SKIP, async () => {
  const t = await openMapped("#/roadmap", withIdeas());
  blockNo(t, "0101").click();
  assert.deepEqual(panelLinks(t), [["Open IDEA-555", "#/ideas/IDEA-555"]]);
  blockNo(t, "0103").click();                                   // no idea: no line
  assert.deepEqual(panelLinks(t), []);
  const heads = namesOf(t).filter((n) => /SPEC-0100/.test(n.textContent));
  heads[0].click();
  assert.deepEqual(panelLinks(t), [["Open IDEA-7100", "#/ideas/IDEA-7100"]]);
  noNesting(roadList(t));
});

test("SPEC-0789 roadmap: the panel of an idea block links the block's own id", ROAD_SKIP, async () => {
  const doc = ideasDoc();
  const item = doc.map.items.find((i) => i.kind === "idea" && i.project === MT);
  assert.match(item.id, /^IDEA-\d+$/);
  item.idea_id = "not recorded";                               // the link can only come from `id`
  const t = await openIdeas("#/roadmap", doc);
  byTitle(roadBlocks(t), item.short_title).click();
  assert.deepEqual(panelLinks(t), [[`Open ${item.id}`, `#/ideas/${item.id}`]]);
});

test("SPEC-0789 roadmap: an encoded address opens the folded lane that holds the block", ROAD_SKIP, async () => {
  const t = await openMapped(`#/roadmap/${MT}`, withIdeas());
  assert.ok(!laneWith(t, "0101").classList.contains("is-open"), "folded until something asks for it");
  await t.go("#/roadmap/Meta%2DTools/SPEC%2D0101");             // both parts are decoded
  assert.deepEqual(panelLinks(t).map((x) => x[0]), ["Open IDEA-555"]);
  assert.equal(projectsOf(t).length, 1);
  assert.ok(laneWith(t, "0101").classList.contains("is-open"));
});

test("SPEC-0789 roadmap: a redraw of the panel keeps the focus on `Open IDEA-n`", ROAD_SKIP, async () => {
  const t = await openIdeas("#/roadmap", withIdeas());
  blockNo(t, "0101").click();
  ideaLinks(panelOf(t))[0].focus();
  const next = withIdeas();
  for (const r of flatRows(next.sections.flatMap((s) => s.rows))) if (r.id === "SPEC-0101") r.title = "renamed";
  await t.refresh(next);
  assert.ok(panelOf(t).textContent.includes("renamed"));
  assert.equal(t.doc.activeElement, ideaLinks(panelOf(t))[0]);
});

test("SPEC-0789 roadmap: #/roadmap/<project>/<SPEC-id> selects the block or epic once", ROAD_SKIP, async () => {
  for (const [spec, want] of [["SPEC-0101", "IDEA-555"], ["SPEC-0100", "IDEA-7100"], ["SPEC-0110", "IDEA-7110"]]) {
    const t = await openIdeas(`#/roadmap/${MT}/${spec}`, withIdeas());
    assert.deepEqual(panelLinks(t), [[`Open ${want}`, `#/ideas/${want}`]], spec);
    assert.ok(pressed(t).length > 0, spec);
    assert.equal(projectsOf(t).length, 1);
    byClass(panelOf(t), "road-close")[0].click();
    await t.refresh(withIdeas());                               // a later refresh selects nothing
    assert.equal(panelOf(t), undefined, spec);
  }
});

test("SPEC-0789 roadmap: the address from inside the view, an unknown key and the older addresses", ROAD_SKIP, async () => {
  const t = await openMapped("#/roadmap", withIdeas());
  assert.equal(panelOf(t), undefined);
  await t.go(`#/roadmap/${MT}/SPEC-0101`);
  assert.deepEqual(panelLinks(t).map((x) => x[0]), ["Open IDEA-555"]);
  await t.go(`#/roadmap/${MT}/SPEC-9999`);                       // not drawn: the project, nothing selected
  assert.equal(panelOf(t), undefined);
  assert.equal(projectsOf(t).length, 1);
  assert.equal(pressed(t).length, 0);
  await t.go(`#/roadmap/${MT}`);
  assert.equal(panelOf(t), undefined);
  assert.equal(projectsOf(t).length, 1);
  await t.go(`#/roadmap/${MT}/%E0%A4%A`);                        // does not decode: every project
  assert.equal(panelOf(t), undefined);
  assert.ok(projectsOf(t).length > 1);
  await t.go(`#/roadmap/${MT}`);
  await t.go("#/roadmap");
  assert.equal(panelOf(t), undefined);
  assert.ok(projectsOf(t).length > 1);
  await t.go("#/");                                             // from another view
  await t.go(`#/roadmap/${MT}/SPEC-0101`);
  assert.deepEqual(panelLinks(t).map((x) => x[0]), ["Open IDEA-555"]);
});

test("SPEC-0789 roadmap: a group entry that is not a button and an idea's card link the id", ROAD_SKIP, async () => {
  const doc = ideasDoc();
  const first = doc.ideas.filter((i) => i.project === MT && !i.follow_up)[0];
  first.action = { kind: "add", idea: first.id };
  const t = await openIdeas(`#/roadmap/${MT}`, doc);
  const g = groupOf(t, MT);
  if (isHidden(g, "road-ideas-body")) byClass(g, "road-fold")[0].click();
  const entries = ideaItems(groupOf(t, MT));
  assert.ok(entries.length > 1);
  entries.forEach((li) => {
    const id = words(li, "road-id")[0], button = li.find((e) => e.tag === "button")[0];
    assert.equal(!!button, id === first.id);
    assert.deepEqual(linkedIdeas(li), button ? [] : [id]);
  });
  noNesting(g);
  entries[0].find((e) => e.tag === "button")[0].click();
  assert.deepEqual(linkedIdeas(byClass(roadList(t), "road-idea-card")[0]), [first.id]);
  noNesting(groupOf(t, MT));
});

test("SPEC-0789: no page script writes markup or sets a style attribute", () => {
  const scripts = fs.readdirSync(STATIC).filter((f) => f.endsWith(".js"));
  assert.ok(scripts.includes("ideas.js") && scripts.includes("app.js"));
  for (const file of scripts) {
    const js = fs.readFileSync(path.join(STATIC, file), "utf8");
    for (const bad of [".innerHTML", "insertAdjacentHTML(", 'setAttribute("style"', "setAttribute('style'"])
      assert.ok(!js.includes(bad), `${file}: ${bad}`);
  }
});


// ---- SPEC-0794: working against waiting ------------------------------------------------------

const day = (projects) => ({ day_start: at(36000), until: at(0), projects });
const dayRow = (project, work_s, held_s, turn_s = 0, causes = {}) => ({ project, work_s, held_s, turn_s, causes });
const spent = (causes, work_s = 600) => ({ work_s, wait_s: Object.values(causes).reduce((n, s) => n + s, 0),
  parked_s: causes.parked || 0, causes });
const queuedRow = (over) => ({ campaign: "Q1", position: 1, spec_id: "S-Q1", spec_title: "Queued one", project: "P",
  blocked_by: [], ready: true, ...over });
const hover = async (body, key, id = "h-body") => {
  const t = await homePage(body);
  t.trigger(key, id).click();
  return t.text("h-pv");
};

test("SPEC-0794 words: causes from 30 seconds on, the longest first, never parked; whole minutes", () => {
  assert.deepEqual(NAMES.waitCauses({ other: 29, gate_slot: 30, dependency: 90, parked: 9999, campaign_slot: 60,
    runner_restart: 40, merge_held: 50 }).map((c) => c[0]),
    ["for other work", "for a free slot", "for main to be green", "for a runner restart", "for a test slot"]);
  assert.deepEqual(NAMES.waitCauses({ other: 31 }), [["for another reason", 31]]);
  assert.deepEqual(NAMES.waitCauses(undefined), []);
  assert.deepEqual([0, 29, 960, 3600, 3900].map(NAMES.waitDur), ["under 1m", "under 1m", "16m", "1h 0m", "1h 5m"]);
});

test("SPEC-0872 words: the new causes and one entry per limited backend with its label", () => {
  assert.deepEqual(NAMES.waitCauses({ between_steps: 90, not_recorded: 60 }),
    [["between steps", 90], ["with no record of why", 60]]);
  const label = "usage limit (claude), until 4:20 pm";
  assert.deepEqual(NAMES.waitCauses({ usage_limit: 730, gate_slot: 100 }, { claude: 700, cursor: 20 },
    { claude: label }), [[label, 700], ["for a test slot", 100]]);
  assert.deepEqual(NAMES.waitCauses({ usage_limit: 700 }, { cursor: 700 }), [["usage limit (cursor)", 700]]);
  assert.deepEqual(NAMES.waitCauses({ usage_limit: 700 }), [["usage limit", 700]]);
});

test("SPEC-0872 held up hover: a limited project row carries the label", async () => {
  const label = "usage limit (claude), until 4:20 pm";
  const row = dayRow("P", 3600, 1200);
  row.causes = { usage_limit: 1200 };
  row.limits = { claude: 1200 };
  const waits_today = Object.assign(day([row]), { limit_labels: { claude: label } });
  const pv = await hover(hsnap({ waits_today }), "waits:", "h-strip");
  assert.ok(pv.includes(label), pv);
});

test("SPEC-0794 status line: held up N% before today's spend; unavailable; nothing without the section", async () => {
  const strip = async (waits_today) => (await homePage(hsnap(waits_today === undefined ? {} : { waits_today }))).text("h-strip");
  const two = day([dayRow("P", 3600, 1200, 999), dayRow("R", 0, 600)]);
  assert.ok((await strip(two)).includes("held up 33%today $1.00"), await strip(two));
  assert.ok((await strip(day([dayRow("P", 1000, 2000)]))).includes("held up 67%"));
  assert.ok((await strip(day([]))).includes("held up 0%"));
  assert.ok((await strip(day([dayRow("R", 0, 0, 600)]))).includes("held up 0%"));
  const t = await homePage(hsnap({ waits_today: two }));
  assert.equal(t.trigger("waits:", "h-strip").find((e) => e.tag === "b")[0].textContent, "33%");
  const bad = await homePage(hsnap({ waits_today: { error: "ValueError: x" } }));
  assert.ok(bad.text("h-strip").includes("held up unavailable"), bad.text("h-strip"));
  assert.ok(bad.text("reason").includes("1 section in error"), bad.text("reason"));
  assert.ok(!(await strip(undefined)).includes("held up"));
  assert.equal((await homePage(hsnap())).trigger("waits:", "h-strip"), undefined);
});

/* SPEC-0910: the day of these documents is 10 hours long, so 36000 s is one item at any time */
test("SPEC-0794 status hover: bars and causes per project, the turn line, the parked note", async () => {
  const pv = await hover(hsnap({ waits_today: day([
    dayRow("Alpha", 108000, 54000, 90000, { campaign_slot: 10800, gate_slot: 43200, merge_held: 10 }),
    dayRow("Beta", 36000, 0, 59),
    dayRow("Gamma", 120, 10800, 60, { gate_slot: 3600, campaign_slot: 3600, merge_held: 3600 })]) }),
    "waits:", "h-strip");
  assert.ok(pv.startsWith("Where the time went today"), pv);
  assert.ok(pv.includes("Where the time went todayItems at any time today, on average" +
    "AlphaWorkingabout 3 itemsWaitingabout 2 itemsfor a test slot80%for a free slot20%" +
    "about 3 items waiting their turn behind other work, not counted" +
    "BetaWorkingabout 1 itemWaitingnone" +
    "GammaWorkingless than one itemWaitingless than one item" +
    "for a test slot34%for a free slot33%for main to be green33%" +
    "less than one item waiting their turn behind other work, not counted" +
    "Parked time is not counted either."), pv);
  assert.ok(!/\d ?(h|m|min)\b/.test(pv), pv);
  const none = await hover(hsnap({ waits_today: day([]) }), "waits:", "h-strip");
  assert.ok(none.includes("Where the time went todayNothing yet today."), none);
  const bad = await hover(hsnap({ waits_today: { error: "E: x" } }), "waits:", "h-strip");
  assert.ok(bad.includes("Where the time went todayunavailable"), bad);
});

test("SPEC-0910 status hover: the day runs to the later of `until` and the server clock, 60 s at least", async () => {
  const said = async (over, work_s) => {
    const waits_today = Object.assign(day([dayRow("P", work_s, 0)]), over);
    return hover(hsnap({ waits_today }), "waits:", "h-strip");
  };
  /* an unchanged document answers 304: `until` is 7 hours old, and 3 h of the day would say 7 items */
  const old = await said({ until: at(7 * 3600) }, 72000);
  assert.ok(old.includes("Workingabout 2 items"), old);
  const ahead = await said({ until: at(-36000) }, 144000);
  assert.ok(ahead.includes("Workingabout 2 items"), ahead);
  const midnight = { day_start: at(0), until: at(0) };
  const first = await said(midnight, 60);
  assert.ok(first.includes("Workingabout 1 item"), first);
  const half = await said(midnight, 30);
  assert.ok(half.includes("Workingless than one item"), half);
});

test("SPEC-0910 words: items on average, and shares by largest remainder", () => {
  assert.deepEqual([[1, 2], [999, 1000], [1, 1], [149, 100], [3, 2], [25, 10]].map((a) => NAMES.itemsWords(...a)),
    ["less than one item", "less than one item", "about 1 item", "about 1 item", "about 2 items", "about 3 items"]);
  assert.deepEqual(NAMES.shares([1, 1, 1]), [34, 33, 33]);
  assert.deepEqual(NAMES.shares([1, 4, 1]), [17, 67, 16]);              // equal remainders: the earlier one
  assert.deepEqual(NAMES.shares([993, 0, 7]), [99, 0, 1]);
  assert.deepEqual(NAMES.shares([0, 0]), [0, 0]);
  assert.deepEqual(NAMES.shares([]), []);
  assert.deepEqual([[5, 0], [0, 0], [5, 36]].map((a) => NAMES.shareText(...a)), ["under 1%", "0%", "36%"]);
});

test("SPEC-0794 status hover: a document that lost the section says so no longer", () => {
  assert.deepEqual(HOME.previewModel("waits:", HOME.homeView(hsnap())), { gone: true });
  assert.equal(HOME.previewModel("waits:", HOME.homeView(hsnap({ waits_today: day([]) }))).kind, "waits");
});

test("SPEC-0794 Time so far: a campaign card, with the open work stretch and without parked time", async () => {
  const forecast = { low: "2026-11-04T11:00:00Z", high: "2026-11-04T12:00:00Z", no_time: null };
  const totals = spent({ gate_slot: 300, parked: 100, campaign_slot: 20 });
  const pv = await hover(hsnap({ active: [item("A", { forecast, wait_totals: totals, work_since: at(300), wait_now: null })] }), "item:A");
  assert.ok(pv.includes("Time so farWorking15mWaiting5mfor a test slot5mCost"), pv);
  assert.ok(pv.indexOf("Expected to land") >= 0 && pv.indexOf("Expected to land") < pv.indexOf("Time so far"), pv);
});

test("SPEC-0794 Time so far: a queued row with an open wait, before its place in the queue", async () => {
  const row = queuedRow({ wait_totals: spent({}, 0), work_since: null,
    wait_now: { cause: "dependency", since: at(3900) } });
  const pv = await hover(hsnap({ backlog: { count: 1, rows: [row] } }), "q:Q1");
  assert.ok(pv.includes("Time so farWorkingunder 1mWaiting1h 5mfor other work1h 5mPlace in the queue"), pv);
  const waiting = await hover(hsnap({ waiting: [item("W", { state: "WAITING", activity: null,
    wait_totals: spent({ campaign_slot: 60 }), wait_now: { cause: "campaign_slot", since: at(120) } })] }), "item:W");
  assert.ok(waiting.includes("Time so farWorking10mWaiting3mfor a free slot3mCost"), waiting);
});

test("SPEC-0872 Time so far: an open limit wait counts under its backend, with its label", async () => {
  const label = "usage limit (claude), until 4:20 pm";
  const totals = spent({ usage_limit: 60 });
  totals.limits = { claude: 60 };
  const pv = await hover(hsnap({ active: [item("A", { wait_totals: totals, work_since: null,
    wait_now: { cause: "usage_limit", detail: "claude", label, since: at(240) } })] }), "item:A");
  assert.ok(pv.includes("Waiting5m" + label + "5m"), pv);
});

test("SPEC-0794 Time so far: none without totals, and none in the hover of a park or an escalation", async () => {
  for (const over of [{ wait_totals: null, wait_now: null, work_since: null }, {}]) {
    assert.ok(!(await hover(hsnap({ active: [item("A", over)] }), "item:A")).includes("Time so far"));
    assert.ok(!(await hover(hsnap({ backlog: { count: 1, rows: [queuedRow(over)] } }), "q:Q1")).includes("Time so far"));
  }
  const totals = { wait_totals: spent({ gate_slot: 300 }), wait_now: null };
  const body = hsnap({ needs_you: [item("A", totals), item("B", totals)],
    inbox: { escalations: [{ ...E1("e"), campaign: "A" }], parks: [{ campaign: "B", spec_id: "S-B", park: { reason: "x" }, ...totals }] } });
  for (const key of ["esc:e", "park:B"]) {
    const t = await homePage(body);
    t.trigger(key).click();
    assert.ok(t.text("h-pv").length && !t.text("h-pv").includes("Time so far"), key + ": " + t.text("h-pv"));
  }
});

test("SPEC-0872 run page: the waiting causes name a usage limit per backend", DRILL_SKIP, async () => {
  const label = "usage limit (claude), until 4:20 pm";
  const d = drillDoc();
  d.flow.time = { ...d.flow.time, wall_s: 7200 };
  d.waits = { ...spent({ usage_limit: 600 }), limits: { claude: 600 }, limit_labels: { claude: label } };
  const t = await openDrill(d);
  identOf(t, "ident-time").click();
  assert.ok(paneText(t).includes("Waiting 10mUsage limit (claude), until 4:20 pm10m"), paneText(t));
});

test("SPEC-0794 run page: the waiting time beside the total and its causes in the panel", DRILL_SKIP, async () => {
  const run = async (waits) => {
    const d = drillDoc();
    d.flow.time = { ...d.flow.time, wall_s: 7200 };
    if (waits === undefined) delete d.waits; else d.waits = waits;
    const t = await openDrill(d);
    const label = identOf(t, "ident-time").attrs["aria-label"];
    identOf(t, "ident-time").click();
    return { t, label, line: t.doc.getElementById("drill-ident").textContent, panel: paneText(t) };
  };
  const got = await run(spent({ gate_slot: 400, campaign_slot: 600, parked: 400, other: 5 }));
  assert.ok(got.line.includes("2h 0m 17m of it waiting"), got.line);
  assert.equal(got.label, "Total time 2h 0m, 17m of it waiting; time per stage");
  const muted = identOf(got.t, "ident-time").find((e) => e.classList.contains("muted"))[0];
  assert.equal(muted.textContent, " 17m of it waiting");
  assert.ok(got.panel.includes("Waiting 17mFor a free slot10mFor a test slot7m"), got.panel);
  assert.ok(!/between steps|parked for/i.test(got.panel), got.panel);
  assert.ok(got.panel.indexOf("Time per stage") < got.panel.indexOf("Waiting 17m"), got.panel);
  for (const without of [undefined, { error: "ValueError: no" }]) {
    const none = await run(without);
    assert.equal(none.label, "Total time 2h 0m; time per stage");
    assert.ok(!none.line.includes("of it waiting") && !none.panel.includes("Waiting 17m") && !none.panel.includes("For a free slot"), none.panel);
  }
});

// ---- SPEC-0799: the queue order suggestions ---------------------------------------------

const sugWork = (ref, title) => ({ ref, campaign: ref, title, identity: { project: "P", kind: "work", idea_id: ref, spec_id: null } });
const SUG = (id, over = {}) => ({ id, project: "P", edit: "add_wait", reason: "A and B change the same files: x.py", priority: null,
  keeps: [], saved_s: null, locked: false, target: sugWork("IDEA-1", "First thing"), other: sugWork("IDEA-2", "Second thing"), ...over });
const SUGS = [SUG("a"), SUG("b", { edit: "drop_wait", reason: "remove it", keeps: ["IDEA-3", "IDEA-4"], saved_s: 3720, other: { ref: "SPEC-7" } }),
  SUG("c", { edit: "prioritize", reason: "a person waits for it", priority: 2, saved_s: 60, locked: true, other: null })];
const sugSnap = (suggestions, over = {}) => hsnap({ ordering: { suggestions }, ...over });
const sugPage = async (suggestions) => {
  const t = await homePage(sugSnap(suggestions));
  t.trigger("order:").click();
  const cards = () => t.cls("h-pv", "sug");
  const button = (i, label) => cards()[i].find((e) => e.tag === "button" && e.textContent === label)[0];
  const say = (status, body) => t.script.push(() => resp(status, body));
  const reload = (next, rev) => t.script.push(ok({ ...sugSnap(next), rev }, GEN + 6000));
  const posted = () => posts(t).map((p) => [p.url, JSON.parse(p.opts.body)]);
  return { ...t, cards, button, say, reload, posted, pv: () => t.text("h-pv") };
};
const sugHead = (t) => t.find("h-body", (e) => e.attrs && e.attrs["aria-label"] === "Queued")[0].children[0];

test("SPEC-0799 the Queued head: a count, nothing with none, unavailable on an error", async () => {
  const order = (t) => byClass(sugHead(t), "order");
  for (const [list, words] of [[SUGS.slice(0, 1), "1 order suggestion"], [SUGS, "3 order suggestions"]]) {
    const t = await homePage(sugSnap(list));
    assert.equal(order(t)[0].textContent, words);
    assert.equal(order(t)[0].tag, "span", "a span, so that sayMore keeps it");
  }
  const rows = Array.from({ length: 200 }, (_, i) => ({ campaign: `Q${i}`, spec_id: `S-${i}`, spec_title: `T${i}`, project: "P", position: i + 1 }));
  const full = await homePage(sugSnap(SUGS, { backlog: { count: 200, rows } }));
  assert.match(sugHead(full).textContent, /3 order suggestions\d+ more$/, "before the more trigger");
  const plain = await homePage(hsnap());
  const none = await homePage(sugSnap([]));
  assert.equal(sugHead(none).textContent, sugHead(plain).textContent);
  assert.equal(order(none).length, 0);
  const bad = await homePage(hsnap({ ordering: { error: "RecordError: x" } }));
  assert.equal(order(bad)[0].textContent, "suggestions unavailable");
  assert.ok(order(bad)[0].classList.contains("mu"));
});

test("SPEC-0799 the cards of the three edits, the saving line and a locked one", async () => {
  const t = await sugPage(SUGS);
  assert.ok(t.pv().startsWith("3 order suggestions"), t.pv());
  const [add, drop, prio] = t.cards().map((c) => c.textContent);
  assert.match(add, /First thing.*should wait for.*Second thing.*Both change x\.py, so side by side they would collide\./);
  assert.match(add, /Let it waitNot this one$/);
  assert.ok(!add.includes("sooner") && !add.includes("by hand"));
  assert.match(drop, /does not need to wait for.*SPEC-7.*They share no files, and neither needs the other\. It then also waits for IDEA-3, IDEA-4, in its place\./);
  assert.match(drop, /It and the work waiting for it finish about 1h 2m sooner\.Stop waitingNot this one$/);
  assert.match(prio, /should get priority 2a person waits for it/);
  assert.match(prio, /This replaces an order set by hand\.Set priority 2Not this one$/);
  assert.ok(!prio.includes("sooner"), "60 s is not over 60");
  const other = await sugPage([SUG("a", { reason: "A names x, which B adds" }), SUG("b", { edit: "drop_wait", saved_s: 61 })]);
  assert.ok(other.cards()[0].textContent.includes("A names x, which B adds"));
  assert.ok(!other.cards()[1].textContent.includes("also waits"));
  assert.ok(other.cards()[1].textContent.includes("sooner"));
});

test("SPEC-0799 one click posts plan then apply; the card leaves and the snapshot is read again", async () => {
  for (const [label, form] of [["Let it wait", "apply"], ["Not this one", "dismiss"]]) {
    const t = await sugPage([SUG("a")]);
    let release;
    t.say(200, { plan_token: "tok" });
    t.script.push(() => new Promise((r) => { release = r; }));
    t.button(0, label).click();
    await settled(t);
    assert.deepEqual(t.posted(), [["/api/order/a/plan", { form }], ["/api/order/a/apply", { form, plan_token: "tok" }]]);
    for (const name of ["Let it wait", "Not this one"]) assert.ok("disabled" in t.button(0, name).attrs, name);
    t.button(0, label).click();
    assert.equal(posts(t).length, 2, "nothing more while it runs");
    const reads = t.calls.length;
    t.reload([SUG("a")], "r2");                       // a document from before the write
    release(resp(200, { summary: "done" }));
    await settled(t);
    assert.ok(t.calls.length > reads, "the snapshot is fetched again");
    assert.ok(t.pv().includes("Order suggestions") && t.pv().includes("None left."), t.pv());
    assert.ok(!sugHead(t).textContent.includes("suggestion"));
  }
});

test("SPEC-0799 a refusal and a timeout show on the card, with working buttons, over an update", async () => {
  const t = await sugPage([SUG("a")]);
  t.say(409, { error: "IDEA-1 is IMPLEMENTING", status: "not_applied" });
  t.reload([SUG("a")], "r2");
  t.button(0, "Let it wait").click();
  await settled(t);
  assert.equal(posts(t).length, 1, "a refused plan is not applied");
  assert.ok(t.cards()[0].textContent.includes("IDEA-1 is IMPLEMENTING"), t.pv());
  assert.ok(!("disabled" in t.button(0, "Let it wait").attrs));
  t.reload([SUG("a"), SUG("b")], "r3");
  await t.clock.advance(15000, settle);
  assert.equal(t.cards().length, 2);
  assert.ok(t.cards()[0].textContent.includes("IDEA-1 is IMPLEMENTING"), "kept over an update");

  t.say(200, { plan_token: "tok" });
  t.script.push(() => new Promise(() => {}));
  t.button(0, "Let it wait").click();
  await settled(t);
  assert.ok("disabled" in t.button(0, "Not this one").attrs);
  t.reload([SUG("a"), SUG("b")], "r4");
  await t.clock.advance(21000, settle);
  assert.ok(t.cards()[0].textContent.includes("No reply from the dashboard within 20 s."), t.pv());
  assert.ok(!("disabled" in t.button(0, "Not this one").attrs));
});

test("SPEC-0799 a stale CSRF value is read again and both are posted once more", async () => {
  const t = await sugPage([SUG("a")]);
  t.say(200, { plan_token: "old" });
  t.say(403, { reason: "bad_csrf" });
  t.script.push(() => ({ status: 200, headers: { get: () => null }, text: async () => '<meta name="nw-csrf" content="c2">' }));
  t.say(200, { plan_token: "new" });
  t.say(200, { summary: "done" });
  t.reload([], "r2");
  t.button(0, "Let it wait").click();
  await settled(t);
  assert.deepEqual(t.posted().map(([url, b]) => [url.split("/").pop(), b.plan_token]),
    [["plan", undefined], ["apply", "old"], ["plan", undefined], ["apply", "new"]]);
  assert.equal(posts(t)[3].opts.headers["X-NW-CSRF"], "c2");
  assert.ok(t.pv().includes("None left."), t.pv());
});

test("SPEC-0799 an answered card that left the document shows again if it returns", async () => {
  const t = await sugPage([SUG("a")]);
  t.say(200, { plan_token: "tok" });
  t.say(200, { summary: "done" });
  t.reload([], "r2");
  t.button(0, "Let it wait").click();
  await settled(t);
  assert.ok(t.pv().includes("None left."), t.pv());
  t.reload([SUG("a")], "r3");
  await t.clock.advance(15000, settle);
  assert.equal(t.cards().length, 1);
  assert.ok(sugHead(t).textContent.includes("1 order suggestion"));
});

test("SPEC-0799 a section that turns into an error closes the open panel and is counted", async () => {
  const t = await sugPage([SUG("a")]);
  t.script.push(ok(hsnap({ ordering: { error: "RecordError: x" }, rev: "r2" }), GEN + 6000));
  await t.clock.advance(15000, settle);
  assert.equal(t.pv(), "");
  assert.ok(sugHead(t).textContent.includes("suggestions unavailable"));
  assert.match(t.text("reason"), /1 section in error/);
});

// ---- SPEC-0802: the queue order set by hand ------------------------------------------------

const qhRow = (n, over = {}) => ({ campaign: `Q${n}`, position: n, label: `SPEC-9${n}`, spec_id: `SPEC-9${n}`,
  spec_title: `Title ${n}`, project: "P", blocked_by: [], ready: true, ...over });
const qhSnap = (moves = [], rows = [qhRow(1), qhRow(2), qhRow(3, { blocked_by: ["waiting on SPEC-1 (x)"] })], over = {}) =>
  hsnap({ slots: { busy: 4, total: 4 }, active: [item("R", { spec_id: "SPEC-1" })],
    backlog: { count: rows.length, rows, moves }, ...over });
async function qhPage(body = qhSnap(), width = 1280) {
  const t = await homePage(body, width);
  const head = () => t.find("h-body", (e) => e.attrs && e.attrs["aria-label"] === "Queued")[0].children[0];
  const row = (n) => t.trigger(`q:Q${n}`);
  const button = (label) => t.find("h-pv", (e) => e.tag === "button" && e.textContent === label)[0];
  const say = (status, reply) => t.script.push(() => resp(status, reply));
  const ok2 = () => { say(200, { plan_token: "tok" }); say(200, { summary: "done" }); };
  const posted = () => posts(t).map((p) => [p.url, JSON.parse(p.opts.body)]);
  const both = (body_) => [["/api/queue-order/plan", body_], ["/api/queue-order/apply", { plan_token: "tok", ...body_ }]];
  const press = (n, x = 0, y = 0) => row(n).fire("pointerdown", { button: 0, clientX: x, clientY: y });
  const move = (under, y) => { t.doc.under = under; t.doc.fire("pointermove", { clientX: 0, clientY: y }); };
  const release = () => t.doc.fire("pointerup", { clientX: 0, clientY: 0 });
  const ghosts = () => t.find("h-body", (e) => e.classList.contains("qghost"));
  return { ...t, head, row, button, say, ok2, posted, both, press, move, release, ghosts, pv: () => t.text("h-pv") };
}
const off = (b) => "disabled" in b.attrs;
const BUTTONS = ["First", "Up", "Down", "Last"];

test("SPEC-0802 the row's hover: four buttons, the disabled ones, the waiting line, one move", async () => {
  const t = await qhPage();
  for (const [n, disabled] of [[1, [true, true, false, false]], [2, [false, false, false, false]],
    [3, [false, false, true, true]]]) {
    t.row(n).click();
    assert.ok(t.pv().includes("Place in the queue"), t.pv());
    assert.deepEqual(BUTTONS.map((l) => off(t.button(l))), disabled, `row ${n}`);
    assert.equal(t.pv().includes("It keeps waiting for the work above, wherever it stands."), n === 3);
  }
  for (const [n, label, before] of [[3, "First", "Q1"], [3, "Up", "Q2"], [1, "Down", "Q3"], [1, "Last", null]]) {
    const one = await qhPage();
    one.row(n).click();
    one.ok2();
    one.button(label).click();
    await settled(one);
    assert.deepEqual(one.posted(), one.both({ form: "move", campaign: `Q${n}`, before }), label);
    assert.ok(one.calls.length > 3, "the snapshot is read again");
  }
});

test("SPEC-0802 the head: the trigger only with a listed move, and the panel's words", async () => {
  for (const moves of [[], null]) {
    const t = await qhPage(qhSnap(moves));
    assert.ok(!t.head().textContent.includes("You changed the order"));
  }
  const t = await qhPage(qhSnap([{ campaign: "Q1", from: 3 }, { campaign: "P1", from: 5, parked: true, title: "Held one" }],
    undefined, { ordering: { suggestions: [SUG("a")] } }));
  assert.match(t.head().textContent, /You changed the order1 order suggestion$/);
  t.trigger("mine:").click();
  for (const words of [/^You changed the order/, /Title 1from 3 to 1/, /Held onefrom 5, parked/,
    /nw does not change an order you set\./, /Undo the last moveUndo all/]) assert.match(t.pv(), words);
  for (const [label, form] of [["Undo the last move", "undo"], ["Undo all", "undo_all"]]) {
    const one = await qhPage(qhSnap([{ campaign: "Q1", from: 3 }]));
    one.trigger("mine:").click();
    one.ok2();
    one.button(label).click();
    await settled(one);
    assert.deepEqual(one.posted(), one.both({ form }), label);
  }
});

test("SPEC-0802 a drag down and up posts the place, with a line on the row it passes", async () => {
  for (const [from, over, line, before] of [[1, 2, "qunder", "Q3"], [3, 1, "qover", "Q1"], [1, 3, "qunder", null]]) {
    const t = await qhPage();
    t.ok2();
    t.press(from);
    t.move(t.row(over), 40);
    assert.equal(t.ghosts()[0].textContent, `Title ${from}`);
    assert.ok(t.row(over).classList.contains(line), `${from} over ${over}`);
    t.release();
    assert.equal(t.ghosts().length, 0);
    await settled(t);
    assert.deepEqual(t.posted(), t.both({ form: "move", campaign: `Q${from}`, before }));
  }
});

test("SPEC-0802 the list is not redrawn during a drag; a drop on itself and Escape post nothing", async () => {
  const t = await qhPage();
  const first = t.row(1);
  t.press(1);
  t.move(t.row(2), 40);
  t.script.push(ok({ ...qhSnap([], [qhRow(1)]), rev: "r2" }, GEN + 6000));
  await t.clock.advance(15000, settle);
  assert.equal(t.row(1), first, "the same nodes");
  assert.ok(t.row(2));
  t.doc.fire("keydown", { key: "Escape" });
  assert.equal(t.ghosts().length, 0);
  assert.ok(!t.row(2), "what arrived is drawn after the drag");
  t.release();
  const own = await qhPage();
  own.press(1);
  own.move(own.row(1), 40);
  own.release();
  own.press(1);
  own.move(own.row(2), 40);
  own.doc.fire("pointercancel", {});
  assert.equal(own.ghosts().length, 0);
  assert.equal(posts(t).length + posts(own).length, 0);
});

test("SPEC-0802 a press that moves under 6px stays a click, and a phone has no drag", async () => {
  const t = await qhPage();
  t.press(1);
  t.move(t.row(2), 5);
  assert.equal(t.ghosts().length, 0);
  t.release();
  const ph = await qhPage(qhSnap(), 400);
  ph.press(1);
  ph.move(ph.row(2), 40);
  assert.equal(ph.ghosts().length, 0);
  ph.release();
  assert.equal(posts(t).length + posts(ph).length, 0);
  ph.row(2).click();
  assert.ok(BUTTONS.every((l) => ph.button(l)), "the buttons work there");
});

test("SPEC-0802 a refusal and a timeout show in the Queued head until the next move", async () => {
  const t = await qhPage();
  t.row(2).click();
  t.say(409, { error: "the queue changed: Q2 is no longer queued" });
  t.button("Up").click();
  await settled(t);
  assert.equal(posts(t).length, 1, "a refused plan is not applied");
  assert.ok(t.head().textContent.includes("the queue changed: Q2 is no longer queued"));
  t.say(200, { plan_token: "tok" });
  t.script.push(() => new Promise(() => {}));
  t.button("Up").click();
  await settled(t);
  assert.ok(!t.head().textContent.includes("no longer queued"), "gone with the next move");
  assert.ok(BUTTONS.every((l) => off(t.button(l))), "disabled meanwhile");
  t.press(1);
  t.move(t.row(2), 40);
  assert.equal(t.ghosts().length, 0, "no drag while a move is being sent");
  await t.clock.advance(60000, settle);
  assert.match(t.head().textContent, /No reply from the dashboard within/);
});

test("SPEC-0802 a stale CSRF value is read again; an emptied record closes the panel", async () => {
  const t = await qhPage(qhSnap([{ campaign: "Q1", from: 3 }]));
  t.trigger("mine:").click();
  t.say(200, { plan_token: "old" });
  t.say(403, { reason: "bad_csrf" });
  t.script.push(() => ({ status: 200, headers: { get: () => null }, text: async () => '<meta name="nw-csrf" content="c2">' }));
  t.say(200, { plan_token: "new" });
  t.say(200, { summary: "done" });
  t.script.push(ok({ ...qhSnap([]), rev: "r2" }, GEN + 6000));
  t.button("Undo all").click();
  await settled(t);
  assert.deepEqual(t.posted().map(([url, b]) => [url.split("/").pop(), b.plan_token]),
    [["plan", undefined], ["apply", "old"], ["plan", undefined], ["apply", "new"]]);
  assert.equal(t.pv(), "");
  assert.ok(!t.head().textContent.includes("You changed the order"));
});

test("SPEC-0802 a row of the whole list can be dragged, and the list stays open", async () => {
  const rows = Array.from({ length: 90 }, (_, i) => qhRow(i + 1));
  const t = await qhPage(qhSnap([], rows));
  t.trigger("list:q").click();
  const inList = (n) => t.find("h-pv", (e) => e.attrs && e.attrs["data-cid"] === `Q${n}`)[0];
  t.ok2();
  inList(80).fire("pointerdown", { button: 0, clientX: 0, clientY: 0 });
  t.move(inList(2), 40);
  assert.equal(t.ghosts()[0].textContent, "Title 80");
  assert.ok(t.pv().startsWith("The whole queue"), "the list is still open");
  assert.ok(inList(2).classList.contains("qover"));
  t.release();
  await settled(t);
  assert.deepEqual(t.posted(), t.both({ form: "move", campaign: "Q80", before: "Q2" }));
});

test("SPEC-0802 a wait for you also says it keeps waiting", async () => {
  const t = await qhPage(qhSnap([], [qhRow(1), qhRow(2, { blocked_by: ["waiting on SPEC-2 (x)"] })],
    { needs_you: [item("Y", { spec_id: "SPEC-2", state: "PARKED" })] }));
  t.row(2).click();
  assert.ok(t.pv().includes("It keeps waiting for the work above, wherever it stands."), t.pv());
});

test("SPEC-0802 the release of a drag, also after Escape, is no click", async () => {
  const swallowed = (t) => { let n = 0; t.doc.fire("click", { preventDefault: () => { n += 1; } }); return n > 0; };
  for (const escape of [false, true]) {
    const t = await qhPage();
    t.press(1);
    t.move(t.row(1), 40);                 // over itself: nothing is posted
    if (escape) t.doc.fire("keydown", { key: "Escape" });
    t.release();
    assert.ok(swallowed(t), `escape ${escape}`);
    await t.clock.advance(1, settle);
    assert.ok(!swallowed(t), "only the click that the release makes");
  }
});

test("lanes: a child of an epic in another project is matched by the parent's project", () => {
  const epic = { id: "SPEC-0785", project: "Meta-Tools" };
  const child = { project: "boardwright", parent: { id: "SPEC-0785", project: "Meta-Tools" } };
  const local = { project: "boardwright", parent: { id: "SPEC-0785" } };
  assert.deepEqual(LANES.openChildren([child, local], epic), [child]);

  const row = (project, id, kind, parent) => ({
    key: project + "/" + id, id, project, kind, parent, spec_status: "accepted", title: id,
    short_title: id, state: null, started: false, section: "specs_ready", needs: [],
    also_needs: [], cycle: [], children: [], frees: 0, frees_ids: [], waiters: [] });
  const m = LANES.model({ sections: [{ key: "specs_ready", rows: [
    { ...row("Meta-Tools", "SPEC-0785", "epic", null), progress: [],
      parts: { finished: 0, rejected: 0, total: 1, open_scope: 0, closable: false } },
    row("boardwright", "SPEC-0002", "feature", child.parent),
    row("boardwright", "SPEC-0003", "feature", local.parent)] }] }, null);
  assert.equal(m.blocks.get("boardwright/SPEC-0002").own, "Meta-Tools/SPEC-0785");
  assert.equal(m.blocks.get("boardwright/SPEC-0003").own, null);
});

// ---- SPEC-0809: the changes the automatic mode made -----------------------------------------

const CHG = (id, over = {}) => ({ id, project: "P", edit: "add_wait", reason: `why ${id}`, at: "t", from: null, to: null,
  added: ["IDEA-2"], target: sugWork("IDEA-1", "First thing"), other: { ref: "IDEA-2" }, ...over });
const chgSnap = (suggestions, changes) => hsnap({ ordering: { suggestions, changes } });

test("SPEC-0809 the trigger names suggestions, changes, both or neither", async () => {
  for (const [sugs, chgs, words] of [[[SUG("a")], [], "1 order suggestion"], [[SUG("a")], [CHG("x"), CHG("y")], "1 order suggestion · 2 changed by nw"],
    [[], [CHG("x")], "1 changed by nw"], [[], [], null]]) {
    const t = await homePage(chgSnap(sugs, chgs));
    const order = byClass(sugHead(t), "order");
    assert.equal(order.length ? order[0].textContent : null, words);
  }
});

test("SPEC-0809 one row per change after the cards, with its line, reason and Undo", async () => {
  const t = await homePage(chgSnap([SUG("a")], [CHG("x"),
    CHG("y", { edit: "drop_wait", added: [] }), CHG("z", { edit: "drop_wait", added: ["IDEA-3", "IDEA-4"] }),
    CHG("w", { edit: "prioritize", from: 3, to: 2, other: null, added: [] })]));
  t.trigger("order:").click();
  const [card, x, y, z, w] = t.cls("h-pv", "sug").map((c) => c.textContent);
  assert.match(card, /Let it wait/);
  assert.match(x, /First thingnw: now waits for IDEA-2why xUndo$/);
  assert.match(y, /nw: no longer waits for IDEA-2why yUndo$/);
  assert.match(z, /nw: no longer waits for IDEA-2; now waits for IDEA-3, IDEA-4why zUndo$/);
  assert.match(w, /nw: priority 3 → 2why wUndo$/);
});

test("SPEC-0809 Undo posts plan then apply with the form undo, and the row leaves", async () => {
  const t = await homePage(chgSnap([], [CHG("x")]));
  t.trigger("order:").click();
  t.script.push(() => resp(200, { plan_token: "tok" }));
  t.script.push(() => resp(200, { summary: "done" }));
  t.script.push(ok({ ...chgSnap([], [CHG("x")]), rev: "r2" }, GEN + 6000));      // from before the write
  t.cls("h-pv", "sug")[0].find((e) => e.tag === "button" && e.textContent === "Undo")[0].click();
  await settled(t);
  assert.deepEqual(posts(t).map((p) => [p.url, JSON.parse(p.opts.body)]),
    [["/api/order/x/plan", { form: "undo" }], ["/api/order/x/apply", { form: "undo", plan_token: "tok" }]]);
  assert.equal(t.cls("h-pv", "sug").length, 0);
  assert.ok(t.text("h-pv").includes("None left."), t.text("h-pv"));
});

test("SPEC-0809 a refused Undo shows on its row", async () => {
  const t = await homePage(chgSnap([], [CHG("x")]));
  t.trigger("order:").click();
  t.script.push(() => resp(409, { error: "IDEA-1 is IMPLEMENTING; it already started" }));
  t.script.push(ok({ ...chgSnap([], [CHG("x")]), rev: "r2" }, GEN + 6000));
  t.cls("h-pv", "sug")[0].find((e) => e.tag === "button" && e.textContent === "Undo")[0].click();
  await settled(t);
  assert.ok(t.cls("h-pv", "sug")[0].textContent.includes("already started"));
});

// ---- SPEC-0816: a parked item on the main page ----

const NOTE = "decision wait (park-wait): waits for the merge of SPEC-9\nsecond line";
const parkedItem = (campaign, over = {}) => item(campaign, { state: "PARKED", activity: null, cost_usd: 0,
  waits_for_text: "the merge of SPEC-9", progress: prog({ attempts: [att(1)] }),
  park: { reason: "rebase_conflict", detail: "conflict in x", decision: { text: NOTE } }, ...over });
const busyItems = (n) => Array.from({ length: n }, (_, i) => item("N" + i, { cost_usd: 5, created_at: at(5000),
  progress: prog({ attempts: [back(1, 50), att(2)] }) }));
const cardIds = (t) => t.cls("h-body", "it").map((e) => e.attrs["data-pv"]);
const spans = (node, ...classes) => node.find((e) => classes.every((c) => e.classList.contains(c)));
const occurrences = (text, words) => text.split(words).length - 1;

function assertParkedCard(t, id) {
  const k = t.trigger("item:" + id);
  for (const c of ["it", "pk", "parked"]) assert.ok(k.classList.contains(c), c + " in " + k.classList.toString());
  assert.deepEqual(spans(k, "st", "wt").map((e) => e.textContent), ["Parked, waits for the merge of SPEC-9"]);
  assert.deepEqual(spans(k, "el", "wt").filter((e) => !e.classList.contains("st")).map((e) => e.textContent),
    ["waits for the merge of SPEC-9"]);
  assert.ok(!k.textContent.includes("Between steps") && !k.textContent.includes("second line"), k.textContent);
  assert.ok(k.textContent.includes("$0.00") && k.textContent.includes("of $15"), "cost and cap stay");
  assert.equal(spans(k, "gauge").length, k.classList.contains("L") ? 1 : 0, "no run gauge; L keeps the cost one");
  assert.equal(spans(k, "steps")[0].find((e) => e.tag === "u" && e.classList.contains("c")).length, 1, "the dot the rule colors");
  return k;
}

test("SPEC-0816 one conductor-owned park: amber line, amber card with its reason, first in the grid", async () => {
  const t = await homePage(hsnap({ active: [item("A", { created_at: at(5000) })], conductor_handling: [parkedItem("K")] }));
  assert.equal(t.text("reason"), "1 parked");
  const line = HOME.homeView(hsnap({ conductor_handling: [parkedItem("K")] })).trouble;
  assert.deepEqual([line.dot, line.msg], ["w", "1 parked"]);
  assert.deepEqual(cardIds(t), ["item:K", "item:A"]);
  assertParkedCard(t, "K");
  const a = t.trigger("item:A");
  assert.ok(!a.classList.contains("pk") && !a.classList.contains("parked") && !spans(a, "wt").length);
  assert.ok(a.textContent.includes("Implementer"), "a running card keeps its run line");
});

test("SPEC-0816 the drawn parked card at densities L, M and S", async () => {
  const body = (n) => hsnap({ active: busyItems(n), conductor_handling: [parkedItem("K")] });
  const large = await homePage(hsnap({ conductor_handling: [parkedItem("K")] }));
  assert.ok(assertParkedCard(large, "K").classList.contains("L"));
  const phone = await homePage(body(1), 390, 800);
  const m = assertParkedCard(phone, "K");
  assert.ok(!m.classList.contains("L") && m.textContent.includes("The spec was accepted"), "M has its third line");
  assert.equal(HOME.gridLayout(21, 1280, 800, false, false).density, "S");
  const small = await homePage(body(20));
  const s = assertParkedCard(small, "K");
  assert.ok(!s.classList.contains("L") && !s.textContent.includes("The spec was accepted"), "S has no third line");
  assert.equal(s.children.length, m.children.length - 1);
});

test("SPEC-0816 troubleModel: parks by owner, a pending request, a red state and no park", () => {
  const line = (over, conn = "ok") => {
    const t = HOME.homeView(hsnap(over), { conn }).trouble;
    return [t.dot, t.msg];
  };
  const mine = { escalations: [], parks: [{ campaign: "H", park: { reason: "budget_cap" } }] };
  const down = { ...hsnap().health, runner: { lease: { held: false } } };
  assert.deepEqual(line({ inbox: mine, conductor_handling: [parkedItem("K")] }), ["w", "1 need you, 1 parked"]);
  assert.deepEqual(line({ inbox: mine }), ["w", "1 need you"], "a human-owned park is not counted twice");
  assert.deepEqual(line({ conductor_handling: [parkedItem("K"), parkedItem("J")] }), ["w", "2 parked"]);
  assert.deepEqual(line({ active: [item("A")], conductor_handling: [item("A", { state: "IMPLEMENTING" })] }), ["w", "1 parked"]);
  assert.deepEqual(line({ health: down, conductor_handling: [parkedItem("K")] }), ["r", "runner down, 1 parked"]);
  assert.deepEqual(line({ conductor_handling: [parkedItem("K")] }, "stale"), ["g", "stale"]);
  assert.deepEqual(line({}), ["ok", "all good"]);
  assert.deepEqual(line({ conductor_handling: { error: "x" } }), ["w", "1 section in error"]);
});

test("SPEC-0816 homeView: parked, running, waiting, oldest first; a pending request stays running", async () => {
  const body = hsnap({ active: [item("A2", { created_at: at(100) }), item("A1", { created_at: at(700) })],
    waiting: [item("W", { state: "WAITING", created_at: at(9000) })],
    conductor_handling: [parkedItem("K2", { created_at: at(200) }), parkedItem("K1", { created_at: at(8000) }),
      item("A1", { created_at: at(700) }), parkedItem("W", { created_at: at(9000) })] });
  const view = HOME.homeView(body);
  assert.deepEqual(view.cards.map((c) => [c.campaign, c.kind]),
    [["K1", "conductor"], ["K2", "conductor"], ["A1", "active"], ["A2", "active"], ["W", "waiting"]]);
  const t = await homePage(body);
  assert.deepEqual(cardIds(t), ["item:K1", "item:K2", "item:A1", "item:A2", "item:W"]);
  const a = t.trigger("item:A1");
  assert.ok(!a.classList.contains("parked") && !a.classList.contains("pk"), a.classList.toString());
});

test("SPEC-0816 cardModel: the reason line's three sources, its prefix, several lines and the detail", () => {
  const park = (p, over = {}) => {
    const m = card({ park: p, ...over }, "conductor");
    return [m.parkText, m.parkDetail];
  };
  assert.deepEqual(park({ decision: { text: NOTE }, detail: "conflict in x", reason: "r" }),
    ["waits for the merge of SPEC-9", "conflict in x"]);
  assert.deepEqual(park({ decision: { text: "\n  a plain note \nmore" }, detail: "d" }), ["a plain note", "d"]);
  assert.deepEqual(park({ decision: { text: "a decision wait (r): inside" } }), ["a decision wait (r): inside", null]);
  assert.deepEqual(park({ decision: { text: "decision wait (r): " }, detail: "only detail" }), ["only detail", null]);
  assert.deepEqual(park({ detail: "first\nsecond", reason: "r" }), ["first", "first\nsecond"]);
  assert.deepEqual(park({ detail: "", reason: "loop_exhausted" }), ["Loop exhausted", null]);
  assert.deepEqual(park({}, { progress: prog({ park_reason: "budget_cap" }) }), ["Budget cap", null]);
  assert.deepEqual(park(undefined), ["Parked", null]);
  assert.deepEqual([card({}).parkText, card({}).parkDetail], [null, null]);
});

test("SPEC-0816 the parked card's preview: the reason in full and, when different, the detail", async () => {
  const long = "waits for " + "a very long reason ".repeat(20).trim();
  const t = await homePage(hsnap({ conductor_handling: [
    parkedItem("K", { park: { detail: "conflict in x\nand y", decision: { text: "decision wait (r): " + long } } }),
    parkedItem("J", { park: { detail: "out of loops" } })] }));
  t.trigger("item:K").click();
  assert.ok(t.text("h-pv").includes("Parked" + long + "conflict in x\nand y"), t.text("h-pv"));
  t.trigger("item:J").click();
  assert.ok(t.text("h-pv").includes("Parkedout of loops"), t.text("h-pv"));
  assert.equal(occurrences(t.text("h-pv"), "out of loops"), 1, "the same words once");
});

test("SPEC-0816 a small window folds running cards, never a parked one", async () => {
  const t = await homePage(hsnap({ active: busyItems(40), conductor_handling: [parkedItem("K"), parkedItem("J")] }));
  assert.deepEqual(cardIds(t).slice(0, 2), ["item:K", "item:J"]);
  const inGrid = cardIds(t).length, folded = 42 - inGrid;
  assert.ok(folded > 0);
  assert.ok(t.text("h-body").includes(`+ ${folded} more runningthose sent back least`), t.text("h-body"));
  t.trigger("list:cards").click();
  const listed = t.find("h-pv", (e) => e.attrs["data-pv"] !== undefined).map((e) => e.attrs["data-pv"]);
  assert.equal(listed.length, folded);
  assert.ok(listed.every((k) => k.startsWith("item:N")), listed.join());
});

test("SPEC-0816 foldCalm and the page: parked cards over capacity are all drawn, with no tile", async () => {
  const c = [{ campaign: "p", kind: "conductor", backs: 0, cost: 0 }, { campaign: "a", kind: "active", backs: 3, cost: 9 },
    { campaign: "w", kind: "waiting", backs: 1, cost: 1 }];
  const ids = (split) => split.map((x) => x.map((y) => y.campaign));
  assert.deepEqual(ids(HOME.foldCalm(c, 1)), [["p", "a"], ["w"]]);
  assert.deepEqual(ids(HOME.foldCalm(c, 3)), [["p"], ["w", "a"]]);
  assert.deepEqual(ids(HOME.foldCalm([c[0]], 1)), [["p"], []]);

  const parks = Array.from({ length: 40 }, (_, i) => parkedItem("K" + i));
  assert.ok(HOME.gridLayout(40, 1280, 800, false, false).folded > 0, "they do not all fit");
  const only = await homePage(hsnap({ conductor_handling: parks }));
  assert.equal(cardIds(only).length, 40);
  assert.ok(!only.text("h-body").includes("more running") && !only.trigger("list:cards"));

  const mixed = await homePage(hsnap({ active: busyItems(3), conductor_handling: parks }));
  assert.equal(cardIds(mixed).length, 40, "every parked card, no running one");
  assert.ok(mixed.text("h-body").includes("+ 3 more running"), mixed.text("h-body"));
});

/* ---- SPEC-0861: nw's own code notices are for its developers ---- */

const UPDATE = "nw is updating; new work starts shortly";
/* what the shared header, the home header and the runner details say for one `health` */
async function notices(dev, runner, more = {}) {
  const base = hsnap().health;
  const health = { ...base, ...more, runner: runner === undefined ? base.runner : { ...base.runner, ...runner } };
  if (dev === null) delete health.develops_nw;
  else health.develops_nw = dev;
  const body = hsnap({ health });
  const home = await homePage(body);
  const headline = home.text("reason");
  const color = () => ["green", "amber", "red", "grey"].filter((c) => home.doc.getElementById("dot").classList.contains(c)).join();
  const homeColor = color(), wraps = home.doc.getElementById("reason").classList.contains("whole");
  const two = home.doc.getElementById("reason").classList.contains("two");
  const strip = home.text("h-strip");
  home.trigger("runner:", "h-strip").click();
  const details = home.text("h-pv");
  home.location.hash = "#/flow";
  home.app.route();
  await home.clock.advance(1000, settle);
  return { headline, homeColor, wraps, two, strip, details, header: home.text("reason"), headerColor: color(),
           level: APP.healthLevel(body, "ok") };
}

test("SPEC-0861: stale code, Code and herdr watch show to nw's developers only", async () => {
  const stale = { runner_code: { stale: true } };
  for (const dev of [false, null]) {
    const n = await notices(dev, stale);
    assert.deepEqual([n.headline, n.header, n.level, n.homeColor, n.headerColor],
                     ["all good", "all good", "green", "green", "green"]);
    assert.ok(n.details.includes("Runner is alive") && n.details.includes("Takes new workyes"), n.details);
    assert.ok(!/Code|stale|up to date|herdr watch/.test(n.details), n.details);
  }
  const n = await notices(true, stale);
  assert.deepEqual([n.headline, n.header, n.level, n.homeColor, n.headerColor],
                   ["update pending", "update pending", "grey", "grey", "grey"]);      /* SPEC-0971 */
  assert.ok(n.details.includes("Codestale") && n.details.includes("herdr watch"), n.details);
});

test("SPEC-0861: herdr watch in error counts for nw's developers only", async () => {
  const hw = { herdr_watch: { error: "RuntimeError: no herdr" } };
  const n = await notices(false, undefined, hw);
  assert.deepEqual([n.headline, n.header, n.level], ["all good", "all good", "green"]);
  assert.ok(!n.details.includes("herdr watch"), n.details);
  const dev = await notices(true, undefined, hw);
  assert.deepEqual([dev.headline, dev.header, dev.level], ["1 section in error", "1 section in error", "amber"]);
  assert.ok(dev.details.includes("herdr watchunavailable"), dev.details);
});

test("SPEC-0861: a drain onto new nw code reads as an update and is not amber", async () => {
  const draining = { draining: { reason: "code_changed" } };
  const n = await notices(false, draining);
  assert.deepEqual([n.headline, n.header, n.level, n.homeColor, n.headerColor],
                   [UPDATE, UPDATE, "green", "green", "green"]);
  assert.ok(n.wraps, "the sentence wraps instead of being cut");
  assert.ok(n.details.includes(UPDATE) && !n.details.includes("Takes new work"), n.details);
  /* other warnings and failures keep their level and words, and the sentence follows them */
  const warned = await notices(false, { ...draining, lease: { held: true, pid: 1, stale: true } });
  assert.deepEqual([warned.headerColor, warned.level], ["amber", "amber"]);
  assert.equal(warned.header, "runner not responding, " + UPDATE);
  assert.deepEqual([warned.wraps, warned.two], [true, false], "the update sentence is never cut at two lines");
  assert.ok(warned.headline.endsWith(", " + UPDATE), warned.headline);
  const failed = await notices(false, draining, { conductor: { pid: null, cursor_age_s: 9 } });
  assert.deepEqual([failed.headline, failed.header, failed.level],
                   ["parked items not handled, " + UPDATE, "parked items not handled, " + UPDATE, "red"]);

  const dev = await notices(true, draining);
  assert.deepEqual([dev.headline, dev.header, dev.level, dev.wraps, dev.two],
                   ["update pending", "update pending", "grey", false, false]);        /* SPEC-0971 */
  assert.ok(dev.details.includes("Takes new workno") && !dev.details.includes(UPDATE), dev.details);
});

test("SPEC-0861: another drain, runner down and conductor down read the same either way", async () => {
  for (const dev of [false, true]) {
    const other = await notices(dev, { draining: { reason: "stop" } });
    assert.deepEqual([other.headline, other.header, other.level],
                     ["runner stopping, no new work", "runner stopping, no new work", "amber"]);
    assert.ok(other.details.includes("Takes new workno") && !other.details.includes(UPDATE), other.details);
    const stale = await notices(dev, { lease: { held: true, pid: 1, stale: true } });
    assert.deepEqual([stale.headline, stale.header, stale.level],
                     ["runner not responding", "runner not responding", "amber"]);
    const conductor = await notices(dev, undefined, { conductor: { pid: null, cursor_age_s: 9 } });
    assert.deepEqual([conductor.headline, conductor.header, conductor.level],
                     ["parked items not handled", "parked items not handled", "red"]);
    const down = hsnap().health;
    const body = hsnap({ health: { ...down, develops_nw: dev, runner: { ...down.runner, lease: null } } });
    const t = await homePage(body);
    assert.deepEqual([t.text("reason"), APP.healthLevel(body, "ok")], ["runner down", "red"]);
  }
});

test("SPEC-0874: the top line shows the absence text and what waits, not conductor down", async () => {
  const absence = { state: "not_following", text: "conductor not watching since 14:17",
    waiting: { parks: ["A-1", "A-2"], mail: 1, answers: ["ESC-0001"] } };
  const words = "conductor not watching since 14:17 (4 waiting)";
  const none = { parks: [], mail: 0, answers: [] };
  for (const [cond, want] of [
    [{ pid: null, cursor_age_s: 9, absence }, words],
    /* a follower runs: there is no stopped conductor to replace */
    [{ pid: 7, cursor_age_s: 9, absence: { ...absence, state: "unresponsive",
      text: "conductor unresponsive since 14:17", waiting: none } },
      "conductor unresponsive since 14:17 (0 waiting)"],
    [{ pid: null, cursor_age_s: 9, absence: null }, "parked items not handled"],
    [{ pid: null, cursor_age_s: 9, absence: { error: "OSError: no" } }, "parked items not handled"],
  ]) {
    const n = await notices(false, undefined, { conductor: cond });
    assert.deepEqual([n.headline, n.header, n.level], [want, want, "red"]);
    const t = await homePage(hsnap({ health: { ...hsnap().health, conductor: cond } }));
    const page = t.text("h-strip") + t.text("h-alarm") + t.text("h-body");
    assert.ok(page.includes("\u25a0 " + want), page);
  }
  const fine = await notices(false, undefined, { conductor: { pid: 7, cursor_age_s: 9, absence: null } });
  assert.deepEqual([fine.headline, fine.level], ["all good", "green"]);
});

test("SPEC-0874: the steward is out of usage only when every down steward is covered", () => {
  const h = hsnap().health;
  const local = (d, hm) => new Date(`2026-12-${d}T${hm}:00`).toISOString();
  const say = (stewards) => HOME.troubleModel(hsnap({ generated_at: local(28, "12:00"),
    health: { ...h, stewards } }), "ok").stewardText;
  const down = (address, until) => ({ address, pid: null, ...(until ? { until } : {}) });
  assert.equal(say([down("steward:a", local(28, "16:05"))]), "steward out of usage until 16:05");
  assert.equal(say([down("steward:a", local(29, "09:00")), down("steward:b", local(28, "16:05")),
    { address: "steward:c", pid: 3 }]), "steward out of usage until 2026-12-29 09:00");
  assert.equal(say([down("steward:a", local(28, "16:05")), down("steward:b")]), "project helper stopped");
  assert.equal(say([{ address: "steward:c", pid: 3 }]), null);
});

test("SPEC-0861: a main list with no project renders", async () => {
  const t = await homePage(hsnap({ health: { ...hsnap().health, develops_nw: false },
    main: { red: [], projects: [] } }));
  assert.ok(t.text("h-strip").includes("main: no projects"), t.text("h-strip"));
  t.trigger("main:", "h-strip").click();
  assert.ok(t.text("h-pv").includes("No projects are registered."), t.text("h-pv"));
});

/* ---- SPEC-0869: not started yet, and a new user's next step ---- */

const fsRunner = (over = {}) => ({ lease: { held: false }, ran: false, command: "nw queue run --detach",
  last_heartbeat_at: null, ...over });
const fsSnap = (runner, over = {}) => hsnap({ health: { ...hsnap().health, runner }, ...over });
const fsQueued = { campaign: "Q1", position: 1, label: "SPEC-9", spec_id: "SPEC-9", spec_title: "Queued work",
  project: "P", blocked_by: [], ready: true };
const FS_STEP = { stage: "project", text: "Register a project",
  commands: ["nw projects add NAME --repo PATH --yes", "nw projects init NAME --yes"] };
const FS_PROMISE = /starts next|starts within|starts on the next|will start/i;

test("SPEC-0869 troubleModel: never ran, stopped, hung and a missing ran", () => {
  const t = (runner, over) => HOME.troubleModel(fsSnap(runner, over), "ok");
  const never = t(fsRunner(), { backlog: { count: 1, rows: [fsQueued] } });
  assert.deepEqual([never.dead, never.notStarted, never.dot, never.msg], [false, true, "g", "runner not started yet"]);
  const red = t(fsRunner(), { main: { red: [{ project: "P" }] } });
  assert.deepEqual([red.dot, red.msg], ["r", "runner not started yet, main red"]);
  const parked = t(fsRunner(), { conductor_handling: [item("K")] });
  assert.deepEqual([parked.dot, parked.msg], ["w", "runner not started yet, 1 parked"]);
  for (const [runner, msg] of [[fsRunner({ ran: true }), "runner down"], [fsRunner({ ran: undefined }), "runner down"],
    [{ lease: { held: true, stale: true }, ran: false }, "runner not responding"]]) {
    const stopped = t(runner);
    assert.deepEqual([stopped.dead, stopped.notStarted, stopped.dot, stopped.msg], [true, false, "r", msg]);
  }
  assert.equal(t({ error: "OSError: x", ran: false }).notStarted, false);
});

test("SPEC-0869 page: not started raises no alarm, names the command and promises no start", async () => {
  const t = await homePage(fsSnap(fsRunner(), { backlog: { count: 1, rows: [fsQueued] } }));
  assert.equal(t.text("h-alarm"), "");
  assert.ok(t.text("h-strip").includes("runner not started yet"), t.text("h-strip"));
  assert.ok(!t.text("h-strip").includes("runner stopped"));
  assert.ok(t.text("h-body").includes("The runner has not started yet."), t.text("h-body"));
  assert.ok(t.text("h-body").includes("nw queue run --detach"));
  assert.match(t.text("h-body"), /runner not started(?! yet)/);      // the queued row's own label
  assert.doesNotMatch(t.text("h-body"), FS_PROMISE);
  const copied = [];
  t.env.copy = (text) => { copied.push(text); return true; };
  t.trigger("runner:", "h-strip").click();
  for (const words of ["Not started yet", "The queue starts nothing until the runner runs.", "Start it", "nw queue run --detach"]) {
    assert.ok(t.text("h-pv").includes(words), words + " in " + t.text("h-pv"));
  }
  assert.ok(!t.text("h-pv").includes("stopped"));
  buttons(t, "Copy the command")[0].click();
  assert.deepEqual(copied, ["nw queue run --detach"]);
  t.trigger("q:Q1").click();
  assert.ok(t.text("h-pv").includes("The runner has not started yet."), t.text("h-pv"));
  assert.doesNotMatch(t.text("h-pv"), FS_PROMISE);
});

test("SPEC-0869 page: a stopped and a hung runner keep the alarm and show the server's command", async () => {
  for (const [runner, words] of [
    [fsRunner({ ran: true }), "The runner is stopped"],
    [{ lease: { held: true, stale: true }, ran: true, command: "nw queue restart --yes", last_heartbeat_at: at(600) }, "has not answered"]]) {
    const t = await homePage(fsSnap(runner));
    assert.ok(t.text("h-alarm").includes(words), t.text("h-alarm"));
    t.trigger("runner:", "h-alarm").click();
    assert.ok(t.text("h-pv").includes(runner.command) && t.text("h-pv").includes("Start it again"), t.text("h-pv"));
  }
  const older = await homePage(fsSnap({ lease: { held: false } }));     // no command: none is invented
  older.trigger("runner:", "h-alarm").click();
  assert.ok(!older.text("h-pv").includes("systemctl") && !older.text("h-pv").includes("Start it again"), older.text("h-pv"));
});

test("SPEC-0869 page: the empty queue shows the first step, and today's text without one", async () => {
  const t = await homePage(hsnap({ first_step: FS_STEP }));
  for (const words of ["Nothing is queued.", FS_STEP.text, ...FS_STEP.commands]) {
    assert.ok(t.text("h-body").includes(words), words + " in " + t.text("h-body"));
  }
  assert.equal(t.cls("h-body", "first-step")[0].find((e) => e.tag === "code").length, 2);
  assert.equal(t.cls("h-body", "first").length, 1, "the dock grows");
  for (const first_step of [null, undefined, { error: "OSError: x" }]) {
    const u = await homePage(hsnap({ first_step }));
    assert.ok(u.text("h-body").includes("Nothing is queued."));
    assert.equal(u.cls("h-body", "first-step").length + u.cls("h-body", "first").length, 0);
  }
  const busy = await homePage(hsnap({ first_step: FS_STEP, backlog: { count: 1, rows: [fsQueued] } }));
  assert.equal(busy.cls("h-body", "first-step").length, 0, "only where the queue is empty");
});

test("SPEC-0869 shared header: not started is grey and says so, other problems keep their level", async () => {
  const header = async (body) => {
    const t = setup({ hash: "#/flow" });
    for (let i = 0; i < 6; i += 1) t.script.push(ok(body, GEN + 5000));
    t.app.start();
    await settled(t);
    return [t.text("reason"), ["grey", "green", "amber", "red"].filter((c) => inId(t, "dot").classList.contains(c))];
  };
  assert.deepEqual(await header(fsSnap(fsRunner())), ["runner not started yet", ["grey"]]);
  assert.deepEqual(await header(fsSnap(fsRunner(), { conductor_handling: [item("K")] })),
    ["runner not started yet, 1 parked", ["amber"]]);
  assert.deepEqual(await header(fsSnap(fsRunner({ ran: true }))), ["runner down", ["red"]]);
});

test("SPEC-0869 roadmap: the first step under the empty line, and today's text without one", ROAD_SKIP, async () => {
  const empty = (t) => ({ ...t.docs.doc, sections: [], projects: [{ name: "Meta-Tools", slot: 0 }], ideas: [], map: { items: [], epics: [] } });
  for (const hash of ["#/roadmap", "#/roadmap/Meta-Tools"]) {
    const t = await openRoad(hash);
    t.over = { first_step: FS_STEP };                      // the snapshot changes after the road was painted
    await redraw(t, empty(t));
    const line = hash === "#/roadmap" ? "No unfinished work." : "Nothing running or queued.";
    assert.ok(roadList(t).textContent.includes(line + FS_STEP.text + FS_STEP.commands.join("")), roadList(t).textContent);
    assert.equal(byClass(roadList(t), "first-step").length, 1);
    t.over = { first_step: null };
    await t.bump("gone");
    assert.ok(roadList(t).textContent.includes(line));
    assert.equal(byClass(roadList(t), "first-step").length, 0);
  }
});

test("SPEC-0869 roadmap: the box of projects with nothing running has the step under its heading", ROAD_SKIP, async () => {
  const doc = ideasDoc();
  const t = await openIdeas("#/roadmap", { ...doc, sections: [], map: { items: [], epics: [] },
    ideas: doc.ideas.filter((i) => i.project === "quill") });
  t.over = { first_step: FS_STEP };
  await t.bump("step");
  const bare = one(roadList(t), "road-bare");
  assert.equal(bare.children[0].textContent, "Nothing running or queued");
  assert.ok(bare.children[1].classList.contains("first-step"));
  assert.equal(byClass(roadList(t), "first-step").length, 1, "said once");
});

test("SPEC-0869 ideas page: the app hands it the snapshot's first step, also when it arrives later", async () => {
  const listDoc = { built_at: "2026-11-04T09:00:00", error: "none", restored: false, saved_at: "none", ideas: [],
    specs: {}, project_slots: {}, projects: [{ key: "all", label: "All", new_recent: 0, built_recent: 0 }], activity: [] };
  const t = setup({ hash: "#/ideas" });
  let body = snap({ first_step: null });
  const reply = () => (t.calls[t.calls.length - 1].url.startsWith("/api/ideas")
    ? resp(200, listDoc, { etag: '"i"' }) : resp(200, body, { etag: `"${body.rev}"`, date: httpDate(GEN) }));
  for (let i = 0; i < 40; i += 1) t.script.push(reply);
  t.app.start();
  await settled(t);
  assert.ok(inId(t, "ideas").textContent.includes("No ideas here."), inId(t, "ideas").textContent);
  assert.equal(byClass(inId(t, "ideas"), "first-step").length, 0);
  body = snap({ rev: "r2", first_step: FS_STEP });
  await t.app.poll();
  await settled(t);
  assert.ok(inId(t, "ideas").textContent.includes("No ideas here." + FS_STEP.text + FS_STEP.commands.join("")),
    inId(t, "ideas").textContent);
});


// ---- SPEC-0870: suggested work on the home page -----------------------------------------

const WORK = (key, over = {}) => ({ key, project: "P", title: `Title ${key}`, action: "work", kind: "idea", idea_id: key, spec_id: null,
  verdict: "still_wanted", reasons: ["bug", "size s"], size: "s", size_source: "spec", created: "2026-10-01", built_by: [],
  evidence: `evidence ${key}`, command: null, note: null, ...over });
const WSPEC = WORK("ACME-0001", { kind: "spec", idea_id: "IDEA-7", spec_id: "ACME-0001", verdict: "partly_built", reasons: ["unblocks 2", "size m"], size: "m", size_source: "estimate" });
const WCLOSE = WORK("IDEA-2", { action: "close", verdict: "already_built", built_by: ["abc123", "SPEC-9"], reasons: [], size_source: null });
const WBUILT = WORK("SPEC-0005", { action: "close", kind: "spec", idea_id: null, spec_id: "SPEC-0005", verdict: "already_built", built_by: ["abc123"], note: "set the status by hand", size_source: null });
const WCLEAN = WORK("cleanup-ab", { action: "cleanup", kind: "cleanup", idea_id: null, reasons: [], size_source: null, evidence: "2 still_wanted, 1 already_built",
  members: [{ id: "IDEA-31", verdict: "still_wanted", evidence: "member says", built_by: [] }] });
const WQUIET = WORK("IDEA-9", { reasons: [], size_source: null });
const QROW = { pos: 1, campaign: "C-q", spec_id: "SPEC-0001", project: "P", title: "Queued one" };
const workSnap = (suggestions, over = {}) => hsnap({ work: { suggestions }, ...over });
const workPage = async (suggestions, over, width) => {
  const t = await homePage(workSnap(suggestions, over), width);
  const rows = (id = "h-body") => t.cls(id, "wrow");
  const button = (row, label) => row.find((e) => e.tag === "button" && e.textContent === label)[0];
  const labels = (row) => byClass(row, "wdo")[0].children.map((b) => b.textContent);
  const say = (status, body) => t.script.push(() => resp(status, body));
  const posted = () => posts(t).map((p) => [p.url, JSON.parse(p.opts.body)]);
  const head = () => t.find("h-body", (e) => e.attrs && e.attrs["aria-label"] === "Queued")[0].children[0];
  const body = () => t.find("h-body", (e) => e.attrs && e.attrs["aria-label"] === "Queued")[0].textContent;
  return { ...t, rows, button, labels, say, posted, head, body, pv: () => t.text("h-pv") };
};

test("SPEC-0870 empty queue: Suggested next, at most five rows with ids, why now, size and buttons", async () => {
  const t = await workPage([WSPEC, WCLOSE, WBUILT, WCLEAN, WQUIET, WORK("IDEA-99")]);
  assert.match(t.body(), /^Queued0.*Suggested next/);
  const rows = t.rows();
  assert.equal(rows.length, 5);
  assert.match(rows[0].textContent, /^1.*IDEA-7 \/ ACME-0001Title ACME-0001partly built · unblocks 2 · size m \(estimate\)/);
  assert.match(rows[1].textContent, /Already built by SPEC-9Close idea/);
  assert.match(rows[2].textContent, /Already built by abc123.*set the status by hand/);
  assert.match(rows[3].textContent, /Title cleanup-ab2 still_wanted, 1 already_built/);
  assert.match(rows[4].textContent, /still wanted, filed 2026-10-01/);
  assert.deepEqual(rows.map(t.labels), [["Add to queue", "Not now", "Never"], ["Close idea", "Not now", "Never"], ["Not now", "Never"],
    ["File clean-up", "Not now", "Never"], ["Add to queue", "Not now", "Never"]]);
  assert.ok(byClass(rows[0], "whead")[0].children.length === 3, "marker, ids, title");
  const bare = await workPage([WORK("IDEA-9", { reasons: [], size_source: null, created: null })]);
  assert.match(bare.rows()[0].textContent, /still wanted(?!,)/);
});

test("SPEC-0870 no entry says Nothing is queued, and says when the section failed", async () => {
  const none = await workPage([]);
  assert.match(none.body(), /^Queued0Nothing is queued\.$/);
  const bad = await workPage([], { work: { error: "ValueError: no" } });
  assert.match(bad.body(), /Nothing is queued\.work suggestions unavailable/);
});

test("SPEC-0870 queued work: no suggested row, a link that opens them, the order trigger's words", async () => {
  const over = { backlog: { count: 1, rows: [QROW] }, ordering: { suggestions: [SUG("a")] } };
  const t = await workPage([WSPEC, WQUIET], over);
  assert.equal(t.rows().length, 0);
  assert.match(t.head().textContent, /1 order suggestion2 work suggestions/);
  t.trigger("list:work").click();
  assert.match(t.pv(), /^Work suggestions/);
  assert.equal(t.rows("h-pv").length, 2);
  assert.deepEqual(t.labels(t.rows("h-pv")[0]), ["Add to queue", "Not now", "Never"]);
  const one = await workPage([WQUIET], over);
  assert.match(one.head().textContent, /1 work suggestion$/);
  assert.ok(!(await workPage([], over)).head().textContent.includes("work suggestion"));
});

test("SPEC-0870 a tap on a row shows the check's evidence", async () => {
  const t = await workPage([WCLEAN, WCLOSE]);
  t.trigger("work:cleanup-ab").click();
  assert.match(t.pv(), /Title cleanup-ab.*2 still_wanted.*IDEA-31 still wanted: member says/);
  t.trigger("work:IDEA-2").click();
  assert.match(t.pv(), /already built.*evidence IDEA-2.*Built by abc123, SPEC-9/);
});

test("SPEC-0870 Not now and Never post plan and apply in one click; Undo restores; errors stay on the row", async () => {
  for (const [label, form] of [["Not now", "not_now"], ["Never", "never"]]) {
    const t = await workPage([WQUIET, WSPEC]);
    let release;
    t.say(200, { plan_token: "tok" });
    t.script.push(() => new Promise((r) => { release = r; }));
    t.button(t.rows()[0], label).click();
    await settled(t);
    assert.ok(t.button(t.rows()[0], "Never").attrs.disabled !== undefined, "disabled while running");
    t.script.push(ok({ ...workSnap([WSPEC]), rev: "r2" }, GEN + 6000));
    release(resp(200, { summary: "Hidden" }));
    await settled(t);
    assert.deepEqual(t.posted(), [["/api/suggest/IDEA-9/plan", { form }], ["/api/suggest/IDEA-9/apply", { form, plan_token: "tok" }]]);
    assert.equal(t.rows().length, 1);
    assert.match(t.body(), /Hidden: Title IDEA-9 · Undo/);
    t.say(200, { plan_token: "u" });
    t.say(200, { summary: "Shown again" });
    t.script.push(ok({ ...workSnap([WQUIET, WSPEC]), rev: "r3" }, GEN + 7000));
    t.button(t.find("h-body", (e) => e.classList.contains("wnote"))[0], "Undo").click();
    await settled(t);
    assert.equal(t.posted()[2][1].form, "unhide");
    assert.equal(t.rows().length, 2);
    assert.ok(!t.body().includes("Hidden:"));
  }
  const bad = await workPage([WQUIET]);
  bad.say(409, { error: "IDEA-9 is not a candidate" });
  bad.button(bad.rows()[0], "Not now").click();
  await settled(bad);
  assert.match(bad.rows()[0].textContent, /IDEA-9 is not a candidate/);
});

test("SPEC-0870 Close idea writes only after Confirm", async () => {
  const t = await workPage([WCLOSE]);
  t.say(200, { plan_token: "tok", summary: "Close IDEA-2", effects: ["It is dropped."] });
  t.button(t.rows()[0], "Close idea").click();
  await settled(t);
  assert.match(t.pv(), /Close IDEA-2It is dropped\.ConfirmCancel/);
  assert.equal(t.posted().length, 1, "only the plan so far");
  t.say(200, { summary: "Closed IDEA-2" });
  t.script.push(ok({ ...workSnap([]), rev: "r2" }, GEN + 6000));
  t.find("h-pv", (e) => e.tag === "button" && e.textContent === "Confirm")[0].click();
  await settled(t);
  assert.deepEqual(t.posted()[1], ["/api/suggest/IDEA-2/apply", { form: "close", plan_token: "tok" }]);
  assert.equal(t.rows().length, 0);
});

test("SPEC-0870 File clean-up: Filed IDEA-n and each member left open, or the failure's error", async () => {
  const t = await workPage([WCLEAN]);
  t.say(200, { plan_token: "tok", summary: "File a clean-up", effects: [] });
  t.button(t.rows()[0], "File clean-up").click();
  await settled(t);
  t.say(200, { idea_id: "IDEA-50", closed: [], left: [{ id: "IDEA-31", error: "locked", command: "nw idea close IDEA-31 --as drop" }] });
  t.script.push(ok({ ...workSnap([]), rev: "r2" }, GEN + 6000));
  t.find("h-pv", (e) => e.tag === "button" && e.textContent === "Confirm")[0].click();
  await settled(t);
  assert.match(t.body(), /Filed IDEA-50IDEA-31 was not closed: locked\. Finish with: nw idea close IDEA-31 --as drop/);
  const bad = await workPage([WCLEAN]);
  bad.say(200, { plan_token: "tok", summary: "s", effects: [] });
  bad.button(bad.rows()[0], "File clean-up").click();
  await settled(bad);
  bad.say(409, { error: "filed IDEA-51 but could not write its summary. Drop it with: nw idea close IDEA-51 --as drop" });
  bad.find("h-pv", (e) => e.tag === "button" && e.textContent === "Confirm")[0].click();
  await settled(bad);
  assert.match(bad.rows()[0].textContent, /filed IDEA-51 .*nw idea close IDEA-51 --as drop/);
});

test("SPEC-0870 Add to queue shows the existing preview and queues only on Confirm", async () => {
  for (const [entry, path, sent] of [[WQUIET, "/api/ideas/IDEA-9", {}], [WSPEC, "/api/suggest/ACME-0001", { form: "add" }]]) {
    const t = await workPage([entry]);
    t.say(200, { plan_token: "tok", summary: "Add it", effects: ["A campaign is created."] });
    t.button(t.rows()[0], "Add to queue").click();
    await settled(t);
    assert.deepEqual(t.posted(), [[`${path}/plan`, sent]]);
    assert.match(t.pv(), /A campaign is created\./);
    assert.ok(t.button(t.rows()[0], "Never").attrs.disabled === undefined, "enabled once the preview is there");
    t.say(200, { summary: "ok", campaign: "C-new" });
    t.script.push(ok({ ...workSnap([]), rev: "r2" }, GEN + 6000));
    t.find("h-pv", (e) => e.tag === "button" && /^(Confirm|Add)/.test(e.textContent))[0].click();
    await settled(t);
    assert.deepEqual(t.posted()[1], [`${path}/apply`, { plan_token: "tok", ...sent }]);
    assert.equal(t.rows().length, 0);
    assert.match(t.pv(), /Added to queue as C-new/);
  }
});

test("SPEC-0870 Cancel, a closed panel or a refused plan writes nothing and shows why", async () => {
  const t = await workPage([WCLOSE, WQUIET]);
  const plan = () => t.say(200, { plan_token: "tok", summary: "Close IDEA-2", effects: [] });
  plan();
  t.button(t.rows()[0], "Close idea").click();
  await settled(t);
  t.find("h-pv", (e) => e.tag === "button" && e.textContent === "Cancel")[0].click();
  assert.ok(!t.pv().includes("Confirm"), t.pv());
  assert.equal(t.posted().length, 1);
  t.say(409, { error: "IDEA-2 has no fresh check" });
  t.button(t.rows()[0], "Close idea").click();
  await settled(t);
  assert.match(t.rows()[0].textContent, /IDEA-2 has no fresh check/);
  let release;
  t.script.push(() => new Promise((r) => { release = r; }));
  t.button(t.rows()[1], "Add to queue").click();
  await settled(t);
  assert.ok(t.button(t.rows()[1], "Never").attrs.disabled !== undefined, "disabled while the preview runs");
  release(resp(409, { error: "IDEA-9 is already queued" }));
  await settled(t);
  assert.match(t.pv(), /IDEA-9 is already queued/);
  assert.ok(t.posted().every((p) => p[0].endsWith("/plan")));
});

test("SPEC-0870 the first step stands only where no work is suggested", async () => {
  const step = { stage: "queue", text: "Queue it", commands: ["nw queue add IDEA-1"] };
  const some = await workPage([WQUIET], { first_step: step });
  assert.equal(some.rows().length, 1);
  assert.ok(!some.body().includes(step.text));
  const failed = await workPage([], { first_step: step, work: { error: "ValueError: no" } });
  assert.match(failed.body(), /Nothing is queued\.Queue itnw queue add IDEA-1work suggestions unavailable/);
});

/* ---- SPEC-0875: plain words for what stopped ---- */

const PW_PHONE = "Phone access needs Tailscale. The dashboard has no password: away from where it runs, it answers only " +
  "devices on your Tailscale network, and Tailscale says who each one is. Install Tailscale where nw runs and on the " +
  "phone, then restart the dashboard.";
const PW_OLD = /conductor down|steward down|stale lease|draining/i;
const PW_CONDUCTOR = "The conductor, the agent session that handles parked items, stopped. Start it in a terminal: " +
  "nw queue conductor-launch";
const pwHelper = (p) => "The helper for " + p + " (its steward) stopped. Start it: nw queue steward-launch " + p;
const PW_RESTARTING = "The runner is restarting on new nw code and takes no new work until then. Nothing to do.";
const PW_STOPPING = "It finishes the running work and stops. Start it again after that.";
const pwDead = { conductor: { pid: null, cursor_age_s: 9 } };

test("SPEC-0875 strip and headers: each stopped or slowing part in plain words", async () => {
  const cases = [
    /* runner, more health, strip words, home header, other header, home color */
    [undefined, pwDead, ["\u25a0 parked items not handled"], "parked items not handled", "parked items not handled", "red"],
    [undefined, { stewards: [{ address: "steward:Demo", pid: null }] }, ["! project helper stopped"],
      "all good", "all good", "green"],
    [{ lease: { held: true, pid: 1, stale: true } }, {}, ["\u25a0 runner not responding"],
      "runner not responding", "runner not responding", "red"],
    [{ lease: { held: false } }, {}, ["\u25a0 runner stopped"], "runner down", "runner down", "red"],
    [{ draining: { reason: "code_changed" } }, {}, [],
      "update pending", "update pending", "grey"],
    [{ draining: { reason: "stop" } }, {}, [], "runner stopping, no new work", "runner stopping, no new work", "amber"],
  ];
  for (const [runner, more, strip, headline, header, homeColor] of cases) {
    const n = await notices(true, runner, more);
    const at_ = JSON.stringify([runner, more]);
    assert.deepEqual([n.headline, n.header, n.homeColor], [headline, header, homeColor], at_);
    for (const words of strip) assert.ok(n.strip.includes(words), words + " in " + n.strip);
    assert.doesNotMatch([n.strip, n.headline, n.header].join(" | "), PW_OLD, at_);
    assert.equal(n.two, /parked items|not responding|no new work/.test(headline), "the longer words take two lines: " + at_);
    assert.equal(n.wraps, false, at_);
    if (!strip.length) assert.doesNotMatch(n.strip, /restarting|stopping/, "the strip has no draining fact");
  }
  const stale = await notices(true, { lease: { held: true, pid: 1, stale: true } });
  assert.ok(!stale.strip.includes("runner stopped"), stale.strip);
  assert.deepEqual([stale.headerColor, stale.level], ["amber", "amber"]);
});

test("SPEC-0875 runner card: what stopped and what to do, per part", async () => {
  const stewards = [{ address: "steward:Demo", pid: null }, { address: "steward:Other Thing", pid: null },
    { address: "steward:Live", pid: 7 }, { address: "human", pid: null }];
  const all = await notices(true, { draining: { reason: "stop" } }, { ...pwDead, stewards });
  for (const words of [PW_CONDUCTOR, pwHelper("Demo"), pwHelper("Other Thing"), PW_STOPPING]) {
    assert.ok(all.details.includes(words), words + " in " + all.details);
  }
  assert.ok(!all.details.includes("steward-launch Live") && !all.details.includes("helper for human"), all.details);
  assert.ok(!all.details.includes(PW_RESTARTING), all.details);
  /* SPEC-0971: the server's line stands for the sentence; a server without it keeps the sentence */
  const line = "Update pending: waits for the close of IDEA-12 / SPEC-34; expected 14:05.";
  const restart = await notices(true, { draining: { reason: "code_changed" }, update: { late: false, line } });
  assert.ok(restart.details.includes(line), restart.details);
  assert.ok(!restart.details.includes(PW_RESTARTING) && !restart.details.includes(PW_STOPPING), restart.details);
  const older = await notices(true, { draining: { reason: "code_changed" } });
  assert.ok(older.details.includes(PW_RESTARTING), older.details);
  const update = await notices(false, { draining: { reason: "code_changed" } });
  assert.ok(update.details.includes(UPDATE) && !update.details.includes(PW_RESTARTING), update.details);
  const calm = await notices(true, undefined, { stewards: [{ address: "steward:Live", pid: 7 }] });
  assert.doesNotMatch(calm.details, /conductor-launch|steward-launch|stops\.|restarting/);
});

test("SPEC-0875 runner card: stopped and never started keep the lines and end with the Tailscale text", async () => {
  const h = hsnap().health;
  const more = { ...pwDead, stewards: [{ address: "steward:Demo", pid: null }] };
  const forms = [
    ["alive", h.runner, "Runner is alive"],
    ["unavailable", { error: "OSError: x" }, "Runner: unavailable"],
    ["stopped", fsRunner({ ran: true }), "The runner is stopped"],
    ["hung", { lease: { held: true, stale: true }, draining: { reason: "stop" }, last_heartbeat_at: at(600) }, "has not answered"],
    ["not started", fsRunner(), "Not started yet"],
  ];
  for (const [form, runner, head] of forms) {
    const t = await homePage(hsnap({ health: { ...h, ...more, runner } }));
    t.trigger("runner:", "h-strip").click();
    const card = t.text("h-pv");
    for (const words of [head, PW_CONDUCTOR, pwHelper("Demo")]) assert.ok(card.includes(words), form + ": " + words + " in " + card);
    assert.ok(card.endsWith(PW_PHONE), form + ": " + card);
    assert.equal(card.includes(PW_STOPPING), form === "hung", form + ": " + card);
  }
});

test("SPEC-0875 runner card: a part that a usage limit covers says until when, not to start it", async () => {
  const h = hsnap().health;
  const until = new Date(2026, 11, 28, 16, 5).toISOString();
  const absence = { state: "out_of_usage", since: null, until, waiting: { parks: [], mail: 0, answers: [] },
    text: "conductor out of usage until 16:05" };
  const t = await homePage(hsnap({ health: { ...h, conductor: { pid: null, cursor_age_s: 9, absence },
    stewards: [{ address: "steward:Demo", pid: null, until }] } }));
  t.trigger("runner:", "h-strip").click();
  const card = t.text("h-pv");
  assert.match(card, /handles parked items, is out of usage until [^.]*16:05\./);
  assert.match(card, /The helper for Demo \(its steward\) is out of usage until [^.]*16:05\./);
  assert.doesNotMatch(card, /conductor-launch|steward-launch/);
});

test("SPEC-0875 a draining worker reads as finishing", async () => {
  const worker = (name, over) => ({ name, slots: 2, held: 0, enabled: true, ...over });
  const pools = { local: { name: "studio", slots: 2, held: 0 }, gate_jobs: [],
    workers: [worker("w1", { draining: true }), worker("w2")] };
  const t = await homePage(hsnap({ gate_pools: pools }));
  t.trigger("gates:", "h-strip").click();
  assert.ok(t.text("h-pv").includes("w1 (finishing, takes no new work)"), t.text("h-pv"));
  assert.ok(!t.text("h-pv").includes("w2 (") && !/draining/.test(t.text("h-pv")), t.text("h-pv"));
});

test("SPEC-0893 the status strip shows the usage level, its panel the lines, and nothing without a level", async () => {
  const usage = [
    { backend: "claude", window: "five_hour", short: "35% of 5-hour, resets 2:20 am", as_of: "as of 1:05 am",
      text: "Claude 35 percent of the 5-hour limit, resets 2:20 am", pace: "At this pace reached at 1:10 am",
      advice: "More slots would not get more done" },
    { backend: "claude", window: "seven_day", short: "week 40%", as_of: "as of 1:05 am",
      text: "Claude 40 percent of the weekly limit, resets Jan 3, 9:00 pm", pace: null, advice: null }];
  const t = await homePage(home({ usage }));
  assert.ok(t.text("h-strip").includes("Claude 35% of 5-hour, resets 2:20 am \u00b7 week 40%, as of 1:05 am"),
    t.text("h-strip"));
  t.trigger("usage:", "h-strip").click();
  for (const words of ["Claude 35 percent of the 5-hour limit", "At this pace reached at 1:10 am",
    "More slots would not get more done", "Claude 40 percent of the weekly limit"]) {
    assert.ok(t.text("h-pv").includes(words), words + " in " + t.text("h-pv"));
  }
  for (const none of [[], undefined]) {
    const n = await homePage(home({ usage: none }));
    assert.ok(!/5-hour|week \d|usage/.test(n.text("h-strip")), n.text("h-strip"));
  }
});

// ---- SPEC-0899: the status strip's usage fact with several backends ----------------------------

test("home usage fact: `as of` follows the backend whose report is old; Claude alone is as before", async () => {
  const claude = [
    { backend: "claude", label: "Claude", window: "five_hour", short: "40% of 5-hour, resets 2:20 am", as_of: null, text: "t1" },
    { backend: "claude", label: "Claude", window: "seven_day", short: "week 12%", as_of: null, text: "t2" },
  ];
  const words = async (usage) => (await homePage(home({ usage }))).doc.getElementById("h-strip").textContent;
  const mixed = await words([...claude,
    { backend: "cursor", label: "Cursor", window: "rate_limit", short: "rate limit resets Dec 29, 2:20 am", as_of: "as of 1:05 am", text: "t3" },
    { backend: "pi/chatgpt", label: "Pi (ChatGPT)", window: "five_hour", short: "3% of 5-hour", as_of: null, text: "t4" },
  ]);
  assert.ok(mixed.includes("Claude 40% of 5-hour, resets 2:20 am \u00b7 week 12% \u00b7 "
    + "Cursor rate limit resets Dec 29, 2:20 am, as of 1:05 am \u00b7 Pi (ChatGPT) 3% of 5-hour"), mixed);
  const alone = await words(claude.map((e) => ({ ...e, as_of: "as of 1:05 am" })));
  assert.ok(alone.includes("Claude 40% of 5-hour, resets 2:20 am \u00b7 week 12%, as of 1:05 am"), alone);
  assert.equal(alone.split("as of 1:05 am").length, 2);
});

// ---- SPEC-0994: stored pictures, metadata and decisions in the findings list ----------------------

const PIC = "c".repeat(64), PIC2 = "e".repeat(64), PIC3 = "f".repeat(64), HTML = "<img src=x onerror=alert(1)>";
const keptDoc = () => {
  const d = paneDoc();
  d.attachments = {
    findings: [
      { key: "k1", title: "open one", severity: "major", metadata: { net: ["VBUS"] },
        files: [{ sha256: PIC, caption: "Before", role: "before" }] },
      { key: "gone", title: HTML, severity: "nit", metadata: { part: ["U3", "U4"] },
        files: [{ sha256: PIC2, caption: "", role: "evidence" }] }],
    decisions: [{ title: HTML, reason: "<b>why</b>", metadata: { k: [HTML] },
      files: [{ sha256: PIC3, caption: "Plan", role: "proposed" }] }] };
  return d;
};
const listOf = (t) => byClass(paneOf(t), "pane-scroll")[0];
const headings = (t) => byClass(listOf(t), "pane-group").map((h) => h.textContent);
const imagesIn = (node) => node.find((e) => e.tag === "img");

test("SPEC-0994: the strip stands under its row, the other pictures and decisions after the findings", DRILL_SKIP, async () => {
  const t = await openDrill(keptDoc());
  const row = byKey(t, "drill-pane", "f:k1"), kids = listOf(t).children;
  const strip = kids[kids.indexOf(row) + 1];
  assert.ok(strip.classList.contains("pane-strip"), strip.dump());
  assert.equal(imagesIn(strip)[0].src, "/api/attachments/" + PIC);
  assert.ok(strip.textContent.includes("net: VBUS"));
  assert.equal(imagesIn(row).length, 0);                 // the link is beside the button
  assert.equal(byClass(listOf(t), "pane-strip").length, 3);
  assert.deepEqual(headings(t).slice(-2), ["Other pictures, 1", "Decisions, 1"]);
  assert.equal(headings(t).length, 5);
  assert.equal(byClass(paneOf(t), "pane-total")[0].textContent, "3");
  const entries = byClass(listOf(t), "pane-entry");
  assert.equal(entries.length, 2);
  for (const e of entries) assert.equal(e.find((n) => n.tag === "button" || n.tag === "b").length, 0);
  // each entry's one image is its thumbnail: none is made from the HTML in its text
  assert.deepEqual(entries.map((e) => imagesIn(e).map((i) => i.src)),
    [["/api/attachments/" + PIC2], ["/api/attachments/" + PIC3]]);
  assert.ok(entries[0].textContent.includes(HTML) && entries[0].textContent.includes("nit"));
  assert.ok(entries[0].textContent.includes("part: U3, U4"));
  assert.ok(entries[1].textContent.includes(HTML) && entries[1].textContent.includes("<b>why</b>"));
  assert.ok(entries[1].textContent.includes("k: " + HTML));
});

test("SPEC-0994: the groups are drawn without any finding", DRILL_SKIP, async () => {
  const d = keptDoc();
  d.flow.findings = [];
  const t = await openDrill(d);
  assert.deepEqual(headings(t), ["Other pictures, 2", "Decisions, 1"]);
  assert.ok(listOf(t).textContent.includes("No findings recorded."));
});

test("SPEC-0994: a document without attachments draws the list as before", DRILL_SKIP, async () => {
  const t = await openDrill(paneDoc());
  assert.equal(byClass(paneOf(t), "pane-strip").length, 0);
  assert.equal(byClass(paneOf(t), "pane-entry").length, 0);
  assert.equal(headings(t).length, 3);
  assert.deepEqual(listOf(t).children.map((c) => c.tag), ["h3", "button", "h3", "button", "h3", "button"]);
});

test("SPEC-0994: the opened finding shows its pictures with caption and role, and its metadata", DRILL_SKIP, async () => {
  const t = await openDrill(keptDoc());
  byKey(t, "drill-pane", "f:k1").click();
  const strip = byClass(paneOf(t), "pane-strip")[0];
  assert.ok(strip.classList.contains("is-large"), paneOf(t).textContent);
  assert.equal(imagesIn(strip)[0].src, "/api/attachments/" + PIC);
  assert.equal(strip.find((e) => e.tag === "figcaption")[0].textContent, "Before · before");
  assert.ok(strip.textContent.includes("net: VBUS"));
  byKey(t, "drill-pane", "back").click();
  byKey(t, "drill-pane", "f:k2").click();
  assert.equal(byClass(paneOf(t), "pane-strip").length, 0);
});

test("SPEC-1002: a question draws its pictures under its facts, inside its own box", async () => {
  const sha = "d".repeat(64);
  const esc = { ...E1("a"), facts: ["gate green"], pictures: [{ sha256: sha, role: "evidence", caption: "shot.png" },
                                                              { sha256: "../x", role: "evidence", caption: "no" }] };
  const t = await homePage(hsnap({ inbox: { escalations: [esc, E1("b")], parks: [] } }));
  const open = async (i) => {
    t.find("h-body", (e) => e.tag === "button" && e.textContent === "Answer")[i].click();
    await settle();
    const [box] = t.find("h-pv", (e) => !!e.attrs["data-esc"]);
    assert.ok(box, "the question is shown");
    return box;
  };
  const box = await open(0);
  assert.equal(box.attrs["data-esc"], "a");
  const kids = box.children, strip = kids.findIndex((e) => e.classList.contains("pane-strip"));
  assert.ok(strip > 0 && kids[strip - 1].classList.contains("fact"), box.dump());
  assert.deepEqual(box.find((e) => e.tag === "img").map((i) => i.src), ["/api/attachments/" + sha]);
  const other = await open(1);
  assert.equal(other.attrs["data-esc"], "b");
  assert.equal(other.find((e) => e.classList.contains("pane-strip")).length, 0);
});

test("SPEC-1002: a campaign question's pictures stand under Other pictures", DRILL_SKIP, async () => {
  const d = paneDoc();
  d.attachments = { findings: [], decisions: [], attached: [
    { source: "ESC-0001", title: "which one?", metadata: {}, files: [{ sha256: PIC, caption: "shot.png", role: "evidence" }] }] };
  const t = await openDrill(d);
  assert.deepEqual(headings(t).slice(-1), ["Other pictures, 1"]);
  const [entry] = byClass(listOf(t), "pane-entry");
  assert.ok(entry.textContent.includes("which one?"));
  assert.deepEqual(imagesIn(entry).map((i) => i.src), ["/api/attachments/" + PIC]);
});
