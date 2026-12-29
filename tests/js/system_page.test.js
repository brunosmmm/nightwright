"use strict";
// SPEC-0903: the System page (static/system.js) on the fake DOM, over a fixed document.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Clock } = require("./fakedom.js");

const STATIC = path.join(__dirname, "../../src/nightwright/agentic/dashboard/static");
const { createSystem } = require(path.join(STATIC, "system.js"));
const T = 1800000000, H = 3600;
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise((r) => setImmediate(r)); };

function mark(id, lane, more) {
  return { id, lane, title: id + " title", note: null, start: T - 2 * H, end: T - H, list: "held",
           held: [], machine: null, backend: null, ...more };
}

function fixture(more) {
  const item = (n) => ({ name: "IDEA-" + n + " / SPEC-" + n, title: "title " + n, project: "P", color: 2 });
  return {
    schema: "nw.dashboard.system.v1", since: T - 48 * H, until: T,
    waits: [["c1", T - 2 * H, T - H, "usage_limit"], ["c1", T - H, T - H / 2, "campaign_slot"],
            ["c2", T - H, T - H + 600, "gate_slot"], ["c2", T - 5 * H, T - 2 * H, "dependency"],
            ["c2", T - 3 * H, T - 3 * H + 1200, "something_new"], ["c2", T - 4 * H, T - 4 * H + 300, "other"],
            ["c3", T - 2 * H, T - 2 * H + 20, "parked"], ["c4", T - 30 * H, T - 29 * H, "merge_held"]],
    items: { c1: item(1), c2: item(2), c3: item(3), c4: item(4) },
    periods: [
      mark("lim", "limit", { backend: "claude", note: "reset 3:00 pm",
                             held: [["c1", 3600, "usage_limit"]] }),
      mark("run", "restart", { start: T - H, end: T - H + 10 }),
      mark("main", "main", { held: [] }),
      mark("main2", "main", { start: T - 1.5 * H, end: T - 0.5 * H }),
      mark("worker", "mach", { machine: "w1", held: [["c2", 600, "gate_slot"]] }),
      mark("local", "mach", { machine: "local", list: "during", held: [["c1", 1800, "campaign_slot"]] }),
      mark("set", "set", { start: T - 3 * H, end: T - 3 * H, list: "none" }),
      mark("old", "set", { start: T - 40 * H, end: T - 40 * H, list: "none" }),
    ],
    machine: [[T - 2 * H, 4096, 0.25, 2, 1], [T - 2 * H + 600, 2048, 0.9, 5, 0]],
    gaps: [], ...more };
}

const ok = (body, etag) => ({ res: { status: 200, headers: { get: (k) => (k === "ETag" ? etag || '"a"' : null) } }, val: body });

async function page(answers, more) {
  const doc = new Document(["system"]), clock = new Clock(0), asked = [];
  let visibility = "visible";
  const env = { setTimeout: (f, ms) => clock.setTimeout(f, ms), clearTimeout: (id) => clock.clearTimeout(id),
                visibility: () => visibility, innerWidth: () => 1200, innerHeight: () => 900, ...more };
  const queue = Array.isArray(answers) ? answers : [ok(answers)];
  const system = createSystem({ doc, env, request: async (u, headers) => {
    asked.push([u, headers]);
    return queue.length > 1 ? queue.shift() : queue[0];
  } });
  system.route("#/system");
  await flush();
  const host = doc.byId.system;
  const all = (cls) => host.find((e) => e.classList.contains(cls));
  const one = (cls) => all(cls)[0];
  const text = (cls) => one(cls).textContent;
  const panel = () => text("sys-panel");
  const reason = (key) => host.find((e) => e.attrs["data-reason"] === key)[0];
  const per = (title) => all("per").find((e) => e.attrs["aria-label"].startsWith(title + " title,"));
  const period = (label) => host.find((e) => e.tag === "button" && e.textContent === label)[0];
  const names = () => all("sys-panel")[0].find((e) => e.classList.contains("sys-id") &&
    /^IDEA/.test(e.textContent)).map((e) => e.textContent.split(" ")[0]);
  const lanes = () => all("sys-lane").map((l) => l.find((e) => e.classList.contains("sys-nm"))[0]
    .children.map((c) => c.textContent));
  const escape = () => doc.fire("keydown", { key: "Escape" });
  return { doc, clock, asked, system, host, all, one, text, panel, reason, per, period, names, lanes, escape,
           show: (v) => { visibility = v; system.visibility(v === "hidden"); },
           tick: () => clock.advance(60000, flush) };
}

