"use strict";
// SPEC-0646: static/theme.js in a vm context with a fake window, document and localStorage.
// Run by tests/test_dashboard_theme.py, which names the script in NW_THEME_JS.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(process.env.NW_THEME_JS
  || path.join(__dirname, "../../src/nightwright/agentic/dashboard/static/theme.js"), "utf8");
const KEY = "nw-dashboard-theme";

function element(attrs = {}) {
  const listeners = {};
  return {
    attrs, listeners, value: "auto",
    setAttribute(k, v) { attrs[k] = String(v); },
    removeAttribute(k) { delete attrs[k]; },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    emit(type, event) { (listeners[type] || []).forEach((fn) => fn(event)); },
  };
}

// `storage`: "ok", "getter" (reading window.localStorage throws), "methods" (each call throws)
// or "absent". `value`: what is stored before the script runs.
function load({ value, storage = "ok" } = {}) {
  const items = new Map(value === undefined ? [] : [[KEY, value]]);
  const writes = [];
  const fail = () => { throw new Error("SecurityError"); };
  const local = storage === "methods" ? { getItem: fail, setItem: fail, removeItem: fail } : {
    getItem: (k) => (items.has(k) ? items.get(k) : null),
    setItem: (k, v) => { writes.push(["set", k, v]); items.set(k, v); },
    removeItem: (k) => { writes.push(["remove", k]); items.delete(k); },
  };
  const root = element();
  const meta = element({ content: "light dark" });
  const select = element();
  const doc = element();
  Object.assign(doc, {
    documentElement: root,
    querySelector: (s) => (s === 'meta[name="color-scheme"]' ? meta : null),
    getElementById: (id) => (id === "theme" ? select : null),
  });
  const window = element();
  if (storage === "getter") Object.defineProperty(window, "localStorage", { get: fail });
  else if (storage !== "absent") window.localStorage = local;
  vm.runInNewContext(SOURCE, { window, document: doc });
  return {
    items, writes, select,
    theme: () => root.attrs["data-theme"],
    meta: () => meta.attrs.content,
    ready: () => doc.emit("DOMContentLoaded"),
    choose: (v) => { select.value = v; select.emit("change"); },
    stored: (key, newValue) => window.emit("storage", { key, newValue }),
  };
}

function shows(page, choice) {
  assert.strictEqual(page.theme(), choice === "auto" ? undefined : choice);
  assert.strictEqual(page.meta(), choice === "auto" ? "light dark" : choice);
}

test("a stored choice applies as the script runs, before DOMContentLoaded", () => {
  for (const value of ["light", "dark"]) shows(load({ value }), value);
});

test("no key and an unknown value are Auto", () => {
  for (const value of [undefined, "blue", "", "auto", "Dark"]) shows(load({ value }), "auto");
});

test("the select shows the current choice after DOMContentLoaded", () => {
  for (const [value, shown] of [["light", "light"], ["dark", "dark"], [undefined, "auto"], ["blue", "auto"]]) {
    const page = load({ value });
    page.select.value = "stale";
    page.ready();
    assert.strictEqual(page.select.value, shown);
  }
});

test("a change applies at once and is stored; Auto removes the key", () => {
  const page = load();
  page.ready();
  assert.deepStrictEqual(page.writes, []);
  for (const choice of ["dark", "light"]) {
    page.choose(choice);
    shows(page, choice);
    assert.strictEqual(page.items.get(KEY), choice);
  }
  page.choose("auto");
  shows(page, "auto");
  assert.strictEqual(page.items.has(KEY), false);
  assert.deepStrictEqual(page.writes, [["set", KEY, "dark"], ["set", KEY, "light"], ["remove", KEY]]);
});

test("storage that throws or is absent: loads as Auto, a change still applies", () => {
  for (const storage of ["getter", "methods", "absent"]) {
    const page = load({ value: "dark", storage });
    shows(page, "auto");
    page.ready();
    for (const choice of ["dark", "light", "auto"]) {
      page.choose(choice);
      shows(page, choice);
    }
  }
});

test("another tab's change is applied to the page and the select, writing nothing", () => {
  const page = load({ value: "light" });
  page.ready();
  for (const [key, newValue, choice] of [[KEY, "dark", "dark"], [KEY, null, "auto"],
    [KEY, "light", "light"], [KEY, "blue", "auto"], [KEY, "dark", "dark"], [null, null, "auto"]]) {
    page.stored(key, newValue);
    shows(page, choice);
    assert.strictEqual(page.select.value, choice);
  }
  assert.deepStrictEqual(page.writes, []);
});

test("an event for another key does nothing", () => {
  const page = load({ value: "dark" });
  page.ready();
  page.stored("something-else", "light");
  shows(page, "dark");
  assert.strictEqual(page.select.value, "dark");
});
