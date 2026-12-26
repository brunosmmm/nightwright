exec(open('patch-labels.py').read().split("t=(S/'app.js')")[0])
sub('home.js',
 ('i + ", no spec yet"','i + " / no spec yet"'),(': s;\n}\nfunction nwPj',': "no idea / " + s;\n}\nfunction nwPj'),
 ('var qid = q.id.replace(", no spec yet", "");\n    long = long.replace(", no spec yet", ""); short = String(short).replace(", no spec yet", "");','var qid = q.id;'),
 ('aged("mu", age, "", " ago" + cost)])]) :','aged("mu", age, "", cost, function (s) { return s === null ? "" : s >= 3600 ? Math.floor(s / 3600) + "h" : Math.floor(s / 60) + "m"; })])]) :'))
sub('home.js',('el("span", "qid" + nwPj(d.project), shortId(d) + ','el("span", "qid" + nwPj(d.project), shortId(d).replace("no spec yet", "no spec") + '))
sub('app.js',
 ('? ", no spec yet" : "")).replace(','? " / no spec yet" : "")).replace('),
 ('(specNo(r.id) + (','((/ /.test(specNo(r.id)) || /^IDEA|:/.test(r.id) ? "" : "no idea / ") + specNo(r.id) + ('),
 # route: one project
 ('  function routeRoad() {\n    var open = routeIsRoad();\n    if (open === rd.open) return;','''  function roadProject() {
    var m = /^#\\/roadmap\\/([^&\\/]+)/.exec(String(env.location.hash || ""));
    return m ? decodeURIComponent(m[1]) : null;
  }
  function routeRoad() {
    var open = routeIsRoad();
    if (open && rd.open && rd.view && rd.last && rd.shown !== roadProject()) {
      rd.view.selected = null; patchRoad(planRoad(rd.last)); drawLines(); return;
    }
    if (open === rd.open) return;'''),
 ('  function patchRoad(plan) {','''  /* MOCKUP: split by project; chains first, then what stands alone, then epics to close */
  function byProject(m) {
    var rowAt = new Map(m.specs.map(function (r) { return [r.key, r]; }));
    var want = roadProject(), out = [], names = [];
    m.rows.forEach(function (r) { if (names.indexOf(r.project) < 0) names.push(r.project); });
    function count(p, s) { return m.specs.filter(function (r) { return r.project === p && r.section === s; }).length; }
    var ideasOf = {};
    (rd.ideas || []).forEach(function (i) { (ideasOf[i.project] = ideasOf[i.project] || []).push(i); if (names.indexOf(i.project) < 0) names.push(i.project); });
    names.sort(function (a, b) { return count(b, "parked") - count(a, "parked") || m.rows.filter(function (r) { return r.project === b; }).length - m.rows.filter(function (r) { return r.project === a; }).length || (ideasOf[b] || []).length - (ideasOf[a] || []).length; });
    m.projects = names.map(function (p) { return { name: p, parked: count(p, "parked"), running: count(p, "running"), queued: count(p, "queued"), ideas: (ideasOf[p] || []).length, rows: m.rows.some(function (r) { return r.project === p; }) }; });
    m.want = want;
    function heat(ids) {
      return Math.max.apply(null, ids.map(function (k) { return { parked: 3, running: 2, queued: 1 }[rowAt.get(k).section] || 0; }).concat(0));
    }
    m.projects.forEach(function (p) {
      if (want ? want !== p.name : !p.rows) return;
      out.push({ key: "pj:" + p.name, type: "heading", project: p });
      var alone = [], notes = new Map();
      var lanes = m.lanes.filter(function (l) { return l.type === "project" && l.epic.project === p.name; });
      lanes.filter(function (l) {
        if (l.graph.edges.length) return true;
        l.ids.forEach(function (k) { alone.push(k); notes.set(k, "Epic " + shortName(l.epic) + ", " + l.epic.progress.finished + " of " + l.epic.progress.total); });
        return false;
      }).sort(function (a, b) { return heat(b.ids) - heat(a.ids); }).forEach(function (l) { out.push(l); });
      m.lanes.filter(function (l) { return l.type === "loose"; }).forEach(function (l) {
        var mine = l.ids.filter(function (k) { return rowAt.get(k).project === p.name; });
        var tied = mine.filter(function (k) { return l.solo.indexOf(k) < 0; });
        alone = mine.filter(function (k) { return l.solo.indexOf(k) >= 0; }).concat(alone);
        if (tied.length) out.push({ key: "loose:" + p.name, type: "loose", ids: tied, solo: [], graph: lanesLib.layout(m.specs, tied) });
      });
      alone.sort(function (a, b) { return heat([b]) - heat([a]); });
      if (alone.length) out.push({ key: "alone:" + p.name, type: "alone", ids: alone, solo: alone, notes: notes, graph: { columns: [], edges: [] } });
      m.lanes.filter(function (l) { return l.type === "closing"; }).forEach(function (l) {
        var cards = l.cards.filter(function (c) { return c.epic.project === p.name; });
        if (cards.length) out.push({ key: "closing:" + p.name, type: "closing", cards: cards });
      });
      if (p.ideas && (p.rows || want)) out.push({ key: "ideas:" + p.name, type: "ideas", ideas: ideasOf[p.name] });
    });
    if (!want && m.projects.some(function (p) { return !p.rows; })) out.push({ key: "only", type: "only", projects: m.projects.filter(function (p) { return !p.rows; }) });
    m.lanes = out;
    return m;
  }
  function roadNav(m) {
    var nav = el("nav", "road-nav");
    nav.setAttribute("aria-label", "Project");
    [{ name: null }].concat(m.projects).forEach(function (p) {
      var a = el("a", p.name ? "pj-" + p.name.toLowerCase().replace(/[^a-z]/g, "") : "", p.name || "All projects");
      a.setAttribute("href", "#/roadmap" + (p.name ? "/" + encodeURIComponent(p.name) : ""));
      if (p.name === m.want) a.setAttribute("aria-current", "page");
      if (p.name && !p.rows) a.classList.add("is-quiet");
      if (p.parked) a.appendChild(el("span", "road-need", p.parked + " parked"));
      nav.appendChild(a);
    });
    var pick = el("select", "road-pick");
    pick.setAttribute("aria-label", "Project");
    [{ name: null }].concat(m.projects).forEach(function (p) {
      var o = el("option", "", (p.name || "All projects") + (p.name ? ", " + ([p.parked && p.parked + " parked", p.running && p.running + " running"].filter(Boolean).join(", ") || p.ideas + " ideas") : ""));
      o.value = p.name || ""; if (p.name === m.want) o.selected = true; pick.appendChild(o);
    });
    pick.addEventListener("change", function () { env.location.hash = "#/roadmap" + (pick.value ? "/" + encodeURIComponent(pick.value) : ""); });
    nav.appendChild(pick);
    return nav;
  }
  /* a fixed three rows of small blocks, newest first; the rest by typing or paging, never by a longer page */
  function paintIdeas(lane, spec) {
    var v = lane.ideas;
    if (!v) {
      v = lane.ideas = { page: 0, only: "ideas", find: el("input", "idea-find"), tabs: el("span", "idea-tabs"), grid: el("div", "idea-grid"), foot: el("div", "idea-foot") };
      v.find.setAttribute("type", "search"); v.find.setAttribute("placeholder", "Find an idea"); v.find.setAttribute("aria-label", "Find an idea");
      v.find.addEventListener("input", function () { v.page = 0; draw(); });
      v.bar = el("div", "idea-bar"); v.bar.appendChild(v.find); v.bar.appendChild(v.tabs);
    }
    v.list = spec.ideas;
    function draw() {
      var q = v.find.value.trim().toLowerCase(), size = window.innerWidth <= 760 ? 6 : v.list.length <= 20 ? 20 : 15;
      var hits = v.list.filter(function (i) { return (q || (v.only === "follow" ? i.follow : !i.follow && (v.only === "ideas" || i.explored))) && (!q || (i.id + " " + i.title).toLowerCase().indexOf(q) >= 0); });
      var f = v.list.filter(function (i) { return i.follow; }).length, n = v.list.filter(function (i) { return i.explored && !i.follow; }).length;
      v.tabs.replaceChildren.apply(v.tabs, [["ideas", "Ideas " + (v.list.length - f)], ["explored", "Explored " + n]].concat(f ? [["follow", "Review follow-ups " + f]] : []).map(function (t) {
        var b = button(t[1], "idea-tab", function () { v.only = t[0]; v.page = 0; draw(); }); b.setAttribute("aria-pressed", String(v.only === t[0])); return b; }));
      v.grid.replaceChildren.apply(v.grid, hits.slice(v.page * size, (v.page + 1) * size).map(function (i) {
        var d = el("div", "idea" + (i.explored ? " is-explored" : "")); d.title = i.title + ". " + (i.explored ? "Explored" : "Just noted") + ", last changed " + i.updated;
        d.appendChild(el("span", "road-id", i.id)); d.appendChild(el("span", "idea-t", i.title)); return d; }));
      if (!hits.length) v.grid.appendChild(el("p", "muted", "No idea matches."));
      var last = Math.max(0, Math.ceil(hits.length / size) - 1);
      function step(text, by, off) { var b = button(text, "idea-step", function () { v.page += by; draw(); }); b.disabled = off; return b; }
      v.foot.replaceChildren.apply(v.foot, hits.length > size ? [step("Newer", -1, v.page === 0), el("span", "muted", (v.page * size + 1) + " to " + Math.min(hits.length, (v.page + 1) * size) + " of " + hits.length), step("Older", 1, v.page >= last)] : []);
    }
    draw();
    return [v.bar, v.grid, v.foot];
  }
  function roadKey() {
    var key = el("p", "road-key muted");
    [["k-arrow", "must finish first"], ["k-run", "running"], ["k-park", "parked"], ["k-go", "nothing in its way"], ["k-new", "not started"], ["k-idea", "idea"]].forEach(function (k) {
      var s = el("span"); s.appendChild(el("i", k[0])); s.appendChild(doc.createTextNode(k[1])); key.appendChild(s);
    });
    return key;
  }
  function patchRoad(plan) {
    rd.last = plan.d;
    if (rd.shown !== roadProject() || !rd.seen) { rd.seen = true; if (roadProject()) rd.view.open.add("ideas:" + roadProject()); }
    rd.shown = roadProject();'''),
 ('var view = roadView(), model = roadModel(d),','var view = roadView(), model = byProject((rd.ideas = d.ideas, roadModel(d))),'),
 ('var lanes = new Map(), nodes = [view.first];','var lanes = new Map(), nodes = [roadNav(m), view.first, roadKey()];'),
 ('      if (spec.type === "project") head = paintProject(lane, spec, plan);','''      if (spec.type === "heading") {
        var p = spec.project;
        setCls(lane.box, "road-lane road-proj");
        setCls(lane.title, "pj pj-" + p.name.toLowerCase().replace(/[^a-z]/g, ""));
        setLine(lane.counts, [p.running && p.running + " running", p.parked && p.parked + " parked", p.queued && p.queued + " queued"].filter(Boolean).join(", ") || (p.rows ? "nothing running" : "nothing running or queued, " + p.ideas + (p.ideas === 1 ? " idea" : " ideas")));
        setKids(lane.head, [lane.title, lane.counts]); setKids(lane.box, [lane.head]); nodes.push(lane.box); return;
      }
      if (spec.type === "alone") { lane.box.classList.add("road-alone"); }
      if (spec.type === "only") {
        var only = el("div", "road-only"); only.appendChild(el("b", "", "Nothing running or queued"));
        spec.projects.forEach(function (p) {
          var a = el("a", p.name === "No project" ? "pj" : "pj pj-" + p.name.toLowerCase().replace(/[^a-z]/g, ""), String(p.ideas));
          a.setAttribute("href", "#/roadmap/" + encodeURIComponent(p.name)); only.appendChild(a);
        });
        nodes.push(only); return;
      }
      if (spec.type === "ideas") {
        setKids(lane.head, paintPlain(lane, "Ideas without a spec", (function (f) { return String(spec.ideas.length - f); })(spec.ideas.filter(function (i) { return i.follow; }).length)));
        setKids(lane.body, paintIdeas(lane, spec)); setKids(lane.box, [lane.head, lane.body]); nodes.push(lane.box); return;
      }
      if (spec.type === "closing") { lane.box.classList.add("road-closing"); }
      if (spec.type === "project") head = paintProject(lane, spec, plan);
      else if (spec.type === "alone") head = paintPlain(lane, "No dependencies", plural(spec.ids.length, "item", "items") + ", in no order");'''),
 ('plural(spec.ids.length, "spec", "specs"))','"Not part of an epic")'),
 ('[plural(m.closable, "epic", "epics"),\n        m.waiting ? m.waiting + " waiting" : "", m.unready ? m.unready + " not ready" : ""]\n        .filter(Boolean).join(", "));','[plural(spec.cards.filter(function (c) { return closable(c.epic); }).length, "epic", "epics") + " ready", spec.cards.some(function (c) { return !closable(c.epic); }) ? "1 waiting" : ""].filter(Boolean).join(", "));'),
 ('"Epics ready to close", [','"Epics to close", ['),
 ('paintBlock(e, r, plan.model.held, inLane, sources);\n','paintBlock(e, r, plan.model.held, inLane, sources, spec.notes && spec.notes.get(key));\n'),
 ('function paintBlock(e, r, held, inLane, sources) {','function paintBlock(e, r, held, inLane, sources, note) {'),
 ('    if (n >= 2) parts.push(["road-holds", "Holds up " + n]);','    if (note) parts.push(["road-mark", note]);\n    if (n >= 1 && !inTheWay(r)) parts.push(["road-holds", "Holds up " + n]);'),
 ('tone(r, !inTheWay(r) && !liveState(r)) +\n           (n ? " road-h" + Math.min(n, 6) : ""));','tone(r, !inTheWay(r) && !liveState(r) && r.section !== "stopped" && r.section !== "idea") + (r.section === "idea" ? " is-idea" : "") + (n && !inTheWay(r) ? " is-blocker" : ""));'),
 ('    e.button.setAttribute("aria-pressed", "false");\n    e.button.addEventListener("click", function (ev) {\n      if (rd.view.selected === e) select(null);','''    e.button.setAttribute("aria-pressed", "false");
    function peek(on) {
      if (!rd.view || rd.view.selected || !e.data || e.data.kind === "epic") return;
      var lit = on ? lanesLib.chain(rd.view.specs, e.data.key) : new Set(), many = lit.size > 1;
      rd.view.rows.forEach(function (o) { o.button.classList.toggle("is-lit", many && lit.has(o.data.key)); });
      $("road-list").classList.toggle("is-picking", many);
      drawLines();
      var tip = $("road-tip") || el("div"), r = e.data;
      tip.id = "road-tip"; tip.setAttribute("role", "tooltip");
      if (!on) { tip.remove(); return; }
      function names(ids) { return ids.map(specNo).join(", ") || "nothing"; }
      tip.replaceChildren(el("b", "", r.title || r.id), el("p", "", stateWords(r) + (r.parent ? ", in epic " + r.parent.title : ", no epic")),
        el("p", "", "Waits for: " + names(r.needs)), el("p", "", "Holds up: " + names(r.frees_ids)));
      doc.body.appendChild(tip);
      var b = e.button.getBoundingClientRect();
      tip.style.left = Math.max(8, Math.min(b.left, window.innerWidth - 348)) + "px";
      tip.style.top = (b.bottom + tip.offsetHeight + 12 > window.innerHeight ? b.top - tip.offsetHeight - 8 : b.bottom + 8) + "px";
    }
    e.button.addEventListener("mouseenter", function () { peek(true); });
    e.button.addEventListener("mouseleave", function () { peek(false); });
    e.button.addEventListener("focus", function () { peek(true); });
    e.button.addEventListener("blur", function () { peek(false); });
    e.button.addEventListener("click", function (ev) {
      peek(false);
      if (rd.view.selected === e) select(null);'''))
