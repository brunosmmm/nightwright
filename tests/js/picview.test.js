"use strict";
// SPEC-1005: the picture popup (static/picview.js) on the fake DOM. Run by `node --test` from
// tests/test_dashboard_page_logic.py.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { Document, Element } = require("./fakedom.js");

const STATIC = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static");
const FILE = path.join(STATIC, "picview.js");

// an event as a browser sends it: the node's listeners, then its parents', until one stops it
function send(node, type, more) {
  const ev = { type, target: node, button: 0, clientX: 0, clientY: 0, stopped: false, prevented: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...more };
  for (let n = node; n && !ev.stopped; n = n.parentNode) [...(n.listeners[type] || [])].forEach((fn) => fn(ev));
  if (!ev.stopped) [...(node.doc.listeners[type] || [])].forEach((fn) => fn(ev));
  return ev;
}

const PICTURES = [1, 2, 3].map((n) => ({ url: "/p" + n, caption: "caption " + n, role: "evidence" }));

// a fresh popup module on a page with one thumbnail; `history.calls` is what was done to it
function page({ scrollbar = 0 } = {}) {
  delete require.cache[FILE];
  const view = require(FILE);
  const doc = new Document([]);
  const calls = [];
  let mode = "auto";
  const history = {
    calls,
    get scrollRestoration() { return mode; },
    set scrollRestoration(v) { mode = v; calls.push("restoration " + v); },
    pushState(...a) { calls.push(["push", ...a]); },
    back() { calls.push("back"); },
  };
  const listeners = {};
  const win = { history, innerWidth: 1000,
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener(t, fn) { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); } };
  doc.defaultView = win;
  doc.documentElement = new Element(doc, "html");
  doc.documentElement.clientWidth = 1000 - scrollbar;
  const make = doc.createElement.bind(doc);
  doc.createElement = (tag) => {
    const e = make(tag);
    if (tag === "dialog") {
      e.showModal = () => { e.open = true; };
      e.close = () => { e.open = false; };
    }
    return e;
  };
  const host = doc.body.appendChild(make("div"));
  const thumb = (key) => {
    const a = host.appendChild(make("a"));
    a.classList.add("pane-pic");
    a.nwKey = key;
    return a;
  };
  const opener = thumb("pic:k:1");
  const t = {
    view, doc, win, history, host, thumb, opener, listeners,
    pop() { [...(listeners.popstate || [])].forEach((fn) => fn({ type: "popstate" })); },
    open(n = 0, pictures = PICTURES) { view.open(doc, pictures, n, opener); return t.dialog(); },
    dialog() { return doc.body.find((e) => e.tag === "dialog")[0]; },
    one(cls) { return t.dialog().find((e) => e.classList.contains(cls))[0]; },
    stage() { return t.one("picview-stage"); },
    img() { return t.stage().children[0]; },
    backs() { return calls.filter((c) => c === "back").length; },
    // a stage of 400 x 400 at (10, 50) with a picture of `w` x `h` in it
    lay(w = 800, h = 400) {
      doc.layout = (e) => (e.classList.contains("picview-stage") ? { left: 10, top: 50, right: 410, bottom: 450 }
        : e.tag === "dialog" ? { left: 8, top: 8, right: 492, bottom: 492 } : null);
      Object.assign(t.img(), { naturalWidth: w, naturalHeight: h });
    },
  };
  return t;
}

test("the drawn rectangle is the largest of the shape, centered; the full-size scroll centers a point", () => {
  const v = page().view;
  assert.deepEqual(v.drawnRect(400, 400, 800, 400), { left: 0, top: 100, width: 400, height: 200 });
  assert.deepEqual(v.drawnRect(400, 400, 10, 20), { left: 100, top: 0, width: 200, height: 400 });   // scaled up
  for (const bad of [[0, 400, 1, 1], [400, 0, 1, 1], [400, 400, 0, 1], [400, 400, 1, 0], [400, 400, undefined, 1]]) {
    assert.equal(v.drawnRect(...bad), null);
  }
  const r = v.drawnRect(400, 400, 800, 400);
  assert.deepEqual(v.fullScroll(r, 300, 250, 400, 400, 800, 400), { left: 400, top: 100 });
  assert.deepEqual(v.fullScroll(r, 0, 100, 400, 400, 800, 400), { left: 0, top: 0 });               // not below zero
});

