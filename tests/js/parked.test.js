"use strict";
// SPEC-0629: a parked campaign's card, its actions and the folded history, on the fake DOM. Run by
// `node --test` from tests/test_dashboard_parked.py.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const APP = require(path.join(STATIC, "app.js"));
const IDS = [...fs.readFileSync(path.join(STATIC, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
const GEN = Date.parse("2026-11-04T10:00:00+00:00");
const settle = async () => { for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r)); };

function resp(status, body) {
  return { status, headers: { get: () => null }, json: async () => body };
}

function snap(inbox, rev = "r1") {
  return {
    schema: "nw.dashboard.v1", generated_at: "2026-11-04T10:00:00+00:00", rev,
    health: { runner: { lease: { held: true, pid: 1 } }, conductor: { pid: 2 }, stewards: [], herdr_watch: null },
    totals: {}, active: [{ campaign: "C1", label: "SPEC-1", state: "PARKED", cost_usd: 1, cap_usd: 5 }],
    needs_you: [], recent_events: [], inbox: { escalations: [], parks: [], auto_applied: [], ...inbox },
  };
}

function setup(hash = "") {
  const doc = new Document(IDS);
  const clock = new Clock(GEN + 5000);
  const calls = [];
  const routes = [];          // [predicate, handler] checked in order; default 304
  const env = {
    document: doc, now: () => clock.now(),
    setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id),
    visibility: () => doc.visibilityState,
    storage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { hash, pathname: "/", search: "" },
    history: { replaceState() {} },
    csrf: () => "nonce.mac",
    fetch: async (url, opts) => {
      calls.push({ url, opts: opts || {} });
      for (const [p, h] of routes) if (p(url, opts || {})) return h(url, opts || {});
      return resp(304, null);
    },
  };
  const app = APP.createApp(env);
  return { app, doc, clock, calls, routes, env };
}

const byClass = (t, id, cls) => t.doc.getElementById(id).find((e) => e.classList.contains(cls));
const text = (t, id) => t.doc.getElementById(id).textContent;
const posts = (t) => t.calls.filter((c) => c.opts.method === "POST");
const sent = (c) => JSON.parse(c.opts.body);
const hiddenCard = (t, id) => t.doc.getElementById(id).classList.contains("hidden");
const click = async (t, cls) => { byClass(t, "drill-state", cls)[0].click(); await settle(); };

const round = (score, major, must_fix = 0) => ({ loop: 0, score, pass_score: 80, major, must_fix });
const HAND = { parked_at: "2026-09-23T10:00:00+00:00", owner: "conductor", waits_on: "you",
  decision: { kind: "wait", text: "leave it" }, word: { from: "steward:X", text: "the human decides" },
  rounds: [round(0, 20, 5), round(74, 0), round(16, 3)], loops: 3, loop_max: 3, estimated_usd: 109,
  resume_to: "IMPLEMENTING", modes: ["continue", "review", "fresh"] };
const find = (key, severity, loops) => ({ key, title: "T" + key, severity, loops, personas: ["test_reviewer"], detail: "d", files: [] });
const FLOW = { findings: [find("a", "must_fix", [1]), find("b", "minor", [3]), find("c", "major", [3]), find("d", "nit", [2])] };
const failed = (id) => ({ id, kind: "review_round", seqs: [], text: "Review round — 2 reviewers (8s, $0.00): ✗ conformance error ✗ tests error · 2 findings (2 info)",
  children: [{ text: "Test reviewer (m, 8s, $0.00~): error — Weekly usage limit reached. It resets." }] });
const okRound = { id: "ok", kind: "review_round", seqs: [], text: "Review round — 2 reviewers (4m, $1.00): ✓ conformance 91 ✗ tests 70 → fix 16/80", children: [] };

async function parked(over = {}) {
  const t = setup("#/c/C1");
  t.body = { campaign: "C1", state: { state: "PARKED", label: "SPEC-1", title: "Title", loop: 3, cost_usd: 2, cap_usd: 15,
    park: { reason: "loop_exhausted", detail: "3/3 loops" } }, handover: HAND, flow: FLOW, timeline: [], runs: [],
    current_run: null, running: false, ...over };
  t.routes.push([(u) => u === "/api/snapshot", () => resp(200, snap({}))]);
  t.routes.push([(u) => u === "/api/campaigns/C1", () => resp(200, t.body)]);
  t.app.start();
  await settle();
  return t;
}

