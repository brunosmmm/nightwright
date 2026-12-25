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
      loops.push({ loop: n + 10, reviewers: PEOPLE.map((p) => ({ run_id: p + n })),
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
    "rev:tests", "rev:spec_fit", "collator", "close", "spec_review"]);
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

test("line widths follow the findings count", () => {
  assert.deepEqual([0, null, 1, 3, 30].map((n) => RUN.lineWidth(n || 0)).map((w) => Math.round(w * 10) / 10),
    [1.5, 1.5, 3.2, 9.6, 26]);
  const m = sent([{ review: "fail", found: [null, 2, 9] }]);
  assert.deepEqual(["correctness", "tests", "spec_fit"].map((p) => get(m, "rev:" + p).found), [0, 2, 9]);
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
    { from: "review", text: "2 findings back · scored 72, needs 80" });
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

test("the optional boxes are there only in the rounds where they ran", () => {
  const d = document_([{ review: "fail", extra: [["gate_triager", "gate_triage"], ["review_triager", "review_triage"],
    ["divergence_triager", "divergence"]] }, { review: null }]);
  d.flow.findings = [finding("a", "nit", [1], ["tests"], "review_triage", "waived")];
  const optional = ["spec_review", "gate_triage", "review_triage", "divergence"];
  const one = RUN.runModel(d, 1);
  assert.deepEqual(one.boxes.map((b) => b.id).filter((id) => optional.includes(id)), optional);
  assert.deepEqual(get(one, "review_triage").lines, ["1 waived"]);
  assert.deepEqual(RUN.runModel(d, 2).boxes.map((b) => b.id).filter((id) => optional.includes(id)), []);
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
    assert.equal(b.children[0].tag, "title");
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

test("drawn: each reviewer's line is as wide as its findings count", () => {
  const svg = draw(document_([{ review: "fail", found: [0, 3, 30] }]));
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

test("drawn: the red line back, and the let-through label on the line into Closing", () => {
  const d = document_([{ review: "fail", close: "failed" }, { review: null }]);
  const svg = draw(d, 1);
  assert.equal(cls(svg, "run-back").length, 1);
  assert.equal(cls(svg, "run-back-text")[0].textContent, "↩ final checks failed");
  const label = cls(svg, "run-through-text")[0];
  assert.equal(label.textContent, "scored 72, needs 80 · let through");
  const closing = Number(cls(boxIn(svg, "close"), "run-box")[0].getAttribute("x"));
  const leader = cls(svg, "run-leader")[0].getAttribute("d").match(/^M([\d.]+) /);
  assert.ok(Number(leader[1]) < closing && Number(leader[1]) > closing - 60, leader[1]);
  assert.ok(Number(label.getAttribute("y")) > 180 && Number(label.getAttribute("x")) < closing + 60);
  const last = draw(d, 2);
  assert.equal(cls(last, "run-back").length + cls(last, "run-through-text").length, 0);
});

test("sent back: a passed review without a closing visit; no score part without the scores", () => {
  assert.deepEqual(sent([{ review: "pass" }, { review: null }]).back, { from: "close", text: "final checks failed" });
  for (const key of ["score", "pass_score"]) {
    const d = document_([{ review: "fail" }, { review: null }]);
    d.facts.rounds[0][key] = null;
    assert.equal(RUN.runModel(d, 1).back.text, "0 findings back");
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
