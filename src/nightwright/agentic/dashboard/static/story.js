/* SPEC-0973: the story page (#/story/<project>): what finished in a period and what went wrong,
   from GET /api/story. It asks POST /api/story/write for the story it shows and reads again while
   one is written. Every server text is set as textContent; colors are classes.
   SPEC-0975: it also holds that data for the "While you were away" line of the main page. */
"use strict";
(function () {

var SVG_NS = "http://www.w3.org/2000/svg";
var POLL_MS = 5000, SHORT_MS = 36 * 3600000, HALF_MS = 1800000, DAY_MS = 86400000;
var UNREAD = "nw could not read the story data.";
var AWAY = "away";

function list(v) { return Array.isArray(v) ? v : []; }
function isErr(v) { return !!v && typeof v === "object" && !Array.isArray(v) && typeof v.error === "string"; }
function counted(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
function hm(t) {
  return new Date(t).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })
    .replace(":00", "").replace(/\s/g, " ").toLowerCase();
}
function weekday(t) { return new Date(t).toLocaleDateString("en-US", { weekday: "short" }); }
function date(t) { return new Date(t).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }); }
function midnight(t) { return new Date(new Date(t).setHours(0, 0, 0, 0)).getTime(); }

/* the project the address names, null off the story page */
function routeProject(hash) {
  var m = /^#\/story\/([^&]*)$/.exec(String(hash || ""));
  if (!m) return null;
  try { return decodeURIComponent(m[1]); } catch (e) { return m[1]; }
}

/* h: {doc, env, read() -> Promise of {res, val}, write(project, period) -> Promise,
   hide() -> Promise of {status}, view() -> the home page's view or null, answer(key, button),
   navigate(hash), moved() when the line's height changed} */
