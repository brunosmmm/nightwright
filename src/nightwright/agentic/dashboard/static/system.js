"use strict";
/* SPEC-0903: the System page (#/system), to the mockup of docs/design/system-page: how many items
   were held up and why, over the system's own states on one time axis. It draws the document of
   GET /api/system and only reads. The document's text is only ever written as text, and nothing
   sets a style attribute: colors are classes, positions are SVG attributes. */

(function () {
  var N = typeof module !== "undefined" && module.exports ? require("./worknames.js") : window.nwNames;
  var REASONS = [["limit", "Claude usage limit", ["usage_limit"]],
                 ["slot", "No free slot", ["campaign_slot", "gate_slot"]],
                 ["merge", "Another merge was going first", ["merge_held"]],
                 ["restart", "nw was restarting", ["runner_restart"]],
                 ["temp", "Low temporary space", ["temp_space"]],
                 ["parked", "Stopped, needed a decision", ["parked"]],
                 ["after", "Waiting for another item", ["dependency"]],
                 ["other", "Between steps, or not recorded", ["between_steps", "not_recorded", "other"]]];
  var LANES = [["limit", "Claude usage limit"], ["restart", "nw restarts"], ["main", "Main failing"],
               ["mach", "Test machines and disk"], ["set", "Settings changed"]];
  var PERIODS = [[6, "6 hours"], [24, "24 hours"], [48, "2 days"]];
  var REFRESH_MS = 60000, HELD_MS = 5000, SHOWN = 12, BUCKET_S = 600, AXIS = 26, WIDE_PX = 960;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var GROUP = {};
  REASONS.forEach(function (r) { r[2].forEach(function (c) { GROUP[c] = r[0]; }); });

  /* a cause the page does not know counts with "not recorded" */
  function group(cause) { return Object.prototype.hasOwnProperty.call(GROUP, cause) ? GROUP[cause] : "other"; }
  function overlap(w, a, b) { return Math.max(0, Math.min(w[2], b) - Math.max(w[1], a)); }
  function dur(seconds) {
    var s = Math.round(seconds / 60);
    if (s < 1) return "under 1 min";
    var h = Math.floor(s / 60), m = s % 60;
    return h ? (h > 9 || !m ? h + " h" : h + " h " + m + " min") : m + " min";
  }
  function count(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function clock(t) { return new Date(t * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }).toLowerCase(); }
  function weekday(t) { return new Date(t * 1000).toLocaleDateString("en-US", { weekday: "short" }); }

  function createSystem(opts) {
    var doc = opts.doc, env = opts.env;
    var data = null, etag = null, hours = 24, dependencies = false, sel = null, problem = "";
    var open = false, busy = false, gen = 0, timer = null, ui = null;

    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function svg(tag, attrs, cls, text) {
      var e = doc.createElementNS(SVG_NS, tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    function put(host, nodes) { host.replaceChildren.apply(host, nodes); }
    function add(host, nodes) { nodes.forEach(function (n) { host.appendChild(n); }); return host; }
    function button(cls, fn) {
      var b = el("button", cls);
      b.setAttribute("type", "button");
      b.addEventListener("click", fn);
      return b;
    }

    function build() {
      var host = doc.getElementById("system");
      var head = el("div", "sys-head"), seg = el("div", "sys-seg");
      seg.setAttribute("role", "group");
      seg.setAttribute("aria-label", "Period");
      ui = { say: el("h1", "sys-say"), periods: [], status: el("p", "sys-status muted"),
             chart: el("section", "sys-box sys-chart"), plot: el("div", "sys-plot"), lanes: el("div"),
             panel: el("section", "sys-box sys-panel"), tip: el("div", "sys-tip") };
      PERIODS.forEach(function (p) {
        var b = button("", function () { hours = p[0]; sel = null; draw(); });
        b.textContent = p[1];
        ui.periods.push([p[0], b]);
        seg.appendChild(b);
      });
      ui.status.setAttribute("role", "status");
      ui.panel.setAttribute("aria-live", "polite");
      add(head, [ui.say, seg]);
      add(ui.chart, [el("h2", "", "Work items held up"), ui.plot, ui.lanes]);
      put(host, [head, ui.status, ui.chart, ui.panel, ui.tip]);
    }

    /* ---- the window's facts ---- */

    function start() { return data.until - hours * 3600; }
    function endOf(p) { return p.end === null || p.end === undefined ? data.until : p.end; }
    function inWindow(p) { return p.start >= start() || endOf(p) > start(); }
    function otherBackend() {
      return data.periods.some(function (p) {
        return p.lane === "limit" && inWindow(p) && p.backend && p.backend !== "claude";
      });
    }
    function reasonName(key) {
      if (key === "limit" && otherBackend()) return "Usage limit";
      return REASONS.filter(function (r) { return r[0] === key; })[0][1];
    }
    function totals() {
      var out = {};
      data.waits.forEach(function (w) {
        var k = group(w[3]), s = overlap(w, start(), data.until);
        if (s > 0) out[k] = (out[k] || 0) + s;
      });
      return out;
    }
    function charted() {
      return REASONS.map(function (r) { return r[0]; })
        .filter(function (k) { return k !== "after" || dependencies; });
    }
    /* `{item, s, key}` of the waits of `keys` between `a` and `b`, most first */
    function held(a, b, keys) {
      var found = new Map();
      data.waits.forEach(function (w) {
        var k = group(w[3]), s = overlap(w, a, b);
        if (keys.indexOf(k) < 0 || !(s > 0)) return;
        var row = found.get(w[0]) || { item: w[0], s: 0, by: {} };
        row.s += s;
        row.by[k] = (row.by[k] || 0) + s;
        found.set(w[0], row);
      });
      return Array.from(found.values()).map(function (r) {
        r.key = Object.keys(r.by).sort(function (x, y) { return r.by[y] - r.by[x]; })[0];
        return r;
      }).sort(function (x, y) { return y.s - x.s; });
    }
    function mark(id) { return data.periods.filter(function (p) { return p.id === id; })[0] || null; }
    function when(t) {
      var same = new Date(t * 1000).toDateString() === new Date(data.until * 1000).toDateString();
      return (same ? "" : weekday(t) + " ") + clock(t);
    }

    /* SPEC-0910: the window's time by reason, the held-up sum and each reason's written share of
       it; waiting for another item is planned order, so it is in neither */
    function heldUp() {
      var t = totals(), keys = REASONS.map(function (r) { return r[0]; })
        .filter(function (k) { return k !== "after"; });
      var values = keys.map(function (k) { return t[k] || 0; }), pct = N.shares(values), share = {};
      keys.forEach(function (k, i) { share[k] = N.shareText(values[i], pct[i]); });
      return { t: t, keys: keys, share: share, total: values.reduce(function (s, v) { return s + v; }, 0) };
    }

    /* ---- the head ---- */

    function headline() {
      var all = heldUp(), t = all.t, best = null;
      var span = hours === 48 ? "2 days" : hours + " hours";
      all.keys.forEach(function (k) {       /* a tie goes to the list's first */
        if (k !== "other" && t[k] > 0 && (best === null || t[k] > t[best])) best = k;
      });
      if (!(all.total > 0)) return "Nothing was held up in the last " + span;
      var items = N.itemsWords(all.total, hours * 3600);
      var out = items.charAt(0).toUpperCase() + items.slice(1) + (/items$/.test(items) ? " were" : " was") +
        " held up at any time in the last " + span;
      if (best === null) return out;
      var name = reasonName(best);
      if (name.indexOf("Claude") !== 0) name = name.charAt(0).toLowerCase() + name.slice(1);
      return out + ". Main reason: " + name + " (" + all.share[best] + ")";
    }

    /* ---- tooltips ---- */

    function hideTip() { if (ui) ui.tip.classList.remove("on"); }
    function showTip(ev, lines) {
      put(ui.tip, lines);
      ui.tip.classList.add("on");
      var width = ui.tip.offsetWidth || 0, height = ui.tip.offsetHeight || 0;
      var room = env.innerWidth ? env.innerWidth() : 0;
      ui.tip.style.left = Math.max(6, Math.min(room - width - 6, (ev.clientX || 0) + 12)) + "px";
      ui.tip.style.top = Math.max(6, (ev.clientY || 0) - height - 12) + "px";
    }
    function hover(e, lines) {
      e.addEventListener("mousemove", function (ev) { showTip(ev, lines()); });
      e.addEventListener("mouseleave", hideTip);
    }

    /* ---- the chart and the lanes ---- */

    function choose(next) { hideTip(); sel = next; draw(); }

    function chart() {
      var a = start(), width = ui.plot.clientWidth || 360, inner = width - AXIS;
      var wide = (env.innerWidth ? env.innerWidth() : 0) >= WIDE_PX;
      var n = Math.max(1, Math.floor(inner / (wide ? 11 : 9))), step = (data.until - a) / n;
      var H = wide ? Math.max(150, (env.innerHeight ? env.innerHeight() : 0) - 475) : 170;
      var keys = charted();
      var x = function (t) { return AXIS + (t - a) / (data.until - a) * inner; };
      var buckets = [];
      for (var i = 0; i < n; i++) buckets.push({});
      data.waits.forEach(function (w) {
        var k = group(w[3]);
        if (keys.indexOf(k) < 0 || w[2] <= a) return;
        for (var j = Math.max(0, Math.floor((w[1] - a) / step)); j < n && a + j * step < w[2]; j++) {
          buckets[j][k] = (buckets[j][k] || 0) + overlap(w, a + j * step, a + (j + 1) * step) / step;
        }
      });
      var top = Math.max.apply(null, [4].concat(buckets.map(function (b) {
        return Object.keys(b).reduce(function (s, k) { return s + b[k]; }, 0);
      })));
      var tick = top > 30 ? 10 : top > 12 ? 5 : top > 6 ? 3 : 2, max = Math.ceil(top / tick) * tick;
      var y = function (v) { return H - v / max * H; };
      var root = svg("svg", { height: H + 22, role: "img",
        "aria-label": "Items held up over time by reason; the list beside it has each reason's share" });
      for (var v = 0; v <= max; v += tick) {
        add(root, [svg("line", { x1: AXIS, x2: width, y1: y(v), y2: y(v) }, "grid"),
                   svg("text", { x: AXIS - 6, y: y(v) + 4, "text-anchor": "end" }, "", v)]);
      }
      var span = selectedSpan();
      if (span && span[1] - span[0] < (data.until - a) * 0.98 && span[1] >= a) {
        var from = x(Math.max(a, span[0]));
        root.appendChild(svg("rect", { x: from, y: 0, width: Math.max(3, x(span[1]) - from), height: H }, "chosen"));
      }
      buckets.forEach(function (b, j) {
        var s = a + j * step, f = s + step, sum = 0;
        var g = svg("g", {}, "bar");
        g.appendChild(svg("rect", { x: AXIS + j * inner / n, y: 0, width: inner / n, height: H }, "bg"));
        keys.forEach(function (k) {
          if (!b[k]) return;
          var y1 = y(sum + b[k]), h = y(sum) - y1;
          sum += b[k];
          if (h <= 0.6) return;
          var dim = sel && sel.kind === "reason" && sel.key !== k;
          g.appendChild(svg("rect", { x: AXIS + j * inner / n + 1, y: y1, width: Math.max(1, inner / n - 2),
            height: Math.max(0.6, h - (h > 4 ? 1.5 : 0)) }, "part s-" + k + (dim ? " dim" : "")));
        });
        hover(g, function () {
          var lines = [el("b", "", when(s) + " to " + clock(f))];
          keys.forEach(function (k) {
            if (!(b[k] >= 0.05)) return;
            var line = el("div", "sys-k");
            add(line, [el("i", "sys-sw s-" + k), el("span", "",
              reasonName(k) + ": " + (b[k] < 1 ? "under 1" : b[k].toFixed(b[k] < 10 ? 1 : 0)))]);
            lines.push(line);
          });
          return lines;
        });
        g.addEventListener("click", function () { choose({ kind: "bar", a: s, b: f }); });
        root.appendChild(g);
      });
      var every = hours <= 6 ? 1 : hours <= 24 ? (width < 500 ? 6 : 3) : (width < 500 ? 12 : 6);
      var d = new Date(a * 1000);
      d.setMinutes(0, 0, 0);
      for (var t = d / 1000 + 3600; t < data.until; t += 3600) {
        var hour = new Date(t * 1000).getHours(), X = x(t);
        if (hour % every || X > width - 24 || X < AXIS + 8) continue;
        add(root, [svg("text", { x: X, y: H + 16, "text-anchor": "middle" }, "",
                       hour === 0 ? weekday(t) : (hour % 12 || 12) + (hour < 12 ? " am" : " pm")),
                   svg("line", { x1: X, x2: X, y1: H, y2: H + 4 }, "tick")]);
      }
      put(ui.plot, [root]);
      return { x: x, width: width, inner: inner };
    }

    /* the time at least one of the marks was in force, within the window */
    function inForce(marks) {
      var total = 0, reached = start();
      marks.slice().sort(function (p, q) { return p.start - q.start; }).forEach(function (p) {
        var from = Math.max(reached, p.start), to = endOf(p);
        if (to > from) { total += to - from; reached = to; }
      });
      return total;
    }

    function lanes(scale) {
      var a = start(), focus = null;
      var focused = doc.activeElement && doc.activeElement.nwMark;
      put(ui.lanes, LANES.map(function (lane) {
        var key = lane[0];
        var marks = data.periods.filter(function (p) { return p.lane === key && inWindow(p); });
        var name = key === "limit" && otherBackend() ? "Usage limits" : lane[1];
        var total = !marks.length ? "none"
          : key === "restart" ? count(marks.length, "time", "times")
          : key === "set" ? count(marks.length, "change", "changes") : dur(inForce(marks));
        var box = el("div", "sys-lane lane-" + key), head = el("div", "sys-nm");
        add(head, [el("span", "", name), el("span", "sys-total", total)]);
        var root = svg("svg", { height: 20 });
        root.appendChild(svg("rect", { x: AXIS, y: 2, width: scale.inner, height: 16, rx: 3 }, "track"));
        marks.forEach(function (p) {
          var X = Math.min(scale.width - 4, scale.x(Math.max(a, p.start)));
          var least = key === "set" || endOf(p) - p.start < 60 ? 2 : 4;
          var w = Math.max(least, scale.x(endOf(p)) - X);
          var on = sel && sel.kind === "mark" && sel.id === p.id;
          var g = svg("g", { tabindex: "0", role: "button", "aria-label": p.title + ", " + when(p.start) },
                      "per" + (on ? " on" : ""));
          add(g, [svg("rect", { x: X - 5, y: -3, width: w + 10, height: 26 }, "hit"),
                  svg("rect", { x: X, y: 2, width: w, height: 16 }, "v")]);
          g.nwMark = p.id;
          if (focused === p.id) focus = g;
          var go = function () { choose({ kind: "mark", id: p.id }); };
          g.addEventListener("click", go);
          g.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter" || ev.key === " ") { if (ev.preventDefault) ev.preventDefault(); go(); }
          });
          hover(g, function () {
            return [el("b", "", p.title),
                    el("div", "", when(p.start) + (endOf(p) > p.start ? ", " + dur(endOf(p) - p.start) : ""))];
          });
          root.appendChild(g);
        });
        add(box, [head, root]);
        return box;
      }));
      if (focus && focus.focus) focus.focus({ preventScroll: true });
    }

    /* ---- the panel ---- */

    function selectedSpan() {
      if (!sel) return null;
      if (sel.kind === "bar") return [sel.a, sel.b];
      if (sel.kind === "mark") { var p = mark(sel.id); return p && [p.start, endOf(p)]; }
      return null;
    }

    function row(cls, sw, name, small, time) {
      var e = typeof cls === "string" ? el("div", cls) : cls;
      var mid = el("span", "sys-mid");
      mid.appendChild(el("b", "sys-id", name));
      if (small) mid.appendChild(small);
      add(e, [el("i", "sys-sw " + sw), mid, el("b", "sys-time", time)]);
      return e;
    }

    function itemRows(rows) {
      var long = rows.filter(function (r) { return r.s >= 60; }), few = rows.length - long.length;
      var out = long.slice(0, SHOWN).map(function (r) {
        var info = data.items[r.item] || { name: r.item, title: "", project: "", color: 0 };
        var small = el("small");
        add(small, [el("span", "pj pj-s" + (info.color + 1), info.project), el("span", "", " " + info.title)]);
        return row("sys-row", "s-" + r.key, info.name, small, dur(r.s));
      });
      if (long.length > SHOWN) out.push(el("p", "sys-facts", "and " + (long.length - SHOWN) + " more"));
      if (few) out.push(el("p", "sys-facts", few + " more for under a minute each"));
      return out;
    }

    function summed(rows) {
      var total = rows.reduce(function (s, r) { return s + r.s; }, 0);
      if (!(total >= 60)) return [el("h2", "", "Held nothing up")];
      return [el("h2", "", "Held up " + count(rows.length, "item", "items"))]
        .concat(itemRows(rows));
    }

    function machineLine(a, b) {
      var rows = data.machine.filter(function (m) { return m[0] + BUCKET_S > a && (m[0] < b || m[0] <= a); });
      var pick = function (i, fn) {
        var values = rows.map(function (m) { return m[i]; }).filter(function (v) { return v !== null && v !== undefined; });
        return values.length ? fn.apply(null, values) : null;
      };
      var memory = pick(1, Math.min), cpu = pick(2, Math.max), agents = pick(3, Math.max), tests = pick(4, Math.max);
      var parts = [], most = [];
      if (memory !== null) parts.push("at least " + (memory / 1024).toFixed(1) + " GB of memory free");
      if (cpu !== null) parts.push("processor up to " + Math.round(cpu * 100) + "% busy");
      if (agents !== null) most.push(count(agents, "agent", "agents"));
      if (tests !== null) most.push(count(tests, "test run", "test runs"));
      if (most.length) parts.push("at most " + most.join(" and "));
      return parts.length ? [el("p", "sys-facts sys-machine", "This machine then: " + parts.join(", "))] : [];
    }

    function times(a, b, total) {
      return el("p", "sys-facts", b > a ? when(a) + " to " + when(b) + (total ? ", " + dur(b - a) : "") : when(a));
    }

    function chosen() {
      var back = button("sys-back", function () { choose(null); });
      back.textContent = "Back to all reasons";
      var out = [back];
      if (sel.kind === "reason") {
        out.push(el("p", "sys-big", reasonName(sel.key)),
                 el("p", "sys-facts", "last " + (hours === 48 ? "2 days" : hours + " hours")));
        return out.concat(summed(held(start(), data.until, [sel.key])));
      }
      if (sel.kind === "bar") {
        out.push(el("p", "sys-big", "Held up at this time"), times(sel.a, sel.b, true));
        out = out.concat(machineLine(sel.a, sel.b));
        return out.concat(summed(held(sel.a, sel.b, charted())));
      }
      var p = mark(sel.id);
      out.push(el("p", "sys-big", p.title), times(p.start, endOf(p), true));
      if (p.note) out.push(el("p", "sys-facts", p.note));
      if (p.machine === null || p.machine === undefined || p.machine === "local") {
        out = out.concat(machineLine(p.start, endOf(p)));
      }
      if (p.list === "none") return out;
      var rows = p.held.map(function (h) { return { item: h[0], s: h[1], key: group(h[2]) }; });
      if (p.list !== "during") return out.concat(summed(rows));
      out.push(el("h2", "", "Waiting for a slot or a merge in this time"));
      return out.concat(rows.length ? itemRows(rows) : [el("p", "sys-facts", "none")]);
    }

    function reasons() {
      var all = heldUp(), t = all.t;
      var out = [el("h2", "", "Why work was held up")];
      REASONS.filter(function (r) { return r[0] !== "after" && (r[0] !== "temp" || t.temp > 0); })
        .sort(function (x, y) {
          return (x[0] === "other") - (y[0] === "other") || (t[y[0]] || 0) - (t[x[0]] || 0);
        })
        .forEach(function (r) {
          var b = button("sys-row", function () { choose({ kind: "reason", key: r[0] }); });
          b.setAttribute("data-reason", r[0]);
          out.push(row(b, "s-" + r[0], reasonName(r[0]), null, t[r[0]] ? all.share[r[0]] : "none"));
        });
      var after = button("sys-row sys-after", function () { dependencies = !dependencies; draw(); });
      after.setAttribute("aria-pressed", String(dependencies));
      var planned = (t.after ? N.itemsWords(t.after, hours * 3600) + ", " : "") + "planned order, " +
        (dependencies ? "in the chart" : "not in the chart");
      out.push(row(after, "s-after" + (dependencies ? "" : " off"), reasonName("after"),
                   el("small", "", planned), t.after ? "" : "none"));
      return out;
    }

    /* ---- drawing ---- */

    function draw() {
      if (!ui || !open) return;
      ui.status.textContent = problem;
      ui.status.classList.toggle("hidden", !problem);
      ui.periods.forEach(function (p) { p[1].setAttribute("aria-pressed", String(p[0] === hours)); });
      if (!data) return;
      if (sel && sel.kind === "mark" && !mark(sel.id)) sel = null;
      hideTip();
      ui.say.textContent = headline();
      var nodes = sel ? chosen() : reasons();
      if (data.gaps && data.gaps.length) {
        nodes.push(el("p", "sys-facts sys-gaps", "Not all could be read: " + data.gaps.join("; ")));
      }
      ui.panel.classList.toggle("sel", !!sel);
      put(ui.panel, nodes);
      lanes(chart());       /* last: the panel may bring a scrollbar, which narrows the chart */
    }

    /* ---- the document ---- */

    function clear() { if (timer !== null) { env.clearTimeout(timer); timer = null; } }

    /* the line for a copy the server marked as old (`held`), "" for a current one */
    function oldCopy() {
      if (!data || !data.held) return "";
      var at = data.saved_at, now = new Date(env.now ? env.now() : Date.now());
      var day = new Date(at * 1000).toDateString() === now.toDateString() ? "" : weekday(at) + " ";
      return "What is shown is from " + day + clock(at) + "; a newer one is being built.";
    }

    async function load() {
      if (!open || busy || env.visibility() === "hidden") return;
      clear();
      busy = true;
      var mine = gen, res, body = null, wait = REFRESH_MS;
      try {
        var r = await opts.request("/api/system", etag ? { "If-None-Match": etag } : {});
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      if (mine !== gen) return;
      busy = false;
      var changed = false;
      if (res.status === 200 && body && Array.isArray(body.waits)) {
        etag = res.headers ? res.headers.get("ETag") : null;
        data = body;
        problem = oldCopy();
        changed = true;
        if (problem) wait = HELD_MS;
      } else if (res.status === 304) {
        var line = oldCopy();                       /* the copy shown may be an old one */
        changed = line !== problem;
        problem = line;
        if (problem) wait = HELD_MS;
      } else {
        var after = res.status === 503 && res.headers ? Number(res.headers.get("Retry-After")) : 0;
        if (after > 0) wait = after * 1000;
        var said = body && body.loading ? "Loading the system\u2019s history\u2026"
          : "Can't load the system's history: " + (body && body.error ? body.error : res.status || "no answer");
        if (data && !(body && body.loading)) said += ". What is shown may be old.";
        changed = said !== problem;
        problem = said;
      }
      if (changed) draw();
      if (env.visibility() !== "hidden") timer = env.setTimeout(function () { timer = null; load(); }, wait);
    }

    /* the view's part of the router; true while the System page is open */
    function route(hash) {
      var was = open;
      open = /^#\/system$/.test(String(hash || ""));
      if (doc.body) doc.body.classList.toggle("system", open);
      var host = doc.getElementById("system");
      if (host) host.classList.toggle("hidden", !open);
      if (!host) open = false;
      if (!open) {
        if (was) {
          clear();
          hideTip();
          gen += 1;
          busy = false;
          if (doc.title === "System \u00b7 nightwright") doc.title = "nightwright";
        }
        return false;
      }
      if (!ui) build();
      doc.title = "System \u00b7 nightwright";
      if (!was) { draw(); load(); }
      return true;
    }

    function visibility(hidden) {
      if (!open) return;
      if (hidden) clear(); else load();
    }

    doc.addEventListener("keydown", function (ev) {
      if (open && sel && ev && ev.key === "Escape") choose(null);
    });

    return { route: route, visibility: visibility, redraw: draw };
  }

  var api = { createSystem: createSystem, dur: dur, group: group };
  if (typeof window !== "undefined") window.nwSystem = api;
  else module.exports = api;
})();
