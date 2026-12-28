"use strict";
// SPEC-0800: the system map view (static/map_view.js), drawn through static/ideas.js.
// Assertions compare text and plain values.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { Document, Element, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const IDEAS = require(path.join(STATIC, "ideas.js"));
const M = require(path.join(STATIC, "map_view.js"));
const NOW = Date.parse("2026-12-27T12:00:00");

/* drawn boxes have a width, so the arrows are drawn */
Object.defineProperty(Element.prototype, "offsetWidth", {
  configurable: true,
  get() { return this.classList.contains("g") ? 600 : this.textContent.length * 6; },
});

const pad = (n) => "IDEA-" + String(n).padStart(3, "0");
function row(n, more) {
  return { id: pad(n), title: "idea " + n, project: "Meta-Tools", state: "IDEA", epic: "none", kind: "idea",
           tags: [], priority: "none", bucket: "open", spec: "no spec yet", rollup: "none", open_questions: 0,
           created: "2026-12-20T10:00:00", updated: "2026-12-26T10:00:00", runs: [], explored: 0,
           waiting_on: "none", ...more };
}
const live = [{ id: "IDEA-001-20261227-aaaa", state: "IMPLEMENTING", reason: "none" }];
const entry = (name, more) => ({ name, does: name + " does", in: "none", kind: "part", uses: {}, file: "none", ideas: [], ...more });

const HTML = '<img src=x onerror="alert(1)">';
function mapDoc(more) {
  return { schema: "nw.dashboard.map.v1", project: "Meta-Tools", title: "The parts", problems: [],
           unplaced: { total: 0, files: [] }, entries: [
             entry("Queue", { uses: { Store: "writes", Git: "" }, ideas: ["IDEA-003", "IDEA-004", "IDEA-005",
               "IDEA-006", "IDEA-007", "IDEA-008", "IDEA-009", "IDEA-001", "IDEA-002", "IDEA-999"] }),
             entry("Runner", { in: "Queue", file: "runner.py", uses: { Waiter: "asks", Store: "reads" }, ideas: ["IDEA-001"] }),
             entry("Waiter", { in: "Queue" }),
             entry("Store", { kind: "store", uses: { Git: "keeps" } }),
             entry("Git", { kind: "outside" }),
             entry("Page", { uses: { Runner: "shows" } }),
             entry("Gist", { kind: "outside", in: "Queue" }),
             entry("Alone", {})], ...more };
}

/* IDEA-001 runs, IDEA-002 is open, 3..9 are built */
const ROWS = [row(1, { runs: live }), row(2)].concat([3, 4, 5, 6, 7, 8, 9].map((n) => row(n, { bucket: "built" })));

const answer = (status, val, headers = {}) => ({ res: { status, headers: { get: (k) => headers[k] ?? null } }, val });
const flush = () => new Promise((resolve) => setImmediate(resolve));

