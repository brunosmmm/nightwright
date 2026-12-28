"use strict";
/* SPEC-0800: one project's system map (GET /api/ideas/map/<project>) in place of the reader, to
   the mockup in docs/design/spec-pictures. The top holds the rules, pure: the addresses, what an
   address shows and what a view draws. createMapView asks for the document and draws it; the boxes
   and arrows are pictures.js. Map text is only ever written as text nodes.
   SPEC-0815: text in backticks is a code span, by `coded` of pictures.js.
   SPEC-0808: the second tab, "Stored data", at its own address: a part may have any name. */

(function () {
  var BUILT = 5;
  var ADDRESS = /^#\/ideas\/map\/([^&/]*)(?:\/([^&/]*)(\/inside)?)?$/;

  var RECORDS = /^#\/ideas\/records\/([^&/]*)$/;

  function drawer() { return typeof window !== "undefined" ? window.nwPictures : require("./pictures.js"); }
  function decode(s) { try { return decodeURIComponent(s); } catch (e) { return s; } }

  function href(project, part, inside) {
    return "#/ideas/map/" + encodeURIComponent(project) +
      (part ? "/" + encodeURIComponent(part) + (inside ? "/inside" : "") : "");
  }

  function recordsHref(project) { return "#/ideas/records/" + encodeURIComponent(project); }

  /* {project, part, inside} of a map address, `records` too for the stored data's; else null */
  function address(hash) {
    var r = RECORDS.exec(String(hash || ""));
    if (r) return { project: decode(r[1]), part: null, inside: false, records: true };
    var f = ADDRESS.exec(String(hash || ""));
    return f && { project: decode(f[1]), part: f[2] ? decode(f[2]) : null, inside: !!f[3] };
  }

  function find(doc, name) { return doc.entries.filter(function (e) { return e.name === name; })[0] || null; }
  function within(doc, name) { return doc.entries.filter(function (e) { return e.in === name; }); }

  /* {inside, selected}: the part whose inside is shown (null: the whole system) and the entry marked */
  function shown(doc, at) {
    var e = at.part ? find(doc, at.part) : null;
    if (!e || e.kind === "outside") return { inside: null, selected: null };
    if (e.in !== "none") return { inside: e.in, selected: e.name };
    if (at.inside && within(doc, e.name).length) return { inside: e.name, selected: null };
    return { inside: null, selected: e.name };
  }

  /* {entries: [{entry, pale}], links, shown} of the whole system, or of what is inside `inside`.
     `links` are all of the view's, for placing; `shown` leaves out the quiet ones (SPEC-0805)
     whose ends are both not `selected` */
  function drawn(doc, inside, selected) {
    var own = within(doc, inside === null ? "none" : inside);
    var names = new Set(own.map(function (e) { return e.name; })), links = [], touched = new Set();
    doc.entries.forEach(function (e) {
      Object.keys(e.uses).forEach(function (to) {
        var a = names.has(e.name), b = names.has(to);
        if (inside === null ? !(a && b) : !(a || b)) return;
        links.push([e.name, to, e.uses[to]]);
        if (!a) touched.add(e.name);
        if (!b) touched.add(to);
      });
    });
    var pale = doc.entries.filter(function (e) { return touched.has(e.name); });
    var quiet = doc.quiet || [];
    var seen = links.filter(function (l) {
      return l[0] === selected || l[1] === selected ||
        !quiet.some(function (q) { return q[0] === l[0] && q[1] === l[1]; });
    });
    return { links: links, shown: seen, entries: own.map(function (e) { return { entry: e, pale: false }; })
      .concat(pale.map(function (e) { return { entry: e, pale: true }; })) };
  }

  /* SPEC-0805: the rows of a view, or null; `system` always means the whole system */
  function rowsFor(doc, inside) {
    var view = inside === null ? "system" : inside, rows = doc.rows || {};
    return inside !== "system" && Object.prototype.hasOwnProperty.call(rows, view) ? rows[view] : null;
  }

  /* the ideas of a part that the list `m` holds: {running, built} */
  function work(entry, m) {
    var items = entry.ideas.map(function (id) { return m.byId.get(id); }).filter(Boolean);
    return { running: items.filter(function (i) { return i.place === "in-flight"; }),
             built: items.filter(function (i) { return i.row.bucket === "built"; }).slice(0, BUILT) };
  }

  /* opts: doc, env, request(path, headers), go(hash), open() -> whether the page shows, repaint() */
  function createMapView(opts) {
    var doc = opts.doc, env = opts.env;
    var cur = null, cache = new Map(), folds = new Set(), made = null, frameLeft = 0, key = "";
    var pictures = drawer().createPictures(doc);
    if (env.listen) env.listen("resize", function () { if (made) made.wire(); });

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

    async function ask() {
      var mine = cur;
      if (!mine) return;
      if (mine.busy) { mine.again = true; return; }
      mine.busy = true;
      var had = cache.get(mine.project), res, body = null, changed = false;
      try {
        var r = await opts.request("/api/ideas/map/" + encodeURIComponent(mine.project),
                                   had && had.etag ? { "If-None-Match": had.etag } : {});
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      mine.busy = false;
      if (cur !== mine || !opts.open()) return;
      if (res.status === 200 && body && Array.isArray(body.entries)) {
        cache.set(mine.project, { doc: body, etag: res.headers ? res.headers.get("ETag") : null });
        changed = true;
        mine.error = "";
        mine.gone = false;
      } else if (res.status === 304 && had) {
        changed = !!mine.error || mine.gone;
        mine.error = "";
        mine.gone = false;
      } else if (res.status === 404) {
        cache.delete(mine.project);
        changed = !mine.gone;
        mine.gone = true;
        mine.error = "";
      } else {
        var said = body && body.loading ? "loading"
          : "Can't load the map: " + (body && body.error ? body.error : res.status || "no answer");
        changed = said !== mine.error;
        mine.error = said;
      }
      if (changed) opts.repaint();
      if (mine.again) { mine.again = false; ask(); }
    }

    /* the address shown, or null; a map that is opened is asked for */
    function select(at) {
      if (!at) { cur = null; made = null; return; }
      if (cur && cur.project === at.project) { cur.at = at; return; }
      cur = { project: at.project, at: at, busy: false, again: false, gone: false, error: "" };
      folds.clear();
      ask();
    }

    /* the list answered */
    function listed() { if (cur) ask(); }

    function close() { cur = null; made = null; }

    function button(cls, text, name, hash, keeper) {
      var b = el("button", cls, text);
      b.setAttribute("type", "button");
      b.addEventListener("click", function () { opts.go(hash); });
      return keeper(b, "map-go:" + name);
    }

    function ideas(items, keeper, name) {
      return add.apply(null, [el("ul")].concat(items.map(function (i) {
        var a = el("a");
        a.href = "#/ideas/" + i.id;
        a.textContent = i.id + " \u00b7 " + i.title;
        return add(el("li"), keeper(a, "map-idea:" + name + ":" + i.id));
      })));
    }

    function selectedPart(entry, d, m, keeper) {
      var w = work(entry, m), box = add(el("section", "pw"), pictures.coded("h2", "", entry.name));
      if (entry.does !== "none") add(box, pictures.coded("p", "", entry.does));
      if (within(d, entry.name).length)
        add(box, button("plain", "Open this part", "open", href(cur.project, entry.name, true), keeper));
      add(box, el("h3", "", "In progress"),
          w.running.length ? ideas(w.running, keeper, "run") : el("p", "muted", "Nothing right now."));
      if (w.built.length) add(box, el("h3", "", "Built lately"), ideas(w.built, keeper, "built"));
      return box;
    }

    function unplaced(list, keeper) {
      var fold = el("details", "unplaced"), n = list.total, more = n - list.files.length;
      var summary = el("summary", "", "Not placed yet: " + n + (n === 1 ? " file" : " files"));
      if (folds.has("unplaced")) fold.open = true;
      fold.addEventListener("toggle", function () {
        if (fold.open) folds.add("unplaced"); else folds.delete("unplaced");
      });
      add(fold, keeper(summary, "map-unplaced"), add.apply(null, [el("ul")].concat(list.files.map(function (f) {
        return add(el("li"), el("code", "", f.path), el("span", "", f.lines === "none" ? "binary" : f.lines + " lines"));
      }))));
      if (more > 0) add(fold, el("p", "muted", "and " + more + " more"));
      return fold;
    }

    function tab(text, name, pressed, hash, keeper) {
      var b = button("", text, name, hash, keeper);
      b.setAttribute("aria-pressed", String(pressed));
      return b;
    }

    /* the title, and the two tabs when the project lists what it stores */
    function header(title, data, stored, keeper) {
      var head = add(el("div", "mt"), pictures.coded("h1", "", title));
      if (data) add(head, add(el("div", "tabs"), tab("Parts", "parts", !stored, href(cur.project), keeper),
                              tab("Stored data", "records", stored, recordsHref(cur.project), keeper)));
      return head;
    }

    function problems(list) {
      if (!list.length) return null;
      return add.apply(null, [el("ul", "problems")].concat(list.map(function (p) { return el("li", "", p); })));
    }

    /* SPEC-0808: the stored data of the whole system; no box is a button */
    function storedData(box, d, data, keeper) {
      if (!data) {
        add(box, el("p", "muted", "No stored data listed for " + cur.project + "."),
            button("more", "Whole system", "whole", href(cur.project), keeper));
        return box;
      }
      add(box, header(data.title, data, true, keeper));
      if (data.says !== "none") add(box, pictures.coded("p", "muted", data.says));
      if (cur.error) add(box, el("p", "problem", cur.error));
      add(box, problems(d.problems));
      made = pictures.records(data.records, data.links || [], data.rows || []);
      return add(box, add(el("div", "pic"), made.node));
    }

    /* the view of the selected address; `m` is the list's model, `keeper(node, key)` keeps focus */
    function nodes(m, keeper) {
      var box = el("div", "mapv"), had = cur && cache.get(cur.project), d = had && had.doc;
      var across = made ? made.node.scrollLeft || 0 : 0, before = key;
      made = null;
      if (!d || cur.gone) {
        key = cur.project;
        return add(box, el("p", "muted", cur.gone ? "No system map for " + cur.project + "." : cur.error || "loading"));
      }
      var at = shown(d, cur.at), whole = at.inside === null;
      var data = d.data && d.data !== "none" ? d.data : null;    /* a saved document has no `data` */
      key = cur.at.records ? "records\n" + cur.project : cur.project + "/" + (at.inside || "");
      frameLeft = key === before ? across : 0;
      if (cur.at.records) return storedData(box, d, data, keeper);
      var part = whole ? null : find(d, at.inside);
      var head = header(whole ? d.title : "Inside " + part.name, data, false, keeper);
      add(box, head);
      if (!whole) {
        add(head, button("more", "Whole system", "whole", href(cur.project), keeper));
        if (part.does !== "none") add(box, pictures.coded("p", "muted", part.does));
      }
      if (cur.error) add(box, el("p", "problem", cur.error));
      add(box, problems(d.problems));
      var what = drawn(d, at.inside, at.selected);
      if (!what.entries.length) return box;
      var items = what.entries.map(function (x) {
        var e = x.entry;
        return { name: e.name, kind: e.kind, pale: x.pale, selected: e.name === at.selected,
                 does: e.does === "none" ? "" : e.does, file: whole || e.file === "none" ? "" : e.file,
                 count: whole ? work(e, m).running.length : 0 };
      });
      made = pictures.map(items, what.links, function (name) { opts.go(href(cur.project, name)); }, keeper,
                          what.shown, rowsFor(d, at.inside));
      add(box, add(el("div", "pic"), made.node));
      var selected = at.selected === null ? null : find(d, at.selected);
      if (selected) add(box, selectedPart(selected, d, m, keeper));
      if (whole && d.unplaced.total > 0) add(box, unplaced(d.unplaced, keeper));
      return box;
    }

    /* the arrows, once the nodes are on the page */
    function after() {
      if (!made) return;
      made.wire();
      made.node.scrollLeft = frameLeft;
    }

    return { select: select, listed: listed, close: close, nodes: nodes, after: after,
             key: function () { return key; } };
  }

  var api = { createMapView: createMapView, address: address, href: href, recordsHref: recordsHref,
              shown: shown, drawn: drawn };
  if (typeof window !== "undefined") window.nwMapView = api;
  else module.exports = api;
})();
