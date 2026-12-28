"use strict";
/* SPEC-0796: the pictures of a spec or idea (its `nw-picture` block, SPEC-0787), to the mockup in
   docs/design/spec-pictures. The top holds the rules, pure: the stamp of a stage and where the
   boxes go. createPictures draws: boxes are HTML on a grid, so text wraps and can be selected, and
   the arrows are drawn over it after measuring. Author text becomes text nodes only.
   SPEC-0815: in a box and on an arrow, text in backticks is a code span. */

(function () {
  var NSV = "http://www.w3.org/2000/svg", WIDE = 4;
  var STEP = 12;                                  /* SPEC-0815: the smallest sideways step drawn, px */
  var TYPES = { "design change": "Change to the design", "stored data": "Data model", "order of events": "Order of events" };
  var STAMPS = { sketch: "Sketch, before the spec", planned: "As planned", built: "As built" };
  var MARKS = { new: "New", changed: "Changed", removed: "Removed" };

  function stamp(stage) { return STAMPS[stage]; }

  /* SPEC-0815: [{code, text}] of a text: what stands in a pair of backticks is code. An empty pair is
     matched first, so it stays as written and takes no partner from the next pair */
  function codeRuns(text) {
    var s = String(text), pair = /``|`([^`]+)`/g, out = [], from = 0, m;
    while ((m = pair.exec(s))) {
      if (!m[1]) continue;
      if (m.index > from) out.push({ code: false, text: s.slice(from, m.index) });
      out.push({ code: true, text: m[1] });
      from = pair.lastIndex;
    }
    if (from < s.length) out.push({ code: false, text: s.slice(from) });
    return out;
  }

  /* ---- where the boxes go: docs/design/spec-pictures/layout.py ---- */

  /* every order of `list`, in the order of Python's itertools.permutations */
  function orders(list) {
    if (list.length < 2) return [list.slice()];
    var out = [];
    list.forEach(function (x, i) {
      orders(list.slice(0, i).concat(list.slice(i + 1))).forEach(function (rest) { out.push([x].concat(rest)); });
    });
    return out;
  }

  /* rows by who uses whom: {row: Map, fwd: the links that are not a cycle's way back} */
  function rowsOf(names, links) {
    var out = new Map(names.map(function (n) { return [n, []]; }));
    var back = new Map(names.map(function (n) { return [n, new Set()]; }));
    var heads = new Set(links.map(function (l) { return l[1]; }));
    var state = new Map();
    links.forEach(function (l) { out.get(l[0]).push(l[1]); });
    function visit(n) {
      state.set(n, 1);
      out.get(n).forEach(function (m) {
        if (state.get(m) === 1) back.get(n).add(m);
        else if (!state.has(m)) visit(m);
      });
      state.set(n, 2);
    }
    names.slice().sort(function (a, b) { return heads.has(a) - heads.has(b); })
      .forEach(function (n) { if (!state.has(n)) visit(n); });
    var fwd = links.filter(function (l) { return !back.get(l[0]).has(l[1]) && l[0] !== l[1]; });
    var row = new Map(names.map(function (n) { return [n, 0]; }));
    names.forEach(function () {
      fwd.forEach(function (l) { row.set(l[1], Math.max(row.get(l[1]), row.get(l[0]) + 1)); });
    });
    names.forEach(function (n) {                  /* a source sits just above the first part it uses */
      if (fwd.some(function (l) { return l[1] === n; })) return;
      var used = fwd.filter(function (l) { return l[0] === n; }).map(function (l) { return row.get(l[1]); });
      if (used.length) row.set(n, Math.min.apply(null, used) - 1);
    });
    var low = Math.min.apply(null, Array.from(row.values()));
    row.forEach(function (r, n) { row.set(n, r - low); });
    return { row: row, fwd: fwd };
  }

  /* {at: Map name -> [column, row], cols}; columns count half boxes, so a short row is centered */
  function layout(names, links) {
    var found = rowsOf(names, links), row = found.row, fwd = found.fwd;
    var last = Math.max.apply(null, Array.from(row.values())), rows = [];
    for (var r = 0; r <= last; r++) {
      var all = names.filter(function (n) { return row.get(n) === r; });
      for (var i = 0; i < all.length; i += WIDE) rows.push(all.slice(i, i + WIDE));
    }
    var widest = Math.max.apply(null, rows.map(function (x) { return x.length; }));
    if (widest === 1 && rows.length <= 3)         /* a short chain reads better from left to right */
      return { at: new Map(rows.map(function (x, k) { return [x[0], [2 * k + 1, 1]]; })), cols: Math.max(3, rows.length) };
    var cols = Math.max(3, widest);
    function place(list) {
      var at = new Map();
      list.forEach(function (x, k) {
        x.forEach(function (n, j) { at.set(n, [2 * j + cols - x.length, k]); });
      });
      return at;
    }
    function cost(list) {
      var at = place(list), e = fwd.map(function (l) { return [at.get(l[0]), at.get(l[1])]; });
      var cross = 0, long = 0;
      e.forEach(function (a, i) {
        long += Math.abs(a[0][0] - a[1][0]);
        e.slice(i + 1).forEach(function (b) {
          if ((a[0][0] - b[0][0]) * (a[1][0] - b[1][0]) < 0 && a[0][1] === b[0][1]) cross++;
        });
      });
      return cross * 20 + long;
    }
    for (var pass = 0; pass < 4; pass++) {
      for (var k = 0; k < rows.length; k++) {
        var best = null, low = Infinity;
        orders(rows[k]).forEach(function (o) {
          var c = cost(rows.slice(0, k).concat([o], rows.slice(k + 1)));
          if (c < low) { best = o; low = c; }
        });
        rows[k] = best;
      }
    }
    var at = place(rows);
    at.forEach(function (p, n) { at.set(n, [p[0] + 1, p[1] + 1]); });
    return { at: at, cols: cols };
  }

  /* SPEC-0805: the places a map gives: place j of row i is column j, from the left. A row with
     nothing drawn in it is left out; the names the rows do not hold follow below. */
  function placeRows(names, rows) {
    var drawn = new Set(names), at = new Map(), row = 0, cols = 3;       /* as few as `layout` has */
    function put(name, column) {
      at.set(name, [2 * column + 1, row + 1]);
      cols = Math.max(cols, column + 1);
    }
    rows.forEach(function (places) {
      var used = false;
      places.forEach(function (name, j) {
        if (!drawn.has(name) || at.has(name)) return;
        put(name, j);
        used = true;
      });
      if (used) row++;
    });
    names.filter(function (n) { return !at.has(n); }).forEach(function (n, i) {
      if (i && i % WIDE === 0) row++;
      put(n, i % WIDE);
    });
    return { at: at, cols: cols };
  }

  /* ---- drawing ---- */

  function createPictures(doc) {
    function el(tag, cls, text) {
      var e = doc.createElement(tag);
      if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(host) {
      for (var i = 1; i < arguments.length; i++) if (arguments[i]) host.appendChild(arguments[i]);
      return host;
    }
    /* SPEC-0815: an element holding `text`, its backtick pairs as code; text nodes only */
    function coded(tag, cls, text) {
      var e = el(tag, cls);
      codeRuns(text).forEach(function (r) { add(e, r.code ? el("code", "in", r.text) : doc.createTextNode(r.text)); });
      return e;
    }
    function cell(e, column, row) {
      e.style.gridColumn = String(column);
      e.style.gridRow = String(row);
      return e;
    }

    function box(item, data, marked, at) {
      var mark = item.mark, plain = marked && !mark;
      var e = el("div", "bx" + (mark ? " mk mk-" + mark : "") + (plain ? " dim" : "") + (data ? " ent" : ""));
      var name = coded("b", "", item.name);
      if (mark) add(name, doc.createTextNode(" "), el("em", "", MARKS[mark]));
      add(e, name);
      if (data) {
        if (item.where) add(e, coded("i", "", item.where));
        if (item.fields && item.fields.length)
          add(e, add.apply(null, [el("ul")].concat(item.fields.map(function (f) { return coded("li", "", f); }))));
      } else if (!plain) {
        var file = String(item.file || "").replace(/\/+$/, "").split("/").pop();
        if (item.says) add(e, coded("span", "", item.says));
        if (file) add(e, el("code", "", file));
      }
      return cell(e, at[0] + " / span 2", at[1]);
    }

    /* a design change or the stored data: {node, wire} */
    function grid(picture) {
      var data = picture.type === "stored data", items = data ? picture.records : picture.parts;
      var links = picture.links || [], names = items.map(function (i) { return i.name; });
      var marked = items.some(function (i) { return !!i.mark; });
      var changed = new Set(items.filter(function (i) { return !!i.mark; }).map(function (i) { return i.name; }));
      return board(names, links, changed, marked, function (i, at) { return box(items[i], data, marked, at); });
    }

    /* SPEC-0800: one box of the system map; pale ones and outside things are not buttons */
    function mapBox(item, at, press, keeper) {
      var on = item.kind !== "outside" && !item.pale;
      var e = el(on ? "button" : "div", "bx" + (item.kind === "store" ? " store" : "") +
                 (item.kind === "outside" ? " out" : "") + (item.pale ? " dim" : ""));
      add(e, coded("b", "", item.name));
      if (!item.pale) {
        if (item.does) add(e, coded("span", "", item.does));
        if (item.file) add(e, el("code", "", item.file));
        if (item.count) add(e, el("u", "", item.count + " in progress"));
      }
      if (on) {
        e.setAttribute("type", "button");
        e.addEventListener("click", function () { press(item.name); });
        keeper(e, "map:" + item.name);
      }
      if (item.selected) e.setAttribute("aria-current", "true");
      return cell(e, at[0] + " / span 2", at[1]);
    }

    /* SPEC-0800: the system map, or what is inside one of its parts: {node, wire}. SPEC-0805: the
       boxes stand in `rows` when the view has them; only the links in `show` get an arrow */
    function map(items, links, press, keeper, show, rows) {
      var names = items.map(function (i) { return i.name; });
      return board(names, links, new Set(), false, function (i, at) { return mapBox(items[i], at, press, keeper); },
                   { show: show || links, rows: rows });
    }

    /* SPEC-0808: every kind of stored record of a project: the box of a `stored data` picture, in
       the system map's grid, placed by `rows` when the list has them: {node, wire} */
    function records(items, links, rows) {
      var names = items.map(function (i) { return i.name; });
      return board(names, links, new Set(), false, function (i, at) {
        var item = items[i], where = item.where === "none" ? "" : item.where;
        return box({ name: item.name, where: where, fields: item.fields }, true, false, at);
      }, { show: links, rows: rows && rows.length ? rows : null });
    }

    /* boxes placed by `layout`, or by a map's rows, with their arrows, in a frame that scrolls
       sideways; `sys` is what only the system map says. All of `links` count for places and classes */
    function board(names, links, changed, marked, boxAt, sys) {
      var placed = sys && sys.rows ? placeRows(names, sys.rows) : layout(names, links), at = placed.at;
      var chain = new Set(names.map(function (n) { return at.get(n)[1]; })).size === 1;
      var g = el("div", "g" + (sys ? " map" : "") + (marked ? " chg" : "") + (chain ? " chain" : ""));
      g.style.setProperty("--n", placed.cols);
      /* SPEC-0801: a narrow screen uses only the occupied columns (app.css) */
      var starts = names.map(function (n) { return at.get(n)[0]; }), first = Math.min.apply(null, starts);
      var across = (Math.max.apply(null, starts) + 2 - first) / 2;
      g.style.setProperty("--u", across);
      if (across <= 2) g.classList.add("few");
      if (across === 1) g.classList.add("one");
      if (links.some(function (l) {                           /* an arrow that passes rows needs a lane */
        var rows = at.get(l[1])[1] - at.get(l[0])[1];
        return rows < 0 || rows > 1;
      })) g.classList.add("lane");
      var nodes = new Map();
      names.forEach(function (n, i) {
        var e = boxAt(i, at.get(n));
        e.style.setProperty("--c", at.get(n)[0] - first + 1);
        nodes.set(n, e);
        add(g, e);
      });
      var drawn = [];
      function wire() {
        drawn.forEach(function (n) { g.removeChild(n); });
        drawn = [];
        if (!g.offsetWidth) return;                             /* hidden: drawn when it is shown */
        arrows(g, sys ? sys.show : links, names, nodes, at, changed, drawn);
      }
      return { node: add(el("div", "frame"), g), wire: wire };
    }

    /* one lane for each source in the gap between two rows, so lines of one source share a trunk
       and lines of two never do */
    function arrows(g, links, names, nodes, at, changed, drawn) {
      var R = g.getBoundingClientRect(), B = new Map(), labels = [], lanes = 0;
      var marked = changed.size > 0;
      var pads = names.map(function (n) {
        var r = nodes.get(n).getBoundingClientRect();
        B.set(n, { x: r.left - R.left, y: r.top - R.top, w: r.width, h: r.height, c: at.get(n)[0], r: at.get(n)[1] });
        return r;
      });
      var all = Array.from(B.values());
      function rowTop(r) { return Math.min.apply(null, all.filter(function (b) { return b.r === r; }).map(function (b) { return b.y; })); }
      function rowBot(r) { return Math.max.apply(null, all.filter(function (b) { return b.r === r; }).map(function (b) { return b.y + b.h; })); }
      var s = doc.createElementNS(NSV, "svg");
      s.setAttribute("width", R.width);
      s.setAttribute("height", R.height);
      s.setAttribute("aria-hidden", "true");
      g.insertBefore(s, g.children[0]);                         /* under the boxes */
      drawn.push(s);
      function path(cls, d, hot) {
        var p = doc.createElementNS(NSV, "path");
        p.setAttribute("d", d);
        p.setAttribute("class", marked && !hot ? cls + " dimw" : cls);
        add(s, p);
      }
      function put(d, hot) { path("w", d, hot); }
      function tip(x, y, dx, dy, hot) {
        path("tp", dx ? "M" + x + " " + y + "l" + (-7 * dx) + " -4v8z" : "M" + x + " " + y + "l-4 " + (-7 * dy) + "h8z", hot);
      }
      /* reach: the line's run above and below y; under: the label may hang under its line */
      function label(text, x, y, way, hot, reach, under) {
        if (!text) return;
        var e = coded("span", "lb " + way + (hot || !marked ? "" : " dimw"), text);
        e.style.left = x + "px";
        e.style.top = y + "px";
        add(g, e);
        drawn.push(e);
        labels.push({ e: e, x: x, y: y, vt: way !== "hz", reach: reach || 0, under: under });
      }
      function free(x, y1, y2) {
        return all.every(function (b) { return b.x > x + 6 || b.x + b.w < x - 6 || b.y > y2 - 4 || b.y + b.h < y1 + 4; });
      }
      /* an arrow that passes other rows runs in the gap between two columns; each has its own lane */
      function far(a, b, text, hot) {
        var up = B.get(b).r < B.get(a).r, P = up ? B.get(b) : B.get(a), Q = up ? B.get(a) : B.get(b);
        var off = 9 * (lanes++ % 3), x1 = P.x + P.w * 0.8, x2 = Q.x + Q.w * 0.82;
        if (P.r === Q.r) {
          var y = rowBot(P.r) + 12 + off;
          put("M" + x1 + " " + (P.y + P.h) + "V" + y + "H" + x2 + "V" + (Q.y + Q.h + 5), hot);
          tip(x2, Q.y + Q.h, 0, -1, hot);
          label(text, (x1 + x2) / 2, y - 2, "hz", hot);
          return;
        }
        var y1 = rowBot(P.r) + 9 + off, y2 = rowTop(Q.r) - 20 - off, want = (x1 + x2) / 2, xs = [];
        for (var c = 4; c < R.width - 4; c += 4) if (free(c, y1, y2)) xs.push(c);
        xs.push(R.width + 10);
        var x = xs.sort(function (p, q) { return Math.abs(p - want) - Math.abs(q - want); })[0] + off / 2;
        /* SPEC-0815: the ends move onto the free place rather than step aside by less than STEP */
        var from = x1, to = x2;
        if (Math.abs(x1 - x2) < STEP && Math.abs(x - want) < STEP) from = to = x;
        else {
          if (Math.abs(x1 - x) < STEP) from = x;
          if (Math.abs(x2 - x) < STEP) to = x;
        }
        put("M" + from + " " + (P.y + P.h + (up ? 5 : 0)) + "V" + y1 + "H" + x + "V" + y2 + "H" + to + "V" + (Q.y - (up ? 0 : 5)), hot);
        if (up) tip(from, P.y + P.h, 0, -1, hot);
        else tip(to, Q.y, 0, 1, hot);
        label(text, x, (y1 + y2) / 2, "vt far", hot, Math.abs(y2 - y1) / 2);
      }
      var down = links.filter(function (l) { return B.get(l[1]).r > B.get(l[0]).r; });
      links.forEach(function (l) {
        var a = l[0], b = l[1], text = l[2], A = B.get(a), C = B.get(b), hot = changed.has(a) || changed.has(b);
        if (Math.abs(C.r - A.r) > 1 || C.r < A.r || (A.r === C.r && Math.abs(A.c - C.c) > 2)) { far(a, b, text, hot); return; }
        if (A.r === C.r) {
          var d = C.c > A.c ? 1 : -1, y = Math.min(A.y + A.h, C.y + C.h, Math.max(A.y, C.y) + 34) - 6;
          var both = links.some(function (o) { return o[0] === b && o[1] === a; });
          if (d < 0 && both) y -= 16;               /* a chain's way back runs above the way there */
          var from = d > 0 ? A.x + A.w : A.x, to = d > 0 ? C.x : C.x + C.w;
          put("M" + from + " " + y + "H" + (to - d * 5), hot);
          tip(to, y, d, 0, hot);
          label(text, (from + to) / 2, y - 3, "hz", hot, 0, d > 0 && both);
          return;
        }
        var ins = down.filter(function (o) { return o[1] === b; }).sort(function (p, q) { return B.get(p[0]).x - B.get(q[0]).x; });
        var x2 = C.x + C.w * (ins.findIndex(function (o) { return o[0] === a; }) + 1) / (ins.length + 1);
        var src = Array.from(new Set(down.filter(function (o) { return B.get(o[0]).r === A.r && B.get(o[1]).r === A.r + 1; })
          .map(function (o) { return o[0]; }))).sort(function (p, q) { return B.get(p).x - B.get(q).x; });
        var top = rowBot(A.r), bot = rowTop(C.r), lane = top + (bot - top) * 0.32 * (src.indexOf(a) + 1) / src.length;
        var x1 = Math.abs(A.x + A.w / 2 - x2) < STEP ? x2 : A.x + A.w / 2;
        put("M" + x1 + " " + (A.y + A.h) + "V" + lane + "H" + x2 + "V" + (C.y - 5), hot);
        tip(x2, C.y, 0, 1, hot);
        label(text, x2, bot - 8, "vt", hot);
      });
      /* a label that hits a box or another label moves: other side of its line, then higher */
      var taken = [];
      function meets(r, q) { return r.left < q.right && q.left < r.right && r.top < q.bottom && q.top < r.bottom; }
      /* SPEC-0801: the places to try for a label that wraps, in steps small against its height */
      function near(x, w, h) {
        /* the way there of a chain with a way back hangs under its line, so the two never meet */
        if (!x.vt) return x.under ? [[0, h + 6]] : [[0, 0]];
        var sides = [0, -w - 12, -w / 2 - 6], out = [];         /* right of its line, left, across it */
        for (var s = 0; s <= 3 * h; s += 6)
          sides.forEach(function (dx) { out.push([dx, -s], [dx, s]); });
        return out;
      }
      /* a short label has few places to go, so it takes its own before the wrapped ones */
      function wrapped(x) { return x.e.offsetHeight > 22; }     /* one line is about 15px */
      labels.sort(function (p, q) { return wrapped(p) - wrapped(q); });
      labels.forEach(function (x) {
        var w = x.e.offsetWidth, h = x.e.offsetHeight;
        var wraps = wrapped(x);                                 /* only on a narrow screen */
        var tries = wraps ? near(x, w, h) : [[0, 0]].concat(x.vt
          ? [[-w - 12, 0], [0, -15], [-w - 12, -15], [0, -30], [-w - 12, -30], [0, 28], [-w - 12, 28]]
          : [[0, -14], [0, 17]]);
        for (var d = 45; d <= x.reach; d += 15) tries.push([0, -d], [-w - 12, -d], [0, d], [-w - 12, d]);
        function move(dx, dy) {
          x.e.style.left = (x.x + dx) + "px";
          x.e.style.top = (x.y + dy) + "px";
          return x.e.getBoundingClientRect();
        }
        for (var i = 0; i < tries.length; i++) {
          var r = move(tries[i][0], tries[i][1]);
          /* a wrapped label also stays in the frame: its paddings leave this much around the grid */
          var inside = !wraps || (r.right <= R.right + 20 && r.top >= R.top - 8 && r.bottom <= R.bottom + 20);
          if (r.left >= R.left - 2 && inside && !taken.concat(pads).some(function (q) { return meets(r, q); })) { taken.push(r); return; }
        }
        taken.push(move(tries[0][0], tries[0][1]));
      });
    }

    /* the order of events: a column per actor */
    function order(picture) {
      var actors = picture.actors, steps = picture.steps, o = el("div", "ord");
      o.style.setProperty("--n", actors.length);
      actors.forEach(function (name, i) {
        add(o, cell(el("b", "", name), i + 1, 1), cell(el("s"), i + 1, "2 / " + (steps.length + 2)));
      });
      steps.forEach(function (s, k) {
        var gone = s.mark === "removed" ? " gone" : "";
        if (s.at !== undefined) {
          add(o, cell(el("p", "nt" + (s.mark ? " end" : "") + gone, s.says), actors.indexOf(s.at) + 1, k + 2));
          return;
        }
        var from = actors.indexOf(s.from), to = actors.indexOf(s.to), a = Math.min(from, to), z = Math.max(from, to);
        var p = el("p", "ar " + (to < from ? "l" : "r") + (s.mark ? " hot" : "") + gone);
        p.style.setProperty("--w", z - a + 1);
        add(o, cell(add(p, el("span", "", s.says)), (a + 1) + " / " + (z + 2), k + 2));
      });
      return { node: o, wire: function () {} };
    }

    /* the drawing of one picture, in a frame that scrolls sideways when it is too wide */
    function drawing(picture) {
      if (picture.type !== "order of events") return grid(picture);
      var made = order(picture);
      return { node: add(el("div", "frame"), made.node), wire: made.wire };
    }

    /* the pictures of a block, the second one closed: {node, wire}, or null when there is none.
       `folds` remembers that it was opened; `keep` marks its summary to keep the focus; `see` gives
       a picture's link to the system map, or null (SPEC-0800) */
    function section(content, stage, folds, keep, see) {
      var list = content.pictures || [];
      if (!list.length) return null;
      var first = list[0], second = list[1], a = drawing(first), b = null;
      var out = el("section", "pics");
      var caption = add(el("figcaption"), el("h2", "", first.title),
                        el("span", "muted", TYPES[first.type] + ". " + stamp(stage) + "."), see && see(first));
      add(out, add(el("figure", "pic"), caption, a.node));
      function wire() {
        a.wire();
        if (b) b.wire();
      }
      if (second) {
        b = drawing(second);
        var fold = el("details", "second");
        var summary = add(el("summary"), doc.createTextNode("Also: " + second.title + " "), el("span", "muted", TYPES[second.type]));
        if (folds.has("second")) fold.open = true;
        fold.addEventListener("toggle", function () {
          if (fold.open) folds.add("second"); else folds.delete("second");
          b.wire();
        });
        add(out, add(fold, keep(summary), see && see(second), b.node));
      }
      return { node: out, wire: wire };
    }

    return { section: section, drawing: drawing, map: map, records: records, coded: coded };
  }

  var api = { createPictures: createPictures, codeRuns: codeRuns, layout: layout, placeRows: placeRows, stamp: stamp };
  if (typeof window !== "undefined") window.nwPictures = api;
  else module.exports = api;
})();