function page(world) {
  const doc = new Document(["ideas"]);
  const clock = new Clock(NOW);
  const asked = [];
  const w = { map: mapDoc(), tag: "m1", rows: ROWS, rev: "a", reply: null, ...world };
  const env = { location: { hash: "#/ideas" }, now: () => clock.now(), visibility: () => "visible",
                setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id) };
  const request = async (p, h) => {
    if (p === "/api/ideas")
      return answer(200, { built_at: "2026-12-27T11:00:00", error: "none", restored: false, ideas: w.rows, specs: {},
                           project_slots: {}, projects: [], activity: [], rev: w.rev,
                           maps: { "Meta-Tools": { title: "The parts", parts: [] } } }, { ETag: w.rev });
    if (p.startsWith("/api/ideas/map/")) {
      asked.push([p.slice("/api/ideas/map/".length), h["If-None-Match"] || null]);
      if (w.reply) return w.reply(p);
      if (p !== "/api/ideas/map/Meta-Tools") return answer(404, { error: "not found" });
      return h["If-None-Match"] === w.tag ? answer(304, null) : answer(200, w.map, { ETag: w.tag });
    }
    return answer(404, { error: "not found" });
  };
  const ctl = IDEAS.createIdeas({ doc, env, request });
  const host = doc.byId.ideas;
  const by = (cls, under = host) => under.find((e) => e.classList.contains(cls));
  const one = (cls, under) => by(cls, under)[0];
  const tags = (tag, under = host) => under.find((e) => e.tag === tag);
  const settle = async () => { for (let i = 0; i < 4; i++) await flush(); };
  const go = async (h) => { env.location.hash = h; ctl.route(h); await settle(); };
  const tick = async () => { await clock.advance(15000, flush); await settle(); };
  const view = () => one("mapv");
  const names = () => by("bx").map((b) => tags("b", b)[0].textContent);
  const box = (name) => by("bx").find((b) => tags("b", b)[0].textContent === name);
  const selected = () => by("bx").filter((b) => b.attrs["aria-current"] === "true").map((b) => tags("b", b)[0].textContent);
  const title = () => tags("h1", view())[0].textContent;
  const part = () => one("pw");
  /* the selected part's lists by their heading */
  const listed = (heading) => {
    const kids = part().children, at = kids.findIndex((c) => c.textContent === heading);
    if (at < 0) return null;
    return kids[at + 1].tag === "ul" ? tags("a", kids[at + 1]).map((a) => a.href.replace("#/ideas/", "")) : kids[at + 1].textContent;
  };
  const button = (text) => tags("button").find((b) => b.textContent === text);
  const press = (key) => (doc.listeners.keydown || []).forEach((f) => f({ key, preventDefault() {} }));
  const arrows = () => host.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class)).length;
  return { w, doc, env, asked, ctl, host, by, one, tags, go, tick, view, names, box, selected, title, part, listed, button, press, arrows, settle };
}

test("the addresses are written and read back, names encoded", () => {
  assert.equal(M.href("a b"), "#/ideas/map/a%20b");
  assert.equal(M.href("p", "x/y & z", true), "#/ideas/map/p/x%2Fy%20%26%20z/inside");
  assert.deepEqual(M.address(M.href("p", "x/y & z", true)), { project: "p", part: "x/y & z", inside: true });
  assert.deepEqual(M.address("#/ideas/map/p/inside"), { project: "p", part: "inside", inside: false });
  assert.equal(M.address("#/ideas/IDEA-1"), null);
  assert.deepEqual(M.address("#/ideas/map/%E0%A4%A"), { project: "%E0%A4%A", part: null, inside: false });
});

test("the whole system: a box for each main entry, the links between them, counts and kinds", async () => {
  const p = page();
  await p.go("#/ideas/map/Meta-Tools");
  assert.equal(p.title(), "The parts");
  assert.deepEqual(p.names(), ["Queue", "Store", "Git", "Page", "Alone"]);
  assert.deepEqual(M.drawn(p.w.map, null).links, [["Queue", "Store", "writes"], ["Queue", "Git", ""], ["Store", "Git", "keeps"]]);
  assert.equal(p.arrows(), 3);
  assert.match(p.box("Queue").textContent, /Queue does1 in progress$/);
  assert.equal(p.box("Store").textContent, "StoreStore does");
  assert.ok(p.box("Store").classList.contains("store"));
  assert.ok(p.box("Git").classList.contains("out"));
  assert.deepEqual([p.box("Git").tag, p.box("Queue").tag], ["div", "button"]);
  assert.equal(p.part(), undefined);
  assert.equal(p.one("unplaced"), undefined);
  assert.equal(p.one("problems"), undefined);
  assert.ok(p.doc.body.classList.contains("reading"));
});

test("a selected part: In progress by the In flight rule, the newest five built, Open this part", async () => {
  const p = page();
  await p.go("#/ideas/map/Meta-Tools");
  p.box("Queue").click();
  await p.settle();
  assert.equal(p.env.location.hash, "#/ideas/map/Meta-Tools/Queue");
  assert.deepEqual(p.selected(), ["Queue"]);
  assert.deepEqual(p.listed("In progress"), ["IDEA-001"]);
  assert.deepEqual(p.listed("Built lately"), ["IDEA-003", "IDEA-004", "IDEA-005", "IDEA-006", "IDEA-007"]);
  p.button("Open this part").click();
  await p.settle();
  assert.equal(p.env.location.hash, "#/ideas/map/Meta-Tools/Queue/inside");
  await p.go("#/ideas/map/Meta-Tools/Alone");
  assert.equal(p.listed("In progress"), "Nothing right now.");
  assert.equal(p.listed("Built lately"), null);
  assert.equal(p.button("Open this part"), undefined);
});

