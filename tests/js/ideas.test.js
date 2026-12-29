"use strict";
// SPEC-0780: the ideas page's rules and view (static/ideas.js).

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Element, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const IDEAS = require(path.join(STATIC, "ideas.js"));
const NOW = Date.parse("2026-12-27T12:00:00");

const SPECS = { "SPEC-0001": { title: "an epic", status: "accepted", kind: "epic" },
                "SPEC-0002": { title: "a feature", status: "accepted", kind: "feature" } };
const linked = (id, status, via = "none") => ({ id, status, via });
const run = (state, more) => ({ id: "c-" + state, state, day: "2026-12-27", reason: "none", resume_to: "none", ...more });

function row(n, more) {
  return { id: "IDEA-" + String(n).padStart(3, "0"), title: "idea " + n, project: "Meta-Tools", state: "IDEA",
           bucket: "open", spec: "no spec yet", rollup: "none", open_questions: 0, priority: "none",
           created: "2026-12-20T10:00:00", updated: "2026-12-26T10:00:00", runs: [], explored: 0,
           waiting_on: "none", ...more };
}

test("the pill table, row by row", () => {
  const pill = (more) => IDEAS.pill(row(1, more), SPECS);
  const live = (state, more, rowMore) => pill({ runs: [run(state, more)], ...rowMore });
  const cases = [
    [live("SPEC_WRITING"), "run", "Writing the spec"], [live("SPEC_REVIEW"), "run", "Spec in review"],
    [live("OPENING"), "run", "Starting"], [live("IMPLEMENTING"), "run", "Building"],
    [live("GATING"), "run", "Running tests"], [live("TRIAGING"), "run", "Running tests"],
    [live("REVIEWING"), "run", "In review"], [live("DIVERGENCE_TRIAGE"), "run", "In review"],
    [live("CLOSING"), "run", "Closing"], [live("RESOLVING"), "run", "Resolving"],
    [live("QUEUED"), "wait", "Waiting for a slot"],
    [live("WAITING", {}, { waiting_on: "IDEA-009" }), "wait", "Waiting for IDEA-009"],
    [live("PARKED", { reason: "cost_cap" }), "stop", "Stopped, cost cap"],
    [live("PARKED", { reason: "human" }), "stop", "Stopped, parked by hand"],
    [live("PARKED", { reason: "human_decision" }), "stop", "Stopped, needs a decision"],
    [live("PARKED"), "stop", "Stopped, needs a decision"],
    [pill({ bucket: "built", runs: [run("PARKED")] }), "built", "Built"],
    [pill({ bucket: "dropped" }), "drop", "Dropped"],
    [pill({ bucket: "dropped", state: "DROPPED" }), "drop", "Dropped"],
    [pill({ bucket: "dropped", state: "RESEARCHED" }), "drop", "Researched"],          // SPEC-0864
    [pill({ bucket: "built", state: "RESEARCHED" }), "built", "Built"],
    [pill({ spec: linked("SPEC-0001", "accepted"), rollup: { built: 1, total: 3 } }), "epic", "Epic, 1 of 3 built"],
    [pill({ spec: linked("SPEC-0001", "accepted") }), "epic", "Epic"],
    [pill({ spec: linked("SPEC-0001", "foreign") }), "ready", "Spec status unknown"],
    [pill({ spec: linked("SPEC-0002", "?") }), "ready", "Spec status unknown"],
    [pill({ spec: linked("SPEC-0002", "accepted") }), "ready", "Spec ready, not queued"],
    [pill({ spec: linked("SPEC-0009", "missing") }), "ready", "Spec missing"],
    [pill({ spec: linked("SPEC-0002", "in-progress") }), "ready", "Spec in progress, not queued"],
    [pill({ spec: "SPEC-0007 unmerged" }), "ready", "Spec not merged, not queued"],
    [pill({ bucket: "in-flight", spec: "no spec link" }), "ready", "Started, not queued"],
    [pill({ explored: 1 }), "asked", "Explored"], [pill({ state: "INCUBATE" }), "asked", "Explored"],
    [pill({}), "idea", "New"],
    [pill({ runs: [run("MERGED"), run("ABANDONED"), run("HANDED_OFF")] }), "idea", "New"],
  ];
  cases.forEach(([got, look, words]) => assert.deepEqual(got, [look, words]));
  /* the newest run that is not over is the live one */
  assert.deepEqual(pill({ runs: [run("ABANDONED"), run("GATING")] }), ["run", "Running tests"]);
  /* a saved build without the new keys */
  const old = row(1, { runs: [{ id: "c", state: "PARKED", day: "x" }] });
  delete old.waiting_on; delete old.explored;
  assert.deepEqual(IDEAS.pill(old, undefined), ["stop", "Stopped, needs a decision"]);
});

const view = (more) => ({ p: null, b: "open", q: "", inc: {}, g: null, ids: null, ...more });
const ids = (list) => list.shown.map((i) => i.id);

test("an open idea with a live run is in flight, ordered running, waiting, stopped, the rest", () => {
  const m = IDEAS.model({ specs: SPECS, ideas: [
    row(1, { bucket: "in-flight", spec: linked("SPEC-0002", "accepted") }),
    row(2, { runs: [run("PARKED")] }), row(3, { runs: [run("QUEUED")] }), row(4, { runs: [run("GATING")] }),
    row(5, { bucket: "in-flight", runs: [run("IMPLEMENTING")] }), row(6, {}),
    row(7, { project: "(no project)" }), row(8, { project: "jerome" })] });
  assert.deepEqual(ids(IDEAS.listing(m, view({ b: "in-flight" }))), ["IDEA-004", "IDEA-005", "IDEA-003", "IDEA-002", "IDEA-001"]);
  const open = IDEAS.listing(m, view());
  assert.deepEqual(ids(open), ["IDEA-006", "IDEA-007", "IDEA-008"]);
  assert.deepEqual(open.counts, { open: 3, "in-flight": 5, built: 0, dropped: 0 });
  assert.deepEqual(m.projects, ["jerome", "Meta-Tools", "(no project)"]);
  assert.deepEqual(ids(IDEAS.listing(m, view({ b: "in-flight", g: "wait" }))), ["IDEA-003"]);
  assert.deepEqual(ids(IDEAS.listing(m, view({ p: "jerome" }))), ["IDEA-008"]);
});

test("review follow-ups are retitled and left out until asked for", () => {
  const title = "fug:x [SPEC-0007] review follow-ups (1 finding)";
  const m = IDEAS.model({ ideas: [row(1, { title, origin: LEFTOVER }), row(2, {})] });
  assert.equal(m.items[0].title, "1 review finding left over from SPEC-0007");
  const out = IDEAS.listing(m, view());
  assert.deepEqual([ids(out), out.boxes.map((b) => [b.cls, b.count]), out.counts.open],
                   [["IDEA-002"], [["review-leftover", 1]], 1]);
  assert.deepEqual(ids(IDEAS.listing(m, view({ inc: { "review-leftover": true } }))), ["IDEA-001", "IDEA-002"]);
});

/* SPEC-0864 */
const LEFTOVER = "review-leftover SPEC-0007-20261201-abcd";
const CHECK = "postmerge-check SPEC-0007-20261201-abcd AC1";
const FAILED = "check-failed SPEC-0007-20261201-abcd AC1";
const GROUP = "fug:x [SPEC-0007] review follow-ups (2 findings)";

test("the class is the first word of origin, whatever the title says", () => {
  const cls = (more) => IDEAS.model({ ideas: [row(1, more)] }).items[0];
  assert.deepEqual([CHECK, FAILED, LEFTOVER].map((origin) => cls({ origin }).cls),
                   ["postmerge-check", "check-failed", "review-leftover"]);
  for (const origin of [undefined, "", "none", "something else", "toString x"])
    assert.equal(cls({ origin }).cls, null, String(origin));
  /* a title marker alone: listed, under its own words */
  for (const origin of [undefined, "none"]) {
    const marked = cls({ title: GROUP, origin });
    assert.deepEqual([marked.cls, marked.title, marked.followup], [null, GROUP, false]);
  }
  const m = IDEAS.model({ ideas: [row(1, { title: GROUP })] });
  assert.deepEqual([ids(IDEAS.listing(m, view())), IDEAS.listing(m, view()).boxes], [["IDEA-001"], []]);
  /* only a leftover's group title is reworded; any title of a leftover is still a leftover */
  assert.deepEqual([cls({ title: GROUP, origin: CHECK }).title, cls({ title: GROUP, origin: CHECK }).followup], [GROUP, false]);
  assert.deepEqual([cls({ title: GROUP, origin: LEFTOVER }).title, cls({ title: GROUP, origin: LEFTOVER }).followup],
                   ["2 review findings left over from SPEC-0007", true]);
  assert.deepEqual([cls({ title: "renamed", origin: LEFTOVER }).title, cls({ title: "renamed", origin: LEFTOVER }).cls],
                   ["renamed", "review-leftover"]);
});

/* one of each class in Open, Built and Dropped of Meta-Tools, and a check in jerome */
function classes() {
  const rows = [];
  let n = 0;
  for (const bucket of ["open", "built", "dropped"])
    for (const origin of ["none", CHECK, FAILED, LEFTOVER]) rows.push(row(++n, { bucket, origin }));
  rows.push(row(++n, { project: "jerome", origin: CHECK }));
  rows.push(row(++n, { project: "jerome" }));
  return rows;
}

