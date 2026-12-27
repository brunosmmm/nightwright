"""Build the time-and-order mockup: the dashboard's own files, a few patches, captured data.

    python3 docs/design/time-and-order/build.py DATA_DIR OUT.html

DATA_DIR holds snapshot, roadmap, run, forecast, waits and order .json, captured from a live dashboard. They hold
real idea text of every project, so neither they nor the built page is committed."""
import json
import pathlib
import re
import sys

here = pathlib.Path(__file__).parent
static = here.parents[2] / "src/nightwright/agentic/dashboard/static"
data = pathlib.Path(sys.argv[1])

HOME = [
    # card: the landing time at the right of its third line
    ('el("span", "el sm mu", c.hold ? tag : third),',
     'el("span", "r sm", [el("span", "el mu", c.hold ? tag : third), el("span", "sp mu nw1", TOM.lands(c.campaign) || "")]),'),
    ('d === "M" ? el("span", "el sm mu full", [third,', 'd === "M" ? el("span", "r sm mu full", [el("span", "el", [third,'),
    ('''        .filter(Boolean).join(", ")) : null,''',
     '''        .filter(Boolean).join(", ")), el("span", "sp nw1", TOM.lands(c.campaign) || "")]) : null,'''),
    # queue row, two lines and one line
    ('named.concat(el("span", "wl " + tone, waitNodes(q, true)))) :',
     'named.concat(el("span", "wl " + tone, waitNodes(q, true)), TOM.lands(q.campaign) ? el("span", "mu nw1 tom-land", TOM.lands(q.campaign)) : null)) :'),
    ('''                                                  waitNodes(q, false)))));''',
     '''                                                  waitNodes(q, false)), TOM.lands(q.campaign) ? el("span", "sm mu nw1", TOM.lands(q.campaign)) : null))), q);'''),
    # moving a row
    ('  var queue = queueWaits(snap, trouble.dead);', '  var queue = TOM.sorted(queueWaits(snap, trouble.dead));'),
    ('    return trig("q", q.key, [el("span", "n", q.pos), two ?', '    return drags(trig("q", q.key, [el("span", "n", q.pos), two ?'),
    ('          return trig("hd", q.key, [el("span", "n", q.pos)]', '          return drags(trig("hd", q.key, [el("span", "n", q.pos)]'),
    ('(q.kind === "you" ? "wt" : "mu"), wait)]));', '(q.kind === "you" ? "wt" : "mu"), wait)])), q);'),
    ('[place_, el("span", "sm", q.pos + " of " + m.total)]),', '[place_, el("span", "sm", q.pos + " of " + m.total)]), placeButtons(q, m.total),'),
    # hovers
    ('out.push(h4("Cost"), costRow(c), h4("Last moves"));',
     'out = out.concat(tomLand(c.campaign), tomTime(c.campaign)); out.push(h4("Cost"), costRow(c), h4("Last moves"));'),
    ('h4("Waits for")].concat(waits, h4("Place in the queue"),',
     'h4("Waits for")].concat(waits, tomLand(q.campaign), tomTime(q.campaign), h4("Place in the queue"),'),
    ('  var DRAW = {\n', '''  function again() { view = homeView(view.snap, last); draw(); }
  function moveTo(cid, pos) { TOM.move(view.queue, cid, pos); again(); }
  /* a queue row can be dragged to any place, in the panel and in the whole list */
  function drags(b, q) {
    b.setAttribute("data-cid", q.campaign);
    b.classList.add("tom-drag");
    b.addEventListener("pointerdown", function (e) {
      if (e.button || phone()) return;
      var x = e.clientX, y = e.clientY, ghost = null, over = null;
      function row(ev) {
        for (var n = doc.elementFromPoint(ev.clientX, ev.clientY); n; n = n.parentNode) if (n.getAttribute && n.getAttribute("data-cid")) return n;
        return null;
      }
      function mark_(n) { if (over) over.classList.remove("tom-over", "tom-under"); over = n && n !== b ? n : null;
        if (over) over.classList.add(posOf(over) > q.pos ? "tom-under" : "tom-over"); }
      function posOf(n) { return view.queue.filter(function (r) { return r.campaign === n.getAttribute("data-cid"); })[0].pos; }
      function move(ev) {
        if (!ghost) {
          if (Math.abs(ev.clientX - x) + Math.abs(ev.clientY - y) < 6) return;
          stopTimer(); if (!$("h-pv").contains(b)) close(false);
          ghost = el("div", "tom-ghost", q.title); $("h-body").appendChild(ghost); b.classList.add("tom-gone");
        }
        stopTimer(); ev.preventDefault();
        ghost.style.left = ev.clientX + 12 + "px"; ghost.style.top = ev.clientY + 10 + "px";
        mark_(row(ev));
      }
      function end(ev) {
        doc.removeEventListener("pointermove", move); doc.removeEventListener("pointerup", end); doc.removeEventListener("pointercancel", end); doc.removeEventListener("keydown", esc, true);
        if (!ghost) return;
        ghost.remove(); b.classList.remove("tom-gone");
        var to = over && ev && ev.type === "pointerup" ? posOf(over) : 0;
        mark_(null);
        function swallow(c) { c.preventDefault(); c.stopPropagation(); }
        doc.addEventListener("click", swallow, true); setTimeout(function () { doc.removeEventListener("click", swallow, true); }, 0);
        if (to) moveTo(q.campaign, to);
      }
      function esc(k) { if (k.key === "Escape") { k.stopPropagation(); end(null); } }
      doc.addEventListener("pointermove", move); doc.addEventListener("pointerup", end); doc.addEventListener("pointercancel", end); doc.addEventListener("keydown", esc, true);
    });
    return b;
  }
  function placeButtons(q, total) {
    function one(text, to) { var b = btn("btn", text, function () { moveTo(q.campaign, to); }); if (to === q.pos) b.disabled = true; return b; }
    return [el("div", "r tom-do", [one("First", 1), one("Up", Math.max(1, q.pos - 1)), one("Down", Math.min(total, q.pos + 1)), one("Last", total)]),
      q.target ? el("div", "sm mu", "It keeps waiting for the work above, wherever it stands.") : null];
  }
  function tomLand(cid) {
    var t = TOM.lands(cid), no = TOM.noTime(cid);
    return t ? [h4("Expected to land"), el("div", "", el("b", "", t.replace("lands ", "")))]
      : no ? [h4("Expected to land"), el("div", "mu", "No time yet: something ahead of it is parked")] : [];
  }
  function tomBars(work, wait, causes) {
    var top = Math.max(work, wait, 1);
    return kv([[el("span", "", "Working"), gauge(work / top * 100, "t wide"), el("b", "sm", TOM.dur(work))],
               [el("span", "", "Waiting"), gauge(wait / top * 100, "wide tom-wait"), el("b", "sm", TOM.dur(wait))]]
      .concat(causes.map(function (c) {
        return [el("span", "sm mu tom-in", c[0]), gauge(c[1] / top * 100, "wide tom-wait"), el("span", "sm mu", TOM.dur(c[1]))];
      })));
  }
  function tomTime(cid) {
    var w = TOM.waits[cid];
    return w ? [h4("Time so far"), tomBars(w.totals.work_s, w.totals.wait_s, TOM.causes(w.totals.causes))] : [];
  }
  var DRAW = {
    waits: function () {
      var by = TOM.today(), out = [h3("Where the time went today")];
      Object.keys(by).sort().forEach(function (p) {
        out.push(el("div", "r hd tom-proj", tag(p)), tomBars(by[p].work, by[p].wait, TOM.causes(by[p].causes)));
        if (by[p].turn >= 60) out.push(el("div", "sm mu", TOM.dur(by[p].turn) + " waiting their turn behind other work, not counted"));
      });
      out.push(el("div", "sm mu tom-note", "Parked time is not counted either."));
      return out.concat(foot());
    },
    order: function () {
      var open_ = TOM.suggestions();
      if (!open_.length) return [h3("Suggestions"), el("div", "mu", "None left."), foot()];
      function name(ref) {
        var q = view.queue.filter(function (x) { return x.campaign.indexOf(ref) === 0; })[0], c = q || view.cards.filter(function (x) { return x.campaign.indexOf(ref) === 0; })[0];
        var d = c ? null : view.delivered.filter(function (x) { return x.campaign.indexOf(ref) === 0; })[0];
        if (d) return el("span", "r hd tom-one", (d.identity ? who(d.identity, shortId(d)) : [el("b", "", ref)]).concat([el("span", "el", titleOf(d))]));
        return el("span", "r hd tom-one", c ? who(c.identity, c.id).concat([el("span", "el", c.title)]) : [el("b", "", ref)]);
      }
      var rows = open_.map(function (s) {
        var add_ = s.rule === "add_wait", files = /change the same files: (.*)/.exec(s.reason), e = s.estimate;
        return el("div", "tom-sug", [name(s.target), el("div", "sm", add_ ? "should wait for" : "does not need to wait for"), name(s.other),
          el("div", "sm mu", add_ && files ? "Both change " + files[1] + ", so side by side they would collide."
            : add_ ? s.reason : "They share no files, and neither needs the other."),
          e && e.before_s - e.after_s > 60 ? el("div", "sm", "The whole queue finishes about " + TOM.dur(e.before_s - e.after_s) + " sooner.") : null,
          el("div", "r tom-do", [btn("btn pri", add_ ? "Let it wait" : "Stop waiting", function () { TOM.answer(s, "done"); draw(); }),
                                 btn("btn", "Not this one", function () { TOM.answer(s, "no"); draw(); })])]);
      });
      return [h3(rows.length === 1 ? "1 suggestion" : rows.length + " suggestions"), el("div", "tom-list", rows), foot()];
    },
    mine: function () {
      return [h3("You changed the order"), el("div", "ls", TOM.moves().map(function (m) {
        var q = view.queue.filter(function (x) { return x.campaign === m.campaign; })[0];
        return q ? el("div", "r hd", who(q.identity, q.id).concat([el("span", "el grow", q.title), el("span", "sm mu nw1", "from " + m.from + " to " + q.pos)])) : null;
      })), el("div", "sm mu tom-note", "nw does not change an order you set."),
        el("div", "foot tom-foot", [btn("btn pri", "Undo the last move", function () { TOM.undo(); again(); }),
                                    btn("btn", "Undo all", function () { TOM.reset(); again(); })])];
    },
'''),
    # the queue's head, and the status line
    ('      if (more) head.appendChild(trig("", key, more + " more"));\n      var s = el("section"',
     '''      if (key === "list:q" && TOM.moves().length) head.appendChild(el("span", "tom-order", trig("", "mine:", "You changed the order")));
      if (key === "list:q" && TOM.suggestions().length) head.appendChild(el("span", "tom-order", trig("", "order:", TOM.suggestions().length + (TOM.suggestions().length === 1 ? " suggestion" : " suggestions"))));
      if (more) head.appendChild(trig("", key, more + " more"));
      var s = el("section"'''),
    ('    if (isErr(snap.totals)) fact("cost:"',
     '''    var tw = TOM.today(), a = 0, b = 0;
    Object.keys(tw).forEach(function (p) { a += tw[p].work; b += tw[p].wait; });
    fact("waits:", "", ["held up ", el("b", "", Math.round(b / (a + b || 1) * 100) + "%")]);
    if (isErr(snap.totals)) fact("cost:"'''),
]
APP = [
    ('[el("b", "", i.wall)]),',
     '[el("b", "", i.wall), TOM.waits[dv.cid] ? el("span", "muted", " " + TOM.dur(TOM.waits[dv.cid].totals.wait_s) + " of it waiting") : ""]),'),
    ('''" · not in the total" : "")));
      });
      return out;''', '''" · not in the total" : "")));
      });
      var tw = TOM.waits[dv.cid];
      if (tw) {
        out.push(el("h3", "", "Waiting " + TOM.dur(tw.totals.wait_s)));
        TOM.causes(tw.totals.causes).forEach(function (c) { out.push(row(c[0].charAt(0).toUpperCase() + c[0].slice(1), TOM.dur(c[1]))); });
      }
      return out;'''),
    ('    if (words) parts.push(["road-state", words]);\n    if (b.row) marks',
     '''    var tl = b.row && TOM.lands(b.row.campaign || b.row.campaign_id) || TOM.lands(b.campaign);
    if (words) parts.push(["road-state", words + (tl ? ", " + tl : "")]);
    if (b.row) marks'''),
]
CSS = """
body.home .gauge.tom-wait i { background: var(--c-wait); }
body.home .tom-in { padding-left: 12px; }
body.home .tom-proj { margin: 10px 0 4px; }
body.home .tom-note { margin-top: 10px; }
body.home .meta .tom-land { margin-left: auto; padding-left: 8px; }
body.home #h-pv .tom-foot { display: flex; }
body.home .tom-drag { cursor: grab; }
body.home .tom-gone { opacity: .4; }
body.home .tom-drag { touch-action: none; user-select: none; }
body.home button.tom-over { box-shadow: inset 0 2px 0 var(--fg); border-radius: 0; }
body.home button.tom-under { box-shadow: inset 0 -2px 0 var(--fg); border-radius: 0; }
.tom-ghost { position: fixed; z-index: 90; pointer-events: none; max-width: 340px; padding: 6px 10px; border-radius: 5px;
  background: var(--card); border: 1px solid var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
body.home #h-pv:has(.tom-list) { width: 520px; max-width: calc(100vw - 16px); }
body.home .tom-list { max-height: 60vh; overflow-y: auto; }
body.home .tom-one { flex-wrap: nowrap; min-width: 0; }
body.home .tom-one .el { min-width: 0; }
body.home .tom-do { gap: 8px; margin: 8px 0 4px; }
body.home .tom-do button:disabled { opacity: .45; cursor: default; }
body.home .tom-sug { padding: 0 0 12px; margin: 0 0 12px; border-bottom: 1px solid var(--line, var(--border)); }
body.home .tom-sug:last-child { border: 0; margin: 0; }
body.home .dock h2 .tom-order button { margin-left: 14px; color: var(--fg); }
"""