test("inside a part: its entries with files, the touched ones pale, the links with an end inside", async () => {
  const p = page();
  await p.go("#/ideas/map/Meta-Tools/Queue/inside");
  assert.equal(p.title(), "Inside Queue");
  assert.match(p.view().textContent, /Queue does/);
  assert.deepEqual(p.names(), ["Runner", "Waiter", "Gist", "Store", "Page"]);
  assert.deepEqual(p.by("dim").map((b) => [b.textContent, b.tag]), [["Store", "div"], ["Page", "div"]]);
  assert.equal(p.box("Runner").textContent, "RunnerRunner doesrunner.py");
  assert.equal(p.box("Gist").tag, "div");
  assert.deepEqual(M.drawn(p.w.map, "Queue").links, [["Runner", "Waiter", "asks"], ["Runner", "Store", "reads"], ["Page", "Runner", "shows"]]);
  assert.equal(p.arrows(), 3);
  p.box("Waiter").click();
  await p.settle();
  assert.equal(p.env.location.hash, "#/ideas/map/Meta-Tools/Waiter");
  assert.equal(p.title(), "Inside Queue");
  assert.deepEqual(p.selected(), ["Waiter"]);
  p.button("Whole system").click();
  await p.settle();
  assert.equal(p.title(), "The parts");
});

/* SPEC-0805 */
const placed = (p) => Object.fromEntries(p.by("bx").map((b) => [p.tags("b", b)[0].textContent,
                                                                 [b.style.gridColumn, b.style.gridRow]]));
const said = (p) => p.by("lb").map((l) => l.textContent).sort();

test("a quiet use has its arrow only while one of its ends is selected, and no box moves", () => {
  const map = mapDoc({ quiet: [["Queue", "Store"], ["Runner", "Store"]] });
  const whole = M.drawn(map, null, null), by = (sel) => M.drawn(map, null, sel);
  assert.deepEqual(whole.links.length, 3);
  assert.deepEqual(whole.shown, [["Queue", "Git", ""], ["Store", "Git", "keeps"]]);
  for (const end of ["Queue", "Store"]) assert.deepEqual(by(end).shown, whole.links, end);
  assert.deepEqual(by("Git").shown, whole.shown);
  assert.deepEqual(by("Queue").links, whole.links);
  assert.deepEqual(by("Queue").entries, whole.entries);
  const inner = M.drawn(map, "Queue", null);
  assert.equal(inner.links.length, 3);
  assert.deepEqual(inner.entries.map((x) => x.entry.name), ["Runner", "Waiter", "Gist", "Store", "Page"]);
});

for (const [name, rows] of [["in a view without rows", undefined],
                            ["in a view with rows", { system: [["Alone", "", "Queue"], ["Store", "Git", "Page"]] }]]) {
  test(name + " the places are the same with and without a selection that shows a quiet link", async () => {
    const p = page({ map: mapDoc({ quiet: [["Queue", "Store"]], rows }) });
    await p.go("#/ideas/map/Meta-Tools");
    const before = placed(p);
    assert.equal(p.arrows(), 2);
    assert.ok(!said(p).includes("writes"));
    p.box("Store").click();
    await p.settle();
    assert.deepEqual(p.selected(), ["Store"]);
    assert.equal(p.arrows(), 3);
    assert.ok(said(p).includes("writes"));
    assert.deepEqual(placed(p), before);
  });
}

test("the rows of the shown view place its boxes; `system` is always the whole system", async () => {
  const rows = { system: [["Alone", "", "Queue"]], Queue: [["", "Waiter"], ["Runner"]] };
  const p = page({ map: mapDoc({ rows }) });
  await p.go("#/ideas/map/Meta-Tools");
  assert.deepEqual([placed(p).Alone, placed(p).Queue], [["1 / span 2", "1"], ["5 / span 2", "1"]]);
  await p.go("#/ideas/map/Meta-Tools/Queue/inside");
  assert.deepEqual([placed(p).Waiter, placed(p).Runner], [["3 / span 2", "1"], ["1 / span 2", "2"]]);
  const named = mapDoc({ rows: { system: [["Child"]] }, entries: [
    entry("system", {}), entry("Other", { in: "system" }), entry("Child", { in: "system" })] });
  const q = page({ map: named });
  await q.go("#/ideas/map/Meta-Tools/system/inside");
  assert.equal(q.title(), "Inside system");
  assert.notDeepEqual(placed(q).Child, ["1 / span 2", "1"]);     /* `layout`, not the system rows */
});

