"use strict";
// SPEC-0790: one idea in full (static/ideas_reader.js), drawn through static/ideas.js.
// Assertions compare text and plain values: printing a fakedom node on failure takes minutes.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { Document, Element, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const IDEAS = require(path.join(STATIC, "ideas.js"));
const R = require(path.join(STATIC, "ideas_reader.js"));
const NOW = Date.parse("2026-12-27T12:00:00");

/* a Log body is taller than the mockup's height when its text is long */
Object.defineProperty(Element.prototype, "scrollHeight", {
  configurable: true,
  get() { return this.tall !== undefined ? this.tall : this.textContent.length > 100 ? 500 : 50; },
  set(v) { this.tall = v; },
});
Element.prototype.select = function () { this.selected = true; };

const SPECS = { "SPEC-0001": { title: "an epic", status: "accepted", kind: "epic" },
                "SPEC-0002": { title: "a feature", status: "done", kind: "feature" },
                "SPEC-0009": { title: "nobody's", status: "draft", kind: "feature" } };
const linked = (id, status, via = "none") => ({ id, status, via });
const full = (id, status, via = "none") => ({ ...linked(id, status, via), title: "title of " + id, outbound: true, exported: false });
const run = (state, more) => ({ id: "IDEA-001-20261227-" + state, state, day: "2026-12-26", reason: "none", resume_to: "none", ...more });
const pad = (n) => "IDEA-" + String(n).padStart(3, "0");

function row(n, more) {
  return { id: pad(n), title: "idea " + n, project: "Meta-Tools", state: "IDEA", epic: "none", kind: "idea",
           tags: [], priority: "none", bucket: "open", spec: "no spec yet", rollup: "none", open_questions: 0,
           clock_open: false, created: "2026-12-20T10:00:00", updated: "2026-12-26T10:00:00", after: "none",
           runs: [], explored: 0, waiting_on: "none", ...more };
}

function detail(r, more) {
  return { ...r, spec: typeof r.spec === "object" ? full(r.spec.id, r.spec.status, r.spec.via) : r.spec,
           built_at: "none", workstream: "none", handed_off: "none", explored_at: "none", folded_into: "none",
           superseded_by: "none", close_reason: "none", summary: "none", open_questions: [], resolved_questions: [],
           log: [], clocked_hours: 0, next: "none", research: "none", extensions: [], prerequisites: "none",
           waited_on_by: [], ...more };
}

const answer = (status, val, headers = {}) => ({ res: { status, headers: { get: (k) => headers[k] ?? null } }, val });
const flush = () => new Promise((resolve) => setImmediate(resolve));
const texts = (list) => list.map((e) => e.textContent);

/* `world`: rows, details by id, the list's rev, and `reply(path)` to answer a detail by hand */
function page(world, envMore) {
  const doc = new Document(["ideas"]);
  const clock = new Clock(NOW);
  const asked = [];
  const w = { rows: [row(1, {})], details: {}, rev: "a", reply: null, listReply: null, visibility: "visible", ...world };
  const env = { location: { hash: "#/ideas" }, now: () => clock.now(), visibility: () => w.visibility,
                setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id), ...envMore };
  const request = async (p, h) => {
    if (p === "/api/ideas") {
      if (w.listReply) return w.listReply();
      return answer(200, { built_at: "2026-12-27T11:00:00", error: "none", restored: false, ideas: w.rows, specs: SPECS,
                           project_slots: { "Meta-Tools": 1 }, projects: [], activity: [], rev: w.rev }, { ETag: w.rev });
    }
    const id = p.slice("/api/ideas/".length);
    asked.push([id, h["If-None-Match"] || null]);
    if (w.reply) return w.reply(id, h);
    const r = w.rows.find((x) => x.id === id);
    const d = w.details[id] || (r && detail(r));
    if (!d) return answer(404, { error: "no such idea" });
    const tag = JSON.stringify(d);
    return h["If-None-Match"] === tag ? answer(304, null) : answer(200, d, { ETag: tag });
  };
  const ctl = IDEAS.createIdeas({ doc, env, request });
  const host = doc.byId.ideas;
  const by = (cls, under = host) => under.find((e) => e.classList.contains(cls));
  const one = (cls, under) => by(cls, under)[0];
  const tags = (tag, under = host) => under.find((e) => e.tag === tag);
  const go = async (h) => { env.location.hash = h; ctl.route(h); await flush(); await flush(); };
  const tick = async (ms = 15000) => { await clock.advance(ms, flush); await flush(); };
  const reader = () => one("reader");
  const body = () => one("idea");
  const press = (key, target) => (doc.listeners.keydown || []).forEach((f) => f({ key, target, preventDefault() {} }));
  /* the side column's sections, by heading */
  const section = (name) => tags("section", one("side")).find((s) => s.children[0].textContent === name);
  const names = () => tags("section", one("side")).map((s) => s.children[0].textContent);
  const facts = () => tags("li", section("Details")).map((li) => [li.children[0].textContent, li.children[2].textContent]);
  const fact = (name) => facts().filter((f) => f[0] === name).map((f) => f[1]).join("|");
  return { w, doc, env, clock, asked, ctl, host, by, one, tags, go, tick, reader, body, press, section, names, facts, fact };
}

async function open(world, id = "IDEA-001", envMore) {
  const p = page(world, envMore);
  await p.go("#/ideas/" + id);
  return p;
}

/* ---- rules ---- */

test("the progress line: the Spec step follows the live run, then the merged spec", () => {
  const spec = (more) => R.steps(detail(row(1, more)), SPECS, NOW)[2].slice(1);
  const over = linked("SPEC-0002", "done");
  const live = (state, more, s = over) => spec({ spec: s, runs: [run(state, more)] });
  assert.deepEqual(live("SPEC_WRITING"), ["being written", "now"]);
  assert.deepEqual(live("SPEC_REVIEW"), ["in review", "now"]);
  for (const state of ["IMPLEMENTING", "GATING", "TRIAGING", "REVIEWING", "DIVERGENCE_TRIAGE", "CLOSING"]) {
    assert.deepEqual(live(state), ["accepted", "done"], state);
    assert.deepEqual(live(state, {}, "SPEC-0007 unmerged"), ["accepted", "done"], state);
    assert.deepEqual(live(state, {}, linked("SPEC-0007", "missing")), ["accepted", "done"], state);
  }
  for (const state of ["PARKED", "WAITING"]) {
    assert.deepEqual(live(state, { resume_to: "SPEC_WRITING" }), ["being written", "now"]);
    assert.deepEqual(live(state, { resume_to: "SPEC_REVIEW" }), ["in review", "now"]);
    assert.deepEqual(live(state, { resume_to: "GATING" }), ["accepted", "done"]);
    assert.deepEqual(live(state, { resume_to: "none" }), ["done", "done"]);
    assert.deepEqual(live(state, { resume_to: "OPENING" }), ["done", "done"]);
  }
  assert.deepEqual(live("QUEUED", {}, "no spec yet"), ["not yet", ""]);
  assert.deepEqual(spec({ spec: over, runs: [run("MERGED")] }), ["done", "now"]);
  assert.deepEqual(spec({ spec: linked("SPEC-0002", "missing") }), ["missing", "now"]);
  assert.deepEqual(spec({ spec: linked("SPEC-0002", "foreign") }), ["status unknown", "now"]);
  assert.deepEqual(spec({ spec: linked("SPEC-0002", "?") }), ["status unknown", "now"]);
  assert.deepEqual(spec({ spec: linked("SPEC-0002", "not recorded") }), ["not recorded", "now"]);
  assert.deepEqual(spec({ spec: "SPEC-0007 unmerged" }), ["not merged yet", ""]);
  assert.deepEqual(spec({}), ["not yet", ""]);
  assert.deepEqual(spec({ bucket: "built" }), ["skipped", ""]);
});