test("each class is hidden in every tab until asked for; only the Open number follows", () => {
  const m = IDEAS.model({ ideas: classes() });
  const at = (b, inc = {}, more = {}) => IDEAS.listing(m, view({ b, inc, p: "Meta-Tools", ...more }));
  assert.deepEqual(["open", "built", "dropped", "in-flight"].map((b) => ids(at(b))),
                   [["IDEA-001"], ["IDEA-005"], ["IDEA-009"], []]);
  assert.deepEqual(at("open").counts, { open: 1, "in-flight": 0, built: 4, dropped: 4 });
  assert.deepEqual(at("open").boxes.map((x) => [x.words, x.count]),
                   [["post-merge checks", 1], ["failed checks", 1], ["review follow-ups", 1]]);
  assert.deepEqual(at("in-flight").boxes, []);                         // the selected tab has none
  for (const [cls, first] of [["postmerge-check", 2], ["check-failed", 3], ["review-leftover", 4]]) {
    const id = (k) => "IDEA-" + String(k).padStart(3, "0");
    assert.deepEqual(ids(at("open", { [cls]: true })), [id(1), id(first)]);
    assert.deepEqual(ids(at("built", { [cls]: true })), [id(5), id(first + 4)]);
    assert.deepEqual(ids(at("dropped", { [cls]: true })), [id(9), id(first + 8)]);
    assert.deepEqual(at("open", { [cls]: true }).counts, { open: 2, "in-flight": 0, built: 4, dropped: 4 });
  }
  const all = { "postmerge-check": true, "check-failed": true, "review-leftover": true };
  assert.equal(at("open", all).counts.open, 4);
  /* In flight hides the class too, and its number counts it either way; a live run puts an open one there */
  const flight = IDEAS.model({ ideas: [row(1, { bucket: "in-flight" }), row(2, { bucket: "in-flight", origin: CHECK }),
                                       row(3, { origin: CHECK, runs: [run("GATING")] })] });
  for (const [inc, shown] of [[{}, ["IDEA-001"]], [all, ["IDEA-002", "IDEA-003", "IDEA-001"]]]) {
    const out = IDEAS.listing(flight, view({ b: "in-flight", inc }));
    assert.deepEqual([ids(out).sort(), out.counts["in-flight"], out.boxes.map((x) => x.count)], [[...shown].sort(), 3, [2]]);
  }
  /* the numbers of the boxes follow the project and the search */
  assert.deepEqual(at("open", {}, { p: "jerome" }).boxes.map((x) => [x.cls, x.count]), [["postmerge-check", 1]]);
  assert.deepEqual(at("open", {}, { p: null }).boxes.map((x) => x.count), [2, 1, 1]);
  assert.deepEqual(at("open", {}, { p: null, q: "IDEA-013" }).boxes.map((x) => x.count), [1]);
  assert.deepEqual(at("open", {}, { p: null, q: "IDEA-014" }).boxes, []);
});

test("every word matches id, spec or title, or the server found the idea", () => {
  const m = IDEAS.model({ ideas: [row(1, { spec: linked("SPEC-0005", "done", "SPEC-0002") }), row(2, {})] });
  assert.deepEqual(ids(IDEAS.listing(m, view({ q: "spec-0002 idea" }))), ["IDEA-001"]);
  assert.deepEqual(ids(IDEAS.listing(m, view({ q: "IDEA-002" }))), ["IDEA-002"]);
  assert.deepEqual(ids(IDEAS.listing(m, view({ q: "yet" }))), []);          // "no spec yet" is not text of an idea
  const found = IDEAS.listing(m, view({ q: "logword", ids: new Set(["IDEA-002", "IDEA-001"]) }));
  assert.deepEqual(ids(found), ["IDEA-001", "IDEA-002"]);                    // the list's order, not the rank
});

// ---- the view ----------------------------------------------------------------------------------

const flush = () => new Promise((resolve) => setImmediate(resolve));
const answer = (status, val, headers = {}) => ({ res: { status, headers: { get: (k) => headers[k] ?? null } }, val });

function listDoc(more) {
  return { built_at: "2026-12-27T11:00:00", error: "none", restored: false, saved_at: "none",
           ideas: [row(1, { title: "<img src=x onerror=alert(1)>", priority: "A", open_questions: 2 }), row(2, {}),
                   row(3, { project: "jerome", bucket: "built" })],
           specs: {}, project_slots: { "Meta-Tools": 1, jerome: 2 },
           projects: [{ key: "all", label: "All", new_recent: 3, built_recent: 1 },
                      { key: "jerome", label: "jerome", new_recent: 1, built_recent: 2 }],
           activity: [{ when: "2026-12-27T09:30:00", kind: "specced", id: "IDEA-002" }], ...more };
}

/* SPEC-0790: the reader has its own tests (ideas_reader.test.js) */
function detail(id) {
  const found = listDoc().ideas.find((r) => r.id === id);
  return found ? answer(200, { ...found, log: [] }) : answer(404, { error: "not found" });
}

function page(hash, respond, more) {
  const doc = new Document(["ideas"]);
  const clock = new Clock(NOW);
  const asked = [];
  let visibility = "visible";
  const env = { location: { hash }, now: () => clock.now(), visibility: () => visibility,
                setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id) };
  const reply = respond || ((p) => p.startsWith("/api/ideas/search")
    ? answer(200, { ids: ["IDEA-002"] }) : p.startsWith("/api/ideas/") ? detail(p.slice("/api/ideas/".length))
    : answer(200, listDoc(), { ETag: '"a"' }));
  const ctl = IDEAS.createIdeas({ doc, env, ...more, request: async (p, h) => { asked.push([p, h]); return reply(p, h); } });
  const host = doc.byId.ideas;
  const by = (cls) => host.find((e) => e.classList.contains(cls));
  const one = (cls) => by(cls)[0];
  const press = (key, more) => (doc.listeners.keydown || []).forEach((f) => f({ key, preventDefault() {}, ...more }));
  const go = async (h) => { env.location.hash = h; const open = ctl.route(h); await flush(); return open; };
  const rows = () => by("row").map((a) => a.href.replace("#/ideas/", ""));
  return { doc, clock, asked, env, ctl, host, by, one, press, go, rows, show: (v) => { visibility = v; } };
}

test("the list, the overview and the header of one idea", async () => {
  const p = page("#/ideas");
  await p.go("#/ideas");
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002"]);
  assert.equal(p.by("row")[0].find((e) => e.classList.contains("t"))[0].textContent, "<img src=x onerror=alert(1)>");
  assert.equal(p.host.find((e) => e.tag === "img").length, 0);
  assert.match(p.one("projects").textContent, /All projects 2 openjerome 0 openMeta-Tools 2 open/);
  assert.match(p.one("over").textContent, /Dec 2709:30got a specidea 2IDEA-002 \/ no spec yet/);
  assert.equal(p.one("new").style.width, (70 * 1 / 2) + "%");
  assert.equal(p.doc.body.classList.contains("reading"), false);

  await p.go("#/ideas/IDEA-1");                        // by number
  assert.equal(p.doc.title, "IDEA-001 · nightwright");
  assert.ok(p.doc.body.classList.contains("reading"));
  assert.equal(p.one("back").href, "#/ideas");
  assert.equal(p.one("back").textContent, "←Back to recent changesthe list");
  assert.match(p.one("idea").textContent, /Meta-ToolsIDEA-001 \/ no spec yetNew<img/);
  assert.equal(p.by("row")[0].attrs["aria-current"], "true");

  await p.go("#/ideas/IDEA-999");
  assert.equal(p.one("idea").textContent, "IDEA-999 was not found");
  assert.equal(p.one("over"), undefined);
  assert.equal(p.doc.title, "nightwright");
});

test("a fresh load of an address selects what shows the row", async () => {
  const p = page("#/ideas/IDEA-003");
  await p.go("#/ideas/IDEA-003");
  assert.deepEqual(p.rows(), ["IDEA-003"]);            // the Built tab
  assert.equal(p.doc.title, "IDEA-003 · nightwright");
  assert.match(p.one("idea").textContent, /jeromeIDEA-003/);
});

test("j, k, /, [ and ] work on the view and nowhere else", async () => {
  const p = page("");
  await p.go("");
  p.press("j");
  assert.equal(p.env.location.hash, "");
  await p.go("#/ideas");
  p.press("j");
  assert.equal(p.env.location.hash, "#/ideas/IDEA-001");
  p.press("j");
  p.press("j");
  assert.equal(p.env.location.hash, "#/ideas/IDEA-002");
  p.press("k");
  assert.equal(p.env.location.hash, "#/ideas/IDEA-001");
  p.press("k", { ctrlKey: true });
  p.press("j", { target: { tag: "input", getAttribute: () => "search" } });
  assert.equal(p.env.location.hash, "#/ideas/IDEA-001");
  p.press("/");
  assert.ok(p.doc.activeElement === p.one("find"));
  p.press("]");                                        // jerome: the open Meta-Tools idea closes
  assert.equal(p.env.location.hash, "#/ideas");
  assert.deepEqual(p.rows(), []);
  assert.equal(p.one("empty").textContent, "No ideas here.");
  p.press("[");
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002"]);
  await p.go("#/ideas/IDEA-002");
  await p.go("#/");                                    // left: the keys are the other view's again
  for (const key of ["j", "k", "/", "[", "]"]) p.press(key);
  assert.equal(p.env.location.hash, "#/");
  assert.equal(p.doc.title, "nightwright");
});

test("search filters at once, then adds the server's ids and drops a stale answer", async () => {
  const waiting = [];
  const p = page("#/ideas", (path) => path.startsWith("/api/ideas/search")
    ? new Promise((resolve) => waiting.push(resolve)) : answer(200, listDoc(), { ETag: '"a"' }));
  await p.go("#/ideas");
  const type = async (text) => {
    p.one("find").value = text;
    p.one("find").fire("input");
    await p.clock.advance(200, flush);
  };
  await type("logword");
  assert.deepEqual(p.rows(), []);
  assert.equal(p.one("empty").textContent, "No open idea has “logword”. The numbers above show where it matches.");
  assert.equal(p.asked.at(-1)[0], "/api/ideas/search?q=logword&ids=1");
  await type("otherword");
  waiting[0](answer(200, { ids: ["IDEA-001"] }));      // the older query
  await flush();
  assert.deepEqual(p.rows(), []);
  waiting[1](answer(200, { ids: ["IDEA-002", "IDEA-003"] }));
  await flush();
  assert.deepEqual(p.rows(), ["IDEA-002"]);
  assert.match(p.one("tabs").textContent, /Open 1In flight 0Built 1Dropped 0/);
  await type("x".repeat(250));
  assert.equal(p.asked.at(-1)[0], "/api/ideas/search?q=" + "x".repeat(200) + "&ids=1");
});