test("the card gives the cause, whose move it is, the last word and every score", async () => {
  const t = await parked();
  const s = text(t, "drill-state");
  assert.ok(s.includes("Stopped because all 3 fix loops are used and the last review scored 16, below the 80 it needs."), s);
  assert.ok(s.includes("Waiting on you for 42 days"), s);
  assert.ok(s.includes("the human decides"));
  assert.ok(s.includes("Blocking findings went from 25 to 3 over 3 reviews, shown under each score."));
  assert.deepEqual(byClass(t, "drill-state", "scores-score").map((e) => e.textContent), ["0", "74", "16"]);
  assert.ok(hiddenCard(t, "drill-run-card") && !hiddenCard(t, "drill-findings-card"));
});

test("a campaign that is not parked keeps the plain block", async () => {
  const t = await parked({ handover: null, state: { state: "GATING", label: "SPEC-1", loop: 1, cost_usd: 1, cap_usd: 5, park: null } });
  assert.equal(byClass(t, "drill-state", "handover").length, 0);
  assert.ok(text(t, "drill-state").includes("GATING"));
  assert.ok(!hiddenCard(t, "drill-run-card") && hiddenCard(t, "drill-findings-card"));
});

test("the last review's findings come first, blocking on top; the others sit under Earlier", () => {
  const parts = APP.splitFindings(FLOW.findings);
  assert.deepEqual(parts.last.map((f) => f.key), ["c", "b"]);
  assert.deepEqual(parts.earlier.map((f) => f.key), ["d", "a"]);
  assert.deepEqual(APP.splitFindings([]), { last: [], earlier: [] });
});

test("only consecutive all-error review rounds fold", () => {
  const out = APP.foldFailed([failed("1"), failed("2"), okRound, failed("3")]);
  assert.deepEqual(out.map((l) => l.id), ["f1", "ok", "3"]);
  assert.equal(out[0].text, "2 review rounds in a row failed: Weekly usage limit reached");
  assert.equal(out[0].folded.length, 2);
});

test("resume is previewed, confirmed with the token, and then reported", async () => {
  const t = await parked();
  t.routes.push([(u) => u.endsWith("/plan"), () => resp(200, { summary: "Resume this campaign", effects: ["Starts again at implementing."], plan_token: "1.t" })]);
  t.routes.push([(u) => u.endsWith("/apply"), () => { t.body = { ...t.body, handover: null, state: { ...t.body.state, state: "IMPLEMENTING", park: null } }; return resp(200, { summary: "Resumed", state: "IMPLEMENTING" }); }]);
  await click(t, "act-resume");
  assert.ok(text(t, "drill-state").includes("One more try"));
  await click(t, "act-go");
  assert.deepEqual(sent(posts(t)[0]), { form: "resume", mode: "continue" });
  assert.equal(posts(t).length, 1, "nothing is applied before the confirm");
  assert.ok(text(t, "drill-state").includes("Starts again at implementing."));
  await click(t, "act-go");
  assert.deepEqual(sent(posts(t)[1]), { form: "resume", mode: "continue", plan_token: "1.t" });
  assert.ok(text(t, "drill-state").includes("Resumed."));
  assert.equal(byClass(t, "drill-state", "handover").length, 0);
});

test("a refusal is shown and the preview is dropped", async () => {
  const t = await parked();
  t.routes.push([(u) => u.endsWith("/plan"), () => resp(200, { summary: "Abandon this campaign", effects: [], plan_token: "1.t" })]);
  t.routes.push([(u) => u.endsWith("/apply"), () => resp(409, { status: "not_parked", error: "C1 is GATING now, not parked" })]);
  await click(t, "act-abandon");
  await click(t, "act-go");
  await click(t, "act-go");
  assert.ok(byClass(t, "drill-state", "msg")[0].textContent.includes("not parked"));
  assert.equal(byClass(t, "drill-state", "confirm").length, 0);
});

test("a reload leaves an open form alone, and an empty question is not sent", async () => {
  const t = await parked();
  await click(t, "act-ask");
  const form = byClass(t, "drill-state", "act-form")[0];
  await t.clock.advance(61000, settle);
  assert.ok(t.calls.filter((c) => c.url === "/api/campaigns/C1").length > 1, "it did reload");
  assert.equal(byClass(t, "drill-state", "act-form")[0], form);
  await click(t, "act-go");
  assert.equal(posts(t).length, 0);
  assert.ok(text(t, "drill-state").includes("Write a message first."));
});
