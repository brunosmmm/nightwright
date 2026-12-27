"""Build the forecast-history mockup: the dashboard's own files, a few patches, captured data.

    python3 docs/design/forecast-history/build.py DATA_DIR OUT.html

DATA_DIR holds snapshot.json and roadmap.json, captured from a live dashboard (`/api/snapshot` and
`/api/roadmap`). They hold real idea text, so neither they nor the built page is committed."""
import json
import pathlib
import re
import sys

here = pathlib.Path(__file__).parent
static = here.parents[2] / "src/nightwright/agentic/dashboard/static"
data = pathlib.Path(sys.argv[1])

NAMES = [
    ('var api = {', '''/* why the landing time last changed; a code whose text names ids or CLI output has words here */
var CHANGED = {
  blockers_changed: "what it waits for changed",
  blocker_moved: "something it waits for moved",
  estimate_lost: "the time was lost",
  estimate_appeared: "there is a time now",
  no_time_changed: "the reason for no time changed"
};
function two(n) { return (n < 10 ? "0" : "") + n; }
function changedText(changed, now) {
  var reasons = (changed && changed.reasons) || [], time = changed ? hm(changed.at) : null;
  if (!reasons.length || !time) return null;
  var at = new Date(changed.at);
  var day = at.toDateString() === new Date(now).toDateString() ? "" : two(at.getMonth() + 1) + "-" + two(at.getDate()) + " ";
  return "Changed " + day + time + ": " + reasons.map(function (r) {
    return Object.prototype.hasOwnProperty.call(CHANGED, r.code) ? CHANGED[r.code] : r.text;
  }).join(", ");
}
/* how past forecasts of this project did */
function pastText(accuracy, project) {
  var all = (accuracy && accuracy.projects) || {};
  var s = Object.prototype.hasOwnProperty.call(all, project) ? all[project] : null;
  if (!s || !s.compared || typeof s.median_abs_error_s !== "number") return null;
  var m = Math.round(s.median_abs_error_s / 60);
  return "Past forecasts: " + s.within + " of " + s.compared + " in range, typically " +
    (m >= 60 ? Math.floor(m / 60) + "h" + two(m % 60) + "m" : m + "m") + " off";
}

var api = {'''),
    ('landsText: landsText, noTimeText: noTimeText };',
     'landsText: landsText, noTimeText: noTimeText,\n            changedText: changedText, pastText: pastText };'),
]
HOME = [
    ('''  function landNodes(forecast) {''', '''  function landNodes(forecast, project) {'''),
    ('''    return [h4("Expected to land"), time ? el("div", "", el("b", "", time)) : el("div", "mu", "No time yet: " + why)];''',
     '''    var changed = N.changedText(forecast.changed, view.genMs);
    var past = time ? N.pastText((view.snap.forecast || {}).accuracy, project) : null;
    return [h4("Expected to land"), time ? el("div", "", el("b", "", time)) : el("div", "mu", "No time yet: " + why),
            changed ? el("div", "sm mu", changed) : null, past ? el("div", "sm mu", past) : null];'''),
    ('landNodes(c.forecast)', 'landNodes(c.forecast, c.project)'),
    ('landNodes(q.forecast)', 'landNodes(q.forecast, q.project)'),
]
APP = [
    ('    view.model = m;\n', '    view.model = m;\n    view.accuracy = (d.forecast || {}).accuracy || null;\n'),
    ('    var tagged = view.project === null || project !== view.project;\n    var top',
     '''    var forecast = r && r.forecast;
    var time = namesLib.landsText(forecast), why = time ? null : namesLib.noTimeText(forecast);
    if (time || why) {
      lines.push(["", time ? "Expected to land: " + time : "No time yet: " + why]);
      var changed = namesLib.changedText(forecast.changed, env.now());
      if (changed) lines.push(["", changed]);
      var past = time ? namesLib.pastText(view.accuracy, project) : null;
      if (past) lines.push(["", past]);
    }
    var tagged = view.project === null || project !== view.project;
    var top'''),
]
PATCHES = {"worknames.js": NAMES, "home.js": HOME, "app.js": APP}


def patched(name):
    text = (static / name).read_text()
    for old, new in PATCHES.get(name, []):
        if new in text:                       # shipped since (SPEC-0781)
            continue
        assert text.count(old) == 1, (name, text.count(old), old[:70])
        text = text.replace(old, new)
    return text.replace("</script", "<\\/script")


doc = {k: json.loads((data / f"{k}.json").read_text()) for k in ("snapshot", "roadmap")}
page = (static / "index.html").read_text().replace("__NW_CSRF__", "mock")
head = "<script>window.MOCK_DATA=" + json.dumps(doc).replace("</", "<\\/") + "</script><script>" + (here / "mock.js").read_text() + "</script>"
scripts = re.findall(r'<script src="/([\w.]+)"( defer)?></script>\n?', page)
page = re.sub(r'<script src="/[\w.]+"( defer)?></script>\n?', "", page)
page = page.replace('<link rel="stylesheet" href="/app.css">',
                    head + "<script>" + patched("theme.js") + "</script><style>" + (static / "app.css").read_text() + "</style>")
tail = "".join(f"<script>{patched(n)}</script>\n" for n, _ in scripts if n != "theme.js")
i = page.rindex("</body>")
pathlib.Path(sys.argv[2]).write_text(page[:i] + tail + page[i:])
