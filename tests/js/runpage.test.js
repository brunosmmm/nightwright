"use strict";
// SPEC-0648: the campaign page's model and drawing (static/runpage.js) on hand-made campaign
// documents. Run by `node --test` from tests/test_dashboard_page_logic.py.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { Document } = require("./fakedom.js");

const RUN = require(path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static", "runpage.js"));

const ts = (min) => new Date(Date.parse("2026-12-25T10:00:00Z") + min * 60000).toISOString();
const PEOPLE = ["correctness", "tests", "spec_fit"];

// `rounds`: one entry per round, {review: "pass"|"fail"|null, close, gateOk, extra: [[persona, node]]}
function document_(rounds, over = {}) {
  const facts = { rounds: [], gates: [], visits: [{ phase: "spec", round: 1, start: ts(0), end: ts(5), runs: ["w", "sr"] }] };
  const nodes = { w: "spec_write", sr: "spec_review" };
  const runs = [{ run: "w", persona: "spec_writer" }, { run: "sr", persona: "spec_reviewer" }];
  const loops = [];
  let t = 5;
  const visit = (phase, n, ids) => {
    facts.visits.push({ phase, round: n, start: ts(t), end: ts(t + 4), runs: ids });
    t += 5;
    return t - 3;
  };
  const run = (id, persona, node, status = "done") => { nodes[id] = node; runs.push({ run: id, persona, status, verdict_status: "done" }); return id; };
  rounds.forEach((r, i) => {
    const n = i + 1;
    visit("implement", n, [run("i" + n, "implementer", "implement")]);
    const at = visit("gate", n, (r.extra || []).filter((e) => e[1] === "gate_triage").map((e) => run(e[0] + n, e[0], e[1])));
    const ok = r.gateOk !== false;
    facts.gates.push({ ts: ts(at), ok, checks: [{ name: "tests", result: ok ? "pass" : "fail" }] });
    if (r.review !== null) {
      const ids = PEOPLE.map((p) => run(p + n, p, "reviewers"));
      const more = (r.extra || []).filter((e) => e[1] !== "gate_triage").map((e) => run(e[0] + n, e[0], e[1]));
      visit("review", n, ids.concat(more));
      facts.rounds.push({ loop: n, passed: r.review === "pass", score: 72, pass_score: 80, failed_on_score: !!r.onScore,
        reviewers: PEOPLE.map((p, k) => ({ persona: p, run_id: p + n, verdict: r.review === "pass" ? "pass" : "fail", score: 70 + k, findings: r.found ? r.found[k] : k })) });
      loops.push({ loop: n + 10, reviewers: PEOPLE.map((p, k) => ({ persona: p, run_id: p + n, findings: r.found ? r.found[k] : k })),
        packet: { acs: [{ id: "AC1" }, { id: "AC2" }], covered: 1 },
        collation: { raised: 3, merged: 1, in_scope: 2, out_of_scope: 0 } });
    }
    if (r.close) {
      const at2 = visit("close", n, []);
      facts.gates.push({ ts: ts(at2), ok: r.close !== "failed", checks: [] });
    }
  });
  return {
    campaign: "C1",
    state: { state: "IMPLEMENTING", label: "SPEC-1", title: "A title", loop: rounds.length - 1, cost_usd: 8, cap_usd: 10 },
    facts, flow: { run_nodes: nodes, findings: [], time: { wall_s: 3600 }, gaps: [], current_leaf: null, finished: false },
    artifacts: { loops, gaps: [] }, runs: runs.slice(0, 20), older_runs: runs.slice(20),
    flow_medians: { cost: { median_usd: 5 } }, ...over,
  };
}

const finding = (key, severity, loops, personas = ["tests"], node = "reviewers", status = null) =>
  ({ key, title: "finding " + key, severity, loops, personas, node, status });
const STEPS = ["spec_review", "gate_triage", "review_triage", "divergence"];
const get = (m, id) => m.boxes.find((b) => b.id === id);
const sent = (rounds, findings = []) => {
  const d = document_(rounds);
  d.flow.findings = findings;
  return RUN.runModel(d, 1);
};

test("one round: the boxes, their texts and the identity line", () => {
  const m = RUN.runModel(document_([{ review: "pass", close: true }]), null);
  assert.equal(m.ok, true);
  assert.deepEqual(m.rounds, [{ n: 1, mark: "✓" }]);
  assert.deepEqual(m.boxes.map((b) => b.id), ["spec", "implement", "gates", "packet", "rev:correctness",
    "rev:tests", "rev:spec_fit", "collator", "close", ...STEPS]);
  assert.deepEqual(get(m, "spec").lines, ["1 draft", "2 criteria"]);
  assert.deepEqual(get(m, "gates").lines, ["✓ passed", "4m"]);
  assert.deepEqual(get(m, "packet").lines, ["1 of 2", "criteria met"]);
  assert.deepEqual(get(m, "collator").lines, ["3 in, 2 kept", "1 merged"]);
  assert.deepEqual(get(m, "rev:tests").lines, ["✓ 71"]);
  assert.equal(get(m, "close").title, "Closing");
  assert.equal(m.back, null);
  const i = m.identity;
  assert.deepEqual([i.label, i.title, i.wall, i.cost, i.fill, i.tick], ["SPEC-1", "A title", "1h 0m", "$8.00 of $10.00", 0.8, 0.5]);
  assert.equal(i.costDetail, "$8.00 of $10.00 · typical campaign $5.00");
  assert.deepEqual(i.time.map((r) => r.name), ["Spec", "Implement", "Gates", "Review", "Closing"]);
});

test("time per stage adds waiting, queued and parked rows only when there is any; gaps are stated", () => {
  const d = document_([{ review: null }]);
  d.facts.visits.push({ phase: "parked", round: 1, start: ts(20), end: ts(30), runs: [] });
  d.flow.gaps = ["a line is unreadable"];
  const i = RUN.runModel(d, null).identity;
  assert.deepEqual(i.time.map((r) => r.name).slice(5), ["Parked"]);
  assert.equal(i.time[5].seconds, 600);
  assert.deepEqual(i.gaps, ["a line is unreadable"]);
});

test("four rounds: the newest by default, a picked older one kept, an unknown one dropped", () => {
  const four = [{ review: "fail" }, { review: "fail" }, { review: null, gateOk: false }, { review: "pass" }];
  const d = document_(four);
  const m = RUN.runModel(d, null);
  assert.deepEqual(m.rounds.map((r) => r.mark), ["↩", "↩", "↩", "✓"]);
  assert.equal(m.round, 4);
  assert.equal(RUN.runModel(d, 2).round, 2);
  assert.equal(RUN.runModel(d, 9).round, 4);
  assert.equal(RUN.runModel(document_(four.concat({ review: null })), null).round, 5);
});

test("spec only: no buttons, the Spec box is current and the rest is not yet", () => {
  const d = document_([]);
  d.facts.visits.push({ phase: "queue", round: 1, start: ts(5), end: ts(6), runs: [] });
  const m = RUN.runModel(d, null);
  assert.deepEqual(m.rounds, []);
  assert.equal(get(m, "spec").now, true);
  assert.equal(get(m, "spec").off, false);
  for (const id of ["implement", "gates", "packet", "collator", "close"]) {
    assert.deepEqual([get(m, id).off, get(m, id).lines], [true, ["not yet"]], id);
  }
});

test("running: the current box is marked; during a review, each running reviewer", () => {
  const d = document_([{ review: "fail" }]);
  d.flow.current_leaf = "implement";
  assert.deepEqual(RUN.runModel(d, null).boxes.filter((b) => b.now).map((b) => b.id), ["implement"]);
  d.flow.current_leaf = "reviewers";
  d.runs.find((r) => r.run === "tests1").status = "running";
  const m = RUN.runModel(d, null);
  assert.deepEqual(m.boxes.filter((b) => b.now).map((b) => b.id), ["rev:tests"]);
  assert.deepEqual(get(m, "rev:tests").lines, ["running"]);
  d.state.state = "PARKED";
  assert.equal(RUN.runModel(d, null).boxes.filter((b) => b.now).length, 0);
});

test("a run past the newest 20 is still found", () => {
  const d = document_([{ review: "fail" }]);
  const run = d.runs.find((r) => r.run === "i1");
  Object.assign(run, { timed_out: true, verdict_status: "—" });   // status stays "done"
  d.runs = d.runs.filter((r) => r !== run);
  d.older_runs = [run];
  const box = get(RUN.runModel(d, null), "implement");
  assert.deepEqual([box.lines, box.bad], [["4m", "timed out"], true]);
});

test("merged: the last box is titled Merged", () => {
  const d = document_([{ review: "pass", close: true }]);
  d.state.state = "MERGED";
  d.flow.finished = true;
  assert.equal(get(RUN.runModel(d, null), "close").title, "Merged");
});

const found = (m) => PEOPLE.map((p) => get(m, "rev:" + p).found);

test("line widths follow the artifacts findings count, repeats included", () => {
  assert.deepEqual([0, 1, 3, 30].map((n) => Math.round(RUN.lineWidth(n) * 10) / 10), [1.5, 3.2, 9.6, 26]);
  const d = document_([{ review: "fail", found: [1, 4, 1] }]);
  d.facts.rounds[0].reviewers.forEach((r) => { r.findings = 0; });      // nothing new: all repeats
  d.flow.findings = ["a", "b", "c", "d"].map((k) => finding(k, "minor", [1]));
  d.flow.findings.push(finding("e", "nit", [1], ["correctness", "spec_fit"]));
  const m = RUN.runModel(d, null);
  assert.deepEqual(found(m), [1, 4, 1]);
  assert.ok(found(m).every((n) => RUN.lineWidth(n) > 1.5));
});

test("line widths without an artifacts count follow the marks, hidden ones included", () => {
  const marks = [];
  for (let k = 0; k < 20; k += 1) marks.push(finding("x" + k, "minor", [1]));
  const nulled = document_([{ review: "fail" }]).artifacts;
  nulled.loops[0].reviewers.forEach((r) => { r.findings = null; });
  for (const artifacts of [undefined, { error: "boom" }, { loops: [] }, nulled]) {
    const d = document_([{ review: "fail" }], { artifacts });
    d.flow.findings = marks;
    assert.deepEqual(found(RUN.runModel(d, null)), [0, 20, 0], JSON.stringify(artifacts));
  }
});

test("an artifacts count of 0 wins over the marks", () => {
  const d = document_([{ review: "fail", found: [0, 0, 0] }]);
  d.flow.findings = [finding("a", "minor", [1])];
  const m = RUN.runModel(d, null);
  assert.equal(get(m, "rev:tests").marks.length, 1);
  assert.deepEqual(found(m), [0, 0, 0]);
});

test("marks: kind by severity, review findings only; more than fit read +N", () => {
  const many = [finding("a", "must_fix", [1]), finding("b", "nit", [1]), finding("c", "minor", [1], ["tests"], "collator"),
    finding("d", "major", [2]), finding("e", "major", [1], ["tests"], "close")];
  for (let k = 0; k < 20; k += 1) many.push(finding("x" + k, "minor", [1]));
  const d = document_([{ review: "fail" }]);
  d.flow.findings = many;
  const m = RUN.runModel(d, null);
  const marks = get(m, "rev:tests").marks;
  assert.equal(marks.length, 23);
  assert.deepEqual(marks.slice(0, 3).map((x) => x.kind), ["hi", "nit", "minor"]);
  const doc = new Document([]);
  const svg = RUN.drawFlow(doc, m, { width: 1200, height: 360, selected: null, onBox() {}, onMore() {}, onMark() {} });
  const drawn = svg.find((e) => e.classList.contains("run-mark"));
  const more = svg.find((e) => e.classList.contains("run-more"))[0];
  assert.equal(drawn.length + Number(more.textContent.split("+")[1]), 23);
});

test("sent back: after a review that did not pass", () => {
  const found = [finding("a", "major", [1]), finding("b", "nit", [1], ["tests"], "review_triage", "waived"),
    finding("c", "nit", [1], ["tests"], "collator")];
  assert.deepEqual(sent([{ review: "fail" }, { review: null }], found).back,
    { from: "review", open: 2, text: "sent back with 2 open findings, scored 72, needs 80" });
  assert.match(sent([{ review: "fail", onScore: true }, { review: null }]).back.text, /· all reviewers passed$/);
});

test("sent back: from closing, by gates, without a failed check; let through", () => {
  const next = { review: null };
  assert.deepEqual(sent([{ review: "pass", close: "failed" }, next]).back, { from: "close", text: "final checks failed" });
  const through = sent([{ review: "fail", close: "failed" }, next]);
  assert.deepEqual(through.back, { from: "close", text: "final checks failed" });
  assert.equal(through.letThrough, "scored 72, needs 80 · let through");
  assert.equal(sent([{ review: "fail", close: true }]).letThrough, "scored 72, needs 80 · let through");
  assert.deepEqual(sent([{ review: null, gateOk: false }, next]).back, { from: "gates", text: "gates failed" });
  assert.deepEqual(sent([{ review: null }, next]).back, { from: "gates", text: "sent back" });
  assert.deepEqual(get(sent([{ review: null }, next]), "rev:none").lines, ["not reached"]);
});

const stepLines = (m) => STEPS.map((id) => get(m, id).lines[0]);
const ran = [["gate_triager", "gate_triage"], ["review_triager", "review_triage"], ["divergence_triager", "divergence"]];

test("every step is a box in every round, and in a spec-only campaign", () => {
  const d = document_([{ review: "fail", extra: ran }, { review: null }]);
  d.flow.findings = [finding("a", "nit", [1], ["tests"], "review_triage", "waived"),
    finding("s", "nit", [1], ["spec_reviewer"], "spec_review")];
  for (const doc of [d, document_([])]) {
    for (const n of [1, 2]) {
      assert.deepEqual(RUN.runModel(doc, n).boxes.map((b) => b.id).filter((id) => STEPS.includes(id)), STEPS);
    }
  }
  const one = RUN.runModel(d, 1);
  assert.deepEqual(stepLines(one), ["1 finding", "done", "1 waived", "done"]);
  assert.ok(STEPS.every((id) => !get(one, id).off && get(one, id).about === undefined));
  const two = RUN.runModel(d, 2);                      // Spec review is a campaign step
  assert.deepEqual(stepLines(two), ["1 finding", "not yet", "not yet", "not yet"]);
  assert.equal(get(two, "spec_review").off, false);
  assert.deepEqual(STEPS.slice(1).map((id) => [get(two, id).off, !!get(two, id).about]), Array(3).fill([true, true]));
  assert.deepEqual(stepLines(RUN.runModel(document_([{ review: "fail", extra: [ran[1]] }]), 1))[2], "no waivers");
});

test("the Collator puts the out-of-scope count on its own line", () => {
  const d = document_([{ review: "fail" }]);
  Object.assign(d.artifacts.loops[0].collation, { merged: 10, out_of_scope: 10 });
  assert.deepEqual(get(RUN.runModel(d, null), "collator").lines, ["3 in, 2 kept", "10 merged", "10 out"]);
  const texts = cls(boxIn(draw(d), "collator"), "run-muted").map((e) => e.textContent);
  assert.deepEqual(texts, ["10 merged", "10 out"]);
});

test("a step that did not run says why", () => {
  const unrun = (rounds, round, over = {}) => {
    const d = document_(rounds);
    d.runs = d.runs.filter((r) => r.run !== "sr");     // no spec review either
    delete d.flow.run_nodes.sr;
    Object.assign(d.state, over);
    d.flow.finished = over.state === "ABANDONED" || over.state === "MERGED";
    return stepLines(RUN.runModel(d, round));
  };
  const NN = "not needed", NH = "not run here", NY = "not yet", NW = "no waivers";   // SPEC-0672: idle
  const two = [{ review: null, gateOk: false }, { review: null }];
  assert.deepEqual(unrun(two, 1), [NH, NH, NH, NN]);                       // sent back by gates
  assert.deepEqual(unrun([{ review: "fail" }, { review: null }], 1), [NH, NN, NW, NN]);   // by review
  assert.deepEqual(unrun([{ review: "pass", close: true }], 1), [NH, NN, NW, NN]);        // reached closing
  assert.deepEqual(unrun(two, 2), [NH, NY, NY, NY]);                       // newest, running
  assert.deepEqual(unrun(two, 2, { state: "PARKED" }), [NH, NY, NY, NY]);
  for (const state of ["ABANDONED", "HANDED_OFF", "MERGED"]) {
    assert.deepEqual(unrun(two, 2, { state }), [NH, NH, NH, NH], state);
  }
  assert.deepEqual(unrun([], null), [NY, NY, NY, NY]);                     // before the first round
  assert.deepEqual(unrun([], null, { state: "ABANDONED" }), [NH, NH, NH, NH]);
  const done = document_(two);                       // finished, whatever the state says
  done.flow.finished = true;
  assert.deepEqual(stepLines(RUN.runModel(done, 2)).slice(1), [NH, NH, NH]);
});

test("the current step without a recorded run is marked, not faint, and reads not yet", () => {
  for (const leaf of STEPS) {
    const d = document_([{ review: null }]);
    delete d.flow.run_nodes.sr;
    d.flow.current_leaf = leaf;
    const box = get(RUN.runModel(d, null), leaf);
    assert.deepEqual([box.now, box.off], [true, false], leaf);
  }
  const d = document_([{ review: "pass", close: "failed" }]);    // triaging a failed final check
  assert.deepEqual(get(RUN.runModel(d, null), "gate_triage").lines, ["not needed"]);
  d.flow.current_leaf = "gate_triage";
  const box = get(RUN.runModel(d, null), "gate_triage");
  assert.deepEqual([box.lines, box.now, box.off], [["not yet"], true, false]);
});

test("SPEC-0672 closing work ends at a real run of the gates", () => {
  const visit = (phase, state) => ({ phase, state });
  const visits = [visit("close", "CLOSING"), visit("gate", "TRIAGING"), visit("parked", "PARKED"),
    visit("gate", "GATING"), visit("gate", "TRIAGING"), visit("close", "CLOSING"), visit("gate", "TRIAGING")];
  assert.deepEqual(RUN.closingGates(visits), [visits[1], visits[6]]);
});

test("closing then gate triage, by the order of visits", () => {
  const regate = (state = "IMPLEMENTING", round = 1, rounds = [{ review: "fail", close: true }]) => {
    const d = document_(rounds);
    d.state.state = state;
    d.facts.visits.splice(d.facts.visits.findIndex((v) => v.phase === "close") + 1, 0,
      { phase: "parked", round: 1, start: ts(500), end: ts(501), runs: [] },
      { phase: "gate", round: 1, start: ts(501), end: ts(502), runs: ["g"] });
    d.flow.run_nodes.g = "gate_triage";
    return RUN.runModel(d, round);
  };
  const m = regate("IMPLEMENTING", 1, [{ review: "fail", close: true }, { review: null }]);
  assert.deepEqual(m.regate, { text: "final checks failed once" });        // every gate event is ok
  assert.equal(m.letThrough, "scored 72, needs 80 · let through");
  assert.equal(m.back.from, "close");
  assert.equal(regate("MERGED").regate.text, "final checks failed once, then merged");
  assert.equal(regate("MERGED", 1, [{ review: "fail", close: true }, { review: null }]).regate.text, "final checks failed once");
  // sent back from closing: the next round's triage comes after its own implement
  const later = document_([{ review: "pass", close: "failed" },
    { review: null, gateOk: false, extra: [["gate_triager", "gate_triage"]] }]);
  assert.equal(RUN.runModel(later, 2).regate, null);
  // a triage split by a wait or a park, or a re-gate first, still counts from the closing
  const split = (first, between) => {
    const d = document_([{ review: "pass", close: true }]);
    if (first !== "close") d.facts.visits.pop();
    between.concat("gate").forEach((phase, k, all) => d.facts.visits.push(
      { phase, round: 1, start: ts(500 + k), end: ts(501 + k), runs: k === all.length - 1 ? ["g"] : [] }));
    d.flow.run_nodes.g = "gate_triage";
    return RUN.runModel(d, 1).regate;
  };
  for (const between of [["gate", "parked"], ["gate", "waiting"], ["gate"]]) {
    assert.ok(split("close", between), between.join());
    assert.equal(split("review", between), null, between.join());
  }
  const normal = [{ review: "pass", close: true, gateOk: false, extra: [["gate_triager", "gate_triage"]] }];
  assert.equal(RUN.runModel(document_(normal), 1).regate, null);
  assert.equal(RUN.runModel(document_([]), null).regate, null);
});

test("missing or errored sections say so and leave the rest", () => {
  for (const part of ["facts", "flow"]) {
    for (const value of [undefined, { error: "boom" }]) {
      const m = RUN.runModel(document_([{ review: "pass" }], { [part]: value }), null);
      assert.equal(m.ok, false, part);
      assert.equal(m.identity.label, "SPEC-1");
    }
  }
  for (const value of [undefined, { error: "boom" }]) {
    const m = RUN.runModel(document_([{ review: "pass" }], { artifacts: value }), null);
    assert.deepEqual([get(m, "packet").lines, get(m, "collator").lines, m.why], [["not available"], ["not available"], "not available"]);
  }
  const none = RUN.runModel(document_([{ review: "pass" }], { artifacts: { loops: [] } }), null);
  assert.deepEqual(get(none, "packet").lines, ["not recorded"]);
});

test("boxes and marks are buttons that open by click and Enter; no style attribute", () => {
  const d = document_([{ review: "fail" }]);
  d.flow.findings = [finding("a", "major", [1])];
  const doc = new Document([]);
  const got = [];
  const svg = RUN.drawFlow(doc, RUN.runModel(d, null), { width: 0, height: 292, selected: "packet",
    onBox: (b) => got.push(b.id), onMore() {}, onMark: (b, key) => got.push(b.id + "/" + key) });
  assert.equal(svg.getAttribute("width"), "1200");
  const buttons = svg.find((e) => e.getAttribute("role") === "button");
  for (const b of buttons) {
    assert.ok(b.getAttribute("aria-label") && b.getAttribute("data-k") && b.getAttribute("tabindex") === "0");
    // SPEC-0650: a mark has its own preview, so no native tooltip on top of it
    assert.equal(b.children[0].tag === "title", !b.getAttribute("data-mark"));
  }
  buttons.find((b) => b.getAttribute("data-k") === "box:packet").click();
  buttons.find((b) => b.getAttribute("data-k") === "mark:tests:a").key("Enter");
  assert.deepEqual(got, ["packet", "rev:tests/a"]);
  assert.equal(doc.attrWrites.filter((w) => w[1] === "style").length, 0);
});

/* ---- what drawFlow emits ---- */

const draw = (d, round = null, calls = []) => RUN.drawFlow(new Document([]), RUN.runModel(d, round), {
  width: 1200, height: 360, selected: null, onBox: (b) => calls.push("box " + b.id),
  onMore: (b) => calls.push("more " + b.id), onMark: (b, key) => calls.push("mark " + key) });
const cls = (svg, name) => svg.find((e) => e.classList.contains(name));
const boxIn = (svg, id) => svg.find((e) => e.getAttribute("data-box") === id)[0];

// AC5: the artifacts count (SPEC-0649), never the `facts` reviewer counts (all 0 here: all repeats)
test("drawn: each reviewer's line is as wide as its findings count, repeats and +N included", () => {
  const d = document_([{ review: "fail" }, { review: "fail", found: [0, 3, 30] }]);
  d.facts.rounds[1].reviewers.forEach((r) => { r.findings = 0; });
  for (let k = 0; k < 30; k += 1) d.flow.findings.push(finding("s" + k, "minor", [1, 2], ["spec_fit"]));
  for (let k = 0; k < 3; k += 1) d.flow.findings.push(finding("t" + k, "minor", [1, 2], ["tests"]));
  const svg = draw(d);
  assert.equal(get(RUN.runModel(d, null), "rev:spec_fit").marks.length, 30);
  const widths = svg.find((e) => e.tag === "path" && e.getAttribute("data-from"))
    .map((e) => [e.getAttribute("data-from"), Math.round(Number(e.getAttribute("stroke-width")) * 10) / 10]);
  assert.deepEqual(widths, [["rev:correctness", 1.5], ["rev:tests", 9.6], ["rev:spec_fit", 26]]);
});

test("drawn: the current box, the steps not reached and the three mark kinds", () => {
  const d = document_([{ review: "fail" }]);
  d.flow.current_leaf = "implement";
  d.flow.findings = ["must_fix", "major", "blocker", "critical", "minor", "nit"]
    .map((severity) => finding(severity, severity, [1]));
  const svg = draw(d);
  assert.ok(boxIn(svg, "implement").classList.contains("is-now"));
  assert.ok(!boxIn(svg, "gates").classList.contains("is-now"));
  assert.ok(boxIn(svg, "close").classList.contains("is-off"));
  assert.ok(!boxIn(svg, "implement").classList.contains("is-off"));
  const marks = cls(svg, "run-mark").map((g) => [["is-hi", "is-minor", "is-nit"].find((c) => g.classList.contains(c)),
    cls(g, "run-sev")[0].tag]);
  assert.deepEqual(marks, [["is-hi", "rect"], ["is-hi", "rect"], ["is-hi", "rect"], ["is-hi", "rect"],
    ["is-minor", "circle"], ["is-nit", "circle"]]);
});

test("drawn: the red line back, and the let-through label above Closing, clear of every box", () => {
  const d = document_([{ review: "fail", close: "failed" }, { review: null }]);
  const svg = draw(d, 1);
  assert.equal(cls(svg, "run-back").length, 1);
  assert.equal(cls(svg, "run-back-text")[0].textContent, "↩ final checks failed");
  const said = cls(svg, "run-through-text");
  assert.deepEqual(said.map((t) => t.textContent), ["scored 72, needs 80", "let through"]);
  const num = (e, k) => Number(e.getAttribute(k));
  const closing = cls(boxIn(svg, "close"), "run-box")[0], frame = cls(svg, "run-frame")[0];
  const chip = cls(svg, "run-chip").find((r) => num(r, "y") + num(r, "height") < num(closing, "y"));
  assert.ok(chip, "above Closing");
  assert.ok(num(chip, "x") > num(frame, "x") + num(frame, "width"), "right of the Review frame");
  assert.ok(num(chip, "x") + num(chip, "width") <= num(svg, "width"), "inside the drawing");
  assert.ok(said.every((t) => num(t, "y") > num(chip, "y") && num(t, "y") < num(chip, "y") + num(chip, "height")));
  const last = draw(d, 2);
  assert.equal(cls(last, "run-back").length + cls(last, "run-through-text").length, 0);
});

test("drawn: the tick of a passed gate is a part of its own, so it can be green", () => {
  const svg = draw(document_([{ review: "pass", close: true }]), 1);
  const ticks = cls(boxIn(svg, "gates"), "run-tick");
  assert.deepEqual(ticks.map((t) => t.textContent), ["✓"]);
  assert.ok(boxIn(svg, "gates").textContent.includes("✓ passed"));
});

test("sent back: a passed review without a closing visit; no score part without the scores", () => {
  assert.deepEqual(sent([{ review: "pass" }, { review: null }]).back, { from: "close", text: "final checks failed" });
  for (const key of ["score", "pass_score"]) {
    const d = document_([{ review: "fail" }, { review: null }]);
    d.facts.rounds[0][key] = null;
    assert.equal(RUN.runModel(d, 1).back.text, "sent back with 0 open findings, review asked for fixes");
  }
});

test("gate triage shows its own disposition; it asked for a fix only when it says fix", () => {
  const rounds = [{ review: "fail", extra: [["gate_triager", "gate_triage"]] }, { review: null }];
  for (const [said, shown] of [["retry_gate", "retry gate"], ["waive", "waive"], ["escalate", "escalate"],
    ["fix", "asked for a fix"]]) {
    const d = document_(rounds);
    d.runs.find((r) => r.run === "gate_triager1").verdict_status = said;
    const m = RUN.runModel(d, 1);
    assert.equal(m.back.from, "review", said);
    assert.deepEqual(get(m, "gate_triage").lines, [shown], said);
  }
});

test("+N opens its reviewer by click and Enter", () => {
  const d = document_([{ review: "fail" }]);
  for (let k = 0; k < 20; k += 1) d.flow.findings.push(finding("x" + k, "minor", [1]));
  const calls = [];
  const more = draw(d, null, calls).find((e) => e.getAttribute("data-k") === "more:tests")[0];
  more.click();
  more.key("Enter");
  assert.deepEqual(calls, ["more rev:tests", "more rev:tests"]);
});

const pathD = (svg, name) => cls(svg, name).map((e) => e.getAttribute("d"));
const rectOf = (svg, id) => {
  const r = cls(boxIn(svg, id), "run-box")[0];
  return Object.fromEntries(["x", "y", "width", "height"].map((k) => [k, Number(r.getAttribute(k))]));
};
const lines = (svg) => svg.find((e) => e.tag === "path" && e.classList.contains("run-line")).map((e) => e.getAttribute("d"));

test("drawn: the review's line back starts at Triage, whether or not it ran", () => {
  for (const extra of [[], [["review_triager", "review_triage"]]]) {
    const svg = draw(document_([{ review: "fail", extra }, { review: null }]), 1);
    const t = rectOf(svg, "review_triage");
    assert.ok(pathD(svg, "run-back")[0].startsWith("M" + (t.x + t.width / 2) + " " + (t.y + t.height) + "V"));
    const collator = rectOf(svg, "collator"), close = rectOf(svg, "close"), mid = t.y + t.height / 2;
    const straight = (d) => d.startsWith("M" + (collator.x + collator.width) + " " + mid + "C");
    assert.equal(lines(svg).filter(straight).length, 1);                  // one line out of the Collator
    assert.ok(lines(svg).find(straight).endsWith(" " + t.x + " " + mid));
    assert.ok(!lines(svg).some((d) => straight(d) && d.endsWith(" " + close.x + " " + mid)));
  }
});

test("drawn: the gates' line back leaves the right side of Gates and crosses no box", () => {
  const svg = draw(document_([{ review: null, gateOk: false }, { review: null }]), 1);
  const gates = rectOf(svg, "gates"), d = pathD(svg, "run-back")[0];
  const [, x, y, lane] = d.match(/^M([\d.]+) ([\d.]+)H[\d.]+Q([\d.]+) /).map(Number);
  assert.equal(x, gates.x + gates.width);
  assert.ok(y > gates.y && y < gates.y + gates.height);
  const frame = Number(cls(svg, "run-frame")[0].getAttribute("x"));
  assert.ok(lane > x && lane < frame, lane);
  assert.equal(rectOf(svg, "gate_triage").x + rectOf(svg, "gate_triage").width, x);
});

test("drawn: the thin red line from Closing to Gate triage", () => {
  const d = document_([{ review: "fail", close: true }, { review: null }]);
  assert.equal(cls(draw(d, 1), "run-regate").length, 0);
  d.facts.visits.splice(d.facts.visits.findIndex((v) => v.phase === "close") + 1, 0,
    { phase: "gate", round: 1, start: ts(500), end: ts(501), runs: ["g"] });
  d.flow.run_nodes.g = "gate_triage";
  const svg = draw(d, 1);
  const line = cls(svg, "run-regate")[0], close = rectOf(svg, "close"), gt = rectOf(svg, "gate_triage");
  assert.equal(line.getAttribute("stroke-width"), "3");
  assert.equal(cls(svg, "run-back")[0].getAttribute("stroke-width"), "3");
  assert.ok(line.getAttribute("d").startsWith("M" + (close.x + close.width / 2) + " " + (close.y + close.height) + "V"));
  assert.ok(line.getAttribute("d").endsWith("V" + (gt.y + gt.height + 8)));
  const label = cls(svg, "run-regate-text")[0];
  assert.equal(label.textContent, "↩ final checks failed once");
  // its lane is above the send-back line's, and below the lowest box
  assert.ok(Number(label.getAttribute("y")) < Number(cls(svg, "run-back-text")[0].getAttribute("y")) - 20);
  assert.ok(Number(label.getAttribute("y")) - 14 >= gt.y + gt.height);
  // and the send-back line from Closing starts beside it
  assert.ok(pathD(svg, "run-back")[0].startsWith("M" + (close.x + close.width / 2 + 24) + " "));
  d.state.state = "MERGED";
  d.facts.visits = d.facts.visits.filter((v) => v.round === 1);
  assert.equal(cls(draw(d, 1), "run-regate-text")[0].textContent, "↩ final checks failed once, then merged");
});

test("drawn: a step that did not run is faint, its line muted, and it opens by click and Enter", () => {
  const calls = [];
  const svg = draw(document_([{ review: "fail" }]), null, calls);
  const box = boxIn(svg, "review_triage");
  assert.ok(box.classList.contains("is-off"));
  box.click();
  box.key("Enter");
  assert.deepEqual(calls, ["box review_triage", "box review_triage"]);
  assert.equal(cls(boxIn(svg, "gate_triage"), "run-muted")[0].textContent, "not needed");
});

// AC4: waived by either field, in the sent-back count and in Triage "N waived"
test("waived by status or waived_by leaves the sent-back count and joins Triage", () => {
  const d = document_([{ review: "fail", extra: [["triager", "review_triage"]] }, { review: null }]);
  d.flow.findings = [finding("a", "major", [1], ["tests"], "reviewers", "waived"),
    { ...finding("b", "major", [1], ["tests"], "reviewers", "open"), waived_by: "human" },
    finding("c", "major", [1])];
  const m = RUN.runModel(d, 1);
  assert.equal(get(m, "review_triage").lines[0], "2 waived");
  assert.ok(m.back.text.startsWith("sent back with 1 open finding,"), m.back.text);
});

test("a duration carries its minutes into the hour", () => {
  assert.equal(require("../../src/nightwright/agentic/dashboard/static/runpage.js").dur(7190), "2h 0m");
});

test("the Collator's merged and out counts share a line when they fit", () => {
  const d = JSON.parse(JSON.stringify({ state: { state: "REVIEWING" }, runs: [], older_runs: [], flow: { run_nodes: {}, findings: [] },
    facts: { visits: [{ phase: "review", round: 1, start: "2026-12-25T10:00:00Z", end: "2026-12-25T10:01:00Z", runs: [] }],
             rounds: [{ n: 1, loop: 1, reviewers: [{ persona: "critic", run_id: "rv" }] }], gates: [], parks: [] },
    artifacts: { gaps: [], loops: [{ loop: 1, reviewers: [{ run_id: "rv" }], packet: null,
      collation: { status: "ok", raised: 8, in_scope: 5, merged: 2, out_of_scope: 1 } }] } }));
  const lines = require("../../src/nightwright/agentic/dashboard/static/runpage.js").runModel(d, null)
    .boxes.filter((b) => b.id === "collator")[0].lines;
  assert.deepEqual(lines, ["8 in, 5 kept", "2 merged, 1 out"]);
});

test("previews: a gate triage of the final checks is timed under Closing", () => {
  const d = document_([{ review: "pass", close: true }]), at = (m) => `2026-12-25T10:${String(m).padStart(2, "0")}:00Z`;
  d.facts.visits = [["gate", 0, 1], ["close", 1, 3], ["gate", 3, 7]].map(([phase, a, b]) =>
    ({ phase, round: 1, start: at(a), end: at(b), runs: [] }));
  const got = Object.fromEntries(RUN.runModel(d, null).identity.time.map((r) => [r.name, r.seconds]));
  assert.equal(got.Gates, 60);
  assert.equal(got.Closing, 360);
});

test("SPEC-0794 waiting time: without parked time, never above the total, nothing without the section", () => {
  const waiting = (waits, change = () => {}) => {
    const d = document_([{ review: "pass", close: true }]);          // the total is 1h
    if (waits) d.waits = waits;
    change(d);
    return RUN.runModel(d, null).identity.waiting;
  };
  const causes = { campaign_slot: 600, gate_slot: 400, parked: 400, other: 5 };
  assert.deepEqual(waiting({ work_s: 10, wait_s: 1405, parked_s: 400, causes }),
    { text: "17m", causes: [["For a free slot", "10m"], ["For a test slot", "7m"]] });
  assert.deepEqual(waiting({ wait_s: 9000, parked_s: 0, causes: { dependency: 9000 } }),
    { text: "1h 0m", causes: [["For other work", "1h 0m"]] });
  assert.deepEqual(waiting({ wait_s: 400, parked_s: 400, causes: { parked: 400 } }), { text: "under 1m", causes: [] });
  assert.equal(waiting(null), null);
  assert.equal(waiting({ error: "ValueError: x" }), null);
  assert.equal(waiting({ wait_s: 60, parked_s: 0, causes: {} }, (d) => { d.flow = { error: "x" }; }), null);
});
