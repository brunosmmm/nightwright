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
const IDS = [...fs.readFileSync(path.join(STATIC, "index.html"), "utf8").matchAll(/\bid="([^"]+)"/g)].map((m) => m[1])
  .filter((id) => id !== "h-away"); /* SPEC-0975: without it the load reads no story data */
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
const HAND = { parked_at: "2026-09-23T10:00:00+00:00", owner: "human", waits_on: "you",
  decision: { kind: "wait", text: "leave it" }, word: { from: "steward:X", text: "the human decides" },
  rounds: [round(0, 20, 5), round(74, 0), round(16, 3)], loops: 3, loop_max: 3, estimated_usd: 109,
  resume_to: "IMPLEMENTING", modes: ["continue", "review", "fresh"], last_review: ["b", "c"], question: null, resume_at: null };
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
  assert.ok(hiddenCard(t, "drill-chart") && !hiddenCard(t, "drill-state"));
});

test("SPEC-0704: a wait for the steward or the conductor never says it waits on you", async () => {
  for (const who of ["steward", "conductor"]) {
    const words = who + " (nobody following)";               // SPEC-0718: the queue's words
    const t = await parked({ handover: { ...HAND, owner: "conductor", waits_on: who, waits_for_text: words } });
    const s = text(t, "drill-state"), whose = who === "steward" ? "project's steward" : "conductor";
    assert.ok(s.includes("Waits for " + words), s);
    assert.ok(s.includes("Parked for 42 days. It is with the " + whose + ", and you can still act here."), s);
    assert.ok(!s.includes("Waiting on you") && !s.includes("until you act"), s);
    assert.ok(!byClass(t, "drill-state", "park-move")[0].classList.contains("is-you"));
  }
});

test("a held park says who asked and why; an unheld one has no such line", async () => {
  const line = "held by steward:X (2026-11-04T09:00:00+00:00): wait for the demo";
  const held = await parked({ handover: { ...HAND, hold: line } });
  assert.deepEqual(byClass(held, "drill-state", "park-hold").map((e) => e.textContent), [line]);
  const free = await parked();
  assert.equal(byClass(free, "drill-state", "park-hold").length, 0);
});

test("a campaign that is not parked keeps the plain block", async () => {
  const t = await parked({ handover: null, state: { state: "GATING", label: "SPEC-1", loop: 1, cost_usd: 1, cap_usd: 5, park: null } });
  assert.equal(byClass(t, "drill-state", "handover").length, 0);
  assert.ok(text(t, "drill-ident").includes("Gating"));
  assert.ok(!hiddenCard(t, "drill-chart") && !hiddenCard(t, "drill-state"));
});

// SPEC-0650: the pane takes the findings card's place; the last review's rows are tagged
test("parked: the pane groups the findings and tags the last review's", async () => {
  const t = await parked();
  const rows = byClass(t, "drill-pane", "pane-row");
  assert.deepEqual(rows.map((r) => r.textContent.replace("last review", "").trim().slice(0, 2)), ["Ta", "Tc", "Tb", "Td"]);
  assert.deepEqual(rows.filter((r) => r.textContent.includes("last review")).map((r) => r.attrs["data-k"]), ["f:c", "f:b"]);
});

test("the chart is one click away, typed text survives the swap and a reload, a new park shows the card", async () => {
  const t = await parked();
  await click(t, "act-ask");
  const area = () => t.doc.getElementById("drill-state").find((e) => e.tag === "textarea")[0];
  area().value = "half a sentence";
  area().fire("input");
  const old = area(), swap = t.doc.getElementById("drill-swap");
  assert.equal(swap.textContent, "Time chart");
  swap.click();
  assert.ok(!hiddenCard(t, "drill-chart") && hiddenCard(t, "drill-state"));
  assert.equal(swap.textContent, "Decision");
  await t.clock.advance(61000, settle);
  assert.ok(!hiddenCard(t, "drill-chart"), "the choice survives a reload");
  swap.click();
  assert.equal(area(), old, "not rebuilt");
  assert.equal(area().value, "half a sentence");
  swap.click();
  t.body = { ...t.body, handover: { ...HAND, parked_at: "2026-11-04T10:00:30+00:00" } };
  await t.clock.advance(61000, settle);
  assert.ok(hiddenCard(t, "drill-chart") && !hiddenCard(t, "drill-state"));
});

