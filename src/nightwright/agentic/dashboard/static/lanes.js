"use strict";
/* SPEC-0638: where the roadmap's blocks and lines go. Pure: rows of GET /api/roadmap in, keys
   out; no DOM.

   layout(rows, ids): `rows` are all spec rows, `ids` the row keys of one lane. Returns
     columns: [[{key} | {gap: n}]]   n indexes `edges`: the line runs flat through that gap
     edges:   [{from, to}]           row keys; `to` needs `from` directly
   chain(rows, key): the key with every row it needs and holds up, directly or not.
   holds(rows): {key: how many spec rows it holds up}. */

(function () {
  /* a row's needs are ids of rows of its own project */
  function graph(rows) {
    var at = new Map(), by = new Map(), needs = new Map();
    rows.forEach(function (r) { at.set(r.project + "\n" + r.id, r.key); by.set(r.key, r); });
    rows.forEach(function (r) {
      needs.set(r.key, r.needs.map(function (id) { return at.get(r.project + "\n" + id); })
        .filter(function (k) { return k !== undefined && k !== r.key; }));
    });
    return { by: by, needs: needs };
  }

  function holds(rows) {
    var at = new Set(rows.map(function (r) { return r.project + "\n" + r.id; })), out = {};
    rows.forEach(function (r) {
      out[r.key] = r.frees_ids.filter(function (id) { return at.has(r.project + "\n" + id); }).length;
    });
    return out;
  }

  /* Tarjan: `{key: component}`, so that each cycle is one node */
  function components(needs) {
    var index = new Map(), low = new Map(), stack = [], held = new Set(), of = new Map(), n = 0, c = 0;
    function visit(v) {
      index.set(v, n); low.set(v, n); n += 1;
      stack.push(v); held.add(v);
      needs.get(v).forEach(function (w) {
        if (!index.has(w)) { visit(w); low.set(v, Math.min(low.get(v), low.get(w))); }
        else if (held.has(w)) low.set(v, Math.min(low.get(v), index.get(w)));
      });
      if (low.get(v) !== index.get(v)) return;
      var w;
      do { w = stack.pop(); held.delete(w); of.set(w, c); } while (w !== v);
      c += 1;
    }
    needs.forEach(function (_, v) { if (!index.has(v)) visit(v); });
    return of;
  }

  function layout(rows, ids) {
    var g = graph(rows), of = components(g.needs), held = holds(rows);
    var lane = ids.filter(function (k) { return g.by.has(k); });
    var inLane = new Set(lane.map(function (k) { return of.get(k); }));
    var deps = new Map();                    /* the collapsed graph */
    g.needs.forEach(function (list, k) {
      var c = of.get(k);
      if (!deps.has(c)) deps.set(c, new Set());
      list.forEach(function (d) { if (of.get(d) !== c) deps.get(c).add(of.get(d)); });
    });
    var cols = new Map(), tops = new Map();
    function column(c) {                     /* one more than the highest lane column it reaches */
      if (!cols.has(c)) {
        var max = -1;
        deps.get(c).forEach(function (d) { max = Math.max(max, top(d)); });
        cols.set(c, max + 1);
      }
      return cols.get(c);
    }
    function top(c) {                        /* the highest lane column at or below `c` */
      if (inLane.has(c)) return column(c);
      if (!tops.has(c)) {
        var max = -1;
        deps.get(c).forEach(function (d) { max = Math.max(max, top(d)); });
        tops.set(c, max);
      }
      return tops.get(c);
    }
    var columns = [], col = new Map();
    lane.forEach(function (k) {
      var i = column(of.get(k));
      while (columns.length <= i) columns.push([]);
      columns[i].push(k);
      col.set(k, i);
    });
    var rank = new Map();
    columns.forEach(function (keys) {
      keys.sort(function (a, b) {
        var x = g.by.get(a).id, y = g.by.get(b).id;
        return held[b] - held[a] || (x < y ? -1 : x > y ? 1 : 0);
      });
      keys.forEach(function (k, i) { rank.set(k, i); });
    });

    /* is `goal` reached from `c` over lane components only */
    function reaches(c, goal, seen) {
      return Array.from(deps.get(c)).some(function (d) {
        if (!inLane.has(d) || seen.has(d)) return false;
        seen.add(d);
        return d === goal || reaches(d, goal, seen);
      });
    }
    var edges = [];
    lane.forEach(function (to) {
      var c = of.get(to), from = new Map();   /* one line per needed component, from its highest */
      g.needs.get(to).forEach(function (d) {
        var dc = of.get(d);
        if (dc === c || !col.has(d)) return;
        if (!from.has(dc) || rank.get(d) < rank.get(from.get(dc))) from.set(dc, d);
      });
      from.forEach(function (d, dc) {
        var longer = Array.from(deps.get(c)).some(function (x) {
          return x !== dc && inLane.has(x) && reaches(x, dc, new Set());
        });
        if (!longer) edges.push({ from: d, to: to });
      });
    });

    var cells = columns.map(function (keys) { return keys.map(function (k) { return { key: k }; }); });
    edges.forEach(function (e, n) {
      for (var i = col.get(e.from) + 1; i < col.get(e.to); i += 1) {
        var after = null;                     /* below the block `to` needs here, else last */
        columns[i].forEach(function (k) { if (g.needs.get(e.to).indexOf(k) >= 0) after = k; });
        var at = after === null ? cells[i].length
          : cells[i].findIndex(function (cell) { return cell.key === after; }) + 1;
        cells[i].splice(at, 0, { gap: n });
      }
    });
    return { columns: cells, edges: edges };
  }

  function chain(rows, key) {
    var g = graph(rows), back = new Map(), out = new Set([key]);
    if (!g.by.has(key)) return out;
    g.needs.forEach(function (list, k) {
      list.forEach(function (d) {
        if (!back.has(d)) back.set(d, []);
        back.get(d).push(k);
      });
    });
    [g.needs, back].forEach(function (next) {
      var seen = new Set([key]), todo = [key];
      while (todo.length) {
        (next.get(todo.pop()) || []).forEach(function (k) {
          if (!seen.has(k)) { seen.add(k); todo.push(k); out.add(k); }
        });
      }
    });
    return out;
  }

  var api = { layout: layout, chain: chain, holds: holds };
  if (typeof window !== "undefined") window.nwLanes = api;
  else module.exports = api;
})();
