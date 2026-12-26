"use strict";
// SPEC-0672: screenshot pairs of docs/design/run-page-mockup.html and the live campaign page on
// the same campaign and state, through headless Chromium over the DevTools protocol (no
// dependency). Run by hand against a dashboard serving this worktree's code:
//   node tests/js/parity_shots.js <chromium> <dashboard url> <out dir>
// Writes <campaign>-<state>-<size>-<theme>-{mock,live,pair}.png and index.html. It only reads:
// no form is submitted and no action button pressed. Exits 1 on a console error, an uncaught
// exception or a CSP violation of the live page. NW_SHOTS_ONLY=<regexp> limits the names taken.
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const [, , CHROME, URL0, OUT] = process.argv;
if (!CHROME || !URL0 || !OUT) { console.error("usage: parity_shots.js <chromium> <url> <out dir>"); process.exit(2); }
const ROOT = path.resolve(__dirname, "..", "..");
const MOCK = "file://" + path.join(ROOT, "docs", "design", "run-page-mockup.html");
if (!path.relative(ROOT, path.resolve(OUT)).startsWith("..")) {
  console.error("the output directory must be outside the repository"); process.exit(2);
}
const ONLY = process.env.NW_SHOTS_ONLY ? new RegExp(process.env.NW_SHOTS_ONLY) : null;
const CAMPAIGNS = [["SPEC-0643", "IDEA-1596-20261223-1caa"], ["SPEC-0520", "SPEC-0520-20261223-299f"],
                   ["SPEC-0646", "IDEA-1602-20261225-75f9"]];
const SIZES = [[1440, 900], [1280, 680], [390, 844]];
const THEMES = ["light", "dark"];
/* item kind -> [the mockup's control, the live page's] as CSS selectors */
const BOXES = [["spec", "s:Spec", "spec"], ["implement", "s:Implement", "implement"], ["gates", "s:Gates", "gates"],
  ["closing", "s:Closing", "close"], ["packet", "p:packet", "packet"], ["collator", "p:col", "collator"],
  ["spec-review", "t:spec", "spec_review"], ["gate-triage", "t:gate", "gate_triage"],
  ["triage", "t:review", "review_triage"], ["divergence", "t:div", "divergence"]];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const problems = [], missing = [], taken = [];

async function launch() {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), "nw-parity-"));
  const p = spawn(CHROME, ["--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
    "--remote-debugging-port=0", `--user-data-dir=${dir}`, "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  const ws = await new Promise((resolve, reject) => {
    let buf = "";
    p.stderr.on("data", (d) => {
      buf += d;
      const m = /DevTools listening on (ws:\/\/\S+)/.exec(buf);
      if (m) resolve(m[1]);
    });
    p.on("exit", (c) => reject(new Error("chrome exited " + c + ": " + buf)));
  });
  return { p, dir, port: new URL(ws).port };
}