test("open shows a modal dialog on body with the picture, its count, caption and role", () => {
  const t = page();
  const d = t.open(1);
  assert.equal(d.parentNode, t.doc.body);
  assert.equal(d.open, true);
  assert.equal(d.getAttribute("tabindex"), "-1");
  assert.equal(t.img().src, "/p2");
  assert.equal(t.img().alt, "caption 2");
  assert.equal(t.one("picview-count").textContent, "Picture 2 of 3");
  assert.equal(t.one("picview-caption").textContent, "caption 2 · evidence");
  assert.equal(t.one("picview-close").textContent, "Close");
  assert.ok(t.doc.documentElement.classList.contains("picview-open"));
  assert.ok(!t.doc.documentElement.classList.contains("picview-gutter"));     // no scrollbar to keep
  assert.deepEqual(t.history.calls, ["restoration manual", ["push", { nwPicView: true }, ""]]);
});

test("a gutter is kept where the page shows a scrollbar, and goes with the popup", () => {
  const t = page({ scrollbar: 15 });
  t.open();
  assert.ok(t.doc.documentElement.classList.contains("picview-gutter"));
  send(t.one("picview-close"), "click");
  assert.equal(t.doc.documentElement.classList.toString(), "");
});

test("no role or caption leaves no separator; markup is text; no pictures open nothing", () => {
  const t = page();
  t.open(0, []);
  assert.equal(t.dialog(), undefined);
  assert.deepEqual(t.history.calls, []);
  t.open(0, [{ url: "/a", caption: "<b>x</b>" }]);
  assert.equal(t.one("picview-caption").textContent, "<b>x</b>");
});

test("Previous, Next and the arrows step and stop at the ends", () => {
  const t = page();
  t.open(0);
  const prev = t.one("picview-prev"), next = t.one("picview-next");
  const state = () => [t.img().src, prev.getAttribute("aria-disabled"), next.getAttribute("aria-disabled")];
  assert.deepEqual(state(), ["/p1", "true", "false"]);
  send(prev, "click");
  send(t.dialog(), "keydown", { key: "ArrowLeft" });
  assert.deepEqual(state(), ["/p1", "true", "false"]);
  send(next, "click");
  assert.deepEqual(state(), ["/p2", "false", "false"]);
  assert.ok(send(t.dialog(), "keydown", { key: "ArrowRight" }).prevented);
  assert.deepEqual(state(), ["/p3", "false", "true"]);
  send(next, "click");
  send(t.dialog(), "keydown", { key: "ArrowRight" });
  assert.deepEqual(state(), ["/p3", "false", "true"]);
  send(t.dialog(), "keydown", { key: "ArrowLeft" });
  assert.deepEqual(state(), ["/p2", "false", "false"]);
  assert.equal(t.one("picview-count").textContent, "Picture 2 of 3");
});

test("an arrow with Alt, Ctrl, Cmd or Shift is the browser's own: no step", () => {
  const t = page();
  t.open(1);
  const img = t.img();
  const got = [];
  t.doc.addEventListener("keydown", (e) => got.push(e.key));
  for (const modifier of ["altKey", "ctrlKey", "metaKey", "shiftKey"]) {
    for (const key of ["ArrowLeft", "ArrowRight"]) {
      const ev = send(t.dialog(), "keydown", { key, [modifier]: true });
      assert.equal(ev.prevented, false, modifier + " " + key);
      assert.equal(t.img(), img, modifier + " " + key);
    }
  }
  assert.deepEqual(got, []);
  t.pop();                                             // where Alt+Left leads
  assert.equal(t.dialog(), undefined);
  assert.equal(t.backs(), 0);
});

test("one picture has no Previous, Next or count, and the arrows change nothing", () => {
  const t = page();
  t.open(0, PICTURES.slice(0, 1));
  const img = t.img();
  assert.equal(t.one("picview-prev"), undefined);
  assert.equal(t.one("picview-next"), undefined);
  assert.equal(t.one("picview-count").textContent, "");
  send(t.dialog(), "keydown", { key: "ArrowRight" });
  send(t.dialog(), "keydown", { key: "ArrowLeft" });
  assert.equal(t.img(), img);
});