test("80 rows are drawn, more on scroll, and a redraw keeps scroll and focus", async () => {
  let n = 0;
  const many = () => answer(200, listDoc({ ideas: Array.from({ length: 200 }, (_, k) => row(k + 1, {})) }), { ETag: `"${n++}"` });
  const p = page("#/ideas", many);
  await p.go("#/ideas");
  assert.equal(p.rows().length, 80);
  const list = p.one("rows");
  Object.assign(list, { scrollTop: 900, clientHeight: 500, scrollHeight: 1500 });
  list.fire("scroll");
  assert.equal(p.rows().length, 160);
  p.one("find").focus();
  await p.clock.advance(15000, flush);
  assert.ok(p.doc.activeElement === p.one("find"));
  assert.equal(list.scrollTop, 900);
  p.by("row")[3].focus();
  await p.clock.advance(15000, flush);
  assert.ok(p.doc.activeElement === p.by("row")[3]);
});

test("loading, failed and restored data are said in words", async () => {
  const replies = [answer(503, { loading: true }, { "Retry-After": "2" }), answer(503, { error: "boom" }),
                   answer(200, listDoc({ error: "kaput" }), { ETag: '"a"' }),
                   answer(200, listDoc({ restored: true, saved_at: NOW / 1000 - 8100 }), { ETag: '"b"' })];
  const p = page("#/ideas", () => replies.shift());
  await p.go("#/ideas");
  assert.equal(p.one("empty").textContent, "Loading the ideas…");
  await p.clock.advance(2000, flush);
  assert.equal(p.one("empty").textContent, "Can't load the ideas: boom");
  await p.clock.advance(15000, flush);
  assert.equal(p.one("stale").textContent, "This data is old, from Dec 27 11:00: the last build failed (kaput)");
  await p.clock.advance(15000, flush);
  assert.equal(p.one("stale").textContent, "This data is old, from Dec 27 09:45: saved before the server restarted");
  assert.equal(p.asked.at(-1)[1]["If-None-Match"], '"a"');
});

test("no ideas route is asked for while another view is open or the page is hidden", async () => {
  const p = page("#/");
  assert.equal(await p.go("#/"), false);
  await p.go("#/roadmap");
  assert.equal(p.asked.length, 0);
  await p.go("#/ideas");
  assert.equal(p.asked.length, 1);
  p.show("hidden");
  p.ctl.visibility(true);
  await p.clock.advance(60000, flush);
  assert.equal(p.asked.length, 1);
  p.show("visible");
  p.ctl.visibility(false);
  await flush();
  assert.equal(p.asked.length, 2);
  p.one("find").value = "abc";
  p.one("find").fire("input");
  await p.go("#/");
  await p.clock.advance(60000, flush);
  assert.equal(p.asked.length, 2);
});

const FOLLOW = GROUP;
const tabs = (p) => p.one("tabs").children;
const pressed = (p) => tabs(p).find((t) => t.attrs["aria-pressed"] === "true").textContent;
const chosen = (p) => p.one("projects").children.find((b) => b.attrs["aria-current"] === "true").textContent;
const box = (p) => p.host.find((e) => e.tag === "input" && e.attrs.type === "checkbox")[0];

function mixed() {
  return listDoc({ ideas: [row(1, {}), row(2, { explored: 1 }), row(3, { title: FOLLOW, origin: LEFTOVER }),
                           row(4, { project: "jerome", bucket: "built" })] });
}

test("state pills, the follow-ups box, the tabs and the projects row filter the list", async () => {
  const p = page("#/ideas", () => answer(200, mixed(), { ETag: '"a"' }));
  await p.go("#/ideas");
  assert.deepEqual(tabs(p).map((t) => t.textContent), ["Open 2", "In flight 0", "Built 1", "Dropped 0"]);
  assert.equal(box(p).checked, false);
  assert.ok(p.by("row").every((a) => a.tag === "a"));
  const pills = () => p.one("gs").children;
  assert.deepEqual(pills().map((b) => b.textContent), ["Explored 1", "New 1"]);
  pills()[0].click();
  assert.deepEqual(p.rows(), ["IDEA-002"]);
  assert.deepEqual(pills().map((b) => b.textContent), ["Explored 1", "New 1", "Show all"]);
  pills()[2].click();
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002"]);
  assert.match(p.one("sub").textContent, /Include 1 review follow-ups/);
  box(p).checked = true;
  box(p).fire("change");
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002", "IDEA-003"]);
  assert.equal(tabs(p)[0].textContent, "Open 3");
  assert.deepEqual(pills().map((b) => b.textContent), ["Explored 1", "New 2"]);   // the listed rows
  p.press("j", { target: box(p) });                    // a checkbox is not typing
  assert.equal(p.env.location.hash, "#/ideas/IDEA-001");
  tabs(p)[2].click();
  assert.deepEqual(p.rows(), ["IDEA-004"]);
  assert.equal(p.one("gs"), undefined);                // one state: no pills
  p.one("projects").children[1].click();               // jerome
  assert.equal(chosen(p), "jerome 0 open");
  assert.equal(p.one("row").find((e) => e.classList.contains("pj")).length, 0);
});

test("an address clears what hides its row", async () => {
  const p = page("#/ideas", () => answer(200, mixed(), { ETag: '"a"' }));
  await p.go("#/ideas");
  p.one("projects").children[1].click();               // jerome
  p.one("find").value = "nothing";
  p.one("find").fire("input");
  await p.go("#/ideas/IDEA-003");                      // another project, another tab, a follow-up
  assert.equal(chosen(p), "Meta-Tools 3 open");
  assert.equal(pressed(p), "Open 3");
  assert.equal(p.one("find").value, "");
  assert.equal(box(p).checked, true);
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002", "IDEA-003"]);
  p.one("gs").children[0].click();                     // Explored only
  await p.go("#/ideas/IDEA-001");
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002", "IDEA-003"]);
  const long = page("#/ideas/IDEA-150",
                    () => answer(200, listDoc({ ideas: Array.from({ length: 200 }, (_, k) => row(k + 1, {})) })));
  await long.go("#/ideas/IDEA-150");
  assert.ok(long.rows().includes("IDEA-150"));
});

test("an empty list and a build without the new keys are drawn", async () => {
  const p = page("#/ideas", () => answer(200, { ideas: [] }));
  await p.go("#/ideas");
  assert.equal(p.one("empty").textContent, "No ideas here.");
  assert.match(p.one("over").textContent, /Nothing among the last 60 changes\..*No new or built ideas\./);
  p.press("j");
  p.press("]");
  assert.equal(p.env.location.hash, "#/ideas");
  const bare = row(1, {});
  for (const k of ["waiting_on", "explored", "runs", "priority", "rollup"]) delete bare[k];
  const old = page("#/ideas", () => answer(200, { ideas: [bare] }));
  await old.go("#/ideas");
  assert.deepEqual(old.rows(), ["IDEA-001"]);
  assert.equal(old.one("pill").textContent, "New");
});

test("a fetch that fails after a list keeps it, says so, and a 304 takes the line away", async () => {
  const replies = [answer(200, listDoc(), { ETag: '"a"' }), { res: { status: 0 }, val: null }, answer(304, null)];
  const p = page("#/ideas", () => replies.shift());
  await p.go("#/ideas");
  await p.clock.advance(15000, flush);
  assert.equal(p.one("stale").textContent, "Can't load the ideas: no answer. The list shown may be old.");
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002"]);
  await p.clock.advance(15000, flush);
  assert.ok(p.one("stale").classList.contains("hidden"));
});

test("a late answer after leaving is dropped, and a lost search is asked again", async () => {
  const held = [];
  const p = page("#/ideas", () => new Promise((resolve) => held.push(resolve)));
  await p.go("#/ideas");
  await p.go("#/");
  held[0](answer(200, listDoc()));
  await flush();
  assert.equal(p.by("row").length, 0);
  await p.go("#/ideas");
  held[1](answer(200, listDoc(), { ETag: '"a"' }));
  await flush();
  p.one("find").value = "logword";
  p.one("find").fire("input");
  await p.go("#/");                                    // before the search was asked
  await p.go("#/ideas");
  const searches = () => p.asked.filter(([u]) => u.startsWith("/api/ideas/search"));
  assert.equal(searches().length, 0);
  held.at(-1)(answer(304, null));                      // the list again: the query is asked for
  await flush();
  assert.equal(p.asked.at(-1)[0], "/api/ideas/search?q=logword&ids=1");
  held.at(-1)(answer(503, { error: "busy" }));
  await flush();
  assert.deepEqual(p.rows(), []);                      // a failed search changes nothing
  await p.clock.advance(15000, flush);
  held.at(-1)(answer(304, null));
  await flush();
  assert.equal(searches().length, 2);
  held.at(-1)(answer(200, { ids: ["IDEA-002"] }));
  await flush();
  assert.deepEqual(p.rows(), ["IDEA-002"]);
});

test("keys with a modifier or in a field do nothing", async () => {
  const p = page("#/ideas");
  await p.go("#/ideas");
  for (const more of [{ metaKey: true }, { altKey: true }, { target: { tagName: "SELECT", getAttribute: () => null } },
                      { target: { tagName: "TEXTAREA" } }]) {
    p.press("j", more);
    p.press("]", more);
  }
  assert.equal(p.env.location.hash, "#/ideas");
  assert.equal(chosen(p), "All projects 2 open");
});

/* the fake has no scrollIntoView and no layout: record the calls, and hide the list as a phone does */
function scrolled(run) {
  const calls = [];
  Element.prototype.scrollIntoView = function (how) { calls.push([this.href, how]); };
  return run(calls).finally(() => { delete Element.prototype.scrollIntoView; });
}
function layOut(p, phone) {
  const list = p.one("rows");
  const hidden = () => phone && p.doc.body.classList.contains("reading");
  let top = 0;
  Object.defineProperty(list, "scrollTop", { get: () => (hidden() ? 0 : top), set: (v) => { if (!hidden()) top = v; } });
  Object.defineProperty(list, "clientHeight", { get: () => (hidden() ? 0 : 500) });
  list.scrollHeight = 9000;
  return list;
}
const rowsDoc = (n, more) => listDoc({ ideas: Array.from({ length: n }, (_, k) => row(k + 1, {})), ...more });