/* a tab of its own; `watched` records its errors against the current state */
async function tab(port, url, watched) {
  const page = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" })).json();
  const sock = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r) => sock.addEventListener("open", r));
  let id = 0;
  const waiting = new Map(), t = { state: "load" };
  const bad = (what) => problems.push(`${t.state}: ${what}`);
  sock.addEventListener("message", (m) => {
    const msg = JSON.parse(m.data);
    if (msg.id && waiting.has(msg.id)) { waiting.get(msg.id)(msg); waiting.delete(msg.id); }
    if (!watched || !msg.method) return;
    const a = msg.params;
    if (msg.method === "Runtime.exceptionThrown") bad("exception " + (a.exceptionDetails.exception || {}).description);
    if (msg.method === "Runtime.consoleAPICalled" && a.type === "error") bad("console " + a.args.map((x) => x.value || x.description).join(" "));
    if (msg.method === "Log.entryAdded" && a.entry.level === "error" && !/favicon\.ico$/.test(a.entry.url || "")) bad("log " + a.entry.text + " " + (a.entry.url || ""));
    if (msg.method === "Runtime.bindingCalled" && a.name === "nwCsp") bad("CSP " + a.payload);
  });
  t.send = (method, params = {}) => new Promise((resolve) => {
    id += 1;
    waiting.set(id, resolve);
    sock.send(JSON.stringify({ id, method, params }));
  });
  t.eval = async (expr) => {
    const r = await t.send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
    if (r.result.exceptionDetails) throw new Error(expr + " " + JSON.stringify(r.result.exceptionDetails.exception));
    return r.result.result.value;
  };
  t.until = async (expr, ms = 120000) => {
    const end = Date.now() + ms;
    for (;;) {
      if (await t.eval(expr)) return;
      if (Date.now() > end) throw new Error("timed out waiting for: " + expr);
      await sleep(200);
    }
  };
  await t.send("Runtime.enable");
  await t.send("Log.enable");
  await t.send("Page.enable");
  await t.send("Runtime.addBinding", { name: "nwCsp" });
  await t.send("Page.addScriptToEvaluateOnNewDocument", { source:
    "addEventListener('securitypolicyviolation', e => window.nwCsp(e.violatedDirective + ' ' + e.blockedURI))" });
  t.size = (w, h) => t.send("Emulation.setDeviceMetricsOverride",
    { width: w, height: h, deviceScaleFactor: 1, mobile: w < 800 });
  t.go = async (u, ready) => {
    await t.send("Page.bringToFront");          /* the page does not poll in a hidden tab */
    await t.send("Page.navigate", { url: "about:blank" });
    await t.send("Page.navigate", { url: u });
    await t.until(ready);
    await sleep(300);
  };
  t.shot = async () => {
    await t.send("Page.bringToFront");
    return (await t.send("Page.captureScreenshot", { format: "png" })).result.data;
  };
  /* the centre of the first match, scrolled into view; null when there is none */
  t.at = (sel) => t.eval(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return null;
    e.scrollIntoView({block: "nearest", inline: "nearest"}); const r = e.getBoundingClientRect();
    return r.width ? [r.x + r.width / 2, r.y + Math.min(r.height / 2, 14)] : null; })()`);
  t.click = (sel) => t.eval(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return false;
    e.dispatchEvent(new MouseEvent("click", {bubbles: true})); return true; })()`);
  t.hover = async (sel) => {
    await t.send("Page.bringToFront");
    const at = await t.at(sel);
    if (!at) return false;
    await t.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: at[0], y: at[1] });
    return true;
  };
  if (url) await t.send("Page.navigate", { url });
  return t;
}

const q = (key) => `[data-k="${key}"]`;

/* the states of one campaign; `act(mock, live)` returns [mock found, live found] */
function states(rounds, todo) {
  const out = [];
  for (let n = 1; n <= rounds; n += 1) {
    out.push({ name: "round" + n, act: async (m, l) => [await m.click(`.rb[data-r="${n}"]`), await l.click(q("round:" + n))] });
  }
  for (const item of todo) out.push(item);
  return out;
}

