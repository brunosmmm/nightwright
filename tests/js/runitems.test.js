"use strict";
// SPEC-0657: the opened item's models and DOM (static/runitems.js) on the fake DOM.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const I = require(path.join(STATIC, "runitems.js"));

const T = (m) => `2026-12-25T10:${String(m).padStart(2, "0")}:00+00:00`;
const visit = (phase, round, a, b, runs) => ({ phase, state: phase, round, start: T(a), end: T(b), open: false, runs: runs || [] });
const check = (name, result, error) => ({ name, result, seconds: 30, required: true, error: error || null });
const gate = (m, ok, checks) => ({ seq: m, ts: T(m), ok, checks });
const run = (id, persona, m, more) => ({ run: id, persona, started_at: T(m), duration_s: 60, cost_usd: 0.5,
  status: "ok", timed_out: false, verdict_status: "done", ...more });
const finding = (key, more) => ({ key, title: "Title " + key, severity: "major", personas: ["critic"], node: "reviewers",
  files: [], detail: "", loops: [1], status: "open", lead: "", rest: "", diffs: [], fix_blocks: [], done_when: null,
  waived_by: null, waive_reason: null, detail_cut: false, ...more });

function fixture() {
  return {
    campaign: "c1",
    state: { state: "MERGED", cost_usd: 1, cap_usd: 5 },
    facts: {
      visits: [visit("spec", 1, 0, 2, ["sw", "sr"]), visit("implement", 1, 2, 10, ["im"]),
               visit("gate", 1, 10, 20, ["gt"]), visit("review", 1, 20, 25, ["rv", "tr"]),
               visit("implement", 2, 25, 30, ["im2"]), visit("gate", 2, 30, 32),
               visit("close", 2, 32, 35), visit("waiting", 2, 35, 36), visit("parked", 2, 36, 40)],
      rounds: [{ n: 1, loop: 1, score: 60, pass_score: 80, passed: false,
                 reviewers: [{ persona: "critic", run_id: "rv", verdict: "fail", score: 60 }] }],
      gates: [gate(12, false, [check("lint", "pass"), check("pytest", "fail", "boom failed")]),
              gate(18, true, [check("lint", "pass"), check("pytest", "pass")])],
      decisions: [{ seq: 1, ts: T(3), by: "me", kind: "scope", text: "Keep it small." }],
      parks: [{ seq: 2, ts: T(36), reason: "cap", detail: "over the cap", by: "tick" }],
      resumes: [{ seq: 3, ts: T(39), by: "human", to: "CLOSING", note: "go on" }],
      commits: [{ seq: 4, ts: T(9), sha: "abcdef123456", subject: "the work" }],
      spec_reviews: [{ seq: 1, ts: T(1), round: 1, verdict: "revise", run_id: "sr" },
                     { seq: 2, ts: T(2), round: 2, verdict: "approve", run_id: "sr" }],
      triages: [{ seq: 5, ts: T(14), round: 1, kind: "gate", disposition: "retry", waive: [], fix_keys: [] },
                { seq: 6, ts: T(16), round: 1, kind: "gate", disposition: "fix", routed_to: "implement", waive: [], fix_keys: ["a"] },
                { seq: 7, ts: T(24), round: 1, kind: "review", disposition: "waive", waive: [{ key: "w", reason: "not asked" }] }],
      divergences: [], closes: [{ seq: 8, ts: T(34), mode: "merged", merged_sha: "1234567890" }], followups: [],
    },
    flow: {
      run_nodes: { sw: "spec_write", sr: "spec_review", im: "implement", im2: "implement", gt: "gate_triage",
                   rv: "reviewers", tr: "review_triage" },
      findings: [finding("a", { loops: [1], status: "fixed", lead: "A lead with `code` in it.", rest: "The rest.",
                                done_when: "It passes.", files: ["src/deep/x.py"], fix_blocks: [{ type: "prose", text: "Do it." }],
                                diffs: [{ files: [{ name: "y.py", added: 1, removed: 1, hunks: [
                                  [{ op: "-", old: 3, new: null, text: "was" }, { op: "+", old: null, new: 3, text: "is" }],
                                  [{ op: " ", old: 9, new: 9, text: "same" }]] }] }] }),
                 finding("w", { status: "waived", waived_by: "triager", waive_reason: "not asked" }),
                 finding("bare", { severity: "nit", node: "spec_review", status: null, personas: [] }),
                 finding("x", { title: "<img src=x onerror=alert(1)>" })],
      gaps: [], current_leaf: null, finished: true,
    },
    artifacts: { gaps: [], loops: [{ loop: 1, reviewers: [{ run_id: "rv", persona: "critic" }], unreadable: [],
      packet: { acs: [{ id: "AC1", coverage: "covered", text: "It works." }, { id: "AC2", coverage: null, text: null }],
                covered: 1, prior: { open: 0, fixed: 0, waived: 0 } },
      collation: { status: "ok", raised: 3, merged: 1, in_scope: 3, out_of_scope: 1,
                   out: [{ title: "Elsewhere", persona: "critic", idea_id: "IDEA-9" }] } }] },
    runs: [run("sw", "spec_writer", 0), run("sr", "spec_reviewer", 1), run("im", "implementer", 2, { cost_usd: null }),
           run("gt", "gate_triager", 13), run("rv", "critic", 20), run("tr", "review_triager", 23), run("im2", "implementer", 26)],
    older_runs: [],
  };
}