test("on a phone the list keeps its place while an idea is open", () => scrolled(async (calls) => {
  const p = page("#/ideas", () => answer(200, rowsDoc(70), { ETag: '"a"' }));
  await p.go("#/ideas");
  const list = layOut(p, true);
  list.scrollTop = 900;
  list.fire("scroll");
  await p.go("#/ideas/IDEA-060");
  assert.equal(list.scrollTop, 0);                     // hidden
  await p.clock.advance(15000, flush);
  await p.go("#/ideas");
  assert.equal(list.scrollTop, 900);
  assert.deepEqual(calls, []);
}));

test("a fresh load scrolls the list to the row of the address", () => scrolled(async (calls) => {
  const held = [];
  const p = page("#/ideas/IDEA-060", () => new Promise((resolve) => held.push(resolve)));
  await p.go("#/ideas/IDEA-060");
  layOut(p, false);
  held[0](answer(200, rowsDoc(70), { ETag: '"a"' }));
  await flush();
  assert.deepEqual(calls, [["#/ideas/IDEA-060", { block: "nearest" }]]);
  await p.clock.advance(15000, flush);                 // a later list does not scroll again
  held[1](answer(200, rowsDoc(70), { ETag: '"b"' }));
  await flush();
  assert.equal(calls.length, 1);
}));

test("an address of an idea the cached list lacks is shown when a later list has it", () => scrolled(async (calls) => {
  let n = 1;
  const p = page("#/ideas", (path) => path.startsWith("/api/ideas/")
    ? (n === 1 ? answer(404, { error: "not found" }) : answer(200, { ...row(5, { bucket: "built" }), log: [] }))
    : answer(200, n === 1 ? rowsDoc(1) : listDoc({ ideas: [row(1, {}), row(5, { bucket: "built" })] }), { ETag: `"${n}"` }));
  await p.go("#/ideas");
  layOut(p, false);
  await p.go("#/ideas/IDEA-005");
  assert.equal(p.one("idea").textContent, "IDEA-005 was not found");
  assert.equal(p.doc.title, "nightwright");
  n = 2;
  await p.clock.advance(15000, flush);
  assert.equal(p.doc.title, "IDEA-005 · nightwright");
  assert.deepEqual(p.rows(), ["IDEA-005"]);            // its tab
  assert.deepEqual(calls.map((c) => c[0]), ["#/ideas/IDEA-005"]);
}));

test("j and k take the focus to the new row, when a row had it", async () => {
  const p = page("#/ideas");
  await p.go("#/ideas");
  p.press("j");
  assert.ok(!p.doc.activeElement);
  p.by("row")[0].focus();
  p.press("j", { target: p.by("row")[0] });
  assert.ok(p.doc.activeElement === p.by("row")[1]);
  assert.equal(p.doc.activeElement.href, "#/ideas/IDEA-002");
  p.press("k", { target: p.doc.activeElement });
  assert.equal(p.doc.activeElement.href, "#/ideas/IDEA-001");
});

test("a row shows its pair, priority, open questions, age and, under All projects, its project", async () => {
  const at = (h) => new Date(NOW - h * 36e5).toISOString();
  const ideas = [row(1, { priority: "A", open_questions: 2, updated: at(26) }),
                 row(2, { open_questions: 1, updated: at(0.5), spec: linked("SPEC-0002", "accepted") }),
                 row(3, { updated: at(5) }), row(4, { updated: at(400) }),
                 row(5, { updated: "unknown", created: at(170) })];
  const p = page("#/ideas", () => answer(200, listDoc({ ideas, specs: SPECS })));
  await p.go("#/ideas");
  const text = (k, cls) => p.by("row")[k].find((e) => e.classList.contains(cls)).map((e) => e.textContent);
  assert.deepEqual([text(0, "pr"), text(0, "q"), text(0, "pj")], [["Priority A"], ["2 open questions"], ["Meta-Tools"]]);
  assert.deepEqual([text(1, "pr"), text(1, "q"), text(2, "q")], [[], ["1 open question"], []]);
  assert.ok(p.by("row")[0].find((e) => e.textContent === "IDEA-001 / no spec yet").length);
  assert.ok(p.by("row")[1].find((e) => e.textContent === "IDEA-002 / SPEC-0002").length);
  assert.ok(p.by("row")[0].find((e) => e.classList.contains("pj-s1")).length);
  assert.deepEqual([0, 1, 2, 3, 4].map((k) => text(k, "age")[0]), ["1d", "now", "5h", "2w", "7d"]);
});

test("a superseded spec is shown and judged as its successor", async () => {
  const superseded = row(1, { spec: linked("SPEC-0002", "accepted", "SPEC-0001") });
  assert.equal(IDEAS.pair(superseded), "IDEA-001 / SPEC-0001");
  assert.deepEqual(IDEAS.pill(superseded, SPECS), ["epic", "Epic"]);
  const p = page("#/ideas/IDEA-001", () => answer(200, listDoc({ ideas: [superseded], specs: SPECS })));
  await p.go("#/ideas/IDEA-001");
  assert.match(p.one("idea").textContent, /IDEA-001 \/ SPEC-0001Epic/);
});

test("recent changes open their idea, and a chosen project limits the overview", async () => {
  const activity = [{ when: "2026-12-27T09:30:00", kind: "specced", id: "IDEA-002" },
                    { when: "2026-12-27T08:00:00", kind: "built", id: "IDEA-003" }];
  const projects = [{ key: "all", label: "All", new_recent: 3, built_recent: 3 },
                    { key: "jerome", label: "jerome", new_recent: 1, built_recent: 2 },
                    { key: "Meta-Tools", label: "Meta-Tools", new_recent: 2, built_recent: 1 }];
  const p = page("#/ideas", () => answer(200, listDoc({ activity, projects })));
  await p.go("#/ideas");
  const entries = () => p.one("act").find((e) => e.tag === "a").map((a) => a.href);
  const moved = () => p.one("move").find((e) => e.classList.contains("pj")).map((e) => e.textContent);
  const heading = () => p.one("over").find((e) => e.tag === "h1")[0].textContent;
  assert.deepEqual(entries(), ["#/ideas/IDEA-002", "#/ideas/IDEA-003"]);
  assert.deepEqual(moved(), ["jerome", "Meta-Tools"]);
  assert.equal(heading(), "What changed lately");
  p.one("projects").children[1].click();               // jerome
  assert.deepEqual(entries(), ["#/ideas/IDEA-003"]);
  assert.deepEqual(moved(), ["jerome"]);
  assert.equal(heading(), "What changed lately in jerome");
});

test("through the app: the list is asked for again when the page is shown, and the title is the idea's", async () => {
  const { createApp } = require(path.join(STATIC, "app.js"));
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const doc = new Document([...html.matchAll(/ id="([\w-]+)"/g)].map((m) => m[1]));
  const asked = [];
  let visibility = "visible";
  const env = { document: doc, location: { hash: "#/ideas" }, now: () => NOW, visibility: () => visibility,
                setTimeout: () => 1, clearTimeout() {},
                fetch: async (u) => { asked.push(u); return { status: 0 }; } };
  const app = createApp(env);
  app.start();
  await flush();
  const lists = () => asked.filter((u) => u === "/api/ideas").length;
  const turn = async (to) => { visibility = to; doc.listeners.visibilitychange.forEach((f) => f()); await flush(); };
  assert.equal(lists(), 1);
  await turn("hidden");
  assert.equal(lists(), 1);
  await turn("visible");
  assert.equal(lists(), 2);

  env.location.hash = "#/c/IDEA-9-20261227-aaaa";      // the run page, then an idea
  app.route();
  assert.equal(doc.title, "IDEA-9-20261227-aaaa · nightwright");
  env.location.hash = "#/ideas/IDEA-001";
  app.route();
  assert.equal(doc.title, "IDEA-001 · nightwright");
});

test("the router: the header link, the views and the title", async () => {
  const { createApp } = require(path.join(STATIC, "app.js"));
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const doc = new Document([...html.matchAll(/ id="([\w-]+)"/g)].map((m) => m[1]));
  const asked = [];
  const env = { document: doc, location: { hash: "#/ideas" }, now: () => NOW, visibility: () => "visible",
                setTimeout: () => 1, clearTimeout() {},
                fetch: async (u) => { asked.push(u); return { status: 0 }; } };
  const app = createApp(env);
  app.route();
  await flush();
  assert.equal(doc.byId["ideas-link"].attrs["aria-current"], "page");
  assert.ok(doc.byId.main.classList.contains("hidden"));
  assert.ok(doc.body.classList.contains("ideas") && !doc.body.classList.contains("home"));
  assert.deepEqual(asked, ["/api/ideas"]);
  env.location.hash = "#/";
  app.route();
  assert.equal(doc.byId["ideas-link"].attrs["aria-current"], undefined);
  assert.ok(doc.byId.ideas.classList.contains("hidden"));
  assert.ok(!doc.byId.main.classList.contains("hidden") && !doc.body.classList.contains("ideas"));
  assert.deepEqual(asked, ["/api/ideas"]);
});

test("the script writes no markup and sets no style attribute", () => {
  const js = fs.readFileSync(path.join(STATIC, "ideas.js"), "utf8");
  for (const bad of ["innerHTML", "insertAdjacentHTML", 'setAttribute("style"', "setAttribute('style'"])
    assert.ok(!js.includes(bad), bad);
});

/* ---- SPEC-0789: links, `Open its run` and `Add to queue` in the idea view ---- */
const N = require(path.join(STATIC, "worknames.js"));