def patched(name):
    text = (static / name).read_text()
    for old, new in {"home.js": HOME, "app.js": APP}.get(name, []):
        assert text.count(old) == 1, (name, text.count(old), old[:70])
        text = text.replace(old, new)
    return text.replace("</script", "<\\/script")


doc = {k: json.loads((data / f"{k}.json").read_text()) for k in ("snapshot", "roadmap", "run", "forecast", "waits", "order")}
page = (static / "index.html").read_text().replace("__NW_CSRF__", "mock")
head = "<script>window.MOCK_DATA=" + json.dumps(doc).replace("</", "<\\/") + "</script><script>" + (here / "mock.js").read_text() + "</script>"
scripts = re.findall(r'<script src="/([\w.]+)"( defer)?></script>\n?', page)
page = re.sub(r'<script src="/[\w.]+"( defer)?></script>\n?', "", page)
page = page.replace('<link rel="stylesheet" href="/app.css">',
                    head + "<script>" + patched("theme.js") + "</script><style>" + (static / "app.css").read_text() + CSS + "</style>")
tail = "".join(f"<script>{patched(n)}</script>\n" for n, _ in scripts if n != "theme.js")
i = page.rindex("</body>")
pathlib.Path(sys.argv[2]).write_text(page[:i] + tail + page[i:])
