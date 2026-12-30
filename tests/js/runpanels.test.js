"use strict";
// SPEC-0650: the time chart's and findings pane's models and the chart (static/runpanels.js) on
// hand-made campaign documents. Run by `node --test` from tests/test_dashboard_page_logic.py.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { Document } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const P = require(path.join(STATIC, "runpanels.js"));

const ts = (min) => new Date(Date.parse("2026-12-25T10:00:00Z") + min * 60000).toISOString();
const visit = (phase, round, from, to, over = {}) => ({ phase, round, start: ts(from), end: ts(to), runs: [], ...over });
const finding = (key, over = {}) => ({ key, title: "finding " + key, severity: "major", status: "open", loops: [1],
  personas: ["tests"], node: "reviewers", detail: "d", files: [], ...over });

function doc(visits, over = {}) {
  return { state: { state: "IMPLEMENTING" }, facts: { visits, gates: [], decisions: [], parks: [] },
           flow: { findings: [] }, runs: [], older_runs: [], ...over };
}

const four = () => [visit("spec", 1, 0, 10), visit("implement", 1, 10, 20), visit("review", 1, 20, 30),
  visit("implement", 2, 30, 50), visit("implement", 3, 50, 60), visit("close", 4, 60, 100)];

test("one round: rows, bars placed and sized in real time, a band, no round columns", () => {
  const d = doc([visit("spec", 1, 0, 25), visit("implement", 1, 25, 75), visit("gate", 1, 75, 100)],
                { flow: { findings: [finding("a")] } });
  const m = P.chartModel(d);
  assert.deepEqual(m.rows.map((r) => r[1]), ["Spec", "Implement", "Gates", "Review", "Closing"]);
  assert.deepEqual(m.bars.map((b) => [b.row, b.x0, b.x1]), [["spec", 0, 0.25], ["implement", 0.25, 0.75], ["gate", 0.75, 1]]);
  assert.deepEqual(m.bands, [{ n: 1, x0: 0, x1: 1 }]);      // the spec's time is round 1's
  assert.ok(m.ticks.length > 1 && m.ticks.length <= 7);
  assert.deepEqual(P.paneModel(d).rounds, []);
  assert.deepEqual(P.paneModel(d).groups[0].rows[0].cells, []);
});

test("four rounds have a band and a column each; spec only and no visits", () => {
  const d = doc(four());
  assert.deepEqual(P.chartModel(d).bands.map((b) => b.n), [1, 2, 3, 4]);
  assert.deepEqual(P.paneModel(d).rounds, [1, 2, 3, 4]);
  const spec = P.chartModel(doc([visit("spec", 1, 0, 5), visit("queue", 1, 5, 6)]));
  assert.deepEqual([spec.bands, spec.bars.map((b) => [b.row, b.faint])], [[], [["spec", false]]]);      // the wait is the bar before's
  assert.deepEqual(P.chartModel(doc([])).bars, []);
});

test("parked, waiting and other visits sit in the stage before; hatched and faint", () => {
  const d = doc([visit("implement", 1, 0, 10), visit("parked", 1, 10, 20), visit("waiting", 1, 20, 30), visit("other", 1, 30, 40)],
                { state: { state: "PARKED" } });
  d.facts.parks = [{ ts: ts(10), reason: "budget_cap", detail: "out of money" }];
  const bars = P.chartModel(d).bars;
  assert.deepEqual(bars.map((b) => [b.row, b.parked, b.faint]),
    [["implement", false, false], ["implement", true, false], ["implement", false, true]]);
  assert.equal(bars[1].park.reason, "budget_cap");
});

test("timeout bars from a run's flag or a gate check; the open bar only while running", () => {
  const d = doc([visit("implement", 1, 0, 10, { runs: ["i"] }), visit("gate", 1, 10, 20), visit("review", 1, 20, 30, { open: true })],
                { runs: [{ run: "i", persona: "implementer", timed_out: true }] });
  d.facts.gates = [{ ts: ts(20), ok: false, checks: [{ name: "t", result: "timeout" }] }];
  const bars = P.chartModel(d).bars;
  assert.deepEqual(bars.map((b) => [b.timedOut, b.open]), [[true, false], [true, false], [false, true]]);
  assert.deepEqual(bars.map((b) => b.gates.length), [0, 1, 0]);          // a gate belongs to one visit
  d.state.state = "MERGED";
  assert.equal(P.chartModel(d).bars[2].open, false);
});

test("decisions are diamonds at their time", () => {
  const d = doc([visit("implement", 1, 0, 100)]);
  d.facts.decisions = [{ seq: 3, ts: ts(50), by: "conductor", kind: "wait_more", text: "hold" }];
  assert.deepEqual(P.chartModel(d).diamonds.map((x) => [x.x, x.kind, x.by, x.key]),
    [[0.5, "wait more", "conductor", "dec:" + ts(50) + ":3"]]);
});