test("an idea id is a link; other words are text, and so is a merge's name", () => {
  const doc = new Document([]);
  const a = N.ideaLink(doc, "IDEA-007");
  assert.deepEqual([a.tag, a.href, a.textContent], ["a", "#/ideas/IDEA-007", "IDEA-007"]);
  for (const no of ["no idea", "none", "not recorded", "IDEA-", "IDEA-1x", "SPEC-0001"]) {
    const t = N.ideaLink(doc, no);
    assert.deepEqual([t.nodeType === 1, t.textContent], [false, no], no);
  }
  const links = (n) => n.find((e) => e.tag === "a");
  const both = N.nameNode(doc, { idea_id: "IDEA-2", spec_id: "SPEC-0003" }, "", "b", true);
  assert.equal(both.textContent, "IDEA-2 / SPEC-0003");
  assert.deepEqual(links(both).map((e) => e.textContent), ["IDEA-2"]);      // the " /" stays outside
  assert.equal(links(N.nameNode(doc, { idea_id: "IDEA-2" }, "", "b")).length, 0);   // off by default
  assert.equal(links(N.nameNode(doc, {}, "", "b", true)).length, 0);
  assert.equal(links(N.nameNode(doc, { kind: "merge", idea_id: "IDEA-2" }, "IDEA-2", "b", true)).length, 0);
});

function ideaDoc() {
  const spec = (id, more) => linked(id, "accepted", more);
  return listDoc({
    specs: { "SPEC-0001": { title: "an epic", status: "accepted", kind: "epic" } },
    ideas: [
      row(1, { runs: [run("GATING", { id: "c-2" }), run("MERGED", { id: "c-1", day: "2026-12-01" })],
               epic: "SPEC-0001", epic_project: "Meta Tools",
               after: ["IDEA-2", "SPEC-0005", "SPEC-0006", "SPEC-0007", "SPEC-0008", "IDEA-999"] }),
      row(2, { epic: "conflict", epic_project: "none", after: "unknown" }),
      row(3, { spec: spec("SPEC-0005") }),
      row(4, { spec: spec("SPEC-0004", "SPEC-0006") }),
      row(5, { spec: spec("SPEC-0007") }), row(6, { spec: spec("SPEC-0007") }),
      row(7, { spec: spec("SPEC-0001"), bucket: "in-flight" }),
      row(8, { epic: "SPEC-0009", after: "none" })] });
}
const anchors = (host) => host.find((e) => e.tag === "a").map((a) => [a.textContent, a.href]);
/* the detail document of a list row, as GET /api/ideas/<id> gives it */
function detailOf(r) {
  const waits = Array.isArray(r.after) && !r.after.length ? "none" : Array.isArray(r.after)
    ? r.after.map((ref) => ({ ref, ref_kind: ref.startsWith("IDEA") ? "idea" : "spec", project: "Meta-Tools" })) : r.after;
  return { ...r, built_at: "none", summary: "none", open_questions: [], resolved_questions: [], log: [],
           prerequisites: waits, waited_on_by: [] };
}
const detailFor = (rows, path_) => detailOf(rows.find((r) => path_ === "/api/ideas/" + r.id));
/* the side column of the reader: a section by its heading, and a Details row by its name */
const section = (p, name) => p.host.find((e) => e.tag === "section" && e.children[0].textContent === name)[0];
const lines = (p, name) => (section(p, name) ? section(p, name).find((e) => e.tag === "li").map((li) => li.textContent) : null);
const fact = (p, name) => (lines(p, "Details").find((l) => l.startsWith(name + " ")) || "").slice(name.length + 1);
const roads = (p) => anchors(p.one("idea")).filter((a) => a[1].startsWith("#/roadmap"));

test("the idea view links its runs, its epic and the prerequisites that name an idea", async () => {
  const p = page("#/ideas/IDEA-001", (path_) => answer(200, path_ === "/api/ideas" ? ideaDoc() : detailFor(ideaDoc().ideas, path_)));
  await p.go("#/ideas/IDEA-001");
  assert.deepEqual(anchors(section(p, "Queue runs")), [["Dec 27", "#/c/c-2"], ["Dec 1", "#/c/c-1"]]);
  assert.deepEqual(lines(p, "Queue runs"), ["Dec 27 gating, c-2", "Dec 1 merged, c-1"]);
  assert.deepEqual(roads(p), [["SPEC-0001", "#/roadmap/Meta%20Tools/SPEC-0001"]]);
  assert.deepEqual(anchors(section(p, "Waits for")).map((a) => a[1]),            // by id and by via
                   ["#/ideas/IDEA-002", "#/ideas/IDEA-003", "#/ideas/IDEA-004"]);
  assert.deepEqual(lines(p, "Waits for").slice(3), ["SPEC-0007 not found", "SPEC-0008 not found", "IDEA-999 not found"]);

  await p.go("#/ideas/IDEA-002");
  assert.deepEqual([fact(p, "Queue runs"), fact(p, "Epic"), fact(p, "Waits for")], ["none", "conflicting", "not recorded"]);
  assert.equal(anchors(p.one("side")).length, 0);

  await p.go("#/ideas/IDEA-007");                       // the idea's own spec is an epic
  assert.deepEqual(roads(p), [["SPEC-0001", "#/roadmap/Meta-Tools/SPEC-0001"]]);
  await p.go("#/ideas/IDEA-008");                       // a build without `epic_project`; no prerequisite
  assert.deepEqual(lines(p, "Epic"), ["SPEC-0009 not found"]);
  assert.equal(fact(p, "Waits for"), "nothing");
  assert.equal(roads(p).length, 0);
  await p.go("#/ideas/IDEA-003");
  assert.equal(fact(p, "Epic"), "not recorded");       // the row names none
});

test("a live run gives `Open its run`, and `Add to queue` is offered only where the table says", async () => {
  const cases = [
    [{}, true, false], [{ bucket: "in-flight" }, true, false], [{ bucket: "built" }, false, false],
    [{ bucket: "dropped" }, false, false], [{ spec: "no spec link" }, false, false],
    [{ spec: linked("SPEC-0002", "accepted") }, false, false], [{ spec: "SPEC-0002 unmerged" }, false, false],
    [{ runs: [run("PARKED", { id: "c 1" })] }, false, true], [{ runs: [run("MERGED"), run("ABANDONED")] }, true, false]];
  for (const [more, offered, live] of cases) {
    const why = JSON.stringify(more);
    assert.equal(IDEAS.offered(row(1, more)), offered, why);
    const doc = new Document(["ideas"]), offers = [];
    const node = doc.createElement("div");
    const control = { node, offer: (on) => offers.push(on), shows: () => offers[offers.length - 1] };
    const env = { location: { hash: "#/ideas/IDEA-001" }, now: () => NOW, visibility: () => "visible",
                  setTimeout: () => 1, clearTimeout() {} };
    const ctl = IDEAS.createIdeas({ doc, env, queueControl: () => control,
                                    request: async () => answer(200, listDoc({ ideas: [row(1, more)] })) });
    ctl.route(env.location.hash);
    await flush();
    const host = doc.byId.ideas;
    assert.equal(offers[offers.length - 1], offered, why);
    assert.equal(host.contains(node), offered, why);
    const open = host.find((e) => e.textContent === "Open its run" && e.tag === "a");
    assert.deepEqual(open.map((a) => a.href), live ? ["#/c/c%201"] : [], why);
  }
});

/* the whole app, so the control is the real `ideaQueueControl`, over a faked fetch */
function queueApp(applyReply) {
  const { createApp } = require(path.join(STATIC, "app.js"));
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const doc = new Document([...html.matchAll(/ id="([\w-]+)"/g)].map((m) => m[1]));
  const clock = new Clock(NOW), asked = [];
  const t = { doc, clock, asked, added: false, plan: null };
  const reply = (status, body) => ({ status, headers: { get: () => null }, json: async () => body });
  const env = { document: doc, location: { hash: "#/ideas/IDEA-001" }, now: () => clock.now(),
                visibility: () => "visible", csrf: () => "c1",
                setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id),
                fetch: async (u, o) => {
                  asked.push([u, o && o.body]);
                  if (u.endsWith("/plan")) return t.plan || reply(200, { summary: "Add the idea", effects: ["A slot is free."], plan_token: "7.tok" });
                  if (u.endsWith("/apply")) { t.added = true; return applyReply ? applyReply() : reply(200, { campaign: "c-new" }); }
                  const rows = [row(1, t.added ? { bucket: "in-flight", runs: [run("QUEUED", { id: "c-new" })] } : {}), row(2, {})];
                  if (u === "/api/ideas") return reply(200, listDoc({ ideas: rows }));
                  return reply(200, detailFor(rows, u));
                } };
  const app = createApp(env);
  Object.assign(t, { env, app, reply });
  t.host = () => doc.byId.ideas;
  t.button = (text) => t.host().find((e) => e.tag === "button" && e.textContent === text)[0];
  t.click = async (text) => { t.button(text).listeners.click.forEach((f) => f({})); await flush(); await flush(); };
  t.lists = () => asked.filter((a) => a[0] === "/api/ideas").length;
  t.go = async (hash) => { env.location.hash = hash; app.route(); await flush(); };
  return t;
}

test("preview, confirm and message through the real control; then no second `Add to queue`", async () => {
  const t = queueApp();
  t.app.start();
  await flush(); await flush();
  await t.click("Add to queue");
  assert.match(t.host().textContent, /Add the idea.*A slot is free\./);
  const confirm = t.button("Confirm");
  assert.ok(confirm);

  /* a redraw keeps the preview, the node and the focus */
  confirm.focus();
  const before = t.lists();
  t.clock.advance(16000);
  await flush(); await flush();
  assert.ok(t.lists() > before);
  assert.equal(t.button("Confirm"), confirm);
  assert.equal(t.doc.activeElement, confirm);
  t.doc.listeners.keydown.forEach((f) => f({ key: "]", preventDefault() {} }));
  assert.equal(t.button("Confirm"), confirm);
  assert.equal(t.doc.activeElement, confirm);

  const lists = t.lists();
  await t.click("Confirm");
  assert.equal(t.asked.filter((a) => a[0] === "/api/ideas/IDEA-001/apply").length, 1);
  assert.equal(t.lists(), lists + 1, "the list is asked for again at once");
  assert.match(t.host().textContent, /Added to queue as c-new/);
  assert.equal(t.button("Add to queue"), undefined);
  assert.ok(t.host().find((e) => e.tag === "a" && e.textContent === "Open its run").length);

  await t.go("#/ideas/IDEA-002");                       // another idea places its own control
  assert.doesNotMatch(t.host().textContent, /c-new/);
  assert.ok(t.button("Add to queue"));
  await t.go("#/ideas/IDEA-001");
  assert.equal(t.button("Add to queue"), undefined);

  const road = t.app.ideaQueueControl("IDEA-001", () => {});    // what the roadmap would hold
  road.offer(true);
  assert.equal(road.node.find((e) => e.textContent === "Add to queue").length, 0);
});