test("the progress line: the other steps and the current one are the mockup's", () => {
  const steps = (more, extra) => R.steps(detail(row(1, more), extra), SPECS, NOW);
  assert.deepEqual(steps({}), [["Captured", "Dec 20", "done"], ["Explored", "not yet", ""], ["Spec", "not yet", ""],
                               ["Queue", "not yet", ""], ["Built", "not yet", ""]]);
  assert.deepEqual(steps({ bucket: "dropped", spec: linked("SPEC-0002", "rejected") }),
                   [["Captured", "Dec 20", "done"], ["Dropped", "Dec 26", "now"]]);
  assert.deepEqual(steps({ explored: 1 })[1], ["Explored", "yes", "done"]);
  assert.deepEqual(steps({}, { log: ["a", "b"] })[1], ["Explored", "2 log entries", "done"]);
  assert.deepEqual(steps({ runs: [run("MERGED"), run("ABANDONED")] })[3], ["Queue", "2 runs", "done"]);
  assert.deepEqual(steps({ runs: [run("DIVERGENCE_TRIAGE")] })[3], ["Queue", "divergence-triage", "now"]);
  const epic = (rollup) => steps({ spec: linked("SPEC-0001", "accepted"), rollup });
  assert.deepEqual(epic({ built: 1, total: 2 })[3], ["Parts", "1 of 2 built", "now"]);
  assert.deepEqual(epic({ built: 2, total: 2 }).slice(3), [["Parts", "2 of 2 built", "done"], ["Built", "not yet", "now"]]);
  assert.deepEqual(epic("none")[3], ["Parts", "none yet", "now"]);
  assert.deepEqual(steps({ bucket: "built" }, { built_at: "2026-12-24T09:00:00" })[4], ["Built", "Dec 24", "done"]);
  assert.deepEqual(steps({ bucket: "built" })[4], ["Built", "date not recorded", "done"]);
  const old = detail(row(1, { bucket: "built" }));
  delete old.built_at;
  assert.deepEqual(R.steps(old, SPECS, NOW)[4], ["Built", "date not recorded", "done"]);
});

test("the action sentence, first match", () => {
  const say = (more) => R.sentence(row(1, more), SPECS);
  const epic = linked("SPEC-0001", "accepted");
  assert.equal(say({ bucket: "built", spec: linked("SPEC-0005", "superseded", "SPEC-0002") }), "Already built as SPEC-0002.");
  assert.equal(say({ bucket: "built", spec: epic }), "Already built as SPEC-0001.");
  assert.equal(say({ spec: epic }), "This is an epic: its parts are queued, not the epic.");
  assert.equal(say({ spec: linked("SPEC-0002", "accepted") }), "It has a spec. Queue SPEC-0002 from the roadmap.");
  assert.equal(say({ spec: linked("SPEC-0005", "superseded", "SPEC-0009") }), "It has a spec. Queue SPEC-0009 from the roadmap.");
  assert.equal(say({ spec: linked("SPEC-0001", "foreign") }), "It has a spec. Queue SPEC-0001 from the roadmap.");
  assert.equal(say({ bucket: "dropped", spec: epic }), "");
  assert.equal(say({ spec: epic, runs: [run("GATING")] }), "");
  assert.equal(say({ bucket: "built" }), "");
  assert.equal(say({ spec: "SPEC-0007 unmerged" }), "");
});

test("org text: blocks, inline parts and which targets become links", () => {
  assert.deepEqual(R.blocks("one\ntwo\n\n** Head\nWhy now:\n- [ ] a\n- [X] b\n  more\n1. first\n#+begin_src\n<x> IDEA-1\n\n y\n#+end_src\n#+begin_quote\nopen"), [
    { k: "p", text: "one two" }, { k: "h3", text: "Head" }, { k: "h3", text: "Why now" },
    { k: "ul", items: [{ n: null, text: "\u2610 a" }, { n: null, text: "\u2611 b more" }] },
    { k: "ol", items: [{ n: "1", text: "first" }] }, { k: "pre", text: "<x> IDEA-1\n\n y" }, { k: "pre", text: "open" }]);
  assert.deepEqual(R.blocks(""), []);
  const kinds = (s) => R.inline(s).map((p) => [p.t, p.href || p.text]);
  assert.deepEqual(kinds("~a~ =b= `c` *dd*").filter((p) => p[1] !== " ").map((p) => p[0]), ["code", "code", "code", "bold"]);
  assert.deepEqual(kinds("[[https://a.example/x][A]] [[http://b.example]] see https://c.example/y."),
                   [["link", "https://a.example/x"], ["text", " "], ["link", "http://b.example"], ["text", " see "],
                    ["link", "https://c.example/y"], ["text", "."]]);
  for (const bad of ["[[javascript:alert(1)][go]]", "[[file:/etc/x][go]]", "[[data:text/html,x][go]]"]) {
    assert.deepEqual(R.inline(bad).map((p) => p.t), ["text"], bad);
    assert.equal(R.inline(bad)[0].text, "go (" + bad.slice(2, bad.indexOf("]")) + ")");
  }
  assert.deepEqual(kinds("[[javascript:alert(1)]] javascript:alert(2)"),
                   [["text", "javascript:alert(1)"], ["text", " javascript:alert(2)"]]);
  assert.deepEqual(kinds("~https://a.example IDEA-1~"), [["code", "https://a.example IDEA-1"]]);
  assert.deepEqual(kinds("IDEA-12, IDEA-001-20261105-aaaa idea-3"), [["id", "IDEA-12"], ["text", ", IDEA-001-20261105-aaaa idea-3"]]);
});

/* ---- the reader ---- */

const LOG = ["[2026-12-01 Tue 09:00]\nfirst entry", "[2026-12-02 Wed 10:30] a note on it\n" + "long ".repeat(40),
             "no stamp here\nlegacy body"];

function rich() {
  const r = row(1, { priority: "A", spec: linked("SPEC-0002", "accepted"), open_questions: 1 });
  return { rows: [r, row(2, { title: "other one", open_questions: 3 })], details: { "IDEA-001": detail(r, {
    summary: "<script>alert(1)</script> <b>x</b> [[https://example.org/][a link]] [[javascript:alert(1)][bad]] IDEA-2 SPEC-0009 SPEC-0002 IDEA-999 JEROME-0099\n\n- [x] done\n\n#+begin_src\nIDEA-2 <i>\n#+end_src",
    open_questions: [{ text: "why?", priority: "A", rationale: "because" }],
    resolved_questions: [{ text: "how?", priority: "none" }], log: LOG, next: "/nw-explore IDEA-001",
    close_reason: "see IDEA-2" }) } };
}