sub('app.js',
 ('paths.push([d, lit], ["M"','var hot = edge.from.button.classList.contains("is-blocker");\n      paths.push([d, lit, hot], ["M"'),
 ('" " + (y2 + 4), lit]);','" " + (y2 + 4), lit, hot]);'),
 ('      if (p[1]) path.classList.add("is-lit");','      if (p[1]) path.classList.add("is-lit");\n      if (p[2]) path.classList.add("is-hot");'),
 ('setCls(lane.box, "road-lane" + (open','setCls(lane.box, "road-lane" + (/^alone:/.test(key) ? " road-alone" : /^closing:/.test(key) ? " road-closing" : /^ideas:/.test(key) ? " road-closing road-ideas" : "") + (open'))
sub('app.js',('var specs = rows.filter(function (r) { return r.kind !== "epic"; });','var specs = rows.filter(function (r) { return r.kind !== "epic"; });\n    var built = specs.filter(function (r) { return r.section !== "idea"; });'),
 ('var clear = specs.filter(','var clear = built.filter('),('var waiting = m.specs.length - m.clear;','var waiting = m.specs.filter(function (r) { return r.section !== "idea"; }).length - m.clear;'),
 ('  function stateWords(r) {','  function stateWords(r) {\n    if (r.section === "idea") return "Idea";'))