test("an add that lands while the list is being read asks for it once more", async () => {
  const doc = new Document(["ideas"]), pending = [];
  let applied = null, asked = 0;
  const node = doc.createElement("div");
  const env = { location: { hash: "#/ideas/IDEA-001" }, now: () => NOW, visibility: () => "visible",
                setTimeout: () => 1, clearTimeout() {} };
  const list = () => answer(200, listDoc({ ideas: [row(1, { after: [], runs: [run("MERGED", { id: "c-old", day: "unknown" })] })] }));
  const ctl = IDEAS.createIdeas({ doc, env,
    request: (path_) => {
      if (path_ !== "/api/ideas") return Promise.resolve(answer(200, detailFor(list().val.ideas, path_)));
      asked += 1;
      return new Promise((r) => pending.push(r));
    },
    queueControl: (id, on) => { applied = on; return { node, offer() {}, shows: () => true }; } });
  ctl.route(env.location.hash);
  pending.shift()(list());
  await flush();
  const host = doc.byId.ideas;
  /* a run with no day is named by its campaign; an empty `after` reads "none" */
  assert.deepEqual(host.find((e) => e.tag === "a" && e.href === "#/c/c-old").map((a) => a.textContent), ["c-old"]);
  assert.match(host.textContent, /Waits for nothing/);

  ctl.visibility(false);                              // a read is in flight
  assert.equal(asked, 2);
  applied();
  assert.equal(asked, 2, "not beside the one in flight");
  pending.shift()(list());
  await flush();
  assert.equal(asked, 3);
  pending.shift()(list());
  await flush();
  assert.equal(asked, 3, "only once more");
});

test("a refusal from the preview is shown as it was said, and cancel drops a preview", async () => {
  const t = queueApp();
  t.app.start();
  await flush(); await flush();
  await t.click("Add to queue");
  await t.click("Cancel");
  assert.equal(t.button("Confirm"), undefined);
  assert.ok(t.button("Add to queue"));
  t.plan = t.reply(409, { status: "refused", error: "a spec claims this idea" });
  await t.click("Add to queue");
  assert.match(t.host().textContent, /No longer applicable: a spec claims this idea/);
  assert.equal(t.asked.filter((a) => a[0].endsWith("/apply")).length, 0);
});

/* SPEC-0800 */
function mapped(maps, more) {
  return page("#/ideas", (p) => p.startsWith("/api/ideas/map/") ? answer(404, { error: "not found" })
    : p.startsWith("/api/ideas/") ? detail(p.slice("/api/ideas/".length))
    : answer(200, listDoc({ maps, ...more }), { ETag: '"a"' }));
}
const sysmaps = (p) => p.by("sysmap").map((a) => [a.textContent, a.href]);
const aMap = { title: "t", parts: [] };

/* SPEC-0817: the group at the right end of the project row */
const group = (p) => p.one("maps");
const shownGroup = (p) => !group(p).classList.contains("hidden");
const boxed = (p) => group(p).children.map((b) => [b.tag, b.classList.contains("sysmaps"), b.children.map((c) => [c.tag, c.textContent])]);

test("the System map group: nothing without a map, one link for a chosen project, a box of names under All", async () => {
  for (const maps of [undefined, {}]) {
    const none = mapped(maps);
    await none.go("#/ideas");
    assert.deepEqual([shownGroup(none), group(none).children.length, sysmaps(none)], [false, 0, []]);
  }

  const one = mapped({ "Meta-Tools": aMap });
  await one.go("#/ideas");
  assert.equal(shownGroup(one), true);
  assert.deepEqual(boxed(one), [["span", true, [["span", "System map"], ["a", "Meta-Tools"]]]]);
  assert.deepEqual(sysmaps(one), [["Meta-Tools", "#/ideas/map/Meta-Tools"]]);
  one.one("projects").children[1].click();                     /* jerome has no map */
  assert.deepEqual([shownGroup(one), group(one).children.length, sysmaps(one)], [false, 0, []]);
  one.one("projects").children[2].click();                     /* Meta-Tools */
  assert.equal(shownGroup(one), true);
  assert.deepEqual(boxed(one), [["span", true, [["a", "System map"]]]]);
  assert.deepEqual(sysmaps(one), [["System map", "#/ideas/map/Meta-Tools"]]);

  const two = mapped({ "Meta-Tools": aMap, jerome: aMap });
  await two.go("#/ideas");
  assert.deepEqual(boxed(two), [["span", true, [["span", "System map"], ["a", "jerome"], ["a", "Meta-Tools"]]]]);
  assert.deepEqual(sysmaps(two), [["jerome", "#/ideas/map/jerome"], ["Meta-Tools", "#/ideas/map/Meta-Tools"]]);
  two.one("projects").children[1].click();
  assert.deepEqual(sysmaps(two), [["System map", "#/ideas/map/jerome"]]);
});

test("the System map group stands in the project row with the overview, an idea and a map", async () => {
  const p = mapped({ jerome: aMap, "Meta-Tools": aMap });
  await p.go("#/ideas");
  const row = p.host.children[0];
  assert.ok(row.classList.contains("prow"));
  assert.deepEqual(row.children, [p.one("projects"), group(p)]);
  assert.deepEqual([group(p).tag, group(p).attrs.role, group(p).attrs["aria-label"]], ["div", "group", "System map"]);
  assert.equal(p.one("projects").find((e) => e.classList.contains("sysmap")).length, 0);
  for (const [hash, open] of [["#/ideas", "over"], ["#/ideas/IDEA-001", "idea"], ["#/ideas/map/jerome", "mapv"]]) {
    await p.go(hash);
    assert.ok(p.one(open), hash);
    assert.equal(shownGroup(p), true, hash);
    assert.equal(group(p).find((e) => e.classList.contains("sysmap")).length, 2, hash);
    assert.equal(p.by("sysmap").length, 2, hash);              /* none anywhere else */
    assert.equal(p.by("oh").length, 0, hash);
  }
  await p.go("#/ideas");
  assert.deepEqual(p.one("over").children.map((c) => c.tag), ["h1", "div"]);
});

test("the System map group is empty and hidden until the list has loaded", async () => {
  const p = page("#/ideas", () => answer(503, { loading: true }));
  await p.go("#/ideas");
  assert.ok(p.one("empty"));
  assert.deepEqual([shownGroup(p), group(p).children.length], [false, 0]);
});

test("a redraw keeps the focus on a system map link", async () => {
  const p = mapped({ jerome: aMap, "Meta-Tools": aMap });
  await p.go("#/ideas");
  const before = p.by("sysmap")[1];
  before.focus();
  await p.go("#/ideas/IDEA-001");                              /* draws the group again */
  const after = p.by("sysmap")[1];
  assert.notEqual(after, before);
  assert.equal(p.doc.activeElement, after);
  assert.equal(after.href, "#/ideas/map/Meta-Tools");
});

test("a project name with HTML shows as characters in the System map group", async () => {
  const name = "<img src=x onerror=alert(1)>";
  const p = mapped({ [name]: aMap });
  await p.go("#/ideas");
  assert.deepEqual(sysmaps(p), [[name, "#/ideas/map/" + encodeURIComponent(name)]]);
  assert.equal(p.host.find((e) => e.tag === "img").length, 0);
});

test("a map address opens the map in the ideas view, and Escape leaves it", async () => {
  const p = mapped({});
  assert.equal(await p.go("#/ideas/map/no%20such"), true);
  assert.equal(p.one("mapv").textContent, "No system map for no such.");
  assert.ok(p.asked.some((a) => a[0] === "/api/ideas/map/no%20such"));
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/ideas");
  assert.equal(p.one("mapv"), undefined);
  assert.equal(await p.go("#/elsewhere"), false);
});

test("a box for each class, unticked at first; the projects row and the tabs follow them", async () => {
  const p = page("#/ideas", () => answer(200, listDoc({ ideas: classes() }), { ETag: '"a"' }));
  await p.go("#/ideas");
  const boxes = () => p.host.find((e) => e.tag === "input" && e.attrs.type === "checkbox");
  const projects = () => p.one("projects").children.map((b) => b.textContent);
  const numbers = () => tabs(p).map((t) => t.textContent);
  const tick = (k, on) => { const b = boxes()[k]; b.checked = on; b.fire("change"); };
  assert.equal(p.one("sub").textContent, "Include 2 post-merge checksInclude 1 failed checksInclude 1 review follow-ups");
  assert.deepEqual(boxes().map((b) => b.checked), [false, false, false]);
  assert.deepEqual(projects(), ["All projects 2 open", "jerome 1 open", "Meta-Tools 1 open"]);
  assert.deepEqual(numbers(), ["Open 2", "In flight 0", "Built 4", "Dropped 4"]);
  tick(0, true);
  assert.deepEqual(p.rows(), ["IDEA-001", "IDEA-002", "IDEA-013", "IDEA-014"]);
  assert.deepEqual(projects(), ["All projects 4 open", "jerome 2 open", "Meta-Tools 2 open"]);
  assert.deepEqual(numbers(), ["Open 4", "In flight 0", "Built 4", "Dropped 4"]);
  tabs(p)[2].click();                                  // a tick holds in every tab
  assert.deepEqual(p.rows(), ["IDEA-005", "IDEA-006"]);
  assert.deepEqual(boxes().map((b) => b.checked), [true, false, false]);
  tick(0, false);
  assert.deepEqual(p.rows(), ["IDEA-005"]);
  assert.deepEqual(numbers(), ["Open 2", "In flight 0", "Built 4", "Dropped 4"]);
  tabs(p)[1].click();
  assert.equal(boxes().length, 0);
});