test("a document without rows and quiet draws every link, as before", async () => {
  const map = mapDoc();
  assert.ok(!("rows" in map) && !("quiet" in map));
  assert.deepEqual(M.drawn(map, null, null).shown, M.drawn(map, null, null).links);
  const p = page({ map });
  await p.go("#/ideas/map/Meta-Tools");
  assert.equal(p.arrows(), 3);
});

test("an address naming an inner entry shows it selected inside its main part", async () => {
  for (const hash of ["#/ideas/map/Meta-Tools/Runner", "#/ideas/map/Meta-Tools/Runner/inside"]) {
    const p = page();
    await p.go(hash);
    assert.deepEqual([p.title(), p.selected()], ["Inside Queue", ["Runner"]], hash);
    assert.deepEqual(p.listed("In progress"), ["IDEA-001"], hash);
  }
});

test("an outside entry, inner or not, and an unknown part show the whole system with nothing selected", async () => {
  for (const name of ["Git", "Gist", "Nobody", "Git/inside", "Gist/inside"]) {
    const p = page();
    await p.go("#/ideas/map/Meta-Tools/" + name);
    assert.deepEqual([p.title(), p.selected(), p.part()], ["The parts", [], undefined], name);
  }
  const p = page();
  await p.go("#/ideas/map/Meta-Tools/Alone/inside");       /* nothing inside: selected */
  assert.deepEqual([p.title(), p.selected()], ["The parts", ["Alone"]]);
});

test("a project without a map says so; loading and a failure are said, and the next list load asks again", async () => {
  const p = page();
  await p.go("#/ideas/map/no%20such");
  assert.equal(p.view().textContent, "No system map for no such.");
  assert.deepEqual(p.asked, [["no%20such", null]]);
  let said = answer(503, { loading: true });
  const q = page({ reply: () => said });
  await q.go("#/ideas/map/Meta-Tools");
  assert.equal(q.view().textContent, "loading");
  said = answer(503, { error: "boom" });
  await q.tick();
  assert.equal(q.view().textContent, "Can't load the map: boom");
  said = answer(200, mapDoc(), { ETag: "m1" });
  await q.tick();
  assert.equal(q.title(), "The parts");
  said = answer(503, { error: "later" });
  await q.tick();
  assert.equal(q.title(), "The parts");                    /* the map shown stays, with the line */
  assert.equal(q.one("problem").textContent, "Can't load the map: later");
  said = answer(404, { error: "not found" });
  await q.tick();
  assert.equal(q.view().textContent, "No system map for Meta-Tools.");
});

test("not placed yet: a closed fold under the whole system with each file, and how many more", async () => {
  const p = page({ map: mapDoc({ unplaced: { total: 203, files: [{ path: "a.py", lines: 7 }, { path: "b.bin", lines: "none" }] } }) });
  await p.go("#/ideas/map/Meta-Tools");
  const fold = p.one("unplaced");
  assert.ok(!fold.open);
  assert.equal(p.tags("summary", fold)[0].textContent, "Not placed yet: 203 files");
  assert.deepEqual(p.tags("li", fold).map((li) => li.textContent), ["a.py7 lines", "b.binbinary"]);
  assert.match(fold.textContent, /and 201 more$/);
  await p.go("#/ideas/map/Meta-Tools/Queue/inside");
  assert.equal(p.one("unplaced"), undefined);
});