css='''
#road-list button.is-idea { background: var(--bg); border: 1.5px dotted var(--grey); }
.road-key .k-idea { background: var(--bg); border-style: dotted; }
/* MOCKUP */
.pj, [class*="pj-"] { --pj: var(--grey); }
.pj-metatools { --pj: light-dark(#145a5e, #96dee5) !important; }
.pj-boardwright { --pj: light-dark(#394183, #8296dc) !important; }
.pj-comfortassistant { --pj: light-dark(#481200, #efc0a6) !important; }
.pj-ratosbar { --pj: light-dark(#3f4205, #e7f7aa) !important; }
.pj-jerome { --pj: light-dark(#056ea3, #71c0fb) !important; }
.pj-pwrctl { --pj: light-dark(#5b224b, #d5a1c8) !important; }
.pj.pj-jerome::before { content: "jerome"; } .pj.pj-pwrctl::before { content: "pwrctl"; }
.pj.pj-jerome::before, .pj.pj-pwrctl::before { font-size: 11.5px; }
.pj::before { content: "No project"; display: inline-block; padding: 0 6px; margin-right: 7px; border-radius: 4px;
  font-size: 11.5px; line-height: 17px; font-weight: 600; color: var(--card); background: var(--pj); }
.pj.pj-metatools::before { content: "Meta-Tools"; } .pj.pj-boardwright::before { content: "boardwright"; }
.pj.pj-comfortassistant::before { content: "comfort-assistant"; } .pj.pj-ratosbar::before { content: "RatosBar"; }
body.home .need-bar .pj::before { background: var(--c-on-wait); color: var(--pj); }
body.home:not(.phone) .need-bar > .el { grid-column: 1 / -1; }
body.home:not(.phone) .need-bar .bt { grid-row: 2; }
body.home .qid { color: var(--muted); }
body.home .tx .el.sm { margin-top: 3px; }
body.home.phone .tx .el.sm { white-space: normal; }
body.home.phone button.q { height: auto !important; min-height: 48px; padding-top: 4px; padding-bottom: 4px; }
body.home.phone :has(> button.q) { grid-auto-flow: row !important; grid-template-columns: minmax(0, 1fr) !important; grid-auto-rows: auto !important; grid-template-rows: none !important; height: auto !important; }
#road-tip b { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; }
body.is-run .ident-label.pj { margin-right: 0; }
.road-epic { display: block; font-weight: 400; }
.road-id.pj::before { content: none; }               /* the project heading above says it */
.road-nav { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 10px; }
.road-nav a { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; padding: 0 12px; border-radius: 6px; border: 1.5px solid var(--line); color: var(--fg); text-decoration: none; font-weight: 600; }
.road-nav a[class*="pj-"] { border-color: var(--pj); }
.road-nav a[aria-current] { background: var(--fg); color: var(--card); border-color: var(--fg); }
.road-nav a[class*="pj-"][aria-current] { background: var(--pj); border-color: var(--pj); }
.road-need { font-size: .8rem; padding: 0 6px; border-radius: 4px; color: var(--c-on-wait); background: var(--c-wait); }
.road-key { display: flex; flex-wrap: wrap; gap: 4px 18px; margin: 0 0 10px; font-size: .85rem; }
.road-key i { display: inline-block; width: 18px; height: 12px; margin-right: 6px; border-radius: 3px; vertical-align: -1px; border: 1.5px solid var(--grey); }
.road-key .k-arrow { width: 22px; height: 6px; border: 0; border-bottom: 2px solid var(--fg); border-radius: 0; vertical-align: 4px; position: relative; }
.road-key .k-arrow::after { content: ""; position: absolute; right: 0; top: 3px; border: 4px solid transparent; border-left: 7px solid var(--fg); border-right: 0; }
.road-key .k-run { border: 3px solid var(--c-ok); } .road-key .k-new { border-style: dashed; }
.road-key .k-park { border-color: var(--c-wait); background: color-mix(in srgb, var(--c-wait) 12%, var(--card)); }
.road-key .k-go { border-color: var(--c-ok); background: color-mix(in srgb, var(--c-ok) 12%, var(--card)); }
.road-lane.road-proj { display: block; padding: 10px 0; border-top: 3px solid var(--fg); position: sticky; top: 45px; z-index: 4; background: var(--card); }
.road-proj .road-head { display: flex; align-items: center; gap: 6px; }
#road-list .road-proj h3 { font-size: 0; }
.road-proj h3.pj::before { font-size: 1.05rem; line-height: 1.6; padding: 1px 12px; }
.road-proj + .road-lane { border-top: 0; padding-top: .5rem; }
.road-block .road-title { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.road-lines path { stroke: var(--grey); }
.road-lines path.is-hot { stroke: var(--fg); stroke-width: 3; }
#road-list button.is-blocker { border-width: 2.5px; }
.road-alone .road-solo { grid-template-columns: repeat(auto-fill, minmax(min(235px, 100%), 1fr)); gap: 8px; }
#road-list .road-closing button.road-fold { display: inline-block; min-height: 32px; width: max-content; }
.road-closing:not(.is-open) .road-body { display: none; }
.road-closing .road-cards { gap: 8px; }
/* folded groups take one line */
#road-list .road-closing { grid-template-columns: minmax(0, 1fr); padding: .5rem 0; }
#road-list .road-closing .road-head { display: flex; align-items: center; gap: 12px; }
#road-list .road-closing .road-fold { order: 3; }
#road-list .road-closing .road-counts { margin: 0; }
.road-nav a.is-quiet { font-weight: 400; color: var(--muted); border-color: var(--line); }
.road-pick { display: none; }
.idea-bar { display: flex; flex-wrap: wrap; gap: 8px 14px; margin: 4px 4px 10px; }
.idea-find { font: inherit; color: var(--fg); background: var(--card); border: 1px solid var(--grey); border-radius: 6px; min-height: 36px; padding: 0 10px; width: 240px; }
.idea-tabs { display: flex; gap: 4px; }
#road-list .idea-tab, #road-list .idea-step { font: inherit; font-size: .88rem; min-height: 36px; padding: 0 11px; border-radius: 6px; border: 1px solid var(--line); background: none; color: var(--fg); }
#road-list .idea-tab[aria-pressed="true"] { background: var(--fg); color: var(--card); }
#road-list .idea-step:disabled { opacity: .4; cursor: default; }
.idea-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 6px; padding: 0 4px; }
.road-only { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; padding: 12px 0; border-top: 3px solid var(--fg); }
.road-only a { display: inline-flex; align-items: center; min-height: 36px; color: var(--muted); text-decoration: none; }
.road-only a:hover { text-decoration: underline; }
#road-list .road-closing .road-fold { flex: none; white-space: nowrap; }
#road-list .road-closing .road-head > h3 { flex: none; }
#road-list .road-nav a[aria-current] { color: var(--card); }
.idea { display: flex; flex-direction: column; padding: 5px 9px; border-radius: 6px; background: var(--bg); min-height: 60px; }
.idea-t { font-size: .86rem; line-height: 1.35; padding-bottom: 1px; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.idea-foot { display: flex; align-items: center; gap: 12px; margin: 8px 4px 4px; }
#road-tip { position: fixed; z-index: 20; max-width: 340px; padding: 10px 13px; border-radius: 8px; background: var(--card); color: var(--fg); border: 1px solid var(--fg); font-size: .88rem; }
#road-tip p { margin: 4px 0 0; }
@media (max-width: 760px) { .road-nav a { display: none !important; } .road-pick { display: block; width: 100%; min-height: 44px; font: inherit; font-weight: 600; color: var(--fg); background: var(--card); border: 1.5px solid var(--grey); border-radius: 6px; padding: 0 10px; } .idea-grid { grid-template-columns: minmax(0, 1fr); } .idea-find { width: 100%; min-height: 44px; } #road-list .idea-tab, #road-list .idea-step { min-height: 44px; } .road-lane.road-proj { position: static; } .road-col:nth-child(4) { margin-left: 16px; } .road-col:nth-child(5) { margin-left: 32px; } .road-nav a { min-height: 44px; } #road-tip { display: none; } }
'''
(S/'app.css').write_text((S/'app.css').read_text()+css)