test("a click on the picture goes to full size at that point, a second one back to fit", () => {
  const t = page();
  t.open(0);
  t.lay();                                             // drawn at x 10..410, y 150..350
  send(t.img(), "click", { clientX: 310, clientY: 250 });
  assert.ok(t.dialog().classList.contains("is-full"));
  assert.deepEqual([t.stage().scrollLeft, t.stage().scrollTop], [400, 0]);
  assert.equal(t.doc.activeElement, t.stage());
  const img = t.img();
  for (const key of ["ArrowLeft", "ArrowRight"]) {     // the browser scrolls with them
    assert.equal(send(t.stage(), "keydown", { key }).prevented, false);
  }
  assert.equal(t.img(), img);
  send(t.stage(), "click", { clientX: 20, clientY: 60 });          // beside a small picture
  assert.ok(t.dialog().classList.contains("is-full"));
  send(t.img(), "click", { clientX: 20, clientY: 60 });
  assert.ok(!t.dialog().classList.contains("is-full"));
  assert.deepEqual([t.stage().scrollLeft, t.stage().scrollTop], [0, 0]);
  assert.equal(t.backs(), 0);
});

test("a change of picture starts in fit, also from full size by the buttons", () => {
  const t = page();
  t.open(0);
  t.lay();
  send(t.img(), "click", { clientX: 310, clientY: 250 });
  send(t.one("picview-next"), "click");
  assert.equal(t.img().src, "/p2");
  assert.ok(!t.dialog().classList.contains("is-full"));
  assert.equal(t.stage().scrollLeft, 0);
});

for (const [name, act] of [
  ["Close", (t) => send(t.one("picview-close"), "click")],
  ["Escape", (t) => send(t.one("picview-close"), "keydown", { key: "Escape" })],
  ["the dialog's cancel", (t) => send(t.dialog(), "cancel")],
  ["the dialog's close", (t) => send(t.dialog(), "close")],
  ["a click on the backdrop", (t) => { t.lay(); send(t.dialog(), "click", { clientX: 2, clientY: 200 }); }],
  ["a click above the drawn picture", (t) => { t.lay(); send(t.img(), "click", { clientX: 200, clientY: 100 }); }],
  ["a click below the drawn picture", (t) => { t.lay(); send(t.img(), "click", { clientX: 200, clientY: 400 }); }],
  ["a click beside a tall picture", (t) => { t.lay(200, 400); send(t.stage(), "click", { clientX: 20, clientY: 200 }); }],
  ["a click right of a tall picture", (t) => { t.lay(200, 400); send(t.stage(), "click", { clientX: 400, clientY: 200 }); }],
]) {
  test(`${name} closes it and goes back once, and the thumbnail has the focus`, () => {
    const t = page();
    const d = t.open(0);
    act(t);
    assert.equal(t.dialog(), undefined);
    assert.equal(d.open, false);
    assert.equal(t.backs(), 1);
    assert.deepEqual(t.opener.focused, { preventScroll: true });
    assert.equal(t.doc.activeElement, t.opener);
    send(d, "close");                                  // the browser's late event
    assert.equal(t.backs(), 1);
    assert.equal(t.history.scrollRestoration, "manual");     // until the popstate
    t.pop();
    assert.equal(t.history.scrollRestoration, "auto");
    assert.equal(t.listeners.popstate.length, 0);
  });
}

test("going back closes it without another back", () => {
  const t = page();
  t.open(0);
  t.pop();
  assert.equal(t.dialog(), undefined);
  assert.equal(t.backs(), 0);
  assert.equal(t.history.scrollRestoration, "auto");
  assert.equal(t.doc.activeElement, t.opener);
  assert.ok(!t.doc.documentElement.classList.contains("picview-open"));
  assert.equal(t.listeners.popstate.length, 0);
});