/* what this campaign's mockup can open and no earlier campaign could */
async function items(mock, seen) {
  const found = await mock.eval(`(() => {
    const keys = [...new Set([...document.querySelectorAll("[data-k]")].map(e => e.dataset.k))];
    const segs = D.segs.map((s, i) => ({i, lane: s.p === "parked" ? "Parked" : s.lane, n: s.n}));
    return {keys, segs, titles: D.findings.map(f => f.title), marks: D.marks.length};
  })()`);
  const out = [];
  const once = (kind, open, hover) => {
    if (open && !seen.has("open-" + kind)) {
      seen.add("open-" + kind);
      out.push({ name: "open-" + kind, act: open });
    }
    if (hover && !seen.has("hover-" + kind)) {
      seen.add("hover-" + kind);
      out.push({ name: "hover-" + kind, hover: true, act: hover });
    }
  };
  const pair = (kind, ms, ls, click = true) => once(kind,
    click ? async (m, l) => [await m.click(ms), await l.click(ls)] : null,
    async (m, l) => [await m.hover(ms), await l.hover(ls)]);
  for (const [kind, mk, lk] of BOXES) if (found.keys.includes(mk)) pair(kind, q(mk), `#drill-draw ${q("box:" + lk)}`);
  const reviewer = found.keys.find((k) => k.startsWith("r:"));
  if (reviewer) pair("reviewer", q(reviewer), `#drill-draw ${q("box:rev:" + reviewer.slice(2))}`);
  const finding = found.keys.find((k) => k.startsWith("f:"));
  if (finding) {
    const title = found.titles[+finding.slice(2)];
    const live = (l) => l.eval(`(() => { const e = [...document.querySelectorAll("#drill-pane .pane-row")]
      .find(x => x.textContent.includes(${JSON.stringify(title)})); if (!e) return null; e.id = "nw-shot"; return true; })()`);
    once("finding", async (m, l) => [await m.click(`#find ${q(finding)}`), !!(await live(l)) && await l.click("#nw-shot")],
         async (m, l) => [await m.hover(`#find ${q(finding)}`), !!(await live(l)) && await l.hover("#nw-shot")]);
  }
  for (const s of found.segs) {
    const kind = "bar-" + s.lane.toLowerCase();
    const open = async (m, l, how) => {
      const ok = await l.eval(`(() => { const e = [...document.querySelectorAll("#drill-chart .tc-bar")].find(x =>
        ${s.lane === "Parked" ? `x.classList.contains("is-parked")` :
          `(x.getAttribute("aria-label") || "").startsWith(${JSON.stringify(s.lane + ", round " + s.n + ",")})`});
        if (!e) return false; e.id = "nw-shot"; return true; })()`);
      return [await m[how](q("g:" + s.i)), ok && await l[how]("#nw-shot")];
    };
    once(kind, (m, l) => open(m, l, "click"), (m, l) => open(m, l, "hover"));
  }
  if (found.marks) {
    once("decision", async (m, l) => [await m.click("#time .dm"), await l.click("#drill-chart .tc-mark")],
         async (m, l) => [await m.hover("#time .dm"), await l.hover("#drill-chart .tc-mark")]);
  }
  pair("ident-time", "#id .fact[data-tip^='Where']", "#drill-ident .ident-time", false);
  pair("ident-cost", "#id .fact[data-tip*='cap']", "#drill-ident .ident-cost", false);
  if (finding) {
    out.push({ name: "highlight", hover: true, act: async (m, l) => {      /* phone marks are no targets */
      /* one finding on both pages: the first marked in the mockup's drawing, its title on the live one */
      const key = await m.eval(`((document.querySelector('#flow [data-k^="f:"]') || {}).dataset || {}).k || null`);
      if (!key) return [false, false];
      const title = found.titles[+key.slice(2)];
      const there = await l.eval(`(() => { const e = [...document.querySelectorAll("#drill-draw .run-mark")]
        .find(x => (x.getAttribute("aria-label") || "").includes(${JSON.stringify(title)})); if (!e) return false;
        e.id = "nw-shot"; return true; })()`);
      return [await m.hover(`#flow ${q(key)}`), there && await l.hover("#nw-shot")];
    } });
  }
  return out;
}

async function compose(canvas, name, w, h, a, b) {
  await canvas.size(w * 2 + 12, h);
  await canvas.eval(`(async () => { document.body.style.cssText = "margin:0;display:flex;gap:12px;background:#f0f";
    document.body.replaceChildren(...[${JSON.stringify(a)}, ${JSON.stringify(b)}].map(d => {
      const i = new Image(); i.src = "data:image/png;base64," + d; return i; }));
    await Promise.all([...document.images].map(i => i.decode())); })()`);
  fs.writeFileSync(path.join(OUT, name + "-pair.png"), Buffer.from(await canvas.shot(), "base64"));
}

