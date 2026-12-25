"use strict";
// SPEC-0614: the page's #/flow view on real `GET /api/flow/aggregate` output. NW_AGG_FIXTURE is
// written by tests/test_dashboard_flow_aggregate.py from the running server.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { Document, Clock, checkGeometry, overlayEdges } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const APP = require(path.join(STATIC, "app.js"));
const HTML = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const IDS = [...HTML.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
const SKIP = { skip: !process.env.NW_AGG_FIXTURE };
const fixture = () => JSON.parse(fs.readFileSync(process.env.NW_AGG_FIXTURE, "utf8"));
const settle = () => new Promise((r) => setImmediate(r));
const settled = async () => { for (let i = 0; i < 8; i += 1) await settle(); };
const resp = (status, body) => ({ status, headers: { get: () => null }, json: async () => body });

/* the page, its aggregate requests answered by `answer(params)` */
async function open(hash, answer) {
  const doc = new Document(IDS);
  const clock = new Clock(Date.now());
  const calls = [];
  const location = { hash, pathname: "/", search: "" };
  const app = APP.createApp({
    document: doc, location, history: { replaceState() {} }, storage: null,
    now: () => clock.now(),
    setTimeout: (f, ms) => clock.setTimeout(f, ms),
    clearTimeout: (id) => clock.clearTimeout(id),
    visibility: () => doc.visibilityState,
    fetch: async (url) => {
      if (!url.startsWith("/api/flow/aggregate?")) return resp(304, null);
      const params = Object.fromEntries(new URLSearchParams(url.split("?")[1]));
      calls.push(params);
      return answer(params);
    },
  });
  app.start();
  await settled();
  const at = (id) => doc.getElementById(id);
  const go = async (h) => { location.hash = h; app.route(); await settled(); };
  const control = (cls) => at("agg-bar").find((e) => e.classList.contains(cls))[0];
  return { app, doc, calls, location, at, go, control };
}

const byClass = (root, cls) => root.find((e) => e.classList.contains(cls));
const svgOf = (t) => t.at("agg-graph").find((e) => e.tag === "svg")[0];
const nodeOf = (t, id) => byClass(svgOf(t), "flow-node").find((g) => g.attrs["data-node"] === id);
const textOf = (t, cls) => byClass(t.doc.getElementById("agg-summary"), cls)[0].textContent;

test("the page is linked from the first screen and hides the other views", SKIP, async () => {
  assert.ok(fs.readFileSync(path.join(STATIC, "home.js"), "utf8").includes('goto("#/flow")'));   // the slots preview
  const fx = fixture();
  const t = await open("", () => resp(200, fx.all));
  assert.equal(t.calls.length, 0, "read only when opened");
  await t.go("#/flow");
  assert.ok(t.at("main").classList.contains("hidden"));
  assert.ok(!t.at("agg").classList.contains("hidden"));
  await t.go("");
  assert.ok(!t.at("main").classList.contains("hidden"));
  assert.ok(t.at("agg").classList.contains("hidden"));
});

test("routing and filters", SKIP, async () => {
  const fx = fixture();
  const t = await open("#/flow", (p) => resp(200, p.project ? fx.project : fx.all));
  assert.deepEqual(t.calls, [{ project: "", since: "", until: "" }]);
  await t.go("#/flow//2026-12-01");
  assert.deepEqual(t.calls.at(-1), { project: "", since: "2026-12-01", until: "" });
  await t.go("#/flow///2026-12-31");
  assert.deepEqual(t.calls.at(-1), { project: "", since: "", until: "2026-12-31" });
  assert.equal(t.control("agg-until").value, "2026-12-31");

  const select = t.control("agg-project");
  assert.deepEqual(select.children.map((o) => o.value), ["", ...fx.all.projects]);
  select.value = "Other";
  select.fire("change");
  assert.equal(t.location.hash, "#/flow/Other//2026-12-31");
  t.app.route();
  await settled();
  assert.deepEqual(t.calls.at(-1), { project: "Other", since: "", until: "2026-12-31" });
  assert.equal(t.control("agg-project"), select, "the bar is not rebuilt");

  const until = t.control("agg-until");
  until.value = "";
  until.fire("change");
  assert.equal(t.location.hash, "#/flow/Other");
  t.app.route();
  await settled();
  const before = t.calls.length;
  t.control("agg-refresh").click();
  await settled();
  assert.equal(t.calls.length, before + 1);
});

test("a late response for old filters is dropped", SKIP, async () => {
  const fx = fixture();
  let release;
  const held = new Promise((r) => { release = r; });
  const t = await open("#/flow", (p) => (p.project ? resp(200, fx.project) : held));
  await t.go("#/flow/Other");
  const newer = textOf(t, "agg-sample");
  assert.ok(newer.startsWith("1 campaign: "), newer);
  release(resp(200, fx.all));
  await settled();
  assert.equal(textOf(t, "agg-sample"), newer);
});

test("sample line, loops, edge counts, weights and other transitions", SKIP, async () => {
  const fx = fixture();
  const d = fx.all;
  const t = await open("#/flow", () => resp(200, d));
  const s = d.sample;
  const line = textOf(t, "agg-sample");
  assert.ok(line.startsWith(`${s.campaigns} campaigns: ${s.merged} merged, ${s.handed_off} handed off, ` +
                            `${s.abandoned} abandoned, ${s.live} live`), line);
  assert.ok(line.includes("1 unreadable") && line.includes(`${s.with_gaps} with gaps`));
  assert.ok(line.includes(`${d.span.first.slice(0, 10)} to ${d.span.last.slice(0, 10)}`));
  assert.equal(textOf(t, "agg-loops"),
               `loops: ${d.loops.total} total, median ${d.loops.median}, max ${d.loops.max}`);
  assert.equal(svgOf(t).attrs["aria-label"], d.caption);

  const drawn = d.definition.edges.filter((e) => d.edges[e.id]);
  const max = Math.max(...drawn.map((e) => d.edges[e.id]));
  assert.deepEqual(byClass(svgOf(t), "flow-count").map((n) => Number(n.textContent)).sort(),
                   drawn.map((e) => d.edges[e.id]).sort());
  const weights = byClass(svgOf(t), "flow-edge")
    .map((p) => [1, 2, 3, 4].find((w) => p.classList.contains(`is-w${w}`)))
    .filter(Boolean);
  assert.deepEqual(weights.sort(), drawn.map((e) => Math.ceil(4 * d.edges[e.id] / max)).sort());
  assert.ok(weights.includes(4));
  assert.equal(byClass(svgOf(t), "is-current").length, 0);

  const other = t.at("agg-other").textContent;
  assert.ok(other.startsWith("Other transitions"));
  d.other.forEach((o) => assert.ok(other.includes(`${o.from} → ${o.to} ×${o.count}`)));
});

test("left to right in a scroll box, four-digit pills clear, overlay edges on select", SKIP, async () => {
  const d = fixture().all;
  d.definition.edges.filter((e) => e.counted && d.edges[e.id]).forEach((e) => { d.edges[e.id] = 8888; });
  const t = await open("#/flow", () => resp(200, d));
  const svg = svgOf(t);
  const [box] = byClass(t.at("agg-graph"), "flow-scroll");
  assert.equal(box.children[0], svg);
  assert.equal(svg.style.minWidth, svg.attrs.viewBox.split(" ")[2] + "px");
  assert.equal(box.scrollLeft, 0, "#/flow starts at the left");
  assert.ok(checkGeometry(svg, d.definition) > 0);          // LR order, boxes, paths and pills
  const hidden = overlayEdges(d.definition, d.edges, "full");
  assert.equal(byClass(svg, "flow-edge").filter((p) => p.classList.contains("is-overlay")).length, hidden.length);
  assert.equal(byClass(svg, "is-shown").length, 0);
  box.scrollLeft = 77;
  nodeOf(t, "implement").click();
  const touching = hidden.filter((e) => e.from === "implement" || e.to === "implement");
  assert.ok(touching.length > 0);
  assert.equal(byClass(svgOf(t), "flow-edge").filter((p) => p.classList.contains("is-shown")).length, touching.length);
  assert.equal(byClass(t.at("agg-graph"), "flow-scroll")[0].scrollLeft, 77);
});

test("node detail shows time and cost with their coverage", SKIP, async () => {
  const fx = fixture();
  const d = fx.all;
  const t = await open("#/flow", () => resp(200, d));
  const size = d.sample.campaigns;
  const row = d.nodes.implement;
  assert.ok(nodeOf(t, "implement").textContent.includes(`×${row.visits}`));
  nodeOf(t, "implement").click();
  const detail = () => t.at("agg-node").textContent;
  assert.match(detail(), new RegExp(`time [0-9hms ]+, recorded in ${row.time_campaigns} of ${size} campaigns`));
  assert.ok(detail().includes(`cost ${APP.formatUsd(row.cost_usd)}, recorded in ${row.cost_campaigns} of ${size} campaigns`));
  assert.equal(nodeOf(t, "implement").attrs["aria-pressed"], "true");

  nodeOf(t, "gate_run").click();
  assert.equal(d.nodes.gate_run.cost_usd, null);
  assert.ok(detail().includes("cost not recorded"));
  assert.ok(detail().includes("Gates (all)"));
  nodeOf(t, "delivered").click();
  assert.ok(detail().includes("time not recorded"));
});

test("an empty sample keeps the sample and loops lines; a failure is said", SKIP, async () => {
  const fx = fixture();
  let status = 200;
  const t = await open("#/flow//2999-01-01", () => (status === 200 ? resp(200, fx.empty)
    : resp(400, { error: "invalid date 'x'" })));
  assert.equal(textOf(t, "agg-sample").split(" · ")[0],
               "0 campaigns: 0 merged, 0 handed off, 0 abandoned, 0 live");
  assert.equal(textOf(t, "agg-loops"), "loops: 0 total, median none, max none");
  assert.equal(byClass(svgOf(t), "flow-count").length, 0);
  status = 400;
  t.control("agg-refresh").click();
  await settled();
  assert.equal(t.at("agg-msg").textContent, "Can't load the flow (400: invalid date 'x').");
});

test("a long figure line is split and every box grows with it", SKIP, async () => {
  const d = fixture().all;
  d.nodes.implement.visits = 1234;
  d.nodes.implement.time_s = 432300;
  d.nodes.implement.time_basis = "agent";
  const t = await open("#/flow", () => resp(200, d));
  const lines = nodeOf(t, "implement").find((e) => e.tag === "text").map((e) => e.textContent);
  assert.deepEqual(lines.slice(1, 3), ["×1234", "120h 5m agent"]);
  const boxes = byClass(svgOf(t), "flow-box").map((r) => r.attrs.height);
  assert.equal(new Set(boxes).size, 1);
  assert.ok(Number(boxes[0]) >= lines.length * 12);
});