test("a click on the bars, the caption or the dialog inside its border does not close", () => {
  const t = page();
  t.open(0);
  t.lay();
  for (const cls of ["picview-top", "picview-foot", "picview-caption", "picview-count"]) send(t.one(cls), "click");
  send(t.dialog(), "click", { clientX: 8, clientY: 100 });
  assert.ok(t.dialog());
  assert.equal(t.backs(), 0);
});

test("a second open while open, or while the back is pending, is ignored", () => {
  const t = page();
  t.open(0);
  t.view.open(t.doc, PICTURES, 2, t.opener);
  assert.equal(t.doc.body.find((e) => e.tag === "dialog").length, 1);
  send(t.one("picview-close"), "click");
  t.view.open(t.doc, PICTURES, 2, t.opener);
  assert.equal(t.dialog(), undefined);
  assert.equal(t.history.calls.filter((c) => c[0] === "push").length, 1);
  t.pop();
  t.open(2);
  assert.equal(t.img().src, "/p3");
});

test("the focus goes to a replacement with the key the opener had at the click", () => {
  const t = page();
  t.open(0);
  t.opener.nwKey = "changed-later";
  t.host.replaceChildren();
  const other = t.thumb("pic:other"), same = t.thumb("pic:k:1");
  send(t.one("picview-close"), "click");
  assert.equal(t.doc.activeElement, same);
  assert.deepEqual(same.focused, { preventScroll: true });
  assert.equal(other.focused, undefined);
});

test("with no such thumbnail left, the focus is left alone", () => {
  const t = page();
  t.open(0);
  t.host.replaceChildren();
  const other = t.thumb("pic:other");
  send(t.one("picview-close"), "click");
  assert.ok(!t.doc.activeElement);
  assert.equal(other.focused, undefined);
  assert.equal(t.opener.focused, undefined);
});

test("a redraw of the opener's part leaves it open on the same picture and size", () => {
  const t = page();
  t.open(0);
  send(t.one("picview-next"), "click");
  t.lay();
  send(t.img(), "click", { clientX: 310, clientY: 250 });
  const before = t.dialog().dump(), img = t.img();
  t.host.replaceChildren(t.doc.createElement("p"));
  assert.equal(t.dialog().dump(), before);
  assert.equal(t.img(), img);
  assert.ok(t.dialog().classList.contains("is-full"));
  assert.equal(t.dialog().open, true);
});

test("keys and clicks in the popup do not reach the document", () => {
  const t = page();
  const got = [];
  t.doc.addEventListener("keydown", (e) => got.push(e.key));
  t.doc.addEventListener("click", () => got.push("click"));
  t.open(0);
  for (const key of ["j", "k", "[", "]", "ArrowLeft"]) send(t.one("picview-close"), "keydown", { key });
  send(t.one("picview-caption"), "click");
  send(t.one("picview-next"), "click");
  send(t.dialog(), "keydown", { key: "Escape" });
  assert.deepEqual(got, []);
});

test("a picture that fails to load says so; the next one is shown; a late error is ignored", () => {
  const t = page();
  t.open(0);
  t.lay();
  send(t.img(), "click", { clientX: 310, clientY: 250 });
  const first = t.img();
  send(first, "error");
  assert.equal(t.stage().textContent, "The picture could not be loaded");
  assert.ok(!t.dialog().classList.contains("is-full"));
  send(t.one("picview-next"), "click");
  assert.equal(t.img().src, "/p2");
  first.listeners.error.forEach((fn) => fn({}));
  assert.equal(t.img().src, "/p2");
  send(t.img(), "error");
  send(t.stage(), "click", { clientX: 200, clientY: 200 });          // nothing is drawn: all is outside
  assert.equal(t.dialog(), undefined);
  assert.equal(t.backs(), 1);
});

test("no touch or pointer listener and no touch-action on anything in the popup", () => {
  const t = page();
  const d = t.open(0);
  send(t.one("picview-next"), "click");
  for (const e of [d, ...d.all()]) {
    assert.deepEqual(Object.keys(e.listeners).filter((k) => /touch|pointer|mouse|gesture/.test(k)), []);
    assert.deepEqual(Object.keys(e.style), []);
  }
  assert.deepEqual(Object.keys(t.listeners), ["popstate"]);
  assert.deepEqual(Object.keys(t.doc.listeners), []);
});
