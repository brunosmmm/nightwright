"use strict";
/* SPEC-0780: the ideas page (#/ideas), to the mockup in docs/design/ideas-page. The top holds the
   rules, pure: the documents of GET /api/ideas and its search in, pills and rows out. createIdeas
   draws them. Idea text is only ever written as text nodes.

   One idea in full is ideas_reader.js (SPEC-0790).

   model(doc): the ideas in the terminal's order, each with its pill, the tab it is listed under
   (`place`: an open idea with a live run is in flight), its title and its generated class (`cls`,
   from `origin`; null for an idea a person filed).
   listing(model, view): the tab counts and rows for {p, b, q, inc, g, ids, care}; `inc` holds the
   generated classes whose box is ticked, `ids` are what the server's search found for `q`, `care`
   is the pressed filter of SPEC-0894 ("closed", "ask" or null). */

(function () {
  var N = typeof module !== "undefined" && module.exports ? require("./worknames.js") : window.nwNames;
  var BUCKETS = [["open", "Open"], ["in-flight", "In flight"], ["built", "Built"], ["dropped", "Dropped"]];
  var GROUPS = [["run", "Running"], ["wait", "Waiting"], ["stop", "Stopped"], ["ready", "Not in the queue"],
                ["epic", "Epics"], ["asked", "Explored"], ["idea", "New"]];
  var FINISHED = ["MERGED", "HANDED_OFF", "ABANDONED"];
  var RUNNING = { SPEC_WRITING: "Writing the spec", SPEC_REVIEW: "Spec in review", OPENING: "Starting",
                  IMPLEMENTING: "Building", GATING: "Running tests", TRIAGING: "Running tests",
                  REVIEWING: "In review", DIVERGENCE_TRIAGE: "In review", CLOSING: "Closing" };
  var FOLLOWUP = /^\w*fug?:(\S+) \[([^\]]+)\] review follow-ups \((\d+) findings?\)/;
  /* SPEC-0864: the generated classes, each with what its box includes */
  var CLASSES = [["postmerge-check", "post-merge checks"], ["check-failed", "failed checks"],
                 ["review-leftover", "review follow-ups"]];
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var NO_PROJECT = "(no project)";
  /* SPEC-0894: the two list filters, over what nw closed and what it asks about */
  var CARE = [["closed", "Closed by nw"], ["ask", "nw asks"]];
  var PAGE = 80, QUERY_MAX = 200, REFRESH_MS = 15000, SEARCH_MS = 200;

  /* a key an older saved build does not have reads as "none" */
  function has(v) { return v !== undefined && v !== null && v !== "" && v !== "none"; }
  function own(map, key) { return map && Object.prototype.hasOwnProperty.call(map, key) ? map[key] : undefined; }
  function words(state) { return String(state).toLowerCase().replace(/[_-]+/g, " "); }
  function number(id) { var m = /^IDEA-0*(\d+)$/.exec(String(id)); return m ? m[1] : null; }

  function liveRun(row) {
    var runs = Array.isArray(row.runs) ? row.runs : [];
    for (var i = 0; i < runs.length; i++) if (FINISHED.indexOf(runs[i].state) < 0) return runs[i];
    return null;
  }

  /* the spec an idea is shown with: its successor when it was superseded */
  function specId(row) {
    var s = row.spec;
    return s && typeof s === "object" ? (has(s.via) ? s.via : s.id) : null;
  }
  function pair(row) { return row.id + " / " + (specId(row) || row.spec); }

  function livePill(row, run) {
    var st = run.state;
    if (st === "QUEUED" || st === "WAITING")
      return ["wait", has(row.waiting_on) ? "Waiting for " + row.waiting_on : "Waiting for a slot"];
    if (st === "PARKED") {
      var why = run.reason;
      return ["stop", "Stopped, " + (!has(why) || why === "human_decision" ? "needs a decision"
        : why === "human" ? "parked by hand" : String(why).replace(/_/g, " "))];
    }
    var said = own(RUNNING, st);
    if (!said) { said = words(st); said = said.charAt(0).toUpperCase() + said.slice(1); }
    return ["run", said];
  }

  /* SPEC-0789: the rows `Add to queue` is offered for; the server checks the rest */
  function offered(row) {
    return (row.bucket === "open" || row.bucket === "in-flight") && row.spec === "no spec yet" && !liveRun(row);
  }

  /* SPEC-0789: {text, project} of the epic entry; `project` is null when it is not a link */
  function epicEntry(m, row) {
    var own = specId(row), info = own ? (m.doc.specs || {})[own] : null;
    if (info && info.kind === "epic") return { text: own, project: row.project };
    var epic = has(row.epic) ? String(row.epic) : "none";
    return { text: epic, project: has(row.epic) && has(row.epic_project) ? row.epic_project : null };
  }

  /* [look, words]; `bucket` is the document's, not the page's placement */
  function pill(row, specs) {
    if (row.bucket === "built") return ["built", "Built"];
    if (row.bucket === "dropped") return ["drop", row.state === "RESEARCHED" ? "Researched" : "Dropped"];
    var run = liveRun(row);
    if (run) return livePill(row, run);
    var s = row.spec, linked = s && typeof s === "object";
    /* a foreign link's id may be another spec of this repo: nothing is taken from `specs` */
    if (linked && (s.status === "foreign" || s.status === "?")) return ["ready", "Spec status unknown"];
    var info = linked ? own(specs, specId(row)) : undefined;
    if (info && info.kind === "epic")
      return ["epic", "Epic" + (row.rollup && row.rollup !== "none" ? ", " + row.rollup.built + " of " + row.rollup.total + " built" : "")];
    if (linked)
      return ["ready", s.status === "missing" ? "Spec missing" : s.status === "accepted" ? "Spec ready, not queued"
        : "Spec " + words(s.status) + ", not queued"];
    if (/ unmerged$/.test(String(s))) return ["ready", "Spec not merged, not queued"];
    if (row.bucket === "in-flight") return ["ready", "Started, not queued"];
    return row.explored > 0 || row.state === "INCUBATE" ? ["asked", "Explored"] : ["idea", "New"];
  }

  /* the first word of `origin` when it names a class; a saved build has no such key */
  function generated(row) {
    var word = String(row.origin || "").split(" ")[0];
    return CLASSES.some(function (c) { return c[0] === word; }) ? word : null;
  }

  /* SPEC-0894: what nw did to the row's idea; {} for "none" and for a saved build without it */
  function careOf(row) { return row.care && typeof row.care === "object" ? row.care : {}; }
  /* SPEC-0898: none for a saved build without them */
  function proposalsOf(row) { return careOf(row).proposals || []; }
  function careForms(row) {
    var care = careOf(row);
    var forms = care.closed ? ["undo"] : care.ask ? ["close", "keep"] : [];
    proposalsOf(row).forEach(function (p) { forms.push("accept-" + p.kind, "reject-" + p.kind); });
    return forms;
  }
  /* what the filter `key` orders the row by: its newest date, "" without one; null when the row
     is not in it. A proposal is something nw asks. */
  function careDate(row, key) {
    var own = careOf(row)[key];
    var found = (own ? [own] : []).concat(key === "ask" ? proposalsOf(row) : []);
    if (!found.length) return null;
    return found.map(function (x) { return String(x.date); })
      .filter(function (d) { return /^\d/.test(d); }).sort().pop() || "";
  }

  function included(i, view) { return !i.cls || !!own(view.inc, i.cls); }

  function item(row, specs) {
    var cls = generated(row);
    var m = cls === "review-leftover" ? FOLLOWUP.exec(row.title) : null;
    var title = m ? m[3] + " review " + (m[3] === "1" ? "finding" : "findings") + " left over from " + m[2] : row.title;
    var s = row.spec, refs = s && typeof s === "object" ? [s.id, has(s.via) ? s.via : ""]
      : String(s).match(/[A-Z][A-Z0-9]*-\d+/g) || [];
    return { row: row, id: row.id, project: row.project, title: title, cls: cls, followup: !!m, pill: pill(row, specs),
             place: row.bucket === "open" && liveRun(row) ? "in-flight" : row.bucket,
             hay: [row.id].concat(refs, [title, row.title]).join(" ").toLowerCase() };
  }

  function model(doc) {
    var specs = doc.specs || {};
    var items = (doc.ideas || []).map(function (row) { return item(row, specs); });
    var byId = new Map(), byNumber = new Map(), names = [];
    items.forEach(function (i) {
      byId.set(i.id, i);
      byNumber.set(number(i.id), i);
      if (names.indexOf(i.project) < 0) names.push(i.project);
    });
    names.sort(function (a, b) { return (a === NO_PROJECT) - (b === NO_PROJECT) || a.localeCompare(b); });
    return { doc: doc, items: items, byId: byId, projects: names, slots: doc.project_slots || {},
             find: function (id) { return byId.get(id) || byNumber.get(number(id)) || null; } };
  }

  function cut(q) { return Array.from(q).slice(0, QUERY_MAX).join(""); }

  function matches(i, view) {
    var w = cut(view.q || "").toLowerCase().split(/\s+/).filter(Boolean);
    return !w.length || w.every(function (x) { return i.hay.indexOf(x) >= 0; }) || !!(view.ids && view.ids.has(i.id));
  }

  function listing(m, view) {
    var cared = {};
    CARE.forEach(function (c) {
      cared[c[0]] = m.items.filter(function (i) {
        return (view.p === null || i.project === view.p) && careDate(i.row, c[0]) !== null && matches(i, view);
      });
    });
    /* the last idea leaving the list leaves the filter; not while a search is still out */
    var care = view.care && (cared[view.care].length || (String(view.q || "").trim() && !view.ids)) ? view.care : null;
    var per = {};
    BUCKETS.forEach(function (b) { per[b[0]] = []; });
    m.items.forEach(function (i) {
      if ((view.p === null || i.project === view.p) && per[i.place] && matches(i, view)) per[i.place].push(i);
    });
    var all = per[view.b], shown = all.filter(function (i) { return included(i, view); });
    var boxes = CLASSES.map(function (c) {
      return { cls: c[0], words: c[1], count: all.filter(function (i) { return i.cls === c[0]; }).length };
    }).filter(function (x) { return x.count; });
    var by = {};
    shown.forEach(function (i) { by[i.pill[0]] = (by[i.pill[0]] || 0) + 1; });
    var groups = GROUPS.filter(function (g) { return by[g[0]]; }).map(function (g) { return { key: g[0], name: g[1], count: by[g[0]] }; });
    var g = by[view.g] ? view.g : null;
    if (g) shown = shown.filter(function (i) { return i.pill[0] === g; });
    if (view.b === "in-flight") {
      var rank = GROUPS.map(function (x) { return x[0]; });
      shown.sort(function (a, b) { return rank.indexOf(a.pill[0]) - rank.indexOf(b.pill[0]); });   /* stable */
    }
    var counts = {};
    BUCKETS.forEach(function (b) {
      /* only the Open number follows the boxes */
      counts[b[0]] = per[b[0]].filter(function (i) { return b[0] !== "open" || included(i, view); }).length;
    });
    var filters = CARE.map(function (c) { return { key: c[0], name: c[1], count: cared[c[0]].length }; })
      .filter(function (x) { return x.count; });
    if (care) {                        /* whatever their tab, newest first; no box or pill applies */
      shown = cared[care].slice().sort(function (a, b) {
        var x = careDate(a.row, care), y = careDate(b.row, care);
        return x < y ? 1 : x > y ? -1 : 0;
      });
      boxes = [];
      groups = [];
      g = null;
    }
    return { counts: counts, boxes: boxes, groups: groups, group: g, shown: shown, filters: filters, care: care };
  }

  function day(stamp, now) {
    var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(stamp));
    if (!m) return "";
    return MONTHS[m[2] - 1] + " " + Number(m[3]) + (Number(m[1]) === new Date(now).getFullYear() ? "" : ", " + m[1]);
  }

  function age(stamp, now) {
    var h = (now - Date.parse(stamp)) / 36e5;
    if (isNaN(h)) return "";
    return h < 1 ? "now" : h < 24 ? Math.floor(h) + "h" : h < 336 ? Math.floor(h / 24) + "d" : Math.floor(h / 168) + "w";
  }

  /* the line above the list when the document is not current; "" when it is */
  function oldData(doc, now) {
    var failed = has(doc.error);
    if (!failed && doc.restored !== true) return "";
    var when = String(doc.built_at);
    if (doc.restored === true && typeof doc.saved_at === "number") {
      var d = new Date(doc.saved_at * 1000), two = function (n) { return (n < 10 ? "0" : "") + n; };
      when = d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + "T" + two(d.getHours()) + ":" + two(d.getMinutes());
    }
    return "This data is old, from " + day(when, now) + " " + when.slice(11, 16) + (failed
      ? ": the last build failed (" + doc.error + ")" : ": saved before the server restarted");
  }

  /* opts: doc, env (location, now, setTimeout, clearTimeout, visibility; for the reader also
     innerWidth, innerHeight, copy), request(path, headers) -> Promise<{res, val}>,
     queueControl(ideaId, onApplied) -> the page's `Add to queue` for an idea,
     careControl(ideaId, onApplied) -> its Undo, Close and Keep open (SPEC-0894), and Accept and
     Reject of each proposal (SPEC-0898) */
  function createIdeas(opts) {
    var doc = opts.doc, env = opts.env;
    var view = { p: null, b: "open", q: "", inc: {}, g: null, n: PAGE, ids: null, care: null };
    var open = false, wanted = null, current = null, reveal = false;
    var m = null, etag = null, problem = "loading", retrying = "";
    var gen = 0, timer = null, searchTimer = null, busy = false;
    var ui = null, keyed = new Map(), shown = [], groupKeys = [], listTop = 0, currentRow = null;
    var sheet = null, stale = false;    /* SPEC-0789: the open idea's view; an add wants the list again */
    var listRev = null;
    var readers = typeof window !== "undefined" ? window.nwIdeaReader : require("./ideas_reader.js");
    var maps = typeof window !== "undefined" ? window.nwMapView : require("./map_view.js");
    var mapAt = null, lastIdea = null, mapShown = null;                    /* SPEC-0800 */
    var mapView = maps.createMapView({ doc: doc, env: env, request: opts.request, go: go,
                                       open: function () { return open; }, repaint: function () { paint(); } });
    var reader = readers.createReader({ doc: doc, env: env, request: opts.request,
                                        open: function () { return open; }, repaint: function () { paint(); } });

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
    function put(host, nodes) { host.replaceChildren.apply(host, nodes); }
    /* a node that keeps the focus when it is drawn again */
    function keep(node, key) { node.nwKey = key; keyed.set(key, node); return node; }
    function button(cls, text, key, fn) {
      var b = el("button", cls, text);
      b.setAttribute("type", "button");
      b.addEventListener("click", fn);
      return keep(b, key);
    }
    function link(cls, href, key) {
      var a = el("a", cls);
      a.href = href;                          /* always a "#/ideas" hash */
      return keep(a, key);
    }
    function tag(project) {
      var slot = own(m.slots, project);
      return el("span", "pj" + (slot ? " pj-s" + slot : ""), project);
    }
    function pillNode(i) { return el("span", "pill p-" + i.pill[0], i.pill[1]); }

    function build() {
      var host = doc.getElementById("ideas");
      ui = { projects: el("nav", "projects"), maps: el("div", "maps hidden"), stale: el("p", "stale hidden"), find: el("input", "find"),
             tabs: el("div", "tabs"), sub: el("div", "sub"), rows: el("ul", "rows"), reader: el("article", "reader") };
      ui.projects.setAttribute("aria-label", "Project");
      ui.maps.setAttribute("role", "group");
      ui.maps.setAttribute("aria-label", "System map");
      ui.stale.setAttribute("role", "status");
      ui.find.setAttribute("type", "search");
      ui.find.setAttribute("maxlength", String(QUERY_MAX));
      ui.find.setAttribute("placeholder", "Search titles, summaries and logs");
      ui.find.setAttribute("aria-label", "Search ideas");
      ui.reader.setAttribute("tabindex", "-1");
      var list = el("section", "list");
      list.setAttribute("aria-label", "Ideas");
      add(list, ui.stale, add(el("div", "tools"), ui.find, ui.tabs, ui.sub), ui.rows);
      put(host, [add(el("div", "prow"), ui.projects, ui.maps), add(el("div", "desk"), list, ui.reader), reader.card()]);
      ui.reader.addEventListener("scroll", function () { reader.scrolled(); });
      ui.find.addEventListener("input", onSearch);
      ui.rows.addEventListener("scroll", function () {
        var r = ui.rows;
        listTop = r.scrollTop;
        if (view.n < shown.length && r.scrollTop + r.clientHeight > r.scrollHeight - 400) { view.n += PAGE; paint(); }
      });
    }

    function top() { view.n = PAGE; listTop = 0; ui.rows.scrollTop = 0; }

    function setProject(p) {
      view.p = p;
      top();
      if (current && p !== null && current.project !== p) { env.location.hash = "#/ideas"; route(env.location.hash); return; }
      paint();
    }

    function paintProjects() {
      var count = function (p) {
        return m.items.filter(function (i) {
          return i.place === "open" && (p === null || i.project === p) && included(i, view);
        }).length;
      };
      put(ui.projects, [null].concat(m.projects).map(function (p) {
        var slot = p === null ? undefined : own(m.slots, p);
        var b = button(slot ? "is-s" + slot : "", (p === null ? "All projects" : p) + " ", "project:" + p,
                       function () { setProject(p); });
        add(b, el("small", "", count(p) + " open"));
        if (view.p === p) b.setAttribute("aria-current", "true");
        return b;
      }));
    }

    /* SPEC-0817: the "System map" links of the chosen project, or of every project with a map */
    function paintMaps() {
      var all = (m && m.doc.maps) || {}, names = Object.keys(all).sort(function (a, b) { return a.localeCompare(b); });
      if (view.p !== null) names = own(all, view.p) ? [view.p] : [];
      ui.maps.classList.toggle("hidden", !names.length);
      if (!names.length) { put(ui.maps, []); return; }
      var box = el("span", "sysmaps");
      if (view.p === null) add(box, el("span", "cap", "System map"));
      names.forEach(function (p) {
        var a = link("sysmap", maps.href(p), "map:" + p);
        a.textContent = view.p === null ? p : "System map";
        add(box, a);
      });
      put(ui.maps, [box]);
    }

    function row(i) {
      var r = i.row, a = link("row", "#/ideas/" + i.id, "row:" + i.id);
      var n = r.open_questions;
      var meta = add(el("span", "mm"), pillNode(i), view.p === null ? tag(i.project) : null, el("span", "", pair(r)),
        has(r.priority) ? el("span", "pr", "Priority " + r.priority) : null,
        n ? el("span", "q", n + " open " + (n === 1 ? "question" : "questions")) : null);
      var when = el("span", "age", age(r.updated, env.now()) || age(r.created, env.now()));
      when.setAttribute("title", "last changed");
      add(a, el("span", "t", i.title), add(el("span", "m"), meta, when));
      if (current === i) { a.setAttribute("aria-current", "true"); currentRow = a; }
      return add(el("li"), a);
    }

    function paintList() {
      var list = listing(m, view);
      view.care = list.care;
      if (!view.care) view.g = list.group;
      shown = list.shown;
      put(ui.tabs, BUCKETS.map(function (b) {
        var t = button("", b[1] + " ", "tab:" + b[0], function () { view.b = b[0]; view.g = null; view.care = null; top(); paint(); });
        add(t, el("b", "", list.counts[b[0]]));
        t.setAttribute("aria-pressed", String(!view.care && view.b === b[0]));
        return t;
      }));
      var sub = [];
      groupKeys = list.groups.map(function (g) { return g.key; });
      if (list.groups.length > 1) {
        var gs = el("div", "gs");
        gs.setAttribute("role", "group");
        gs.setAttribute("aria-label", "State");
        list.groups.forEach(function (g) {
          var b = button("pill p-" + g.key, g.name + " " + g.count, "group:" + g.key, function () {
            view.g = view.g === g.key ? null : g.key; top(); paint();
          });
          b.setAttribute("aria-pressed", String(view.g === g.key));
          add(gs, b);
        });
        if (view.g) add(gs, button("more", "Show all", "group:", function () { view.g = null; top(); paint(); }));
        sub.push(gs);
      }
      list.boxes.forEach(function (x) {
        var box = keep(el("input"), "include:" + x.cls);
        box.setAttribute("type", "checkbox");
        box.checked = !!view.inc[x.cls];
        box.addEventListener("change", function () { view.inc[x.cls] = !!box.checked; paint(); });
        sub.push(add(el("label"), box, el("span", "", "Include " + x.count + " " + x.words)));
      });
      if (list.filters.length) {
        var care = el("div", "gs");
        care.setAttribute("role", "group");
        care.setAttribute("aria-label", "What nw did");
        list.filters.forEach(function (x) {
          var b = button("pill", x.name + " " + x.count, "care:" + x.key, function () {
            view.care = view.care === x.key ? null : x.key; top(); paint();
          });
          b.setAttribute("aria-pressed", String(view.care === x.key));
          add(care, b);
        });
        sub.push(care);
      }
      put(ui.sub, sub);
      var rows = shown.slice(0, view.n).map(row);
      if (!rows.length) {
        var name = BUCKETS.filter(function (b) { return b[0] === view.b; })[0][1].toLowerCase();
        rows = [el("li", "empty", view.q.trim()
          ? "No " + name + " idea has \u201c" + view.q + "\u201d. The numbers above show where it matches." : "No ideas here.")];
        /* SPEC-0869: under the empty list, not under a search that found nothing */
        var step = view.q.trim() || !opts.firstStep ? null : N.firstStep(doc, opts.firstStep());
        if (step) add(rows[0], step);
      }
      put(ui.rows, rows);
    }

    function backBar() {
      var back = link("back", "#/ideas", "back");
      var arrow = el("span", "", "\u2190");
      arrow.setAttribute("aria-hidden", "true");
      var to = add(el("span"), el("span", "", "Back to "), el("span", "wide", "recent changes"), el("span", "slim", "the list"));
      return add(el("div", "bar"), add(back, arrow, to));
    }

    /* SPEC-0789: one idea's view. It stays while that idea is open, and the control placed in it
       is never moved: an open preview, a message and the focus survive a redraw */
    function ideaSheet(id) {
      if (sheet && sheet.id === id) return sheet;
      sheet = { id: id, bar: null, box: el("div", "idea"), acts: el("div", "acts"), open: el("a", "act-run") };
      sheet.open.textContent = "Open its run";
      return sheet;
    }

    /* `host` holds `before`, `stays`, `after`; a stay already there is not taken out */
    function around(host, stays, before, after) {
      stays = stays.filter(Boolean);
      Array.prototype.slice.call(host.children).forEach(function (c) { if (stays.indexOf(c) < 0) host.removeChild(c); });
      stays.forEach(function (s) { if (s.parentNode !== host) host.appendChild(s); });
      var first = host.children[0];
      before.forEach(function (n) { if (!n) return; if (first) host.insertBefore(n, first); else host.appendChild(n); });
      after.forEach(function (n) { if (n) host.appendChild(n); });
    }

    /* `i` is the list's row, or null when the list has none for the address */
    function ideaView(i) {
      var parts = ideaSheet(i ? i.id : wanted), acting = null;
      var names = i && add(el("div", "names"), tag(i.project), el("b", "", pair(i.row)), pillNode(i));
      var read = reader.nodes(i, m, names, keep), run = null, node = null;
      if (i && !read.gone) {
        var live = liveRun(i.row);
        if (live) {
          parts.open.href = "#/c/" + encodeURIComponent(live.id);
          run = keep(parts.open, "open-run");
        }
        if (opts.queueControl) {
          /* asked on each paint: the roadmap may have taken `onApplied` in between */
          var on = offered(i.row), control = opts.queueControl(i.id, added);
          control.offer(on);
          if (on || control.shows()) node = control.node;
        }
        if (opts.careControl) {
          var forms = careForms(i.row), mine = opts.careControl(i.id, added);
          mine.offer(forms);
          if (forms.length || mine.shows()) acting = mine.node;
        }
      }
      around(parts.acts, [acting, node], [read.why, run].concat(read.copy), []);
      around(parts.box, [parts.acts.children.length ? parts.acts : null], read.before, read.after);
      return parts.box;
    }

    /* SPEC-0789: the control's `onApplied` */
    function added() {
      if (busy) stale = true;                       /* the answer in flight may predate the add */
      else load();
    }

    /* the reader's content. An idea view already there is not taken out and put back */
    function paintReader() {
      if (mapAt) {
        sheet = null;
        put(ui.reader, mapNodes());
        return;
      }
      if (!wanted) {
        sheet = null;
        put(ui.reader, overview());
        return;
      }
      var box = ideaView(current);
      if (box.parentNode === ui.reader) keep(sheet.bar.children[0], "back");
      else put(ui.reader, [sheet.bar = backBar(), box]);
    }

    function go(hash) {
      env.location.hash = hash;
      route(env.location.hash);
    }

    function backHash() { return "#/ideas" + (lastIdea ? "/" + lastIdea : ""); }

    /* SPEC-0800: the map in place of the reader */
    function mapNodes() {
      var bar = backBar(), back = bar.children[0];
      if (lastIdea) {
        back.href = backHash();
        back.children[1].textContent = "Back to " + lastIdea;
      }
      return [bar, mapView.nodes(m, keep)];
    }

    function overview() {
      var now = env.now(), last = "";
      var feed = el("div", "act"), count = 0;
      var SAID = { specced: "got a spec", "nw-closed": "closed by nw", "nw-asks": "nw asks" };
      (m.doc.activity || []).forEach(function (a) {
        var counted = a.kind === "nw-checked";           /* SPEC-0894: of a project, not one idea */
        var i = counted ? null : m.byId.get(a.id);
        if ((!counted && !i) || count >= 40 || (view.p !== null && (counted ? a.project : i.project) !== view.p)) return;
        var d = day(a.when, now), at = String(a.when).slice(11, 16);
        if (d !== last) add(feed, el("h3", "", d));
        last = d;
        add(feed, counted
          ? add(el("div", "checked"), el("time", ""), el("span", "st"), el("span", "n", a.text), tag(a.project))
          : add(link("", "#/ideas/" + i.id, "act:" + count), el("time", "", at === "00:00" ? "" : at),
              el("span", "st", own(SAID, a.kind) || a.kind), el("span", "n", i.title), el("span", "st", pair(i.row))));
        count += 1;
      });
      if (!count) add(feed, el("p", "muted", "Nothing among the last 60 changes."));
      var moved = (m.doc.projects || []).filter(function (p) { return p.key !== "all"; });
      var max = Math.max.apply(null, [1].concat(moved.map(function (p) { return p.new_recent; }), moved.map(function (p) { return p.built_recent; })));
      var move = el("div", "move");
      var bar = function (cls, n, word) {
        var fill = el("i", cls);
        fill.style.width = (70 * n / max) + "%";
        return add(el("span"), fill, el("span", "", n + " " + word));
      };
      moved.forEach(function (p) {
        if (!(p.new_recent || p.built_recent) || (view.p !== null && p.label !== view.p)) return;
        add(move, tag(p.label), add(el("div", "bars"), bar("new", p.new_recent, "new"), bar("blt", p.built_recent, "built")));
      });
      if (!move.children.length) add(move, el("span", "muted", "No new or built ideas."));
      var title = "What changed lately" + (view.p === null ? "" : " in " + view.p);
      return [add(el("div", "over"), el("h1", "", title),
                  add(el("div", "cols"), feed, add(el("section"), el("h2", "", "Last 7 days"), move)))];
    }

    function paint() {
      if (!open) return;
      var active = doc.activeElement, key = active && active.nwKey;
      var readerTop = ui.reader.scrollTop || 0, across = ui.projects.scrollLeft || 0;
      keyed = new Map();
      currentRow = null;
      var line = m ? oldData(m.doc, env.now()) || retrying : "";
      ui.stale.textContent = line;
      ui.stale.classList.toggle("hidden", !line);
      if (doc.body) doc.body.classList.toggle("reading", !!(m && (wanted || mapAt)));   /* a phone shows the list's words until then */
      if (!m) {
        shown = [];
        sheet = null;
        put(ui.projects, []); paintMaps(); put(ui.tabs, []); put(ui.sub, []); put(ui.reader, []);
        put(ui.rows, [el("li", "empty", problem === "loading" ? "Loading the ideas\u2026" : problem)]);
        return;
      }
      paintProjects();
      paintMaps();
      paintList();
      reader.select(current ? current.id : wanted);
      reader.hide();
      mapView.select(mapAt);
      paintReader();
      if (wanted) reader.after();
      if (mapAt) mapView.after();
      /* another view of the map starts at its top; a selection or a redraw keeps the place */
      var shows = mapAt ? mapView.key() : null;
      if (mapAt && shows !== mapShown) readerTop = 0;
      mapShown = shows;
      ui.rows.scrollTop = listTop;
      ui.reader.scrollTop = readerTop;
      ui.projects.scrollLeft = across;
      var node = key && keyed.get(key);
      if (node) node.focus({ preventScroll: true });
      if (wanted) reader.settle();
    }

    /* what the address asks for is made visible: project, tab, its class's box, search, state filter */
    function show() {
      current = m && wanted ? m.find(wanted) : null;
      doc.title = current ? current.id + " \u00b7 nightwright" : "nightwright";
      if (!current) return;
      if (view.p !== null && current.project !== view.p) view.p = current.project;
      if (view.care && listing(m, view).shown.indexOf(current) < 0) view.care = null;
      if (listing(m, view).shown.indexOf(current) < 0) {
        view.g = null;
        view.b = current.place;
        if (current.cls) view.inc[current.cls] = true;
        if (!matches(current, view)) { view.q = ""; view.ids = null; ui.find.value = ""; }
      }
      var at = listing(m, view).shown.indexOf(current);
      if (at >= view.n) view.n = at + 40;
    }

    function settle() {
      paint();
      /* a phone hides the list while an idea is open: it then has no box and reads scrolled to 0 */
      if (currentRow && currentRow.scrollIntoView && ui.rows.clientHeight > 0) {
        currentRow.scrollIntoView({ block: "nearest" });
        listTop = ui.rows.scrollTop || 0;
      }
    }

    function clear() {
      if (timer !== null) { env.clearTimeout(timer); timer = null; }
    }
    function arm(ms) {
      clear();
      if (open && env.visibility() !== "hidden") timer = env.setTimeout(function () { timer = null; load(); }, ms);
    }

    async function load() {
      if (!open || busy || env.visibility() === "hidden") return;
      clear();
      busy = true;
      var mine = gen, res, body = null, wait = REFRESH_MS;
      try {
        var r = await opts.request("/api/ideas", etag ? { "If-None-Match": etag } : {});
        res = r.res; body = r.val;
      } catch (e) { res = { status: 0 }; }
      if (mine !== gen) return;
      busy = false;
      var changed = false, revealed = false;
      if (res.status === 200 && body && Array.isArray(body.ideas)) {
        etag = res.headers ? res.headers.get("ETag") : null;
        var fresh = body.rev === undefined || body.rev !== listRev;
        listRev = body.rev;
        m = model(body);
        if (view.p !== null && m.projects.indexOf(view.p) < 0) view.p = null;
        changed = true;
        retrying = "";
        if (view.q.trim()) search();
        if (reveal) { reveal = false; revealed = true; show(); }
        else current = wanted ? m.find(wanted) : null;
        reader.listed(fresh);
        mapView.listed();
      } else if (res.status === 304) {
        changed = retrying !== "";
        retrying = "";
        if (view.q.trim() && !view.ids) search();   /* an answer lost by leaving the view */
        reader.listed(false);
        mapView.listed();
      } else {
        var after = res.status === 503 && res.headers ? Number(res.headers.get("Retry-After")) : 0;
        if (after > 0) wait = after * 1000;
        var said = body && body.loading ? "loading"
          : "Can't load the ideas: " + (body && body.error ? body.error : res.status || "no answer");
        changed = m ? retrying === "" && said !== "loading" : problem !== said;
        problem = said;
        if (m && said !== "loading") retrying = said + ". The list shown may be old.";
      }
      if (revealed) settle();                       /* the address's row is scrolled to */
      else if (changed) paint();
      if (stale) { stale = false; load(); return; }
      arm(wait);
    }

    async function search() {
      var q = view.q, mine = gen;
      if (!open || !q.trim()) return;
      var res, body = null;
      try {
        var r = await opts.request("/api/ideas/search?q=" + encodeURIComponent(cut(q)) + "&ids=1", {});
        res = r.res; body = r.val;
      } catch (e) { return; }
      if (mine !== gen || q !== view.q || res.status !== 200 || !body || !Array.isArray(body.ids)) return;
      view.ids = new Set(body.ids);
      paint();
    }

    function onSearch() {
      view.q = String(ui.find.value || "");
      view.ids = null;                              /* an answer is for one query */
      top();
      paint();
      if (searchTimer !== null) env.clearTimeout(searchTimer);
      searchTimer = view.q.trim() ? env.setTimeout(function () { searchTimer = null; search(); }, SEARCH_MS) : null;
    }

    /* the view's part of the router; true while the ideas page is open */
    function route(hash) {
      var at = maps.address(hash);
      var found = at ? [] : /^#\/ideas(?:\/([^&/]*))?$/.exec(String(hash || ""));
      var was = open;
      open = !!found;
      if (doc.body) doc.body.classList.toggle("ideas", open);
      var host = doc.getElementById("ideas");
      if (host) host.classList.toggle("hidden", !open);
      if (!open) {
        if (was) {
          clear();
          if (searchTimer !== null) { env.clearTimeout(searchTimer); searchTimer = null; }
          gen += 1;
          busy = false;
          reader.close();
          mapView.close();
          mapShown = null;
          if (doc.body) doc.body.classList.remove("reading");
          doc.title = "nightwright";
        }
        return false;
      }
      if (!ui) build();
      wanted = found[1] || null;
      mapAt = at;
      if (!at) lastIdea = wanted;                   /* what the map's "Back" returns to */
      reveal = !!wanted && !(m && m.find(wanted));  /* shown when a list first has it */
      if (m) show();
      else doc.title = number(wanted) ? wanted + " \u00b7 nightwright" : "nightwright";
      if (!at) ui.reader.scrollTop = 0;
      settle();
      if (!was) load();
      return true;
    }

    function visibility(hidden) {
      if (!open) return;
      if (hidden) { clear(); reader.pause(); } else load();
    }

    function onKey(ev) {
      if (!open || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      var from = ev.target && (ev.target.tagName || ev.target.tag);
      var typing = from && /^(input|textarea|select)$/i.test(from) &&
        !(ev.target.getAttribute && ev.target.getAttribute("type") === "checkbox");
      if (ev.key === "Escape") {
        if (typing) ev.target.blur();
        else if (mapAt) go(backHash());
        else if (wanted) go("#/ideas");
        return;
      }
      if (typing) return;
      if (ev.key === "/") {
        if (ev.preventDefault) ev.preventDefault();
        ui.find.focus();
      } else if (!m) return;
      else if (ev.key === "j" || ev.key === "k") {
        var at = shown.indexOf(current);
        var next = shown[at < 0 ? 0 : Math.max(0, Math.min(shown.length - 1, at + (ev.key === "j" ? 1 : -1)))];
        if (!next) return;
        var held = doc.activeElement, onRow = !!held && /^row:/.test(held.nwKey || "");
        env.location.hash = "#/ideas/" + next.id;
        route(env.location.hash);
        var row = onRow && keyed.get("row:" + next.id);      /* the focus goes with the selection */
        if (row) row.focus({ preventScroll: true });
      } else if (ev.key === "[" || ev.key === "]") {
        var all = [null].concat(m.projects);
        setProject(all[(all.indexOf(view.p) + (ev.key === "]" ? 1 : -1) + all.length) % all.length]);
      }
    }
    doc.addEventListener("keydown", onKey);

    /* SPEC-0869: the page's first step changed */
    function repaint() { if (open) paint(); }

    return { route: route, visibility: visibility, repaint: repaint };
  }

  var api = { createIdeas: createIdeas, offered: offered, epicEntry: epicEntry, model: model, listing: listing,
              pill: pill, pair: pair, liveRun: liveRun, day: day, matches: matches, oldData: oldData,
              BUCKETS: BUCKETS, GROUPS: GROUPS };
  if (typeof window !== "undefined") window.nwIdeas = api;
  else module.exports = api;
})();