test("the headline: what was held, the main reason, and when there is none to name", async () => {
  const p = await page(fixture());
  // waiting for another item is left out
  assert.equal(p.text("sys-say"),
    "Less than one item was held up at any time in the last 24 hours. Main reason: Claude usage limit (48%)");
  const slot = await page(fixture({ waits: [["c1", T - H, T, "gate_slot"]] }));
  assert.equal(slot.text("sys-say"),
    "Less than one item was held up at any time in the last 24 hours. Main reason: no free slot (100%)");
  const other = await page(fixture({ waits: [["c1", T - H, T, "not_recorded"]] }));
  assert.equal(other.text("sys-say"), "Less than one item was held up at any time in the last 24 hours");
  for (const waits of [[], [["c1", T - H, T, "dependency"]]]) {
    const none = await page(fixture({ waits }));
    assert.equal(none.text("sys-say"), "Nothing was held up in the last 24 hours");
  }
});

test("three periods, 24 hours by default", async () => {
  const p = await page(fixture());
  const pressed = () => ["6 hours", "24 hours", "2 days"].map((l) => p.period(l).attrs["aria-pressed"]);
  assert.deepEqual(pressed(), ["false", "true", "false"]);
  p.period("2 days").click();
  assert.deepEqual(pressed(), ["false", "false", "true"]);
  assert.match(p.text("sys-say"), /in the last 2 days\. Main reason: Claude usage limit \(32%\)$/);
  p.period("6 hours").click();
  assert.match(p.text("sys-say"), /in the last 6 hours\. Main reason: Claude usage limit \(48%\)$/);
});

/* SPEC-0910: waits of `cause` adding up to `seconds`, one item each, all ending now */
const spread = (cause, seconds, each = 6 * H) => {
  const out = [];
  for (let left = seconds; left > 0; left -= each) out.push([cause + out.length, T - Math.min(each, left), T, cause]);
  return out;
};
const said = async (waits, period) => {
  const p = await page(fixture({ waits, items: {} }));
  if (period) p.period(period).click();
  return p.text("sys-say");
};

test("SPEC-0910 the headline: 101 hours in 24 is about 4 items, with the main reason's share", async () => {
  const waits = [...spread("gate_slot", 36 * H), ...spread("usage_limit", 35 * H + 21 * 60),
                 ...spread("merge_held", 29 * H + 39 * 60)];
  const p = await page(fixture({ waits, items: {} }));
  assert.equal(p.text("sys-say"),
    "About 4 items were held up at any time in the last 24 hours. Main reason: no free slot (36%)");
  assert.equal(p.reason("slot").textContent, "No free slot36%");
  assert.equal(p.reason("limit").textContent, "Claude usage limit35%");
  assert.equal(p.reason("merge").textContent, "Another merge was going first29%");
});

test("SPEC-0910 the headline: under one, about one, and each period divides by its own length", async () => {
  const day = (avg) => said(spread("gate_slot", Math.round(avg * 24 * H)));
  for (const avg of [0.7, 0.999]) assert.match(await day(avg), /^Less than one item was held up at any time in /);
  for (const avg of [1, 1.4]) assert.match(await day(avg), /^About 1 item was held up at any time in /);
  assert.match(await day(1.5), /^About 2 items were held up /);
  const two = [["a", T - 6 * H, T, "gate_slot"], ["b", T - 6 * H, T, "gate_slot"]];
  assert.match(await said(two, "6 hours"), /^About 2 items were held up at any time in the last 6 hours\./);
  assert.match(await said(two), /^Less than one item was held up at any time in the last 24 hours\./);
  const four = ["a", "b", "c", "d"].map((c) => [c, T - 24 * H, T, "gate_slot"]);
  assert.match(await said(four, "2 days"), /^About 2 items were held up at any time in the last 2 days\./);
  assert.match(await said(four), /^About 4 items were held up at any time in the last 24 hours\./);
});