test("format problems are listed above the drawing; with no entry only they show", async () => {
  const p = page({ map: mapDoc({ problems: ["x.yaml: bad"] }) });
  await p.go("#/ideas/map/Meta-Tools");
  assert.deepEqual(p.tags("li", p.one("problems")).map((li) => li.textContent), ["x.yaml: bad"]);
  const order = p.view().all();
  assert.ok(order.indexOf(p.one("problems")) < order.indexOf(p.one("g")));
  assert.equal(p.names().length, 5);
  const q = page({ map: mapDoc({ problems: ["all bad"], entries: [], unplaced: { total: 1, files: [{ path: "a", lines: 1 }] } }) });
  await q.go("#/ideas/map/Meta-Tools");
  assert.deepEqual([q.one("problems").textContent, q.one("g"), q.one("unplaced")], ["all bad", undefined, undefined]);
});

test("a list load while the map is open keeps the selection, the open fold and the scroll position", async () => {
  const p = page({ map: mapDoc({ unplaced: { total: 1, files: [{ path: "a", lines: 1 }] } }) });
  await p.go("#/ideas/map/Meta-Tools/Queue");
  const fold = p.one("unplaced");
  fold.open = true;
  fold.fire("toggle");
  p.one("reader").scrollTop = 120;
  p.one("frame").scrollLeft = 44;
  p.box("Queue").focus();
  p.w.rev = "b";
  await p.tick();
  assert.deepEqual(p.asked.slice(-1), [["Meta-Tools", "m1"]]);   /* asked again with the tag */
  assert.deepEqual(p.selected(), ["Queue"]);
  assert.equal(p.one("unplaced").open, true);
  assert.equal(p.one("reader").scrollTop, 120);
  assert.equal(p.one("frame").scrollLeft, 44);
  assert.equal(p.doc.activeElement, p.box("Queue"));
  p.w.map = mapDoc({ title: "New parts" });
  p.w.tag = "m2";
  await p.tick();
  assert.deepEqual([p.title(), p.selected(), p.one("reader").scrollTop], ["New parts", ["Queue"], 120]);
  p.box("Store").click();                                  /* selecting keeps the place */
  await p.settle();
  assert.equal(p.one("reader").scrollTop, 120);
  await p.go("#/ideas/map/Meta-Tools/Queue/inside");       /* another view starts at its top */
  assert.equal(p.one("reader").scrollTop, 0);
});

test("Back and Escape return to the idea last open, else to recent changes", async () => {
  const p = page();
  await p.go("#/ideas/map/Meta-Tools");
  const back = () => [p.one("back").textContent, p.one("back").href];
  assert.match(back()[0], /Back to recent changes/);
  assert.equal(back()[1], "#/ideas");
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/ideas");
  await p.go("#/ideas/IDEA-002");
  await p.go("#/ideas/map/Meta-Tools");
  await p.go("#/ideas/map/Meta-Tools/Queue");
  assert.deepEqual(back(), ["\u2190Back to IDEA-002", "#/ideas/IDEA-002"]);
  p.press("Escape");
  assert.equal(p.env.location.hash, "#/ideas/IDEA-002");
  assert.equal(p.view(), undefined);
});

test("map text holding HTML shows as characters", async () => {
  const map = mapDoc({ title: HTML, problems: [HTML], unplaced: { total: 1, files: [{ path: HTML, lines: 1 }] },
                       entries: [entry(HTML, { does: HTML })] });
  const p = page({ map });
  await p.go(M.href("Meta-Tools", HTML));
  assert.equal(p.title(), HTML);
  assert.equal(p.box(HTML).textContent, HTML + HTML);
  assert.equal(p.one("problems").textContent, HTML);
  assert.equal(p.tags("code", p.one("unplaced"))[0].textContent, HTML);
  assert.equal(p.tags("img").length, 0);
});

test("the script writes no markup and sets no style attribute", () => {
  const js = fs.readFileSync(path.join(STATIC, "map_view.js"), "utf8");
  for (const word of ["innerHTML", "insertAdjacentHTML", 'setAttribute("style"', ".style."])
    assert.ok(!js.includes(word), word);
});

test("a request that fails is said; a 304 takes the line away", async () => {
  let fail = false, same = false;
  const p = page({ reply: () => {
    if (fail) throw new Error("offline");
    return same ? answer(304, null) : answer(200, mapDoc(), { ETag: "m1" });
  } });
  await p.go("#/ideas/map/Meta-Tools");
  fail = true;
  await p.tick();
  assert.equal(p.one("problem").textContent, "Can't load the map: no answer");
  assert.equal(p.title(), "The parts");
  fail = false;
  same = true;
  await p.tick();
  assert.equal(p.one("problem"), undefined);
});