test("the reader's parts in order: names, progress, actions, summary, questions, Log, side", async () => {
  const p = await open(rich());
  assert.ok(p.doc.body.classList.contains("reading"));
  const [bar, idea] = p.reader().children;
  assert.ok(bar.classList.contains("bar"));
  assert.equal(p.one("back").href, "#/ideas");
  assert.deepEqual(idea.children.map((c) => c.classList.toString()), ["names", "", "path", "acts", "cols"]);
  assert.equal(idea.children[1].tag, "h1");
  assert.deepEqual(p.one("cols", idea).children.map((c) => c.classList.toString()), ["text", "talk", "side"]);
  assert.deepEqual(texts(p.tags("h2", idea)), ["Summary", "Questions1 open, 1 answered", "Log3 entries, newest first"]);
  const qs = p.one("qs").children;
  assert.deepEqual(texts(qs), ["Priority A why?because", "how?"]);
  assert.equal(qs[1].classList.contains("ok"), true);
  assert.deepEqual(texts(p.tags("time")), ["no stamp here", "Dec 2, 10:30", "Dec 1, 09:00"]);
  const bodies = p.by("body", p.one("log"));
  assert.equal(bodies[0].textContent, "legacy body");
  assert.match(bodies[1].textContent, /^a note on it long/);
  assert.match(p.section("Suggested next step").textContent, /\/nw-explore IDEA-001/);
  const buttons = texts(p.tags("button", p.reader()));
  assert.deepEqual(buttons, ["Copy link", "Show all of it"]);
});

test("org text on the page: markup is characters, only http(s) is an anchor", async () => {
  const p = await open(rich());
  const summary = p.tags("section", p.one("text"))[0];
  assert.match(summary.textContent, /<script>alert\(1\)<\/script> <b>x<\/b> a link bad \(javascript:alert\(1\)\)/);
  assert.match(summary.textContent, /\u2611 done/);
  assert.equal(p.tags("script").length + p.tags("i", summary).length + p.tags("b", summary).length, 0);
  const out = p.by("out", summary);
  assert.deepEqual(out.map((a) => [a.tag, a.href, a.attrs.target, a.attrs.rel]),
                   [["a", "https://example.org/", "_blank", "noopener noreferrer"]]);
  assert.equal(p.host.find((e) => /javascript:/i.test(e.href || "")).length, 0);
  assert.equal(p.tags("pre", summary)[0].textContent, "IDEA-2 <i>");
});

test("known ids are references with a card on pointer and focus; unknown ids are text", async () => {
  const p = await open(rich(), "IDEA-001", { innerWidth: () => 400, innerHeight: () => 800 });
  const summary = p.one("text");
  const refs = p.by("ref", summary);
  assert.deepEqual(refs.map((e) => [e.tag, e.textContent, e.href || null, e.attrs.tabindex || null]), [
    ["a", "IDEA-2", "#/ideas/IDEA-002", null], ["span", "SPEC-0009", null, "0"],
    ["a", "SPEC-0002", "#/ideas/IDEA-001", null]]);
  const card = p.one("pop");
  assert.ok(card.classList.contains("hidden"));
  p.doc.layout = () => ({ left: 390, top: 100, bottom: 120 });
  card.offsetWidth = 300;
  refs[0].fire("mouseenter");
  assert.equal(card.classList.contains("hidden"), false);
  assert.equal(card.textContent, "Meta-Tools IDEA-002 / no spec yetother oneNew, 3 open questions");
  assert.deepEqual([card.style.left, card.style.top], ["88px", "126px"]);
  refs[0].fire("mouseleave");
  assert.ok(card.classList.contains("hidden"));
  refs[1].fire("focus");
  assert.equal(card.textContent, "SPEC-0009nobody'sSpec, draft");
  refs[1].fire("blur");
  assert.ok(card.classList.contains("hidden"));
  refs[0].fire("focus");
  p.reader().fire("scroll");
  assert.ok(card.classList.contains("hidden"));
  refs[0].fire("focus");
  await p.go("#/ideas/IDEA-002");
  assert.ok(card.classList.contains("hidden"));
});

test("a foreign link is never matched by spec id", async () => {
  const foreign = row(2, { spec: linked("SPEC-0001", "foreign"), epic: "SPEC-0001", rollup: { built: 0, total: 1 } });
  const me = row(1, { spec: linked("SPEC-0001", "accepted"), rollup: { built: 0, total: 1 } });
  const kid = row(3, { epic: "SPEC-0001" });
  const p = await open({ rows: [foreign, me, kid], details: { "IDEA-003": detail(kid) } });
  assert.deepEqual(texts(p.by("n", p.section("Parts"))), ["idea 3"]);
  await p.go("#/ideas/IDEA-003");
  assert.equal(p.one("link", p.section("Epic")).href, "#/ideas/IDEA-001");
  await p.go("#/ideas/IDEA-002");
  assert.equal(p.tags("li", p.section("Parts")).length, 0);
  assert.equal(R.reference(IDEAS.model({ ideas: [foreign], specs: SPECS }), "SPEC-0001").owner, null);
});

test("the side column: every section, the runs as links, and none left empty", async () => {
  const epic = row(2, { title: "the epic", spec: linked("SPEC-0001", "accepted"), rollup: { built: 1, total: 4 } });
  const kids = Array.from({ length: 10 }, (_, k) => row(10 + k, { epic: "SPEC-0001" }));
  kids[9].spec = linked("SPEC-0002", "done");
  const me = row(1, { epic: "SPEC-0001", runs: [run("IMPLEMENTING"), run("HANDED_OFF", { day: "not recorded" })] });
  const p = await open({ rows: [me, epic, ...kids], details: { "IDEA-001": detail(me, {
    prerequisites: [{ ref: "IDEA-002", ref_kind: "idea", project: "Meta-Tools" },
      { ref: "SPEC-0009", ref_kind: "spec", project: "Meta-Tools" }, { ref: "IDEA-888", ref_kind: "idea", project: "not recorded" }],
    waited_on_by: [{ id: "IDEA-010", title: "x" }], close_reason: "too big", folded_into: "IDEA-002", superseded_by: "IDEA-010" }) } });
  assert.deepEqual(p.names(), ["Epic", "Waits for", "Holds back", "Queue runs", "Closed", "Details"]);
  assert.equal(p.one("link", p.section("Epic")).textContent, "the epicIDEA-002 / SPEC-0001, epic, 1 of 4 built");
  assert.equal(p.tags("i", p.section("Epic"))[0].style.width, "25%");
  assert.deepEqual(texts(p.tags("li", p.section("Waits for"))),
                   ["the epicIDEA-002 / SPEC-0001, epic, 1 of 4 built", "nobody'sSPEC-0009, draft", "IDEA-888 not found"]);
  assert.match(p.section("Holds back").textContent, /idea 10IDEA-010/);
  assert.deepEqual(texts(p.tags("li", p.section("Queue runs"))),
                   ["Dec 26 implementing, IDEA-001-20261227-IMPLEMENTING", "IDEA-001-20261227-HANDED_OFF not recorded, handed-off"]);
  assert.deepEqual(p.tags("a", p.section("Queue runs")).map((a) => a.href),
                   ["#/c/IDEA-001-20261227-IMPLEMENTING", "#/c/IDEA-001-20261227-HANDED_OFF"]);
  assert.equal(p.tags("button", p.section("Queue runs")).length, 0);
  assert.equal(p.section("Closed").textContent, "Closedtoo bigFolded into IDEA-002Superseded by IDEA-010");
  assert.equal(p.fact("Epic") + p.fact("Waits for"), "");
  await p.go("#/ideas/IDEA-002");
  assert.deepEqual(p.names(), ["Parts", "Details"]);
  const parts = p.section("Parts");
  assert.match(parts.textContent, /1 of 4 specs built, and 9 ideas with no spec yet/);   // idea 1 is in flight
  assert.equal(p.tags("li", parts).length, 8);
  assert.match(parts.textContent, /and 3 moreOn the roadmap: SPEC-0001$/);
});

