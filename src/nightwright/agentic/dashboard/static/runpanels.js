/* SPEC-0650: the campaign page's time chart and findings pane. `chartModel` and `paneModel` turn the
   campaign document into plain data (no DOM); `drawChart` builds SVG with the document it is given.
   As runpage.js: text goes in through textContent, styling is by class and SVG presentation
   attributes (the CSP allows no style attribute). SPEC-0994: the findings model also takes the
   stored pictures, metadata and decisions, and `strip` draws one entry of them. */
(function () {
  "use strict";

  var lib = typeof window !== "undefined" ? window.nwFlow : require("./flow.js");
  var run = typeof window !== "undefined" ? window.nwRun : require("./runpage.js");
  var SVG_NS = "http://www.w3.org/2000/svg";

  var ROWS = run.STAGES;
  var BUILD = run.BUILD;
  var GROUPS = [["open", "Still open"], ["raised", "Raised by the review"], ["waived", "Waived"],
                ["fixed", "Fixed"], ["build", "Raised while building or closing"],
                ["spec", "From the spec review"]];
  var RANK = { hi: 0, minor: 1, nit: 2 };
  var STEPS = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800];

  function list(v) { return Array.isArray(v) ? v : []; }
  function at(ts) { var t = Date.parse(ts); return isNaN(t) ? null : t; }
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function hm(t) { var d = new Date(t); return pad(d.getHours()) + ":" + pad(d.getMinutes()); }
  /* a time of day; with its date when the chart spans more than a day */
  function when(t, long) {
    var d = new Date(t);
    return (long ? pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " : "") + hm(t);
  }
  function stageName(phase) {
    var hit = ROWS.filter(function (r) { return r[0] === phase; })[0];
    return hit ? hit[1] : phase === "queue" ? "Queued" : phase.charAt(0).toUpperCase() + phase.slice(1);
  }

  /* ---- the time chart ---- */

  function chartModel(doc) {
    var facts = run.good(doc.facts) ? doc.facts : null;
    var out = { ok: false, rows: ROWS, bars: [], bands: [], diamonds: [], ticks: [] };
    if (!facts) return out;
    out.ok = true;
    /* SPEC-0672: segments as the mockup's: the wait for a slot before the first stage is left
       out, a later wait belongs to the bar before it, and visits of one stage in a row are one */
    var visits = [], late = run.closingGates(list(facts.visits));
    function closing(v) { return late.indexOf((v.of || [v])[0]) >= 0; }
    list(facts.visits).forEach(function (v) {
      if (at(v.start) === null || at(v.end) === null) return;
      var prev = visits[visits.length - 1], wait = v.phase === "queue" || v.phase === "waiting";
      if (!prev) { if (!wait) visits.push(v); return; }
      if (wait || (prev.phase === v.phase && prev.round === v.round && closing(prev) === closing(v))) {
        visits[visits.length - 1] = { phase: prev.phase, state: v.state, round: prev.round, start: prev.start,
          end: v.end, open: v.open, runs: list(prev.runs).concat(list(v.runs)), of: (prev.of || [prev]).concat([v]) };
      } else visits.push(v);
    });
    if (!visits.length) visits = list(facts.visits).filter(function (v) { return at(v.start) !== null && at(v.end) !== null; });
    var start = Math.min.apply(null, visits.map(function (v) { return at(v.start); }));
    var end = Math.max.apply(null, visits.map(function (v) { return at(v.end); }));
    var span = Math.max(1, end - start);
    function x(t) { return Math.max(0, Math.min(1, (t - start) / span)); }
    var long = span > 86400000;
    out.start = start;
    out.end = end;

    var state = run.good(doc.state) ? doc.state.state : null;
    var live = ["PARKED", "MERGED", "HANDED_OFF", "ABANDONED"].indexOf(state) < 0;
    var runs = run.runsById(doc);
    /* each gate belongs to one visit: a gate or closing one first */
    var gates = visits.map(function () { return []; });
    list(facts.gates).forEach(function (g) {
      var t = at(g.ts), hit = -1;
      visits.forEach(function (v, i) {
        if (t === null || t < at(v.start) || t > at(v.end)) return;
        if (hit < 0 || (["gate", "close"].indexOf(visits[hit].phase) < 0 && ["gate", "close"].indexOf(v.phase) >= 0)) hit = i;
      });
      if (hit >= 0) gates[hit].push(g);
    });

    var stage = "spec";
    visits.forEach(function (v, i) {
      var known = ROWS.some(function (r) { return r[0] === v.phase; });
      /* a gate triage of the final checks stays on the Closing row */
      if (known) stage = closing(v) ? "close" : v.phase;
      /* and so does the park the final checks waited out, as the mockup draws it */
      if (v.phase === "parked" && visits[i + 1] && visits[i + 1].phase === "close") stage = "close";
      var mine = list(v.runs).map(function (id) { return runs[id] || { run: id }; });
      var late = mine.some(function (r) { return r.timed_out === true; }) || gates[i].some(function (g) {
        return list(g.checks).some(function (c) { return c.result === "timeout"; });
      });
      var park = v.phase !== "parked" ? null : list(facts.parks).filter(function (p) {
        var t = at(p.ts);
        return t !== null && t >= at(v.start) && t <= at(v.end);
      })[0] || null;
      var seconds = (at(v.end) - at(v.start)) / 1000;
      out.bars.push({
        key: "visit:" + v.round + ":" + v.phase + ":" + v.start, row: stage, phase: v.phase,
        stage: stageName(v.phase), round: v.round, from: when(at(v.start), long), to: when(at(v.end), long),
        seconds: seconds, duration: run.dur(seconds), visits: v.of || [v], x0: x(at(v.start)), x1: x(at(v.end)),
        timedOut: late, open: !!v.open && known && live, parked: v.phase === "parked",
        faint: !known && v.phase !== "parked", runs: mine, gates: gates[i], park: park,
        personas: mine.map(function (r) { return r.persona; }).filter(function (p, k, all) {
          return !!p && all.indexOf(p) === k;
        })
      });
    });

    run.roundNumbers(facts).forEach(function (n) {
      var mine = visits.filter(function (v) { return v.round === n; });
      out.bands.push({ n: n, x0: x(Math.min.apply(null, mine.map(function (v) { return at(v.start); }))),
                       x1: x(Math.max.apply(null, mine.map(function (v) { return at(v.end); }))) });
    });

    list(facts.decisions).forEach(function (d) {
      var t = at(d.ts);
      if (t === null) return;
      out.diamonds.push({ key: "dec:" + d.ts + ":" + d.seq, x: x(t), time: when(t, long), by: d.by || "",
                          kind: d.kind ? run.words(d.kind) : "decision", text: d.text || "" });
    });
    /* a park is a diamond too, as in the mockup */
    list(facts.parks).forEach(function (p) {
      var t = at(p.ts);
      if (t === null) return;
      var line = list(facts.steps).filter(function (s) { return s.seq === p.seq; })[0];
      out.diamonds.push({ key: "park:" + p.ts + ":" + p.seq, x: x(t), time: when(t, long), by: "", kind: "park",
                          text: line ? line.line || line.text : ["Parked:", run.words(p.reason || ""), p.detail || ""].join(" ").trim() });
    });
    out.diamonds.sort(function (a, b) { return a.x - b.x; });

    var step = STEPS.slice(1).filter(function (s) { return span / 1000 / s < 9; })[0] || STEPS[STEPS.length - 1];
    for (var t = Math.ceil(start / (step * 1000)) * step * 1000; t <= end; t += step * 1000) {
      out.ticks.push({ x: x(t), text: when(t, long) });
    }
    return out;
  }

  /* ---- the findings ---- */

  function group(f) {
    if (run.isWaived(f)) return "waived";
    if (f.status === "fixed") return "fixed";
    if (f.node === "spec_review") return "spec";
    if (run.REVIEW_NODES.indexOf(f.node) < 0) return "build";
    return f.status === "open" ? "open" : "raised";
  }

  function roundCells(f, rounds) {
    var loops = list(f.loops), top = loops.length ? Math.max.apply(null, loops) : null;
    return rounds.map(function (n) {
      var mark = loops.indexOf(n) >= 0 ? "bar" :
        top !== null && f.status === "fixed" && !run.isWaived(f) && n === top + 1 ? "check" : "";
      return { n: n, mark: mark };
    });
  }

  function cellsText(cells) {
    var there = cells.filter(function (c) { return c.mark === "bar"; }).map(function (c) { return c.n; });
    var gone = cells.filter(function (c) { return c.mark === "check"; });
    return (there.length ? "in round" + (there.length > 1 ? "s " : " ") + there.join(", ") : "in no round shown") +
      (gone.length ? ", fixed in round " + gone[0].n : "");
  }

  function paneModel(doc) {
    var flow = run.good(doc.flow) ? doc.flow : null;
    var out = { ok: false, total: 0, rounds: [], groups: [], other: [], decisions: [] };
    var kept = run.good(doc.attachments) ? doc.attachments : {};
    out.other = list(kept.findings).concat(list(kept.attached));   /* SPEC-1002 */
    out.decisions = list(kept.decisions);
    if (!flow || !Array.isArray(flow.findings)) return out;
    out.ok = true;
    var rounds = run.good(doc.facts) ? run.roundNumbers(doc.facts) : [];
    flow.findings.forEach(function (f) {
      list(f.loops).forEach(function (n) { if (rounds.indexOf(n) < 0) rounds.push(n); });
    });
    rounds.sort(function (a, b) { return a - b; });
    out.rounds = rounds.length > 1 ? rounds : [];
    out.total = flow.findings.length;
    var parked = run.good(doc.handover) && run.good(doc.state) && !!doc.state.park;
    var last = parked ? list(doc.handover.last_review) : [];
    var rows = flow.findings.map(function (f, i) {
      var cells = roundCells(f, out.rounds);
      return {
        key: f.key, group: group(f), order: i, title: f.title, severity: f.severity || "unrated",
        kind: run.kind(f.severity), status: f.status || null, personas: list(f.personas),
        loops: list(f.loops), waivedBy: f.waived_by || null, reason: f.waive_reason || null,
        detail: f.detail || "", files: list(f.files), cells: cells,
        cellsText: cellsText(roundCells(f, rounds)), lastReview: last.indexOf(f.key) >= 0
      };
    });
    out.other = out.other.filter(function (e) {
      var mine = rows.filter(function (r) { return r.key === e.key; });
      mine.forEach(function (r) { r.attached = e; });
      return !mine.length;
    });
    GROUPS.forEach(function (g) {
      var mine = rows.filter(function (r) { return r.group === g[0]; }).sort(function (a, b) {
        return RANK[a.kind] - RANK[b.kind] || a.order - b.order;
      });
      if (mine.length) out.groups.push({ id: g[0], title: g[1], rows: mine });
    });
    return out;
  }

  /* ---- an entry's pictures and metadata (SPEC-0994) ---- */

  var SHA = /^[0-9a-f]{64}$/;

  /* SPEC-1005: a plain click opens the popup; any other click stays the link's own */
  function popsUp(doc, a, pictures, index) {
    a.addEventListener("click", function (ev) {
      var view = doc.defaultView && doc.defaultView.nwPicView;
      if (!view || ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;
      ev.preventDefault();
      view.open(doc, pictures, index, a);
    });
  }

  /* the thumbnails and metadata of `entry`, built with the DOM document `doc`; `large` adds each
     picture's caption and role. Agent text is set as text content only, and an image URL is built
     from a checksum of 64 hex characters only. */
  function strip(doc, entry, large) {
    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) e.classList.add(cls);
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    var box = el("div", "pane-strip");
    if (large) box.classList.add("is-large");
    var pictures = [];
    list(entry.files).forEach(function (f) {
      if (!SHA.test(f.sha256)) return;
      var url = "/api/attachments/" + f.sha256;
      var a = el("a", "pane-pic"), img = el("img");
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener";
      a.nwKey = "pic:" + (entry.key || entry.source || entry.title) + ":" + f.sha256;     /* a redraw keeps the focus */
      img.loading = "lazy";
      img.alt = f.caption || f.role || "";
      img.src = url;
      a.appendChild(img);
      popsUp(doc, a, pictures, pictures.length);
      pictures.push({ url: url, caption: f.caption, role: f.role });
      if (!large) return box.appendChild(a);
      var figure = el("figure", "pane-figure");
      figure.appendChild(a);
      figure.appendChild(el("figcaption", "muted", [f.caption, f.role].filter(Boolean).join(" · ")));
      box.appendChild(figure);
    });
    var meta = entry.metadata || {}, keys = Object.keys(meta);
    if (keys.length) {
      var lines = el("div", "pane-meta");
      keys.forEach(function (k) { lines.appendChild(el("p", "", k + ": " + list(meta[k]).join(", "))); });
      box.appendChild(lines);
    }
    return box;
  }

  /* ---- the drawing of the chart ---- */

  var LEFT = 84, RIGHT = 14, TOP = 24, FOOT = 48, ROW = 46;    /* the mockup's; FOOT: ticks and decisions */

  /* `opts`: width, height, narrow, round (the band shown), onBand(n), onOpen(key), onRow(row),
     watch(node, key) */
  function drawChart(doc, model, opts) {
    function el(tag, cls, attrs, text) {
      var e = doc.createElementNS(SVG_NS, tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }
    function control(g, key, label, fn) {
      g.nwKey = key;
      [["data-k", key], ["tabindex", "0"], ["role", "button"], ["aria-label", label]].forEach(function (a) {
        g.setAttribute(a[0], a[1]);
      });
      g.addEventListener("click", function () { fn(); });
      g.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();
        fn();
      });
    }
    var thin = !!opts.narrow, rows = model.rows.length;
    /* SPEC-0662: a phone's rows are 44 px targets; else the chart is as high as its panel */
    var W = Math.max(320, opts.width || 0);
    var H = thin ? TOP + 44 * rows + FOOT + 8 : Math.max(170, opts.height || 0);
    var inner = W - LEFT - RIGHT;
    var rh = thin ? 44 : Math.min(ROW, (H - TOP - FOOT) / rows), plot = rh * rows;
    var cy = TOP + plot + 30;                           /* the decisions' */
    function px(share) { return LEFT + share * inner; }
    function rowTop(phase) {
      return TOP + rh * model.rows.map(function (r) { return r[0]; }).indexOf(phase);
    }
    var svg = el("svg", thin ? "tc is-thin" : "tc", { viewBox: "0 0 " + W + " " + H, width: W, height: H });
    var pattern = el("pattern", "", { id: "run-hatch", patternUnits: "userSpaceOnUse", width: 6, height: 6,
                                      patternTransform: "rotate(45)" });
    pattern.appendChild(el("rect", "tc-hatch-bg", { width: 6, height: 6 }));
    pattern.appendChild(el("rect", "tc-hatch-line", { width: 2.5, height: 6 }));
    var defs = el("defs", "", {});
    defs.appendChild(pattern);
    svg.appendChild(defs);

    model.bands.forEach(function (b) {
      var g = el("g", "tc-band" + (b.n === opts.round ? " is-on" : ""), {});
      if (!thin) {
        control(g, "band:" + b.n, "Round " + b.n, function () { opts.onBand(b.n); });
        g.setAttribute("aria-pressed", b.n === opts.round ? "true" : "false");
      }
      var width = px(b.x1) - px(b.x0);
      g.appendChild(el("rect", "tc-band-box", { x: px(b.x0), y: 2, width: Math.max(1, width - 2), height: TOP + plot - 2, rx: 4 }));
      g.appendChild(el("text", "tc-muted", { x: px(b.x0) + 5, y: 17 }, width > 66 ? "Round " + b.n : b.n));
      svg.appendChild(g);
    });
    model.rows.concat([["decision", "Decisions"]]).forEach(function (r, i) {
      var decision = r[0] === "decision", y = decision ? cy - 14 : TOP + rh * i, high = decision ? 28 : rh;
      var there = r[0] === "decision" ? model.diamonds.length :
        model.bars.filter(function (b) { return b.row === r[0]; }).length;
      if (thin && there) {          /* bars and diamonds are too close to be targets: the row is */
        var row = el("g", "tc-row", {});
        control(row, "row:" + r[0], r[1] + ", " + there + (there === 1 ? " entry" : " entries"),
                function () { opts.onRow(r[0]); });
        row.appendChild(el("rect", "run-hit", { x: 0, y: decision ? cy - 22 : y, width: W, height: decision ? 44 : rh }));
        svg.appendChild(row);
      }
      if (!decision || model.diamonds.length) svg.appendChild(el("text", "tc-label", { x: 12, y: y + high / 2 + 4 }, r[1]));
    });
    model.ticks.forEach(function (t) {
      svg.appendChild(el("line", "tc-grid", { x1: px(t.x), x2: px(t.x), y1: TOP, y2: TOP + plot }));
      svg.appendChild(el("text", "tc-muted", { x: Math.min(W - 18, px(t.x)), y: TOP + plot + 15, "text-anchor": "middle" }, t.text));
    });

    var tall = Math.max(10, rh - 6);
    model.bars.forEach(function (b) {
      var left = px(b.x0), width = Math.max(4, px(b.x1) - left);
      left = Math.min(left, W - RIGHT - width);
      var y = rowTop(b.row) + (rh - tall) / 2;
      var g = el("g", "tc-bar" + (b.timedOut ? " is-bad" : "") + (b.open ? " is-open" : "") +
                 (b.parked ? " is-parked" : "") + (b.faint ? " is-faint" : ""), {});
      if (!thin) {
        control(g, b.key, b.stage + ", round " + b.round + ", " + b.duration + (b.timedOut ? ", timed out" : "") +
                (b.open ? ", current" : ""), function () { opts.onOpen(b.key); });
        opts.watch(g, b.key);
      }
      var rect = { x: left, y: y, width: width, height: tall, rx: 3 };
      if (b.parked && !b.timedOut) rect.fill = "url(#run-hatch)";
      g.appendChild(el("rect", "tc-fill", rect));
      if (width > 36) {
        g.appendChild(el("text", "tc-text", { x: left + 7, y: y + tall / 2 + 4 },
                         b.duration + (b.timedOut && width > 120 ? ", timed out" : "")));
      }
      svg.appendChild(g);
    });

    model.diamonds.forEach(function (d) {
      var cx = px(d.x), g = el("g", "tc-mark", {});
      if (!thin) {
        control(g, d.key, "Decision, " + d.time + ", " + d.kind, function () { opts.onOpen(d.key); });
        opts.watch(g, d.key);
      }
      g.appendChild(el("rect", "run-hit", { x: cx - 10, y: cy - 10, width: 20, height: 20, rx: 4 }));
      g.appendChild(el("path", "tc-diamond", { d: "M" + cx + " " + (cy - 7) + "l7 7l-7 7l-7 -7z" }));
      svg.appendChild(g);
    });
    return svg;
  }

  var api = { chartModel: chartModel, paneModel: paneModel, drawChart: drawChart, strip: strip };
  if (typeof window !== "undefined") window.nwPanels = api;
  else module.exports = api;
})();