test("one request at a time, asked again when a list load came meanwhile; a late answer is dropped", async () => {
  const waiting = [];
  const p = page({ reply: () => new Promise((resolve) => waiting.push(resolve)) });
  await p.go("#/ideas/map/Meta-Tools");
  await p.tick();                                          /* a list load while it is asked */
  assert.equal(p.asked.length, 1);
  waiting.shift()(answer(200, mapDoc(), { ETag: "m1" }));
  await p.settle();
  assert.deepEqual(p.asked.map((a) => a[1]), [null, "m1"]);
  assert.equal(p.title(), "The parts");
  await p.go("#/ideas/map/other");                         /* the first project's answer is late */
  const late = waiting.shift();
  late(answer(200, mapDoc({ title: "late" }), { ETag: "m2" }));
  await p.settle();
  assert.equal(p.view().textContent, "loading");
  await p.go("#/elsewhere");                               /* and one that lands after leaving */
  waiting.shift()(answer(200, mapDoc({ title: "gone" }), { ETag: "m3" }));
  await p.settle();
  assert.equal(p.env.location.hash, "#/elsewhere");
  assert.ok(!p.host.textContent.includes("gone"));
});

/* ---- SPEC-0808: the stored data of the whole system ---- */

const DATA = { title: "What is kept", says: "Plain files.", rows: [["Idea", "", "Spec"], ["", "Run"]],
  records: [{ name: "Idea", where: "ideas file", fields: ["title", "summary"] },
            { name: "Spec", where: "none", fields: [] }, { name: "Run", where: "none", fields: [] }],
  links: [["Idea", "Spec", "becomes"], ["Spec", "Run", ""]] };
const stored = (more) => mapDoc({ data: DATA, ...more });
const RECORDS = "#/ideas/records/Meta-Tools";
const tabButtons = (p) => (p.one("tabs", p.one("mapv")) ? p.tags("button", p.one("tabs", p.one("mapv"))) : []);
const tabsOf = (p) => tabButtons(p)
  .map((b) => [b.textContent, b.getAttribute("aria-pressed")]);
const heading = (p) => p.tags("h1", p.one("mapv"))[0].textContent;
const at = (p, name) => {
  const b = p.by("bx").find((x) => p.tags("b", x)[0].textContent === name);
  return [b.style.gridColumn, b.style.gridRow];
};

test("the records address is written and read back, and is no part's address", () => {
  assert.equal(M.recordsHref("a b/c"), "#/ideas/records/a%20b%2Fc");
  assert.deepEqual(M.address("#/ideas/records/a%20b%2Fc"),
                   { project: "a b/c", part: null, inside: false, records: true });
  assert.equal(M.address("#/ideas/map/p/records").records, undefined);
  assert.equal(M.address("#/ideas/map/p/data").part, "data");
  assert.equal(M.address("#/ideas/records/p/x"), null);
});

test("with data the whole system and the inside of a part show the two tabs", async () => {
  const p = page({ map: stored() });
  for (const hash of ["#/ideas/map/Meta-Tools", "#/ideas/map/Meta-Tools/Queue/inside"]) {
    await p.go(hash);
    assert.deepEqual(tabsOf(p), [["Parts", "true"], ["Stored data", "false"]], hash);
  }
  tabButtons(p)[1].click();
  await p.settle();
  assert.equal(p.env.location.hash, RECORDS);
  assert.deepEqual(tabsOf(p), [["Parts", "false"], ["Stored data", "true"]]);
  tabButtons(p)[0].click();
  await p.settle();
  assert.equal(p.env.location.hash, "#/ideas/map/Meta-Tools");
  assert.equal(heading(p), "The parts");
});

