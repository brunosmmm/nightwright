"use strict";
// SPEC-0413 test support: a minimal DOM for src/nightwright/agentic/dashboard/static/app.js.
// The markup setters throw, every created element is recorded, and replaceChildren calls are
// counted per element id so a test can tell a data re-render from an age tick.

const assert = require("node:assert/strict");

class TextNode {
  constructor(text) { this.nodeType = 3; this.data = String(text); }
  get textContent() { return this.data; }
}

class ClassList {
  constructor() { this.set = new Set(); }
  add(...c) { c.forEach((x) => this.set.add(x)); }
  remove(...c) { c.forEach((x) => this.set.delete(x)); }
  contains(c) { return this.set.has(c); }
  toggle(c, force) {
    const on = force === undefined ? !this.set.has(c) : !!force;
    if (on) this.set.add(c); else this.set.delete(c);
    return on;
  }
  toString() { return [...this.set].join(" "); }
}

class Element {
  constructor(doc, tag) {
    this.nodeType = 1;
    this.doc = doc;
    this.tag = tag;
    this.id = null;
    this.children = [];
    this.attrs = {};
    this.classList = new ClassList();
    this.replaced = 0;
    this.written = 0;                   // SPEC-0636: replaceChildren and textContent writes
    this.parentNode = null;
    this.listeners = {};
    this.style = {};                    // SPEC-0615: what the page sets through CSSOM
    Object.defineProperty(this.style, "setProperty", { value: (k, v) => { this.style[k] = String(v); } });
  }
  // SPEC-0429: the inbox controls listen for clicks / input; `fire` stands in for the browser
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  fire(type, more) { (this.listeners[type] || []).forEach((fn) => fn({ type, preventDefault() {}, ...more })); }
  click(more) { this.fire("click", more); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  // SPEC-0611: the flow nodes take keys and keep the focus across a redraw
  key(k) { (this.listeners.keydown || []).forEach((fn) => fn({ type: "keydown", key: k, preventDefault() {} })); }
  focus(options) { this.focused = options; this.doc.activeElement = this; }
  contains(e) { return e === this || this.all().includes(e); }
  // SPEC-0717: on the page, under one of the page's own elements or the body
  get isConnected() {
    return this === this.doc.body || Object.values(this.doc.byId).includes(this) ||
      !!(this.parentNode && this.parentNode.isConnected);
  }
  // every element below this one (depth first), for tests to find controls
  all() { return this.children.filter((c) => c.nodeType === 1).flatMap((c) => [c, ...c.all()]); }
  find(pred) { return this.all().filter(pred); }
  // SPEC-0636: as in a browser, a node has one parent, never goes inside itself, and a subtree
  // that is detached or re-inserted loses the focus
  appendChild(n) { this.blur([n]); this.adopt(n); this.children.push(n); return n; }
  insertBefore(n, ref) {
    this.blur([n]);
    this.adopt(n);
    this.children.splice(this.children.indexOf(ref), 0, n);
    return n;
  }
  removeChild(n) {
    this.blur([n]);
    this.children = this.children.filter((c) => c !== n);
    n.parentNode = null;
    return n;
  }
  replaceChildren(...nodes) {
    this.blur([...this.children, ...nodes]);
    this.children.forEach((c) => { c.parentNode = null; });
    nodes.forEach((n) => this.adopt(n));
    this.children = nodes;
    this.replaced += 1;
    this.written += 1;
  }
  blur(moved) {
    // as in a browser, a subtree that is detached or re-inserted loses its sideways scroll too
    moved.filter((c) => c.nodeType === 1).forEach((c) => [c, ...c.all()].forEach((e) => {
      if (e.scrollLeft) e.scrollLeft = 0;
    }));
    const active = this.doc.activeElement;
    if (active && moved.some((c) => c.nodeType === 1 && c.contains(active))) this.doc.activeElement = null;
  }
  adopt(n) {
    if (n.nodeType === 1 && n.contains(this)) throw new Error("HierarchyRequestError");
    if (n.parentNode) n.parentNode.children = n.parentNode.children.filter((c) => c !== n);
    n.parentNode = this;
  }
  // SPEC-0636: the layout is the test's
  getBoundingClientRect() { return (this.doc.layout && this.doc.layout(this)) || { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; }
  setAttribute(k, v) { this.attrs[k] = String(v); this.doc.attrWrites.push([this.tag, k, String(v)]); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  get textContent() { return this.children.map((c) => c.textContent).join(""); }
  set textContent(v) {
    const s = String(v);
    this.blur(this.children);
    this.written += 1;
    this.children = s === "" ? [] : [new TextNode(s)];
  }
  get innerHTML() { throw new Error("innerHTML read"); }
  set innerHTML(v) { throw new Error("innerHTML write"); }
  get outerHTML() { throw new Error("outerHTML read"); }
  set outerHTML(v) { throw new Error("outerHTML write"); }
  insertAdjacentHTML() { throw new Error("insertAdjacentHTML"); }
  // a stable text dump of this subtree, for "the tree did not change" assertions
  dump() {
    const kids = this.children.map((c) => (c.nodeType === 3 ? JSON.stringify(c.data) : c.dump())).join(",");
    return `<${this.tag}.${this.classList}${JSON.stringify(this.attrs)}${this.value !== undefined ? "=" + this.value : ""}>[${kids}]`;
  }
}

class Document {
  constructor(ids) {
    this.created = [];
    this.attrWrites = [];
    this.listeners = {};
    this.byId = {};
    this.hidden = false;
    this.innerHeight = 0;
    this.body = new Element(this, "body");   // SPEC-0662: the view's class
    this.scrollY = 0;
    this.scrolls = [];                  // SPEC-0636: every scrollBy
    for (const id of ids) {
      const e = new Element(this, "div");
      e.id = id;
      this.byId[id] = e;
    }
  }
  scrollBy(x, y) { this.scrolls.push([x, y]); this.scrollY += y; }
  createElement(tag) { const e = new Element(this, tag); this.created.push(e); return e; }
  createElementNS(ns, tag) { const e = this.createElement(tag); e.ns = ns; return e; }
  createTextNode(t) { return new TextNode(t); }
  getElementById(id) { return this.byId[id] || null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  // SPEC-1005: `tag.class` only, over the body
  querySelectorAll(selector) {
    const [tag, cls] = selector.split(".");
    return this.body.find((e) => e.tag === tag && e.classList.contains(cls));
  }
  // SPEC-0802: a drag asks what lies under the pointer; a test sets `under`
  elementFromPoint() { return this.under || null; }
  fire(type, more) { [...(this.listeners[type] || [])].forEach((fn) => fn({ type, preventDefault() {}, stopPropagation() {}, ...more })); }
  get visibilityState() { return this.hidden ? "hidden" : "visible"; }
  setHidden(h) {
    this.hidden = h;
    (this.listeners.visibilitychange || []).forEach((fn) => fn());
  }
  get innerHTML() { throw new Error("document innerHTML"); }
  write() { throw new Error("document.write"); }
}

// A manual clock plus setTimeout queue: nothing runs until the test advances time.
class Clock {
  constructor(t0) { this.t = t0; this.timers = new Map(); this.seq = 0; }
  now() { return this.t; }
  setTimeout(fn, ms) { const id = ++this.seq; this.timers.set(id, { at: this.t + ms, fn, ms }); return id; }
  clearTimeout(id) { this.timers.delete(id); }
  get armed() { return [...this.timers.values()]; }
  // advance `ms`, firing due timers in order; `settle` runs after each so requests can finish
  async advance(ms, settle) {
    const end = this.t + ms;
    for (;;) {
      let next = null;
      let nid = null;
      for (const [id, tm] of this.timers) {
        if (tm.at <= end && (next === null || tm.at < next.at)) { next = tm; nid = id; }
      }
      if (next === null) break;
      this.timers.delete(nid);
      this.t = Math.max(this.t, next.at);
      next.fn();
      if (settle) await settle();
    }
    this.t = end;
  }
}

// ---- SPEC-0615: the geometry of a full flow graph, shared by the two page tests ----

const has = (e, cls) => e.classList.contains(cls);
const num = (e, k) => Number(e.attrs[k]);
const rectOf = (e) => ({ x0: num(e, "x"), y0: num(e, "y"), x1: num(e, "x") + num(e, "width"), y1: num(e, "y") + num(e, "height") });

// the points of an M / L / Q / Z path, curves sampled
function flatten(d) {
  const pts = [];
  for (const [, op, rest] of d.matchAll(/([MLQZ])([^MLQZ]*)/g)) {
    const v = rest.trim().split(/\s+/).map(Number);
    if (op === "M" || op === "L") pts.push([v[0], v[1]]);
    else if (op === "Z") pts.push(pts[0]);
    else {
      const [ax, ay] = pts[pts.length - 1];
      for (let i = 1; i <= 20; i += 1) {
        const t = i / 20, u = 1 - t;
        pts.push([u * u * ax + 2 * u * t * v[0] + t * t * v[2], u * u * ay + 2 * u * t * v[1] + t * t * v[3]]);
      }
    }
  }
  return pts;
}

// every point of the segments, half a unit apart
function samples(pts) {
  const out = [];
  for (let i = 1; i < pts.length; i += 1) {
    const [ax, ay] = pts[i - 1], [bx, by] = pts[i];
    const n = Math.max(1, Math.ceil(Math.hypot(bx - ax, by - ay) * 2));
    for (let k = 0; k <= n; k += 1) out.push([ax + (bx - ax) * k / n, ay + (by - ay) * k / n]);
  }
  return out;
}

const apart = (a, b, by) => a.x1 + by <= b.x0 + 0.05 || b.x1 + by <= a.x0 + 0.05 ||
  a.y1 + by <= b.y0 + 0.05 || b.y1 + by <= a.y0 + 0.05;
const outside = ([x, y], r, by) => x <= r.x0 - by + 0.05 || x >= r.x1 + by - 0.05 || y <= r.y0 - by + 0.05 || y >= r.y1 + by - 0.05;
const onBorder = ([x, y], r) => x >= r.x0 - 0.5 && x <= r.x1 + 0.5 && y >= r.y0 - 0.5 && y <= r.y1 + 0.5 &&
  (Math.abs(x - r.x0) < 0.5 || Math.abs(x - r.x1) < 0.5 || Math.abs(y - r.y0) < 0.5 || Math.abs(y - r.y1) < 0.5);

// the words of the graph that are not in a box, at a generous width per character
function words(svg) {
  return svg.find((e) => e.tag === "text" && (has(e, "flow-head") || has(e, "flow-edge-label"))).map((t) => {
    const head = has(t, "flow-head"), w = (head ? 7 : 5.5) * t.textContent.length;
    const x = num(t, "x") - (head && has(t, "flow-frame-label") ? 0 : w / 2), y = num(t, "y");
    return { text: t.textContent, x0: x, x1: x + w, y0: y - (head ? 10 : 8), y1: y + 2 };
  });
}

// boxes by column and row, paths round them, pills clear of everything; returns the pill count
function checkGeometry(svg, definition) {
  const [, , width, height] = svg.attrs.viewBox.split(" ").map(Number);
  const view = { x0: 0, y0: 0, x1: width, y1: height };
  const inside = (r, what) => assert.ok(r.x0 >= 0 && r.y0 >= 0 && r.x1 <= width && r.y1 <= height, `${what} outside`);
  assert.equal(svg.attrs.width, "100%");
  const boxes = {};
  svg.find((e) => has(e, "flow-node")).forEach((g) => { boxes[g.attrs["data-node"]] = rectOf(g.find((e) => has(e, "flow-box"))[0]); });
  const at = definition.layout.full, ids = Object.keys(boxes);
  assert.equal(ids.length, definition.nodes.length);
  ids.forEach((a) => {
    inside(boxes[a], a);
    assert.ok(boxes[a].y1 - boxes[a].y0 >= 44, a);
    ids.forEach((b) => {
      if (a === b) return;
      assert.ok(apart(boxes[a], boxes[b], 0), `boxes ${a} ${b}`);
      for (const [i, lo] of [[0, "x0"], [1, "y0"]]) {
        assert.equal(Math.sign(boxes[a][lo] - boxes[b][lo]), Math.sign(at[a][i] - at[b][i]), `order ${a} ${b}`);
      }
    });
  });
  const frames = svg.find((e) => has(e, "flow-frame")).map(rectOf);
  frames.forEach((f) => {
    inside(f, "frame");
    assert.deepEqual([f.y0, f.y1], [frames[0].y0, frames[0].y1]);
  });

  const edges = svg.find((e) => has(e, "flow-edge")), heads = svg.find((e) => has(e, "flow-arrow"));
  assert.equal(edges.length, definition.edges.length);
  assert.equal(heads.length, edges.length);
  const strokes = [];
  edges.forEach((path, i) => {
    const e = definition.edges[i], pts = flatten(path.attrs.d);
    assert.ok(onBorder(pts[0], boxes[e.from]) && onBorder(pts[pts.length - 1], boxes[e.to]), `${e.id} ends`);
    for (const p of samples(pts).concat(samples(flatten(heads[i].attrs.d)))) {
      assert.ok(!outside(p, view, -0.01) || (p[0] >= 0 && p[0] <= width && p[1] >= 0 && p[1] <= height), e.id);
      for (const id of ids) {
        const r = boxes[id], own = id === e.from || id === e.to;
        assert.ok(outside(p, r, own ? 0 : 0.5), `${e.id} crosses ${id} at ${p}`);
      }
      strokes.push(p);
    }
  });
  frames.forEach((f) => strokes.push(...samples([[f.x0, f.y0], [f.x1, f.y0], [f.x1, f.y1], [f.x0, f.y1], [f.x0, f.y0]])));

  const text = words(svg).concat(svg.find((e) => e.tag === "g" && has(e, "flow-group"))
    .flatMap((g) => g.children.filter((c) => c.tag === "text" && has(c, "flow-marker")))
    .map((m) => ({ text: m.textContent, x0: num(m, "x") - 5, x1: num(m, "x") + 5, y0: num(m, "y") - 10, y1: num(m, "y") + 2 })));
  text.forEach((t, a) => {
    inside(t, t.text);
    ids.forEach((id) => assert.ok(apart(t, boxes[id], 0), `${t.text} in ${id}`));
    text.forEach((o, b) => { if (a < b) assert.ok(apart(t, o, 0), `${t.text} over ${o.text}`); });
    const crossed = strokes.filter((p) => !outside(p, t, 0));
    // an edge label is stroked over the frames; no path crosses a header or a marker
    if (!svg.find((e) => has(e, "flow-edge-label") && e.textContent === t.text).length) assert.equal(crossed.length, 0, `a line through ${t.text}`);
  });

  const pills = svg.find((e) => has(e, "flow-pill")), counts = svg.find((e) => has(e, "flow-count"));
  assert.equal(pills.length, counts.length);
  pills.forEach((pill, a) => {
    const r = rectOf(pill), c = counts[a], name = `pill ${c.textContent} at ${r.x0},${r.y0}`;
    assert.equal(r.x1 - r.x0, 6 * c.textContent.length + 8);
    assert.equal(r.y1 - r.y0, 14);
    assert.ok(Math.abs(num(c, "x") - (r.x0 + r.x1) / 2) < 0.01 && num(c, "y") > r.y0 && num(c, "y") < r.y1, name);
    assert.ok(r.x0 >= 2 && r.y0 >= 2 && r.x1 <= width - 2 && r.y1 <= height - 2, `${name}: viewBox`);
    strokes.forEach((p) => assert.ok(outside(p, r, 2), `${name}: line at ${p}`));
    ids.forEach((id) => assert.ok(apart(r, boxes[id], 2), `${name}: ${id}`));
    text.forEach((t) => assert.ok(apart(r, t, 2), `${name}: ${t.text}`));
    pills.forEach((o, b) => { if (a < b) assert.ok(apart(r, rectOf(o), 2), `${name}: another pill`); });
  });
  // every pill and label is drawn after every path
  const order = svg.children.map((c) => c.classList);
  const lastPath = order.reduce((k, c, i) => (c.contains("flow-edge") || c.contains("flow-arrow") ? i : k), -1);
  order.forEach((c, i) => { if (c.contains("flow-pill") || c.contains("flow-edge-label")) assert.ok(i > lastPath); });
  return pills.length;
}

// the overlay edges, worked out again from the definition and the counts
function overlayEdges(definition, counts, view) {
  const at = definition.layout[view];
  return definition.edges.filter((e) => e.counted !== false && !counts[e.id] &&
    !(e.kind === "forward" && at[e.from][1] === 0 && at[e.to][1] === 0 && at[e.to][0] - at[e.from][0] === 1));
}

module.exports = { Document, Element, Clock, checkGeometry, flatten, overlayEdges };
