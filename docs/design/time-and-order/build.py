"""Build the time-and-order mockup: the dashboard's own files, a few patches, captured data.

    python3 docs/design/time-and-order/build.py DATA_DIR OUT.html

DATA_DIR holds snapshot, roadmap, run, forecast and waits .json, captured from a live dashboard. They hold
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
     '''                                                  waitNodes(q, false)), TOM.lands(q.campaign) ? el("span", "sm mu nw1", TOM.lands(q.campaign)) : null)));'''),
    # hovers
    ('out.push(h4("Cost"), costRow(c), h4("Last moves"));',
     'out = out.concat(tomLand(c.campaign), tomTime(c.campaign)); out.push(h4("Cost"), costRow(c), h4("Last moves"));'),
    ('h4("Waits for")].concat(waits, h4("Place in the queue"),',
     'h4("Waits for")].concat(waits, tomLand(q.campaign), tomTime(q.campaign), h4("Place in the queue"),'),
    ('  var DRAW = {\n', '''  function tomLand(cid) {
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
      var s = TOM.sug, a = view.queue.filter(function (q) { return q.campaign.indexOf("IDEA-1798") === 0 || q.campaign.indexOf("IDEA-1789") === 0; })[0] || view.queue[0];
      function set(state) { return function () { s.state = state; close(false); draw(); }; }
      if (s.state === "applied") {
        return [h3("Order changed"), el("div", "r hd", who(a.identity, a.id).concat(el("span", "el", a.title))),
                el("div", "", "It now starts before everything else that is ready."), foot(btn("btn", "Undo", set("open")))];
      }
      return [h3("A better order"), el("div", "r hd", who(a.identity, a.id).concat(el("span", "el", a.title))),
        el("div", "", ["Move it from place ", el("b", "", a.pos), " to ", el("b", "", 1), "."]),
        h4("Why"), el("div", "", "It is ready, and two later items wait for it."),
        h4("What it saves"), el("div", "", "All three land about 25 minutes earlier. Nothing else lands later."),
        el("div", "sm mu tom-note", "Example text: suggestions are not built yet."),
        el("div", "foot tom-foot", [btn("btn pri", "Change the order", set("applied")), btn("btn", "Not this one", set("gone"))])];
    },
'''),
    # the queue's head, and the status line
    ('      if (more) head.appendChild(trig("", key, more + " more"));\n      var s = el("section"',
     '''      if (key === "list:q" && TOM.sug.state !== "gone") head.appendChild(el("span", "tom-order", trig("", "order:", TOM.sug.state === "applied" ? "Order changed" : "1 better order")));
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
body.home .dock h2 .tom-order button { margin-left: 14px; color: var(--fg); }
"""


def patched(name):
    text = (static / name).read_text()
    for old, new in {"home.js": HOME, "app.js": APP}.get(name, []):
        assert text.count(old) == 1, (name, text.count(old), old[:70])
        text = text.replace(old, new)
    return text.replace("</script", "<\\/script")


doc = {k: json.loads((data / f"{k}.json").read_text()) for k in ("snapshot", "roadmap", "run", "forecast", "waits")}
page = (static / "index.html").read_text().replace("__NW_CSRF__", "mock")
head = "<script>window.MOCK_DATA=" + json.dumps(doc).replace("</", "<\\/") + "</script><script>" + (here / "mock.js").read_text() + "</script>"
scripts = re.findall(r'<script src="/([\w.]+)"( defer)?></script>\n?', page)
page = re.sub(r'<script src="/[\w.]+"( defer)?></script>\n?', "", page)
page = page.replace('<link rel="stylesheet" href="/app.css">',
                    head + "<script>" + patched("theme.js") + "</script><style>" + (static / "app.css").read_text() + CSS + "</style>")
tail = "".join(f"<script>{patched(n)}</script>\n" for n, _ in scripts if n != "theme.js")
i = page.rindex("</body>")
pathlib.Path(sys.argv[2]).write_text(page[:i] + tail + page[i:])
