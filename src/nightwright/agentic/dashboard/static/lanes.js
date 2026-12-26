"use strict";
/* SPEC-0638: where the roadmap's blocks and lines go. Pure: rows of GET /api/roadmap in, keys
   out; no DOM.

   layout(rows, ids, opts): `rows` are all spec rows, `ids` the row keys of one lane. Returns
     columns: [[{key} | {gap: n}]]   n indexes `edges`: the line runs flat through that gap
     edges:   [{from, to}]           row keys; `to` needs `from` directly
   The cells of a column are ordered to cross fewer lines (SPEC-0691); `{order: false}` keeps the
   starting order: most held up, then id.
   crossings(columns, edges): how many pairs of line segments cross.
   WRAP: a graph of more columns than this wraps into bands of this many.
   chain(rows, key): the key with every row it needs and holds up, directly or not.
   holds(rows): {key: how many spec rows it holds up}. */

(function () {
  var WRAP = 5, ROUNDS = 8;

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

  /* SPEC-0691: each cell's neighbours in the column before (`up`) and after (`down`); a line is
     a run of segments from its block through its gaps to its block */
  function neighbours(columns, edges) {
    var up = new Map(), down = new Map(), at = new Map(), gaps = edges.map(function () { return []; });
    columns.forEach(function (cells) {
      cells.forEach(function (cell) {
        up.set(cell, []);
        down.set(cell, []);
        if (cell.key) at.set(cell.key, cell); else gaps[cell.gap].push(cell);
      });
    });
    edges.forEach(function (e, n) {
      var line = [at.get(e.from)].concat(gaps[n], [at.get(e.to)]);
      for (var i = 1; i < line.length; i += 1) {
        down.get(line[i - 1]).push(line[i]);
        up.get(line[i]).push(line[i - 1]);
      }
    });
    return { up: up, down: down };
  }

  function positions(columns) {
    var pos = new Map();
    columns.forEach(function (cells) { cells.forEach(function (cell, i) { pos.set(cell, i); }); });
    return pos;
  }

  /* segments cross when their ends are in opposite order; a shared end is no crossing */
  function count(columns, down) {
    var pos = positions(columns), total = 0;
    columns.forEach(function (cells) {
      var segments = [];
      cells.forEach(function (cell, i) {
        down.get(cell).forEach(function (other) {
          var j = pos.get(other);
          segments.forEach(function (s) { if ((i - s[0]) * (j - s[1]) < 0) total += 1; });
          segments.push([i, j]);
        });
      });
    });
    return total;
  }

  function crossings(columns, edges) { return count(columns, neighbours(columns, edges).down); }

  /* swaps neighbouring cells of a column while that removes crossings, judged by the segments
     of the two cells alone */
  function swaps(columns, near) {
    var pos = positions(columns), moved = true;
    function pair(a, b) {                     /* their crossings with `a` above `b` */
      var n = 0;
      [near.up, near.down].forEach(function (side) {
        side.get(a).forEach(function (x) {
          side.get(b).forEach(function (y) { if (pos.get(x) > pos.get(y)) n += 1; });
        });
      });
      return n;
    }
    function pass(cells) {
      for (var i = 1; i < cells.length; i += 1) {
        var a = cells[i - 1], b = cells[i];
        if (pair(b, a) < pair(a, b)) {
          cells[i - 1] = b;
          cells[i] = a;
          pos.set(b, i - 1);
          pos.set(a, i);
          moved = true;
        }
      }
    }
    while (moved) {
      moved = false;
      columns.forEach(pass);
    }
  }

  /* sorts a column by the mean position of each cell's neighbours on one side; a cell with none
     stays where it is */
  function sortByMean(cells, side, pos) {
    function linked(cell) { return side.get(cell).length > 0; }
    function mean(cell) {
      var list = side.get(cell);
      return list.reduce(function (sum, x) { return sum + pos.get(x); }, 0) / list.length;
    }
    var sorted = cells.filter(linked).sort(function (a, b) { return mean(a) - mean(b); }), n = 0;
    cells.forEach(function (cell, i) { if (linked(cell)) { cells[i] = sorted[n]; n += 1; } });
    cells.forEach(function (cell, i) { pos.set(cell, i); });
  }

  /* the second start: each connected component walked depth first from a far end, neighbours
     with fewer segments first, and every column in the order of the visits */
  function walk(columns, near) {
    var visit = new Map();
    function next(v) { return near.up.get(v).concat(near.down.get(v)); }
    function deep(v) {
      visit.set(v, visit.size);
      next(v).sort(function (a, b) { return next(a).length - next(b).length; })
        .forEach(function (w) { if (!visit.has(w)) deep(w); });
    }
    columns.forEach(function (cells) {
      cells.forEach(function (first) {
        if (visit.has(first)) return;
        var found = [first], seen = new Set(found);     /* breadth first: the last is farthest */
        for (var i = 0; i < found.length; i += 1) {
          next(found[i]).forEach(function (w) { if (!seen.has(w)) { seen.add(w); found.push(w); } });
        }
        deep(found[found.length - 1]);
      });
    });
    return columns.map(function (cells) {
      return cells.slice().sort(function (a, b) { return visit.get(a) - visit.get(b); });
    });
  }

  /* `columns` unless another order has strictly fewer crossings */
  function reorder(columns, edges) {
    var near = neighbours(columns, edges), best = columns, least = count(columns, near.down);
    if (!least) return best;
    function copy(cols) { return cols.map(function (cells) { return cells.slice(); }); }
    function improve(trial) {
      swaps(trial, near);
      var n = count(trial, near.down);
      if (n < least) { least = n; best = copy(trial); }
    }
    function sweep(trial, side, order) {
      var pos = positions(trial);
      order.forEach(function (i) { sortByMean(trial[i], side, pos); });
      improve(trial);
    }
    var right = columns.map(function (_, i) { return i; }).slice(1);
    var left = columns.map(function (_, i) { return i; }).slice(0, -1).reverse();
    [copy(columns), walk(columns, near)].forEach(function (trial) {
      improve(trial);
      for (var round = 0; least && round < ROUNDS; round += 1) {
        sweep(trial, near.up, right);
        sweep(trial, near.down, left);
      }
    });
    return best;
  }

  function layout(rows, ids, opts) {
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
    if (!opts || opts.order !== false) cells = reorder(cells, edges);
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

  var api = { layout: layout, crossings: crossings, chain: chain, holds: holds, WRAP: WRAP };
  if (typeof window !== "undefined") window.nwLanes = api;
  else module.exports = api;
})();