test("an epic that no idea holds is its spec id and title", async () => {
  const p = await open({ rows: [row(1, { epic: "SPEC-0009" })] });
  assert.equal(p.one("link", p.section("Epic")).textContent, "nobody'sSPEC-0009, draft");
});

test("Details: every row, with present, none and unknown values", async () => {
  const r = row(1, { priority: "B", kind: "bug", tags: ["ui", "web"], clock_open: true, explored: 2,
                     spec: linked("SPEC-0005", "superseded", "SPEC-0002") });
  const p = await open({ rows: [r], details: { "IDEA-001": detail(r, {
    clocked_hours: 2.5, workstream: "web", handed_off: "PR-9", explored_at: "[2026-11-04 Wed 10:00]",
    folded_into: "IDEA-002", superseded_by: "IDEA-003", close_reason: "no", research: { root: "/r =x= *yy*", source: "cfg", note: "none" },
    extensions: { "Meta-Tools": { TICKET: "T-7", OWNER: "b" }, other: { K: "v" } } }) } });
  assert.deepEqual(p.facts(), [["Epic", "none"], ["Kind", "bug"], ["Priority", "B"], ["Tags", "ui, web"],
    ["Bucket", "open"], ["State", "IDEA"], ["Created", "Dec 20"], ["Last change", "Dec 26"], ["Time logged", "2.5 h"],
    ["Open clock", "yes"], ["Workstream", "web"], ["Handed off", "PR-9"], ["Explored", "2\u00d7 (latest [2026-11-04 Wed 10:00])"],
    ["Folded into", "IDEA-002"], ["Superseded by", "IDEA-003"], ["Close reason", "no"], ["Research", "/r =x= *yy* (cfg)"],
    ["Extensions", "Meta-Tools: TICKET T-7, OWNER b"], ["Extensions", "other: K v"], ["Spec status", "superseded"],
    ["Spec title", "title of SPEC-0005"], ["Outbound", "yes"], ["Exported", "no"],
    ["Spec", "SPEC-0005, superseded by SPEC-0002"], ["Queue runs", "none"], ["Waits for", "nothing"]]);

  const bare = row(1, {});
  const q = await open({ rows: [bare], details: { "IDEA-001": detail(bare, { research: { root: "none", source: "none", note: "no checkout" } }) } });
  assert.deepEqual(["Priority", "Tags", "Time logged", "Open clock", "Workstream", "Explored", "Research", "Extensions",
                    "Spec status", "Spec title", "Outbound", "Exported", "Spec"].map((k) => q.fact(k)),
                   ["none", "none", "none", "no", "none", "none", "no checkout", "none", "none", "none", "none", "none", ""]);

  const gone = row(1, { state: "not recorded", created: "not recorded", updated: "unknown", epic: "not recorded",
                        spec: linked("SPEC-0002", "?"), after: "not recorded" });
  const d = detail(gone, { prerequisites: "not recorded" });
  d.spec.title = "not recorded";
  delete d.workstream;
  const u = await open({ rows: [gone], details: { "IDEA-001": d } });
  assert.deepEqual(["State", "Created", "Last change", "Epic", "Waits for", "Workstream", "Spec status", "Spec title"].map((k) => u.fact(k)),
                   Array(8).fill("not recorded"));
  const c = await open({ rows: [row(1, { epic: "conflict" })] });
  assert.equal(c.fact("Epic"), "conflicting");
});

test("the spec's status is in Details for a dropped idea and during a live run", async () => {
  const dropped = row(1, { bucket: "dropped", spec: linked("SPEC-0002", "rejected") });
  const live = row(2, { spec: linked("SPEC-0002", "done"), runs: [run("SPEC_WRITING")] });
  const p = await open({ rows: [dropped, live] });
  assert.equal(p.fact("Spec status"), "rejected");
  await p.go("#/ideas/IDEA-002");
  assert.equal(p.fact("Spec status"), "done");
  assert.equal(p.one("why"), undefined);
});

test("an empty Summary, Log and question list are said in words; findings are rows", async () => {
  const p = await open({});
  assert.match(p.one("text").textContent, /SummaryNobody has written a summary\. The title is all there is\./);
  assert.deepEqual(texts(p.tags("h2", p.one("talk"))), ["Questionsnone", "Logempty"]);
  const r = row(1, { title: "fug:x [SPEC-0007] review follow-ups (1 finding)",
                     origin: "review-leftover SPEC-0007-20261201-abcd" });
  const f = await open({ rows: [r], details: { "IDEA-001": detail(r, {
    summary: "Left over:\n- [ ] a:b major code_reviewer/2: Loses data \u2014 on restart" }) } });
  assert.equal(f.tags("h2", f.one("text"))[0].textContent, "Findings");
  const found = f.one("find-row");
  assert.equal(found.tag, "details");
  assert.equal(found.children[0].textContent, "majorLoses data");
  assert.equal(found.children[1].textContent, "on restartFound by code reviewer");
  found.open = true;
  found.fire("toggle");
  f.w.rev = "b";
  await f.tick();
  assert.equal(f.one("find-row").open, true);
});

test("long Log entries fold, and a redraw keeps the folds, the scroll and the focus", async () => {
  const p = await open(rich());
  const long = () => p.by("body", p.one("log"))[1];
  const more = () => p.one("more", p.one("log"));
  assert.ok(long().classList.contains("clip"));
  assert.equal(p.by("clip").length, 1);
  more().click();
  assert.equal(long().classList.contains("clip"), false);
  assert.equal(more().textContent, "Show less");
  more().focus();
  p.reader().scrollTop = 250;
  p.w.rev = "b";
  p.w.details["IDEA-001"] = { ...p.w.details["IDEA-001"], log: [...LOG, "[2026-12-03 Thu 08:00]\nnewest"] };
  await p.tick();
  assert.equal(p.tags("time").length, 4);
  assert.equal(long().textContent.length > 100, false);             // the new entry moved it down
  assert.equal(p.by("clip").length, 0);
  assert.ok(p.doc.activeElement === more());
  assert.equal(more().textContent, "Show less");
  assert.equal(p.reader().scrollTop, 250);
  more().click();
  assert.equal(p.by("clip").length, 1);
  more().click();
  await p.go("#/ideas/IDEA-002");
  assert.equal(p.reader().scrollTop, 0);
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.by("clip").length, 1);                             // folded again when reopened
});

/* ---- requests ---- */

test("the detail is asked on open and on a new rev, with the last tag of that idea", async () => {
  const p = await open({ rows: [row(1, {}), row(2, {})] });
  assert.deepEqual(p.asked, [["IDEA-001", null]]);
  p.w.listReply = () => answer(304, null);
  await p.tick();
  p.w.listReply = null;
  await p.tick();                                                    // a 200 with the same rev
  assert.equal(p.asked.length, 1);
  p.w.rev = "b";
  await p.tick();
  assert.equal(p.asked.length, 2);
  assert.equal(p.asked[1][1], JSON.stringify(detail(row(1, {}))));
  await p.go("#/ideas/IDEA-002");
  await p.go("#/ideas/IDEA-1");                                      // by number
  assert.deepEqual(p.asked.slice(2).map((a) => [a[0], !!a[1]]), [["IDEA-002", false], ["IDEA-001", true]]);
  assert.equal(p.body().children.length > 2, true);                  // a 304 draws the kept one
});