test("the stored data view: title, says, problems and the records by their rows, no button among them", async () => {
  const p = page({ map: stored({ problems: ["docs/specs/map/_records.yaml: bad"],
                                 unplaced: { total: 1, files: [{ path: "src/x", lines: 1 }] } }) });
  await p.go(RECORDS);
  const view = p.one("mapv");
  assert.equal(heading(p), "What is kept");
  assert.deepEqual(p.tags("p", view).map((e) => e.textContent), ["Plain files."]);
  assert.deepEqual(p.tags("li", p.one("problems")).map((e) => e.textContent), ["docs/specs/map/_records.yaml: bad"]);
  assert.deepEqual(p.by("bx").map((b) => [b.tag, b.classList.contains("ent"), b.textContent]),
                   [["div", true, "Ideaideas filetitlesummary"], ["div", true, "Spec"], ["div", true, "Run"]]);
  assert.deepEqual([at(p, "Idea"), at(p, "Spec"), at(p, "Run")],
                   [["1 / span 2", "1"], ["5 / span 2", "1"], ["3 / span 2", "2"]]);
  assert.deepEqual(said(p), ["becomes"]);
  assert.equal(p.tags("path").filter((e) => e.getAttribute("class") === "w").length, 2);
  assert.equal(p.by("bx").flatMap((b) => p.tags("button", b)).length, 0);
  assert.equal(p.by("pw").length + p.by("unplaced").length, 0);
});

test("without rows the records are placed automatically; a `says` of none is not drawn", async () => {
  for (const rows of [[], undefined]) {
    const p = page({ map: stored({ data: { ...DATA, says: "none", rows, links: undefined } }) });
    await p.go(RECORDS);
    assert.equal(p.tags("p", p.one("mapv")).length, 0);
    const auto = require(path.join(STATIC, "pictures.js")).layout(["Idea", "Spec", "Run"], []);
    assert.deepEqual(at(p, "Run"), [auto.at.get("Run")[0] + " / span 2", String(auto.at.get("Run")[1])]);
    assert.equal(at(p, "Run")[1], at(p, "Idea")[1]);
  }
});

test("without data there are no tabs, and the records address says so with the way to the whole system", async () => {
  for (const data of ["none", undefined]) {          /* a saved document has no `data` */
    const p = page({ map: mapDoc({ data }) });
    await p.go("#/ideas/map/Meta-Tools");
    assert.deepEqual(tabsOf(p), []);
    assert.equal(p.by("bx").length > 0, true);
    await p.go(RECORDS);
    assert.match(p.one("mapv").textContent, /^No stored data listed for Meta-Tools\./);
    assert.equal(p.by("bx").length, 0);
    const back = p.tags("button", p.one("mapv"));
    assert.deepEqual(back.map((b) => b.textContent), ["Whole system"]);
    back[0].click();
    await p.settle();
    assert.equal(p.env.location.hash, "#/ideas/map/Meta-Tools");
  }
});

test("the records address of a project without a map says what the map address says", async () => {
  const p = page();
  await p.go("#/ideas/records/other");
  assert.equal(p.one("mapv").textContent, "No system map for other.");
});

test("the records address opens directly and reloads, and Back and Escape leave it", async () => {
  const world = { map: stored({ entries: [entry("data", {}), entry("records", {})] }) };
  for (let load = 0; load < 2; load++) {             /* a reload is a new page at the same address */
    const p = page(world);
    await p.go(RECORDS);
    assert.equal(heading(p), "What is kept");
    assert.equal(p.one("back").href, "#/ideas");
    p.press("Escape");
    await p.settle();
    assert.equal(p.env.location.hash, "#/ideas");
    assert.equal(p.by("mapv").length, 0);
  }
  const p = page(world);
  await p.go("#/ideas/IDEA-002");
  for (const part of ["data", "records"]) {
    await p.go("#/ideas/map/Meta-Tools/" + part);
    assert.equal(heading(p), "The parts", part);
    assert.equal(p.tags("h2", p.one("pw"))[0].textContent, part);
  }
  await p.go(RECORDS);
  assert.equal(p.one("back").href, "#/ideas/IDEA-002");
  p.press("Escape");
  await p.settle();
  assert.equal(p.env.location.hash, "#/ideas/IDEA-002");
});

test("a list load keeps the stored data view and its sideways scroll; another view starts at the left", async () => {
  const p = page({ map: stored() });
  await p.go(RECORDS);
  p.one("frame").scrollLeft = 70;
  Object.assign(p.w, { map: stored({ title: "Newer" }), tag: "m2", rev: "b" });
  await p.tick();
  assert.equal(heading(p), "What is kept");
  assert.equal(p.one("frame").scrollLeft, 70);
  await p.go("#/ideas/map/Meta-Tools");
  assert.equal(p.one("frame").scrollLeft, 0);
});

