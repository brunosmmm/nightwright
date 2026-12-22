"use strict";
/* SPEC-0612: renderRoadmap(doc, graph, opts) draws the queue's dependency graph as depth
   columns, from the `/api/roadmap` document alone (last section).
   SPEC-0610: one campaign's flow graph as SVG. Every node, label, edge and coordinate comes
   from the snapshot's `flow_definition`, the position from the row's `flow` overlay.
   renderFlow(doc, definition, overlay, caption, opts) reads nothing else and returns one <svg>:
   the compact view without `opts`, and with `{view: "full", selected, onSelect}` the drilldown's
   full view (SPEC-0611, laid out by SPEC-0615), whose definition and overlay come from the drilldown document.
   Elements come from createElementNS, text goes in through textContent, styling is by class
   in app.css. */

(function () {
  var SVG_NS = "http://www.w3.org/2000/svg";

  /* viewBox units. WIDTH stays at or under 270, so in a 320 px card one unit is at least one
     CSS px and the 10-unit labels are at least 10 px. */
  var WIDTH = 264;
  var LEFT = 20, RIGHT = 30;              /* outer column centres: room for the end labels */
  var NODE_Y = 14, ROW_H = 40;           /* NODE_Y leaves room for the current node's ring */
  var NODE_W = 24, NODE_H = 18, RING = 3;
  var LABEL_Y = 39, LABEL_STEP = 19;      /* even and odd columns sit on two baselines */

  /* the full view (SPEC-0615): layout.full as written, a column is x and a row is y. The svg is
     never narrower than its viewBox, so one unit is at least one CSS px and 10-unit text holds. */
  var PAD = 8, BOX_W = 100, BOX_H = 52, COL_GAP = 36, ROW_GAP = 32, LINE_H = 12;
  var FRAME_Y = 2, FRAME_PAD = 4;         /* a frame's top (the header row) and its overhang */
  var HEAD_Y = 16, MAIN_Y = 30;           /* header baseline; the main row when no lane is above */
  var LANE = 20, CORNER = 4;              /* between two lanes: room for a pill */
  var PILL_H = 14, CLEAR = 2;             /* a pill and what it keeps from everything else */
  var STACKS = [5, 8], STACK = 8;         /* SPEC-0623: the outlines' offsets and their reach */
  var LEVELS = ["", "is-repeat", "is-repeat-high"];
  var GAUGE_W = 80, GAUGE_H = 6, NEAR_CAP = 0.8;          /* SPEC-0624: a node's cost gauge */
  /* characters of a figure line that fit a box: digits are wider than words */
  var LINE_MAX = 17, LINE_MAX_WORDS = 19;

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

  /* SPEC-0622: a share of work time; some work never reads 0% */
  function percent(f) { return f > 0 && f < 0.01 ? "<1%" : Math.round(f * 100) + "%"; }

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

  /* SPEC-0615: the spine, a forward edge between main-row nodes in neighbouring columns */
  function isSpine(e, at) {
    var a = at[e.from], b = at[e.to];
    return e.kind === "forward" && !a[1] && !b[1] && b[0] - a[0] === 1;
  }

  /* SPEC-0615: an edge drawn only on demand: counted, never taken, and not the spine */
  function isOverlay(e, at, counts) {
    if (e.counted === false || counts[e.id]) return false;
    return !isSpine(e, at);
  }

  function pillWidth(count) { return 6 * String(count).length + 8; }

  /* a path as its `d` and, curves sampled, the points the pills keep clear of */
  function pen(x, y) {
    var d = "M" + x + " " + y, pts = [[x, y]];
    return {
      pts: pts,
      line: function (lx, ly) { d += " L" + lx + " " + ly; pts.push([lx, ly]); },
      curve: function (qx, qy, ex, ey) {
        var from = pts[pts.length - 1];
        d += " Q" + qx + " " + qy + " " + ex + " " + ey;
        for (var i = 1; i <= 32; i += 1) {
          var t = i / 32, u = 1 - t;
          pts.push([u * u * from[0] + 2 * u * t * qx + t * t * ex,
                    u * u * from[1] + 2 * u * t * qy + t * t * ey]);
        }
      },
      d: function () { return d; }
    };
  }

  /* axis-parallel segments through `p`, with rounded corners */
  function cornered(p) {
    var path = pen(p[0][0], p[0][1]);
    function toward(a, b) {
      var len = Math.abs(b[0] - a[0]) + Math.abs(b[1] - a[1]), r = Math.min(CORNER, len / 2) / (len || 1);
      return [a[0] + (b[0] - a[0]) * r, a[1] + (b[1] - a[1]) * r];
    }
    for (var i = 1; i < p.length - 1; i += 1) {
      var into = toward(p[i], p[i - 1]), out = toward(p[i], p[i + 1]);
      path.line(into[0], into[1]);
      path.curve(p[i][0], p[i][1], out[0], out[1]);
    }
    path.line(p[p.length - 1][0], p[p.length - 1][1]);
    return path;
  }

  /* the arrowhead's three corners, its tip at `end` */
  function head(end, dir) {
    var x = end[0], y = end[1];
    var dx = dir === "right" ? 1 : dir === "left" ? -1 : 0;
    var dy = dir === "down" ? 1 : dir === "up" ? -1 : 0;
    var bx = x - 5 * dx, by = y - 5 * dy;
    return [[x, y], [bx - 3 * dy, by - 3 * dx], [bx + 3 * dy, by + 3 * dx]];
  }

  function heading(a, b) {
    if (Math.abs(b[0] - a[0]) > Math.abs(b[1] - a[1])) return b[0] > a[0] ? "right" : "left";
    return b[1] > a[1] ? "down" : "up";
  }

  /* does the segment enter the rectangle {x0, y0, x1, y1}? Touching its border does not count. */
  function enters(p, q, r) {
    var lo = 0, hi = 1, e = 0.01;
    var d = [q[0] - p[0], q[1] - p[1]], min = [r.x0 + e, r.y0 + e], max = [r.x1 - e, r.y1 - e];
    for (var k = 0; k < 2; k += 1) {
      if (!d[k]) {
        if (p[k] <= min[k] || p[k] >= max[k]) return false;
        continue;
      }
      var t = (min[k] - p[k]) / d[k], u = (max[k] - p[k]) / d[k];
      lo = Math.max(lo, Math.min(t, u));
      hi = Math.min(hi, Math.max(t, u));
      if (lo >= hi) return false;
    }
    return true;
  }

  function grown(r, by) { return { x0: r.x0 - by, y0: r.y0 - by, x1: r.x1 + by, y1: r.y1 + by }; }

  function overlap(a, b) {
    return a.x0 < b.x1 - 0.01 && b.x0 < a.x1 - 0.01 && a.y0 < b.y1 - 0.01 && b.y0 < a.y1 - 0.01;
  }

  /* the centre of a pill `w` wide beside the path `pts`: as close to it and to its middle as
     `free` allows */
  function beside(pts, w, free) {
    var legs = [], total = 0;
    for (var i = 1; i < pts.length; i += 1) {
      var dx = pts[i][0] - pts[i - 1][0], dy = pts[i][1] - pts[i - 1][1];
      var len = Math.sqrt(dx * dx + dy * dy);
      if (!len) continue;
      legs.push({ from: pts[i - 1], at: total, len: len, tx: dx / len, ty: dy / len });
      total += len;
    }
    var extras = [0, 1, 3, 6, 10, 16, 24], first = null;
    for (var k = 0; k < extras.length; k += 1) {
      for (var step = 0; step * 3 <= total / 2; step += 1) {
        var marks = step ? [total / 2 + step * 3, total / 2 - step * 3] : [total / 2];
        for (var m = 0; m < marks.length; m += 1) {
          var s = marks[m];
          var leg = legs.filter(function (l) { return s <= l.at + l.len; })[0] || legs[legs.length - 1];
          var px = leg.from[0] + leg.tx * (s - leg.at), py = leg.from[1] + leg.ty * (s - leg.at);
          var nx = leg.ty, ny = -leg.tx;                       /* one side of the path */
          if (ny > 0 || (!ny && nx < 0)) { nx = -nx; ny = -ny; }          /* above, else right */
          for (var side = 1; side >= -1; side -= 2) {
            var off = Math.abs(nx) * w / 2 + Math.abs(ny) * PILL_H / 2 + CLEAR + extras[k];
            var spot = [Math.round((px + side * nx * off) * 10) / 10,
                        Math.round((py + side * ny * off) * 10) / 10];
            if (!first) first = spot;
            if (free({ x0: spot[0] - w / 2, y0: spot[1] - PILL_H / 2,
                       x1: spot[0] + w / 2, y1: spot[1] + PILL_H / 2 })) return spot;
          }
        }
      }
    }
    return first;
  }

  function renderFull(doc, definition, overlay, caption, opts) {
    var el = maker(doc);
    var at = definition.layout.full;
    var badge = overlay.badge || null;
    var counts = overlay.edges || {};
    /* SPEC-0623: `opts.repeat` ({nodes, edges}, the drilldown's) marks what was repeated */
    var repeat = opts.repeat || { nodes: {}, edges: {} };
    function drop(id) { return repeat.nodes[id] ? STACK : 0; }
    function shownCount(id) { return repeat.edges[id] ? repeat.edges[id].text : counts[id]; }
    function levelClass(id) { return repeat.edges[id] ? " " + LEVELS[repeat.edges[id].level] : ""; }
    var groups = definition.groups || [];
    var ids = definition.nodes.map(function (n) { return n.id; });
    var lastCol = Math.max.apply(Math, ids.map(function (id) { return at[id][0]; }));
    var lastRow = Math.max.apply(Math, ids.map(function (id) { return at[id][1]; }));
    var gap = definition.edges.reduce(function (g, e) {
      return e.counted !== false && counts[e.id] ? Math.max(g, pillWidth(shownCount(e.id)) + 12) : g;
    }, COL_GAP);
    var width = 2 * PAD + (lastCol + 1) * BOX_W + lastCol * gap;
    /* SPEC-0613: the lines of `opts.edgeLabels` ({edge id: [lines]}) go under their source node */
    var labels = opts.edgeLabels || {};
    /* SPEC-0622: `opts.time` ({tint, share, top, slow}, the drilldown's) tags the node with the
       most work, adds its share and slow lines and tints it; without it the longest is tagged */
    var time = opts.time || null;
    var tagged = time ? time.top : overlay.dominant, tag = time ? "most work" : "most time";
    /* SPEC-0624: `opts.cost` ({frac, top}, the drilldown's) adds a gauge of the share of a run's
       cap and tags the node with the most cost */
    var cost = opts.cost || { frac: {}, top: null };
    function costLines(id) {
      var f = cost.frac[id];
      if (f === undefined) return { lines: [], words: [], near: false };
      var near = f >= NEAR_CAP, share = percent(f);
      return { lines: [(near ? "\u25b2 " : "") + share + " of cap", ""],     /* "": the gauge's slot */
               words: ["highest run " + share.replace("%", " percent") + " of its cap"]
                 .concat(near ? ["near cap"] : []),
               near: near, frac: f };
    }
    function tags(id) {
      return (tagged === id ? [tag] : []).concat(cost.top === id ? ["most cost"] : []);
    }
    function timeLines(id) {
      var out = { lines: [], words: [] };
      if (!time) return out;
      if (time.share[id]) {
        out.lines.push(percent(time.share[id]) + " of work");
        out.words.push(out.lines[0]);
      }
      var slow = time.slow[id];
      if (slow) {
        out.lines.push("\u23f1 median " + duration(slow.median_s));
        out.words.push("slow: typical run " + durationWords(slow.own_s) +
                       ", project median " + durationWords(slow.median_s));
      }
      return out;
    }
    /* SPEC-0625: a node's figures and its further mark; on a node with no visit and no run the
       unreached or no-data line takes the place of "none recorded" */
    function marked(n, row) {
      var mark = opts.status && opts.status.nodes[n.id];
      var out = { fig: figures(n, row), cls: "", lines: [], words: [] };
      if (!mark) return out;
      var lines = mark.lines, words = mark.words;
      if (!row.visits && !row.runs && /is-unreached|is-nodata/.test(mark.cls)) {
        out.fig = { lines: lines.slice(0, 1), words: words.slice(0, 1) };
        lines = lines.slice(1);
        words = words.slice(1);
      }
      out.cls = mark.cls;
      out.lines = lines;
      out.words = words;
      return out;
    }
    /* a box grows, all alike, when a long figure line was split (SPEC-0614) */
    var boxH = definition.nodes.reduce(function (h, n) {
      var row = (overlay.nodes || {})[n.id] || { visits: 0, runs: 0 };
      var own = marked(n, row);
      var count = 1 + own.fig.lines.length + own.lines.length + costLines(n.id).lines.length +
        timeLines(n.id).lines.length + tags(n.id).length;
      return Math.max(h, count * LINE_H + 4);
    }, BOX_H);
    var weights = opts.edgeWeights || {};    /* SPEC-0614: {edge id: 1..4} */

    /* is there a box in this node's column further down (`way` 1) or further up (-1)? */
    function blocked(id, way) {
      return ids.some(function (o) { return at[o][0] === at[id][0] && (at[o][1] - at[id][1]) * way > 0; });
    }

    /* each edge's shape, from where its ends are */
    var routes = definition.edges.map(function (e) {
      var ca = at[e.from][0], cb = at[e.to][0], ra = at[e.from][1], rb = at[e.to][1], shape;
      if (ca === cb) shape = "column";
      else if (!ra && !rb) shape = cb - ca === 1 ? "next" : cb < ca ? "above" : "below";
      else shape = ra !== rb && Math.abs(cb - ca) === 1 ? "curve" : "below";
      return { edge: e, shape: shape, span: Math.abs(cb - ca) };
    });
    function lanesOf(shape) {                            /* shorter spans nearer the nodes */
      return routes.filter(function (r) { return r.shape === shape; })
        .sort(function (p, q) { return p.span - q.span; });
    }
    var above = lanesOf("above"), below = lanesOf("below");

    var tops = [MAIN_Y + above.length * LANE];
    for (var row = 0; row < lastRow; row += 1) {
      var room = definition.edges.reduce(function (h, e) {
        return labels[e.id] && at[e.from][1] === row && blocked(e.from, 1)
          ? Math.max(h, labels[e.id].length * LINE_H + 4 + drop(e.from)) : h;
      }, ROW_GAP);
      tops.push(tops[row] + boxH + room);
    }
    /* a frame reaches further right and down when there are outlines to hold */
    var overhang = Object.keys(repeat.nodes).length ? STACK + FRAME_PAD : FRAME_PAD;
    var frameBottom = tops[lastRow] + boxH + overhang;

    function left(id) { return PAD + at[id][0] * (BOX_W + gap); }
    function right(id) { return left(id) + BOX_W; }
    function cx(id) { return left(id) + BOX_W / 2; }
    function top(id) { return tops[at[id][1]]; }
    function cy(id) { return top(id) + boxH / 2; }

    var height = definition.edges.reduce(function (h, e) {
      return labels[e.id]
        ? Math.max(h, top(e.from) + boxH + labels[e.id].length * LINE_H + 7 + drop(e.from)) : h;
    }, frameBottom + below.length * LANE + 12);

    function rect(cls, x, ry, w, h, grow, r) {
      return el("rect", cls, { x: x - grow, y: ry - grow, width: w + 2 * grow,
                               height: h + 2 * grow, rx: r + grow });
    }

    var svg = el("svg", "flow-graph", { viewBox: "0 0 " + width + " " + height, width: "100%",
                                        role: "group", "aria-label": caption });
    if (badge && badge.kind === "abandoned") svg.classList.add("is-dim");

    /* the position: a leaf, else the frame of the group the campaign is in */
    var leaf = overlay.current_leaf || (badge && badge.leaf) || null;
    var group = leaf ? null : overlay.current || (badge && badge.node) || null;
    var markX = leaf && ids.indexOf(leaf) >= 0 ? cx(leaf) : null;
    var frames = [], solid = [];             /* the borders and the words the pills keep off */

    function title(cls, x, anchorStart, text) {
      var w = 7.5 * String(text).length, x0 = anchorStart ? x : x - w / 2;
      solid.push({ x0: x0, y0: FRAME_Y + 3, x1: x0 + w, y1: HEAD_Y + 4 });
      return el("text", cls, { x: x, y: HEAD_Y }, text);
    }

    groups.forEach(function (g) {
      var cols = g.members.map(function (m) { return at[m][0]; });
      var c0 = Math.min.apply(Math, cols), c1 = Math.max.apply(Math, cols);
      var x = PAD + c0 * (BOX_W + gap) - FRAME_PAD;
      var w = (c1 - c0) * (BOX_W + gap) + BOX_W + FRAME_PAD + overhang;
      var h = frameBottom - FRAME_Y;
      var m = g.id === group ? markOf(overlay) : null;
      var node = el("g", "flow-group" + (m ? " " + m.cls : ""));
      node.appendChild(rect("flow-frame", x, FRAME_Y, w, h, 0, 6));
      if (m && overlay.current) node.appendChild(rect("flow-ring", x, FRAME_Y, w, h, 3, 6));
      if (m && m.marker) {
        node.appendChild(el("text", "flow-marker", { x: x + w - 9, y: HEAD_Y }, m.marker));
        solid.push({ x0: x + w - 15, y0: FRAME_Y + 3, x1: x + w - 3, y1: HEAD_Y + 4 });
      }
      node.appendChild(title("flow-head flow-frame-label", x + 6, true, g.label));
      if (m) markX = x + w / 2;
      frames.push([[x, FRAME_Y], [x + w, FRAME_Y], [x + w, FRAME_Y + h], [x, FRAME_Y + h], [x, FRAME_Y]]);
      svg.appendChild(node);
    });
    definition.nodes.forEach(function (n) {
      if (groups.some(function (g) { return g.members.indexOf(n.id) >= 0; })) return;
      svg.appendChild(title("flow-head", cx(n.id), false, n.label));
    });
    if (markX !== null) svg.setAttribute("data-mark-x", markX);

    var shown = [];                          /* the overlay edges: their ends and elements */
    var held = { hover: null, focus: null };
    function show() {
      shown.forEach(function (o) {
        var on = o.ends.some(function (id) {
          return id === opts.selected || id === held.hover || id === held.focus;
        });
        o.parts.forEach(function (p) { p.classList.toggle("is-shown", on); });
      });
    }

    drawEdges();

    definition.nodes.forEach(function (n) {
      var figRow = (overlay.nodes || {})[n.id] || { visits: 0, runs: 0 };
      var own = marked(n, figRow), fig = own.fig;
      var dominant = tagged === n.id;
      var more = timeLines(n.id), spend = costLines(n.id), mine = tags(n.id);
      var tint = time && time.tint[n.id], slow = !!(time && time.slow[n.id]);
      var selected = opts.selected === n.id;
      var m = n.id === leaf ? markOf(overlay) : null;
      var empty = !opts.status && !figRow.visits && !figRow.runs && !selected && !m;
      var status = own.cls.split(" ").filter(function (c) {   /* never fade a selected or marked node */
        return c && !((selected || m) && (c === "is-unreached" || c === "is-nodata"));
      });
      var level = repeat.nodes[n.id];
      var again = level ? [level === 2 ? "heavily repeated" : "repeated"] : [];
      var words = [n.label].concat(fig.words, own.words, again, more.words, spend.words, mine);
      var g = el("g", "flow-node" + (m ? " " + m.cls : "") + (dominant ? " is-dominant" : "") +
                      (tint ? " is-t" + tint : "") + (slow ? " is-slow" : "") +
                      (selected ? " is-selected" : "") + (empty ? " is-empty" : "") +
                      (level ? " " + LEVELS[level] : "") + (spend.near ? " is-near-cap" : "") +
                      (cost.top === n.id ? " is-costliest" : "") +
                      (status.length ? " " + status.join(" ") : ""),
                 { tabindex: "0", role: "button", "aria-pressed": selected ? "true" : "false",
                   "aria-label": words.join(", "), "data-node": n.id });
      STACKS.slice(0, level || 0).forEach(function (off) {        /* behind the opaque box */
        g.appendChild(rect("flow-stack", left(n.id) + off, top(n.id) + off, BOX_W, boxH, 0, 6));
      });
      g.appendChild(rect("flow-box", left(n.id), top(n.id), BOX_W, boxH, 0, 6));
      if (m && overlay.current) g.appendChild(rect("flow-ring", left(n.id), top(n.id), BOX_W, boxH, 3, 6));
      if (selected) g.appendChild(rect("flow-inner", left(n.id), top(n.id), BOX_W, boxH, -3, 6));
      if (m && m.marker) g.appendChild(el("text", "flow-marker", { x: right(n.id) - 9, y: top(n.id) + 13 }, m.marker));
      if (slow) g.appendChild(el("text", "flow-clock", { x: left(n.id) + 9, y: top(n.id) + 13 }, "\u23f1"));
      var lines = [n.label].concat(fig.lines, spend.lines, more.lines, own.lines, mine);
      var first = cy(n.id) - (lines.length - 1) * LINE_H / 2 + 3.5;
      var tagsFrom = lines.length - mine.length - own.lines.length;
      var slot = spend.lines.length ? fig.lines.length + 2 : -1;          /* under `NN% of cap` */
      lines.forEach(function (text, i) {
        var y = first + i * LINE_H;
        if (i === slot) {
          var x = cx(n.id) - GAUGE_W / 2, gy = y - 7;
          g.appendChild(el("rect", "flow-gauge-track", { x: x, y: gy, width: GAUGE_W, height: GAUGE_H }));
          g.appendChild(el("rect", "flow-gauge",
                           { x: x, y: gy, width: Math.min(spend.frac, 1) * GAUGE_W, height: GAUGE_H }));
          return;
        }
        var cls = i ? "flow-fig" + (i >= tagsFrom ? " flow-tag" : "") +
                      (i >= tagsFrom && text.indexOf("R\u00d7") === 0 ? " flow-rbadge" : "") : "flow-label";
        g.appendChild(el("text", cls, { x: cx(n.id), y: y }, text));
      });
      g.addEventListener("click", function () { opts.onSelect(n.id); });
      g.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();                               /* Space would scroll the page */
        opts.onSelect(n.id);
      });
      [["mouseenter", "hover", n.id], ["mouseleave", "hover", null],
       ["focus", "focus", n.id], ["blur", "focus", null]].forEach(function (on) {
        g.addEventListener(on[0], function () {
          held[on[1]] = on[2];
          show();
        });
      });
      if (opts.nodes) opts.nodes[n.id] = g;
      svg.appendChild(g);
    });
    return svg;

    /* Edges by shape: neighbours get a straight line or one short curve; an edge that goes back
       along the main row runs in a lane above it, every other long one in a lane below the side
       row. No path enters a box. */
    function drawEdges() {
      var ports = {};                      /* "top|bottom node": the ends on that border */
      function port(id, side, other, depth) {
        var end = { way: at[other][0] < at[id][0] ? -1 : 1, depth: depth, x: cx(id) };
        (ports[side + " " + id] = ports[side + " " + id] || []).push(end);
        return end;
      }
      function laneEnds(list, way) {
        var side = way < 0 ? "top" : "bottom";
        list.forEach(function (r, k) {
          var a = r.edge.from, b = r.edge.to;
          r.y = way < 0 ? tops[0] - (k + 1) * LANE : frameBottom + (k + 1) * LANE;
          r.ends = [[a, b], [b, a]].map(function (p) {
            return blocked(p[0], way) ? null : port(p[0], side, p[1], k);
          });
          r.way = way;
        });
      }
      laneEnds(above, -1);
      laneEnds(below, 1);
      routes.forEach(function (r) {
        if (r.shape !== "curve") return;
        var down = at[r.edge.from][1] > at[r.edge.to][1];
        r.lower = down ? r.edge.from : r.edge.to;
        r.upper = down ? r.edge.to : r.edge.from;
        r.port = port(r.upper, "bottom", r.lower, -1);
      });
      /* ends going left sit on the left; on each side the deeper lane is further in, so that no
         lane crosses another one's leg at the same box */
      Object.keys(ports).forEach(function (key) {
        var id = key.slice(key.indexOf(" ") + 1);
        ports[key].sort(function (p, q) {
          return p.way - q.way || (p.depth - q.depth) * -p.way;
        }).forEach(function (end, i, all) {
          end.x = Math.round(left(id) + BOX_W * (i + 1) / (all.length + 1));
        });
      });

      routes.forEach(function (r) {
        var e = r.edge, a = e.from, b = e.to, path;
        if (r.shape === "next") {
          path = pen(right(a), cy(a));
          path.line(left(b), cy(b));
        } else if (r.shape === "column") {
          var both = definition.edges.some(function (o) { return o.from === b && o.to === a; });
          var x = cx(a) + (both ? (e.kind === "loop" ? 10 : -10) : 0);
          var down = at[b][1] > at[a][1];
          path = pen(x, down ? top(a) + boxH : top(a));
          path.line(x, down ? top(b) : top(b) + boxH);
        } else if (r.shape === "curve") {
          var sx = at[r.upper][0] < at[r.lower][0] ? left(r.lower) : right(r.lower);
          var px = r.port.x, sy = cy(r.lower), uy = top(r.upper) + boxH;
          if (r.lower === a) {
            path = pen(sx, sy);
            path.curve(px, sy, px, uy);
          } else {
            path = pen(px, uy);
            path.curve(px, sy, sx, sy);
          }
        } else {
          var legs = [[a, b], [b, a]].map(function (p, i) {
            var id = p[0], end = r.ends[i];
            if (end) return [[end.x, r.way < 0 ? top(id) : top(id) + boxH], [end.x, r.y]];
            /* a box is in the way: leave sideways, run along the column gap */
            var way = at[p[1]][0] < at[id][0] ? -1 : 1;
            var bx = way < 0 ? left(id) : right(id), by = cy(id) + 12 * r.way, vx = bx + way * gap / 2;
            return [[bx, by], [vx, by], [vx, r.y]];
          });
          path = cornered(legs[0].concat(legs[1].reverse()));
        }
        var n = path.pts.length;
        r.path = path;
        r.arrow = head(path.pts[n - 1], heading(path.pts[n - 2], path.pts[n - 1]));
      });

      var texts = [];
      definition.edges.forEach(function (e) {
        (labels[e.id] || []).forEach(function (text, i) {
          var base = top(e.from) + boxH + drop(e.from) + 11 + i * LINE_H, half = 3 * String(text).length;
          texts.push(el("text", "flow-edge-label", { x: cx(e.from), y: base, "data-edge": e.id }, text));
          solid.push({ x0: cx(e.from) - half, y0: base - 8, x1: cx(e.from) + half, y1: base + 3 });
        });
      });

      /* every line a pill keeps off, hidden edges' too, so that showing one moves nothing */
      var strokes = frames.slice();
      routes.forEach(function (r) { strokes.push(r.path.pts, r.arrow.concat([r.arrow[0]])); });
      var boxes = ids.map(function (id) {
        return { x0: left(id), y0: top(id), x1: right(id) + drop(id), y1: top(id) + boxH + drop(id) };
      });
      function free(pill) {
        var near = grown(pill, CLEAR);
        if (near.x0 < 0 || near.y0 < 0 || near.x1 > width || near.y1 > height) return false;
        if (boxes.some(function (b) { return overlap(near, grown(b, CLEAR)); })) return false;
        if (solid.some(function (b) { return overlap(near, b); })) return false;
        return !strokes.some(function (pts) {
          return pts.some(function (p, i) { return i > 0 && enters(pts[i - 1], p, near); });
        });
      }
      function length(r) {
        return r.path.pts.reduce(function (s, p, i, all) {
          return i ? s + Math.abs(p[0] - all[i - 1][0]) + Math.abs(p[1] - all[i - 1][1]) : 0;
        }, 0);
      }
      var taken = routes.filter(function (r) { return r.edge.counted !== false && counts[r.edge.id]; });
      taken.slice().sort(function (p, q) { return length(p) - length(q); }).forEach(function (r) {
        var w = pillWidth(shownCount(r.edge.id));
        r.pill = beside(r.path.pts, w, free);
        solid.push({ x0: r.pill[0] - w / 2, y0: r.pill[1] - PILL_H / 2,
                     x1: r.pill[0] + w / 2, y1: r.pill[1] + PILL_H / 2 });
      });

      routes.forEach(function (r) {
        var e = r.edge;
        var count = e.counted === false ? 0 : counts[e.id];
        var cls = e.counted === false ? "is-internal" : count ? "is-taken" : "is-untaken";
        if (count && weights[e.id]) cls += " is-w" + weights[e.id];
        var hidden = isOverlay(e, at, counts) ? " is-overlay" : "";
        var line = el("path", "flow-edge " + cls + hidden + levelClass(e.id), { d: r.path.d() });
        var tip = el("path", "flow-arrow" + (count ? "" : " is-faint") + hidden + levelClass(e.id),
                     { d: "M" + r.arrow[0].join(" ") + " L" + r.arrow[1].join(" ") + " L" + r.arrow[2].join(" ") + " Z" });
        if (hidden) shown.push({ ends: [e.from, e.to], parts: [line, tip] });
        svg.appendChild(line);
        svg.appendChild(tip);
      });
      texts.forEach(function (t) { svg.appendChild(t); });             /* above every line */
      taken.forEach(function (r) {
        var text = shownCount(r.edge.id), w = pillWidth(text), level = levelClass(r.edge.id);
        svg.appendChild(el("rect", "flow-pill" + level, { x: r.pill[0] - w / 2, y: r.pill[1] - PILL_H / 2,
                                                  width: w, height: PILL_H, rx: PILL_H / 2 }));
        svg.appendChild(el("text", "flow-count" + level, { x: r.pill[0], y: r.pill[1] + 3.5 }, text));
      });
      show();
    }
  }

  function renderFlow(doc, definition, overlay, caption, opts) {
    if (opts && opts.view === "full") return renderFull(doc, definition, overlay, caption, opts);
    var at = definition.layout.compact;
    var badge = overlay.badge || null;
    var marked = overlay.current || (badge && badge.node) || null;
    var cols = definition.nodes.map(function (n) { return at[n.id][0]; });
    var step = (WIDTH - LEFT - RIGHT) / (Math.max.apply(Math, cols) || 1);
    var rows = definition.nodes.map(function (n) { return at[n.id][1]; });
    var height = LABEL_Y + LABEL_STEP + 6 + Math.max.apply(Math, rows) * ROW_H;
    var el = maker(doc);

    function x(id) { return Math.round(LEFT + at[id][0] * step); }
    function y(id) { return NODE_Y + at[id][1] * ROW_H; }

    function box(cls, cx, cy, grow) {
      return el("rect", cls, { x: cx - NODE_W / 2 - grow, y: cy - NODE_H / 2 - grow,
                               width: NODE_W + 2 * grow, height: NODE_H + 2 * grow, rx: 4 + grow });
    }

    var svg = el("svg", "flow-graph", { viewBox: "0 0 " + WIDTH + " " + height, width: "100%",
                                        role: "img", "aria-label": caption });
    if (badge && badge.kind === "abandoned") svg.classList.add("is-dim");
    var counts = overlay.edges || {};
    definition.edges.forEach(function (e) {              /* SPEC-0616: a card draws the spine */
      if (!isSpine(e, at)) return;
      var taken = counts[e.id] ? "is-taken" : "is-untaken";
      var d = "M" + (x(e.from) + NODE_W / 2) + " " + y(e.from) + " L" + (x(e.to) - NODE_W / 2) + " " + y(e.to);
      svg.appendChild(el("path", "flow-edge " + taken, { d: d }));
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