test("a parked campaign with an errored handover keeps the park block in the chart's place", async () => {
  const t = await parked({ handover: { error: "boom" } });
  assert.equal(byClass(t, "drill-state", "park").length, 1);
  assert.ok(hiddenCard(t, "drill-chart") && !hiddenCard(t, "drill-state"));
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

const story = (loops) => ({ loops, lines: 9, events: 9 });
const group = (id, lines) => ({ id, header: id, seqs: [], lines });

test("in the timeline failed rounds are one line and older loops are closed", async () => {
  const t = await parked({ raw: {}, story: story([
    { id: "l0", header: "Loop 1", groups: [group("g0", [okRound])] },
    { id: "l1", header: "Loop 2", groups: [group("g1", [failed("1"), failed("2"), okRound])] }]) });
  byClass(t, "drill-pane", "pane-all")[0].click();          // SPEC-0658: the story is a pane item
  const lines = () => byClass(t, "drill-pane", "tl-line").map((e) => e.textContent);
  assert.equal(lines().length, 2);
  assert.ok(lines()[0].includes("2 review rounds in a row failed"));
  assert.deepEqual(byClass(t, "drill-pane", "tl-group").map((e) => e.textContent), ["▾ g1"]);
  byClass(t, "drill-pane", "tl-loop-toggle")[0].click();
  assert.equal(byClass(t, "drill-pane", "tl-group").length, 2);
});

test("new data rebuilds the card but keeps the typed text and the focus", async () => {
  const t = await parked();
  await click(t, "act-ask");
  const area = () => t.doc.getElementById("drill-state").find((e) => e.tag === "textarea")[0];
  const old = area();
  old.value = "half a sentence";
  old.dispatch ? old.dispatch("input") : old.listeners.input.forEach((f) => f({}));
  old.focus();
  t.body = { ...t.body, handover: { ...HAND, estimated_usd: 200 } };
  await t.clock.advance(61000, settle);
  assert.notEqual(area(), old, "it was rebuilt");
  assert.equal(area().value, "half a sentence");
  assert.equal(t.doc.activeElement, area());
});

test("after a preview the focus is on it, and no action button is ever disabled", async () => {
  const t = await parked();
  let answer;
  t.routes.push([(u) => u.endsWith("/plan"), () => new Promise((r) => { answer = r; })]);
  await click(t, "act-resume");
  byClass(t, "drill-state", "act-go")[0].focus();
  await click(t, "act-go");
  assert.equal(byClass(t, "drill-state", "act-go")[0].textContent, "Working…");
  assert.ok(byClass(t, "drill-state", "act-go").every((b) => !b.disabled));
  answer(resp(200, { summary: "Resume this campaign", effects: [], plan_token: "1.t" }));
  await settle();
  assert.equal(t.doc.activeElement, byClass(t, "drill-state", "confirm")[0]);
});

test("whose move: the queue's own resume, an open question, and a second park drops the old message", async () => {
  let t = await parked({ handover: { ...HAND, waits_on: "queue" } });
  assert.ok(text(t, "drill-state").includes("The queue resumes it by itself"));
  t = await parked({ handover: { ...HAND, question: { id: "ESC-0001", text: "Ship it?" } } });
  assert.ok(text(t, "drill-state").includes("Ship it? Answer ESC-0001"));
  t.routes.unshift([(u) => u.endsWith("/apply"), () => resp(200, { summary: "Sent to the conductor" })]);
  await click(t, "act-ask");
  const area = t.doc.getElementById("drill-state").find((e) => e.tag === "textarea")[0];
  area.value = "x";
  area.dispatch ? area.dispatch("input") : area.listeners.input.forEach((f) => f({}));
  await click(t, "act-go");
  assert.ok(text(t, "drill-state").includes("Sent to the conductor."));
  t.body = { ...t.body, handover: { ...HAND, parked_at: "2026-11-04T10:00:30+00:00" } };
  await t.clock.advance(61000, settle);
  assert.ok(!text(t, "drill-state").includes("Sent to the conductor."));
});

test("SPEC-0692: the resume and abandon forms say which item, above the submit button", async () => {
  const t = await parked();
  t.body = { ...t.body, project_slots: { "Meta-Tools": 1 }, state: { ...t.body.state,
    identity: { project: "Meta-Tools", kind: "work", idea_id: "IDEA-1630", spec_id: "SPEC-0655" } } };
  await t.clock.advance(61000, settle);
  for (const name of ["act-resume", "act-abandon"]) {
    await click(t, name);
    const form = byClass(t, "drill-state", "act-form")[0];
    const at = form.children.findIndex((c) => c.classList && c.classList.contains("ident-line"));
    assert.ok(at >= 0 && at < form.children.length - 1, name);
    assert.equal(form.children[at].textContent, "Meta-ToolsIDEA-1630 / SPEC-0655");
    const link = form.children[at].find((e) => e.tag === "a");   // SPEC-0789
    assert.deepEqual(link.map((a) => [a.textContent, a.href]), [["IDEA-1630", "#/ideas/IDEA-1630"]]);
  }
});

const JUDGED = { status: "suggested", choice: "defer", note: "judge's assertion: not observable before merge",
  reason: "only later", problems: [], acs: [{ ac: "AC2", how_to_check: "watch a merge", why_not_before_merge: "not merged" }],
  escalation_id: "ESC-0007" };

test("SPEC-0710: the card and the plain block both show the latest judgement", async () => {
  for (const over of [{}, { handover: { error: "x" } }]) {
    const t = await parked({ judgement: JUDGED, ...over });
    const s = text(t, "drill-state");
    for (const want of ["Park judge (suggested): suggests defer", "judge's assertion: not observable before merge",
      "only later", "AC2: watch a merge; not merged", "Escalation ESC-0007"]) assert.ok(s.includes(want), want + " in " + s);
  }
});

test("SPEC-0710: a refused judgement is not shown as a suggestion", async () => {
  const t = await parked({ judgement: { ...JUDGED, status: "refused", problems: ["defer_incomplete"],
    escalation_id: null, escalation_error: "disk" } });
  const s = text(t, "drill-state");
  assert.ok(s.includes("Park judge (refused): answered defer") && !s.includes("suggests"), s);
  assert.ok(s.includes("Problems: defer_incomplete") && s.includes("Escalation not filed: disk"), s);
});