test("record text holding HTML shows as characters", async () => {
  const p = page({ map: stored({ data: { title: HTML, says: HTML, rows: [],
    records: [{ name: HTML, where: HTML, fields: [HTML] }, { name: "B", where: "none", fields: [] }],
    links: [[HTML, "B", HTML]] } }) });
  await p.go(RECORDS);
  assert.equal(heading(p), HTML);
  assert.equal(p.tags("p", p.one("mapv"))[0].textContent, HTML);
  assert.equal(p.tags("b", p.by("bx")[0])[0].textContent, HTML);
  assert.equal(p.tags("i", p.by("bx")[0])[0].textContent, HTML);
  assert.equal(p.tags("li", p.by("bx")[0])[0].textContent, HTML);
  assert.deepEqual(said(p), [HTML]);
  assert.equal(p.tags("img").length, 0);
});

/* ---- SPEC-0815: text in backticks is code ---- */

const codes = (p, under) => p.tags("code", under).filter((c) => c.classList.contains("in")).map((c) => c.textContent);
const shownAs = (p, under) => [under.textContent, codes(p, under)];

test("backtick text of the map is code: title, boxes, labels, an inside and the selected part", async () => {
  const name = "`nw` part";
  const map = mapDoc({ title: "The `nw` parts", entries: [
    entry(name, { does: "The `boardwright` command", uses: { Store: "runs `go`" } }),
    entry("Runner", { in: name, does: "`<img src=x>`" }),
    entry("Store", { kind: "store" })] });
  const p = page({ map });
  await p.go("#/ideas/map/Meta-Tools");
  assert.deepEqual(shownAs(p, p.tags("h1", p.view())[0]), ["The nw parts", ["nw"]]);
  assert.deepEqual(codes(p, p.box("nw part")), ["nw", "boardwright"]);
  assert.deepEqual(shownAs(p, p.by("lb")[0]), ["runs go", ["go"]]);
  assert.ok(!p.view().textContent.includes("`"));
  p.box("nw part").click();
  await p.settle();
  assert.equal(p.env.location.hash, M.href("Meta-Tools", name));          /* the name as written */
  assert.deepEqual(p.selected(), ["nw part"]);
  assert.deepEqual(shownAs(p, p.tags("h2", p.part())[0]), ["nw part", ["nw"]]);
  assert.deepEqual(shownAs(p, p.tags("p", p.part())[0]), ["The boardwright command", ["boardwright"]]);
  p.button("Open this part").click();
  await p.settle();
  assert.deepEqual(shownAs(p, p.tags("h1", p.view())[0]), ["Inside nw part", ["nw"]]);
  assert.deepEqual(shownAs(p, p.tags("p", p.view())[0]), ["The boardwright command", ["boardwright"]]);
  assert.deepEqual(codes(p, p.box("Runner")), ["<img src=x>"]);
  assert.equal(p.tags("img").length, 0);
  assert.ok(!p.view().textContent.includes("`"));
});

test("backtick text of the stored data is code: title, says, names, where, fields and links", async () => {
  const data = { title: "What `nw` keeps", says: "Files in `docs`.", rows: [],
    records: [{ name: "`Idea`", where: "`ideas.org`", fields: ["its `title`"] },
              { name: "Spec", where: "none", fields: [] }],
    links: [["`Idea`", "Spec", "`becomes`"]] };
  const p = page({ map: stored({ data }) });
  await p.go(RECORDS);
  const view = p.one("mapv");
  assert.deepEqual(shownAs(p, p.tags("h1", view)[0]), ["What nw keeps", ["nw"]]);
  assert.deepEqual(shownAs(p, p.tags("p", view)[0]), ["Files in docs.", ["docs"]]);
  assert.deepEqual(codes(p, p.by("bx")[0]), ["Idea", "ideas.org", "title"]);
  assert.deepEqual(shownAs(p, p.by("lb")[0]), ["becomes", ["becomes"]]);
  assert.ok(!view.textContent.includes("`"));
});
