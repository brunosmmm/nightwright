"use strict";
/* SPEC-0610: one campaign's flow graph as SVG. Every node, label, edge and coordinate comes
   from the snapshot's `flow_definition`, the position from the row's `flow` overlay.
   renderFlow(doc, definition, overlay, caption) reads nothing else and returns one <svg>.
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

  function renderFlow(doc, definition, overlay, caption) {
    var at = definition.layout.compact;
    var badge = overlay.badge || null;
    var marked = overlay.current || (badge && badge.node) || null;
    var cols = definition.nodes.map(function (n) { return at[n.id][0]; });
    var step = (WIDTH - LEFT - RIGHT) / (Math.max.apply(Math, cols) || 1);
    var loops = definition.edges.filter(function (e) { return e.kind === "loop"; });
    var height = UNDER_Y + Math.max(0, loops.length - 1) * UNDER_STEP + 4;

    function el(tag, cls, attrs, text) {
      var e = doc.createElementNS(SVG_NS, tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
      if (text !== undefined) e.textContent = String(text);
      return e;
    }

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

    /* the marked node: its classes and the marker drawn on it; the shape follows the class */
    function mark() {
      if (overlay.current) return { cls: "is-current", marker: null };
      if (badge.kind === "parked") {
        var human = badge.owner === "human";
        return { cls: "is-parked " + (human ? "owner-human" : "owner-conductor"),
                 marker: human ? "!" : "C" };
      }
      if (badge.kind === "waiting") return { cls: "is-waiting", marker: "\u2026" };
      return { cls: "is-abandoned", marker: "\u00d7" };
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
      var m = n.id === marked ? mark() : null;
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

  if (typeof window !== "undefined") window.nwFlow = { renderFlow: renderFlow };
  else module.exports = { renderFlow: renderFlow };
})();