test("a 304 detail after a new rev still shows another idea's new title and state", async () => {
  const me = row(1, { epic: "SPEC-0001" });
  const epic = row(2, { title: "old name", spec: linked("SPEC-0001", "accepted"), rollup: { built: 0, total: 2 } });
  const p = await open({ rows: [me, epic] });
  p.one("link", p.section("Epic")).focus();
  p.w.rows = [me, { ...epic, title: "new name", rollup: { built: 1, total: 2 } }];
  p.w.rev = "b";
  await p.tick();
  assert.match(p.section("Epic").textContent, /new name.*1 of 2 built/);
  assert.ok(p.asked.at(-1)[1]);
  assert.ok(p.doc.activeElement === p.one("link", p.section("Epic")));
});

test("nothing is asked while the view is closed or the page hidden", async () => {
  const p = await open({});
  await p.go("#/");
  p.w.rev = "b";
  await p.tick();
  assert.equal(p.asked.length, 1);
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.asked.length, 3);                                   // opened, and the new rev
  p.w.visibility = "hidden";
  p.ctl.visibility(true);
  p.w.rev = "c";
  await p.tick();
  assert.equal(p.asked.length, 3);
  p.w.visibility = "visible";
  p.ctl.visibility(false);
  await p.tick(0);
  assert.equal(p.asked.length, 4);
});

test("a late answer for another idea is dropped", async () => {
  const held = [];
  const p = page({ rows: [row(1, {}), row(2, {})], reply: (id) => new Promise((resolve) => held.push([id, resolve])) });
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.body().children.at(-1).textContent, "loading");
  assert.equal(p.tags("h1", p.body())[0].textContent, "idea 1");      // the header is the list row
  await p.go("#/ideas/IDEA-002");
  held[0][1](answer(200, detail(row(1, {}), { summary: "of the first" })));
  await flush();
  assert.equal(p.body().children.at(-1).textContent, "loading");
  held[1][1](answer(200, detail(row(2, {}), { summary: "of the second" })));
  await flush();
  assert.match(p.body().textContent, /of the second/);
  assert.doesNotMatch(p.body().textContent, /of the first/);
});

test("a new rev while an answer is pending asks once more", async () => {
  const held = [];
  const p = page({ reply: () => new Promise((resolve) => held.push(resolve)) });
  await p.go("#/ideas/IDEA-001");
  p.w.rev = "b";
  await p.tick();
  assert.equal(held.length, 1);
  held[0](answer(200, detail(row(1, {}))));
  await flush();
  assert.equal(held.length, 2);
});

test("503 is retried after Retry-After; a failure is said and asked again with the next list", async () => {
  const replies = [answer(503, { loading: true }, { "Retry-After": "2" }), answer(500, { error: "boom" }),
                   answer(200, detail(row(1, {}), { summary: "here" }), { ETag: "t" }), answer(500, null)];
  const p = page({ reply: () => replies.shift() });
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.body().children.at(-1).textContent, "loading");
  await p.tick(1999);
  assert.equal(p.asked.length, 1);
  await p.tick(1);
  assert.equal(p.one("problem").textContent, "Can't load this idea: boom");
  p.w.listReply = () => answer(304, null);
  await p.tick();
  assert.equal(p.one("problem"), undefined);
  assert.match(p.body().textContent, /here/);
  p.w.listReply = null;
  p.w.rev = "b";
  await p.tick();
  assert.equal(p.one("problem").textContent, "Can't load this idea: 500");
  assert.match(p.body().textContent, /here/);                        // what was shown stays
});

test("a request that throws is said, and a retry waiting when the page hides is asked later", async () => {
  let n = 0;
  const p = page({ reply: () => {
    n += 1;
    if (n === 1) throw new Error("offline");
    return n === 2 ? answer(503, { error: "busy" }, { "Retry-After": "60" }) : answer(200, detail(row(1, {})));
  } });
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.one("problem").textContent, "Can't load this idea: no answer");
  p.w.listReply = () => answer(304, null);
  await p.tick();
  assert.equal(p.one("problem").textContent, "Can't load this idea: busy");
  p.w.visibility = "hidden";
  p.ctl.visibility(true);
  await p.tick(90000);
  assert.equal(n, 2);
  p.w.visibility = "visible";
  p.ctl.visibility(false);
  await p.tick(0);
  assert.equal(n, 3);
  assert.equal(p.one("problem"), undefined);
});

test("404 and an address that is no idea id say not found, under the back bar", async () => {
  const p = await open({}, "IDEA-777");
  assert.deepEqual(p.asked, [["IDEA-777", null]]);
  assert.equal(p.body().textContent, "IDEA-777 was not found");
  assert.ok(p.one("back"));
  assert.ok(p.doc.body.classList.contains("reading"));
  await p.go("#/ideas/nonsense");
  assert.equal(p.body().textContent, "nonsense was not found");
  assert.equal(p.asked.length, 1);                                   // no request for it
  const q = await open({ reply: () => answer(404, {}) });
  assert.equal(q.body().textContent, "IDEA-001 was not found");
});

/* ---- actions and keys ---- */

test("Copy link: the clipboard, a refused write, and no clipboard", async () => {
  const written = [];
  const href = "http://h/#/ideas/IDEA-001";
  const p = await open({}, "IDEA-001", { copy: async (t) => { written.push(t); } });
  p.env.location.href = href;
  p.one("plain").click();
  await flush();
  assert.deepEqual(written, [href]);
  assert.equal(p.one("plain").textContent, "Copied");
  assert.equal(p.one("address"), undefined);
  for (const copy of [() => Promise.reject(new Error("denied")), () => false, () => { throw new Error("x"); }, undefined]) {
    const q = await open({}, "IDEA-001", { copy });
    q.env.location.href = href;
    q.one("plain").click();
    await flush();
    const field = q.one("address");
    assert.deepEqual([field.value, field.attrs.readonly, field.selected], [href, "", true]);
    assert.ok(q.doc.activeElement === field);
    assert.equal(q.one("plain").textContent, "Copy link");
  }
});

test("Escape leaves a field, else it goes back to the list", async () => {
  const p = await open({});
  let blurred = 0;
  const field = { tag: "input", getAttribute: () => "search", blur: () => { blurred += 1; } };
  p.press("Escape", field);
  assert.deepEqual([blurred, p.env.location.hash], [1, "#/ideas/IDEA-001"]);
  p.press("Escape", { tag: "input", getAttribute: () => "checkbox" });
  assert.equal(p.env.location.hash, "#/ideas");
  assert.equal(p.one("idea"), undefined);
  assert.ok(p.one("over"));
  assert.equal(p.doc.body.classList.contains("reading"), false);
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/ideas");
  await p.go("#/ideas/nonsense");
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/ideas");
  await p.go("#/");
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/");
});

