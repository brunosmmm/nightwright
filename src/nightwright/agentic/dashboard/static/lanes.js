"use strict";
/* SPEC-0638, SPEC-0690: what the roadmap shows and where its blocks and lines go. Pure: the
   document of GET /api/roadmap in, blocks and keys out; no DOM.

   model(doc, project): the projects, and per shown project its lanes, "No dependencies" blocks,
   epic cards and ideas without a spec (SPEC-0706); `bare` are the projects with nothing but
   ideas, when all are shown. `rows` below are its blocks.

   layout(rows, ids, opts): `rows` are all blocks, `ids` the row keys of one lane. Returns
     columns: [[{key} | {gap: n}]]   n indexes `edges`: the line runs flat through that gap
     edges:   [{from, to}]           row keys; `to` needs `from` directly
   The cells of a column are ordered to cross fewer lines (SPEC-0691); `{order: false}` keeps the
   starting order: most held up, then id.
   crossings(columns, edges): how many pairs of line segments cross.
   WRAP: a graph of more columns than this wraps into bands of this many.
   chain(rows, key): the key with every row it needs and holds up, directly or not.
   holds(rows): {key: how many blocks it holds up}. */

(function () {
  var WRAP = 5, ROUNDS = 8;

  /* a block's needs are ids of blocks of its own project */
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
    var out = {};
    rows.forEach(function (r) { out[r.key] = r.holds; });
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

  /* ---- the page's model (SPEC-0690) ---- */
  var HEAT = { parked: 0, running: 1, queued: 2 };
  function cmp(a, b) { return a < b ? -1 : a > b ? 1 : 0; }
  function heat(b) { return HEAT.hasOwnProperty(b.section) ? HEAT[b.section] : 3; }
  function closable(r) { return !!(r.parts && r.parts.closable); }
  function at(project, id) { return project + "\n" + id; }
  function waits(b) { return !!(b.needs.length || b.remote_waits.length || b.other_waits.length); }

  /* a row that no map item stands for */
  function rowBlock(r, key) {
    return { key: key, project: r.project, id: r.id, kind: r.spec_status ? "spec" : "campaign",
             idea_id: "not recorded", spec_id: r.spec_status ? r.id : "not recorded",
             title: r.title || r.id, short_title: r.short_title || r.id,
             epic: r.parent ? (r.parent.project || r.project) + "/" + r.parent.id : "none", state: r.state || "none",
             started: r.started, section: r.section, row: r, needs: [], remote_waits: [], other_waits: [] };
  }

  /* an epic row of a document without `map` */
  function rowEpic(r) {
    var p = r.parts || { finished: 0, rejected: 0, total: 0 };
    return { key: r.key, project: r.project, id: r.id, title: r.title || r.id,
             short_title: r.short_title || r.id, finished: p.finished, dropped: p.rejected,
             started: Math.min((r.progress && r.progress.started) || 0, p.total - p.rejected - p.finished),
             total: p.total - p.rejected, row: r.key };
  }

  function countWords(e) {
    if (!e.total) return "No parts yet";
    return e.finished + " of " + e.total + " finished" + (e.dropped ? ", " + e.dropped + " dropped" : "");
  }

  /* `n started, m not started`, "" when nothing is left */
  function restWords(e) {
    var rest = e.total - e.finished, on = e.started || 0;
    return [on ? on + " started" : "", rest > on ? (rest - on) + " not started" : ""].filter(Boolean).join(", ");
  }

  function blocksOf(map, rows, rowAt) {
    var blocks = new Map(), named = new Set(), byRow = new Map(), made = [];
    (map ? map.items : []).forEach(function (it) {
      var b = Object.assign({}, it, { row: rowAt.get(it.row) || null });
      if (b.row) named.add(b.row.key);
      blocks.set(b.key, b);
    });
    rows.forEach(function (r) {
      if (r.kind === "epic" || named.has(r.key)) return;
      var b = rowBlock(r, blocks.has(r.key) ? "row:" + r.key : r.key);
      blocks.set(b.key, b);
      made.push(b);
    });
    var byId = new Map();
    blocks.forEach(function (b) {
      byId.set(at(b.project, b.id), b);
      if (b.row) byRow.set(at(b.project, b.row.id), b);
    });
    made.forEach(function (b) {
      b.row.needs.forEach(function (id) {
        var t = byId.get(at(b.project, id)) || byRow.get(at(b.project, id));
        if (!t) b.other_waits.push({ ref: id, why: "not on the map" });
        else if (t !== b) b.needs.push(t.id);
      });
    });
    /* who waits on a block, directly or not, over the whole document */
    var back = new Map();
    function waitsOn(b, t) {
      if (!t || t === b) return;
      if (!back.has(t.key)) back.set(t.key, []);
      back.get(t.key).push(b.key);
    }
    blocks.forEach(function (b) {
      b.needs.forEach(function (id) { waitsOn(b, byId.get(at(b.project, id))); });
      b.remote_waits.forEach(function (w) { waitsOn(b, blocks.get(w.key)); });
    });
    blocks.forEach(function (b) {
      var seen = new Set([b.key]), todo = [b.key];
      while (todo.length) {
        (back.get(todo.pop()) || []).forEach(function (k) {
          if (!seen.has(k)) { seen.add(k); todo.push(k); }
        });
      }
      seen.delete(b.key);
      b.waiters = Array.from(seen).sort(cmp);
      b.holds = seen.size;
    });
    return { blocks: blocks, byId: byId };
  }

  function projectsOf(d, blocks, epics, ideas) {
    var list = d.map ? d.projects.slice() : [], have = new Set(list.map(function (p) { return p.name; }));
    var added = new Map();
    function add(name) {
      if (have.has(name)) return null;
      if (!added.has(name)) {
        added.set(name, { name: name, slot: "none", parked: 0, running: 0, queued: 0, items: 0, ideas: 0 });
      }
      return added.get(name);
    }
    blocks.forEach(function (b) {
      var p = add(b.project);
      if (!p) return;
      p.items += 1;
      if (HEAT.hasOwnProperty(b.section)) p[b.section] += 1;
    });
    epics.forEach(function (e) { add(e.project); });
    ideas.forEach(function (i) { add(i.project); });
    var extra = Array.from(added.values()).sort(function (a, b) {
      return (d.map ? 0 : b.parked - a.parked || b.items - a.items) || cmp(a.name, b.name);
    });
    return list.concat(extra);
  }

  /* one project's lanes, its "No dependencies" blocks, its epic cards and its ideas */
  function projectView(info, m, all, epicRows, ideas) {
    var mine = Array.from(m.blocks.values()).filter(function (b) { return b.project === info.name; })
      .sort(function (a, b) { return cmp(a.key, b.key); });
    var up = new Map(), linked = new Set(), first = new Map();
    mine.forEach(function (b) { up.set(b.key, b.key); });
    function find(k) {
      while (up.get(k) !== k) { up.set(k, up.get(up.get(k))); k = up.get(k); }
      return k;
    }
    function join(a, b) { up.set(find(a), find(b)); }
    mine.forEach(function (b) {
      b.needs.forEach(function (id) {
        var t = m.byId.get(at(b.project, id));
        if (t && t !== b) { join(b.key, t.key); linked.add(b.key); linked.add(t.key); }
      });
      if (!b.own) return;
      if (first.has(b.own)) join(b.key, first.get(b.own));
      else first.set(b.own, b.key);
    });
    var groups = new Map();
    mine.forEach(function (b) {
      var g = find(b.key);
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(b);
    });
    function quiet(b) { return !linked.has(b.key) && !waits(b) && !b.holds; }
    function byHeat(a, b) { return heat(a) - heat(b) || cmp(a.key, b.key); }
    var lanes = [], alone = [], loose = [], headed = new Set();
    function lane(group, key, epics, graph) {
      var ids = group.map(function (b) { return b.key; });
      lanes.push({ key: info.name + "|" + key, epics: epics, ids: ids,
                   graph: graph ? layout(all, ids) : null, solo: graph ? [] : ids,
                   ideas: group.every(function (b) { return b.kind === "idea" && b.section === "idea"; }),
                   heat: Math.min.apply(null, group.map(heat)), first: ids.slice().sort(cmp)[0] });
    }
    groups.forEach(function (group) {
      var tied = group.some(function (b) { return linked.has(b.key); });
      if (!tied && !(group[0].own && !group.every(quiet))) {
        group.forEach(function (b) { (quiet(b) ? alone : loose).push(b); });
        return;
      }
      var count = new Map();
      group.forEach(function (b) { if (b.own) count.set(b.own, (count.get(b.own) || 0) + 1); });
      var keys = Array.from(count.keys()).sort(function (a, b) { return count.get(b) - count.get(a) || cmp(a, b); });
      keys.forEach(function (k) { headed.add(k); });
      lane(group, keys.length ? keys.slice().sort(cmp).join() : group[0].key,
           keys.map(function (k) { return m.epics.get(k); }), true);
    });
    if (loose.length) lane(loose.sort(byHeat), "loose", [], false);
    lanes.sort(function (a, b) { return a.heat - b.heat || a.ideas - b.ideas || b.ids.length - a.ids.length || cmp(a.first, b.first); });

    var cards = Array.from(m.epics.values())
      .filter(function (e) { return e.project === info.name && !headed.has(e.key); })
      .map(function (e) {
        var r = e.row, open = r ? openChildren(epicRows, r) : [], words = countWords(e);
        if (r) {
          var p = r.progress;
          var count = p.finished + " of " + p.total + " finished" +
                      (p.rejected > 0 ? ", " + p.rejected + " rejected" : "");
          if (r.parts && r.parts.total && r.parts.rejected === r.parts.total) words = "All parts rejected";
          else if (closable(r)) words = count;
          else if (open.length) {
            words = count + ". Waits for " +
                    open.map(function (c) { return c.short_title || c.id; }).join(", ") + " to close";
          } else words = !r.parts || !r.parts.total ? "No parts yet" : count;
        }
        var ready = !!r && closable(r);
        return { epic: e, words: words, ready: ready, waiting: !ready && open.length > 0 };
      })
      .sort(function (a, b) { return b.ready - a.ready || cmp(a.epic.id, b.epic.id); });
    return Object.assign({}, info, { lanes: lanes, quiet: alone.sort(byHeat).map(function (b) { return b.key; }),
                                     cards: cards,
                                     ideas: ideas.filter(function (i) { return i.project === info.name; }) });
  }

  function openChildren(epicRows, r) {
    return epicRows.filter(function (c) { return c.parent && (c.parent.project || c.project) === r.project && c.parent.id === r.id; });
  }

  /* `project` is a name, or null for all; an unknown name shows all */
  function model(d, project) {
    var rows = [];
    (function walk(list) {
      list.forEach(function (r) { rows.push(r); walk(r.children); });
    })([].concat.apply([], d.sections.map(function (s) { return s.rows; })));
    var rowAt = new Map(rows.map(function (r) { return [r.key, r]; }));
    var epicRows = rows.filter(function (r) { return r.kind === "epic"; });
    var epics = new Map();
    (d.map ? d.map.epics : epicRows.map(rowEpic)).forEach(function (e) {
      epics.set(e.key, Object.assign({}, e, { row: rowAt.get(e.row) || null }));
    });
    var m = blocksOf(d.map, rows, rowAt);
    m.epics = epics;
    m.blocks.forEach(function (b) {                 /* the known epic it belongs to */
      b.own = epics.has(b.key) ? b.key : epics.has(b.epic) ? b.epic : null;
    });
    var all = Array.from(m.blocks.values());
    var ideas = (d.map && d.ideas) || [];      /* never blocks, never counted, no wait */
    var projects = projectsOf(d, m.blocks, epics, ideas);
    var shown = projects.some(function (p) { return p.name === project; }) ? project : null;
    var views = projects.filter(function (p) { return shown === null || p.name === shown; })
      .map(function (p) { return projectView(p, m, all, epicRows, ideas); });
    function drawn(v) { return v.lanes.length || v.quiet.length || v.cards.length; }
    var bare = shown !== null ? [] : views.filter(function (v) { return !drawn(v) && v.ideas.length; });
    views = views.filter(function (v) { return drawn(v) || (shown !== null && v.ideas.length); });
    /* the first line counts what is neither an idea nor an epic */
    var work = all.filter(function (b) {
      return (shown === null || b.project === shown) && b.kind !== "idea" && !epics.has(b.key) &&
             !(b.row && b.row.kind === "epic");
    });
    var waiting = work.filter(function (b) {
      return waits(b) || !!(b.row && (b.row.cycle.length || b.row.section === "blocked"));
    }).length;
    var closing = [].concat.apply([], views.map(function (v) { return v.cards; }))
      .filter(function (c) { return c.ready; }).length;
    return { rows: rows, epicRows: epicRows, blocks: m.blocks, byId: m.byId, epics: epics,
             projects: projects, project: shown, views: views, bare: bare, waiting: waiting,
             clear: work.length - waiting, closing: closing, unmapped: !d.map };
  }

  var api = { layout: layout, crossings: crossings, chain: chain, holds: holds, WRAP: WRAP, model: model,
              countWords: countWords, restWords: restWords, openChildren: openChildren };
  if (typeof window !== "undefined") window.nwLanes = api;
  else module.exports = api;
})();