test("each finding is in the first group that matches, in the fixed order, red first", () => {
  const d = doc(four(), { flow: { findings: [
    finding("spec", { node: "spec_review", status: null }),
    finding("build", { node: "close", status: "open" }),
    finding("nonode", { node: null }),
    finding("fixed", { status: "fixed", node: "spec_review" }),
    finding("waivedByOnly", { status: "fixed", waived_by: "triager" }),
    finding("waived", { status: "waived" }),
    finding("raised", { status: null, node: "collator" }),
    finding("open_nit", { severity: "nit" }),
    finding("open_minor", { severity: null }),
    finding("open_red", { severity: "blocker" }),
  ] } });
  const m = P.paneModel(d);
  assert.equal(m.total, 10);
  assert.deepEqual(m.groups.map((g) => [g.title, g.rows.map((r) => r.key)]), [
    ["Still open", ["open_red", "open_minor", "open_nit"]], ["Raised by the review", ["raised"]],
    ["Waived", ["waivedByOnly", "waived"]], ["Fixed", ["fixed"]],
    ["Raised while building or closing", ["build", "nonode"]], ["From the spec review", ["spec"]]]);
});

test("round cells: a bar per round present, a check after a fixed finding's last", () => {
  const d = doc(four(), { flow: { findings: [finding("a", { status: "fixed", loops: [1, 2] }),
    finding("b", { status: "fixed", loops: [4] }), finding("c", { loops: [2] })] } });
  const rows = {};
  P.paneModel(d).groups.forEach((g) => g.rows.forEach((r) => { rows[r.key] = r; }));
  assert.deepEqual(rows.a.cells.map((c) => c.mark), ["bar", "bar", "check", ""]);
  assert.equal(rows.a.cellsText, "in rounds 1, 2, fixed in round 3");
  assert.deepEqual(rows.b.cells.map((c) => c.mark), ["", "", "", "bar"]);
  assert.equal(rows.c.cellsText, "in round 2");
});

test("parked rows of the last review are tagged; merged ones are not", () => {
  const d = doc(four(), { state: { state: "PARKED", park: { reason: "x" } }, handover: { last_review: ["a"] },
                          flow: { findings: [finding("a"), finding("b")] } });
  assert.deepEqual(P.paneModel(d).groups[0].rows.map((r) => r.lastReview), [true, false]);
  d.state = { state: "MERGED" };
  assert.deepEqual(P.paneModel(d).groups[0].rows.map((r) => r.lastReview), [false, false]);
});

test("more than 20 findings are all listed; errored sections say not available", () => {
  const many = Array.from({ length: 25 }, (_, k) => finding("k" + k));
  assert.equal(P.paneModel(doc(four(), { flow: { findings: many } })).groups[0].rows.length, 25);
  assert.equal(P.paneModel(doc(four(), { flow: { error: "boom" } })).ok, false);
  assert.equal(P.paneModel(doc(four(), { flow: undefined })).ok, false);
  assert.equal(P.chartModel(doc([], { facts: { error: "boom" } })).ok, false);
  assert.equal(P.paneModel(doc([], { facts: { error: "boom" }, flow: { findings: many } })).ok, true);
});

test("the chart: bars at least 4px on the time scale, controls, hatch and no inline style", () => {
  const d = doc([visit("implement", 1, 0, 50, { runs: ["i"] }), visit("parked", 1, 50, 100), visit("gate", 1, 100, 100)],
                { state: { state: "PARKED" }, runs: [{ run: "i", persona: "implementer", timed_out: true }] });
  const got = [], page = new Document([]);
  const svg = P.drawChart(page, P.chartModel(d), { width: 486, height: 280, round: 1,
    onBand: (n) => got.push("band " + n), onOpen: (k) => got.push(k), watch() {} });
  const bars = svg.find((e) => e.classList.contains("tc-bar"));
  const rects = bars.map((g) => g.find((e) => e.tag === "rect")[0]);
  assert.deepEqual(rects.map((r) => [Number(r.getAttribute("x")), Number(r.getAttribute("width"))]),
    [[84, 194], [278, 194], [468, 4]]);
  assert.equal(rects[1].getAttribute("fill"), "url(#run-hatch)");
  assert.equal(bars[0].textContent, "50m, timed out");
  assert.deepEqual(bars.map((g) => g.classList.contains("is-bad")), [true, false, false]);
  assert.deepEqual(bars.map((g) => g.getAttribute("aria-label").includes("timed out")), [true, false, false]);
  assert.ok(svg.find((e) => e.classList.contains("tc-band") && e.classList.contains("is-on")).length === 1);
  bars[0].key("Enter");
  svg.find((e) => e.getAttribute("data-k") === "band:1")[0].click();
  assert.deepEqual(got, ["visit:1:implement:" + ts(0), "band 1"]);
  assert.equal(svg.find((e) => e.getAttribute("style") !== null).length, 0);
});