test("an idea of each bucket shows every fact of the terminal's detail pane", async () => {
  for (const bucket of ["open", "in-flight", "built", "dropped"]) {
    const r = row(1, { bucket, state: "STATE-X", spec: linked("SPEC-0002", "in-progress"), rollup: { built: 1, total: 3 },
                       priority: "C", explored: 1, runs: [run("MERGED")] });
    const p = await open({ rows: [r], details: { "IDEA-001": detail(r, {
      summary: "the summary", open_questions: [{ text: "open one", priority: "B" }], resolved_questions: [{ text: "closed one", priority: "none" }],
      log: ["[2026-12-01 Tue 09:00]\nlogged"], clocked_hours: 1.5, next: "/the-next", workstream: "ws", folded_into: "IDEA-044",
      superseded_by: "IDEA-045", close_reason: "because", research: { root: "/res", source: "src", note: "none" } }) } });
    const seen = p.body().textContent;
    for (const value of ["idea 1", "IDEA-001", "STATE-X", bucket, "SPEC-0002", "in-progress", "title of SPEC-0002", "Outboundyes",
                         "Exportedno", "1 of 3 specs built", "Meta-Tools", "idea", "Priority C", "ws", "1\u00d7", "IDEA-044", "IDEA-045",
                         "because", "/res (src)", "the summary", "Priority B open one", "closed one", "logged", "1.5 h",
                         "Dec 26 merged, IDEA-001-20261227-MERGED"])
      assert.equal(seen.replace(/(Outbound|Exported) /g, "$1").includes(value), true, bucket + ": " + value);
    assert.equal(seen.includes("/the-next"), bucket === "open" || bucket === "in-flight", bucket);
    const why = p.one("why");
    assert.equal(why ? why.textContent : "", bucket === "built" ? "Already built as SPEC-0002."
      : bucket === "dropped" ? "" : "It has a spec. Queue SPEC-0002 from the roadmap.", bucket);
  }
});

test("the card goes above a reference near the bottom; a late copy answer says nothing", async () => {
  let settle;
  const p = await open(rich(), "IDEA-001", { innerHeight: () => 200, copy: () => new Promise((resolve) => { settle = resolve; }) });
  const card = p.one("pop");
  p.doc.layout = () => ({ left: 0, top: 180, bottom: 195 });
  card.offsetHeight = 100;
  p.by("ref", p.one("text"))[0].fire("mouseenter");
  assert.deepEqual([card.style.left, card.style.top], ["8px", "74px"]);
  p.one("plain").click();
  await p.go("#/ideas/IDEA-002");
  settle();
  await flush();
  assert.equal(p.one("plain").textContent, "Copy link");
});

test("a detail the list does not have yet is drawn without names, and Back returns to the overview", async () => {
  const p = await open({ reply: () => answer(200, detail(row(9, {}), { summary: "newer than the list" })) }, "IDEA-009");
  assert.equal(p.tags("h1", p.body()).length, 0);
  assert.match(p.body().textContent, /newer than the list/);
  await p.go("#/ideas");                                             // what the browser's Back does
  assert.ok(p.one("over"));
  assert.equal(p.one("idea"), undefined);
});

test("a phone keeps the list's words until the list is there", async () => {
  const p = page({ listReply: () => answer(503, { error: "boom" }) });
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.doc.body.classList.contains("reading"), false);
  assert.equal(p.one("empty").textContent, "Can't load the ideas: boom");
});

test("an answer that is no idea is a failure; an idea that goes away says not found", async () => {
  let n = 0;
  const p = page({ reply: () => {
    n += 1;
    return n === 1 ? answer(200, { nonsense: true }) : n === 2 ? answer(200, detail(row(1, {}), { summary: "here" }))
      : answer(404, {});
  } });
  await p.go("#/ideas/IDEA-001");
  assert.equal(p.one("problem").textContent, "Can't load this idea: 200");
  p.w.rev = "b";
  await p.tick();
  assert.match(p.body().textContent, /here/);
  p.w.rows = [];
  p.w.rev = "c";
  await p.tick();
  assert.equal(p.body().textContent, "IDEA-001 was not found");
});

test("SPEC-0861: a wait for an unlisted idea links to its page, not \"not found\"", async () => {
  const p = await open({ rows: [row(1, {})], details: { "IDEA-001": detail(row(1, {}), { prerequisites: [
    { ref: "IDEA-002", ref_kind: "idea", project: "Meta-Tools", hidden: true }] }) } });
  const waits = p.tags("li", p.section("Waits for"));
  assert.deepEqual(texts(waits), ["IDEA-002 idea, not listed"]);
  assert.deepEqual(p.by("ref", waits[0]).map((a) => a.href), ["#/ideas/IDEA-002"]);
});

test("a wait is read by its kind and its project", async () => {
  const other = row(2, { title: "this repo's idea", spec: linked("SPEC-0002", "done") });
  const p = await open({ rows: [row(1, {}), other], details: { "IDEA-001": detail(row(1, {}), { prerequisites: [
    { ref: "IDEA-002-20261227-abcd", ref_kind: "campaign", project: "jerome" },
    { ref: "gone-run", ref_kind: "campaign", project: "not recorded" },
    { ref: "SPEC-0002", ref_kind: "spec", project: "jerome" },
    { ref: "SPEC-0009", ref_kind: "spec", project: "not recorded" },
    { ref: "SPEC-0002", ref_kind: "spec", project: "Meta-Tools" },
    { ref: "SPEC-0009", ref_kind: "spec", project: "Meta-Tools" },
    { ref: "JEROME-0007", ref_kind: "spec", project: "jerome" }] }) } });
  const waits = p.tags("li", p.section("Waits for"));
  assert.deepEqual(texts(waits), ["IDEA-002-20261227-abcd queue run, jerome", "gone-run not found", "SPEC-0002 spec, jerome",
    "SPEC-0009 not found", "a featureSPEC-0002, done", "nobody'sSPEC-0009, draft", "JEROME-0007 not found"]);
  assert.deepEqual(waits.map((li) => p.by("link", li).map((a) => a.href || null)),
                   [[], [], [], [], ["#/ideas/IDEA-002"], [null], []]);
});

test("org markers need a non-space just inside, and a URL may end in a paired bracket", () => {
  for (const plain of ["x = 1, y = 2", "a == b or c == d", "edit *.py and *.js files", "run ` x ` now", "2 * 3 * 4", "=a = b"])
    assert.deepEqual(R.inline(plain), [{ t: "text", text: plain }], plain);
  assert.deepEqual(R.inline("=a = b= *c d*").map((p) => p.t), ["code", "text", "bold"]);
  const url = (s) => R.inline(s).map((p) => p.href || p.text);
  assert.deepEqual(url("https://a.example/Foo_(bar)"), ["https://a.example/Foo_(bar)"]);
  assert.deepEqual(url("(see https://a.example/Foo_(bar))."), ["(see ", "https://a.example/Foo_(bar)", ")."]);
  assert.deepEqual(url("(https://a.example/x.) IDEA-3"), ["(", "https://a.example/x", ".) ", "IDEA-3"]);
});

test("every side-column entry has the card", async () => {
  const epic = row(2, { title: "the epic", spec: linked("SPEC-0001", "accepted"), rollup: { built: 0, total: 1 } });
  const me = row(1, { epic: "SPEC-0001" });
  const p = await open({ rows: [me, epic, row(3, {})], details: { "IDEA-001": detail(me, {
    prerequisites: [{ ref: "IDEA-003", ref_kind: "idea" }], waited_on_by: [{ id: "IDEA-003", title: "x" }] }) } });
  const card = p.one("pop");
  const shows = (name, words) => {
    const entry = p.one("link", p.section(name));
    for (const [on, off] of [["mouseenter", "mouseleave"], ["focus", "blur"]]) {
      entry.fire(on);
      assert.equal(card.classList.contains("hidden"), false, name + " " + on);
      assert.match(card.textContent, words);
      entry.fire(off);
      assert.equal(card.classList.contains("hidden"), true, name + " " + off);
    }
  };
  shows("Epic", /the epic/);
  shows("Waits for", /idea 3/);
  shows("Holds back", /idea 3/);
  await p.go("#/ideas/IDEA-002");
  shows("Parts", /idea 1/);
});