test("SPEC-0910 the reason list: shares add up to 100 and the headline says the list's", async () => {
  const waits = ["merge_held", "gate_slot", "usage_limit"].map((c) => [c, T - H, T, c]);
  const p = await page(fixture({ waits, items: {} }));
  assert.deepEqual(p.all("sys-row").slice(0, 3).map((r) => r.textContent),
    ["Claude usage limit34%", "No free slot33%", "Another merge was going first33%"]);
  assert.match(p.text("sys-say"), /Main reason: Claude usage limit \(34%\)$/);
  assert.ok(!p.panel().includes("Time added up over all items"));
  const chart = p.one("sys-plot").find((e) => e.tag === "svg")[0];
  assert.equal(chart.attrs["aria-label"],
    "Items held up over time by reason; the list beside it has each reason's share");
});

test("SPEC-0910 waiting for another item: items on average, no duration, outside the shares", async () => {
  const waits = [["c1", T - H, T, "gate_slot"]];
  for (let i = 0; i < 8; i++) waits.push(["d" + i, T - 24 * H, T, "dependency"]);
  const p = await page(fixture({ waits }));
  const after = () => p.one("sys-after");
  const value = () => after().find((e) => e.classList.contains("sys-time"))[0].textContent;
  assert.equal(after().textContent, "Waiting for another itemabout 8 items, planned order, not in the chart");
  assert.equal(value(), "");
  assert.equal(p.reason("slot").textContent, "No free slot100%");
  after().click();
  assert.equal(after().textContent, "Waiting for another itemabout 8 items, planned order, in the chart");
  assert.equal(p.reason("slot").textContent, "No free slot100%");
  const none = await page(fixture({ waits: [["c1", T - H, T, "gate_slot"]] }));
  assert.equal(none.one("sys-after").textContent, "Waiting for another itemplanned order, not in the chartnone");
  none.one("sys-after").click();
  assert.equal(none.one("sys-after").textContent, "Waiting for another itemplanned order, in the chartnone");
});

test("SPEC-0910 opened lists: the heading counts items and shows no summed time", async () => {
  const p = await page(fixture({ waits: [["c1", T - H, T, "gate_slot"], ["c2", T - H, T, "gate_slot"]] }));
  const heading = () => p.one("sys-panel").find((e) => e.tag === "h2")[0].textContent;
  const times = () => p.all("sys-time").map((e) => e.textContent);
  p.reason("slot").click();
  assert.equal(heading(), "Held up 2 items");
  assert.deepEqual(times(), ["1 h", "1 h"]);
  p.escape();
  p.all("bar").filter((b) => b.find((e) => e.classList.contains("s-slot")).length).pop().click();
  assert.equal(heading(), "Held up 2 items");
  assert.equal(times().length, 2);
  p.escape();
  p.per("lim").click();
  assert.equal(heading(), "Held up 1 item");
  assert.deepEqual(times(), ["1 h"]);
});

test("the chart stacks by reason, and the five lanes total their time or their count", async () => {
  const p = await page(fixture());
  const parts = (key) => p.one("sys-plot").find((e) => e.classList.contains("part") && e.classList.contains("s-" + key));
  assert.ok(parts("limit").length && parts("slot").length && parts("other").length);
  assert.equal(parts("after").length, 0);
  assert.deepEqual(p.lanes(), [["Claude usage limit", "1 h"], ["nw restarts", "1 time"],
    ["Main failing", "1 h 30 min"], ["Test machines and disk", "1 h"], ["Settings changed", "1 change"]]);
  const width = (title) => Number(p.per(title).find((e) => e.classList.contains("v"))[0].attrs.width);
  assert.equal(width("run"), 2);                     // under a minute: still seen
  assert.equal(width("set"), 2);
  assert.equal(p.per("old"), undefined);
  p.reason("slot").click();
  assert.ok(parts("limit").every((e) => e.classList.contains("dim")));
  assert.ok(!parts("slot").some((e) => e.classList.contains("dim")));
  const empty = await page(fixture({ periods: [] }));
  assert.deepEqual(empty.lanes().map((l) => l[1]), ["none", "none", "none", "none", "none"]);
});

test("the reasons: shares, other last, waiting for another item off until chosen", async () => {
  const p = await page(fixture());
  const rows = () => p.all("sys-row").map((r) => r.textContent);
  assert.deepEqual(rows(), ["Claude usage limit48%", "No free slot32%", "Stopped, needed a decisionunder 1%",
    "Another merge was going firstnone", "nw was restartingnone", "Between steps, or not recorded20%",
    "Waiting for another itemless than one item, planned order, not in the chart"]);
  p.one("sys-after").click();
  assert.match(rows()[6], /planned order, in the chart/);
  assert.equal(p.one("sys-after").attrs["aria-pressed"], "true");
  assert.ok(p.one("sys-plot").find((e) => e.classList.contains("s-after")).length);
});