test("stage placement: no initial queue, one stage is one bar, the final park and triage are Closing", () => {
  const d = doc([visit("queue", 1, 0, 5), visit("implement", 1, 5, 10), visit("implement", 1, 10, 20),
    visit("gate", 1, 20, 30), visit("parked", 1, 30, 40), visit("close", 1, 40, 50), visit("gate", 1, 50, 60)],
    { state: { state: "MERGED" } });
  const bars = P.chartModel(d).bars;
  assert.deepEqual(bars.map((b) => [b.row, b.phase]),
    [["implement", "implement"], ["gate", "gate"], ["close", "parked"], ["close", "close"], ["close", "gate"]]);
  assert.equal(P.chartModel(d).start, Date.parse(ts(5)));
  assert.equal(bars[0].visits.length, 2);
});

test("SPEC-0672 a real run of the gates after the final checks' park is a Gates bar again", () => {
  const d = doc([visit("close", 1, 0, 10), visit("gate", 1, 10, 20, { state: "TRIAGING" }),
    visit("parked", 1, 20, 30), visit("gate", 1, 30, 40, { state: "GATING" })]);
  assert.deepEqual(P.chartModel(d).bars.map((b) => [b.row, b.phase]),
                   [["close", "close"], ["close", "gate"], ["close", "parked"], ["gate", "gate"]]);
  // with no park between, the triage and the run after it are still two bars
  const next = doc([visit("close", 1, 0, 10), visit("gate", 1, 10, 20, { state: "TRIAGING" }),
    visit("gate", 1, 20, 30, { state: "GATING" })]);
  assert.deepEqual(P.chartModel(next).bars.map((b) => b.row), ["close", "close", "gate"]);
});

// ---- SPEC-0994: stored pictures, metadata and decisions ------------------------------------------

const SHA1 = "a".repeat(64), SHA2 = "b".repeat(64);
const entry = (key, over = {}) => ({ key, title: "entry " + key, severity: "major", metadata: {}, files: [], ...over });

function withKept(findings, attachments) {
  return doc(four(), { flow: { findings }, attachments });
}

test("SPEC-0994: an entry goes on the row with its key; the rest and the decisions are apart", () => {
  const two = [finding("a"), finding("b", { status: "fixed" })];
  const kept = { findings: [entry("b"), entry("zz")], decisions: [{ title: "D", reason: "r", metadata: {}, files: [] }] };
  const plain = P.paneModel(withKept(two)), m = P.paneModel(withKept(two, kept));
  const rows = (x) => x.groups.flatMap((g) => g.rows);
  assert.deepEqual(rows(m).map((r) => [r.key, r.attached && r.attached.title]), [["a", undefined], ["b", "entry b"]]);
  assert.deepEqual(m.other.map((e) => e.key), ["zz"]);
  assert.deepEqual(m.decisions.map((e) => e.title), ["D"]);
  assert.deepEqual([m.total, m.rounds, rows(m).map((r) => r.key), m.groups.map((g) => g.id)],
    [plain.total, plain.rounds, rows(plain).map((r) => r.key), plain.groups.map((g) => g.id)]);
});

test("SPEC-0994: both groups stand without any finding; without attachments the model is as before", () => {
  const m = P.paneModel(withKept([], { findings: [entry("zz")], decisions: [{ title: "D" }] }));
  assert.deepEqual([m.total, m.groups.length, m.other.length, m.decisions.length], [0, 0, 1, 1]);
  for (const kept of [undefined, { error: "ValueError: boom" }]) {
    const n = P.paneModel(withKept([finding("a")], kept));
    assert.deepEqual([n.other, n.decisions], [[], []]);
    assert.equal("attached" in n.groups[0].rows[0], false);
  }
});