test("the scroll that a focus causes keeps the card; a later scroll hides it", async () => {
  const p = await open(rich());
  const card = p.one("pop");
  const ref = p.by("ref", p.one("text"))[0];
  let top = 900;
  p.doc.layout = () => ({ left: 0, top, bottom: top + 20 });
  ref.focus();
  ref.fire("focus");
  top = 100;
  p.reader().fire("scroll");
  assert.deepEqual([card.classList.contains("hidden"), card.style.top], [false, "126px"]);
  await p.tick(100);
  p.reader().fire("scroll");
  assert.equal(card.classList.contains("hidden"), true);
  ref.fire("mouseenter");                                            // a pointer's card goes at once
  p.reader().fire("scroll");
  assert.equal(card.classList.contains("hidden"), true);
});

test("a waiting retry ends with its idea or its view, and an answer after closing is dropped", async () => {
  for (const leave of ["#/ideas/IDEA-002", "#/"]) {
    const p = await open({ rows: [row(1, {}), row(2, {})], reply: (id) => id === "IDEA-001"
      ? answer(503, {}, { "Retry-After": "2" }) : answer(200, detail(row(2, {}))) });
    await p.go(leave);
    const asked = p.asked.length;
    await p.tick(5000);
    assert.equal(p.asked.length, asked, leave);
    assert.equal(p.clock.armed.filter((t) => t.ms === 2000).length, 0, leave);
  }
  let settle;
  const q = await open({ reply: () => new Promise((resolve) => { settle = resolve; }) });
  await q.go("#/");
  const before = q.host.dump();
  settle(answer(200, detail(row(1, {}), { summary: "too late" })));
  await flush();
  assert.equal(q.host.dump(), before);
  assert.doesNotMatch(q.host.textContent, /too late/);
});

test("time logged has the terminal's two decimals", () => {
  const time = (clocked_hours) => R.details(detail(row(1, {}), { clocked_hours }), {}, NOW).find((r) => r[0] === "Time logged")[1];
  assert.deepEqual([1.2833, 2.5, 3, 0].map(time), ["1.28 h", "2.5 h", "3 h", "none"]);
});

/* ---- SPEC-0796: the part line and the pictures ---- */

const picture = (title) => ({ type: "design change", title, parts: [{ name: "a", mark: "new" }, { name: "b" }, { name: "c" }],
                              links: [["a", "b", "calls"]] });
const pictured = (pictures, more) => ({ source: "spec", stage: "planned", part: "Dashboard", pictures, ...more });
const withPicture = (pic, more) => ({ details: { "IDEA-001": detail(row(1, {}), { summary: "words", picture: pic, ...more }) } });
const classes = (e) => e.children.filter((c) => c.nodeType === 1).map((c) => c.tag + "." + c.classList);

test("an open idea: the part line under the title, the picture above the summary, its stage stamped", async () => {
  const stamps = { sketch: "Sketch, before the spec", planned: "As planned", built: "As built" };
  for (const [stage, words] of Object.entries(stamps)) {
    const p = await open(withPicture(pictured([picture("The page draws it")], { stage })));
    const kids = classes(p.body()), at = kids.indexOf("p.where");
    assert.deepEqual([kids[at - 1], kids[at + 1]], ["h1.", "ul.path"]);
    assert.equal(p.one("where").textContent, "Part of Dashboard");
    assert.equal(p.one("where").all().length, 0);                  /* plain text */
    assert.deepEqual(classes(p.one("text")), ["section.pics", "section."]);
    assert.equal(p.tags("figcaption")[0].textContent, "The page draws itChange to the design. " + words + ".");
    assert.equal(p.tags("details", p.one("text")).length, 0);
  }
});

test("two pictures: the second is a closed fold that stays open across a redraw", async () => {
  const p = await open(withPicture(pictured([picture("first"), picture("second")])));
  const fold = () => p.one("second");
  assert.equal(fold().children[0].textContent, "Also: second Change to the design");
  assert.ok(!fold().open);
  fold().open = true;
  fold().fire("toggle");
  const summary = fold().children[0];
  summary.focus();
  p.w.details["IDEA-001"] = { ...p.w.details["IDEA-001"], summary: "other words" };
  p.w.rev = "b";
  await p.tick();
  assert.ok(fold().children[0] !== summary, "drawn again");
  assert.ok(fold().open);
  assert.ok(p.doc.activeElement === fold().children[0]);
});

test("`pictures: []` draws only the part line; no `picture` draws neither and nothing empty", async () => {
  const only = await open(withPicture(pictured([])));
  assert.equal(only.one("where").textContent, "Part of Dashboard");
  assert.equal(only.by("pics").length, 0);
  assert.deepEqual(classes(only.one("text")), ["section."]);
  const none = await open({ details: { "IDEA-001": detail(row(1, {}), { summary: "words" }) } });
  assert.equal(none.by("pics").length, 0);
  assert.equal(none.by("where").length, 0);
  assert.deepEqual(classes(none.one("text")), ["section."]);
  assert.deepEqual(classes(only.body()).filter((c) => c !== "p.where"), classes(none.body()));
});

test("the arrows are drawn once the idea is on the page, and again on resize", async () => {
  const heard = {};
  Object.defineProperty(Element.prototype, "offsetWidth", {
    configurable: true, get() { return this.classList.contains("g") ? this.doc.wide || 0 : 0; } });
  try {
    const p = page(withPicture(pictured([picture("first")])), { listen: (type, fn) => { heard[type] = fn; } });
    p.doc.wide = 600;
    await p.go("#/ideas");
    heard.resize();                                                /* no idea was opened yet */
    await p.go("#/ideas/IDEA-001");
    assert.deepEqual([p.tags("svg").length, texts(p.by("lb")).join()], [1, "calls"]);
    heard.resize();
    assert.deepEqual([p.tags("svg").length, p.by("lb").length], [1, 1]);
    await p.go("#/ideas");
    heard.resize();
    assert.equal(p.tags("svg").length, 0);
  } finally {
    delete Element.prototype.offsetWidth;
  }
});

/* SPEC-0800: the part line and "See it on the map" */
async function onMap(picture, maps) {
  const r = row(1, {});
  const p = page({ details: { [r.id]: detail(r, { picture: { source: "spec", stage: "built", ...picture } }) },
                   listReply: () => answer(200, { built_at: "2026-12-27T11:00:00", error: "none", restored: false,
                     ideas: [r], specs: {}, project_slots: {}, projects: [], activity: [], rev: "a", maps }, { ETag: "a" }) });
  await p.go("#/ideas/IDEA-001");
  return { where: p.one("where"), links: p.tags("a", p.one("where")).map((a) => a.href),
           see: p.by("see").map((a) => [a.textContent, a.href]), p };
}
const shape = (inside, title) => ({ type: "design change", title: title || inside, inside,
                                     parts: [{ name: "A", mark: "new" }, { name: "B" }], links: [["A", "B"]] });
const MAPS = { "Meta-Tools": { title: "m", parts: ["Dashboard", "Run wrapper"] } };
const M = "#/ideas/map/Meta-Tools";