test("temporary space has its own row only when the window has such time", async () => {
  const p = await page(fixture());
  assert.equal(p.reason("temp"), undefined);
  const q = await page(fixture({ waits: [["c1", T - H, T, "temp_space"], ["c2", T - H, T, "brand_new"]] }));
  assert.equal(q.reason("temp").textContent, "Low temporary space50%");
  assert.equal(q.reason("other").textContent, "Between steps, or not recorded50%");
  const old = await page(fixture({ waits: [["c1", T - 30 * H, T - 29 * H, "temp_space"]] }));
  assert.equal(old.reason("temp"), undefined);
});

test("a reason lists its items; Back and Escape return", async () => {
  const p = await page(fixture());
  p.reason("slot").click();
  assert.deepEqual(p.names(), ["IDEA-1", "IDEA-2"]);
  assert.match(p.panel(), /No free slot/);
  assert.match(p.panel(), /Held up 2 items/);
  assert.ok(!p.panel().includes("in all"));
  assert.ok(p.one("sys-panel").classList.contains("sel"));
  assert.ok(p.all("pj-s3").length, "the project tag");
  p.one("sys-back").click();
  assert.ok(p.reason("slot") && !p.one("sys-panel").classList.contains("sel"));
  p.reason("merge").click();
  assert.match(p.panel(), /Held nothing up/);
  p.escape();
  assert.ok(p.reason("merge"));
});

test("a long list: the first 12 by time, then how many more, and those under a minute", async () => {
  const waits = [];
  for (let i = 0; i < 15; i++) waits.push(["n" + i, T - H, T - H + 100 + i * 60, "gate_slot"]);
  waits.push(["s1", T - H, T - H + 10, "gate_slot"], ["s2", T - H, T - H + 20, "gate_slot"]);
  const p = await page(fixture({ waits, items: {} }));
  p.reason("slot").click();
  const rows = p.all("sys-row").map((r) => r.textContent);
  assert.equal(rows.length, 12);
  assert.ok(rows[0].startsWith("n14") && rows[11].startsWith("n3"), rows.join("|"));
  assert.match(p.panel(), /Held up 17 items/);
  assert.match(p.panel(), /and 3 more/);
  assert.match(p.panel(), /2 more for under a minute each/);
});

test("a bar lists what was held at that time, with this machine's line", async () => {
  const p = await page(fixture());
  const bars = p.all("bar");
  const full = bars.filter((b) => b.find((e) => e.classList.contains("s-limit")).length);
  full[0].fire("mousemove", { clientX: 10, clientY: 10 });
  assert.ok(p.one("sys-tip").classList.contains("on"));
  assert.match(p.text("sys-tip"), /Claude usage limit: /);
  full[0].fire("mouseleave");
  assert.ok(!p.one("sys-tip").classList.contains("on"));
  full[0].click();
  assert.match(p.panel(), /Held up at this time/);
  assert.ok(p.names().includes("IDEA-1"));
  assert.match(p.text("sys-machine"), /^This machine then: at least \d\.0 GB of memory free, processor up to \d+% busy, at most \d agents and \d test runs?$/);
});

test("a mark lists what it held up, under its own heading", async () => {
  const p = await page(fixture());
  p.per("lim").click();
  assert.match(p.panel(), /lim title/);
  assert.match(p.panel(), /reset 3:00 pm/);
  assert.match(p.panel(), /Held up 1 item/);
  assert.ok(!p.panel().includes("in all"));
  assert.deepEqual(p.names(), ["IDEA-1"]);
  assert.equal(p.text("sys-machine"),
    "This machine then: at least 2.0 GB of memory free, processor up to 90% busy, at most 5 agents and 1 test run");
  p.escape();
  p.per("local").click();
  assert.match(p.panel(), /Waiting for a slot or a merge in this time/);
  assert.ok(!p.panel().includes("Held up 1"));
  assert.ok(p.one("sys-machine"));
  p.escape();
  p.per("worker").click();
  assert.deepEqual(p.names(), ["IDEA-2"]);
  assert.equal(p.one("sys-machine"), undefined);
  p.escape();
  p.per("set").click();
  assert.equal(p.all("sys-row").length, 0);
  assert.ok(!p.panel().includes("Held"));
  p.escape();
  p.per("main").click();
  assert.match(p.panel(), /Held nothing up/);
});