const box = (id, round) => ({ type: "box", id, round });
const bar = (doc, phase, round) => {
  const v = doc.facts.visits.filter((x) => x.phase === phase && x.round === (round || 1))[0];
  return { type: "bar", key: `visit:${v.round}:${v.phase}:${v.start}` };
};

function draw(model, ui) {
  const doc = new Document([]);
  const calls = [];
  const u = ui || {
    id: "item", open: {}, back: () => calls.push(["back"]), go: (k) => calls.push(["go", k]),
    row: (r) => { const b = doc.createElement("button"); b.textContent = r.title; return b; },
    pick: (n, target) => calls.push(["pick", n, target]),
  };
  const root = doc.createElement("div");
  I.renderItem(doc, model, u).forEach((n) => root.appendChild(n));
  const by = (cls) => root.find((e) => e.classList.contains(cls));
  return { doc, root, calls, ui: u, by, text: root.textContent, k: (k) => root.find((e) => e.attrs["data-k"] === k)[0] };
}
const view = (item, doc) => draw(I.itemModel(doc || fixture(), item));

test("a finding shows its blocks in order, the life line and previous/next", () => {
  const m = I.itemModel(fixture(), { type: "finding", key: "a" });
  assert.deepEqual(m.blocks.map((b) => b.t), ["title", "sub", "life", "lead", "why", "diff", "fix", "done", "files"]);
  const v = draw(m);
  assert.ok(v.text.includes("A lead with code in it."));
  assert.equal(v.root.find((e) => e.tag === "code")[0].textContent, "code");
  assert.deepEqual(m.blocks[2].steps.map((s) => s.word), ["raised", "fixed"]);
  v.k("life:2").click();
  assert.deepEqual(v.calls.pop(), ["pick", 2, null]);
  assert.equal(v.by("it-check")[0].textContent, "✓");
  assert.equal(v.by("it-gap").length, 1);
  assert.deepEqual(v.by("it-no").map((e) => e.textContent), ["3", "3", "9"]);
  assert.ok(v.text.includes(`${m.nav.index} of 4`));
  v.k("nav-next").click();
  assert.deepEqual(v.calls.pop(), ["go", m.nav.next]);
});

test("previous and next wrap around the list order", () => {
  const doc = fixture();
  const first = I.itemModel(doc, { type: "finding", key: "w" });
  const all = [];
  let key = "w";
  for (let i = 0; i < 4; i += 1) { all.push(key); key = I.itemModel(doc, { type: "finding", key }).nav.next; }
  assert.equal(key, "w");
  assert.equal(new Set(all).size, 4);
  assert.equal(I.itemModel(doc, { type: "finding", key: first.nav.prev }).nav.next, "w");
});