test("the part line links to the map only when the project's map has the part", async () => {
  const linked_ = await onMap({ part: "Run wrapper", picture: "none" }, MAPS);
  assert.deepEqual(linked_.links, [M + "/Run%20wrapper"]);
  assert.equal(linked_.where.textContent, "Part of Run wrapper");
  for (const maps of [undefined, {}, { jerome: MAPS["Meta-Tools"] }]) {
    const plain = await onMap({ part: "Run wrapper", pictures: [shape("system")] }, maps);
    assert.deepEqual([plain.links, plain.see, plain.where.textContent], [[], [], "Part of Run wrapper"]);
  }
  assert.deepEqual((await onMap({ part: "Elsewhere", picture: "none" }, MAPS)).links, []);
});

test("See it on the map: the system, inside a part, never another name or another type", async () => {
  const two = await onMap({ part: "Dashboard", pictures: [shape("system"), shape("Run wrapper")] }, MAPS);
  assert.deepEqual(two.see, [["See it on the map", M], ["See it on the map", M + "/Run%20wrapper/inside"]]);
  assert.deepEqual((await onMap({ part: "Dashboard", pictures: [shape("Unknown")] }, MAPS)).see, []);
  const order = { type: "order of events", title: "o", inside: "system", actors: ["x", "y"], steps: [] };
  assert.deepEqual((await onMap({ part: "Dashboard", pictures: [order] }, MAPS)).see, []);
});

/* ---- stored pictures and decisions (SPEC-1000) ---- */

const SHA = "a".repeat(64);
const pic = (sha256, more) => ({ sha256, caption: "Before the fix", role: "before", ...more });
const finding = (more) => ({ key: "k", title: "Wrong net", severity: "must_fix", metadata: { net: ["VBUS", "GND"] },
                             files: [pic(SHA)], ...more });
const decision = (more) => ({ title: "Kept the layout", reason: "It was approved", metadata: {}, files: [], ...more });
const stored = (decisions, findings) => ({ decisions, findings });
const withStored = (attachments) => ({ details: { "IDEA-001": detail(row(1, {}), { summary: "words", attachments }) } });
const folds = (p) => p.by("stored", p.one("text"));
const under = (p) => p.one("text").children.map((c) => c.tag);

test("stored records: two closed lines with counts after the summary, each entry in full", async () => {
  const p = await open(withStored(stored([decision(), decision({ title: "Second", reason: "" })], [finding()])));
  assert.deepEqual(under(p), ["section", "details", "details"]);
  const [decisions, findings] = folds(p);
  assert.deepEqual(folds(p).map((f) => f.children[0].textContent),
                   ["Decisions, 2", "Findings with pictures or metadata, 1"]);
  assert.deepEqual(folds(p).map((f) => [!!f.open, f.classList.contains("find-row")]), [[false, true], [false, true]]);
  const entries = p.by("stored-entry", decisions);
  assert.deepEqual(entries.map((e) => e.children.filter((c) => c.tag === "p").map((c) => c.textContent)),
                   [["Kept the layout", "It was approved"], ["Second"]]);
  const [entry] = p.by("stored-entry", findings);
  assert.deepEqual(entry.children.filter((c) => c.tag === "p").map((c) => c.textContent), ["Wrong net", "must fix"]);
  assert.ok(p.one("is-large", entry));
  assert.equal(p.tags("img", entry)[0].src, "/api/attachments/" + SHA);
  assert.equal(p.tags("figcaption", entry)[0].textContent, "Before the fix · before");
  assert.equal(p.one("pane-meta", entry).textContent, "net: VBUS, GND");
});

test("stored records: a group without entries has no line", async () => {
  const titles = async (a) => folds(await open(withStored(a))).map((f) => f.children[0].textContent);
  assert.deepEqual(await titles(stored([decision()], [])), ["Decisions, 1"]);
  assert.deepEqual(await titles(stored([], [finding()])), ["Findings with pictures or metadata, 1"]);
  assert.deepEqual(await titles(stored([], [])), []);
});

test("stored records: an opened line and the focus stay across a redraw, a closed one stays closed", async () => {
  const p = await open(withStored(stored([decision()], [finding()])));
  const again = async (words) => {
    p.w.details["IDEA-001"] = { ...p.w.details["IDEA-001"], summary: words };
    p.w.rev = words;
    await p.tick();
  };
  const flip = (k, to) => { folds(p)[k].open = to; folds(p)[k].fire("toggle"); };
  flip(1, true);
  for (const find of [() => folds(p)[1].children[0], () => p.tags("a", folds(p)[1])[0]]) {
    const node = find();
    node.focus();
    await again("words " + node.tag);
    assert.ok(find() !== node, "drawn again");
    assert.ok(p.doc.activeElement === find(), node.tag);
    assert.deepEqual(folds(p).map((f) => !!f.open), [false, true]);
  }
  flip(1, false);
  await again("last words");
  assert.deepEqual(folds(p).map((f) => !!f.open), [false, false]);
});

test("stored records: HTML is that text and makes no element", async () => {
  const html = (n) => "<img src=x onerror=alert(" + n + ")><script>s</script>";
  const p = await open(withStored(stored(
    [decision({ title: html(1), reason: html(2) })],
    [finding({ title: html(3), severity: html(4), metadata: { [html(5)]: [html(6)] },
               files: [pic(SHA, { caption: html(7), role: "evidence" })] })])));
  const all = folds(p).map((f) => f.textContent).join("");
  for (const n of [1, 2, 3, 5, 6, 7]) assert.ok(all.includes(html(n)), String(n));
  assert.ok(all.includes(html(4).replace(/_/g, " ")));
  assert.equal(p.tags("script", p.one("text")).length, 0);
  assert.deepEqual(p.tags("img", p.one("text")).map((i) => i.src), ["/api/attachments/" + SHA]);
});

test("stored records: only a 64-hex checksum makes a picture", async () => {
  const bad = ["../../api/ideas", "A".repeat(64), "a".repeat(63), "a".repeat(65), "http://example.org/x.png"];
  const p = await open(withStored(stored([], [finding({ files: bad.map((s) => pic(s)) })])));
  assert.equal(p.tags("img", p.one("text")).length, 0);
  assert.equal(p.tags("a", p.one("text")).length, 0);
});

test("stored records: a failed read is one line, and no `attachments` draws as before", async () => {
  const failed = await open(withStored({ error: "OSError: no store" }));
  assert.deepEqual(under(failed), ["section", "p"]);
  const line = failed.one("text").children[1];
  assert.equal(line.textContent, "Stored pictures and decisions: not available");
  assert.ok(line.classList.contains("muted"));
  const none = await open(withStored(undefined));
  assert.deepEqual(under(none), ["section"]);
  assert.equal(folds(none).length, 0);
});

test("SPEC-1002: attached pictures have their own closed line, with title, source and pictures", async () => {
  const entry = { source: "ESC-0001", title: "which one?", metadata: {}, files: [pic(SHA, { caption: "shot.png", role: "evidence" })] };
  const p = await open(withStored({ ...stored([decision()], [finding()]), attached: [entry] }));
  assert.deepEqual(folds(p).map((f) => f.children[0].textContent),
                   ["Decisions, 1", "Findings with pictures or metadata, 1", "Attached pictures, 1"]);
  const line = folds(p)[2];
  assert.equal(!!line.open, false);
  const [got] = p.by("stored-entry", line);
  assert.deepEqual(got.children.filter((c) => c.tag === "p").map((c) => c.textContent), ["which one?", "ESC-0001"]);
  assert.deepEqual(p.tags("img", got).map((i) => i.src), ["/api/attachments/" + SHA]);
});