test("a bar leaves waiting for another item out until it is chosen", async () => {
  const waits = [["c1", T - H, T, "gate_slot"], ["c2", T - H, T, "dependency"]];
  const p = await page(fixture({ waits }));
  const last = () => p.all("bar").filter((b) => b.find((e) => e.classList.contains("s-slot")).length).pop();
  last().click();
  assert.deepEqual(p.names(), ["IDEA-1"]);
  p.escape();
  p.one("sys-after").click();
  last().click();
  assert.deepEqual(p.names().sort(), ["IDEA-1", "IDEA-2"]);
});

test("a mark still in force runs to now, has a tooltip, and a part of a sample is said alone", async () => {
  const p = await page(fixture({ periods: [mark("open", "limit", { end: null, backend: "claude" })],
                                 machine: [[T - H, null, 0.5, null, null]] }));
  assert.deepEqual(p.lanes()[0], ["Claude usage limit", "2 h"]);
  p.per("open").fire("mousemove", { clientX: 1, clientY: 1 });
  assert.match(p.text("sys-tip"), /^open title.*2 h$/);
  p.per("open").fire("mouseleave");
  p.per("open").click();
  assert.equal(p.text("sys-machine"), "This machine then: processor up to 50% busy");
});

test("no samples, no machine line", async () => {
  const p = await page(fixture({ machine: [] }));
  p.per("lim").click();
  assert.equal(p.one("sys-machine"), undefined);
});

test("a mark is chosen with the keyboard and keeps the focus", async () => {
  const p = await page(fixture());
  const g = p.per("lim");
  assert.deepEqual([g.attrs.tabindex, g.attrs.role], ["0", "button"]);
  g.focus();
  g.key("x");
  assert.ok(p.reason("slot"));
  g.key("Enter");
  assert.match(p.panel(), /Back to all reasons/);
  assert.equal(p.doc.activeElement, p.per("lim"));
  p.escape();
  p.per("worker").key(" ");
  assert.match(p.panel(), /worker title/);
});

test("another backend: the wording is Usage limit", async () => {
  const d = fixture();
  d.periods.push(mark("cur", "limit", { backend: "cursor" }));
  const p = await page(d);
  assert.equal(p.reason("limit").textContent, "Usage limit48%");
  assert.equal(p.lanes()[0][0], "Usage limits");
  assert.match(p.text("sys-say"), /Main reason: usage limit \(48%\)/);
});

test("it asks again each minute and keeps the period, the choice and the selection", async () => {
  const second = fixture();
  const third = fixture({ periods: [] });
  const p = await page([ok(fixture(), '"1"'), ok(second, '"2"'), ok(third, '"3"')]);
  p.period("2 days").click();
  p.one("sys-after").click();
  p.per("lim").click();
  await p.tick();
  assert.deepEqual(p.asked[1], ["/api/system", { "If-None-Match": '"1"' }]);
  assert.equal(p.period("2 days").attrs["aria-pressed"], "true");
  assert.match(p.panel(), /lim title/);
  assert.ok(p.one("sys-plot").find((e) => e.classList.contains("s-after")).length);
  await p.tick();                                   // the chosen mark is gone
  assert.ok(p.reason("slot") && !p.one("sys-panel").classList.contains("sel"));
  assert.equal(p.period("2 days").attrs["aria-pressed"], "true");
});

test("a hidden or left page asks nothing", async () => {
  const p = await page(fixture());
  p.show("hidden");
  await p.tick();
  assert.equal(p.asked.length, 1);
  p.show("visible");
  await flush();
  assert.equal(p.asked.length, 2);
  p.system.route("#/");
  await p.tick();
  assert.equal(p.asked.length, 2);
  assert.ok(p.host.classList.contains("hidden") && !p.doc.body.classList.contains("system"));
});

test("a failed or loading answer says so and keeps what was drawn", async () => {
  const loading = { res: { status: 503, headers: { get: () => "2" } }, val: { loading: true } };
  const failed = { res: { status: 503, headers: { get: () => null } }, val: { error: "OSError: no log" } };
  const same = { res: { status: 304 }, val: null };
  const p = await page([loading, ok(fixture()), failed, loading, same]);
  assert.match(p.text("sys-status"), /Loading the system/);
  await p.clock.advance(2000, flush);
  assert.ok(p.one("sys-status").classList.contains("hidden"));
  await p.tick();
  assert.equal(p.text("sys-status"), "Can't load the system's history: OSError: no log. What is shown may be old.");
  assert.ok(p.reason("slot") && p.all("sys-lane").length === 5);
  await p.tick();
  assert.match(p.text("sys-status"), /Loading/);
  assert.ok(p.reason("slot"));
  await p.clock.advance(2000, flush);
  assert.ok(p.one("sys-status").classList.contains("hidden"));
});

