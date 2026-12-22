"use strict";
/* SPEC-0612: renderRoadmap(doc, graph, opts) draws the queue's dependency graph as depth
   columns, from the `/api/roadmap` document alone (last section).
   SPEC-0610: one campaign's flow graph as SVG. Every node, label, edge and coordinate comes
   from the snapshot's `flow_definition`, the position from the row's `flow` overlay.
   renderFlow(doc, definition, overlay, caption, opts) reads nothing else and returns one <svg>:
   the compact view without `opts`, and with `{view: "full", selected, onSelect}` the drilldown's
   full view (SPEC-0611), whose definition and overlay come from the drilldown document.
   Elements come from createElementNS, text goes in through textContent, styling is by class
   in app.css. */

(function () {
  var SVG_NS = "http://www.w3.org/2000/svg";

  /* viewBox units. WIDTH stays at or under 270, so in a 320 px card one unit is at least one
     CSS px and the 10-unit labels are at least 10 px. */
  var WIDTH = 264;
  var LEFT = 20, RIGHT = 30;              /* outer column centres: room for the end labels */
  var NODE_Y = 36, ROW_H = 40;
  var NODE_W = 24, NODE_H = 18, RING = 3;
  var LABEL_Y = 61, LABEL_STEP = 19;      /* even and odd columns sit on two baselines */
  var OVER_Y = 8;                         /* apex of a forward edge that skips columns */
  var UNDER_Y = 90, UNDER_STEP = 9;       /* apex of each loop edge, below the lower labels */

  /* the full view (SPEC-0611), layout.full turned on its side: a column is a line of boxes top
     to bottom, its second coordinate the main (0) or side (1) column. One unit is at least one
     CSS px in the 360 px page, so 10-unit text and the box height hold as tap targets. */
  var FULL_W = 280, FULL_X = 18, BOX_W = 112, BOX_H = 52, COL_GAP = 20;
  var ROW_GAP = 14, HEAD_H = 14, FOOT_H = 4, LINE_H = 12;
  /* characters of a figure line that fit a box: digits are wider than words */
  var LINE_MAX = 18, LINE_MAX_WORDS = 22;

  function maker(doc) {
    return function (tag, cls, attrs, text) {
      var e = doc.createElementNS(SVG_NS, tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    };
  }

  /* the marked node: its classes and the marker drawn on it; the shape follows the class */
  function markOf(overlay) {
    var badge = overlay.badge;
    if (overlay.current) return { cls: "is-current", marker: null };
    if (badge.kind === "parked") {
      var human = badge.owner === "human";
      return { cls: "is-parked " + (human ? "owner-human" : "owner-conductor"),
               marker: human ? "!" : "C" };
    }
    if (badge.kind === "waiting") return { cls: "is-waiting", marker: "\u2026" };
    return { cls: "is-abandoned", marker: "\u00d7" };
  }

  function duration(s) {
    if (s < 60) return Math.floor(s) + "s";
    if (s < 3600) return Math.floor(s / 60) + "m";
    return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
  }

  function durationWords(s) {
    var n = function (v, unit) { return v + " " + unit + (v === 1 ? "" : "s"); };
    if (s < 60) return n(Math.floor(s), "second");
    if (s < 3600) return n(Math.floor(s / 60), "minute");
    return n(Math.floor(s / 3600), "hour") + " " + n(Math.floor((s % 3600) / 60), "minute");
  }

  function usd(v) { return "$" + Number(v).toFixed(2); }

  /* a node's figures: the lines in its box and the same in words; a missing value is said */
  function figures(node, row) {
    if (!row.visits && !row.runs) return { lines: ["none recorded"], words: ["none recorded"] };
    var times = row.visits === 1 ? " visit" : " visits";
    if (node.kind === "terminal") return { lines: ["\u00d7" + row.visits], words: [row.visits + times] };
    var agent = row.time_basis === "agent", timed = row.time_s !== null && row.time_s !== undefined;
    var time = timed ? duration(row.time_s) + (agent ? " agent" : "") : "time not recorded";
    var head = "\u00d7" + row.visits, line = head + " \u00b7 " + time;
    var out = { lines: line.length > (timed ? LINE_MAX : LINE_MAX_WORDS) ? [head, time] : [line],
                words: [row.visits + times,
                        timed ? (agent ? "agent time " : "time ") + durationWords(row.time_s) : time] };
    if (!row.runs) return out;
    var cost = row.cost_usd !== null && row.cost_usd !== undefined;
    out.lines.push(cost ? usd(row.cost_usd) + (row.cost_unrecorded_runs ? "+" : "") : "cost not recorded");
    out.words.push(cost ? "cost " + usd(row.cost_usd) : "cost not recorded");
    out.words.push(row.runs + (row.runs === 1 ? " run" : " runs"));
    if (row.cost_unrecorded_runs) out.words.push(row.cost_unrecorded_runs + " without a recorded cost");
    return out;
  }

  function renderFull(doc, definition, overlay, caption, opts) {
    var el = maker(doc);
    var at = definition.layout.full;
    var badge = overlay.badge || null;
    var groups = definition.groups || [];
    var lastCol = Math.max.apply(Math, definition.nodes.map(function (n) { return at[n.id][0]; }));
    var spans = groups.map(function (g) {
      var c = g.members.map(function (m) { return at[m][0]; });
      var r = g.members.map(function (m) { return at[m][1]; });
      return { group: g, c0: Math.min.apply(Math, c), c1: Math.max.apply(Math, c),
               r0: Math.min.apply(Math, r), r1: Math.max.apply(Math, r) };
    });
    /* SPEC-0613: the lines of `opts.edgeLabels` ({edge id: [lines]}) go beside their edge; the gap
       below that edge's source node grows to hold them */
    var labels = opts.edgeLabels || {}, gaps = {};
    definition.edges.forEach(function (e) {
      if (!labels[e.id]) return;
      var col = at[e.from][0];
      gaps[col] = Math.max(gaps[col] || ROW_GAP, labels[e.id].length * LINE_H + 4);
    });
    /* a box grows, all alike, when a long figure line was split (SPEC-0614) */
    var boxH = definition.nodes.reduce(function (h, n) {
      var row = (overlay.nodes || {})[n.id] || { visits: 0, runs: 0 };
      var count = 1 + figures(n, row).lines.length + (overlay.dominant === n.id ? 1 : 0);
      return Math.max(h, count * LINE_H + 4);
    }, BOX_H);
    var weights = opts.edgeWeights || {};    /* SPEC-0614: {edge id: 1..4} */
    var tops = [], y = ROW_GAP / 2;
    for (var c = 0; c <= lastCol; c += 1) {
      if (spans.some(function (s) { return s.c0 === c; })) y += HEAD_H;
      tops.push(y);
      y += boxH + (spans.some(function (s) { return s.c1 === c; }) ? FOOT_H : 0) +
        (gaps[c] || ROW_GAP);
    }
    var height = y - ROW_GAP / 2;

    function left(id) { return FULL_X + at[id][1] * (BOX_W + COL_GAP); }
    function right(id) { return left(id) + BOX_W; }
    function cx(id) { return left(id) + BOX_W / 2; }
    function top(id) { return tops[at[id][0]]; }
    function cy(id) { return top(id) + boxH / 2; }

    function rect(cls, x, ry, w, h, grow, r) {
      return el("rect", cls, { x: x - grow, y: ry - grow, width: w + 2 * grow,
                               height: h + 2 * grow, rx: r + grow });
    }

    var svg = el("svg", "flow-graph", { viewBox: "0 0 " + FULL_W + " " + height, width: "100%",
                                        role: "group", "aria-label": caption });
    if (badge && badge.kind === "abandoned") svg.classList.add("is-dim");

    /* the position: a leaf, else the frame of the group the campaign is in */
    var leaf = overlay.current_leaf || (badge && badge.leaf) || null;
    var group = leaf ? null : overlay.current || (badge && badge.node) || null;

    spans.forEach(function (s) {
      var x = FULL_X + s.r0 * (BOX_W + COL_GAP) - 4;
      var w = (s.r1 - s.r0) * (BOX_W + COL_GAP) + BOX_W + 8;
      var gy = tops[s.c0] - HEAD_H;
      var h = tops[s.c1] + boxH + FOOT_H - gy;
      var m = s.group.id === group ? markOf(overlay) : null;
      var g = el("g", "flow-group" + (m ? " " + m.cls : ""));
      g.appendChild(rect("flow-frame", x, gy, w, h, 0, 6));
      if (m && overlay.current) g.appendChild(rect("flow-ring", x, gy, w, h, 3, 6));
      if (m && m.marker) g.appendChild(el("text", "flow-marker", { x: x + w - 9, y: gy + 11 }, m.marker));
      g.appendChild(el("text", "flow-frame-label", { x: x + 6, y: gy + 11 }, s.group.label));
      svg.appendChild(g);
    });

    drawEdges();

    definition.nodes.forEach(function (n) {
      var row = (overlay.nodes || {})[n.id] || { visits: 0, runs: 0 };
      var fig = figures(n, row);
      var dominant = overlay.dominant === n.id;
      var selected = opts.selected === n.id;
      var m = n.id === leaf ? markOf(overlay) : null;
      var words = [n.label].concat(fig.words, dominant ? ["most time"] : []);
      var g = el("g", "flow-node" + (m ? " " + m.cls : "") + (dominant ? " is-dominant" : "") +
                      (selected ? " is-selected" : ""),
                 { tabindex: "0", role: "button", "aria-pressed": selected ? "true" : "false",
                   "aria-label": words.join(", "), "data-node": n.id });
      g.appendChild(rect("flow-box", left(n.id), top(n.id), BOX_W, boxH, 0, 6));
      if (m && overlay.current) g.appendChild(rect("flow-ring", left(n.id), top(n.id), BOX_W, boxH, 3, 6));
      if (selected) g.appendChild(rect("flow-inner", left(n.id), top(n.id), BOX_W, boxH, -3, 6));
      if (m && m.marker) g.appendChild(el("text", "flow-marker", { x: right(n.id) - 9, y: top(n.id) + 13 }, m.marker));
      var lines = [n.label].concat(fig.lines, dominant ? ["most time"] : []);
      var first = cy(n.id) - (lines.length - 1) * LINE_H / 2 + 3.5;
      lines.forEach(function (text, i) {
        g.appendChild(el("text", i ? "flow-fig" : "flow-label", { x: cx(n.id), y: first + i * LINE_H }, text));
      });
      g.addEventListener("click", function () { opts.onSelect(n.id); });
      g.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();                               /* Space would scroll the page */
        opts.onSelect(n.id);
      });
      if (opts.nodes) opts.nodes[n.id] = g;
      svg.appendChild(g);
    });
    return svg;

    /* Edges by shape: neighbours get a straight or short curved line; an edge that goes back or
       skips runs in a lane beside the boxes (loops left of the main column, skips right of it,
       and those from or to the side column outside it). */
    function drawEdges() {
      var lanes = { left: [], gap: [], far: [] };
      var routes = definition.edges.map(function (e) {
        var a = e.from, b = e.to, ca = at[a][0], cb = at[b][0], ra = at[a][1], rb = at[b][1];
        if (ca === cb) {
          var both = definition.edges.some(function (o) { return o.from === b && o.to === a; });
          var ly = cy(a) + (both ? (e.kind === "loop" ? 10 : -10) : 0);
          var x1 = ra < rb ? right(a) : left(a), x2 = ra < rb ? left(b) : right(b);
          return { edge: e, d: "M" + x1 + " " + ly + " L" + x2 + " " + ly,
                   end: [x2, ly], dir: ra < rb ? "right" : "left",
                   label: [(x1 + x2) / 2, ly - 2], slide: 0 };
        }
        if (!ra && !rb && e.kind !== "loop" && cb - ca === 1) {
          var y1 = top(a) + boxH, y2 = top(b);
          return { edge: e, d: "M" + cx(a) + " " + y1 + " L" + cx(b) + " " + y2,
                   end: [cx(b), y2], dir: "down", label: [cx(a) + 10, (y1 + y2) / 2 + 3], slide: 0,
                   beside: [cx(a) + 5, y1] };
        }
        if ((ra || rb) && Math.abs(cb - ca) === 1) return curve(e);
        var side = ra || rb ? "far" : e.kind === "loop" ? "left" : "gap";
        var route = { edge: e, lane: side, span: Math.abs(cb - ca) };
        lanes[side].push(route);
        return route;
      });
      Object.keys(lanes).forEach(function (side) {
        lanes[side].slice().sort(function (p, q) { return p.span - q.span; })
          .forEach(function (route, k) { inLane(route, side, k); });
      });

      var placed = [];
      var counts = overlay.edges || {};
      var numbers = [];
      var texts = [];
      var taken = [];                  /* what the label lines cover, {x0, x1, y0, y1} */
      routes.forEach(function (r) {
        var lines = labels[r.edge.id];
        if (!lines || !r.beside) return;
        var x = r.beside[0], y1 = r.beside[1];
        lines.forEach(function (text, i) {
          var base = y1 + 11 + i * LINE_H;
          texts.push(el("text", "flow-edge-label", { x: x, y: base, "data-edge": r.edge.id }, text));
          taken.push({ x0: x, x1: x + 6 * String(text).length, y0: base - 8, y1: base + 3 });
        });
      });
      routes.forEach(function (r) {
        var e = r.edge;
        var count = e.counted === false ? 0 : counts[e.id];
        var cls = e.counted === false ? "is-internal" : count ? "is-taken" : "is-untaken";
        if (count && weights[e.id]) cls += " is-w" + weights[e.id];
        svg.appendChild(el("path", "flow-edge " + cls, { d: r.d }));
        svg.appendChild(el("path", "flow-arrow" + (count ? "" : " is-faint"), { d: arrow(r.end, r.dir) }));
        if (count) numbers.push(el("text", "flow-count", place(r, placed, taken), count));
      });
      texts.concat(numbers).forEach(function (n) { svg.appendChild(n); });   /* above every line */
    }

    /* between a side box and a main box one row apart */
    function curve(e) {
      var a = e.from, b = e.to, fromSide = at[a][1] > at[b][1];
      var side = fromSide ? a : b, main = fromSide ? b : a;
      var sx = cx(side), sy = top(side) + (at[side][0] > at[main][0] ? 0 : boxH);
      var mx = right(main), my = cy(main) + 6;
      var from = fromSide ? [sx, sy] : [mx, my], to = fromSide ? [mx, my] : [sx, sy];
      return { edge: e, d: "M" + from[0] + " " + from[1] + " Q" + sx + " " + my + " " + to[0] + " " + to[1],
               end: to, dir: fromSide ? "left" : (at[side][0] > at[main][0] ? "down" : "up"),
               label: [0.75 * sx + 0.25 * mx, 0.25 * sy + 0.75 * my], slide: 0 };
    }

    function inLane(route, side, k) {
      var e = route.edge, a = e.from, b = e.to;
      var x, x1, x2, inset = 18;
      if (side === "left") {
        x = Math.max(3, 12 - 6 * k); x1 = left(a); x2 = left(b);
      } else if (side === "gap") {
        x = FULL_X + BOX_W + 7 + 4 * k; x1 = right(a); x2 = right(b);
      } else {
        x = Math.min(FULL_W - 3, FULL_X + 2 * BOX_W + COL_GAP + 4 + 5 * k);
        x1 = right(a); x2 = right(b); inset = 8;
      }
      var y1 = cy(a) + inset, y2 = cy(b) - inset;
      var v = y2 > y1 ? 4 : -4, h1 = x > x1 ? 4 : -4, h2 = x > x2 ? 4 : -4;
      route.d = "M" + x1 + " " + y1 + " L" + (x - h1) + " " + y1 + " Q" + x + " " + y1 + " " + x + " " + (y1 + v) +
        " L" + x + " " + (y2 - v) + " Q" + x + " " + y2 + " " + (x - h2) + " " + y2 + " L" + x2 + " " + y2;
      route.end = [x2, y2];
      route.dir = x2 < x ? "left" : "right";
      /* the number sits in the lane, clear of the boxes, and slides along it off the others */
      var lx = side === "left" ? 9 : side === "gap" ? FULL_X + BOX_W + COL_GAP / 2 : FULL_W - 9;
      route.label = [lx, (y1 + y2) / 2 + 4];
      route.slide = Math.abs(y2 - y1) / 2;
    }

    function inBox(x, py) {
      return definition.nodes.some(function (n) {
        return x >= left(n.id) && x <= right(n.id) && py >= top(n.id) && py <= top(n.id) + boxH;
      });
    }

    /* the first spot at, above or below the route's own that no other number is near */
    function place(route, placed, taken) {
      var x = route.label[0], base = route.label[1];
      var free = function (py) {
        var covered = taken.some(function (t) {
          return x + 6 > t.x0 && x - 6 < t.x1 && py + 2 > t.y0 && py - 8 < t.y1;
        });
        return !covered && !inBox(x, py) && placed.every(function (p) {
          return Math.abs(p.y - py) >= 10 || Math.abs(p.x - x) >= 16;
        });
      };
      var spot = base;
      for (var i = 1; !free(spot) && i <= 2 * Math.floor(Math.max(route.slide, 60) / 10); i += 1) {
        spot = base + (i % 2 ? 1 : -1) * Math.ceil(i / 2) * 11;
      }
      placed.push({ x: x, y: spot });
      return { x: x, y: spot };
    }

    function arrow(end, dir) {
      var x = end[0], ay = end[1];
      var dx = dir === "right" ? 1 : dir === "left" ? -1 : 0;
      var dy = dir === "down" ? 1 : dir === "up" ? -1 : 0;
      var bx = x - 5 * dx, by = ay - 5 * dy;
      return "M" + x + " " + ay + " L" + (bx - 3 * dy) + " " + (by - 3 * dx) +
        " L" + (bx + 3 * dy) + " " + (by + 3 * dx) + " Z";
    }
  }

  function renderFlow(doc, definition, overlay, caption, opts) {
    if (opts && opts.view === "full") return renderFull(doc, definition, overlay, caption, opts);
    var at = definition.layout.compact;
    var badge = overlay.badge || null;
    var marked = overlay.current || (badge && badge.node) || null;
    var cols = definition.nodes.map(function (n) { return at[n.id][0]; });
    var step = (WIDTH - LEFT - RIGHT) / (Math.max.apply(Math, cols) || 1);
    var loops = definition.edges.filter(function (e) { return e.kind === "loop"; });
    var height = UNDER_Y + Math.max(0, loops.length - 1) * UNDER_STEP + 4;
    var el = maker(doc);

    function x(id) { return Math.round(LEFT + at[id][0] * step); }
    function y(id) { return NODE_Y + at[id][1] * ROW_H; }

    /* a curve from (x1, y0) to (x2, y0) whose apex is at `apex` */
    function arc(x1, x2, y0, apex) {
      var c = Math.round(y0 + (apex - y0) / 0.75);
      return "M" + x1 + " " + y0 + " C" + x1 + " " + c + " " + x2 + " " + c + " " + x2 + " " + y0;
    }

    function edgePath(e) {
      var a = e.from, b = e.to;
      if (e.kind === "loop") {
        return arc(x(a), x(b), y(a) + NODE_H / 2, UNDER_Y + loops.indexOf(e) * UNDER_STEP);
      }
      if (at[b][0] - at[a][0] > 1) return arc(x(a), x(b), y(a) - NODE_H / 2, OVER_Y);
      return "M" + (x(a) + NODE_W / 2) + " " + y(a) + " L" + (x(b) - NODE_W / 2) + " " + y(b);
    }

    function box(cls, cx, cy, grow) {
      return el("rect", cls, { x: cx - NODE_W / 2 - grow, y: cy - NODE_H / 2 - grow,
                               width: NODE_W + 2 * grow, height: NODE_H + 2 * grow, rx: 4 + grow });
    }

    var svg = el("svg", "flow-graph", { viewBox: "0 0 " + WIDTH + " " + height, width: "100%",
                                        role: "img", "aria-label": caption });
    if (badge && badge.kind === "abandoned") svg.classList.add("is-dim");
    var counts = overlay.edges || {};
    definition.edges.forEach(function (e) {
      var taken = counts[e.id] ? "is-taken" : "is-untaken";
      svg.appendChild(el("path", "flow-edge " + taken, { d: edgePath(e) }));
    });
    definition.nodes.forEach(function (n) {
      var cx = x(n.id), cy = y(n.id);
      var m = n.id === marked ? markOf(overlay) : null;
      var g = el("g", "flow-node" + (m ? " " + m.cls : ""));
      g.appendChild(box("flow-box", cx, cy, 0));
      if (m && overlay.current) g.appendChild(box("flow-ring", cx, cy, RING));
      if (m && m.marker) g.appendChild(el("text", "flow-marker", { x: cx, y: cy + 4 }, m.marker));
      var ly = LABEL_Y + (at[n.id][0] % 2) * LABEL_STEP + at[n.id][1] * ROW_H;
      g.appendChild(el("text", "flow-label", { x: cx, y: ly }, n.label));
      svg.appendChild(g);
    });
    return svg;
  }

  /* ---- the queue roadmap (SPEC-0612) ---- */

  /* one viewBox unit is one CSS px (the svg has that size), so 10-unit text stays readable and
     the container scrolls sideways */
  var R_W = 156, R_H = 80, R_GAP = 36, R_ROW_GAP = 16, R_HEAD = 16, R_PAD = 4;
  var R_LINES = [15, 29, 43, 58, 72];      /* id, status, title, mark, external */

  function cut(text, n) {
    var s = String(text === null || text === undefined ? "" : text);
    return s.length > n ? s.slice(0, n - 1) + "\u2026" : s;
  }

  /* The `nw.queue.graph.v1` document as depth columns: column n holds the nodes with
     `depth == n` in payload order; cycle members (`depth` null) and their edges are left to the
     caller. `opts.onSelect(campaign)` opens a node with a campaign; `opts.nodes` receives each
     node's element by id; `opts.words` are the page's words for a met and an unmet dependency. */
  function renderRoadmap(doc, graph, opts) {
    var el = maker(doc);
    var at = {}, columns = [], rows = 0;
    graph.nodes.forEach(function (n) {
      if (typeof n.depth !== "number") return;
      while (columns.length <= n.depth) columns.push([]);
      var col = columns[n.depth];
      at[n.id] = { x: R_PAD + n.depth * (R_W + R_GAP), y: R_HEAD + R_ROW_GAP + col.length * (R_H + R_ROW_GAP),
                   depth: n.depth, "in": [], out: [] };
      col.push(n);
      rows = Math.max(rows, col.length);
    });
    var width = 2 * R_PAD + Math.max(1, columns.length) * (R_W + R_GAP) - R_GAP;
    var height = R_HEAD + rows * (R_H + R_ROW_GAP) + R_ROW_GAP;
    var svg = el("svg", "road-graph", { viewBox: "0 0 " + width + " " + height, width: width, height: height,
                                        role: "group", "aria-label": "queue roadmap" });
    columns.forEach(function (col, i) {
      svg.appendChild(el("text", "road-head", { x: R_PAD + i * (R_W + R_GAP), y: 12 }, "depth " + i));
    });

    /* each edge gets its own spot on both box sides, so solid and dashed never coincide there */
    var drawn = graph.edges.filter(function (e) { return at[e.from] && at[e.to]; });
    drawn.forEach(function (e) { at[e.from].out.push(e); at[e.to]["in"].push(e); });
    Object.keys(at).forEach(function (id) {
      at[id].out.sort(function (a, b) { return at[a.to].y - at[b.to].y; });
      at[id]["in"].sort(function (a, b) { return at[a.from].y - at[b.from].y; });
    });
    function port(list, e, node) {
      return Math.round(node.y + R_H * (list.indexOf(e) + 1) / (list.length + 1));
    }
    drawn.forEach(function (e, k) {
      var a = at[e.from], b = at[e.to];
      var x1 = a.x + R_W, y1 = port(a.out, e, a), x2 = b.x, y2 = port(b["in"], e, b), tip = x2 - 6;
      var d = "M" + x1 + " " + y1;
      if (b.depth - a.depth > 1) {      /* along the gap above the target's row, never behind a box */
        var lane = b.y - R_ROW_GAP / 2 + (k % 3 - 1) * 3;
        d += " C" + (x1 + 18) + " " + y1 + " " + (x1 + 18) + " " + lane + " " + (x1 + R_GAP) + " " + lane +
          " L" + (x2 - R_GAP) + " " + lane +
          " C" + (x2 - 18) + " " + lane + " " + (x2 - 18) + " " + y2 + " " + tip + " " + y2;
      } else {
        d += " C" + (x1 + 16) + " " + y1 + " " + (tip - 16) + " " + y2 + " " + tip + " " + y2;
      }
      svg.appendChild(el("path", "road-edge " + (e.met ? "is-met" : "is-unmet"),
                         { d: d + " L" + x2 + " " + y2, "data-from": e.from, "data-to": e.to }));
      svg.appendChild(el("path", "road-arrow", { d: "M" + x2 + " " + y2 + " L" + tip + " " + (y2 - 3) +
                                                    " L" + tip + " " + (y2 + 3) + " Z" }));
    });

    columns.forEach(function (col) {
      col.forEach(function (n) { svg.appendChild(roadNode(n, at[n.id])); });
    });
    return svg;

    function roadNode(n, p) {
      var status = n.campaign ? n.state : String(n.spec_status || "").replace(/, no campaign$/, "");
      var mark = "";
      if (n.ready) mark = "ready";
      else if (n.stub && !n.campaign) {
        var out = graph.edges.filter(function (e) { return e.from === n.id; });
        mark = out.length && out.every(function (e) { return e.met; }) ? opts.words.met : "no campaign";
      }
      var external = n.external ? "external" + (n.project ? " \u00b7 " + n.project : "") : "";
      var g = el("g", "road-node" + (n.ready ? " is-ready" : "") + (n.stub ? " is-stub" : ""),
                 { "data-node": n.id });
      var full = [n.id + " \u00b7 " + status + (n.title ? " \u00b7 " + n.title : "")];
      if (mark) full.push(mark);
      if (external) full.push(external);
      graph.edges.forEach(function (e) {
        if (e.to === n.id) full.push("depends on " + e.from + ": " + (e.met ? opts.words.met : opts.words.unmet));
      });
      g.appendChild(el("title", "", {}, full.join("\n")));
      g.appendChild(el("rect", "road-box", { x: p.x, y: p.y, width: R_W, height: R_H, rx: 5 }));
      [["road-id", cut(n.id, 24)], ["road-status", cut(status, 24)], ["road-title", cut(n.title, 26)],
       ["road-mark", mark], ["road-external", cut(external, 26)]].forEach(function (line, i) {
        if (line[1]) g.appendChild(el("text", line[0], { x: p.x + 7, y: p.y + R_LINES[i] }, line[1]));
      });
      if (n.campaign) {
        g.classList.add("is-button");
        g.setAttribute("role", "button");
        g.setAttribute("tabindex", "0");
        g.addEventListener("click", function () { opts.onSelect(n.campaign); });
        g.addEventListener("keydown", function (ev) {
          if (ev.key !== "Enter" && ev.key !== " ") return;
          ev.preventDefault();
          opts.onSelect(n.campaign);
        });
      }
      opts.nodes[n.id] = g;
      return g;
    }
  }

  if (typeof window !== "undefined") window.nwFlow = { renderFlow: renderFlow, renderRoadmap: renderRoadmap, duration: duration };
  else module.exports = { renderFlow: renderFlow, renderRoadmap: renderRoadmap, duration: duration };
})();