test("SPEC-0994: the strip draws thumbnails, a line per key, and HTML as text", () => {
  const d = new Document([]);
  const html = "<img src=x onerror=alert(1)>";
  const box = P.strip(d, { key: "k", metadata: { [html]: [html, "U3"], net: ["VBUS", "GND"] },
    files: [{ sha256: SHA1, caption: html, role: "before" }, { sha256: SHA2, caption: "", role: "proposed" }] });
  const imgs = box.find((e) => e.tag === "img"), links = box.find((e) => e.tag === "a");
  assert.deepEqual(imgs.map((i) => [i.src, i.alt, i.loading]),
    [["/api/attachments/" + SHA1, html, "lazy"], ["/api/attachments/" + SHA2, "proposed", "lazy"]]);
  assert.deepEqual(links.map((a) => [a.href, a.target, a.rel]),
    [["/api/attachments/" + SHA1, "_blank", "noopener"], ["/api/attachments/" + SHA2, "_blank", "noopener"]]);
  assert.deepEqual(box.find((e) => e.tag === "p").map((p) => p.textContent),
    [html + ": " + html + ", U3", "net: VBUS, GND"]);
  assert.equal(d.created.filter((e) => e.tag === "img").length, 2);     // none made from the text
  assert.equal(box.find((e) => e.tag === "figcaption").length, 0);
});

test("SPEC-0994: an image URL is built only from 64 lowercase hex characters", () => {
  const d = new Document([]);
  const bad = ["", "a".repeat(63), "a".repeat(65), "A".repeat(64), "../" + "a".repeat(61),
    SHA1 + "?x", "javascript:alert(1)", undefined];
  const box = P.strip(d, { metadata: {}, files: bad.map((sha256) => ({ sha256, caption: "c" })) }, true);
  assert.equal(box.find((e) => e.tag === "img" || e.tag === "a" || e.tag === "figure").length, 0);
  assert.equal(box.children.length, 0);
});

test("SPEC-0994: the large strip gives each picture its caption and role", () => {
  const box = P.strip(new Document([]), { key: "k", metadata: {},
    files: [{ sha256: SHA1, caption: "<b>Before</b>", role: "before" }, { sha256: SHA2, caption: "", role: "evidence" }] }, true);
  assert.ok(box.classList.contains("is-large"));
  assert.deepEqual(box.find((e) => e.tag === "figcaption").map((c) => c.textContent),
    ["<b>Before</b> · before", "evidence"]);
});

test("SPEC-0994: without a readable flow section every finding entry is in `other`", () => {
  const m = P.paneModel(doc(four(), { flow: { error: "boom" },
    attachments: { findings: [entry("a"), entry("b")], decisions: [{ title: "D" }] } }));
  assert.equal(m.ok, false);
  assert.deepEqual([m.other.map((e) => e.key), m.decisions.map((e) => e.title)], [["a", "b"], ["D"]]);
});

test("SPEC-1002: attached entries stand with the other pictures", () => {
  const entry = { source: "ESC-0001", title: "which one?", metadata: {}, files: [] };
  const d = doc(four());
  d.attachments = { findings: [], decisions: [], attached: [entry] };
  const m = P.paneModel(d);
  assert.deepEqual(m.other, [entry]);
  assert.deepEqual(m.decisions, []);
});

// ---- SPEC-1005: a plain click opens the picture popup --------------------------------------------

const clickOn = (a, more) => {
  const ev = { button: 0, prevented: false, preventDefault() { this.prevented = true; }, ...more };
  (a.listeners.click || []).forEach((fn) => fn(ev));
  return ev;
};

test("SPEC-1005: a plain click opens the entry's valid pictures; other clicks stay the link's", () => {
  const d = new Document([]), opened = [];
  d.defaultView = { nwPicView: { open: (...a) => opened.push(a) } };
  const sha = (c) => c.repeat(64);
  for (const large of [false, true]) {
    opened.length = 0;
    const box = P.strip(d, { key: "k", metadata: {}, files: [{ sha256: sha("a"), caption: "one", role: "before" },
      { sha256: "bad" }, { sha256: sha("b"), role: "evidence" }] }, large);
    const links = box.find((e) => e.tag === "a");
    for (const a of links) {
      assert.deepEqual([a.href, a.target, a.rel], ["/api/attachments/" + (a === links[0] ? sha("a") : sha("b")), "_blank", "noopener"]);
    }
    for (const more of [{ button: 1 }, { button: 2 }, { ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }]) {
      assert.equal(clickOn(links[0], more).prevented, false, JSON.stringify(more));
    }
    assert.equal(opened.length, 0);
    assert.equal(clickOn(links[1]).prevented, true);
    assert.deepEqual(opened, [[d, [{ url: "/api/attachments/" + sha("a"), caption: "one", role: "before" },
      { url: "/api/attachments/" + sha("b"), caption: undefined, role: "evidence" }], 1, links[1]]]);
  }
});

test("SPEC-1005: without picview.js the link behaves as before", () => {
  const d = new Document([]);
  const a = P.strip(d, { key: "k", files: [{ sha256: "a".repeat(64) }] }).find((e) => e.tag === "a")[0];
  assert.equal(clickOn(a).prevented, false);
});