test("a copy the server holds as old says when it is from, until a current one comes", async () => {
  const same = { res: { status: 304 }, val: null };
  const held = ok(fixture({ held: true, saved_at: T - 2 * H }), '"held-1"');
  const p = await page([held, same, ok(fixture(), '"2"'), same], { now: () => T * 1000 });
  const line = /^What is shown is from \d{1,2}:\d{2} [ap]m; a newer one is being built\.$/;
  assert.match(p.text("sys-status"), line);
  assert.ok(p.reason("slot"), "the old copy is drawn");
  await p.clock.advance(5000, flush);             // asked again after seconds, not a minute
  assert.equal(p.asked.length, 2);
  assert.match(p.text("sys-status"), line);       // unchanged on the server: still the old one
  await p.clock.advance(5000, flush);
  assert.equal(p.asked.length, 3);
  assert.ok(p.one("sys-status").classList.contains("hidden"));
  await p.clock.advance(5000, flush);
  assert.equal(p.asked.length, 3);                // a current one is asked again after a minute
  const yesterday = await page(fixture({ held: true, saved_at: T - 30 * H }), { now: () => T * 1000 });
  assert.match(yesterday.text("sys-status"), /^What is shown is from [A-Z][a-z]{2} \d{1,2}:\d{2} [ap]m;/);
});

test("what could not be read is one line in the panel", async () => {
  const p = await page(fixture({ gaps: ["runner.jsonl: missing", "c9: OSError"] }));
  assert.equal(p.text("sys-gaps"), "Not all could be read: runner.jsonl: missing; c9: OSError");
  assert.equal((await page(fixture())).one("sys-gaps"), undefined);
});

test("the document's text stays text, and nothing sets a style attribute", async () => {
  const bad = "<img src=x onerror=alert(1)>";
  const d = fixture();
  d.items.c1 = { name: bad, title: bad, project: bad, color: 0 };
  d.periods[0].title = bad;
  const p = await page(d);
  p.all("per")[0].click();
  assert.ok(p.panel().includes(bad));
  assert.equal(p.doc.created.filter((e) => e.tag === "img").length, 0);
  assert.equal(p.doc.attrWrites.filter((w) => w[1] === "style").length, 0);
  const js = fs.readFileSync(path.join(STATIC, "system.js"), "utf8");
  for (const word of ["innerHTML", "insertAdjacentHTML", 'setAttribute("style"', "setAttribute('style'", "style="])
    assert.ok(!js.includes(word), word);
});

test("the router: the header link, the views and the title", async () => {
  const { createApp } = require(path.join(STATIC, "app.js"));
  const html = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
  const doc = new Document([...html.matchAll(/ id="([\w-]+)"/g)].map((m) => m[1]));
  const asked = [];
  const env = { document: doc, location: { hash: "#/system" }, now: () => T * 1000, visibility: () => "visible",
                setTimeout: () => 1, clearTimeout() {},
                fetch: async (u) => { asked.push(u); return { status: 0 }; } };
  const app = createApp(env);
  const go = async (hash) => { env.location.hash = hash; app.route(); await flush(); };
  await go("#/system");
  assert.equal(doc.byId["system-link"].attrs["aria-current"], "page");
  assert.ok(doc.byId.main.classList.contains("hidden") && !doc.byId.system.classList.contains("hidden"));
  assert.ok(doc.body.classList.contains("system") && !doc.body.classList.contains("home"));
  assert.equal(doc.title, "System · nightwright");
  assert.deepEqual(asked, ["/api/system"]);
  await go("#/ideas");
  assert.equal(doc.byId["system-link"].attrs["aria-current"], undefined);
  assert.ok(doc.byId.system.classList.contains("hidden") && !doc.body.classList.contains("system"));
  assert.notEqual(doc.title, "System · nightwright");
  await go("#/system");
  assert.equal(doc.title, "System · nightwright");
  await go("#/");
  assert.equal(doc.title, "nightwright");
  assert.ok(!doc.byId.main.classList.contains("hidden"));
});