test("a finding with only a title has no empty block; markup stays text", () => {
  const bare = I.itemModel(fixture(), { type: "finding", key: "bare" });
  assert.deepEqual(bare.blocks.map((b) => b.t), ["title", "sub"]);
  assert.equal(draw(bare).root.find((e) => e.tag === "h3").length, 1);
  const v = view({ type: "finding", key: "x" });
  assert.ok(v.text.includes("<img src=x onerror=alert(1)>"));
  assert.equal(v.root.find((e) => e.tag === "img").length, 0);
  const source = fs.readFileSync(path.join(STATIC, "runitems.js"), "utf8");
  assert.doesNotMatch(source, /innerHTML|insertAdjacentHTML|setAttribute\(["']style|style=/);
});

test("folds, Show all and file tags survive a re-render", () => {
  const item = { type: "finding", key: "a" };
  const v = view(item);
  const why = v.by("it-why")[0];
  why.open = true;
  why.fire("toggle");
  const clamp = v.by("it-clamp")[0];
  clamp.scrollHeight = 90;
  clamp.clientHeight = 45;
  I.fit(v.root);
  assert.ok(!v.k("showall").classList.contains("hidden"));
  v.k("showall").click();
  v.k("file:src/deep/x.py").click();
  const again = draw(I.itemModel(fixture(), item), v.ui);
  assert.equal(again.by("it-why")[0].open, true);
  assert.ok(again.by("it-fix")[0].classList.contains("is-open"));
  assert.ok(again.k("file:src/deep/x.py").classList.contains("is-open"));
});

test("Show all stays hidden when nothing is cut", () => {
  const v = view({ type: "finding", key: "a" });
  I.fit(v.root);
  assert.ok(v.k("showall").classList.contains("hidden"));
});

test("a gone item is null; missing data says not available", () => {
  assert.equal(I.itemModel(fixture(), { type: "finding", key: "gone" }), null);
  assert.equal(I.itemModel(fixture(), { type: "bar", key: "visit:9:x:y" }), null);
  assert.equal(I.itemModel(fixture(), { type: "decision", key: "dec:no" }), null);
  assert.equal(I.itemModel(fixture(), box("rev:nobody", 1)), null);
  const doc = fixture();
  doc.flow = { error: "bad" };
  assert.ok(view({ type: "finding", key: "a" }, doc).text.includes("not available"));
});

test("Gates with two runs: the last result, earlier failures apart", () => {
  const v = view(box("gates", 1));
  const [tiles, earlier, checks, rounds] = I.itemModel(fixture(), box("gates", 1)).blocks;
  assert.deepEqual(tiles.tiles.map((t) => [t.v, t.l]), [["✓", "passed"], [tiles.tiles[1].v, "with waiting"]]);
  assert.deepEqual(checks.rows.map((r) => r.name), ["✓ lint", "✓ pytest"]);
  assert.equal(earlier.h, "Checks");             // one block a gate run, no "Earlier runs"
  assert.deepEqual(earlier.rows.map((r) => r.error).filter(Boolean), ["boom failed"]);
  assert.equal(rounds.rows.length, 2);
  assert.ok(v.text.includes("boom failed"));
  v.k("rr:2").click();
  assert.deepEqual(v.calls.pop(), ["pick", 2, { type: "box", id: "gates", round: 2 }]);
});

test("a failed check comes first with its error", () => {
  const doc = fixture();
  doc.facts.gates.pop();
  const checks = I.itemModel(doc, box("gates", 1)).blocks[1];
  assert.deepEqual(checks.rows.map((r) => r.name), ["✗ pytest", "✓ lint"]);
  assert.equal(checks.rows[0].error, "boom failed");
});

test("the Implement view: outcome tile, commits, steps, cost not recorded", () => {
  const tiles = (more) => {
    const doc = fixture();
    Object.assign(doc.runs.filter((r) => r.run === "im")[0], more);
    return I.itemModel(doc, box("implement", 1));
  };
  for (const [status, words] of [["done", "done"], ["partial", "partly done"], ["blocked", "blocked"]]) {
    assert.equal(tiles({ verdict_status: status }).blocks[0].tiles[2].l, words);
  }
  assert.equal(tiles({ verdict_status: "—" }).blocks[0].tiles.length, 2);
  const late = tiles({ timed_out: true });
  assert.equal(late.blocks[0].tiles.length, 2);
  assert.ok(late.blocks.some((b) => b.t === "note" && /The work so far was saved and went on to the gates/.test(b.text)));
  const m = tiles({});
  assert.deepEqual([m.blocks[0].tiles[1].v, m.blocks[0].tiles[1].l], ["?", "cost not recorded"]);
  assert.equal(m.blocks.filter((b) => b.t === "commits")[0].commits[0].sha, "abcdef12");
  assert.equal(m.blocks.filter((b) => b.t === "steps").length, 0);        // no commit is listed twice
  assert.ok(!draw(m).text.includes("$0.00"));
});

test("two gate triages and two spec reviews: the latest is big, both are steps", () => {
  const gt = I.itemModel(fixture(), box("gate_triage", 1));
  assert.deepEqual([gt.blocks[0].tiles[0].v, gt.blocks[0].tiles[0].l], ["↩", "asked for a fix"]);
  assert.deepEqual(gt.blocks.filter((b) => b.h === "What it found")[0].rows.map((r) => r.key), ["a"]);
  assert.equal(gt.blocks.filter((b) => b.h === "Every triage")[0].steps.length, 2);
  const sr = I.itemModel(fixture(), box("spec_review", 1));
  assert.deepEqual([sr.blocks[0].tiles[0].v, sr.blocks[0].tiles[0].l], ["✓", "approved"]);
  assert.deepEqual(sr.blocks.filter((b) => b.h === "Every review")[0].steps.map((s) => s.text), ["↩ asked for changes", "✓ approved"]);
  assert.equal(sr.blocks.filter((b) => b.h === "Every review")[0].steps.length, 2);
});

test("steps that did not run say their sentence", () => {
  const doc = fixture();
  doc.facts.triages = [];
  doc.facts.spec_reviews = [];
  doc.facts.visits.forEach((v) => { v.runs = v.runs.filter((r) => r !== "tr" && r !== "gt"); });
  doc.flow.findings = [];
  const text = (id, round) => view(box(id, round), doc).text;
  assert.ok(text("gate_triage", 1).includes("Runs when a gate fails, to work out why. No triage is recorded for this round."));
  assert.ok(text("gate_triage", 2).includes("Runs when a gate fails, to work out why. No gate failed in this round."));
  assert.ok(text("review_triage", 1).includes("The triager sorts small findings into fix now, later and waived. It had nothing to sort in this round."));
  assert.ok(text("divergence", 1).includes("Steps in when fix rounds keep raising new problems instead of settling. It was not needed here."));
  assert.ok(text("spec_review", 1).includes("No spec review is recorded for this campaign."));     // a writer ran
  assert.ok(!text("spec_review", 1).includes("The spec was accepted before this campaign started."));
  doc.facts.visits.forEach((v) => { v.runs = v.runs.filter((r) => r !== "sw"); });
  assert.ok(text("spec_review", 1).includes("The spec was accepted before this campaign started."));
  assert.ok(!text("spec_review", 1).includes("No spec review is recorded"));
});

test("a step is toned by the server's warn flag, never by its words", () => {
  const doc = fixture();
  doc.facts.steps = [{ seq: 1, ts: T(3), kind: "finding", text: "Gate: x (must_fix)", warn: false },
                     { seq: 2, ts: T(4), kind: "finding", text: "Gate: y", warn: true }];
  const m = I.itemModel(doc, box("implement", 1));
  assert.deepEqual(m.blocks.filter((b) => b.t === "steps")[0].steps.map((s) => s.tone), [null, "warn"]);
});

test("the implementer's own commit stays when a slot wait follows at once", () => {
  const doc = fixture();
  doc.facts.visits.splice(2, 0, visit("waiting", 1, 9, 10));
  doc.facts.visits[1].end = T(9);
  const m = I.itemModel(doc, box("implement", 1));
  const shas = (x) => x.blocks.filter((k) => k && k.t === "commits").flatMap((k) => k.commits.map((c) => c.sha));
  assert.deepEqual(shas(m), ["abcdef12"]);
  doc.facts.commits[0].ts = T(2);                      // made as the stage began: the stage before's
  assert.deepEqual(shas(I.itemModel(doc, box("implement", 1))), []);
});

test("'then timed out' is the last implementer run's", () => {
  const doc = fixture();
  doc.runs.filter((r) => r.run === "im")[0].timed_out = true;
  doc.facts.visits[1].runs.push("im2");
  assert.ok(!draw(I.itemModel(doc, box("implement", 1))).text.includes("then timed out"));
});

test("the Spec view's criteria are the packet of the shown round's reviewers", () => {
  const doc = fixture();
  const other = { loop: 0, reviewers: [{ run_id: "zz" }], packet: { acs: [{ id: "AC9", text: "Wrong one." }] } };
  doc.artifacts.loops.unshift(other);
  const v = draw(I.itemModel(doc, box("spec", 1)));
  assert.ok(v.text.includes("It works.") && !v.text.includes("Wrong one."));
});

test("finding nav reads '3 of 14' before the arrows; the sub-line says severity, source, status", () => {
  const v = view({ type: "finding", key: "bare" });
  assert.ok(/\d+ of 4‹›/.test(v.text.replace(/ /g, (s) => s)) || v.text.indexOf(" of 4") < v.text.indexOf("‹"), v.text);
  const doc = fixture();
  Object.assign(doc.flow.findings[2], { node: "reviewers", status: "open", personas: ["test_reviewer"] });
  const sub = I.itemModel(doc, { type: "finding", key: "bare" }).blocks.filter((b) => b.t === "sub")[0];
  assert.ok(JSON.stringify(sub).includes("from Tests"), JSON.stringify(sub));
  assert.ok(/nit, from Tests, open/.test(view({ type: "finding", key: "bare" }, doc).text));
});

test("score per round is drawn as columns", () => {
  const doc = fixture();
  doc.facts.rounds.push({ n: 2, loop: 2, score: 90, pass_score: 80, passed: true, reviewers: [] });
  const v = draw(I.itemModel(doc, bar(doc, "review")));
  assert.equal(v.by("it-cols").length, 1);
  assert.equal(v.by("it-col").length, 2);
});

test("final checks are headed as the mockup's, a block a gate run", () => {
  const doc = fixture();
  doc.facts.gates.push(gate(33, false, [check("lint", "pass")]), gate(34, true, [check("lint", "pass")]));
  const m = I.itemModel(doc, box("close", 2));
  const heads = m.blocks.filter((b) => b && b.t === "bars").map((b) => b.h);
  assert.equal(heads.filter((h) => /^Final checks after the rebase/.test(h)).length >= 1, true, heads.join());
  assert.equal(m.blocks.filter((b) => b && b.t === "bars" && b.rows.some((r) => /lint/.test(r.name))).length, 2);
  assert.ok(!draw(m).text.includes("Earlier runs"));
});

test("waived rows follow the triage's waive list, each reason under its row", () => {
  const doc = fixture();
  Object.assign(doc.flow.findings[0], { status: "waived", waived_by: "triager", waive_reason: "later" });
  doc.facts.triages[2].waive = [{ key: "w", reason: "not asked" }, { key: "a", reason: "later" }];
  const rows = (d) => {
    const m = I.itemModel(d, box("review_triage", 1));
    return m.blocks.filter((b) => b && b.h === "Waived, and why")[0];
  };
  assert.deepEqual(rows(doc).rows.map((r) => r.key), ["w", "a"]);
  doc.facts.triages[2].waive.reverse();
  assert.deepEqual(rows(doc).rows.map((r) => r.key), ["a", "w"]);
  const v = draw(I.itemModel(doc, box("review_triage", 1)));
  assert.equal(v.by("is-plain").length >= 1, true);
  assert.ok(v.text.indexOf("Title a") < v.text.indexOf("later") && v.text.indexOf("later") < v.text.indexOf("Title w"));
});

test("an opened item's runs and cost are folded under 'Runs and cost'", () => {
  const source = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
  assert.ok(source.includes("Runs and cost"));
});

test("Triage shows each waived finding with its reason; a waived finding its own block", () => {
  const m = I.itemModel(fixture(), box("review_triage", 1));
  assert.deepEqual(m.blocks[0].parts.map((p) => [p.label, p.n]), [["waived", 1], ["left standing", 2]]);
  const v = draw(m);
  assert.equal(v.by("it-waive").length, 1);
  assert.ok(v.text.includes("Waived, and why") && v.text.includes("not asked") && !v.text.includes("Waived by the triager"));
  assert.equal(view({ type: "finding", key: "w" }).by("it-waive").length, 1);
});

test("reviewer, packet, collator, spec, closing views", () => {
  const rev = view(box("rev:critic", 1));
  assert.ok(rev.text.includes("asked for fixes") && rev.text.includes("$0.50"));
  const packet = view(box("packet", 1));
  assert.ok(packet.text.includes("None, this is the first review."));
  assert.ok(packet.text.includes("Review packet, round 1") && packet.text.includes("1 covered, 1 not fully"));
  assert.ok(rev.text.includes("Critic reviewer, round 1"));
  assert.ok(view(box("collator", 1)).text.includes("3 findings came in"));
  assert.ok(packet.k("ac:1").textContent.includes("It works."));
  packet.k("ac:1").click();
  assert.ok(packet.k("ac:1").classList.contains("is-open"));
  assert.ok(view(box("collator", 1)).text.includes("IDEA-9"));
  assert.ok(view(box("spec", 1)).text.includes("draft"));
  const close = view(box("close", 2)).text;
  assert.ok(close.includes("✓merged") && close.includes("Closed, merged"));
  assert.ok(!close.includes("merged while main was red"));
  const red = fixture();
  red.facts.closes[0].red_allowed = { episode: 37, why: "it touches nothing" };
  assert.ok(view(box("close", 2), red).text.includes("merged while main was red (episode 37): it touches nothing"));
});

test("bars: review, parked, waiting, spec; and a decision", () => {
  const doc = fixture();
  assert.ok(view(bar(doc, "review")).text.includes("needs 80"));
  const parked = view(bar(doc, "parked", 2)).text;
  assert.ok(parked.includes("over the cap") && parked.includes("Resumed by human to CLOSING") && parked.includes("▶then resumed"));
  assert.ok(view(bar(doc, "spec")).text.includes("draft"));
  assert.ok(view(bar(doc, "implement")).text.includes("Commit"));
  const key = require(path.join(STATIC, "runpanels.js")).chartModel(doc).diamonds[0].key;
  const d = view({ type: "decision", key });
  assert.ok(d.text.includes("Decision: scope") && d.text.includes("Keep it small."));
  d.k("back").click();
  assert.deepEqual(d.calls, [["back"]]);
});

/* ---- what the browser shows ---- */

const P = require(path.join(STATIC, "runpanels.js"));
const kids = (e) => e.children.filter((c) => c.nodeType === 1);
const inside = (e, cls) => { for (let p = e.parentNode; p; p = p.parentNode) if (p.classList && p.classList.contains(cls)) return true; return false; };

test("the diff: name, counts, signs, row classes; shown whole, inside Suggested fix too", () => {
  const doc = fixture();
  const a = doc.flow.findings[0];
  a.fix_blocks = [{ type: "prose", text: "Before." }, { type: "diff", files: [{ name: "z.py", added: 2, removed: 0, hunks: [
    [{ op: "+", old: null, new: 1, text: "one" }, { op: "+", old: null, new: 2, text: "two" }]] }] }, { type: "prose", text: "After." }];
  const v = view({ type: "finding", key: "a" }, doc);
  assert.deepEqual(v.by("it-diff-name").map((e) => e.textContent), ["y.py", "z.py"]);
  assert.deepEqual(v.by("it-added").map((e) => e.textContent), ["+1", "+2"]);
  assert.deepEqual(v.by("it-removed").map((e) => e.textContent), ["−1", "−0"]);
  assert.deepEqual(v.by("it-sign").map((e) => e.textContent), ["−", "+", "", "+", "+"]);
  const rows = v.root.find((e) => e.tag === "tr").map((r) => r.classList.toString());
  assert.deepEqual(rows, ["is-del", "is-add", "", "", "is-add", "is-add"]);
  v.by("it-diff").forEach((d) => assert.ok(!inside(d, "it-why") && !inside(d, "it-clamp") && !inside(d, "it-prose")));
  assert.equal(v.by("it-diff").filter((d) => inside(d, "it-fix")).length, 1);
  assert.equal(v.by("it-clamp").length, 2);
  I.fit(v.root);                                    /* prose after the diff is hidden until asked for */
  assert.ok(!v.k("showall").classList.contains("hidden"));
});

test("full paths and criterion text are titles of focusable controls", () => {
  assert.equal(view({ type: "finding", key: "a" }).k("file:src/deep/x.py").attrs.title, "src/deep/x.py");
  const packet = view(box("packet", 1));
  assert.equal(packet.k("ac:1").attrs.title, "Criterion 1, covered: It works.");
  const bare = packet.by("it-ac")[1];
  assert.deepEqual([bare.tag, bare.attrs.tabindex, bare.attrs.title], ["span", "0", "Criterion 2, unknown"]);
});

test("every control of every view is a keyed button or summary; tiles and errors take focus", () => {
  const doc = fixture();
  doc.facts.gates[1].checks[0] = check("lint", "fail", "nope");
  const items = [];
  P.paneModel(doc).groups.forEach((g) => g.rows.forEach((r) => items.push({ type: "finding", key: r.key })));
  P.chartModel(doc).bars.forEach((b) => items.push({ type: "bar", key: b.key }));
  ["spec", "spec_review", "implement", "gates", "gate_triage", "rev:critic", "packet", "collator", "review_triage",
   "divergence"].forEach((id) => items.push(box(id, 1)));
  items.push(box("close", 2));
  let controls = 0, tiles = 0, errors = 0;
  for (const item of items) {
    const v = view(item, doc);
    for (const e of v.root.all()) {
      if (e.listeners.click) {
        controls += 1;
        assert.equal(e.tag, "button", JSON.stringify(item));
        assert.ok(e.attrs["data-k"] && e.nwKey === e.attrs["data-k"]);
      }
      if (e.tag === "summary") assert.ok(e.attrs["data-k"]);
      if (e.classList.contains("it-tile")) { tiles += 1; assert.equal(e.attrs.tabindex, "0"); }
      if (e.classList.contains("it-error")) { errors += 1; assert.equal(e.attrs.tabindex, "0"); assert.ok(e.attrs["data-k"]); }
    }
  }
  assert.ok(controls > 20 && tiles > 10 && errors > 1);
});

test("previous and next follow the list's own order", () => {
  const order = [];
  P.paneModel(fixture()).groups.forEach((g) => g.rows.forEach((r) => order.push(r.key)));
  assert.deepEqual(order, ["x", "w", "a", "bare"]);
  const nav = I.itemModel(fixture(), { type: "finding", key: "w" }).nav;
  assert.deepEqual(nav, { index: 2, total: 4, prev: "x", next: "a" });
  assert.ok(view({ type: "finding", key: "w" }).text.includes("2 of 4"));
  assert.equal(I.itemModel(fixture(), { type: "finding", key: "x" }).nav.prev, "bare");
});

test("a Divergence that ran: the latest decision, its signals, each decision; no event, its runs", () => {
  const doc = fixture();
  doc.facts.visits[3].runs.push("dv");
  doc.flow.run_nodes.dv = "divergence";
  doc.runs.push(run("dv", "divergence_triager", 24, { cost_usd: 0.25 }));
  const bare = view(box("divergence", 1), doc).text;
  assert.ok(bare.includes("$0.25") && !bare.includes("not needed"));
  doc.facts.triages.push({ seq: 20, ts: T(22), round: 1, kind: "divergence", disposition: "rework", waive: [] },
                         { seq: 21, ts: T(24), round: 1, kind: "divergence", disposition: "extra_round", run_id: "dv", waive: [] });
  doc.facts.divergences = [{ seq: 19, ts: T(21), round: 1, signals: ["recurrence", "rising_findings"] }];
  const m = I.itemModel(doc, box("divergence", 1));
  assert.equal(m.blocks[0].tiles[0].v, "extra round");
  assert.deepEqual(m.blocks[1].items.map((x) => x.title), ["recurrence", "rising findings"]);
  assert.deepEqual(m.blocks[2].steps.map((s) => s.text), ["rework", "extra round"]);
  doc.facts.triages = [];
  assert.ok(view(box("gate_triage", 1), doc).text.includes("No triage is recorded for this round."));
  assert.ok(/spent|cost/.test(view(box("gate_triage", 1), doc).text));
});

test("each gate check is drawn with its own bar, scaled to the longest", () => {
  const doc = fixture();
  doc.facts.gates[1].checks = [check("lint", "pass"), { name: "pytest", result: "pass", seconds: 120 }];
  doc.facts.gates = [doc.facts.gates[1]];
  const v = view(box("gates", 1), doc);
  const bars = v.by("it-bar").filter((e) => e.tag === "div" && kids(e)[0].textContent.startsWith("✓"));
  assert.deepEqual(bars.map((b) => kids(b)[1].classList.contains("it-track")), [true, true]);
  assert.deepEqual(bars.map((b) => kids(kids(b)[1])[0].style.width), ["25%", "100%"]);
});

test("what is wrong with a round's files tops the Packet, Collator and reviewer views", () => {
  const doc = fixture();
  doc.artifacts.gaps = ["seq 4 to 6"];
  const lp = doc.artifacts.loops[0];
  lp.overwritten = true;
  lp.unreadable = ["inputs-loop-1.json"];
  for (const [status, words] of [["failed", "collation failed: every finding stayed in scope"],
                                 ["skipped", "collation skipped: there was no finding"]]) {
    lp.collation.status = status;
    for (const id of ["packet", "collator", "rev:critic"]) {
      const notes = I.itemModel(doc, box(id, 1)).blocks.slice(0, 4).map((b) => b.text);
      assert.ok(notes[0].includes("ledger incomplete") && notes[0].includes("seq 4 to 6"), id);
      assert.ok(notes[1].startsWith("overwritten:"), id);
      assert.deepEqual(notes.slice(2), [words, "inputs-loop-1.json unreadable"], id);
    }
  }
});

test("the Review bar: score per round picks its bar; agent bars, a timed-out run red", () => {
  const doc = fixture();
  doc.facts.visits.push(visit("review", 2, 40, 45, ["rv2"]));
  doc.facts.rounds.push({ n: 2, loop: 2, score: 90, pass_score: 80, passed: true, reviewers: [] });
  doc.runs.push(run("rv2", "critic", 40));
  Object.assign(doc.runs.filter((r) => r.run === "tr")[0], { timed_out: true, cost_usd: null, started_at: T(22) });
  const m = I.itemModel(doc, bar(doc, "review"));
  const scores = m.blocks.filter((b) => b.h === "Score in every round")[0];
  assert.deepEqual(scores.rows.map((r) => [r.name, r.value, r.tone, r.cur]),
    [["Round 1", 60, "fail", true], ["Round 2", 90, "ok", false]]);
  const v = draw(m);
  v.k("rr:2").click();
  assert.deepEqual(v.calls.pop(), ["pick", 2, { type: "bar", key: `visit:2:review:${T(40)}` }]);
  const agents = m.blocks.filter((b) => b.t === "agents")[0].rows;
  assert.deepEqual(agents.map((a) => [a.name, a.bad, a.text]),
    [["Critic", false, "1m $0.50"], ["Review triager", true, "1m cost unknown"]]);
  assert.ok(agents[0].start === 0 && agents[1].start > 0);
  const bad = v.by("it-bar").filter((e) => e.classList.contains("is-bad"));
  assert.equal(bad.length, 1);
    assert.equal(bad[0].find((e) => e.classList.contains("is-fail")).length, 1);
});

test("the timeout note is the red callout", () => {
  const doc = fixture();
  doc.runs.filter((r) => r.run === "im")[0].timed_out = true;
  assert.ok(/It hit .* limit. The work so far was saved/.test(view(box("implement", 1), doc).by("it-call")[0].textContent));
});

test("the Triage bar counts the rows listed under it", () => {
  const doc = fixture();
  doc.facts.triages[2].waive.push({ key: "a", reason: "also" });
  const m = I.itemModel(doc, box("review_triage", 1));
  assert.deepEqual(m.blocks[1].rows.map((r) => r.key), ["w", "a"]);
  assert.deepEqual(m.blocks[0].parts.map((p) => [p.label, p.n]), [["waived", 2], ["left standing", 1]]);
});

test("Spec with no spec_writer run: time only, no cost or drafts tile", () => {
  const doc = fixture();
  delete doc.flow.run_nodes.sw;
  assert.deepEqual(I.itemModel(doc, box("spec", 1)).blocks[0].tiles.map((t) => t.l), ["to an accepted spec"]);
});

test("the words of a model ignore how long a bar is drawn", () => {
  const at = (ms) => {
    const doc = fixture();
    doc.facts.visits[4].end = new Date(Date.parse(T(30)) + ms).toISOString();
    return I.itemModel(doc, box("implement", 1));
  };
  assert.notDeepEqual(at(1000), at(2000));
  assert.equal(I.wordsOf(at(1000)), I.wordsOf(at(2000)));
  assert.notEqual(I.wordsOf(at(1000)), I.wordsOf(at(120000)));
});

test("what followed a hunk header heads its hunk", () => {
  const doc = fixture();
  doc.flow.findings[0].diffs[0].files[0].hunks[0][0].context = "def build():";
  assert.deepEqual(view({ type: "finding", key: "a" }, doc).by("it-gap").map((e) => e.textContent),
    ["⋯ def build():", "⋯"]);
});

test("SPEC-0672 the same failing check of two gate runs keeps two keys", () => {
  const doc = fixture();
  doc.facts.gates.push(gate(33, false, [check("lint", "fail", "boom")]), gate(34, false, [check("lint", "fail", "boom")]));
  const v = view(box("close", 2), doc);
  const keys = v.by("it-error").map((e) => e.attrs["data-k"] || e.nwKey);
  assert.equal(keys.length, 2);
  assert.equal(new Set(keys).size, 2, keys.join());
});

test("SPEC-0789: the follow-up step and the out-of-scope entry link the idea they filed", () => {
  const d = fixture();
  d.facts.followups = d.facts.visits.map((v) => ({ seq: 90, ts: v.start, idea_id: "IDEA-12" }))
    .concat(d.facts.visits.map((v) => ({ seq: 91, ts: v.start, idea_id: null })));
  const links = (drawn) => drawn.root.find((e) => e.tag === "a").map((a) => [a.textContent, a.href]);
  const items = d.facts.visits.map((v) => ({ type: "bar", key: `visit:${v.round}:${v.phase}:${v.start}` }))
    .concat(["collator", "close", "implement", "reviewers", "review_triage"].map((id) => box(id, 1)));
  const drawn = items.map((it) => I.itemModel(d, it)).filter(Boolean).map((m) => draw(m));
  const stepped = drawn.filter((x) => x.text.includes("Follow-up filed: IDEA-12"));
  assert.ok(stepped.length, "no panel shows the step");
  stepped.forEach((x) => assert.ok(links(x).some(([t, h]) => t === "IDEA-12" && h === "#/ideas/IDEA-12")));
  drawn.filter((x) => x.text.includes("no id")).forEach((x) => assert.ok(!links(x).some(([t]) => t === "no id")));
  const out = drawn.filter((x) => x.text.includes("Elsewhere"));
  assert.ok(out.length, "no panel shows the out-of-scope entry");
  out.forEach((x) => {
    assert.ok(x.text.includes(" · IDEA-9"), x.text);
    assert.deepEqual(links(x).filter(([t]) => t === "IDEA-9"), [["IDEA-9", "#/ideas/IDEA-9"]]);
  });
  /* not filed yet: said in words, no link */
  d.artifacts.loops[0].collation.out[0].idea_id = null;
  items.map((it) => I.itemModel(d, it)).filter(Boolean).map((m) => draw(m))
    .filter((x) => x.text.includes("Elsewhere")).forEach((x) => {
      assert.ok(x.text.includes("follow-up not filed"));
      assert.ok(!links(x).some(([t]) => /IDEA-9|not filed/.test(t)));
    });
});

test("SPEC-0994: the opened finding shows its pictures, captions, roles and metadata", () => {
  const sha = "d".repeat(64), doc = fixture();
  doc.attachments = { findings: [{ key: "a", title: "t", severity: "major", metadata: { part: ["U3", "<b>U4</b>"] },
    files: [{ sha256: sha, caption: "<i>Before</i>", role: "before" }] }], decisions: [] };
  const m = I.itemModel(doc, { type: "finding", key: "a" });
  assert.deepEqual(m.blocks.map((b) => b.t), ["title", "sub", "life", "lead", "why", "pics", "diff", "fix", "done", "files"]);
  const v = draw(m);
  assert.ok(v.text.includes("Pictures"));
  assert.deepEqual(v.root.find((e) => e.tag === "img").map((i) => [i.src, i.alt]),
    [["/api/attachments/" + sha, "<i>Before</i>"]]);
  assert.deepEqual(v.root.find((e) => e.tag === "figcaption").map((c) => c.textContent), ["<i>Before</i> · before"]);
  assert.ok(v.text.includes("part: U3, <b>U4</b>"));
  assert.equal(v.root.find((e) => (e.tag === "i" || e.tag === "b") && /U4|Before/.test(e.textContent)).length, 0);
  doc.attachments.findings[0].metadata = { part: ["U5"] };            /* an open item is redrawn */
  assert.notEqual(I.wordsOf(I.itemModel(doc, { type: "finding", key: "a" })), I.wordsOf(m));
});

test("SPEC-0994: a finding with metadata alone is headed Metadata; without an entry there is no block", () => {
  const doc = fixture();
  doc.attachments = { findings: [{ key: "a", title: "t", severity: "major", metadata: { net: ["VBUS"] }, files: [] }], decisions: [] };
  const block = I.itemModel(doc, { type: "finding", key: "a" }).blocks.find((b) => b.t === "pics");
  assert.equal(block.h, "Metadata");
  assert.ok(view({ type: "finding", key: "a" }, doc).text.includes("net: VBUS"));
  assert.equal(I.itemModel(fixture(), { type: "finding", key: "a" }).blocks.some((b) => b.t === "pics"), false);
});