async function keep(canvas, name, w, h, m, l) {
  const a = await m.shot(), b = await l.shot();
  fs.writeFileSync(path.join(OUT, name + "-mock.png"), Buffer.from(a, "base64"));
  fs.writeFileSync(path.join(OUT, name + "-live.png"), Buffer.from(b, "base64"));
  await compose(canvas, name, w, h, a, b);
  taken.push(name);
}

const setTheme = (l, theme) => l.eval(`(() => { const s = document.getElementById("theme"); s.value = "${theme}";
  s.dispatchEvent(new Event("change", {bubbles: true})); })()`);

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const b = await launch();
  const base = URL0.replace(/\/?$/, "/");
  try {
    const mock = await tab(b.port, MOCK, false), live = await tab(b.port, null, true), canvas = await tab(b.port, null, false);
    const seen = new Set();
    for (let c = 0; c < CAMPAIGNS.length; c += 1) {
      const [spec, cid] = CAMPAIGNS[c];
      await mock.size(1440, 900);
      await mock.go(MOCK, "!!document.querySelector('#flow svg')");
      await mock.eval(`draw(${c})`);
      const rounds = await mock.eval("D.rounds.length");
      const todo = await items(mock, seen);
      for (const [w, h] of SIZES) {
        for (const theme of THEMES) {
          const todoHere = states(rounds, todo).filter((s) => !(s.hover && w < 821) &&
            (!ONLY || ONLY.test(`${spec}-${s.name}-${w}x${h}-${theme}`)));
          for (const s of todoHere) {
            const name = `${spec}-${s.name}-${w}x${h}-${theme}`;
            live.state = name;
            await mock.size(w, h);
            await live.size(w, h);
            await mock.go(MOCK, "!!document.querySelector('#flow svg')");
            await mock.eval(`draw(${c}); document.documentElement.dataset.theme = "${theme}"; scrollTo(0, 0)`);
            await live.go(base + "#/c/" + cid, "!!document.querySelector('#drill svg text')");
            await setTheme(live, theme);
            await live.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
            await mock.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
            const got = await s.act(mock, live).catch((e) => { console.log(name, e.message); return [false, false]; });
            if (!got[0]) missing.push(name + " (mockup)");
            if (!got[1]) missing.push(name + " (live)");
            await sleep(250);
            await keep(canvas, name, w, h, mock, live);
          }
        }
      }
    }
    /* the other views, live only: compared between a run before the changes and one after */
    for (const [view, hash] of [["home", ""], ["roadmap", "#/roadmap"], ["across", "#/flow"]]) {
      for (const [w, h] of [SIZES[0], SIZES[2]]) {
        for (const theme of THEMES) {
          const name = `view-${view}-${w}x${h}-${theme}`;
          if (ONLY && !ONLY.test(name)) continue;
          live.state = name;
          await live.size(w, h);
          await live.go(base + hash, "document.readyState === 'complete'");
          await setTheme(live, theme);
          await sleep(4000);
          fs.writeFileSync(path.join(OUT, name + "-live.png"), Buffer.from(await live.shot(), "base64"));
        }
      }
    }
    fs.writeFileSync(path.join(OUT, "index.html"), "<!doctype html><meta charset=utf-8><title>Parity</title>" +
      taken.map((n) => `<h2>${n}</h2><img style="max-width:100%" src="${n}-pair.png">`).join("\n"));
  } finally {
    b.p.kill();
    await sleep(500);
    fs.rmSync(b.dir, { recursive: true, force: true, maxRetries: 3 });
  }
  console.log(`${taken.length} pairs`);
  for (const x of missing) console.log("missing " + x);
  for (const x of problems) console.log("problem " + x);
  process.exit(problems.length ? 1 : 0);
})().catch((e) => { console.error(e); for (const x of problems) console.log("problem " + x); process.exit(1); });