test("a generated idea opened by its address ticks its class's box and is listed", async () => {
  for (const [id, words, k] of [["IDEA-002", "post-merge checks", 0], ["IDEA-007", "failed checks", 1],
                                ["IDEA-012", "review follow-ups", 2]]) {
    for (const fresh of [true, false]) {
      const hash = "#/ideas/" + id;
      const p = page(fresh ? hash : "#/ideas", () => answer(200, listDoc({ ideas: classes() }), { ETag: '"a"' }));
      if (!fresh) await p.go("#/ideas");
      await p.go(hash);
      assert.ok(p.rows().includes(id), id + " " + words);
      const boxes = p.host.find((e) => e.tag === "input" && e.attrs.type === "checkbox");
      assert.deepEqual(boxes.map((b) => b.checked), [0, 1, 2].map((x) => x === k), id);
    }
  }
});

test("SPEC-0869: an empty list carries the first step, and today's text without one", async () => {
  let step = { stage: "idea", text: "Capture an idea", commands: ['nw idea capture "TITLE" --project quill'] };
  const none = () => answer(200, listDoc({ ideas: [] }), { ETag: '"e"' });
  const p = page("#/ideas", none, { firstStep: () => step });
  await p.go("#/ideas");
  assert.equal(p.one("empty").textContent, "No ideas here." + step.text + step.commands[0]);
  assert.equal(p.one("first-step").find((e) => e.tag === "code")[0].textContent, step.commands[0]);
  step = null;
  p.ctl.repaint();
  assert.equal(p.one("empty").textContent, "No ideas here.");
  step = { error: "OSError: x" };
  p.ctl.repaint();
  assert.equal(p.one("empty").textContent, "No ideas here.");

  const plain = page("#/ideas", none);
  await plain.go("#/ideas");
  assert.equal(plain.one("empty").textContent, "No ideas here.");

  const full = page("#/ideas", undefined, { firstStep: () => ({ text: "Queue it", commands: ["x"] }) });
  await full.go("#/ideas");
  assert.equal(full.one("first-step"), undefined, "only under the empty line");
});

// SPEC-0894: what nw did, on the page
const closedCare = (date) => ({ closed: { date, text: "Closed by nw on " + date + ": already built by SPEC-0002" }, ask: null, checked: null });
const askCare = (date, cls = "partly built") => ({ closed: null, ask: { date, class: cls, evidence: "Half of it is there" }, checked: null });
const checkedCare = (date) => ({ closed: null, ask: null, checked: { date, class: "still wanted" } });

function careRows() {
  return [row(1, { bucket: "dropped", state: "DROPPED", care: closedCare("2026-12-20") }),
          row(2, { care: askCare("2026-12-21") }),
          row(3, { bucket: "built", care: closedCare("2026-12-26"), spec: linked("SPEC-0002", "done") }),
          row(4, { project: "jerome", care: askCare("none", "settled") }),
          row(5, { care: checkedCare("2026-12-25") }), row(6, { care: "none" }),
          row(7, { care: askCare("2026-12-24"), origin: "review-leftover x" }), row(8, {})];
}

test("the two filters: counts, order, project, search and what does not apply to them", () => {
  const m = IDEAS.model({ specs: SPECS, ideas: careRows() });
  const list = (more) => IDEAS.listing(m, view(more));
  const counts = (l) => l.filters.map((f) => f.name + " " + f.count);
  assert.deepEqual(counts(list()), ["Closed by nw 2", "nw asks 3"]);
  assert.equal(list().care, null);
  for (const b of ["open", "built", "dropped"]) assert.deepEqual(counts(list({ b })), ["Closed by nw 2", "nw asks 3"]);
  assert.deepEqual(ids(list({ care: "closed" })), ["IDEA-003", "IDEA-001"]);
  /* newest first, no date last; the unticked box and a state pill do not apply */
  const asks = list({ care: "ask", g: "wait", b: "built" });
  assert.deepEqual(ids(asks), ["IDEA-007", "IDEA-002", "IDEA-004"]);
  assert.deepEqual([asks.boxes, asks.groups, asks.group], [[], [], null]);
  assert.deepEqual(counts(list({ p: "jerome" })), ["nw asks 1"]);           // zero is not shown
  assert.deepEqual(counts(list({ q: "idea 3" })), ["Closed by nw 1"]);
  /* the last idea leaving the list leaves the filter, but not while a search is still out */
  assert.equal(list({ care: "closed", p: "jerome" }).care, null);
  assert.equal(list({ care: "closed", q: "zzz", ids: new Set() }).care, null);
  assert.equal(list({ care: "closed", q: "zzz" }).care, "closed");
  assert.deepEqual(counts(IDEAS.listing(IDEAS.model({ ideas: [row(1, {})] }), view())), []);   // a saved build
});

test("pressing a filter, another one, a tab, and opening an idea outside it", async () => {
  const p = page("#/ideas", (u) => u.startsWith("/api/ideas/") ? answer(404, {})
    : answer(200, listDoc({ ideas: careRows() }), { ETag: '"a"' }));
  await p.go("#/ideas");
  const buttons = () => p.host.find((e) => e.tag === "button");
  const button = (text) => buttons().find((b) => b.textContent.trim() === text);
  const press = (text) => button(text).listeners.click.forEach((f) => f({}));
  const pressed = () => buttons().filter((b) => b.attrs["aria-pressed"] === "true").map((b) => b.textContent.trim());
  const open = p.rows();
  assert.deepEqual(pressed(), ["Open 5"]);
  press("Closed by nw 2");
  assert.deepEqual(p.rows(), ["IDEA-003", "IDEA-001"]);
  assert.deepEqual(pressed(), ["Closed by nw 2"]);
  press("nw asks 3");                                   // the other replaces it
  assert.deepEqual(pressed(), ["nw asks 3"]);
  press("nw asks 3");                                   // again: back to the tab
  assert.deepEqual([p.rows(), pressed()], [open, ["Open 5"]]);
  press("nw asks 3");
  press("Built 1");
  assert.deepEqual([p.rows(), pressed()], [["IDEA-003"], ["Built 1"]]);
  press("Closed by nw 2");
  await p.go("#/ideas/IDEA-001");                       // in the filtered list: it stays
  assert.deepEqual(pressed(), ["Closed by nw 2"]);
  await p.go("#/ideas/IDEA-008");
  assert.deepEqual(pressed(), ["Open 5"]);
});

test("the feed says what nw did, and follows the chosen project", async () => {
  const act = (kind, id, more) => ({ when: "2026-12-27", kind, id, text: "x", ...more });
  const activity = [act("nw-closed", "IDEA-001"), act("nw-asks", "IDEA-002"),
    act("nw-checked", "none", { project: "Meta-Tools", count: 2, text: "nw checked 2 ideas; nothing closed or asked" }),
    act("nw-checked", "none", { project: "jerome", count: 1, text: "nw checked 1 idea; nothing closed or asked" })];
  const p = page("#/ideas", () => answer(200, listDoc({ ideas: careRows(), activity })));
  await p.go("#/ideas");
  const feed = () => p.one("act");
  const lines = () => feed().find((e) => e.classList.contains("checked")).map((e) => e.textContent);
  assert.match(feed().textContent, /Dec 27closed by nwidea 1IDEA-001.*nw asksidea 2IDEA-002/);
  assert.equal(feed().find((e) => e.tag === "a").length, 2);                 // the counts are not links
  assert.deepEqual(lines(), ["nw checked 2 ideas; nothing closed or askedMeta-Tools",
                             "nw checked 1 idea; nothing closed or askedjerome"]);
  p.press("]");                                          // jerome, the first project
  assert.deepEqual(lines(), ["nw checked 1 idea; nothing closed or askedjerome"]);
  assert.equal(feed().find((e) => e.tag === "a").length, 0);
});

/* the whole app, so the buttons are the real care control, over a faked fetch */
function careApp(care, more) {
  const { createApp } = require(path.join(STATIC, "app.js"));
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const doc = new Document([...html.matchAll(/ id="([\w-]+)"/g)].map((m) => m[1]));
  const clock = new Clock(NOW), posted = [];
  const t = { doc, clock, posted, care, planStatus: 200, applyStatus: 200, lists: 0, details: 0, rev: 1 };
  const reply = (status, body) => ({ status, headers: { get: () => null }, json: async () => body });
  const env = { document: doc, location: { hash: "#/ideas/IDEA-001" }, now: () => clock.now(),
                visibility: () => "visible", csrf: () => "c1",
                setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id),
                fetch: async (u, o) => {
                  if (/\/plan$/.test(u)) {
                    posted.push([u, JSON.parse(o.body)]);
                    if (t.planStatus !== 200) return reply(t.planStatus, { error: "it has a live campaign" });
                    return reply(200, { summary: "Do it to the idea", effects: ["One effect."], plan_token: "7.tok" });
                  }
                  if (/\/apply$/.test(u)) {
                    posted.push([u, JSON.parse(o.body)]);
                    return reply(t.applyStatus, t.applyStatus === 200 ? { summary: "IDEA-001 is done" } : { error: "not today" });
                  }
                  const rows = [row(1, { care: t.care, ...more })];
                  if (u === "/api/ideas") { t.lists += 1; return reply(200, listDoc({ ideas: rows, rev: t.rev })); }
                  t.details += 1;
                  return reply(200, detailFor(rows, u));
                } };
  const app = createApp(env);
  t.host = () => doc.byId.ideas;
  t.button = (text) => t.host().find((e) => e.tag === "button" && e.textContent === text)[0];
  t.click = async (text) => { t.button(text).listeners.click.forEach((f) => f({})); await flush(); await flush(); };
  t.go = async () => { app.route(); await flush(); await flush(); };
  t.redraw = async () => { t.rev += 1; clock.advance(15000); await flush(); await flush(); };
  t.note = () => t.host().find((e) => e.tag === "p" && e.classList.contains("care")).map((e) => e.textContent);
  return t;
}