function createStory(h) {
  var doc = h.doc, env = h.env;
  var want = null, data = null, failed = false, fresh = false;
  var chosen = null, sel = null;     /* the period picked here; the chosen story's key */
  var shown = null, pending = {};    /* the story on show; per asked story: "posting" | "reading" */
  var inflight = false, again = false, timer = null, painted = null, nodes = null;
  /* the line: is the main page on show; the rows asked for since the last visit; the stories read
     after a write; visits on their way; a visit settled and not yet read; hides done */
  var onMain = false, asked = {}, answered = {}, holds = 0, renew = false, hides = 0;
  var lineSig = null, lineHeight = 0, lineNodes = null;

  function $(id) { return doc.getElementById(id); }
  function el(tag, cls, text) {
    var e = doc.createElement(tag);
    if (cls) cls.split(" ").forEach(function (c) { e.classList.add(c); });
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function add(e, kids) { kids.forEach(function (k) { if (k) e.appendChild(k); }); return e; }
  function button(cls, key, text, fn) {
    var b = el("button", cls, text);
    b.setAttribute("type", "button");
    b.setAttribute("data-k", key);
    if (fn) b.addEventListener("click", fn);
    return b;
  }
  function shape(tag, attrs, text) {
    var e = doc.createElementNS(SVG_NS, tag);
    Object.keys(attrs).forEach(function (k) { e.setAttribute(k, String(attrs[k])); });
    if (text !== undefined) e.textContent = text;
    return e;
  }

  /* ---- what is shown ---- */

  function model() {
    var periods = data.periods || {};
    var has = function (k) { return !!periods[k] && Object.keys(periods[k].projects || {}).indexOf(want) >= 0; };
    var period = chosen || (has("away") ? "away" : "week");
    if (!periods[period]) period = "week";
    var p = periods[period] || { projects: {} };
    var names = Object.keys(p.projects || {});
    var name = names.indexOf(want) >= 0 ? want : names[0] || null;
    var from = Date.parse(p.from), to = Date.parse(p.to);
    return { period: period, p: p, names: names, name: name, project: name === null ? null : p.projects[name],
             from: from, to: to, short: to - from <= SHORT_MS, away: !!periods.away };
  }

  function needsIn(view, name) {
    var snap = view.snap;
    return view.needs.filter(function (n) {
      var item = n.e || n.p;
      var row = list(snap.needs_you).concat(list(snap.active))
        .filter(function (r) { return r.campaign === item.campaign; })[0] || {};
      var id = item.identity || row.identity;
      return ((id && id.project) || item.project || row.project) === name;
    });
  }

  /* the stories of a project, the smaller items last; none without a story */
  function groups(project) {
    var story = project.story;
    if (!story) return [];
    var out = list(story.stories).map(function (s, i) {
      return { key: "s:" + list(s.items)[0], headline: s.headline, text: s.text, items: s.items, cls: "st-t" + (i % 5) };
    });
    var small = story.smaller || {};
    if (list(small.items).length) {
      out.push({ key: "small", headline: counted(small.items.length, "smaller item"), text: small.text,
                 items: small.items, cls: "st-t5", small: true });
    }
    return out;
  }

  /* ---- reading and asking ---- */

  function ask() {
    if (want === null || !fresh || !data) return;
    var m = model();
    var key = m.project && m.project.items.length >= 2 ? m.name + "\n" + m.period : null;
    if (key === shown) return;
    shown = key;
    if (key === null) return;
    pending[key] = "posting";
    var done = function () { pending[key] = "reading"; read(); };
    h.write(m.name, m.period).then(done, done);
  }

  /* a row per project that finished something while the user was away; null: no line */
  function awayProjects() {
    if (!data || !data.line || !data.line.show) return null;
    var p = ((data.periods || {}).away || {}).projects;
    return p && Object.keys(p).length ? p : null;
  }

  function askLine() {
    var ps = awayProjects();
    Object.keys(ps || {}).forEach(function (name) {
      if (ps[name].items.length < 2 || asked[name]) return;
      asked[name] = true;
      var key = name + "\n" + AWAY;
      pending[key] = "posting";
      var done = function () { pending[key] = "reading"; read(); };
      h.write(name, AWAY).then(done, done);
    });
  }

  function read() {
    if (holds) return;                 /* the visit on its way reads when it ends */
    if (inflight) { again = true; return; }
    var covers = Object.keys(pending).filter(function (k) { return pending[k] === "reading"; });
    var renews = renew, since = hides;
    renew = false;
    inflight = true;
    h.read().then(function (r) {
      if (r.res.status !== 200 || !r.val || !r.val.periods) throw new Error("unread");
      data = r.val;
      failed = false;
      if (since !== hides) {           /* sent before a Hide: it must not bring the line back */
        data.line = { show: false };
        again = true;
      }
      if (renews) { shown = null; asked = {}; }
      covers.forEach(function (k) {
        if (pending[k] === "reading") { delete pending[k]; answered[k] = true; }
      });
    }).catch(function () { failed = !data; }).then(function () {
      inflight = false;
      fresh = true;
      update();
      if (again) { again = false; read(); }
    });
  }

  function writing() {
    if (!data) return false;
    if (want === null) {
      var ps = onMain && awayProjects();
      return !!ps && Object.keys(ps).some(function (name) {
        return ps[name].items.length >= 2 &&
          (ps[name].state === "writing" || pending[name + "\n" + AWAY] === "reading");
      });
    }
    var m = model();
    return !!m.project && (m.project.state === "writing" || pending[m.name + "\n" + m.period] === "reading");
  }

  function arm() {
    if (!writing()) { disarm(); return; }
    if (timer === null) timer = env.setTimeout(function () { timer = null; read(); }, POLL_MS);
  }
  function disarm() {
    if (timer !== null) { env.clearTimeout(timer); timer = null; }
  }

  function update() {
    if (want !== null) { ask(); paint(); }
    else if (onMain) { askLine(); paintLine(); }
    else return;
    arm();
  }

  /* ---- the line on the main page ---- */

  function said(project, key) {
    var of = function (item) { return item.now || item.title; };
    if (project.items.length === 1) return of(project.items[0]);
    if (project.story) return project.story.opening;
    if (project.state === "writing") return "The story is being written…";
    if (!answered[key]) return "";
    return of(project.items.reduce(function (a, b) {
      return Date.parse(b.merged_at) > Date.parse(a.merged_at) ? b : a;
    }));
  }

  function awayTimes(away) {
    var from = Date.parse(away.from), to = Date.parse(away.to), long = to - from > DAY_MS;
    var at = function (t) { return (long ? weekday(t) + " " : "") + hm(t); };
    return at(from) + " to " + at(to);
  }

  function hide() {
    h.hide().then(function (r) {
      if (r.status !== 200) return;
      hides++;
      if (data) data.line = { show: false };
      update();
    });
  }

  function lineRow(row) {
    var line = el("p", "aw-say", row.say);
    line.setAttribute("title", row.say);
    var color = typeof row.slot === "number" ? "pj-s" + (row.slot + 1) : "pj-none";   /* slots are 0-7, .pj-sN 1-8 */
    return add(el("div", "aw"), [
      el("span", "aw-pj " + color, row.name), el("span", "aw-c", counted(row.count, "item")), line,
      button("aw-read", "away:read:" + row.name, "Read", function () {
        h.navigate("#/story/" + encodeURIComponent(row.name));
      })]);
  }

  function paintLine() {
    var host = $("h-away");
    if (!host) return;
    var ps = awayProjects();
    var rows = Object.keys(ps || {}).map(function (name) {
      return { name: name, slot: ps[name].slot, count: ps[name].items.length,
               say: said(ps[name], name + "\n" + AWAY) };
    });
    var sig = JSON.stringify(ps ? [data.away, rows] : null);
    if (sig === lineSig) return;
    lineSig = sig;
    if (!lineNodes) {
      lineNodes = { when: el("small"), rows: el("div", "aw-rows") };
      add(host, [add(el("div", "aw-hd"), [el("b", "", "While you were away"), lineNodes.when]),
                 lineNodes.rows, button("aw-hide", "away:hide", "Hide", hide)]);
    }
    var active = doc.activeElement;
    var focus = active && host.contains && host.contains(active) ? active.getAttribute("data-k") : null;
    var scroll = lineNodes.rows.scrollTop;
    lineNodes.when.textContent = ps ? awayTimes(data.away) : "";
    fill(lineNodes.rows, rows.map(lineRow));
    show(host, !!ps);
    lineNodes.rows.scrollTop = scroll;
    if (focus) focusOn(focus, host);
    var high = host.offsetHeight || 0;
    if (high !== lineHeight) { lineHeight = high; h.moved(); }
  }

  /* ---- drawing ---- */

  function skeleton() {
    if (nodes) return nodes;
    nodes = { tabs: el("nav", "st-tabs"), when: el("p", "st-when"), say: el("h1"), seg: el("div", "st-seg"),
              msg: el("p", "st-msg"), chart: el("section", "st-box st-chart"), ct: el("h2"),
              plot: el("div", "st-plot"), list: el("section", "st-box st-list"), side: el("section", "st-box st-side") };
    nodes.tabs.setAttribute("aria-label", "Project");
    nodes.seg.setAttribute("role", "group");
    nodes.seg.setAttribute("aria-label", "Period");
    nodes.list.setAttribute("aria-label", "Stories");
    nodes.side.setAttribute("aria-live", "polite");
    nodes.head = add(el("div", "st-head"), [add(el("div", "st-title"), [nodes.when, nodes.say]), nodes.seg]);
    add(nodes.chart, [nodes.ct, nodes.plot]);
    add($("story"), [nodes.tabs, nodes.head, nodes.msg, nodes.chart, nodes.list, nodes.side]);
    return nodes;
  }

  /* compared as text: a key holds server text, which a selector would have to escape */
  function focusOn(key, host) {
    var node = Array.from((host || $("story")).querySelectorAll("[data-k]"))
      .filter(function (n) { return n.getAttribute("data-k") === key; })[0];
    if (node) node.focus({ preventScroll: true });
  }

  function show(node, on) { node.classList[on ? "remove" : "add"]("hidden"); }
  function fill(node, kids) { node.replaceChildren.apply(node, kids.filter(Boolean)); }

  /* what a redraw depends on: a read that changes none of it redraws nothing */
  function signature(m, view) {
    if (!m) return JSON.stringify([want, failed]);
    var pauses = list(m.p.pauses).map(function (p) {
      return [p[0] === m.p.from ? "" : p[0], Math.floor(Date.parse(p[1]) / 300000)];
    });
    return JSON.stringify([want, m.period, m.name, sel, fresh, pending[m.name + "\n" + m.period] || null, m.away,
      m.short, m.names.map(function (n) {
        return [n, m.p.projects[n].items.length, m.p.projects[n].slot, view ? needsIn(view, n).length : null];
      }),
      /* beyond 36 hours no span is shown, and one cut at the period's start moves on every read */
      m.project && !m.short && m.project.wrong ?
        Object.assign({}, m.project, { wrong: m.project.wrong.map(function (w) { return w.text; }) }) : m.project,
      m.short ? pauses : null, $("story").clientWidth || 0,
      view ? [needsIn(view, m.name).map(function (n) {
        var x = n.e || n.p;
        return [n.key, x.question || (x.park || {}).reason || ""];
      }), unread(view)] : null]);
  }

  function unread(view) {
    var inbox = view.snap.inbox || {};
    return isErr(inbox) || isErr(inbox.escalations) || isErr(inbox.parks);
  }

  function paint() {
    var n = skeleton();
    var m = data ? model() : null, view = h.view();
    if (m && sel !== null && !(m.project && groups(m.project).some(function (g) { return g.key === sel; }))) sel = null;
    var sig = signature(m, view);
    if (sig === painted) return;
    painted = sig;
    var active = doc.activeElement;
    var focus = active && $("story").contains(active) ? active.getAttribute("data-k") : null;
    var scrolls = [n.list.scrollTop, n.side.scrollTop];
    var some = !!(m && m.project);
    [n.tabs, n.chart, n.list, n.side].forEach(function (x) { show(x, some); });
    show(n.head, !!m);
    show(n.msg, !some);
    if (!m) {
      n.msg.textContent = failed ? UNREAD : "Loading";
    } else {
      drawSeg(n, m);
      if (!some) {
        n.when.textContent = "";
        n.say.textContent = "";
        n.msg.textContent = m.period === "away" ? "Nothing finished since you left." : "Nothing finished in the last 7 days.";
      } else {
        drawTabs(n, m, view);
        drawHead(n, m);
        drawList(n, m);
        drawSide(n, m, view);
        drawChart(n, m);     /* last: it takes its width from the laid-out page */
      }
    }
    n.list.scrollTop = scrolls[0];
    n.side.scrollTop = scrolls[1];
    if (focus) {
      focusOn(focus);
    }
  }

  function drawSeg(n, m) {
    fill(n.seg, [["away", "Since you left"], ["week", "Last 7 days"]].map(function (x) {
      var b = button("", "period:" + x[0], x[1], function () { chosen = x[0]; sel = null; update(); });
      b.setAttribute("aria-pressed", String(x[0] === m.period));
      if (x[0] === "away" && !m.away) b.setAttribute("disabled", "");
      return b;
    }));
  }

  function drawTabs(n, m, view) {
    fill(n.tabs, m.names.map(function (name) {
      var p = m.p.projects[name];
      var b = button("st-tab pj-s" + (p.slot + 1), "tab:" + name, null, function () {
        chosen = m.period;
        sel = null;
        h.navigate("#/story/" + encodeURIComponent(name));
      });
      if (name === m.name) b.setAttribute("aria-current", "page");
      return add(b, [el("span", "", name), el("span", "st-count", p.items.length),
                     view && needsIn(view, name).length ? el("span", "st-q", "needs you") : null]);
    }));
  }

  function times(m) {
    if (!m.short) return date(m.from) + " to " + date(m.to);
    var two = midnight(m.from) !== midnight(m.to);
    var at = function (t) { return (two ? weekday(t) + " " : "") + hm(t); };
    return at(m.from) + " to " + at(m.to);
  }

  function drawHead(n, m) {
    n.when.textContent = times(m);
    n.say.textContent = m.project.story ? m.project.story.opening :
      m.name + ": " + counted(m.project.items.length, "item");
  }

  function drawChart(n, m) {
    var story = m.project.story, all = groups(m.project), of = {};
    all.forEach(function (g) { g.items.forEach(function (id) { of[id] = g; }); });
    var pauses = m.short ? list(m.p.pauses) : [];
    n.ct.textContent = m.short ?
      "When the items were finished" + (pauses.length ? " (gray: stopped by a usage limit)" : "") :
      "Items finished per day";
    var t0 = m.short ? new Date(new Date(m.from).setMinutes(0, 0, 0)).getTime() : midnight(m.from);
    var bin = function (t) {
      return m.short ? Math.floor((t - t0) / HALF_MS) : Math.round((midnight(t) - t0) / DAY_MS);
    };
    var count = Math.max(1, m.short ? Math.ceil((m.to - t0) / HALF_MS) : bin(m.to) + 1);
    var bins = [];
    for (var k = 0; k < count; k++) bins.push([]);
    m.project.items.forEach(function (item) {
      var at = bin(Date.parse(item.merged_at));
      bins[Math.max(0, Math.min(count - 1, at))].push(of[item.id] || null);
    });
    var w = n.plot.clientWidth || 360, high = 64, col = w / count;
    var max = Math.max.apply(null, bins.map(function (b) { return b.length; }).concat(1));
    var unit = (high - 16) / max, wide = Math.max(1, Math.min(m.short ? 22 : 72, col - (col > 8 ? 4 : 1)));
    var svg = shape("svg", { width: "100%", height: high + 20, role: "img",
                             "aria-label": "Finished items over time" + (story ? ", colored by story" : "") });
    var x = function (t) { return Math.max(0, Math.min(w, (t - t0) / (count * HALF_MS) * w)); };
    pauses.forEach(function (p) {
      var left = x(Date.parse(p[0])), rect = shape("rect", { class: "st-pause", x: left, y: 0,
                                                              width: x(Date.parse(p[1])) - left, height: high });
      rect.appendChild(shape("title", {}, "Usage limit, " + hm(p[0]) + " to " + hm(p[1])));
      svg.appendChild(rect);
    });
    var every = Math.max(1, Math.ceil(64 / col));
    bins.forEach(function (items, i) {
      var y = high, cx = (i + 0.5) * col;
      all.concat(null).forEach(function (g) {      /* stacked by story */
        var c = items.filter(function (it) { return it === g; }).length;
        if (!c) return;
        var tall = c * unit;
        y -= tall;
        var rect = shape("rect", { class: "st-mk " + (g ? g.cls : "st-t0") + (sel !== null && (!g || g.key !== sel) ? " dim" : ""),
                                   x: cx - wide / 2, y: y, width: wide, height: Math.max(1, tall - 2), rx: 2 });
        rect.appendChild(shape("title", {}, (g ? g.headline + ": " : "") + counted(c, "item")));
        svg.appendChild(rect);
      });
      if (!m.short && items.length) svg.appendChild(shape("text", { x: cx, y: y - 4, "text-anchor": "middle" }, String(items.length)));
      if (!m.short) svg.appendChild(shape("text", { class: "st-axis", x: cx, y: high + 16, "text-anchor": "middle" },
                                          weekday(t0 + i * DAY_MS + DAY_MS / 2)));
      else if (i % every === 0 && i * col <= w - 40)
        svg.appendChild(shape("text", { class: "st-axis", x: i * col, y: high + 16 }, hm(t0 + i * HALF_MS)));
    });
    fill(n.plot, [svg]);
  }

  function itemNode(m, item) {
    var link = el("a", "", item.name);
    link.href = "#/c/" + encodeURIComponent(item.id);
    link.setAttribute("data-k", "item:" + item.id);
    var at = (m.short ? "" : weekday(item.merged_at) + " ") + hm(item.merged_at);
    return add(el("div", "st-item"), [
      add(el("div", "st-id"), [link, el("span", "st-time", at)]),
      el("p", "st-now", item.now || item.title),
      item.before ? el("p", "st-was", "Before: " + item.before) : null,
      item.trouble ? el("p", "st-trouble", item.trouble) : null]);
  }

  function drawList(n, m) {
    var all = groups(m.project);
    if (!m.project.story) {
      var note = null;
      if (!m.project.single && fresh && !pending[m.name + "\n" + m.period]) {
        note = el("p", "st-note", m.project.state === "writing" ? "The story is being written…" : "No story could be written.");
      }
      fill(n.list, [note].concat(m.project.items.map(function (item) { return itemNode(m, item); })));
      return;
    }
    fill(n.list, all.map(function (g) {
      var b = button("st-story " + g.cls + (g.small ? " st-small" : ""), "story:" + g.key, null, function () {
        sel = sel === g.key ? null : g.key;
        update();
        n.side.scrollTop = 0;
      });
      b.setAttribute("aria-pressed", String(sel === g.key));
      return add(b, [el("i"), add(el("span", "st-words"), [el("strong", "", g.headline), el("span", "", g.text)]),
                     el("em", "", g.small ? "show" : counted(g.items.length, "item"))]);
    }));
  }

  function unchoose() {
    var key = sel;
    sel = null;
    update();
    focusOn("story:" + key);
  }

  function wrongNode(m) {
    var wrong = m.project.wrong;
    if (wrong === null || wrong === undefined) return el("p", "st-note", "nw could not read its records.");
    if (!wrong.length) return el("p", "st-note", "Nothing.");
    return add(el("ul"), wrong.map(function (w) {
      var spans = list(w.spans), at = "";
      if (m.short && spans.length >= 1 && spans.length <= 3) {
        at = " (" + spans.map(function (s) {
          return s[1] === null ? "since " + hm(s[0]) : hm(s[0]) + " to " + hm(s[1]);
        }).join(", ") + ")";
      }
      return el("li", "", w.text + at);
    }));
  }

  function needsNode(view, name) {
    if (!view) return el("p", "st-note", "Loading");
    var rows = needsIn(view, name).map(function (need) {
      var x = need.e || need.p;
      var b = button("st-btn", "need:" + need.key, need.e ? "Answer " + need.e.id : "Answer");
      b.setAttribute("data-pv", need.key);      /* home.js: a click here keeps a pinned panel */
      b.addEventListener("click", function () { h.answer(need.key, b); });
      return add(el("div", "st-ask"), [el("p", "", x.question || (x.park || {}).reason || ""), b]);
    });
    if (unread(view)) rows.push(el("p", "st-note", "Open questions are unavailable."));
    return rows.length ? add(el("div"), rows) : el("p", "st-note", "Nothing in this project.");
  }

  function drawSide(n, m, view) {
    var g = groups(m.project).filter(function (x) { return x.key === sel; })[0];
    n.side.classList[g ? "add" : "remove"]("sel");
    if (!g) {
      var auto = m.project.decided_auto;
      fill(n.side, [el("h2", "", "Needs you"), needsNode(view, m.name),
                    auto > 0 ? el("p", "st-auto", "Decided automatically: " + auto) : null,
                    el("h2", "", "What went wrong"), wrongNode(m)]);
      return;
    }
    var items = {};
    m.project.items.forEach(function (item) { items[item.id] = item; });
    fill(n.side, [add(el("div", "st-ph"), [el("h2", "", g.headline), button("st-close", "close", "Close", unchoose)])]
      .concat(g.items.filter(function (id) { return items[id]; })
        .map(function (id) { return itemNode(m, items[id]); })));
  }

  doc.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && want !== null && sel !== null) unchoose();
  });

  return {
    /* opens or leaves the page as the address says; true while it is open */
    route: function (hash) {
      var name = routeProject(hash), was = want;
      var host = $("story");
      if (!host) return false;
      want = name;
      if (name === null) {
        host.classList.add("hidden");
        disarm();
        return false;
      }
      host.classList.remove("hidden");
      if (was === null) {                /* the page opens */
        chosen = sel = shown = painted = null;
        fresh = false;
        update();
        read();
      } else if (was !== name) {
        sel = null;
        update();
      }
      return true;
    },
    update: update,      /* a snapshot: the "needs you" entries may have changed */
    /* whether the main page, and so the line, is on show */
    main: function (on) { onMain = on; update(); },
    /* the first read, unless the address or a visit already sees to it */
    load: function () { if ($("h-away") && !inflight) read(); },
    /* no story data is read before the visit ends; the read after it asks again */
    visit: function (promise) {
      holds++;
      var done = function () {
        holds--;
        renew = true;
        if (want !== null || $("h-away")) read();
      };
      promise.then(done, done);
    },
    redraw: function () { update(); }
  };
}

var api = { createStory: createStory, routeProject: routeProject };
if (typeof window !== "undefined") window.nwStory = api;
else module.exports = api;
})();