test("Close and Keep open are previewed, then confirmed, across a redraw", async () => {
  const t = careApp(askCare("2026-12-21"));
  await t.go();
  assert.ok(t.button("Close") && t.button("Keep open") && !t.button("Undo"));
  await t.click("Keep open");
  assert.deepEqual(t.posted, [["/api/care/IDEA-001/plan", { form: "keep" }]]);
  assert.match(t.host().textContent, /Do it to the ideaOne effect\./);
  const confirm = t.button("Confirm");
  confirm.focus();
  const lists = t.lists;
  await t.redraw();
  assert.ok(t.lists > lists);
  assert.equal(t.button("Confirm"), confirm);             // the same node, not rebuilt
  assert.equal(t.doc.activeElement, confirm);
  await t.click("Cancel");
  assert.ok(!t.button("Confirm") && t.button("Keep open"));
  assert.equal(t.posted.length, 1);
  await t.click("Close");
  const before = { lists: t.lists, details: t.details };
  t.rev += 1;
  await t.click("Confirm");
  assert.deepEqual(t.posted.slice(1), [["/api/care/IDEA-001/plan", { form: "close" }],
    ["/api/care/IDEA-001/apply", { form: "close", plan_token: "7.tok" }]]);
  assert.ok(t.lists > before.lists && t.details > before.details);      // both loaded again
  assert.match(t.host().textContent, /IDEA-001 is done/);
  assert.ok(!t.button("Close") && !t.button("Keep open"));             // the old list still asks
  await t.redraw();
  assert.match(t.host().textContent, /IDEA-001 is done/);
});

test("Undo, a refused apply, and rows with nothing to do", async () => {
  const t = careApp(closedCare("2026-12-26"), { bucket: "dropped", state: "DROPPED" });
  await t.go();
  assert.ok(t.button("Undo") && !t.button("Close"));
  t.applyStatus = 409;
  await t.click("Undo");
  await t.click("Confirm");
  assert.deepEqual(t.posted.map((p) => p[1].form), ["undo", "undo"]);
  assert.match(t.host().textContent, /not today/);
  assert.ok(t.button("Undo"));
  t.care = "none";                                         // undone elsewhere
  await t.redraw();
  assert.ok(!t.button("Undo"));
  for (const care of ["none", undefined, checkedCare("2026-12-25")]) {
    const other = careApp(care);
    await other.go();
    assert.ok(!other.button("Undo") && !other.button("Close") && !other.button("Keep open"));
  }
});

test("the note under the title: one line, the first that applies", async () => {
  const note = async (care, more) => { const t = careApp(care, more); await t.go(); return [t.note(), t.host().textContent]; };
  const built = { bucket: "built", spec: linked("SPEC-0002", "done") };
  const [closed, text] = await note({ ...closedCare("2026-12-26"), ask: askCare("2026-12-21").ask }, built);
  assert.deepEqual(closed, ["Closed by nw on 2026-12-26: already built by SPEC-0002"]);
  assert.doesNotMatch(text, /Already built as/);
  assert.match(text, /idea 1Closed by nw on/);              // right under the title
  assert.match((await note("none", built))[1], /Already built as SPEC-0002\./);
  assert.deepEqual((await note(askCare("2026-12-21")))[0],
    ["nw asks: close this idea? Last check on 2026-12-21: partly built. Half of it is there"]);
  for (const care of [askCare("2026-12-21", "settled"), askCare("none")])
    assert.deepEqual((await note(care))[0], ["nw asks: close this idea? Half of it is there"]);
  assert.deepEqual((await note(checkedCare("2026-12-25")))[0], ["Last check by nw on 2026-12-25: still wanted."]);
  assert.deepEqual((await note(checkedCare("2026-12-25"), { bucket: "in-flight" }))[0],
    ["Last check by nw on 2026-12-25: still wanted."]);
  for (const bucket of ["built", "dropped"])
    assert.deepEqual((await note(checkedCare("2026-12-25"), { bucket }))[0], []);
  assert.deepEqual((await note(undefined))[0], []);       // a saved build
});

test("a refused preview says why, and a preview goes when the list stops asking", async () => {
  const t = careApp(askCare("2026-12-21"));
  await t.go();
  t.planStatus = 409;
  await t.click("Close");
  assert.match(t.host().textContent, /it has a live campaign/);
  assert.ok(!t.button("Confirm") && t.button("Close"));
  t.planStatus = 200;
  await t.click("Close");
  assert.ok(t.button("Confirm"));
  assert.doesNotMatch(t.host().textContent, /live campaign/);
  t.care = "none";
  await t.redraw();
  assert.ok(!t.button("Confirm") && !t.button("Close") && !t.button("Keep open"));
  assert.equal(t.posted.length, 2);                        // nothing was applied
});

// SPEC-0898: the proposals
const prop = (kind, date = "2026-12-22", more) => ({ kind, value: "v-" + kind, title: "", why: "seen", date, ...more });
const proposedCare = (...proposals) => ({ closed: null, ask: null, checked: null, proposals });

test("`nw asks` holds each idea with a question or a proposal once, newest first", () => {
  const rows = [
    row(1, { care: { ...askCare("2026-12-20"), proposals: [prop("epic", "2026-12-25"), prop("duplicate", "none")] } }),
    row(2, { care: proposedCare(prop("project", "2026-12-23")) }),
    row(3, { care: proposedCare(prop("duplicate", "none")) }),
    row(4, { project: "jerome", care: proposedCare(prop("project", "2026-12-21"), prop("duplicate", "2026-12-26")) }),
    row(5, { care: { ...askCare("2026-12-24"), proposals: [] } }),
    row(6, { care: proposedCare() }), row(7, { care: askCare("2026-12-22") })];
  const m = IDEAS.model({ specs: SPECS, ideas: rows });
  const list = (more) => IDEAS.listing(m, view(more));
  assert.deepEqual(list().filters.map((f) => f.name + " " + f.count), ["nw asks 6"]);
  assert.deepEqual(ids(list({ care: "ask" })),
                   ["IDEA-004", "IDEA-001", "IDEA-005", "IDEA-002", "IDEA-007", "IDEA-003"]);
  assert.deepEqual(list({ p: "jerome" }).filters.map((f) => f.count), [1]);
  assert.deepEqual(ids(list({ care: "ask", p: "jerome" })), ["IDEA-004"]);
});

const all = [prop("project", "2026-12-22", { value: "Meta-Tools", why: "About the tools, see IDEA-001." }),
             prop("epic", "2026-12-22", { value: "SPEC-0001", title: "an epic", why: "It is a part." }),
             prop("duplicate", "2026-12-22", { value: "IDEA-002", title: "idea 2", why: "*Same* [[https://x.test][work]] <b>x</b>" })];

test("one line per proposal under the title, after the question's, as text with ids as links", async () => {
  const t = careApp({ ...askCare("2026-12-21", "settled"), proposals: all }, {});
  await t.go();
  assert.deepEqual(t.note(), [
    "nw asks: close this idea? Half of it is there",
    "nw proposes the project Meta-Tools. About the tools, see IDEA-001.",
    "nw proposes the epic SPEC-0001 (an epic). It is a part.",
    "nw proposes: this repeats IDEA-002 (idea 2). Accepting closes this idea. *Same* [[https://x.test][work]] <b>x</b>"]);
  assert.match(t.host().textContent, /idea 1nw asks: close this idea\?/);        // right under the title
  const notes = t.host().find((e) => e.tag === "p" && e.classList.contains("care"));
  const inner = (tag) => notes.flatMap((p) => p.find((e) => e.tag === tag));
  assert.deepEqual(inner("b").concat(inner("code")), []);
  assert.ok(inner("a").every((a) => !/x\.test/.test(a.href)));
  assert.ok(notes[1].find((e) => e.textContent === "IDEA-001" && e.classList.contains("ref")).length);
  const alone = careApp(proposedCare(all[0]));
  await alone.go();
  assert.equal(alone.note().length, 1);
});

test("a row without `care.proposals` shows no proposal line or button", async () => {
  for (const care of [askCare("2026-12-21"), checkedCare("2026-12-25"), "none", undefined]) {
    const t = careApp(care);
    await t.go();
    assert.doesNotMatch(t.host().textContent, /nw proposes|Accept |Reject /);
  }
});

test("Accept and Reject are offered per proposal, previewed, then confirmed across a redraw", async () => {
  const t = careApp({ ...askCare("2026-12-21"), proposals: all });
  await t.go();
  const acts = () => t.host().find((e) => e.tag === "button" && e.classList.contains("care-go"))
    .map((b) => b.textContent);
  const every = ["Close", "Keep open", "Accept project", "Reject project", "Accept epic", "Reject epic",
                 "Accept duplicate", "Reject duplicate"];
  assert.deepEqual(acts(), every);
  for (const [label, form] of [["Accept project", "accept-project"], ["Reject project", "reject-project"],
                               ["Accept epic", "accept-epic"], ["Reject epic", "reject-epic"],
                               ["Accept duplicate", "accept-duplicate"], ["Reject duplicate", "reject-duplicate"]]) {
    await t.click(label);
    assert.deepEqual(t.posted.at(-1), ["/api/care/IDEA-001/plan", { form }]);
    await t.click("Cancel");
  }
  const sent = t.posted.length;
  await t.click("Reject epic");
  const confirm = t.button("Confirm");
  confirm.focus();
  await t.redraw();
  assert.equal(t.button("Confirm"), confirm);
  assert.equal(t.doc.activeElement, confirm);
  const before = { lists: t.lists, details: t.details };
  t.care = { ...askCare("2026-12-21"), proposals: [all[0], all[2]] };       // the list after the apply
  t.rev += 1;
  await t.click("Confirm");
  assert.deepEqual(t.posted.slice(sent), [["/api/care/IDEA-001/plan", { form: "reject-epic" }],
    ["/api/care/IDEA-001/apply", { form: "reject-epic", plan_token: "7.tok" }]]);
  assert.ok(t.lists > before.lists && t.details > before.details);
  assert.equal(t.note().length, 3);
  assert.deepEqual(acts(), every.filter((a) => !a.endsWith(" epic")));
});
