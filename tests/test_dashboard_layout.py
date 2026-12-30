"""SPEC-0640: the home page's In flight rows as a browser lays them out, narrow and wide. The
page's own files are inlined into one document with `fetch` answering a snapshot, and measured in
a headless Chromium; skipped where none is installed. SPEC-0646: the header and its theme picker; SPEC-0647:
the one-row header."""
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest

from chromium_cdp import Browser
from fixtures.dashboard_data import DRILL, seed_drill, seed_flow
from nightwright import system_map
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.agentic.dashboard import snapshot as SN
from waits import WAIT_S, until

pytestmark = pytest.mark.fast

STATIC = Path(__file__).resolve().parent.parent / "src/nightwright/agentic/dashboard/static"
SCRIPTS = ("flow.js", "worknames.js", "lanes.js", "runpage.js", "picview.js", "runpanels.js", "runitems.js", "home.js", "pictures.js", "map_view.js", "ideas_reader.js", "ideas.js", "system.js", "story.js", "app.js")
MEASURE = """
setTimeout(function () {
  var box = function (e) {
    var r = e.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width };
  };
  var row = document.querySelector(".flight-row"), track = row.querySelector(".track");
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({
    view: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth,
    main: box(row.querySelector(".flight-main")), facts: box(row.querySelector(".flight-facts")),
    track: box(track), spec: box(track.querySelector(".tk-spec")),
    current: box(track.querySelector(".tk-box")), end: box(track.querySelector(".tk-end")),
    chips: Array.from(track.querySelectorAll(".tk-chip"), box) });
}, 500);
"""


def chromium():
    for name in (os.environ.get("NW_CHROMIUM"), "chromium", "chromium-browser", "google-chrome",
                 "chrome-headless-shell", "headless_shell"):
        if name and shutil.which(name):
            return shutil.which(name)
    cache = Path("~/.cache/ms-playwright").expanduser()
    found = sorted(cache.glob("chromium_headless_shell-*/*/*headless*shell"))
    return str(found[-1]) if found else None


HEADER_MEASURE = """
setTimeout(function () {
  var box = function (s) {
    var r = document.querySelector(s).getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width,
             height: r.height };
  };
  var $ = function (id) { return document.getElementById(id); };
  var got = {
    view: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth,
    background: getComputedStyle(document.body).backgroundColor,
    theme: $("theme").value, reason: $("reason").textContent, title: $("reason").title,
    cut: $("reason").scrollWidth > $("reason").clientWidth,
    drill: !$("drill").classList.contains("hidden"),
    top: box("#topbar"), status: box(".status"), select: box("#theme"), dot: box("#dot"),
    text: box("#reason"), live: box("#live"), campaigns: box('.status a[href="#/"]'),
    roadmap: box('.status a[href="#/roadmap"]'), updated: box("#updated"),
    push: box("#push-btn") };
  $("live").focus();
  got.focused = { updated: box("#updated"), top: box("#topbar"),
                  scroll: document.documentElement.scrollWidth };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def page(snapshot, measure_js=MEASURE, stored=None, drill=None, road=None, idea=None, story=None):
    """index.html with its stylesheet and scripts inlined, and `snapshot` behind `fetch`.
    `stored` is the theme in `localStorage` before theme.js runs; `drill` answers a campaign;
    `road` answers the roadmap, and the page opens on it; `idea` is the (list, detail) of one
    idea, and the page opens on it; `story` is (address, GET /api/story answers in turn, the last
    one repeated, None fails; ms a write takes; its status), and every request is kept in order."""
    doc = (STATIC / "index.html").read_text(encoding="utf-8")
    doc = re.sub(r'<script src="[^"]*" defer></script>\n', "", doc)
    theme = (STATIC / "theme.js").read_text(encoding="utf-8")
    if stored:
        theme = f'localStorage.setItem("nw-dashboard-theme", "{stored}");</script>\n<script>{theme}'
    assert '<script src="/theme.js"></script>' in doc
    doc = doc.replace('<script src="/theme.js"></script>', f"<script>{theme}</script>")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    doc = doc.replace('<link rel="stylesheet" href="/app.css">', f"<style>{css}</style>")
    data = json.dumps(json.dumps(snapshot)).replace("</", "<\\/")
    campaign = json.dumps(json.dumps(drill)).replace("</", "<\\/")
    stub = ("window.TextDecoder = undefined;"          # no live stream, polling only
            "window.fetch = async function (url) { return new Response("
            f"String(url).indexOf('/api/campaigns/') < 0 ? {data} : {campaign}, "
            "{ status: 200, headers: { etag: 'r1' } }); };")
    if road is not None:
        answer = json.dumps(json.dumps(road)).replace("</", "<\\/")
        stub += ("location.hash = '#/roadmap'; var other = window.fetch;"
                 "window.fetch = async function (url) { return String(url).indexOf('/api/roadmap') < 0 "
                 f"? other(url) : new Response({answer}, {{ status: 200, headers: {{ etag: 'm' }} }}); }};")
    if idea is not None:
        listing, detail = (json.dumps(json.dumps(d)).replace("</", "<\\/") for d in idea)
        stub += (f"location.hash = '#/ideas/{idea[1]['id']}'; var rest = window.fetch;"
                 "window.fetch = async function (url) { var u = String(url);"
                 "if (u.indexOf('/api/ideas') < 0) return rest(url);"
                 f"return new Response(u.indexOf('/api/ideas/') < 0 ? {listing} : {detail}, "
                 "{ status: 200, headers: { etag: 'i' } }); };")
    if story is not None:
        address, answers, delay, status = story
        data_, answers_ = (json.dumps(d).replace("</", "<\\/") for d in (snapshot, answers))
        # SPEC-0975: no visit, so no request of one, unless the test drives the page (CDP)
        stub += ("if (!window.__controlled) Object.defineProperty(Navigator.prototype, 'webdriver',"
                 " { get: function () { return true; }, configurable: true });")
        stub += (f"location.hash = {json.dumps(address)}; window.__snap = {data_};"
                 f"window.__docs = {answers_}; window.__log = []; window.__notes = [];"
                 "new MutationObserver(function () { var h = document.getElementById('story');"
                 "var t = h && h.textContent || ''; if (/could be written|being written/.test(t))"
                 "window.__notes.push([window.__log.filter(function (e) { return e.url === '/api/story'; }).length, t]);"
                 "}).observe(document.documentElement, { childList: true, subtree: true, characterData: true });"
                 "var before = window.fetch; window.fetch = async function (url, o) { var u = String(url);"
                 "window.__log.push({ m: o && o.method || 'GET', url: u, body: o && o.body || null,"
                 " csrf: o && o.headers && o.headers['X-NW-CSRF'] || null,"
                 " at: Math.round(performance.now()) });"
                 "if (u === '/api/story/write') { await new Promise(function (r) { setTimeout(r, "
                 f"{delay}); }}); return new Response('{{\"ok\": true, \"reason\": \"bad_csrf\"}}', {{ status: {status} }}); }}"
                 "if (u === '/') return new Response('<meta name=\"nw-csrf\" content=\"fresh\">');"
                 "if (u === '/api/story/visit') { var v = window.__visit || {};"
                 "if (v.wait) await new Promise(function (r) { setTimeout(r, v.wait); });"
                 "if (v.fail) throw new Error('down');"
                 "if (v.refuse) { v.refuse = false; return new Response('{\"reason\": \"bad_csrf\"}', { status: 403 }); }"
                 "return new Response('{\"ok\": true}'); }"
                 "if (u === '/api/story/hide') { var s = (window.__hide || []).shift() || 200;"
                 "return new Response('{\"reason\": \"bad_csrf\"}', { status: s }); }"
                 "if (u === '/api/story') { var d = window.__docs.length > 1 ? window.__docs.shift() : window.__docs[0];"
                 "if (d && d._wait) await new Promise(function (r) { setTimeout(r, d._wait); });"
                 "return new Response(JSON.stringify(d || {}), { status: d ? 200 : 500 }); }"
                 "if (u !== '/api/snapshot') return before(url);"
                 "return new Response(JSON.stringify(window.__snap), { status: 200,"
                 " headers: { etag: String(window.__snap.rev) } }); };")
    sources = [stub, *((STATIC / n).read_text(encoding="utf-8") for n in SCRIPTS), measure_js]
    scripts = "".join(f"<script>{s}</script>\n" for s in sources)
    head, _, tail = doc.rpartition("</body>")
    return f"{head}{scripts}</body>{tail}"


@pytest.fixture(scope="module")
def document(tmp_path_factory):
    """One row with a long history: spec rounds, a folded chip, three chips and an open box."""
    tmp = tmp_path_factory.mktemp("layout")
    snapshot = SN.build(seed_flow(tmp / "data")["cfg"])
    attempts = [{"n": n, "end": "review", "score": 10 * n, "to_fix": 2} for n in range(1, 7)]
    attempts.append({"n": 7, "end": None, "score": None, "to_fix": None})
    row = {**snapshot["active"][0], "progress": {
        "stages": ["spec", "build", "tests", "review", "close", "delivered"], "spec_rounds": 2,
        "pass_score": 80, "fix_rounds_left": 1, "at": "tests", "park_reason": None,
        "attempts": attempts}}
    snapshot.update(needs_you=[], conductor_handling=[], waiting=[], active=[row])
    out = tmp / "page.html"
    out.write_text(page(snapshot), encoding="utf-8")
    return out


def measure(document, width, scheme=None, scrollbars=False, budget=5000):
    binary = chromium()
    if not binary:
        pytest.skip("no headless Chromium on this box")
    profile = document.parent / f"profile-{document.stem}-{width}"
    dom = subprocess.run(
        [binary, "--headless", "--no-sandbox", "--disable-gpu",
         *([] if scrollbars else ["--hide-scrollbars"]),
         f"--user-data-dir={profile}", f"--window-size={width},900",
         f"--virtual-time-budget={budget}", "--dump-dom", document.as_uri()],
        capture_output=True, text=True, timeout=WAIT_S * 6, check=True).stdout
    found = re.search(r'<pre id="layout">(.*?)</pre>', dom, re.S)
    assert found, dom[-2000:]
    return json.loads(html.unescape(found.group(1)))


HOME_MEASURE = """
setTimeout(function () {
  var all = function (s) { return Array.from(document.querySelectorAll(s)); };
  var d = document.documentElement, main = document.getElementById("main");
  var cut = all(".it, .more, .need-bar, .dock .q").filter(function (n) {
    var r = n.getBoundingClientRect(), p = (n.closest(".panel") || main).getBoundingClientRect();
    return r.bottom > p.bottom + 1 || r.right > window.innerWidth + 1 ||
      (n.classList.contains("it") && n.scrollHeight > n.clientHeight + 1);
  }).map(function (n) { return n.className + " " + n.textContent.slice(0, 20); });
  var small = all("#topbar a, #topbar select, #h-strip button, #h-body button").filter(function (n) {
    var r = n.getBoundingClientRect();
    return r.width && (r.height < 43.5 || r.width < 43.5);
  }).map(function (n) { return n.textContent.slice(0, 20); });
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  var queue = all(".dock .cols:first-child .q, .dock .panel:first-child .q");
  out.textContent = JSON.stringify({ order: (function () {
      var bs = all(".panel h2 .order button");
      return bs.filter(function (b) {
        var r = b.getBoundingClientRect(), h = b.closest("h2").getBoundingClientRect();
        return r.width > 0 && r.right <= h.right + 1 && r.height <= h.height + 1; }).length; })(), tall: d.scrollHeight - window.innerHeight, wide: d.scrollWidth - window.innerWidth,
    landing: queue.filter(function (n) { return n.textContent.indexOf("lands ") >= 0; }).length,
    held: document.getElementById("h-strip").textContent.indexOf("held up 100%") >= 0,
    over: queue.filter(function (n) { return n.scrollHeight > n.clientHeight + 1; }).length,
    inner: main.scrollHeight - main.clientHeight, cut: cut, small: small, cards: all(".it").length,
    more: all(".more").length });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def crowded(base, n, needs, queued):
    """`base` with `n` running items, `needs` escalations, `queued` rows and as many delivered."""
    row = dict((base["active"] or [{}])[0])
    snap = json.loads(json.dumps(base))
    snap["waits_today"] = {"day_start": snap["generated_at"], "until": snap["generated_at"], "projects": [
        {"project": "P", "work_s": 0, "held_s": 60, "turn_s": 0, "causes": {}}]}      # SPEC-0794
    snap["active"] = [dict(row, campaign=f"C{i}", spec_id=f"SPEC-{i:04d}", state="IMPLEMENTING",
                           spec_title="A long title " * 8, state_since=snap["generated_at"]) for i in range(n)]
    snap["inbox"] = {"escalations": [{"id": f"E{i}", "campaign": f"N{i}", "question": "Which way? " * 30,
                                      "options": [], "forms": ["text"], "answerable": True}
                                     for i in range(needs)], "parks": [], "auto_applied": []}
    snap["backlog"] = {"count": queued, "top": [], "rows": [
        {"campaign": f"Q{i}", "position": i + 1, "spec_title": "Queued work " * 6, "blocked_by": [],
         "ready": True} for i in range(queued)]}
    snap["delivered"] = [{"campaign": f"D{i}", "spec_title": "Done work " * 6, "state": "MERGED",
                          "finished_age_s": 60 * i, "cost_usd": 1} for i in range(queued)]
    return snap


def forecasted(snap):
    """A landing time on every campaign and queued row, the queued rows with `identity`, so that
    the two-line form draws it too (SPEC-0777). With it a last change and the past forecasts of
    every project (SPEC-0781)."""
    changed = {"at": "2026-12-27T12:00:00Z", "reasons": [{"code": "sent_back", "text": "sent back to build"}]}
    forecast = {"low": "2026-12-27T13:05:00Z", "high": "2026-12-27T14:40:00Z", "no_time": None,
                "changed": changed}
    for row in snap["active"]:
        row["forecast"] = forecast
    for i, row in enumerate(snap["backlog"]["rows"]):
        row.update(forecast=forecast, project="comfort-assistant",
                   identity={"project": "comfort-assistant", "kind": "work",
                             "idea_id": f"IDEA-{1600 + i}", "spec_id": f"SPEC-{i:04d}"})
    figures = {"compared": 8, "within": 7, "median_abs_error_s": 720}
    rows = snap["active"] + snap["backlog"]["rows"]
    snap["forecast"] = {"accuracy": {"projects": {str(r.get("project")): figures for r in rows}}}
    return snap


def suggested(count):
    """SPEC-0799: `count` open order suggestions, with long names."""
    work = {"ref": "IDEA-1", "campaign": "IDEA-1", "title": "A long title " * 8,
            "identity": {"project": "comfort-assistant", "kind": "work", "idea_id": "IDEA-1600",
                         "spec_id": "SPEC-0001"}}
    return {"suggestions": [{"id": f"{i:012x}", "project": "comfort-assistant", "edit": "add_wait",
                             "reason": "x change the same files: " + "src/a_long_file_name.py, " * 5,
                             "priority": None, "keeps": [], "saved_s": 3600, "locked": True,
                             "target": work, "other": work} for i in range(count)]}


def changed_by_nw(suggestions):
    """SPEC-0809: one listed change per suggestion given, with long names."""
    return [{**s, "id": f"c{s['id']}", "edit": "drop_wait", "at": "2026-12-27T00:00:00+00:00",
             "from": None, "to": None, "added": ["IDEA-1601", "IDEA-1602", "IDEA-1603"]}
            for s in suggestions]


def moved(count):
    """SPEC-0802: a listed move for each of the first `count` queued rows of `crowded`."""
    return [{"campaign": f"Q{i}", "from": i + 2} for i in range(count)]


PANEL_MEASURE = """
setTimeout(function () {
  document.querySelector("[data-pv='order:']").click();
  var pv = document.getElementById("h-pv"), r = pv.getBoundingClientRect(), list = pv.querySelector(".sugs");
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ left: r.left, top: r.top, width: r.width,
    right: window.innerWidth - r.right, below: window.innerHeight - r.bottom,
    wide: list.scrollWidth - list.clientWidth, scrolls: list.scrollHeight > list.clientHeight });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.mark.parametrize("changed", [False, True], ids=["suggestions", "with-changes"])
@pytest.mark.parametrize("width,height", [(1280, 680), (1920, 1080), (390, 844)])
def test_the_suggestions_panel_is_inside_the_window_and_its_list_scrolls(header_snapshot, tmp_path,
                                                                        width, height, changed):
    """SPEC-0799; with the changes of SPEC-0809."""
    snap = crowded(header_snapshot, 4, 0, 15)
    snap["ordering"] = suggested(12)
    if changed:                                             # SPEC-0809: rows below the cards
        snap["ordering"]["changes"] = changed_by_nw(snap["ordering"]["suggestions"][:5])
    (tmp_path / "home.html").write_text(page(snap, PANEL_MEASURE), encoding="utf-8")
    frame = tmp_path / "panel.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="home.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert min(got["left"], got["top"], got["right"], got["below"]) >= -1, got
    assert got["width"] <= (520 if width > 820 else width) + 0.5 and got["wide"] <= 0, got
    assert got["scrolls"], got
    if width > 820:
        assert got["width"] >= 519, got


@pytest.mark.parametrize("timed", [False, True], ids=["untimed", "forecast"])
@pytest.mark.parametrize("width,height", [(1280, 680), (1440, 900), (1920, 1080), (390, 844)])
def test_home_fits_one_screen_and_stacks_on_a_phone(header_snapshot, tmp_path, width, height, timed):
    """SPEC-0661 AC1 / AC3; with forecasts, SPEC-0777; with their changes, SPEC-0781."""
    for n, needs, queued, trouble in ((0, 0, 0, False), (1, 0, 0, False), (4, 2, 15, False),
                                      (8, 1, 0, True), (12, 3, 15, True), (20, 3, 15, False)):
        snap = crowded(header_snapshot, n, needs, queued)
        snap["ordering"] = suggested(3)                         # SPEC-0799: in the Queued head
        snap["backlog"]["moves"] = moved(queued)                # SPEC-0802: beside it
        if timed:
            forecasted(snap)
        if trouble:                                             # a dead runner and a red main
            snap["health"]["runner"] = {"lease": {"held": False}, "last_heartbeat_at": None}
            snap["main"] = {"red": [{"project": "P", "opened_at": snap["generated_at"]}],
                            "projects": [{"project": "P", "state": "failing", "checked_at": None,
                                          "reason": None, "since": snap["generated_at"],
                                          "held": True}]}
        doc = page(snap, HOME_MEASURE)
        (tmp_path / "home.html").write_text(doc, encoding="utf-8")
        frame = tmp_path / f"frame{n}.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="home.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
            encoding="utf-8")
        got = measure(frame, max(width, 800))
        what = (n, needs, queued, got)
        assert got["wide"] <= 0 and not got["cut"], what
        assert got["held"], what                    # the status line carries the fact (SPEC-0794)
        assert got["order"] == (2 if queued else 1), what  # SPEC-0799/0802: inside the head
        if timed and queued:                        # the times are drawn, and no row overlaps
            assert got["landing"] and not got["over"], what
        if width > 820:
            assert got["tall"] <= 0 and got["inner"] <= 0, what
            assert got["cards"] + got["more"] >= min(n, 1), what
        else:
            assert got["cards"] == n and not got["small"], what


NOBODY_MEASURE = """
setTimeout(function () {
  var strip = document.getElementById("h-strip"), fact = strip.querySelector('[data-pv="main:"]');
  var said = fact.textContent, r = fact.getBoundingClientRect(), s = strip.getBoundingClientRect();
  var inside = r.right <= s.right + 1 && r.left >= s.left - 1 && fact.scrollWidth <= fact.clientWidth + 1;
  fact.click();
  var d = document.documentElement, pv = document.getElementById("h-pv"), box = pv.getBoundingClientRect();
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ strip: said, inside: inside, panel: pv.textContent,
    wide: d.scrollWidth - window.innerWidth, over: pv.scrollWidth - pv.clientWidth,
    right: box.right - window.innerWidth });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.mark.parametrize("width,height", [(390, 844), (1280, 800)])
def test_a_red_main_nobody_works_on_says_so_and_fits(header_snapshot, tmp_path, width, height):
    """SPEC-0856: on the project's entry in the strip and its Main panel row; with a fix, not."""
    at = header_snapshot["generated_at"]
    red = {"state": "failing", "since": at, "opened_at": at, "checked_at": at, "reason": None,
           "held": True, "untouched_may_merge": False, "recheck": None, "escalation": "ESC-1",
           "fix_campaign": None, "nobody": True}
    off = {**red, "project": "P"}
    fixed = {**red, "project": "Q", "fix_campaign": "FIX-Q-1", "escalation": None, "nobody": False}
    # the strip names the first failing project, so only its `nobody` shows there
    for name, reds, strip, panel in (("off", [off], True, True), ("named", [off, fixed], True, True),
                                     ("other", [fixed, off], False, True),
                                     ("fixed", [fixed], False, False)):
        snap = crowded(header_snapshot, 4, 2, 5)
        snap["main"] = {"red": reds, "projects": reds}
        (tmp_path / "home.html").write_text(page(snap, NOBODY_MEASURE), encoding="utf-8")
        frame = tmp_path / f"{name}.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="home.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
            encoding="utf-8")
        got = measure(frame, max(width, 800))
        assert ("nobody is working on it" in got["strip"]) is strip, got
        assert ("Nobody is working on it" in got["panel"]) is panel, got
        assert "no fix yet" not in got["panel"], got
        assert got["inside"] and got["wide"] <= 0 and got["over"] <= 0 and got["right"] <= 1, got


SHEET_MEASURE = """
setTimeout(function () {
  document.querySelector(".need-bar button").click();
  var pv = document.getElementById("h-pv"), r = pv.getBoundingClientRect();
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ left: r.left, width: r.width, below: window.innerHeight - r.bottom,
    veil: getComputedStyle(document.getElementById("h-veil")).display,
    sizes: Array.from(pv.querySelectorAll("button, a, select"), function (n) {
      var b = n.getBoundingClientRect(); return [n.textContent.slice(0, 20), b.width, b.height]; }) });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def test_a_phone_preview_is_a_bottom_sheet_with_44_px_targets(header_snapshot, tmp_path):
    """SPEC-0661 AC3."""
    snap = crowded(header_snapshot, 4, 1, 3)
    snap["inbox"]["escalations"][0].update(forms=["choose", "text"], options=[{"n": 1, "label": "go"}])
    (tmp_path / "home.html").write_text(page(snap, SHEET_MEASURE), encoding="utf-8")
    frame = tmp_path / "sheet.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        '<iframe src="home.html" style="border:0;width:390px;height:844px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, 800)
    assert got["left"] == 0 and got["width"] == 390 and abs(got["below"]) <= 1, got
    assert got["veil"] != "none" and len(got["sizes"]) >= 3, got
    assert all(w >= 43.5 and h >= 43.5 for _, w, h in got["sizes"]), got


MAIN_MEASURE = """
setTimeout(function () {
  var fact = document.querySelector("#h-strip button.mfact");
  fact.click();
  var pv = document.getElementById("h-pv"), root = document.documentElement;
  var inside = function (n) {
    var r = n.getBoundingClientRect();
    return r.left >= -0.5 && r.right <= root.clientWidth + 0.5 && n.scrollWidth <= n.clientWidth + 1;
  };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ view: root.clientWidth, scroll: root.scrollWidth,
    fact: fact.textContent, factInside: inside(fact), pvInside: inside(pv),
    rows: Array.from(pv.querySelectorAll(".mrow"), inside) });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""
LONG_NAME = "a-project-with-a-name-of-40-characters-x"


@pytest.mark.parametrize("first", ["failing", "not_checked"])
def test_the_main_fact_and_rows_do_not_scroll_sideways_on_a_phone(header_snapshot, tmp_path, first):
    """SPEC-0846 AC9, SPEC-0860 AC8."""
    assert len(LONG_NAME) == 40
    snap = crowded(header_snapshot, 1, 0, 1)
    at = snap["generated_at"]
    row = {"checked_at": at, "reason": None}
    failing = {**row, "project": LONG_NAME, "state": "failing", "since": at, "held": True,
               "untouched_may_merge": True, "escalation": "ESC-12"}
    others = [{**row, "project": f"project-{n}", "state": s} for n, s in enumerate(
        ("never", "not_set_up", "checking", "passing"))]
    stale = {**row, "project": LONG_NAME if first != "failing" else "second", "state": "not_checked",
             "reason": "not every test has run on main's newest commit"}
    projects = [failing if first == "failing" else {**row, "project": "one", "state": "passing"},
                stale, *others]
    snap["main"] = {"red": [], "projects": projects}
    (tmp_path / "home.html").write_text(page(snap, MAIN_MEASURE), encoding="utf-8")
    frame = tmp_path / "main.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        '<iframe src="home.html" style="border:0;width:390px;height:844px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, 800)
    assert got["view"] <= 390 and got["scroll"] <= got["view"], got
    assert (LONG_NAME in got["fact"]) == (first == "failing"), got
    if first != "failing":
        assert got["fact"] == "main: 2 passing, 1 checking, 3 not checked", got
    assert got["factInside"] and got["pvInside"], got
    assert len(got["rows"]) == 6 and all(got["rows"]), got


MACHINE_MEASURE = """
setTimeout(function () {
  var all = function (s) { return Array.from(document.querySelectorAll(s)); };
  var strip = document.getElementById("h-strip"), root = document.documentElement;
  var area = strip.getBoundingClientRect();
  var inStrip = function (n) {
    var r = n.getBoundingClientRect();
    return r.width > 0 && r.left >= area.left - 0.5 && r.right <= area.right + 0.5 &&
      r.right <= root.clientWidth + 0.5 && r.top >= area.top - 0.5 && r.bottom <= area.bottom + 0.5 &&
      (!n.clientWidth || n.scrollWidth <= n.clientWidth + 1);
  };
  var facts = all("#h-strip button.fact");
  var at = facts.findIndex(function (b) { return b.textContent.indexOf("checks") === 0; });
  var checks = facts[at];
  var got = { view: root.clientWidth, scroll: root.scrollWidth, strip: strip.textContent,
    checks: checks.textContent, cards: all(".it").map(function (n) { return n.textContent; }),
    names: all("#h-strip .mname").map(function (n) {
      return { text: n.textContent, cut: n.clientWidth > 0 && n.scrollWidth > n.clientWidth,
               ellipsis: getComputedStyle(n).textOverflow, inside: n.clientWidth > 0 ?
               n.getBoundingClientRect().right <= root.clientWidth + 0.5 : inStrip(n) }; }),
    counts: all("#h-strip .machines b").map(inStrip),
    later: facts.slice(at).map(inStrip), after: facts.length - at - 1 };
  checks.click();
  var pv = document.getElementById("h-pv");
  got.popover = pv.textContent;
  got.full = all("#h-pv .wname").map(function (n) {
    var r = n.getBoundingClientRect();
    return n.scrollWidth <= n.clientWidth + 1 && r.right <= root.clientWidth + 0.5; });
  got.popScroll = root.scrollWidth;
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""
MAIN_MACHINE = "studio-desktop-in-the-back-room"
WORKERS = ("alpha-build-server-in-the-rack1", "beta-build-server-in-the-rack-2")


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("several", [False, True], ids=["one-machine", "long-names"])
def test_the_strip_popover_and_running_item_name_the_machines(header_snapshot, tmp_path, several,
                                                              width):
    """SPEC-0862: no place with one machine; with several, every name and count stays visible."""
    snap = crowded(header_snapshot, 2, 0, 1)
    row = {**snap["active"][0], "activity": None, "reviews": []}
    snap["active"] = [{**row, "gate_hold": {"pool": "local"}},
                      {**snap["active"][1], "activity": None, "reviews": [],
                       "gate_hold": {"pool": WORKERS[0] if several else "local"}}]
    snap["gate_slots"] = {"total": 2, "held": ["a"], "waiting": []}
    snap["gate_pools"] = None
    if several:
        workers = [{"name": n, "enabled": True, "slots": 16, "held": 6} for n in WORKERS]
        workers.append({"name": "gamma-off", "enabled": False, "slots": 4, "held": 0})
        snap["gate_pools"] = {"local": {"name": MAIN_MACHINE, "slots": 2, "held": 1},
                              "workers": workers, "campaigns": [], "gate_jobs": []}
    (tmp_path / "home.html").write_text(page(snap, MACHINE_MEASURE), encoding="utf-8")
    target = tmp_path / "home.html"
    if width == 390:
        target = tmp_path / "phone.html"
        target.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            '<iframe src="home.html" style="border:0;width:390px;height:844px"></iframe></body>',
            encoding="utf-8")
    got = measure(target, 800 if width == 390 else width)
    assert got["view"] <= width and got["scroll"] <= got["view"], got
    assert got["popScroll"] <= got["view"], got
    for shown in (got["strip"], got["popover"], *got["cards"]):
        # "server" is part of the worker names here, so only the words as the page wrote them
        assert not re.search(r"laptop|\bserver \d|\blocal\b", shown), got
    cards = " | ".join(got["cards"])
    if not several:
        assert got["checks"] == "checks 1/2" and not got["names"], got
        assert "Checks" in cards and "Checks," not in cards, got
        assert "Where checks run1 of 2" in got["popover"], got
        return
    assert got["checks"] == (f"checks: {MAIN_MACHINE} 1/2, {WORKERS[0]} 6/16, "
                             f"{WORKERS[1]} 6/16"), got
    assert f"Checks, {MAIN_MACHINE}" in cards and f"Checks, {WORKERS[0]}" in cards, got
    assert all(n in got["popover"] for n in (MAIN_MACHINE, *WORKERS)), got
    assert "Running" in got["popover"] and got["popover"].count(MAIN_MACHINE) == 2, got
    assert len(got["full"]) >= 5 and all(got["full"]), got
    assert [n["text"] for n in got["names"]] == [MAIN_MACHINE, *WORKERS], got
    assert got["counts"] == [True, True, True], got
    if width == 390:
        assert all(n["cut"] and n["ellipsis"] == "ellipsis" and n["inside"]
                   for n in got["names"]), got
    else:
        assert not any(n["cut"] for n in got["names"]), got
        assert all(n["inside"] for n in got["names"]), got
        assert got["after"] >= 1 and all(got["later"]), got


@pytest.fixture(scope="module")
def header_snapshot(tmp_path_factory):
    snapshot = SN.build(seed_flow(tmp_path_factory.mktemp("header") / "data")["cfg"])
    snapshot.update(needs_you=[], conductor_handling=[], waiting=[])
    return snapshot


def header(snapshot, tmp_path, width, stored=None, long_reason=False, drill=None, push=False):
    """The header's measures, with the runner and conductor up (the one-line "all good") or a
    health reason with everything amber in it. Under 500 px the page is measured in a frame that
    wide, as a headless window may not get so narrow; `drill` opens that campaign."""
    runner = {"lease": {"held": True, "stale": long_reason}, "draining": long_reason,
              "runner_code": {"stale": long_reason}}
    doc = {**snapshot, "inbox": {}, "health": {"runner": runner, "conductor": {"pid": 1},
                                              "develops_nw": True}}    # SPEC-0971: "update pending"
    if long_reason:
        doc["inbox"] = {"escalations": {"error": "unreadable"}, "parks": [{}, {}, {}]}
        doc["health"]["stewards"] = {"error": "unreadable"}
    out = tmp_path / "header.html"
    show = 'document.getElementById("push-btn").hidden = false;\n' if push else ""
    out.write_text(page(doc, show + HEADER_MEASURE, stored, drill), encoding="utf-8")
    fragment = f"#/c/{drill['campaign']}" if drill else ""
    if width >= 500:
        assert not drill
        return measure(out, width)
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="header.html{fragment}" style="border:0;width:{width}px;height:800px">'
        '</iframe></body>', encoding="utf-8")
    return measure(frame, 800)


@pytest.mark.parametrize("stored,background", [("dark", "rgb(15, 17, 21)"),
                                               ("light", "rgb(244, 245, 247)")])
def test_a_stored_theme_colours_the_page(header_snapshot, tmp_path, stored, background):
    got = header(header_snapshot, tmp_path, 1280, stored)
    assert (got["background"], got["theme"]) == (background, stored)


@pytest.mark.parametrize("amber", [False, True])
def test_the_update_sentence_is_whole_on_a_phone(header_snapshot, tmp_path, amber):
    """SPEC-0861: the home page's header at 390 px."""
    runner = {"lease": {"held": True, "stale": False}, "draining": {"reason": "code_changed"}}
    doc = {**header_snapshot, "inbox": {"parks": [{}]} if amber else {},
           "health": {"runner": runner, "conductor": {"pid": 1}}}
    (tmp_path / "header.html").write_text(page(doc, HEADER_MEASURE), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        '<iframe src="header.html" style="border:0;width:390px;height:800px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, 800)
    words = "nw is updating; new work starts shortly"
    assert got["reason"] == (f"1 need you, {words}" if amber else words), got
    assert got["view"] <= 390 and got["scroll"] <= got["view"], got
    assert not got["cut"], got
    assert got["text"]["left"] >= 0 and got["text"]["right"] <= got["view"], got


@pytest.mark.parametrize("parked", [False, True])
def test_the_words_for_what_stopped_are_whole_on_a_phone(header_snapshot, tmp_path, parked):
    """SPEC-0875: the home header at 390 px, a stopped conductor and a draining runner."""
    runner = {"lease": {"held": True, "stale": False}, "draining": {"reason": "stop"}}
    doc = {**header_snapshot, "inbox": {"parks": [{}]} if parked else {},
           "health": {"runner": runner, "conductor": {"pid": None, "cursor_age_s": 9}}}
    measure_js = HEADER_MEASURE.replace('cut: $("reason").scrollWidth > $("reason").clientWidth,',
                                        'cut: $("reason").scrollHeight > $("reason").clientHeight + 1,')
    assert measure_js != HEADER_MEASURE
    (tmp_path / "header.html").write_text(page(doc, measure_js), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        '<iframe src="header.html" style="border:0;width:390px;height:800px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, 800)
    words = ["parked items not handled", *(["1 need you"] if parked else []), "runner stopping, no new work"]
    assert got["reason"] == ", ".join(words), got
    assert got["view"] <= 390 and got["scroll"] <= got["view"], got
    assert not got["cut"], got
    assert got["top"]["height"] <= 89, got


def one_line(a, b):
    return a["top"] < b["bottom"] and a["bottom"] > b["top"]


@pytest.mark.parametrize("width", [821, 1280])
@pytest.mark.parametrize("long_reason", [False, True])
def test_the_wide_header_is_one_row_of_44_px(header_snapshot, tmp_path, width, long_reason):
    got = header(header_snapshot, tmp_path, width, long_reason=long_reason)
    if got["view"] > width:
        pytest.skip("this Chromium has a wider minimum window")
    assert got["theme"] == "auto"
    assert got["scroll"] <= got["view"]
    assert got["status"]["height"] == 44
    assert got["top"]["height"] <= 45                                    # and its border
    assert got["select"]["height"] >= 44
    order = ["dot", "text", "live", "campaigns", "roadmap", "select"]
    for left, right in zip(order, order[1:]):
        assert got[left]["right"] <= got[right]["left"], (left, right)
        assert one_line(got[left], got[right]), (left, right)
    assert got["select"]["right"] >= got["status"]["right"] - 1          # at the right end
    assert 0 <= got["campaigns"]["left"] - got["live"]["right"] <= 10    # the status gap
    assert got["title"] == got["reason"]
    # the long reason does not fit the narrower row: ellipsized, its full text in the title
    if width == 821 and not long_reason:
        assert not got["cut"]
    if long_reason:
        assert got["reason"].startswith(
            "runner not responding, 3 need you, runner stopping, no new work, update pending, "), got["reason"]
        assert "in error" in got["reason"]
    else:
        assert got["reason"] == "all good"
    # the data's age is a tooltip of the pill: hidden, shown on focus, over the page
    assert got["updated"]["height"] == 0
    assert got["focused"]["updated"]["height"] > 0
    assert got["focused"]["updated"]["top"] >= got["status"]["bottom"] - 1
    assert got["focused"]["updated"]["right"] <= got["view"]
    assert got["focused"]["top"]["height"] == got["top"]["height"]


@pytest.fixture(scope="module")
def drill_doc(tmp_path_factory):
    seeded = seed_flow(tmp_path_factory.mktemp("drill") / "data")
    cid = SN.build(seeded["cfg"])["active"][0]["campaign"]
    return CP.build(seeded["cfg"], cid)


@pytest.mark.parametrize("view", ["home", "drilldown"])
@pytest.mark.parametrize("long_reason", [False, True])
def test_a_phone_header_takes_two_lines_and_nothing_scrolls_sideways(
        header_snapshot, drill_doc, tmp_path, view, long_reason):
    got = header(header_snapshot, tmp_path, 360, long_reason=long_reason,
                 drill=drill_doc if view == "drilldown" else None)
    assert got["view"] == 360
    assert got["drill"] is (view == "drilldown")
    assert got["scroll"] <= got["view"]
    assert got["focused"]["scroll"] <= got["view"]
    assert got["top"]["height"] <= 89
    assert got["select"]["height"] >= 44
    assert one_line(got["dot"], got["live"]) and one_line(got["campaigns"], got["select"])
    if view == "drilldown":      # SPEC-0672: one row as the mockup's, and of the links only Campaigns
        assert got["top"]["height"] <= 46 and got["roadmap"]["width"] == 0
        assert one_line(got["dot"], got["campaigns"]) and got["campaigns"]["right"] <= got["select"]["left"]
    else:
        assert got["campaigns"]["right"] <= got["roadmap"]["left"]
    assert got["select"]["right"] >= got["status"]["right"] - 1
    assert got["updated"]["height"] == 0
    assert got["focused"]["updated"]["height"] > 0
    assert got["focused"]["updated"]["left"] >= 0


OFFLINE_MEASURE = """
setTimeout(function () {
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  var $ = function (id) { return document.getElementById(id); };
  var row = document.querySelector(".status").getBoundingClientRect();
  var banner = $("h-alarm").getBoundingClientRect();
  out.textContent = JSON.stringify({ reason: $("reason").textContent, pill: $("live").textContent,
    tip: $("updated").getBoundingClientRect().height, banner: $("h-alarm").textContent,
    row: { bottom: row.bottom, height: row.height }, top: banner.top, height: banner.height });
}, 500);
"""


def test_an_offline_page_says_so_in_words_and_the_banner_has_its_own_line(header_snapshot,
                                                                          tmp_path):
    doc = page(header_snapshot, OFFLINE_MEASURE)
    doc = doc.replace("window.fetch = async function (url) { return",
                      "window.fetch = async function (url) { throw new Error('down'); return")
    out = tmp_path / "offline.html"
    out.write_text(doc, encoding="utf-8")
    got = measure(out, 821)
    assert (got["reason"], got["pill"], got["tip"]) == ("offline", "offline", 0)
    assert got["banner"] and got["height"] > 0
    assert got["row"]["height"] == 44 and got["top"] >= got["row"]["bottom"]


CAMPAIGN_MEASURE = """
setTimeout(function () {
  var host = document.getElementById("drill-draw"), svg = host.querySelector("svg");
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  var tall = function (e) { return e.getBoundingClientRect().height; };
  out.textContent = JSON.stringify({ view: document.documentElement.clientWidth,
    scroll: document.documentElement.scrollWidth, host: host.clientWidth, inner: host.scrollWidth,
    drawn: svg ? svg.getBoundingClientRect().width : 0,
    rounds: Array.from(document.querySelectorAll("#drill-rounds button")).map(tall),
    ident: Array.from(document.querySelectorAll("#drill-ident button")).map(tall) });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.fixture(scope="module")
def campaign_doc(tmp_path_factory):
    seeded = seed_drill(tmp_path_factory.mktemp("campaign") / "data")
    return CP.build(seeded["cfg"], DRILL)


@pytest.mark.parametrize("width", [390, 1280])
def test_the_campaign_page_swipes_its_drawing_and_never_the_page(header_snapshot, campaign_doc,
                                                                 tmp_path, width):
    """SPEC-0648: the drawing scrolls inside its panel; round buttons are tap targets."""
    (tmp_path / "header.html").write_text(
        page(header_snapshot, CAMPAIGN_MEASURE, drill=campaign_doc), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="header.html#/c/{campaign_doc["campaign"]}" '
        f'style="border:0;width:{width}px;height:900px"></iframe></body>', encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert got["view"] <= width and got["scroll"] <= got["view"]
    assert got["drawn"] >= 1200
    if width == 390:
        assert got["inner"] > got["host"]
    assert len(got["rounds"]) == 3
    if width == 390:
        assert min(got["rounds"] + got["ident"]) >= 44
    else:                                                    # SPEC-0662: compact on a computer
        assert all(26 <= h <= 30 for h in got["rounds"]), got["rounds"]


# SPEC-0649: every round in turn, the box texts and the thin line's label as laid out
STEPS_MEASURE = """
setTimeout(function () {
  var box = function (e) {
    var r = e.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
  };
  var all = function (s) { return Array.from(document.querySelectorAll("#drill-draw " + s)); };
  var n = document.querySelectorAll("#drill-rounds button").length, rounds = [];
  for (var i = 0; i < n; i += 1) {
    document.querySelectorAll("#drill-rounds button")[i].click();
    var label = document.querySelector("#drill-draw .run-regate-text");
    rounds.push({
      boxes: all(".run-node").map(function (g) {
        return { id: g.getAttribute("data-box"), box: box(g.querySelector(".run-box")),
                 texts: Array.from(g.querySelectorAll("text"), function (t) {
                   return { text: t.textContent, at: box(t) }; }) };
      }),
      regate: label && { text: label.textContent, at: box(label),
                         chip: box(label.previousElementSibling) },
      labels: all(".run-back-text, .run-through-text").map(function (t) {
        return { text: t.textContent, at: box(t.previousElementSibling) }; }) });
  }
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ view: document.documentElement.clientWidth,
    scroll: document.documentElement.scrollWidth, rounds: rounds });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def stepped_campaign(base, extra=(), rounds=3):
    """`base` with three rounds: closing fails and gate triage asks for a fix (thin line,
    let-through), a review that Triage passes on with no waiver, and a newest one that merged
    after gate triage."""
    people = ["correctness", "adversarial_reviewer", "spec_fit", *extra]
    visits, runs, nodes, reviews, gates, loops = [], [], {}, [], [], []
    clock = [0]

    def stamp(minute):
        return f"2026-12-25T{10 + minute // 60:02}:{minute % 60:02}:00Z"

    def run(rid, persona, node, verdict="done"):
        nodes[rid] = node
        runs.append({"run": rid, "persona": persona, "status": "done", "verdict_status": verdict})
        return rid

    def visit(phase, n, ids, ok=None):
        visits.append({"phase": phase, "round": n, "start": stamp(clock[0]),
                       "end": stamp(clock[0] + 4), "runs": ids})
        if ok is not None:
            gates.append({"ts": stamp(clock[0] + 2), "ok": ok, "checks": []})
        clock[0] += 5

    visit("spec", 1, [run("w", "spec_writer", "spec_write")])
    for n in range(1, rounds + 1):
        visit("implement", n, [run(f"i{n}", "implementer", "implement")])
        visit("gate", n, [], ok=True)
        ids = [run(f"{p}{n}", p, "reviewers") for p in people]
        if n == 2:
            ids.append(run("rt", "review_triager", "review_triage"))
        visit("review", n, ids)
        reviews.append({"loop": n, "passed": n != 1, "score": 72, "pass_score": 80, "reviewers": [
            {"persona": p, "run_id": f"{p}{n}", "verdict": "pass", "score": 93} for p in people]})
        # two-digit counts, so the Packet and Collator texts are at their longest
        loops.append({"loop": n, "reviewers": [{"persona": p, "run_id": f"{p}{n}", "findings": 10}
                                               for p in people],
                      "packet": {"acs": [{"id": f"AC{i}"} for i in range(12)], "covered": 10},
                      "collation": {"raised": 32, "in_scope": 22, "merged": 10,
                                    "out_of_scope": 10}})
        if n != 2:
            visit("close", n, [], ok=n == rounds)
            visit("gate", n, [run(f"gt{n}", "gate_triager", "gate_triage",
                                  "fix" if n == 1 else "retry_gate")])
    return {**base, "facts": {"visits": visits, "rounds": reviews, "gates": gates},
            "flow": {**base["flow"], "run_nodes": nodes, "findings": [], "other": [],
                     "current_leaf": None, "finished": True},
            "state": {**base["state"], "state": "MERGED"},
            "runs": runs, "older_runs": [], "artifacts": {"loops": loops, "gaps": []}}


def overlap(a, b):
    return (a["left"] < b["right"] and b["left"] < a["right"]
            and a["top"] < b["bottom"] and b["top"] < a["bottom"])


@pytest.mark.parametrize("extra", [(), ("security", "docs")], ids=["three", "five"])
@pytest.mark.parametrize("width", [1280, 390])
def test_the_drawing_keeps_its_texts_in_their_boxes_and_the_thin_label_clear(
        header_snapshot, campaign_doc, tmp_path, width, extra):
    """SPEC-0649, SPEC-0662: at the drawing's least height; five reviewers make it taller."""
    doc = stepped_campaign(campaign_doc, extra)
    (tmp_path / "header.html").write_text(
        page(header_snapshot, STEPS_MEASURE, drill=doc), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="header.html#/c/{doc["campaign"]}" '
        f'style="border:0;width:{width}px;height:680px"></iframe></body>', encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert got["view"] <= width and got["scroll"] <= got["view"]
    assert len(got["rounds"]) == 3
    seen = set()
    for shown in got["rounds"]:
        for k, one in enumerate(shown["boxes"]):
            for other in shown["boxes"][k + 1:]:
                assert not overlap(one["box"], other["box"]), (one["id"], other["id"])
        for node in shown["boxes"]:
            for text in node["texts"]:
                seen.add(text["text"])
                at, box = text["at"], node["box"]
                assert (at["left"] >= box["left"] and at["right"] <= box["right"]
                        and at["top"] >= box["top"] and at["bottom"] <= box["bottom"]), (
                    node["id"], text, box)
    assert {"not run here", "not needed", "asked for a fix", "no waivers",
            "10 of 12", "criteria met", "32 in, 22 kept", "10 merged", "10 out"} <= seen
    first, _, newest = got["rounds"]
    assert first["regate"]["text"] == "↩ final checks failed once"
    assert newest["regate"]["text"] == "↩ final checks failed once, then merged"
    assert any(label["text"].endswith("let through") for label in first["labels"])
    assert any(label["text"].startswith("↩") for label in first["labels"])      # the send-back's
    for shown in (first, newest):
        chip, text = shown["regate"]["chip"], shown["regate"]["at"]
        assert chip["left"] <= text["left"] and text["right"] <= chip["right"]
        for other in [n["box"] for n in shown["boxes"]] + [l["at"] for l in shown["labels"]]:
            assert not overlap(chip, other), (chip, other)


PANELS_MEASURE = """
window.onerror = function (m) { window.parent.postMessage(JSON.stringify({ error: String(m) }), "*"); };
setTimeout(function () {
  var one = function (s) { return document.querySelector(s); };
  var box = function (s) {
    var r = one(s).getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, height: r.height };
  };
  var tap = function (e) { e.dispatchEvent(new MouseEvent("click", { bubbles: true })); };
  var chart = one("#drill-chart"), list = one("#drill-pane .pane-scroll");
  var got = { view: document.documentElement.clientWidth, inner: window.innerHeight,
    scroll: document.documentElement.scrollWidth, time: box("#drill-time-card"),
    pane: box("#drill-pane-card"), chart: [chart.clientWidth, chart.scrollWidth],
    list: [list.clientHeight, list.scrollHeight],
    rows: Array.from(document.querySelectorAll("#drill-pane .pane-row"),
                     function (e) { return e.getBoundingClientRect().height; }) };
  var wide = window.innerWidth > 820;     /* SPEC-0662: a phone opens from a box and a chart row */
  got.opened = (wide ? [".run-mark", ".tc-bar"] : ['[data-box^="rev:"]', ".tc-row"]).map(function (s) {
    window.scrollTo(0, 0);
    one(s).scrollIntoView({ block: "center" });
    tap(one(s));
    var seen = { head: box("#drill-pane .pane-back"), focus: document.activeElement.textContent };
    tap(one("#drill-pane .pane-back"));
    return seen;
  });
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.mark.parametrize("width", [390, 1280])
def test_the_time_chart_and_findings_pane(header_snapshot, campaign_doc, tmp_path, width):
    """SPEC-0650: side by side when wide; stacked on a phone, where the chart fits the screen (SPEC-0672), rows are tap
    targets and an opened item is in the window. More than 20 findings scroll inside the pane."""
    many = [{"key": f"k{n}", "title": f"finding {n} " + "long words " * 8, "severity": "major",
             "status": "open", "loops": [1, 2, 3], "personas": ["conformance_reviewer"],
             "node": "reviewers", "detail": "d", "files": []} for n in range(25)]
    doc = {**campaign_doc, "flow": {**campaign_doc["flow"], "findings": many}}
    (tmp_path / "header.html").write_text(
        page(header_snapshot, PANELS_MEASURE, drill=doc), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="header.html#/c/{doc["campaign"]}" '
        f'style="border:0;width:{width}px;height:844px"></iframe></body>', encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert "error" not in got, got
    assert got["view"] <= width and got["scroll"] <= got["view"]
    assert got["list"][1] > got["list"][0] and len(got["rows"]) == 25
    if width == 1280:
        assert got["pane"]["left"] >= got["time"]["right"] and got["pane"]["top"] == got["time"]["top"]
        assert got["pane"]["bottom"] <= got["inner"] and got["pane"]["height"] >= 250
    else:
        assert got["pane"]["top"] >= got["time"]["bottom"]
        assert 280 <= got["chart"][1] <= got["chart"][0] + 1          # SPEC-0672: no swiping
        assert min(got["rows"]) >= 44
    for seen in got["opened"]:
        assert 0 <= seen["head"]["top"] and seen["head"]["bottom"] <= got["inner"], seen
        assert seen["focus"] == "← Findings"


ALL_EVENTS_MEASURE = """
window.onerror = function (m) { window.parent.postMessage(JSON.stringify({ error: String(m) }), "*"); };
setTimeout(function () {
  var all = function (s) {
    return Array.from(document.querySelectorAll(s), function (e) { return e.getBoundingClientRect().height; });
  };
  var got = { controls: { all: all(".pane-all"), notes: all("#drill-notes button"), gaps: all(".ident-gaps") } };
  document.querySelector(".pane-all").click();
  var item = document.querySelector("#drill-pane .pane-scroll");
  got.controls.runs = all("#drill-pane .pane-run");
  got.item = [item.clientHeight, item.scrollHeight];
  got.pane = document.querySelector("#drill-pane-card").getBoundingClientRect().height;
  got.view = document.documentElement.clientWidth;
  got.scroll = document.documentElement.scrollWidth;
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.mark.parametrize("width", [390, 1280])
def test_all_events_scrolls_inside_the_pane(header_snapshot, campaign_doc, tmp_path, width):
    """SPEC-0658: the longest item scrolls in the pane with no sideways overflow, and on a phone
    the new controls are tap targets."""
    runs = [{**campaign_doc["runs"][0], "run": f"{k:03d}-conformance_reviewer_" + "long" * 6}
            for k in range(30)]
    doc = {**campaign_doc, "runs": runs,
           "flow": {**campaign_doc["flow"], "gaps": ["one line unreadable " * 5]}}
    (tmp_path / "header.html").write_text(
        page(header_snapshot, ALL_EVENTS_MEASURE, drill=doc), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="header.html#/c/{doc["campaign"]}" '
        f'style="border:0;width:{width}px;height:844px"></iframe></body>', encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert "error" not in got, got
    assert got["view"] <= width and got["scroll"] <= got["view"], got
    assert got["item"][1] > got["item"][0] > 0, got
    assert got["pane"] <= (400 if width == 1280 else 0.7 * 844 + 1), got
    assert len(got["controls"]["runs"]) >= 30, got
    for name, heights in got["controls"].items():
        assert heights, name
        if width == 390:
            assert min(heights) >= 44, (name, heights)


PADDING_MEASURE = """
window.onerror = function (m) { window.parent.postMessage(JSON.stringify({ error: String(m) }), "*"); };
setTimeout(function () {
  var one = function (s) { return document.querySelector(s); };
  var all = function (s) { return Array.from(document.querySelectorAll(s)); };
  var tap = function (s) { one(s).dispatchEvent(new MouseEvent("click", { bubbles: true })); };
  var listed = function () { return !one("#drill-pane .pane-back") && !!one("#drill-pane .pane-all"); };
  var seen = function () {
    var pane = one("#drill-pane").getBoundingClientRect(), scroll = one("#drill-pane .pane-scroll");
    var back = one("#drill-pane .pane-back");
    var parts = all("#drill-pane .pane-scroll :is(h2, h3, p, .row, .pane-row, .tl, .tl-bar, .tl-loop)")
      .filter(function (e) { return e.getClientRects().length; }).map(function (e) {
        var r = e.getBoundingClientRect();
        return { what: e.tagName + " " + e.className + " " + e.textContent.slice(0, 30),
                 left: r.left - pane.left, right: pane.right - r.right };
      });
    return { parts: parts, back: back && back.getBoundingClientRect().left - pane.left,
             head: !!back && back.parentElement.classList.contains("item-head"),
             body: scroll.classList.contains("item-body"),
             wide: scroll.scrollWidth - scroll.clientWidth };
  };
  var leave = function () { tap("#drill-pane .pane-back"); return listed(); };
  var got = { list: seen(), items: {}, returned: [] };
  tap('#drill-pane .pane-row[data-k^="f:"]');
  got.finding = seen();
  got.returned.push(leave());
  ["ident-time", "ident-cost", "ident-gaps", "ident-notes"].forEach(function (k) {
    tap('[data-k="' + k + '"]');
    got.items[k] = seen();
    if (k === "ident-time") {
      one("#drill-pane .row .k").textContent = "a label much longer than the label column";
      got.values = all("#drill-pane .row .v").map(function (e) { return e.getBoundingClientRect().left; });
      got.long = seen();
    }
    got.returned.push(leave());
  });
  tap(".pane-all");
  got.items.all = seen();
  tap("#drill-pane .pane-run");
  got.run = seen();
  tap("#drill-pane .pane-back");
  got.returned.push(leave());
  if (one(".tc-row")) {                       /* a chart row is a target on a phone only */
    tap(".tc-row");
    got.row = seen();
    got.returned.push(leave());
  }
  window.parent.postMessage(JSON.stringify(got), "*");
}, 500);
"""


@pytest.mark.parametrize("width", [390, 1280])
def test_an_opened_items_text_keeps_off_the_pane_edges(header_snapshot, campaign_doc, tmp_path, width):
    """SPEC-0747: every item has the finding item's side padding and one column of row values."""
    doc = {**campaign_doc, "flow": {**campaign_doc["flow"], "findings": [finding(0)],
                                    "gaps": ["one line unreadable " * 5],
                                    "unplaced": {"runs": 2, "cost_usd": 1.5}}}
    got, = framed(header_snapshot, tmp_path, doc, PADDING_MEASURE, [[width, 844]])
    assert not got["list"]["body"], got["list"]
    assert got["finding"]["head"] and got["finding"]["body"], got["finding"]
    assert all(got["returned"]), got["returned"]
    for name, seen in {**got["items"], "long label": got["long"]}.items():
        assert seen["head"] and seen["body"] and seen["parts"], (name, seen)
        for part in seen["parts"]:
            assert part["left"] >= 11.5 and part["right"] >= 11.5, (name, part)
        assert abs(seen["back"] - got["finding"]["back"]) <= 0.5, (name, seen["back"], got["finding"]["back"])
        assert seen["wide"] <= 0, (name, seen["wide"])
    assert len(got["values"]) > 1 and max(got["values"]) - min(got["values"]) <= 0.5, got["values"]
    for name in ["run"] + (["row"] if width == 390 else []):
        assert got[name]["head"] and got[name]["body"], (name, got[name])
        assert got[name]["wide"] <= 0, (name, got[name])


INSET_MEASURE = """
window.onerror = function (m) { window.parent.postMessage(JSON.stringify({ error: String(m) }), "*"); };
setTimeout(function () {
  var one = function (s) { return document.querySelector(s); };
  var all = function (s, root) { return Array.from((root || document).querySelectorAll(s)); };
  var card = one("#drill-pane-card").getBoundingClientRect();
  var at = function (e) {                        /* from the card's outer edges */
    var r = e.getBoundingClientRect();
    return { left: r.left - card.left, right: card.right - r.right, over: e.scrollWidth - e.clientWidth };
  };
  var content = function (e) {                   /* where the content box starts */
    return e.getBoundingClientRect().left - card.left + parseFloat(getComputedStyle(e).paddingLeft);
  };
  var meta = function (e) {
    var got = at(e);
    got.scroll = e.scrollHeight; got.client = e.clientHeight; got.lines = all("p", e).length;
    return got;
  };
  var sideways = function () {
    var d = document.documentElement, list = one("#drill-pane .pane-scroll");
    return [d.scrollWidth - d.clientWidth, list.scrollWidth - list.clientWidth];
  };
  var got = {
    entries: all("#drill-pane .pane-entry").map(function (e) {
      return { texts: all(":scope > p", e).map(at), own: at(e.querySelector(".pane-entry-title")),
               pic: at(e.querySelector(".pane-pic")),
               meta: meta(e.querySelector(".pane-meta")) };
    }),
    metas: all("#drill-pane .pane-meta").map(meta),
    rows: all("#drill-pane .pane-scroll > .pane-strip").map(function (e) {
      return { indent: getComputedStyle(e).paddingLeft, meta: meta(e.querySelector(".pane-meta")) };
    }),
    rem: parseFloat(getComputedStyle(document.documentElement).fontSize),
    heading: content(one("#drill-pane .pane-head h2")),
    groups: all("#drill-pane .pane-group").map(content),
    marks: all("#drill-pane button.pane-row .pane-sev").map(function (e) { return at(e).left; }),
    sideways: sideways()
  };
  one('#drill-pane .pane-row[data-k="f:k0"]').dispatchEvent(new MouseEvent("click", { bubbles: true }));
  got.item = {
    strips: all("#drill-pane .item-body > .pane-strip").map(function (e) {
      var c = getComputedStyle(e);
      return { pics: all(".pane-pic", e).length, left: c.paddingLeft, right: c.paddingRight };
    }),
    metas: all("#drill-pane .pane-meta").map(meta),
    sideways: sideways()
  };
  window.parent.postMessage(JSON.stringify(got), "*");
}, 500);
"""


@pytest.mark.parametrize("width,height,mark", [(1440, 860, 9), (390, 844, 1)])
def test_the_findings_panels_entries_keep_off_its_edges(header_snapshot, campaign_doc, tmp_path,
                                                        width, height, mark):
    """SPEC-1006: entries have the finding rows' desktop inset at both sizes, their pictures and
    metadata start with their text, metadata is shown whole, and nothing else moves."""
    six = {k: [f"value one for {k}", "value two"]
           for k in ("net", "page", "panel", "screen", "width", "theme")}

    def entry(key, **more):
        return {"key": key, "files": [{"sha256": "a" * 64, "caption": "a picture", "role": "before"}],
                "metadata": six, **more}

    attachments = {
        "findings": [entry("k0", title="finding 0")],
        "attached": [entry("elsewhere", title="An entry that no row has " * 4, severity="major")],
        "decisions": [entry("d1", title="Planned layout of the Findings panel " * 3,
                            reason="The decision text needs the same inset as the rows. " * 8
                                   + "x" * 200,
                            metadata={**six, "net": ["y" * 200]})]}
    doc = {**campaign_doc, "attachments": attachments,
           "flow": {**campaign_doc["flow"], "findings": [finding(0), finding(1)]}}
    got, = framed(header_snapshot, tmp_path, doc, INSET_MEASURE, [[width, height]])

    assert len(got["entries"]) == 2 and [len(e["texts"]) for e in got["entries"]] == [2, 2], got
    for e in got["entries"]:
        for text in e["texts"]:
            assert abs(text["left"] - 9) <= 0.5 and text["right"] >= 8.5 and text["over"] <= 0, e
        assert abs(e["pic"]["left"] - e["own"]["left"]) <= 0.5, e
        assert abs(e["meta"]["left"] - e["own"]["left"]) <= 0.5 and e["meta"]["right"] >= 8.5, e
    assert len(got["metas"]) == 3 and len(got["item"]["metas"]) == 1, got
    for m in got["metas"] + got["item"]["metas"]:
        assert m["lines"] == 6 and m["scroll"] == m["client"] > 4.5 * got["rem"], m
    row, = got["rows"]
    indent = 1.1 * got["rem"]
    assert abs(float(row["indent"][:-2]) - indent) <= 0.5, row
    assert abs(row["meta"]["left"] - (1 + indent)) <= 0.5 and row["meta"]["right"] >= 8.5, row
    assert abs(got["heading"] - 13) <= 0.5, got["heading"]
    assert len(got["groups"]) == 3 and all(abs(g - 9) <= 0.5 for g in got["groups"]), got["groups"]
    assert len(got["marks"]) == 2 and all(abs(m - mark) <= 0.5 for m in got["marks"]), got["marks"]
    if width == 1440:
        assert abs(got["entries"][0]["own"]["left"] - got["marks"][0]) <= 0.5, got
    assert max(got["sideways"] + got["item"]["sideways"]) <= 0, got
    strip, = got["item"]["strips"]
    assert strip == {"pics": 1, "left": "0px", "right": "0px"}, strip


# ---- SPEC-0662: one screen, no page scroll ----

FRAME = """<!doctype html><body style="margin:0"><script>
var sizes = %s, seen = [];
addEventListener("message", function (e) {
  seen.push(JSON.parse(e.data));
  var f = document.querySelector("iframe"), next = sizes[seen.length];
  if (next) {                  /* headless draws no frame, so the page is told it was resized */
    f.style.width = next[0] + "px"; f.style.height = next[1] + "px";
    f.getBoundingClientRect(); f.contentWindow.postMessage("resized", "*"); return;
  }
  var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";
  p.textContent = JSON.stringify(seen);
});</script>
<iframe src="header.html#/c/%s" style="border:0;width:%dpx;height:%dpx"></iframe></body>"""

ONE_SCREEN = """
window.onerror = function (m, src, line, col, err) {
  window.parent.postMessage(JSON.stringify({ error: String(m) + " " + (err && err.stack) }), "*"); };
var one = function (s) { return document.querySelector(s); };
var all = function (s) { return Array.from(document.querySelectorAll(s)); };
var box = function (e) {
  if (typeof e === "string") e = one(e);
  var r = e.getBoundingClientRect();
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
};
var shown = function (e) { return e.getClientRects().length > 0; };
var page = function () {
  var d = document.documentElement;
  return { view: d.clientWidth, inner: window.innerHeight, scroll: d.scrollWidth, tall: d.scrollHeight };
};
/* every control of the campaign page; a radio's or checkbox's target is its label */
var targets = function () {
  return all("#drill button, #drill a, #drill summary, #drill input, #drill select, #drill textarea, #drill [tabindex]")
    .map(function (e) { return /^(radio|checkbox)$/.test(e.type) ? e.closest("label") || e : e; }).filter(shown)
    .map(function (e) {
      var r = box(e);
      return { what: e.tagName + " " + (e.getAttribute("class") || "") + " " + e.textContent.slice(0, 30),
               width: r.width, height: r.height };
    });
};
var still = function () {
  return all(".run-mark, .run-more, .tc-bar, .tc-mark, .tc-band").map(function (e) {
    return { tab: e.hasAttribute("tabindex"), pointer: getComputedStyle(e).pointerEvents };
  });
};
function seen() {
  var draw = one("#drill-draw"), chart = one("#drill-chart"), svg = one("#drill-draw svg"), tc = one("#drill-chart svg");
  var got = page();
  got.top = box("#topbar"); got.ident = box(".ident-line"); got.flow = box("#drill .flow-full");
  got.time = box("#drill-time-card"); got.pane = box("#drill-pane-card");
  got.draw = { height: draw.clientHeight, width: draw.clientWidth, inner: draw.scrollWidth, svg: +svg.getAttribute("height"),
               drawn: +svg.getAttribute("width") };
  got.chart = tc && shown(chart) ? { height: chart.clientHeight, width: chart.clientWidth,
                                     svg: +tc.getAttribute("height"), drawn: +tc.getAttribute("width") } : null;
  got.rounds = all("#drill-rounds button").map(function (e) { return box(e).height; });
  got.titles = all("#drill h2").map(function (e) { return getComputedStyle(e).textTransform; });
  got.legend = getComputedStyle(one("#legend")).display;
  got.card = shown(one("#drill-state")) && !!one("#drill .handover");
  var hint = one(".run-hint");
  got.hint = { text: hint.textContent, display: getComputedStyle(hint).display, width: box(hint).width };
  got.style = { title: getComputedStyle(one(".ident-title")).fontSize, card: !!one(".ident-line").closest(".card"),
    plain: [".ident-line", ".ident-time", ".ident-cost"].map(function (s) {
      var c = getComputedStyle(one(s));
      return [c.borderTopWidth, c.borderRightWidth, c.borderBottomWidth, c.borderLeftWidth, c.backgroundColor];
    }) };
  got.parts = {};
  [".ident-title", ".ident-state", ".ident-time", ".ident-cost", "#drill-updated"].forEach(function (s) {
    var e = one(s);
    got.parts[s] = { cut: e.scrollWidth > e.clientWidth, right: box(e).right, height: box(e).height,
                     title: e.getAttribute("title"), text: e.textContent };
  });
  return got;
}
"""

SIZES = ONE_SCREEN + """
setTimeout(function () {
  one("#drill-rounds button").click();          /* an older round has the send-back line */
  var got = seen(), list = one("#drill-pane .pane-scroll"), draw = one("#drill-draw");
  got.list = [list.clientHeight, list.scrollHeight];
  got.clipped = ["#drill-time-card", "#drill-pane-card", "#drill-draw"].some(function (s) {
    for (var e = one(s).parentElement; e && e !== document.body; e = e.parentElement) {
      if (getComputedStyle(e).overflowY === "hidden") return true;
    }
    return false;
  });
  draw.scrollTop = draw.scrollHeight; draw.scrollLeft = 0;
  var back = one("#drill-draw .run-back-text");
  got.back = back && { at: box(back), host: box(draw) };
  draw.scrollTop = 0;
  one(".pane-all").click();
  got.opened = page();
  window.parent.postMessage(JSON.stringify(got), "*");
}, 500);
"""


def framed(header_snapshot, tmp_path, doc, js, sizes, scrollbars=False):
    """The campaign page of `doc` in a frame of the first size, then resized to each further one."""
    (tmp_path / "header.html").write_text(page(header_snapshot, js, drill=doc), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(FRAME % (json.dumps(sizes), doc["campaign"], *sizes[0]), encoding="utf-8")
    got = measure(frame, max(800, *(w for w, _ in sizes)), scrollbars=scrollbars)
    assert len(got) == len(sizes) and not any("error" in g for g in got), got
    return got


def finding(n):
    return {"key": f"k{n}", "title": f"finding {n} " + "long words " * 8, "severity": "major",
            "status": "open", "loops": [1, 2, 3], "personas": ["conformance_reviewer"],
            "node": "reviewers", "detail": "d", "files": []}


def screen_campaign(base, which):
    doc = stepped_campaign(base, rounds=4 if which == "four" else 3)
    for loop in doc["artifacts"]["loops"]:           # the reviewer item shows the loop's dataflow
        loop["packet"].update(prior={"open": 0, "fixed": 0, "waived": 0}, partial=1, none=1)
        loop["collation"]["out"] = []
    doc["flow"]["findings"] = [{**finding(n), "personas": ["correctness"]} for n in range(25 if which == "many" else 3)]
    doc["state"] = {**doc["state"], "park": None, "title": "A long title " * 12}
    if which == "running":
        doc["state"]["state"] = "GATING"
        doc["flow"] = {**doc["flow"], "finished": False, "current_leaf": "gate_run"}
    if which == "parked":
        doc["state"] = {**doc["state"], "state": "PARKED", "loop": 3,
                        "park": {"reason": "loop_exhausted", "detail": "three of three loops " * 40}}
        doc["handover"] = {"parked_at": "2026-12-25T10:00:00+00:00", "owner": "conductor", "waits_on": "you",
                           "rounds": [{"loop": n, "score": 60 + n, "pass_score": 80, "major": 1, "must_fix": 0}
                                      for n in (1, 2, 3)],
                           "word": {"text": "The steward said a lot. " * 30}, "decision": None, "question": None,
                           "hold": None, "resume_at": None, "estimated_usd": 1.5,
                           "loops": 3, "loop_max": 3, "resume_to": "IMPLEMENTING",
                           "modes": ["continue", "review", "fresh"], "last_review": ["k1"]}
    return doc


def laid_out(got):
    """From 821 px: identity line, the flow across, then chart and pane, as the mockup spaces them."""
    assert got["ident"]["top"] >= got["top"]["bottom"] - 1 and 36 <= got["ident"]["height"] <= 41
    assert got["flow"]["top"] - got["ident"]["bottom"] == pytest.approx(0, abs=1)
    for low in (got["time"], got["pane"]):
        assert low["top"] - got["flow"]["bottom"] == pytest.approx(10, abs=1)
    assert got["pane"]["left"] - got["time"]["right"] == pytest.approx(10, abs=1)
    assert got["flow"]["left"] == got["time"]["left"] and got["flow"]["right"] == got["pane"]["right"]


def one_screen(got, height):
    for at in (got, got["opened"]):
        assert at["tall"] == height and at["scroll"] <= at["view"], at
    laid_out(got)
    assert all(26 <= h <= 30 for h in got["rounds"]), got["rounds"]
    assert set(got["titles"]) == {"none"} and got["legend"] == "none"
    assert got["hint"]["text"] == "line width is the number of findings passed on"
    assert got["hint"]["display"] != "none" and got["hint"]["width"] > 0, got["hint"]
    # no card round the line, a large title, and time and cost that look like text
    assert got["style"] == {"title": "17px", "card": False,
                            "plain": [["0px"] * 4 + ["rgba(0, 0, 0, 0)"]] * 3}
    assert got["draw"]["svg"] >= 250


@pytest.mark.parametrize("which", ["four", "running", "parked", "many"])
@pytest.mark.parametrize("width,height", [(1280, 680), (1440, 900)])
def test_the_campaign_page_is_one_screen(header_snapshot, campaign_doc, tmp_path, width, height, which):
    got, = framed(header_snapshot, tmp_path, screen_campaign(campaign_doc, which), SIZES, [[width, height]])
    one_screen(got, height)
    assert got["draw"]["height"] >= 250
    assert got["draw"]["height"] - 1 <= got["draw"]["svg"] <= got["draw"]["height"]    # whole pixels
    assert got["card"] == (which == "parked")
    if which != "parked":
        assert max(170, got["chart"]["height"] - 1) <= got["chart"]["svg"] <= max(170, got["chart"]["height"])
        assert got["chart"]["width"] - got["chart"]["drawn"] in (0, 1)
    if height == 900:
        assert 375 <= got["flow"]["height"] <= 395
    if which == "many":
        assert got["list"][1] > got["list"][0]


@pytest.mark.parametrize("which", ["four", "running", "parked", "many"])
def test_a_narrow_computer_window_keeps_one_screen(header_snapshot, campaign_doc, tmp_path, which):
    """821 px, with real scrollbars: the drawing swipes and keeps its height; the title gives way."""
    doc = screen_campaign(campaign_doc, which)
    js = SIZES.replace("var got = seen()", 'one("#drill-updated").textContent = '
                       '"updated 10:00:00 · last reload failed (503)"; var got = seen()')
    got, = framed(header_snapshot, tmp_path, doc, js, [[821, 680]], scrollbars=True)
    one_screen(got, 680)
    assert got["draw"]["inner"] > got["draw"]["width"] and got["draw"]["svg"] >= 250
    if which in ("four", "many"):
        back, host = got["back"]["at"], got["back"]["host"]
        assert host["top"] <= back["top"] and back["bottom"] <= host["bottom"], got["back"]
    parts = got["parts"]
    assert parts[".ident-title"]["cut"] and parts[".ident-title"]["title"] == doc["state"]["title"]
    assert parts[".ident-title"]["text"] == doc["state"]["title"]
    assert not any(parts[s]["cut"] for s in (".ident-state", ".ident-time", ".ident-cost"))
    assert parts[".ident-cost"]["right"] <= got["view"] and parts[".ident-title"]["height"] < 30


def test_a_short_window_scrolls_the_page_and_clips_nothing(header_snapshot, campaign_doc, tmp_path):
    got, = framed(header_snapshot, tmp_path, screen_campaign(campaign_doc, "many"), SIZES, [[1280, 500]])
    assert got["tall"] == 620 and not got["clipped"]
    assert max(got["time"]["bottom"], got["pane"]["bottom"]) <= 620


RESIZE = ONE_SCREEN + """
var post = function () { window.parent.postMessage(JSON.stringify(seen()), "*"); };
addEventListener("message", function (e) {
  if (e.data !== "resized") return;
  setTimeout(function () { dispatchEvent(new Event("resize")); setTimeout(post, 100); }, 200);
});
setTimeout(post, 500);
"""


def test_a_resize_redraws_to_the_hosts(header_snapshot, campaign_doc, tmp_path):
    first, big, phone, again = framed(header_snapshot, tmp_path, screen_campaign(campaign_doc, "four"), RESIZE,
                                      [[1280, 680], [1440, 900], [390, 844], [1280, 680]])
    for got in (first, big, again):
        assert got["draw"]["height"] - got["draw"]["svg"] in (0, 1)
        assert got["chart"]["height"] - got["chart"]["svg"] in (0, 1) and got["chart"]["width"] - got["chart"]["drawn"] in (0, 1)
    assert big["draw"]["svg"] > first["draw"]["svg"] == again["draw"]["svg"]
    assert phone["draw"]["svg"] == 290 and phone["chart"]["svg"] == 300


PHONE = ONE_SCREEN + """
setTimeout(function () {
  var got = seen(), found = [], kept = [];
  var note = function () { found = found.concat(targets()); };
  var click = function (e) { e.dispatchEvent(new MouseEvent("click", { bubbles: true })); };
  got.still = still();
  got.boxes = all("#drill-draw .run-node .run-box").map(function (e) { return box(e).height; });
  note();
  all("#drill details").forEach(function (d) { d.open = true; });
  note();
  var resume = one("#drill .act-resume");
  if (resume) { resume.click(); note(); }
  one(".pane-all").click(); note();
  click(one('[data-box="rev:correctness"]')); note();
  got.reviewer = all("#drill-pane .pane-row").length;
  if (resume) one("#drill-swap").click();
  got.swapped = seen().chart;
  all("#drill-chart .tc-row").forEach(function (row) {
    got.still = got.still.concat(still());
    click(row); note();
    var entries = all("#drill-pane .pane-row");
    kept.push({ row: row.getAttribute("data-k"), height: box(row).height, width: box(row).width,
                entries: entries.map(function (e) { return e.textContent; }) });
    entries[0].click(); note();
    kept[kept.length - 1].pushed = one("#drill-pane h2.it-h").textContent;
    one("#drill-pane .pane-back").click();
  });
  got.targets = found;
  got.rows = kept;
  got.after = page();
  window.parent.postMessage(JSON.stringify(got), "*");
}, 500);
"""


@pytest.mark.parametrize("which", ["four", "parked", "many"])
def test_a_phone_is_one_column_of_44_px_targets(header_snapshot, campaign_doc, tmp_path, which):
    doc = screen_campaign(campaign_doc, which)
    doc["facts"]["decisions"] = [{"ts": "2026-12-25T10:07:00Z", "seq": 1, "by": "conductor",
                                  "kind": "resume", "text": "go on"}]
    got, = framed(header_snapshot, tmp_path, doc, PHONE, [[390, 844]])
    assert got["scroll"] <= got["view"] and got["after"]["scroll"] <= got["after"]["view"]
    assert got["ident"]["bottom"] <= got["flow"]["top"] and got["flow"]["bottom"] <= got["time"]["top"]
    assert got["time"]["bottom"] <= got["pane"]["top"]
    assert got["draw"]["svg"] == 290 and got["draw"]["inner"] > got["draw"]["width"]
    assert got["hint"]["display"] == "none"
    small = [t for t in got["targets"] if t["width"] < 43.5 or t["height"] < 43.5]
    assert got["targets"] and not small, small
    assert min(got["boxes"]) >= 44
    assert len(got["still"]) > 3 and not any(e["tab"] or e["pointer"] != "none" for e in got["still"])
    assert got["swapped"]["svg"] == 300 and 280 <= got["swapped"]["drawn"] <= 390
    # every visit and decision is behind its row's item, every finding behind its reviewer's
    visits = sum(len(r["entries"]) for r in got["rows"] if r["row"] != "row:decision")
    assert visits == len(doc["facts"]["visits"])
    assert [r["entries"][0].split(" · ")[1] for r in got["rows"] if r["row"] == "row:decision"] == ["resume"]
    assert all(r["height"] == pytest.approx(44, abs=0.5) and 280 <= r["width"] <= 390 for r in got["rows"])
    # SPEC-0657 heads an opened visit: the spec and closing stages have no round
    heads = {"row:spec": "Spec", "row:implement": "Implement, round ", "row:gate": "Gates, round ",
             "row:review": "Review, round ", "row:close": "Closing", "row:decision": "Decision: "}
    assert all(r["pushed"].startswith(heads[r["row"]]) for r in got["rows"])
    assert got["reviewer"] >= (25 if which == "many" else 0)


HOME = """
setTimeout(function () {
  var seen = function () {
    return [document.body.classList.contains("is-run"), getComputedStyle(document.getElementById("legend")).display];
  };
  var got = [seen()];
  location.hash = "#/roadmap";
  setTimeout(function () {
    got.push(seen());
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify(got);
  }, 200);
}, 500);
"""


def test_only_the_home_page_hides_the_shared_legend_outside_a_campaign(header_snapshot, tmp_path):
    # SPEC-0661 drops the legend on home; the other views keep it, and none of them is `is-run`
    out = tmp_path / "home.html"
    out.write_text(page(header_snapshot, HOME), encoding="utf-8")
    assert measure(out, 1280) == [[False, "none"], [False, "block"]]


def test_five_reviewers_make_a_drawing_that_scrolls_in_its_panel(header_snapshot, campaign_doc, tmp_path):
    doc = stepped_campaign(campaign_doc, ("security", "docs"))
    got, = framed(header_snapshot, tmp_path, doc, SIZES, [[1280, 680]])
    assert got["draw"]["svg"] == 250 + 2 * 48 > got["draw"]["height"]
    assert got["tall"] == 680


# SPEC-0672 section 5: x, y, width, height as measured in the approved mockup
PINNED = {(1440, 900): {"top": (0, 0, 1440, 44), "ident": (0, 44, 1440, 39), "flow": (14, 83, 1412, 387),
                        "time": (14, 480, 840, 408), "pane": (864, 480, 562, 408), "head": 38},
          (1280, 680): {"top": (0, 0, 1280, 44), "ident": (0, 44, 1280, 39), "flow": (14, 83, 1252, 292),
                        "time": (14, 386, 743, 282), "pane": (767, 386, 499, 282), "head": 38}}
GEOMETRY = """
setTimeout(function () {
  var got = {};
  Object.entries(__SELECT__).forEach(function (e) {
    var r = document.querySelector(e[1]).getBoundingClientRect();
    got[e[0]] = e[0] === "head" ? r.height : [r.x, r.y, r.width, r.height];
  });
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  window.parent.postMessage(out.textContent, "*");
}, 600);
"""
LIVE_BOXES = {"top": "header.top", "ident": ".ident-line", "flow": ".card.flow-full", "time": "#drill-time-card",
              "pane": "#drill-pane-card", "head": ".card.flow-full .run-head"}
MOCK_BOXES = {"top": ".top", "ident": ".id", "flow": ".panel.flow", "time": ".panel.time", "pane": ".panel.find",
              "head": ".flow .ph"}


def assert_pinned(got, size):
    for name, want in PINNED[size].items():
        assert got[name] == pytest.approx(want, abs=2), (name, got)


@pytest.mark.parametrize("size", sorted(PINNED))
def test_the_pinned_table_is_the_mockups(tmp_path, size):
    """SPEC-0672: the numbers cannot drift from the mockup."""
    mock = (Path(__file__).parent.parent / "docs" / "design" / "run-page-mockup.html").read_text(encoding="utf-8")
    script = "<script>" + GEOMETRY.replace("__SELECT__", json.dumps(MOCK_BOXES)) + "</script></body>"
    (tmp_path / "mock.html").write_text(mock.replace("</body>", script), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="mock.html" style="border:0;width:{size[0]}px;height:{size[1]}px"></iframe></body>',
        encoding="utf-8")
    assert_pinned(measure(frame, size[0]), size)


@pytest.mark.parametrize("which", ["four", "running", "parked", "many"])
@pytest.mark.parametrize("size", sorted(PINNED))
def test_the_live_page_matches_the_pinned_boxes(header_snapshot, campaign_doc, tmp_path, size, which):
    got, = framed(header_snapshot, tmp_path, screen_campaign(campaign_doc, which),
                  GEOMETRY.replace("__SELECT__", json.dumps(LIVE_BOXES)), [list(size)])
    assert_pinned(got, size)


FOLD_MEASURE = """
window.onerror = function (m) { window.parent.postMessage(JSON.stringify({ error: String(m) }), "*"); };
setTimeout(function () {
  var one = function (s) { return document.querySelector(s); };
  var tap = function (e) { e.dispatchEvent(new MouseEvent("click", { bubbles: true })); };
  var open = function (id) {
    tap(one('#drill-draw [data-box="' + id + '"]'));
    return one("#drill-pane details.it-more");
  };
  var fold = open("implement");
  var got = { closed: !fold.open, summary: fold.querySelector("summary").textContent,
              inside: fold.children.length - 1 };
  fold.open = true;
  setTimeout(function () {                        /* `toggle` is dispatched later */
    tap(one("#drill-pane .pane-back"));
    got.kept = open("implement").open;
    tap(one("#drill-pane .pane-back"));
    var none = open("divergence");                /* a step that never ran has no runs to fold */
    got.idle = !none;
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify(got);
    if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
  }, 100);
}, 500);
"""


def test_an_opened_items_runs_are_folded_and_stay_open(header_snapshot, campaign_doc, tmp_path):
    """SPEC-0672: the runs and their cost sit closed under the view, kept open once opened."""
    got, = framed(header_snapshot, tmp_path, stepped_campaign(campaign_doc), FOLD_MEASURE, [[1280, 680]])
    assert got["closed"] and got["summary"] == "Runs and cost" and got["inside"] >= 1, got
    assert got["kept"] and got["idle"], got


# ---- SPEC-0692: the project tag and both numbers ------------------------------------------------

NAMES_MEASURE = """
setTimeout(function () {
  var bad = [], d = document.documentElement;
  var within = function (e) {                     /* `e` lies inside every box that clips it */
    var r = e.getBoundingClientRect();
    for (var p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      var s = getComputedStyle(p), b = p.getBoundingClientRect();
      if (s.overflowX !== "visible" && (r.left < b.left - 1 || r.right > b.right + 1)) return false;
      if (s.overflowY === "hidden" && (r.top < b.top - 1 || r.bottom > b.bottom + 1)) return false;
    }
    return r.width > 0 && r.right <= window.innerWidth + 1;
  };
  var check = function (where) {
    document.querySelectorAll(where + " .pj, " + where + " .np").forEach(function (e) {
      if (!e.getClientRects().length) return;
      if (e.getClientRects().length > 1 || e.scrollWidth > e.clientWidth + 1 && e.clientWidth || !within(e))
        bad.push([where, e.textContent]);
    });
  };
  var all = function (q) { return Array.from(document.querySelectorAll(q)); };
  var row = document.querySelector(".dock button.q");
  if (row) row.click();
  setTimeout(function () {
    check("body");
    var clipped = all(".grid button.it").filter(function (c) { return c.scrollHeight > c.clientHeight + 1; })
      .map(function (c) { return c.textContent.slice(0, 40); });
    all(".dock .panel button.q").forEach(function (r) {      /* no row is cut off by its panel */
      var p = r.closest(".panel").getBoundingClientRect();
      if (r.getClientRects().length && r.getBoundingClientRect().bottom > p.bottom + 1)
        clipped.push(r.textContent.slice(0, 40));
    });
    var panels = all(".dock .panel").map(function (p) {
      var more = p.querySelector("h2 button");
      return { rows: p.querySelectorAll("button.q").length,
               more: more && !more.hidden ? parseInt(more.textContent, 10) : 0 };
    });
    var more = document.querySelector(".grid .more b");
    /* a title beside the name with room to give: the name may not have wrapped before it */
    var split = all(".grid button.it > span:first-child").filter(function (h) {
      var t = h.querySelector(":scope > .el"), np = h.querySelectorAll(".np");
      return t && np.length > 1 && t.clientWidth > 5 * parseFloat(getComputedStyle(t).fontSize) + 1 &&
        Math.abs(np[0].getBoundingClientRect().top - np[1].getBoundingClientRect().top) > 1;
    }).map(function (h) { return h.textContent.slice(0, 80); });
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify({ bad: bad, clipped: clipped, panels: panels, split: split,
      large: all(".grid button.it.L").length, cards: all(".grid button.it").length, folded: more ? parseInt(more.textContent.slice(2), 10) : 0,
      wide: d.scrollWidth - window.innerWidth, tags: all(".pj").length,
      text: document.body.textContent, title: document.title });
    if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
  }, 300);
}, 600);
"""


def named(base, n, queued):
    """`crowded` with names: cross-project waits on a `BOARDWRIGHT-0002` item and a needs-you bar."""
    def ident(project, i, spec=None, **more):
        return {"project": project, "kind": "work", "idea_id": f"IDEA-{1600 + i}",
                "spec_id": spec or f"SPEC-{i:04d}", **more}
    board = ident("boardwright", 8, "BOARDWRIGHT-0002")
    snap = crowded(base, n, 1, queued)
    snap.update(waiting=[], conductor_handling=[])
    snap["project_slots"] = {"Meta-Tools": 1, "boardwright": 2, "comfort-assistant": 3}
    for i, row in enumerate(snap["active"]):
        row.update(project="comfort-assistant", identity=ident("comfort-assistant", i))
    snap["active"][0].update(project="boardwright", spec_id="BOARDWRIGHT-0002", identity=board)
    for i, row in enumerate(snap["backlog"]["rows"]):
        row.update(project="comfort-assistant", ready=False, blocked_by=["waiting on BOARDWRIGHT-0002 (accepted)"],
                   identity=ident("comfort-assistant", i, refs={"BOARDWRIGHT-0002": board}))
    for i, row in enumerate(snap["delivered"]):
        row.update(project="comfort-assistant", identity=ident("comfort-assistant", i))
    snap["inbox"]["escalations"][0]["identity"] = board
    return snap


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
@pytest.mark.parametrize("n,queued", [(1, 3), (2, 3), (4, 3), (3, 3), (9, 16)])
def test_tags_and_numbers_are_whole(header_snapshot, tmp_path, width, height, n, queued):
    (tmp_path / "home.html").write_text(page(named(header_snapshot, n, queued), NAMES_MEASURE),
                                        encoding="utf-8")
    frame = tmp_path / "names.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="home.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, max(width, 800))
    text = got.pop("text")
    assert not got["bad"] and not got["clipped"] and got["wide"] <= 0 and got["tags"], got
    assert not got["split"], got
    if width > 820 and n in (1, 2, 4):                          # the large cards are drawn
        assert got["large"] == n, got
    assert "waits for boardwrightIDEA-1608 / BOARDWRIGHT-0002" in text, got
    assert got["cards"] + got["folded"] == n, got
    for panel in got["panels"]:
        assert panel["rows"] + panel["more"] == queued, got


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_the_campaign_header_names_the_item_whole(header_snapshot, campaign_doc, tmp_path, width, height):
    doc = json.loads(json.dumps(campaign_doc))
    doc["state"].update(title="A very long campaign title " * 6, identity={
        "project": "comfort-assistant", "kind": "work", "idea_id": "IDEA-1608",
        "spec_id": "BOARDWRIGHT-0002"})
    doc["project_slots"] = {"comfort-assistant": 3}
    (tmp_path / "home.html").write_text(page(header_snapshot, NAMES_MEASURE, drill=doc), encoding="utf-8")
    frame = tmp_path / "campaign.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="home.html#/c/{doc["campaign"]}" style="border:0;width:{width}px;height:{height}px">'
        '</iframe></body>', encoding="utf-8")
    got = measure(frame, max(width, 800))
    text = got.pop("text")
    assert not got["bad"] and got["wide"] <= 0, got
    assert "comfort-assistantIDEA-1608 / BOARDWRIGHT-0002" in text, got
    assert got["title"] == "IDEA-1608 / BOARDWRIGHT-0002 \u00b7 comfort-assistant \u00b7 nightwright", got


ROAD_MEASURE = """
setTimeout(function () {
  var d = document.documentElement;
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ view: d.clientWidth, scroll: d.scrollWidth,
    blocks: document.querySelectorAll(".road-block").length,
    projects: document.querySelectorAll(".road-group").length });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def roadmap(names):
    """Per project a chain of five with long titles and ids, an epic card, and a wait on the next
    project."""
    long = "A title that does not fit one box " * 4 + "x" * 60
    items, epics = [], []
    for p, name in enumerate(names):
        for n in range(5):
            items.append({
                "key": f"{name}/S-{n}", "project": name, "id": f"S-{n}", "kind": "spec",
                "idea_id": f"IDEA-{p}{n}00", "spec_id": "none" if n % 2 else f"SPEC-{p}{n}00",
                "title": long, "short_title": long, "epic": "none", "state": "none", "started": False,
                "row": "none", "needs": [f"S-{n - 1}"] if n else [], "other_waits": [],
                "remote_waits": [] if n else [{"ref": "x", "project": names[(p + 1) % len(names)],
                                                "key": f"{names[(p + 1) % len(names)]}/S-1"}],
                "section": "blocked"})
        epics.append({"key": f"{name}/E", "project": name, "id": "E", "title": long, "short_title": long,
                      "finished": 3, "dropped": 1, "total": 40, "row": "none"})
    return {"summary": {"running": 0, "queued": 0, "slots": {"free": 1}, "finished": 0, "ideas": 0},
            "sections": [], "ideas": [], "map": {"items": items, "epics": epics},
            "projects": [{"name": n, "slot": i, "parked": 1, "running": 1, "queued": 0, "items": 5,
                          "ideas": 0} for i, n in enumerate(names)]}


@pytest.mark.parametrize("count", [2, 8])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_roadmap_never_scrolls_sideways(header_snapshot, tmp_path, count, scheme):
    """SPEC-0690: at 1440 and 390 px, with long titles and long project names."""
    names = [f"project-with-a-rather-long-name-{n}" for n in range(count)]
    doc = page(header_snapshot, ROAD_MEASURE, stored=scheme, road=roadmap(names))
    (tmp_path / "road.html").write_text(doc, encoding="utf-8")
    for width in (1440, 390):
        frame = tmp_path / f"frame{width}.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="road.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
            encoding="utf-8")
        got = measure(frame, max(width, 800), scrollbars=False)
        assert (got["blocks"], got["projects"]) == (5 * count, count), got
        assert got["scroll"] <= got["view"], (width, got)


IDEAS_MEASURE = """
setTimeout(function () {
  var d = document.documentElement;
  document.querySelectorAll(".road-ideas-fold").forEach(function (b) { b.click(); });
  var group = document.querySelector(".road-ideas");
  var tops = Array.from(document.querySelectorAll(".road-key-item"), function (e) {
    return Math.round(e.getBoundingClientRect().top); });
  var blocks = document.querySelectorAll(".road-block"), tip = null;
  if (blocks.length) {
    blocks[blocks.length - 1].dispatchEvent(new MouseEvent("mouseenter"));
    var card = document.getElementById("road-tip"), list = document.getElementById("road-list");
    if (card && getComputedStyle(card).display !== "none") {
      var c = card.getBoundingClientRect(), l = list.getBoundingClientRect();
      tip = { left: c.left - l.left, right: l.right - c.right, width: c.width };
    }
  }
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ view: d.clientWidth, scroll: d.scrollWidth,
    height: group ? group.getBoundingClientRect().height : 0, tops: tops, tip: tip,
    ideas: document.querySelectorAll(".road-idea:not(.is-gap)").length });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def ideas_road(ideas, follow_ups):
    """One project of a long-named chain with `ideas` and `follow_ups` long, unbroken titles."""
    doc = roadmap(["project-with-a-rather-long-name"])
    doc["ideas"] = [{"id": f"IDEA-{n}", "project": "project-with-a-rather-long-name",
                     "title": ("nwfu: " if n >= ideas else "") + "x" * 90 + " and words " * 6,
                     "explored": n % 3 == 0, "follow_up": n >= ideas, "updated": "[2026-12-01 Tue]"}
                    for n in range(ideas + follow_ups)]
    return doc


def road_framed(tmp_path, name, doc, width):
    frame = tmp_path / f"{name}-{width}.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="{name}.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
        encoding="utf-8")
    (tmp_path / f"{name}.html").write_text(doc, encoding="utf-8")
    return measure(frame, max(width, 800), scrollbars=False)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_idea_group_keeps_its_height_and_the_page_its_width(header_snapshot, tmp_path, scheme):
    """SPEC-0706: at 1440 and 390 px, with 0 and 400 ideas, and with 16 against 219 and 171
    follow-ups; the key is one line when wide, and the card stays inside the list."""
    cases = {"none": (0, 0), "many": (400, 0), "few": (16, 0), "both": (219, 171)}
    pages = {name: page(header_snapshot, IDEAS_MEASURE, stored=scheme, road=ideas_road(*case))
             for name, case in cases.items()}
    for width, size in ((1440, 15), (390, 6)):
        got = {name: road_framed(tmp_path, name, doc, width) for name, doc in pages.items()}
        for name, at in got.items():
            assert at["scroll"] <= at["view"], (width, name, at)
            assert at["ideas"] == (0 if name == "none" else size), (width, name, at)
        assert got["few"]["height"] == got["both"]["height"] > 0, (width, got)
        if width == 1440:
            assert len(got["many"]["tops"]) == 6 and len(set(got["many"]["tops"])) == 1, got["many"]
            tip = got["many"]["tip"]
            assert tip and tip["left"] >= 0 and tip["right"] >= 0, tip
        else:
            assert got["many"]["tip"] is None, got["many"]


APPLY_MEASURE = """
setTimeout(function () {
  var fact = Array.from(document.querySelectorAll("#h-strip button"))
    .filter(function (b) { return b.textContent.indexOf("to apply") >= 0; })[0];
  if (fact) fact.click();
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ fact: fact ? fact.textContent : null,
    list: document.getElementById("h-pv").textContent,
    needs: document.querySelector(".need-bar") !== null });
}, 500);
"""


def test_the_to_apply_fact_opens_a_read_only_list(header_snapshot, tmp_path):
    """SPEC-0766."""
    snap = crowded(header_snapshot, 1, 0, 0)
    snap["inbox"]["awaiting_apply"] = [{
        "id": "ESC-0093", "subject": "Meta-Tools", "question": "Tidy up?", "answer": "text: go",
        "answered_by": "human", "answered_at": snap["generated_at"], "carrier": "conductor"}]
    (tmp_path / "apply.html").write_text(page(snap, APPLY_MEASURE), encoding="utf-8")
    got = measure(tmp_path / "apply.html", 1280)
    assert got["fact"] == "1 to apply" and not got["needs"], got
    for part in ("To apply", "ESC-0093", "Tidy up?", "text: go", "carried out by conductor"):
        assert part in got["list"], got


READER_MEASURE = """
setTimeout(function () {
  var one = function (s) { return document.querySelector("#ideas " + s); };
  var box = function (s) { return one(s).getBoundingClientRect(); };
  var d = document.documentElement, reader = one(".reader");
  var stored = document.querySelectorAll("#ideas details.stored");
  stored.forEach(function (f) { f.open = true; });
  var got = { stored: stored.length, view: d.clientWidth, scroll: d.scrollWidth, over: reader.scrollWidth - reader.clientWidth,
    text: box(".text"), talk: box(".talk"), side: box(".side"), folded: document.querySelectorAll("#ideas .clip").length,
    list: box(".list").width, card: getComputedStyle(one(".pop")).display };
  reader.scrollTop = 600;
  got.scrolled = reader.scrollTop;
  got.bar = box(".bar").top - box(".reader").top;
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def one_idea():
    """The (list, detail) of an idea whose every text is long and in places unbroken."""
    word = "unbroken" * 30
    long = f"some words and {word} ~{word}~ [[https://example.org/{word}]] " * 3
    row = {"id": "IDEA-001", "title": long, "project": "project-with-a-rather-long-name", "epic": "none",
           "state": "IDEA", "kind": "idea", "tags": [word], "priority": "A", "bucket": "open",
           "spec": "no spec yet", "rollup": "none", "open_questions": 1, "clock_open": False,
           "created": "2026-12-01T10:00:00", "updated": "2026-12-02T10:00:00", "after": "none",
           "runs": [{"id": f"IDEA-001-{word}", "state": "MERGED", "day": "2026-12-02", "reason": "none",
                     "resume_to": "none"}], "explored": 1, "waiting_on": "none"}
    detail = {**row, "built_at": "none", "workstream": word, "handed_off": "none", "explored_at": "none",
              "folded_into": "none", "superseded_by": "none", "close_reason": long,
              "summary": f"{long}\n\n#+begin_src\n{word * 3}\n#+end_src",
              "open_questions": [{"text": long, "priority": "A", "rationale": long}], "resolved_questions": [],
              "log": [f"[2026-12-01 Tue 09:00]\n" + "\n\n".join([long] * 4)], "clocked_hours": 1,
              "next": f"/nw-explore {word}", "research": "none", "extensions": {word: {"KEY": word}},
              "prerequisites": "none", "waited_on_by": []}
    entry = {"title": long, "metadata": {word: [word]},
             "files": [{"sha256": "0" * 64, "caption": word, "role": "before"}]}
    detail["attachments"] = {"decisions": [{**entry, "reason": long}],
                             "findings": [{**entry, "severity": "major"}]}
    listing = {"built_at": "2026-12-02T11:00:00", "error": "none", "restored": False, "ideas": [row],
               "specs": {}, "project_slots": {}, "projects": [], "activity": []}
    return listing, detail


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_one_idea_never_scrolls_sideways_and_keeps_its_back_bar(header_snapshot, tmp_path, scheme):
    """SPEC-0790: one column on a phone, the side column after the text; beside it on a desktop."""
    doc = page(header_snapshot, READER_MEASURE, stored=scheme, idea=one_idea())
    (tmp_path / "idea.html").write_text(doc, encoding="utf-8")
    for width in (1300, 390):
        frame = tmp_path / f"frame{width}.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="idea.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
            encoding="utf-8")
        got = measure(frame, max(width, 800), scrollbars=False)
        assert got["scroll"] <= got["view"] and got["over"] <= 0, (width, got)
        assert got["scrolled"] == 600 and abs(got["bar"]) <= 1, (width, got)
        assert got["folded"] == 1 and got["card"] == "none", (width, got)
        assert got["stored"] == 2, (width, got)        # SPEC-1000: measured with both lines open
        if width > 760:
            assert got["side"]["left"] >= got["text"]["right"] and got["list"] > 0, (width, got)
        else:
            assert got["side"]["top"] >= got["talk"]["bottom"] >= got["text"]["bottom"], (width, got)
            assert got["list"] == 0, (width, got)


PICTURES_MEASURE = """
setTimeout(function () {
  var fold = document.querySelector("#ideas details.second");
  fold.open = true;
  setTimeout(function () {
    var d = document.documentElement, reader = document.querySelector("#ideas .reader");
    var meets = function (a, b) {
      return a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
    };
    var frames = Array.from(document.querySelectorAll("#ideas .frame"), function (f) {
      var boxes = Array.from(f.querySelectorAll(".bx"), function (b) { return b.getBoundingClientRect(); });
      var labels = Array.from(f.querySelectorAll(".lb"));
      var marked = f.querySelector(".bx.mk, .ord .end"), own = f.getBoundingClientRect();
      var rects = labels.map(function (l) { return l.getBoundingClientRect(); });
      var outside = function (r) {
        return r.left < own.left - .5 || r.right > own.right + .5 || r.top < own.top - .5 || r.bottom > own.bottom + .5;
      };
      return {
        outside: boxes.concat(rects).filter(outside).length,
        overlapping: rects.filter(function (r, i) {
          return rects.slice(i + 1).some(function (q) { return meets(r, q); });
        }).length,
        left: boxes.length ? Math.min.apply(null, boxes.map(function (b) { return b.left; })) - own.left : null, lines: f.querySelectorAll("path.w").length, tips: f.querySelectorAll("path.tp").length,
        labels: labels.map(function (l) { return l.textContent; }).sort(),
        covering: labels.filter(function (l) {
          var r = l.getBoundingClientRect();
          return boxes.some(function (b) { return meets(r, b); });
        }).length,
        clipped: labels.filter(function (l) {
          var r = l.getBoundingClientRect(), own = f.getBoundingClientRect();
          return r.top < own.top || r.bottom > own.bottom;
        }).length,
        spill: f.scrollWidth - f.clientWidth,
        colors: marked ? [getComputedStyle(marked).backgroundColor, getComputedStyle(marked).borderTopColor] : null,
        overflow: getComputedStyle(f).overflowX, width: f.getBoundingClientRect().width };
    });
    var got = { view: d.clientWidth, scroll: d.scrollWidth, over: reader.scrollWidth - reader.clientWidth,
                frames: frames };
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify(got);
    if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
  }, 200);
}, 500);
"""

CHANGE_PICTURE = {
    "type": "design change", "title": "The ideas page draws the pictures of a spec or idea that has them",
    "parts": [{"name": "Ideas page", "mark": "changed", "says": "Shows the part line and pictures",
               "file": "ideas_reader.js"},
              {"name": "Picture drawing", "mark": "new", "says": "Places the boxes and draws each picture",
               "file": "pictures.js"},
              {"name": "Dashboard server"}, {"name": "Ideas data"}],
    "links": [["Ideas page", "Picture drawing", "calls"], ["Ideas page", "Dashboard server", "asks"],
              ["Dashboard server", "Ideas data", "serves from"]]}
DATA_PICTURE = {
    "type": "stored data", "title": "A spec is built by one queue item with many runs",
    "records": [{"name": "Idea", "where": "ideas file", "fields": ["title and summary", "open questions"]},
                {"name": "Spec", "where": "docs/specs", "fields": ["design", "status"], "mark": "changed"},
                {"name": "Queue item", "fields": ["state"]}, {"name": "Agent run", "fields": ["cost"]}],
    "links": [["Idea", "Spec", "becomes"], ["Spec", "Queue item", "is built by"],
              ["Queue item", "Agent run", "has many"]]}
ORDER_PICTURE = {
    "type": "order of events", "title": "The spec writer keeps working while nw restarts",
    "actors": ["Queue", "Spec writer", "Conductor", "Person"],
    "steps": [{"from": "Queue", "to": "Spec writer", "says": "starts it"},
              {"at": "Queue", "says": "stops at once", "mark": "new"},
              {"from": "Person", "to": "Queue", "says": "asks what happened to the unbrokenwordunbrokenword"}]}
# a short chain, drawn from left to right, with a way back
CHAIN_PICTURE = {
    "type": "design change", "title": "Three parts in a row",
    "parts": [{"name": "Launcher"}, {"name": "Run wrapper", "mark": "changed"}, {"name": "Private /tmp", "mark": "new"}],
    "links": [["Launcher", "Run wrapper", "starts"], ["Run wrapper", "Private /tmp", "sets up"],
              ["Run wrapper", "Launcher", "reports"]]}
# three in a row that is not a chain: one part uses three
FAN_PICTURE = {
    "type": "design change", "title": "One part uses three",
    "parts": [{"name": "Launcher", "mark": "changed"}, {"name": "Run wrapper"}, {"name": "Private /tmp"},
              {"name": "Run folder"}],
    "links": [["Launcher", "Run wrapper", "starts"], ["Launcher", "Private /tmp", "sets up"],
              ["Launcher", "Run folder", "fills"]]}


def pictured_idea(pictures):
    listing, detail = one_idea()
    row = {**listing["ideas"][0], "title": "An idea with pictures"}
    detail = {**detail, **row, "summary": "words", "close_reason": "none", "open_questions": [], "log": [],
              "picture": {"source": "spec", "stage": "planned", "part": "Dashboard", "pictures": pictures}}
    return {**listing, "ideas": [row]}, detail


@pytest.mark.parametrize("pictures", [(CHANGE_PICTURE, ORDER_PICTURE), (DATA_PICTURE, CHAIN_PICTURE),
                                      (FAN_PICTURE, ORDER_PICTURE)],
                         ids=["change-order", "data-chain", "fan-order"])
def test_pictures_have_their_arrows_fit_a_phone_and_follow_the_theme(header_snapshot, tmp_path, pictures):
    """SPEC-0796: every link of both pictures has its arrow and label at desktop and phone width, in
    both themes; the page never scrolls sideways; a marked box's colors differ between the themes."""
    colors = {}
    for scheme in ("light", "dark"):
        doc = page(header_snapshot, PICTURES_MEASURE, stored=scheme, idea=pictured_idea(list(pictures)))
        (tmp_path / f"{scheme}.html").write_text(doc, encoding="utf-8")
        for width in (1440, 390):
            frame = tmp_path / f"frame-{scheme}{width}.html"
            frame.write_text(
                '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
                'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
                'p.textContent = e.data; });</script>'
                f'<iframe src="{scheme}.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
                encoding="utf-8")
            got = measure(frame, max(width, 800))
            at = (scheme, width, got)
            assert got["scroll"] <= got["view"] and got["over"] <= 0, at
            assert len(got["frames"]) == 2, at
            for picture, seen in zip(pictures, got["frames"]):
                assert seen["overflow"] == "auto" and seen["width"] <= width, at
                links = picture.get("links", [])
                assert (seen["lines"], seen["tips"]) == (len(links), len(links)), at
                assert seen["labels"] == sorted(link[2] for link in links), at
                assert seen["covering"] == 0 and seen["clipped"] == 0, at
                if width > 760:
                    assert seen["spill"] <= 0, at                 # in one look on a desktop
                elif picture is CHAIN_PICTURE or picture is FAN_PICTURE:
                    assert seen["spill"] > 0, at       # SPEC-0801: three across still scrolls
            colors[scheme, width] = [seen["colors"] for seen in got["frames"]]
    for width in (1440, 390):
        for light, dark in zip(colors["light", width], colors["dark", width]):
            assert light and dark and light[0] != dark[0] and light[1] != dark[1], (width, light, dark)


MAP_MEASURE = """
setTimeout(function () {
  var d = document.documentElement, reader = document.querySelector("#ideas .reader");
  var view = document.querySelector("#ideas .mapv"), box = view.querySelector("button.bx");
  var meets = function (a, b) {
    return a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  };
  var boxes = Array.from(view.querySelectorAll(".bx"), function (b) { return b.getBoundingClientRect(); });
  var got = { view: d.clientWidth, scroll: d.scrollWidth, over: reader.scrollWidth - reader.clientWidth,
    lines: view.querySelectorAll("path.w").length, tips: view.querySelectorAll("path.tp").length,
    boxes: boxes.length,
    covering: Array.from(view.querySelectorAll(".lb")).filter(function (l) {
      var r = l.getBoundingClientRect();
      return boxes.some(function (b) { return meets(r, b); });
    }).length,
    colors: [getComputedStyle(box).backgroundColor, getComputedStyle(box).borderTopColor,
             getComputedStyle(box).color] };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def map_fixture(at):
    """The (list, map document) of a map with a main part, a store and an outside thing; `id` is
    the address after `#/ideas/`, which `page` opens."""
    def entry(name, inside="none", uses=None, kind="part", file="none"):
        return {"name": name, "does": f"{name} does its job, said in a few words", "in": inside,
                "kind": kind, "uses": uses or {}, "file": file, "ideas": []}

    entries = [entry("Command line", uses={"Queue": "starts", "Dashboard": "serves"}),
               entry("Dashboard", uses={"Queue": "reads", "Store": "reads"}),
               entry("Queue", uses={"Store": "writes", "Git": "merges with"}),
               entry("Store", kind="store"), entry("Git", kind="outside"),
               entry("Picking", "Queue", {"Opening": "hands over"}, file="a_rather_long_file_name.py"),
               entry("Opening", "Queue", {"Store": "writes"}, file="open.py")]
    listing = {"built_at": "2026-12-02T11:00:00", "error": "none", "restored": False, "ideas": [],
               "specs": {}, "project_slots": {}, "projects": [], "activity": [],
               "maps": {"p": {"title": "p", "parts": [e["name"] for e in entries]}}}
    return listing, {"id": at, "schema": "nw.dashboard.map.v1", "project": "p",
                     "title": "The parts", "entries": entries, "problems": [],
                     "unplaced": {"total": 1, "files": [{"path": "src/" + "long" * 40, "lines": 3}]}}


@pytest.mark.parametrize("at,links,boxes", [("map/p", 6, 5), ("map/p/Queue/inside", 2, 3)])
def test_the_system_map_draws_every_link_and_never_scrolls_sideways(header_snapshot, tmp_path,
                                                                    at, links, boxes):
    """SPEC-0800: at phone and desktop widths, in both themes."""
    colors = {}
    for scheme in ("light", "dark"):
        folder = tmp_path / scheme
        folder.mkdir()
        doc = page(header_snapshot, MAP_MEASURE, stored=scheme, idea=map_fixture(at))
        (folder / "map.html").write_text(doc, encoding="utf-8")
        for width in (1300, 390):
            frame = folder / f"frame{width}.html"
            frame.write_text(
                '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
                'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
                'p.textContent = e.data; });</script>'
                f'<iframe src="map.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
                encoding="utf-8")
            got = measure(frame, max(width, 800), scrollbars=False)
            assert got["scroll"] <= got["view"] and got["over"] <= 0, (width, got)
            assert (got["lines"], got["tips"], got["boxes"]) == (links, links, boxes), (width, got)
            assert got["covering"] == 0, (width, got)
            colors[scheme] = got["colors"]
    assert all(a != b for a, b in zip(colors["light"], colors["dark"])), colors


RECORDS_MEASURE = """
setTimeout(function () {
  var d = document.documentElement, reader = document.querySelector("#ideas .reader");
  var view = document.querySelector("#ideas .mapv"), frame = view.querySelector(".frame");
  var meets = function (a, b) {
    return a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1;
  };
  var nodes = Array.from(view.querySelectorAll(".bx"));
  var boxes = nodes.map(function (b) { return b.getBoundingClientRect(); });
  var labels = Array.from(view.querySelectorAll(".lb"));
  var got = { view: d.clientWidth, scroll: d.scrollWidth, over: reader.scrollWidth - reader.clientWidth,
    lines: view.querySelectorAll("path.w").length, tips: view.querySelectorAll("path.tp").length,
    boxes: boxes.length, buttons: view.querySelectorAll("button.bx").length,
    radii: Array.from(new Set(nodes.map(function (b) { return getComputedStyle(b).borderTopLeftRadius; }))),
    labels: labels.map(function (l) { return l.textContent; }).sort(),
    covering: labels.filter(function (l) {
      var r = l.getBoundingClientRect();
      return boxes.some(function (b) { return meets(r, b); });
    }).length,
    across: getComputedStyle(frame).overflowX, at: frame.scrollLeft,
    left: Math.min.apply(null, boxes.map(function (b) { return b.left; })) - frame.getBoundingClientRect().left,
    tabs: Array.from(view.querySelectorAll(".tabs button"), function (b) {
      return [b.textContent, b.getAttribute("aria-pressed"), b.getBoundingClientRect().height];
    }),
    colors: [getComputedStyle(nodes[0]).backgroundColor, getComputedStyle(nodes[0]).borderTopColor,
             getComputedStyle(nodes[0]).color] };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def test_the_stored_data_view_draws_every_link_and_never_scrolls_sideways(header_snapshot, tmp_path):
    """SPEC-0808: with this repository's own list, at phone and desktop widths, in both themes."""
    listing, doc = own_map()
    links = doc["data"]["links"]
    colors = {}
    for scheme in ("light", "dark"):
        folder = tmp_path / scheme
        folder.mkdir()
        (folder / "map.html").write_text(
            page(header_snapshot, RECORDS_MEASURE, stored=scheme,
                 idea=(listing, {**doc, "id": "records/nightwright"})), encoding="utf-8")
        for width in (1440, 390):
            frame = folder / f"frame{width}.html"
            frame.write_text(
                '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
                'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
                'p.textContent = e.data; });</script>'
                f'<iframe src="map.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
                encoding="utf-8")
            got = measure(frame, max(width, 800), scrollbars=False)
            at = (scheme, width, got)
            assert got["scroll"] <= got["view"] and got["over"] <= 0, at
            assert (got["lines"], got["tips"], got["boxes"]) == (len(links), len(links), len(doc["data"]["records"])), at
            assert got["labels"] == sorted(link[2] for link in links), at
            assert got["covering"] == 0 and got["buttons"] == 0, at
            assert got["radii"] == ["2px"], at
            assert got["across"] == "auto" and got["at"] == 0 and 0 <= got["left"] <= 9, at
            assert [t[:2] for t in got["tabs"]] == [["Parts", "false"], ["Stored data", "true"]], at
            if width < 760:
                assert all(t[2] >= 44 for t in got["tabs"]), at
            colors[scheme] = got["colors"]
    assert all(a != b for a, b in zip(colors["light"], colors["dark"])), colors


# SPEC-0801: at most two boxes in a row. The labels of four words are close to the 40-character limit.
def _change(title, links):
    names = dict.fromkeys(n for link in links for n in link[:2])
    return {"type": "design change", "title": title, "parts": [{"name": n} for n in names], "links": links}


TWO_ACROSS = _change("Two parts use one, which uses another", [
    ["Spec writer", "Spec checker", "sends structured progress notifications"],
    ["Implementer", "Spec checker", "asks"], ["Spec checker", "Dashboard", "shows"]])
TWO_CHAIN = {
    "type": "stored data", "title": "An idea and a spec point at each other",
    "records": [{"name": "Idea", "where": "ideas file"}, {"name": "Spec", "where": "docs/specs"}],
    "links": [["Idea", "Spec", "becomes exactly one governing"],
              ["Spec", "Idea", "remembers its originating thought"]]}
ONE_COLUMN = _change("One column with arrows past its rows", [
    ["Launcher", "Wrapper", "starts"], ["Wrapper", "Agent", "runs"], ["Agent", "Report", "writes"],
    ["Launcher", "Agent", "watches"], ["Report", "Launcher", "answers"]])
FOUR_ROWS = _change("Two across over four rows", [
    ["Queue", "Writer", "starts"], ["Queue", "Checker", "starts"], ["Writer", "Store", "saves"],
    ["Checker", "Store", "reads"], ["Store", "Dashboard", "feeds"],
    ["Queue", "Dashboard", "unbrokenwordunbrokenwordunbrokenword"]])          # no space to wrap at


@pytest.mark.parametrize("pictures", [(TWO_ACROSS, TWO_CHAIN), (ONE_COLUMN, FOUR_ROWS)],
                         ids=["across-chain", "column-rows"])
def test_a_picture_at_most_two_across_fits_a_phone_from_the_left(header_snapshot, tmp_path, pictures):
    """SPEC-0801: at 390 px no sideways scroll, boxes start at the frame's left edge, every link has
    its arrow and a label that covers nothing and lies in the frame; 1440 px keeps three columns."""
    for scheme in ("light", "dark"):
        doc = page(header_snapshot, PICTURES_MEASURE, stored=scheme, idea=pictured_idea(list(pictures)))
        (tmp_path / f"{scheme}.html").write_text(doc, encoding="utf-8")
        for width in (1440, 390):
            frame = tmp_path / f"frame-{scheme}{width}.html"
            frame.write_text(
                '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
                'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
                'p.textContent = e.data; });</script>'
                f'<iframe src="{scheme}.html" style="border:0;width:{width}px;height:844px"></iframe></body>',
                encoding="utf-8")
            got = measure(frame, max(width, 800))
            at = (scheme, width, got)
            assert got["scroll"] <= got["view"] and got["over"] <= 0, at
            assert len(got["frames"]) == 2, at
            for picture, seen in zip(pictures, got["frames"]):
                links = picture["links"]
                assert (seen["lines"], seen["tips"]) == (len(links), len(links)), at
                assert seen["labels"] == sorted(link[2] for link in links), at
                if width <= 760:
                    assert seen["covering"] == 0 and seen["clipped"] == 0, at
                    assert seen["spill"] <= 0 and seen["outside"] == 0, at
                    assert 0 <= seen["left"] <= 9 and seen["overlapping"] == 0, at
                elif picture is TWO_ACROSS or picture is FOUR_ROWS:
                    assert seen["left"] > 50, at


def test_the_narrow_picture_rules_stay_inside_the_media_query():
    """SPEC-0801: a wider screen gets none of the rules that read --u, --c, few or one."""
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    start = css.rindex("@media (max-width: 47.5em)", 0, css.index("var(--u)"))
    end = css.index("\n}", start)
    for name in ("var(--u)", "var(--c)", ".g.few", ".g.one", ".lb.far", ".lb.vt { max-width"):
        assert name in css[start:end] and name not in css[:start] + css[end:], name


# SPEC-0805: the repository's own map. Each view is opened in the same page, one after another.
OWN_MAP_VIEWS = [["", None], ["/Dashboard", None], ["/Command%20line%20and%20terminal%20app", None],
                 ["/Agent%20runs", None], ["/Tests", None], ["/Agent%20runs/inside", "Agent runs"],
                 ["/Launcher", "Agent runs"]]

OWN_MAP_MEASURE = """
var results = [], wanted = %s;
function measureView() {
  var d = document.documentElement, view = document.querySelector("#ideas .mapv");
  var frame = view.querySelector(".frame"), g = frame.querySelector(".g"), svg = g.querySelector("svg");
  frame.scrollLeft = 0;
  var F = frame.getBoundingClientRect(), O = svg.getBoundingClientRect();
  var rect = function (r) { return [r.left - F.left, r.top - F.top, r.right - F.left, r.bottom - F.top]; };
  var boxes = {};
  g.querySelectorAll(".bx").forEach(function (b) {
    boxes[b.querySelector("b").textContent] = rect(b.getBoundingClientRect());
  });
  var paths = Array.from(svg.querySelectorAll("path.w"), function (p) {
    var n = p.getTotalLength(), points = [];
    for (var s = 0; s < n; s += 1.5) points.push(p.getPointAtLength(s));
    points.push(p.getPointAtLength(n));
    return { d: p.getAttribute("d"), points: points.map(function (q) {
      return [q.x + O.left - F.left, q.y + O.top - F.top]; }) };
  });
  results.push({ view: d.clientWidth, scroll: d.scrollWidth, width: frame.clientWidth,
    content: frame.scrollWidth, height: frame.clientHeight, boxes: boxes, paths: paths,
    grid: g.getBoundingClientRect().width,
    tips: svg.querySelectorAll("path.tp").length,
    labels: Array.from(g.querySelectorAll(".lb"), function (l) {
      return { text: l.textContent, at: rect(l.getBoundingClientRect()), height: l.offsetHeight };
    }) });
}
function step(i) {
  if (i) location.hash = "#/ideas/map/nightwright" + wanted[i];
  setTimeout(function () {
    measureView();
    if (i + 1 < wanted.length) return step(i + 1);
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify(results);
    if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
  }, 300);
}
step(0);
""" % json.dumps([v[0] for v in OWN_MAP_VIEWS])


def own_map():
    """The (list, map document) of this repository's `docs/specs/map/`."""
    found = system_map.load_map(Path(__file__).parents[1])
    assert found["problems"] == []
    doc = IB._map_doc("nightwright", found, [], [], {})
    listing = {"built_at": "2026-12-27T11:00:00", "error": "none", "restored": False, "ideas": [],
               "specs": {}, "project_slots": {}, "projects": [], "activity": [],
               "maps": {"nightwright": {"title": doc["title"],
                                        "parts": [e["name"] for e in doc["entries"]]}}}
    return listing, {"id": "map/nightwright", **doc}


def shown_links(doc, inside, selected):
    """The `uses` a view of the map document draws an arrow for."""
    names = {e["name"] for e in doc["entries"] if e["in"] == (inside or "none")}
    out = []
    for e in doc["entries"]:
        for to, label in e["uses"].items():
            a, b = e["name"] in names, to in names
            drawn = (a and b) if inside is None else (a or b)
            if drawn and ([e["name"], to] not in doc["quiet"] or selected in (e["name"], to)):
                out.append((e["name"], to, label))
    return out


def overlaps(a, b):
    return a[0] < b[2] - 0.5 and b[0] < a[2] - 0.5 and a[1] < b[3] - 0.5 and b[1] < a[3] - 0.5


# 960 and 761 px: half of a wide screen, and the narrowest window that is not a phone
@pytest.mark.parametrize("width", [1440, 1300, 960, 761, 390])
def test_the_repositorys_map_is_drawn_without_crossed_boxes_or_covered_labels(header_snapshot,
                                                                              tmp_path, width):
    """SPEC-0805: every shown link has its arrow and label, no arrow passes through a box,
    neighbors are joined by a straight line and every label is whole, on one line and clear."""
    listing, doc = own_map()
    (tmp_path / "map.html").write_text(
        page(header_snapshot, OWN_MAP_MEASURE, idea=(listing, doc)), encoding="utf-8")
    frame = tmp_path / f"frame{width}.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="map.html" style="border:0;width:{width}px;height:900px"></iframe></body>',
        encoding="utf-8")
    views = measure(frame, max(width, 800))
    assert len(views) == len(OWN_MAP_VIEWS)
    wrong = []
    for (address, inside), got in zip(OWN_MAP_VIEWS, views):
        selected = unquote(address.split("/")[1]) if address and not address.endswith("inside") else None
        links, boxes = shown_links(doc, inside, selected), got["boxes"]

        def bad(*what, here=address or "/"):
            wrong.append((here, *what))

        assert len(got["paths"]) == got["tips"] == len(links), (address, links, got["paths"])
        assert [l["text"] for l in got["labels"]] == [label for _, _, label in links if label]
        for (a, b, label), path in zip(links, got["paths"]):
            for name, box in boxes.items():
                if any(box[0] + 1 < x < box[2] - 1 and box[1] + 1 < y < box[3] - 1
                       for x, y in path["points"]):
                    bad("arrow through a box", a, b, name)
            ends = [path["points"][0], path["points"][-1]]
            near = [{n for n, r in boxes.items()
                     if r[0] - 6 <= x <= r[2] + 6 and r[1] - 6 <= y <= r[3] + 6} for x, y in ends]
            if not (a in near[0] and b in near[1] or b in near[0] and a in near[1]):
                bad("arrow not at its boxes", a, b, path["d"])
            A, B = boxes[a], boxes[b]
            gap = max(B[0] - A[2], A[0] - B[2])
            if abs(A[1] - B[1]) < 1 and gap < A[2] - A[0]:          # side by side in a row
                if not re.fullmatch(r"M[\d.]+ [\d.]+H[\d.]+", path["d"]):
                    bad("neighbors without a straight line", a, b, path["d"])
        for i, label in enumerate(got["labels"]):
            left, top, right, bottom = label["at"]
            if label["height"] > 22:
                bad("label on two lines", label["text"])
            if left < 0 or top < 0 or right > got["content"] or bottom > got["height"]:
                bad("label outside the drawing", label["text"], label["at"])
            bad_boxes = [n for n, r in boxes.items() if overlaps(label["at"], r)]
            if bad_boxes:
                bad("label on a box", label["text"], bad_boxes)
            for other in got["labels"][i + 1:]:
                if overlaps(label["at"], other["at"]):
                    bad("labels on each other", label["text"], other["text"])
        narrowest = min(r[2] - r[0] for r in boxes.values())
        if max(r[2] for r in boxes.values()) > got["grid"] + 1 or narrowest < 100:
            bad("columns closed up", got["grid"], narrowest)
        if got["scroll"] > got["view"]:
            bad("the page scrolls sideways", got["scroll"])
        if width < 760:
            if not (got["content"] > got["width"] and min(r[0] for r in boxes.values()) <= 1):
                bad("phone frame", got["content"], got["width"], min(r[0] for r in boxes.values()))
        elif width >= 1300 and got["content"] > got["width"]:
            bad("the drawing scrolls", got["content"], got["width"])
    assert not wrong, "\n".join(map(str, wrong))


@pytest.mark.parametrize("width,height", [(1280, 680), (1920, 1080), (390, 844)])
def test_the_moves_panel_is_inside_the_window(header_snapshot, tmp_path, width, height):
    """SPEC-0802."""
    snap = crowded(header_snapshot, 4, 0, 40)
    snap["backlog"]["moves"] = moved(40)
    measure_ = PANEL_MEASURE.replace("'order:'", "'mine:'").replace('".sugs"', '".ls"')
    (tmp_path / "home.html").write_text(page(snap, measure_), encoding="utf-8")
    frame = tmp_path / "panel.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="home.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, max(width, 800))
    assert min(got["left"], got["top"], got["right"], got["below"]) >= -1, got
    assert got["wide"] <= 0, got


MAPS_MEASURE = """
setTimeout(function () {
  var d = document.documentElement;
  var all = function (s) { return Array.from(document.querySelectorAll("#ideas " + s)); };
  var one = function (s) { return all(s)[0]; };
  var box = function (e) {
    var r = e.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
  };
  var text = function (e) { var r = document.createRange(); r.selectNodeContents(e); return box(r); };
  var state = function () {
    var nav = one(".projects");
    nav.scrollLeft = 0;
    return { view: d.clientWidth, scroll: d.scrollWidth, row: box(one(".prow")), nav: box(nav),
      overflows: nav.scrollWidth > nav.clientWidth, button: box(one(".projects button")),
      shown: one(".maps").getClientRects().length, list: box(one(".list")),
      boxes: all(".sysmaps").map(box),
      items: all(".sysmaps > *").map(function (e) {
        return { tag: e.tagName, words: e.textContent, box: box(e), text: text(e) }; }) };
  };
  var choose = function (name) {
    all(".projects button").filter(function (b) { return b.textContent.indexOf(name + " ") === 0; })[0].click();
  };
  var got = { all: state() };
  choose("jerome");
  got.one = state();
  choose("project-number-01");
  got.none = state();
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""

HIDDEN_MEASURE = """
setTimeout(function () {
  var shown = function (s) { return document.querySelector("#ideas " + s).getClientRects().length; };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ row: shown(".prow"), nav: shown(".projects"), maps: shown(".maps"),
    links: document.querySelectorAll("#ideas .sysmap").length, idea: shown(".idea") });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def many_projects():
    """The (list, detail) of 16 projects, two of them with a map; `id` "" opens the overview."""
    listing, detail = one_idea()
    names = ["Meta-Tools", "jerome", *(f"project-number-{n:02}" for n in range(1, 15))]
    listing["ideas"] = [{**listing["ideas"][0], "id": f"IDEA-{n:03}", "title": "an idea", "project": p}
                        for n, p in enumerate(names, 1)]
    listing["maps"] = {p: {"title": p, "parts": []} for p in ("Meta-Tools", "jerome")}
    return listing, detail


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_system_map_group_stands_at_the_right_end_of_the_project_row(header_snapshot, tmp_path, scheme):
    """SPEC-0817: at desktop width and 390 px, with a project row that overflows and two maps."""
    listing, detail = many_projects()
    overview = page(header_snapshot, MAPS_MEASURE, stored=scheme, idea=(listing, {**detail, "id": ""}))
    reading = page(header_snapshot, HIDDEN_MEASURE, stored=scheme,
                   idea=(listing, {**detail, "id": "IDEA-001"}))
    for width, target in ((1440, 40), (390, 44)):
        got = road_framed(tmp_path, "overview", overview, width)
        for name, words in (("all", ["System map", "jerome", "Meta-Tools"]), ("one", ["System map"])):
            at = (width, name, got[name])
            now = got[name]
            assert now["scroll"] <= now["view"], at
            assert now["shown"] == 1 and len(now["boxes"]) == 1, at
            assert [i["words"] for i in now["items"]] == words, at
            assert [i["tag"] for i in now["items"]] == (["SPAN", "A", "A"] if name == "all" else ["A"]), at
            box, = now["boxes"]
            assert abs(now["row"]["right"] - box["right"] - 12) <= 1, at     # the row's .75rem padding
            assert abs(box["height"] - target) <= 1 and abs(now["button"]["height"] - target) <= 1, at
            for item in now["items"]:
                off = (item["text"]["top"] + item["text"]["bottom"]) - (item["box"]["top"] + item["box"]["bottom"])
                assert abs(off / 2) <= 2, at
                assert item["box"]["height"] >= target - 0.5, at
                if width == 390 and item["tag"] == "A":
                    assert item["box"]["width"] >= 44, at
        assert got["all"]["overflows"] and got["one"]["overflows"], (width, got)
        assert got["none"]["shown"] == 0 and not got["none"]["boxes"], (width, got["none"])
        one, two, none = got["one"], got["all"], got["none"]
        assert one["boxes"][0]["left"] >= one["nav"]["right"] - 1, (width, one)     # beside the buttons
        assert one["boxes"][0]["top"] < one["nav"]["bottom"], (width, one)
        if width == 390:
            assert two["boxes"][0]["top"] >= two["nav"]["bottom"] - 1, (width, two)  # its own line
            assert two["nav"]["width"] == two["row"]["width"], (width, two)
        else:
            assert two["boxes"][0]["left"] >= two["nav"]["right"] - 1, (width, two)
            for with_group in (one, two):
                assert with_group["row"]["height"] == none["row"]["height"], (width, got)
                assert with_group["list"]["top"] == none["list"]["top"], (width, got)
    got = road_framed(tmp_path, "reading", reading, 390)
    assert got == {"row": 0, "nav": 0, "maps": 0, "links": 2, "idea": 1}, got


WRAP_MEASURE = """
setTimeout(function () {
  var d = document.documentElement;
  var box = function (e) { var r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top }; };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ view: d.clientWidth, scroll: d.scrollWidth,
    box: box(document.querySelector("#ideas .sysmaps")),
    links: Array.from(document.querySelectorAll("#ideas .sysmap"), box) });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def test_long_project_names_wrap_inside_the_system_map_group_on_a_phone(header_snapshot, tmp_path):
    """SPEC-0817."""
    listing, detail = one_idea()
    listing["maps"] = {name * 60: {"title": name, "parts": []} for name in ("a", "b")}
    doc = page(header_snapshot, WRAP_MEASURE, idea=(listing, {**detail, "id": ""}))
    got = road_framed(tmp_path, "wrap", doc, 390)
    assert got["scroll"] <= got["view"], got
    assert len(got["links"]) == 2 and got["links"][1]["top"] > got["links"][0]["top"], got
    for link in got["links"]:
        assert got["box"]["left"] <= link["left"] and link["right"] <= got["box"]["right"] <= got["view"], got


@pytest.mark.parametrize("long_reason", [False, True])
@pytest.mark.parametrize("width", [390, 360])
def test_the_notifications_button_does_not_grow_the_header(header_snapshot, tmp_path, width,
                                                           long_reason):
    """SPEC-0836."""
    hidden = header(header_snapshot, tmp_path, width, long_reason=long_reason)
    shown = header(header_snapshot, tmp_path, width, long_reason=long_reason, push=True)
    assert shown["push"]["height"] > 0 and not hidden["push"]["height"]
    assert shown["top"]["height"] == hidden["top"]["height"], (shown, hidden)
    assert shown["scroll"] <= shown["view"]


CONFIG_MEASURE = """
setTimeout(function () {
  var trigger = document.querySelector('[data-pv^="runner"]');
  trigger.click();
  setTimeout(function () {
    var pv = document.getElementById("h-pv"), r = pv.getBoundingClientRect();
    var notes = Array.from(pv.querySelectorAll(".cfgnote"), function (n) {
      return { text: n.textContent, cut: n.scrollWidth > n.clientWidth + 1 };
    });
    var out = document.body.appendChild(document.createElement("pre"));
    out.id = "layout";
    out.textContent = JSON.stringify({ reason: document.getElementById("reason").textContent,
      panel: pv.textContent, notes: notes, left: r.left, right: r.right,
      view: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth });
    if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
  }, 200);
}, 500);
"""

CONFIG_ERROR = {"message": "ValueError: config.yaml is empty", "since": "2026-12-28T00:00:00Z"}
CONFIG_RESTART = [{"key": "agentic.dashboard.push.https_port",
                   "how": "restart the dashboard (systemctl --user restart nw-dashboard)"}]


@pytest.mark.parametrize("error, restart, alive", [
    (CONFIG_ERROR, [], True), (None, CONFIG_RESTART, True), (CONFIG_ERROR, CONFIG_RESTART, False),
    (None, [], True)])
def test_the_settings_notes_are_in_the_health_line_and_panel_on_a_phone(header_snapshot, tmp_path,
                                                                        error, restart, alive):
    """SPEC-0871, at 390 px."""
    runner = {"lease": {"held": alive, "stale": False}}
    doc = {**header_snapshot, "inbox": {},
           "health": {"runner": runner, "conductor": {"pid": 1},
                      "config": {"load_error": error, "restart_required": restart}}}
    (tmp_path / "header.html").write_text(page(doc, CONFIG_MEASURE), encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        '<iframe src="header.html" style="border:0;width:390px;height:800px"></iframe></body>',
        encoding="utf-8")
    got = measure(frame, 800)
    words = [] if alive else ["runner down"]
    words += (["settings not loaded"] if error else []) + (["restart needed"] if restart else [])
    assert got["reason"] == (", ".join(words) or "all good"), got
    notes = []
    if error:
        notes.append("config.yaml does not load: ValueError: config.yaml is empty. "
                     "The dashboard still uses the settings from before.")
    if restart:
        notes.append("Restart needed: agentic.dashboard.push.https_port: restart the dashboard "
                     "(systemctl --user restart nw-dashboard)")
    assert [n["text"] for n in got["notes"]] == notes, got
    assert not any(n["cut"] for n in got["notes"]), got
    if not notes:
        assert "Restart needed" not in got["panel"] and "does not load" not in got["panel"]
    assert got["left"] >= 0 and got["right"] <= got["view"] and got["scroll"] <= got["view"], got


WORK_MEASURE = """
setTimeout(function () {
  var all = function (s) { return Array.from(document.querySelectorAll(s)); };
  var panel = document.querySelector(".dock .panel"), p = panel.getBoundingClientRect();
  var rows = all(".dock .wrow"), buttons = all(".dock .wrow .wdo button");
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({ dock: document.querySelector(".dock").getBoundingClientRect().height,
    rows: rows.length, more: panel.querySelector("h2").textContent,
    wide: document.documentElement.scrollWidth - window.innerWidth,
    small: buttons.filter(function (b) { return b.getBoundingClientRect().height < 43.5; }).length,
    below: buttons.every(function (b) {
      return b.getBoundingClientRect().top >= b.closest(".wrow").querySelector(".wtext").getBoundingClientRect().bottom - 1; }),
    cut: rows.concat(buttons).filter(function (n) {
      var r = n.getBoundingClientRect();
      return r.right > p.right + 1 || r.bottom > p.bottom + 1; }).length });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


@pytest.mark.parametrize("width,height", [(390, 844), (1280, 680), (1920, 1080)])
def test_suggested_work_rows_fit(header_snapshot, tmp_path, width, height):
    """SPEC-0870: five long entries in an empty queue's panel, beside five queued rows."""
    long = "A long suggested title " * 6
    work = [{"key": f"IDEA-{i}", "idea_id": f"IDEA-{i}", "spec_id": "SPEC-0001", "project": "Meta-Tools",
             "title": long, "action": "work", "kind": "spec", "verdict": "still_wanted",
             "reasons": ["finishes epic SPEC-0651", "unblocks 3", "priority A"], "size": "m",
             "size_source": "estimate", "created": "2026-10-01", "built_by": [], "evidence": long,
             "command": None, "note": None} for i in range(5)]
    got = {}
    for name, queued in (("queued", 5), ("suggested", 0)):
        snap = crowded(header_snapshot, 4, 0, queued)
        snap["work"] = {"suggestions": [] if queued else work}
        (tmp_path / f"{name}.html").write_text(page(snap, WORK_MEASURE), encoding="utf-8")
        frame = tmp_path / f"{name}-frame.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="{name}.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
            encoding="utf-8")
        got[name] = measure(frame, max(width, 800))
    seen = got["suggested"]
    assert seen["wide"] <= 0 and seen["cut"] == 0, seen
    if width <= 820:
        assert seen["rows"] == 5 and seen["small"] == 0 and seen["below"], seen
    else:
        assert seen["dock"] <= got["queued"]["dock"] + 0.5, got
        assert seen["rows"] >= 1, seen
        if seen["rows"] < 5:
            assert f"{5 - seen['rows']} more" in seen["more"], seen


# ---- SPEC-0973: the story page ------------------------------------------------------------------

STORY_JS = """
var out = {};
function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
function $(s) { return document.querySelector(s); }
function all(s) { return Array.from(document.querySelectorAll(s)); }
function texts(s) { return all(s).map(function (n) { return n.textContent; }); }
function shown(s) { var n = $(s); return !!n && n.getClientRects().length > 0; }
function byText(s, t) { return all(s).filter(function (n) { return n.textContent.indexOf(t) >= 0; })[0]; }
function box(s) { var r = $(s).getBoundingClientRect();
  return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width }; }
function rects() { return all("#story rect.st-mk").map(function (n) { return n.getAttribute("class"); }); }
function log() { return window.__log.filter(function (e) { return e.url.indexOf("/api/story") === 0; }); }
async function go(hash) { location.hash = hash; await sleep(100); }
(async function () {
  await sleep(500);
  %s
  var p = document.body.appendChild(document.createElement("pre"));
  p.id = "layout";
  p.textContent = JSON.stringify(out);
  if (window.parent !== window) window.parent.postMessage(p.textContent, "*");
})();
"""


def item(n, at, **kw):
    return {"id": f"i{n}", "name": f"IDEA-{n} / SPEC-{n}", "merged_at": at, "title": f"Title {n}",
            "summarized": True, "before": f"old {n}", "now": f"now {n}", "trouble": "", **kw}


ITEMS = [item(4, "2026-12-29T05:20:00+00:00", before="", now=""),
         item(3, "2026-12-29T03:00:00+00:00", trouble="it stopped once"),
         item(2, "2026-12-29T00:10:00+00:00"), item(1, "2026-12-28T23:40:00+00:00")]
WRONG = [{"text": "A merge was repaired.", "spans": [["2026-12-29T01:00:00+00:00", "2026-12-29T02:00:00+00:00"],
                                                      ["2026-12-29T04:10:00+00:00", None]]},
         {"text": "Four spans.", "spans": [["2026-12-29T01:00:00+00:00", None]] * 4},
         {"text": "No span.", "spans": []}]


def told(items, **kw):
    ids = [i["id"] for i in items]
    story = {"opening": "Two things got better.",
             "stories": [{"headline": "Alpha", "text": "About alpha.", "items": [i for i in ids if i in ("i1", "i2")]},
                         {"headline": "Beta", "text": "About beta.", "items": [i for i in ids if i == "i3"]}],
             "smaller": {"text": "Tidying.", "items": [i for i in ids if i not in ("i1", "i2", "i3")]}}
    return {"items": items, "single": len(items) == 1, "story": story, "state": "ready",
            "wrong": WRONG, "decided_auto": 3, "slot": 0, **kw}


def bare(items, state="none", **kw):
    return {"items": items, "single": len(items) == 1, "story": None, "state": state,
            "wrong": [], "decided_auto": 0, "slot": 1, **kw}


def stories(away, week, to="2026-12-29T07:50:00+00:00", pauses=None):
    pauses = [["2026-12-29T01:00:00+00:00", "2026-12-29T02:00:00+00:00"]] if pauses is None else pauses
    periods = {"week": {"from": "2026-12-22T07:50:00+00:00", "to": to, "pauses": pauses, "projects": week}}
    if away is not None:
        periods["away"] = {"from": "2026-12-28T23:00:00+00:00", "to": to, "pauses": pauses, "projects": away}
    return {"schema": "nw.stories.v1", "away": {} if away is not None else None, "periods": periods}


def asking(snapshot, rev="r1"):
    who = lambda p: {"project": p}
    return {**snapshot, "rev": rev, "inbox": {"auto_applied": [], "escalations": [
        {"id": f"ESC-{n}", "campaign": f"N{n}", "identity": who(p), "question": f"Which way {n}?",
         "options": [{"n": 1, "label": "go"}], "forms": ["choose", "text"], "answerable": True}
        for n, p in ((1, "Meta-Tools"), (2, "Other"))],
        "parks": [{"campaign": "N3", "identity": who("Meta-Tools"), "park": {"reason": "tests failed"}}]}}


def story_page(snapshot, tmp_path, monkeypatch, answers, script, size=(1440, 900),
               address="#/story/Meta-Tools", delay=200, status=200, budget=60000):
    monkeypatch.setenv("TZ", "UTC")
    html_ = page(snapshot, STORY_JS % script, story=(address, answers, delay, status))
    (tmp_path / "story.html").write_text(html_, encoding="utf-8")
    frame = tmp_path / "frame.html"
    frame.write_text(
        '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
        'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
        'p.textContent = e.data; });</script>'
        f'<iframe src="story.html" style="border:0;width:{size[0]}px;height:{size[1]}px"></iframe></body>',
        encoding="utf-8")
    return measure(frame, max(800, size[0]), budget=budget)


def test_the_story_is_asked_for_and_appears_on_an_untouched_page(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2, AC3."""
    none = stories({"Meta-Tools": bare(ITEMS)}, {})
    writing = stories({"Meta-Tools": bare(ITEMS, "writing")}, {})
    ready = stories({"Meta-Tools": told(ITEMS)}, {})
    got = story_page(header_snapshot, tmp_path, monkeypatch, [none, writing, ready],
                     """await sleep(20000);
                        out.log = log(); out.notes = window.__notes.map(function (n) { return n[0]; });
                        out.say = $("#story h1").textContent; out.rows = texts("#story .st-story strong");""",
                     delay=1000)
    assert got["say"] == "Two things got better." and got["rows"] == ["Alpha", "Beta", "1 smaller item"], got
    assert [(e["m"], e["url"]) for e in got["log"]] == [
        ("GET", "/api/story"), ("POST", "/api/story/write"), ("GET", "/api/story"), ("GET", "/api/story")], got
    assert json.loads(got["log"][1]["body"]) == {"project": "Meta-Tools", "period": "away"}
    assert 1000 <= got["log"][2]["at"] - got["log"][1]["at"] < 1500, got      # when the POST ends
    assert 5000 <= got["log"][3]["at"] - got["log"][2]["at"] < 5500, got
    assert got["notes"] and min(got["notes"]) >= 2, got      # no note before the read after the POST


def test_a_failed_write_still_reads_and_says_no_story(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2, AC3, AC6."""
    none = stories({"Meta-Tools": bare(ITEMS)}, {})
    got = story_page(header_snapshot, tmp_path, monkeypatch, [none],
                     """await sleep(12000); out.log = log(); out.note = texts("#story .st-note")[0];
                        out.items = all("#story .st-list .st-item").length;""", status=500)
    assert [e["m"] for e in got["log"]] == ["GET", "POST", "GET"], got
    assert got["note"] == "No story could be written." and got["items"] == 4, got


def test_a_one_item_project_is_not_asked_for_and_a_second_item_is(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2, AC6: one item shows itself without a note; a poll that brings a second asks once."""
    one = stories({"Meta-Tools": bare(ITEMS[:1], "writing")}, {})
    two = stories({"Meta-Tools": bare(ITEMS[:2], "writing")}, {})
    got = story_page(header_snapshot, tmp_path, monkeypatch, [one, one, two],
                     """out.first = [log().length, all("#story .st-item").length, all("#story .st-list .st-note").length,
                                     $("#story h1").textContent, window.__notes.length];
                        await sleep(22000); out.log = log().map(function (e) { return e.m; });
                        out.note = texts("#story .st-list .st-note");""")
    assert got["first"] == [1, 1, 0, "Meta-Tools: 1 item", 0], got
    assert got["log"].count("POST") == 1 and got["log"].index("POST") == 3, got
    assert got["note"] == ["The story is being written…"], got


def test_a_kept_story_stays_and_an_unchanged_read_redraws_nothing(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC3, AC4: `to` moves on every read; a failed read keeps the data held."""
    docs = [stories({"Meta-Tools": told(ITEMS, state="writing")}, {}, to=f"2026-12-29T07:50:0{n}+00:00")
            for n in range(5)]
    got = story_page(header_snapshot, tmp_path, monkeypatch, [docs[0], docs[1], docs[2], None, docs[3]],
                     """var row = $("#story .st-story"); row.click(); row = $("#story .st-story");
                        row.focus(); var svg = $("#story svg");
                        await sleep(24000);
                        out.same = [row === $("#story .st-story"), svg === $("#story svg"),
                                    document.activeElement === row, row.getAttribute("aria-pressed")];
                        out.gets = log().filter(function (e) { return e.m === "GET"; }).length;
                        out.posts = log().filter(function (e) { return e.m === "POST"; }).length;
                        out.notes = window.__notes.length; out.msg = shown("#story .st-msg");""")
    assert got["same"] == [True, True, True, "true"], got
    assert got["gets"] >= 5 and got["posts"] == 1 and got["notes"] == 0 and not got["msg"], got


def test_a_failed_first_read_says_so(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC1."""
    got = story_page(header_snapshot, tmp_path, monkeypatch, [None],
                     """await sleep(2000); out.msg = $("#story .st-msg").textContent;
                        out.parts = [shown("#story .st-list"), shown("#story .st-head"), shown("#main")];
                        out.log = log().length;""")
    assert got == {"msg": "nw could not read the story data.", "parts": [False, False, False], "log": 1}


def test_the_page_opens_by_address_with_tabs_and_periods(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC1."""
    zed = bare(ITEMS[:1], slot=7)
    week = {"Meta-Tools": told(ITEMS), "Other": bare(ITEMS[:1]), "Week-Only": bare(ITEMS[:2], slot=3), "Zed": zed}
    doc = stories({"Meta-Tools": told(ITEMS), "Other": bare(ITEMS[:1]), "Zed": zed}, week)
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch, [doc],
                     """var seg = function () { return all("#story .st-seg button").map(function (b) {
                          return [b.textContent, b.getAttribute("aria-pressed"), b.disabled]; }); };
                        var tab = function () { return $("#story [aria-current=page]").textContent; };
                        out.main = [shown("#main"), shown("#story"), all(".navlink").length];
                        out.tabs = texts("#story .st-tab");
                        out.cls = all("#story .st-tab").map(function (n) { return n.className; });
                        out.paint = all("#story .st-tab").map(function (n) { var c = getComputedStyle(n);
                          return [c.backgroundColor, c.borderTopColor]; });
                        out.seg = seg(); out.tab = tab();
                        await go("#/story/Week-Only"); out.kept = [tab(), seg()[0][1]];
                        await go("#/"); out.home = [shown("#main"), shown("#story"), document.body.classList.contains("is-story")];
                        await go("#/story/Week-Only"); out.week = [tab(), seg()];
                        all("#story .st-seg button")[0].click(); out.switched = tab();
                        await go("#/"); await go("#/story/Nope"); out.unknown = [tab(), seg()[1][1]];
                        byText("#story .st-tab", "Other").click(); await sleep(100);
                        out.clicked = [location.hash, tab()];
                        byText("#story .st-tab", "Zed").click(); await sleep(100);
                        var z = getComputedStyle($("#story [aria-current=page]"));
                        out.last = [z.backgroundColor, z.borderTopColor];""")
    assert got["main"] == [False, True, 4], got
    assert got["tabs"] == ["Meta-Tools4needs you", "Other1needs you", "Zed1"], got
    # SPEC-0976 AC2: the served slots 0, 1 and 7 are the classes and colors 1, 2 and 8
    assert got["cls"] == ["st-tab pj-s1", "st-tab pj-s2", "st-tab pj-s8"], got
    # each tab in its project's color: filled when current, else on the card
    assert got["paint"] == [["rgb(20, 90, 94)", "rgb(20, 90, 94)"], ["rgb(255, 255, 255)", "rgb(57, 65, 131)"],
                            ["rgb(255, 255, 255)", "rgb(20, 32, 48)"]], got
    assert got["last"] == ["rgb(20, 32, 48)", "rgb(20, 32, 48)"], got
    assert got["seg"] == [["Since you left", "true", False], ["Last 7 days", "false", False]], got
    assert got["tab"].startswith("Meta-Tools") and got["kept"] == ["Week-Only2", "false"], got      # by address: its own default
    assert got["home"] == [True, False, False], got
    assert got["week"][0] == "Week-Only2" and got["week"][1][1][1] == "true", got
    assert got["switched"].startswith("Meta-Tools"), got      # nothing of it since the absence
    assert got["unknown"][0].startswith("Meta-Tools") and got["unknown"][1] == "true", got
    assert got["clicked"] == ["#/story/Other", "Other1needs you"], got


@pytest.mark.parametrize("away,message", [(None, "Nothing finished in the last 7 days."),
                                          ({}, "Nothing finished in the last 7 days.")])
def test_nothing_finished_and_no_absence(header_snapshot, tmp_path, monkeypatch, away, message):
    """SPEC-0973 AC1: "Since you left" is disabled without an absence."""
    got = story_page(header_snapshot, tmp_path, monkeypatch, [stories(away, {})],
                     """out.msg = $("#story .st-msg").textContent; out.list = shown("#story .st-list");
                        var b = all("#story .st-seg button")[0]; out.disabled = b.disabled;
                        if (!b.disabled) { b.click(); out.away = $("#story .st-msg").textContent; }""")
    assert got["msg"] == message and not got["list"] and got["disabled"] == (away is None), got
    if away is not None:
        assert got["away"] == "Nothing finished since you left.", got


def test_heading_chart_stories_and_choosing_one(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC4, AC5."""
    week = [*ITEMS, item(5, "2026-12-24T12:00:00+00:00")]
    doc = stories({"Meta-Tools": told(ITEMS)}, {"Meta-Tools": told(week)})
    got = story_page(header_snapshot, tmp_path, monkeypatch, [doc],
                     """var head = function () { return [$("#story .st-when").textContent, $("#story h1").textContent,
                                                          $("#story .st-chart h2").textContent]; };
                        var row = function (n) { return all("#story .st-story")[n]; };
                        var open = function () { return all("#story .st-side .st-item").length; };
                        out.head = head(); out.rects = rects(); out.pauses = all("#story rect.st-pause").length;
                        out.pause = $("#story rect.st-pause title").textContent;
                        out.rows = texts("#story .st-story");
                        row(1).click(); out.dim = rects();
                        out.beta = [texts("#story .st-side h2"), texts("#story .st-side .st-item > p"),
                                    $("#story .st-time").textContent, $("#story .st-item a").getAttribute("href"),
                                    $("#story .st-item a").textContent];
                        out.beside = box("#story .st-side").left >= box("#story .st-list").right;
                        row(1).click(); out.again = [open(), rects()];
                        row(2).click(); out.small = texts("#story .st-side .st-item > p");
                        $("#story .st-close").click(); out.closed = [open(), document.activeElement === row(2)];
                        row(0).click(); document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
                        out.escape = open();
                        row(0).click(); all("#story .st-seg button")[1].click(); out.period = open();
                        out.week = head(); out.bars = [rects().length, all("#story rect.st-pause").length,
                          all("#story svg text.st-axis").length, all("#story svg text").length];
                        row(0).click(); out.day = $("#story .st-time").textContent;""")
    assert got["head"] == ["Mon 11 pm to Tue 7:50 am", "Two things got better.",
                           "When the items were finished (gray: stopped by a usage limit)"], got
    assert got["rects"] == ["st-mk st-t0", "st-mk st-t0", "st-mk st-t1", "st-mk st-t5"], got
    assert got["pauses"] == 1 and got["pause"] == "Usage limit, 1 am to 2 am", got
    assert got["rows"] == ["AlphaAbout alpha.2 items", "BetaAbout beta.1 item", "1 smaller itemTidying.show"], got
    assert got["dim"] == ["st-mk st-t0 dim", "st-mk st-t0 dim", "st-mk st-t1", "st-mk st-t5 dim"], got
    assert got["beta"] == [["Beta"], ["now 3", "Before: old 3", "it stopped once"], "3 am", "#/c/i3",
                           "IDEA-3 / SPEC-3"], got
    assert got["beside"] and got["again"] == [0, got["rects"]], got
    assert got["small"] == ["Title 4"], got      # `now` else the title; no "Before:", no trouble
    assert got["closed"] == [0, True] and got["escape"] == 0 and got["period"] == 0, got
    assert got["week"] == ["Tue, Dec 22 to Tue, Dec 29", "Two things got better.", "Items finished per day"], got
    # five items on three days: a bar per story and day, a count over each day's and a name per day
    assert got["bars"] == [5, 0, 8, 11], got
    assert got["day"] == "Mon 11:40 pm" or got["day"] == "Tue 12:10 am", got


@pytest.mark.parametrize("project,note,say,items", [
    (bare(ITEMS, "writing"), ["The story is being written…"], "Meta-Tools: 4 items", 4),
    (bare(ITEMS), ["No story could be written."], "Meta-Tools: 4 items", 4),
    (bare(ITEMS[:1]), [], "Meta-Tools: 1 item", 1)])
def test_without_a_story_the_items_are_listed(header_snapshot, tmp_path, monkeypatch, project, note, say, items):
    """SPEC-0973 AC6."""
    got = story_page(header_snapshot, tmp_path, monkeypatch, [stories({"Meta-Tools": project}, {}, pauses=[])],
                     """await sleep(1000); out.note = texts("#story .st-list .st-note"); out.say = $("#story h1").textContent;
                        out.items = all("#story .st-list .st-item").length; out.cls = rects();
                        out.title = $("#story .st-chart h2").textContent;""")
    assert got["note"] == note and got["say"] == say and got["items"] == items, got
    assert got["cls"] == ["st-mk st-t0"] * items and got["title"] == "When the items were finished", got


def test_the_side_area_and_the_answer_panel(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC7."""
    doc = stories({"Meta-Tools": told(ITEMS), "Other": bare(ITEMS[:1], wrong=None),
                   "Quiet": bare(ITEMS[:1], slot=3)}, {"Meta-Tools": told(ITEMS)})
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch, [doc],
                     """var side = function () { return [texts("#story .st-side .st-ask p"), texts("#story .st-side .st-btn"),
                          texts("#story .st-auto"), texts("#story .st-side li"), texts("#story .st-side .st-note")]; };
                        out.first = side();
                        var b = $("#story .st-btn"); b.click(); await sleep(100);
                        out.open = [shown("#h-pv"), $("#h-pv").textContent.indexOf("Which way 1?") >= 0];
                        out.button = box("#story .st-btn"); out.panel = box("#h-pv");
                        window.dispatchEvent(new Event("resize")); await sleep(100);
                        var next = JSON.parse(JSON.stringify(window.__snap)); next.rev = "r2";
                        next.inbox.parks = []; window.__snap = next; await sleep(20000);
                        out.after = [shown("#h-pv"), box("#h-pv").left, box("#h-pv").top];
                        out.followed = texts("#story .st-side .st-btn");
                        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); await sleep(100);
                        out.shut = shown("#h-pv");
                        all("#story .st-seg button")[1].click(); out.week = texts("#story .st-side li");
                        all("#story .st-seg button")[0].click();
                        await go("#/story/Other"); out.other = side();
                        await go("#/story/Quiet"); out.quiet = side();""")
    assert got["first"] == [["Which way 1?", "tests failed"], ["Answer ESC-1", "Answer"],
                            ["Decided automatically: 3"],
                            ["A merge was repaired. (1 am to 2 am, since 4:10 am)", "Four spans.", "No span."], []], got
    assert got["open"] == [True, True], got
    button, panel = got["button"], got["panel"]
    assert panel["left"] == pytest.approx(min(button["left"], 1440 - panel["width"] - 8), abs=2), got
    assert got["after"] == [True, panel["left"], panel["top"]], got
    assert got["followed"] == ["Answer ESC-1"] and not got["shut"], got
    assert got["week"] == ["A merge was repaired.", "Four spans.", "No span."], got
    assert got["other"][1:] == [["Answer ESC-2"], [], [], ["nw could not read its records."]], got
    assert got["quiet"][1:] == [[], [], [], ["Nothing in this project.", "Nothing."]], got


@pytest.mark.parametrize("size", [(1440, 900), (390, 844)])
def test_close_item_rows_and_the_sticky_headline(header_snapshot, tmp_path, monkeypatch, size):
    """SPEC-0976 AC1, AC3, AC4."""
    many = [item(n, f"2026-12-29T0{n % 7}:{n:02d}:00+00:00") for n in range(1, 21)]
    long = told(many)
    long["story"] = {"opening": "Two things got better.",
                     "stories": [{"headline": "A very long headline about the queue " * 4, "text": "About it.",
                                  "items": [i["id"] for i in many]}],
                     "smaller": {"text": "", "items": []}}
    got = story_page(header_snapshot, tmp_path, monkeypatch,
                     [stories({"Meta-Tools": long, "Other": bare(many[:2])}, {})],
                     """function rect(n) { return n.getBoundingClientRect(); }
                        function entry(s) { var n = $(s), id = rect(n.querySelector(".st-id"));
                          return [id.height, rect(n.querySelector(".st-now")).top - id.bottom,
                                  rect(n.querySelector("a")).height]; }
                        function lines(n) { var r = document.createRange(); r.selectNodeContents(n);
                          return new Set(Array.from(r.getClientRects()).map(function (c) { return Math.round(c.top); })).size; }
                        $("#story .st-story").click(); await sleep(300);
                        var side = $("#story .st-side"), close = $("#story .st-close"), h2 = $("#story .st-ph h2");
                        out.lines = [lines(close), lines(h2)];
                        out.entry = entry("#story .st-side .st-item");
                        out.scrolls = side.scrollHeight - side.clientHeight;
                        var link = all("#story .st-side .st-item a")[5];
                        var mid = function (n) { var r = rect(n); return (r.top + r.bottom) / 2; };
                        side.scrollTop += mid(link) - mid(h2);
                        await sleep(100);
                        var x = rect(link).left + 5, y = mid(h2), c = rect(close);
                        out.under = [rect(link).top < y && rect(link).bottom > y, x > rect(h2).left && x < rect(h2).right];
                        out.top = [document.elementFromPoint(x, y) === h2,
                                   document.elementFromPoint((c.left + c.right) / 2, (c.top + c.bottom) / 2) === close];
                        close.click(); out.closed = all("#story .st-side .st-item").length;
                        await go("#/story/Other"); out.listed = entry("#story .st-list .st-item");""", size=size)
    assert got["lines"][0] == 1 and got["lines"][1] > 1, got
    for row, gap, link in (got["entry"], got["listed"]):
        assert row <= 24 and -0.5 <= gap <= 4 and link >= 44, got
    assert got["scrolls"] > 0 and got["under"] == [True, True], got
    assert got["top"] == [True, True] and got["closed"] == 0, got


def test_unreadable_questions_are_not_nothing(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC7."""
    snap = asking(header_snapshot)
    snap["inbox"]["escalations"] = {"error": "unreadable"}
    snap["inbox"]["parks"] = []
    got = story_page(snap, tmp_path, monkeypatch, [stories({"Meta-Tools": told(ITEMS)}, {})],
                     """out.notes = texts("#story .st-side .st-note");""")
    assert got["notes"] == ["Open questions are unavailable."], got


def long_story():
    word = "unbroken" * 20
    many = [item(n, "2026-12-29T03:00:00+00:00", trouble=word) for n in range(1, 30)]
    project = told(many)
    project["story"] = {"opening": "A long opening " * 8 + word, "smaller": {"text": "", "items": []},
                        "stories": [{"headline": f"Story {n} " + word, "text": "<img src=x style=y> " + "words " * 40,
                                     "items": [i["id"] for i in (many if n == 0 else [])]} for n in range(12)]}
    return stories({"Meta-Tools": project, "Another-project-with-a-long-name": bare(ITEMS)}, {})


def test_the_desktop_page_does_not_scroll_and_text_stays_text(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC8, AC9."""
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch, [long_story()],
                     """var size = function () { var d = document.documentElement; return [d.scrollWidth, d.scrollHeight,
                          innerHeight]; };
                        var inner = function (s) { var n = $(s); return n.scrollHeight > n.clientHeight + 20 &&
                          getComputedStyle(n).overflowY === "auto"; };
                        out.size = size(); out.list = inner("#story .st-list");
                        $("#story .st-story").click(); out.chosen = size(); out.side = inner("#story .st-side");
                        out.colors = all("#story .st-story").map(function (n) { return n.classList[1]; });
                        out.img = [all("#story img").length, $("#story .st-words span").textContent.indexOf("<img src=x style=y>")];""")
    for width, height, window in (got["size"], got["chosen"]):
        assert width <= 1440 and height <= window == 900, got
    assert got["list"] and got["side"], got
    assert got["img"] == [0, 0], got
    assert got["colors"] == [f"st-t{n % 5}" for n in range(12)], got


def test_the_phone_page_has_no_horizontal_scroll_and_a_sheet(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC5, AC8."""
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch, [long_story()],
                     """var d = document.documentElement;
                        out.wide = [d.scrollWidth]; out.tall = d.scrollHeight > innerHeight;
                        $("#story .st-story").click(); out.wide.push(d.scrollWidth);
                        var s = $("#story .st-side");
                        out.sheet = [getComputedStyle(s).position, box("#story .st-side").left,
                                     box("#story .st-side").width, innerHeight - box("#story .st-side").bottom];
                        $("#story .st-close").click(); out.shut = getComputedStyle(s).position;
                        $("#story .st-btn").click(); await sleep(100);
                        out.panel = [shown("#h-pv"), box("#h-pv").left, box("#h-pv").width,
                                     innerHeight - box("#h-pv").bottom];""",
                     size=(390, 844))
    assert max(got["wide"]) <= 390 and got["tall"], got
    assert got["sheet"][0] == "fixed" and got["sheet"][1:] == pytest.approx([0, 390, 0], abs=1), got
    assert got["shut"] != "fixed", got
    assert got["panel"][0] and got["panel"][1:] == pytest.approx([0, 390, 0], abs=1), got


def test_each_story_coming_on_show_is_asked_for_and_leaving_stops_reading(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2, AC5: a tab or period asks again, a snapshot does not; another tab ends a choice."""
    both = {"Meta-Tools": told(ITEMS, state="writing"), "Other": bare(ITEMS[:2])}
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch, [stories(both, both)],
                     """var posts = function () { return log().filter(function (e) { return e.m === "POST"; })
                          .map(function (e) { var b = JSON.parse(e.body); return b.project + " " + b.period; }); };
                        var open = function () { return all("#story .st-side .st-item").length; };
                        $("#story .st-story").click(); out.open = [open()];
                        byText("#story .st-tab", "Other").click(); await sleep(500); out.open.push(open());
                        byText("#story .st-tab", "Meta-Tools").click(); await sleep(500); out.open.push(open());
                        all("#story .st-seg button")[1].click(); await sleep(500);
                        var next = JSON.parse(JSON.stringify(window.__snap)); next.rev = "r2"; window.__snap = next;
                        await sleep(20000); out.posts = posts();
                        await go("#/"); var n = log().length; await sleep(20000); out.after = log().length - n;
                        await go("#/story/Meta-Tools"); await sleep(1000); out.again = posts().slice(-1);
                        out.reread = log().length > n;""")
    assert got["posts"] == ["Meta-Tools away", "Other away", "Meta-Tools away", "Meta-Tools week"], got
    assert got["open"][0] > 0 and got["open"][1:] == [0, 0], got
    assert got["after"] == 0 and got["reread"] and got["again"] == ["Meta-Tools away"], got


def test_a_failed_read_after_the_write_is_tried_again(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC3: no note until a read after the write succeeded."""
    none = stories({"Meta-Tools": bare(ITEMS)}, {})
    got = story_page(header_snapshot, tmp_path, monkeypatch, [none, None, none],
                     """await sleep(2000); out.before = window.__notes.length; await sleep(10000);
                        out.log = log(); out.note = texts("#story .st-list .st-note");""")
    assert got["before"] == 0 and [e["m"] for e in got["log"]] == ["GET", "POST", "GET", "GET"], got
    assert got["note"] == ["No story could be written."], got


def test_a_write_that_ends_during_a_read_is_read_after_it(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2: the read in flight may predate the write's end."""
    writing = stories({"Meta-Tools": bare(ITEMS, "writing")}, {})
    got = story_page(header_snapshot, tmp_path, monkeypatch,
                     [writing, {**writing, "_wait": 3000}, stories({"Meta-Tools": told(ITEMS)}, {})],
                     """await sleep(20000); out.log = log(); out.say = $("#story h1").textContent;""", delay=6000)
    gets = [e["at"] - got["log"][0]["at"] for e in got["log"] if e["m"] == "GET"]
    assert len(gets) == 3 and 8000 <= gets[2] < 9000, got
    assert got["say"] == "Two things got better.", got


def test_a_write_refused_for_its_csrf_value_is_sent_once_more(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC2."""
    got = story_page(header_snapshot, tmp_path, monkeypatch, [stories({"Meta-Tools": bare(ITEMS)}, {})],
                     """await sleep(5000); out.csrf = log().filter(function (e) { return e.m === "POST"; })
                          .map(function (e) { return e.csrf; });""", status=403)
    assert len(got["csrf"]) == 2 and got["csrf"][1] == "fresh", got


@pytest.mark.parametrize("to,title,axis", [
    ("2026-12-30T11:00:00+00:00", "When the items were finished (gray: stopped by a usage limit)", None),
    ("2026-12-30T11:01:00+00:00", "Items finished per day", 3)])
def test_a_period_of_up_to_36_hours_has_half_hours(header_snapshot, tmp_path, monkeypatch, to, title, axis):
    """SPEC-0973 AC4: bars and the pause stand at their half-hours."""
    got = story_page(header_snapshot, tmp_path, monkeypatch, [stories({"Meta-Tools": told(ITEMS)}, {}, to=to)],
                     """var w = $("#story svg").getBoundingClientRect().width;
                        out.title = $("#story .st-chart h2").textContent; out.axis = all("#story text.st-axis").length;
                        out.at = all("#story rect.st-mk").map(function (r) {
                          return (+r.getAttribute("x") + r.getAttribute("width") / 2) / w; });
                        var p = $("#story rect.st-pause");
                        out.pause = p && [p.getAttribute("x") / w, p.getAttribute("width") / w];""")
    assert got["title"] == title, got
    if axis is None:      # 72 half-hours from 11 pm; 23:40, 00:10, 03:00, 05:20
        assert got["at"] == pytest.approx([(n + 0.5) / 72 for n in (1, 2, 8, 12)], abs=0.002), got
        assert got["pause"] == pytest.approx([4 / 72, 2 / 72], abs=0.002), got
    else:
        assert got["axis"] == axis and got["pause"] is None, got


def test_leaving_the_story_page_closes_its_answer_panel(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0973 AC7: and a redraw that changes the page keeps the focus."""
    got = story_page(asking(header_snapshot), tmp_path, monkeypatch,
                     [stories({"Meta-Tools": told(ITEMS)}, {})],
                     """var tab = $("#story .st-tab"); tab.focus();
                        var next = JSON.parse(JSON.stringify(window.__snap)); next.rev = "r2";
                        next.inbox.parks = []; window.__snap = next; await sleep(20000);
                        out.focus = [tab !== $("#story .st-tab"), document.activeElement === $("#story .st-tab")];
                        $("#story .st-btn").click(); await sleep(100); out.open = shown("#h-pv");
                        await go("#/"); out.left = shown("#h-pv");""")
    assert got == {"focus": [True, True], "open": True, "left": False}, got


# ---- SPEC-0975: visits --------------------------------------------------------------------------

VISIT_INIT = """
window.__controlled = true; window.__webdriver = %s; window.__vis = %s; window.__skew = 0;
window.__visit = %s;
Object.defineProperty(Navigator.prototype, "webdriver",
  { get: function () { return window.__webdriver; }, configurable: true });
Object.defineProperty(document, "visibilityState",
  { get: function () { return window.__vis; }, configurable: true });
(function () { var real = Date.now.bind(Date); Date.now = function () { return real() + window.__skew; }; })();
"""

REQUESTS = ("window.__log.filter(function (e) { return e.url.indexOf('/api/story') === 0; })"
            ".map(function (e) { return [e.m, e.url.slice(5), e.body, e.csrf, e.at]; })")
VISIT, GET, WRITE = ("POST", "story/visit"), ("GET", "story"), ("POST", "story/write")


def browser(snapshot, tmp_path, answers, address="#/", visit=None, webdriver=False, visible=True):
    binary = chromium()
    if not binary:
        pytest.skip("no headless Chromium on this box")
    (tmp_path / "visit.html").write_text(
        page(snapshot, "", story=(address, answers, 100, 200)), encoding="utf-8")
    init = VISIT_INIT % (json.dumps(webdriver), json.dumps("visible" if visible else "hidden"),
                         json.dumps(visit or {}))
    return Browser(binary, tmp_path / "profile", (tmp_path / "visit.html").as_uri(), init)


def requests(b):
    return [((m, u), body, csrf, at) for m, u, body, csrf, at in b.evaluate(REQUESTS)]


def sent(b, what):
    return [r for r in requests(b) if r[0] == what]


def count(b, what, n):
    """Waits until `n` requests of the kind were sent, and no more."""
    until(lambda: len(sent(b, what)) >= n)
    assert len(sent(b, what)) == n, (what, n, requests(b))


def later(b):
    b.evaluate("window.__skew += 61000")


def settle(b, ms=400):
    """Only before an assertion that nothing more was sent."""
    b.evaluate(f"new Promise(function (r) {{ setTimeout(r, {ms}); }})")


SCRIPTED = """
[new PointerEvent("pointerdown", {bubbles: true}), new KeyboardEvent("keydown", {key: "a", bubbles: true}),
 new WheelEvent("wheel", {bubbles: true}), new TouchEvent("touchstart", {bubbles: true})]
  .forEach(function (e) { document.body.dispatchEvent(e); });
"""


def test_a_visit_is_sent_at_load_and_for_trusted_input_once_a_minute(header_snapshot, tmp_path):
    """SPEC-0975 AC1, AC2."""
    with browser(header_snapshot, tmp_path, [stories({}, {})]) as b:
        count(b, VISIT, 1)
        b.click(2, 890)                                  # within the minute
        b.key()
        count(b, VISIT, 1)
        b.evaluate("window.__skew += 50000")             # still within it
        b.key()
        count(b, VISIT, 1)
        later(b)
        b.evaluate(SCRIPTED)
        count(b, VISIT, 1)
        b.evaluate("window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange'))")
        b.click(2, 890)
        b.key()
        b.wheel(2, 890)
        b.touch(2, 890)
        settle(b)
        count(b, VISIT, 1)
        b.evaluate("window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
        count(b, VISIT, 2)
        later(b)
        b.click(2, 890)
        count(b, VISIT, 3)
        later(b)
        b.key()
        count(b, VISIT, 4)
        later(b)
        b.wheel(2, 890)
        count(b, VISIT, 5)
        later(b)                                         # a touch is a pointerdown too: stop that one
        b.evaluate("window.addEventListener('pointerdown', function (e) { e.stopImmediatePropagation(); }, true)")
        b.touch(2, 890)
        count(b, VISIT, 6)


def test_no_visit_under_webdriver_and_the_data_is_read_at_once(header_snapshot, tmp_path):
    """SPEC-0975 AC2, AC3."""
    with browser(header_snapshot, tmp_path, [stories({}, {})], webdriver=True) as b:
        count(b, GET, 1)
        later(b)
        b.click(2, 890)
        b.key()
        settle(b)
        assert [r[0] for r in requests(b)] == [GET], requests(b)


def test_a_hidden_load_reads_at_once_and_visits_when_it_shows(header_snapshot, tmp_path):
    """SPEC-0975 AC3, AC4."""
    with browser(header_snapshot, tmp_path, [stories({}, {})], visible=False,
                 visit={"wait": 800}) as b:
        count(b, GET, 1)
        assert [r[0] for r in requests(b)] == [GET], requests(b)
        b.evaluate("window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange'))")
        count(b, GET, 2)
        got = requests(b)
        assert [r[0] for r in got] == [GET, VISIT, GET] and got[2][3] - got[1][3] >= 750, got


@pytest.mark.parametrize("how,address", [({"wait": 800}, "#/"), ({"wait": 800, "fail": True}, "#/"),
                                         ({"wait": 800}, "#/story/Meta-Tools")],
                         ids=["answered", "failed", "story-address"])
def test_the_load_reads_once_after_the_visit_ends(header_snapshot, tmp_path, how, address):
    """SPEC-0975 AC3."""
    with browser(header_snapshot, tmp_path, [stories({}, {})], address=address, visit=how) as b:
        count(b, GET, 1)
        settle(b, 600)
        got = requests(b)
        assert [r[0] for r in got] == [VISIT, GET], got
        assert got[1][3] - got[0][3] >= 750 and got[0][2], got        # after it; with the CSRF header


def test_a_refused_visit_is_sent_once_more_with_a_fresh_value(header_snapshot, tmp_path):
    """SPEC-0975 AC3."""
    with browser(header_snapshot, tmp_path, [stories({}, {})], visit={"refuse": True}) as b:
        count(b, GET, 1)
        got = requests(b)
        assert [r[0] for r in got] == [VISIT, VISIT, GET] and got[1][2] == "fresh" != got[0][2], got


def test_a_visit_on_its_way_or_failed_counts_toward_the_minute(header_snapshot, tmp_path):
    """SPEC-0975 AC2: the time is taken when the visit is sent."""
    with browser(header_snapshot, tmp_path, [stories({}, {})], visit={"wait": 2000, "fail": True}) as b:
        count(b, VISIT, 1)
        b.click(2, 890)
        b.key()
        b.wheel(2, 890)
        assert not sent(b, GET), requests(b)             # still on its way
        count(b, VISIT, 1)
        count(b, GET, 1)                                 # it has failed
        b.click(2, 890)
        b.key()
        b.wheel(2, 890)
        settle(b)
        count(b, VISIT, 1)


def test_after_a_later_visit_the_story_page_reads_and_asks_again(header_snapshot, tmp_path):
    """SPEC-0975 AC4."""
    ready = stories({"Meta-Tools": told(ITEMS)}, {})
    with browser(header_snapshot, tmp_path, [ready], address="#/story/Meta-Tools") as b:
        count(b, WRITE, 1)
        count(b, GET, 2)                                 # the load's, and after the POST
        later(b)
        b.key()
        count(b, GET, 4)                                 # after the visit, and after the POST
        settle(b)
        assert [r[0] for r in requests(b)] == [VISIT, GET, WRITE, GET, VISIT, GET, WRITE, GET], requests(b)


def test_after_a_later_visit_the_line_asks_again_for_its_rows(header_snapshot, tmp_path):
    """SPEC-0975 AC4, AC7: any page is read; asking waits for the line to be on show."""
    doc = lined({"Meta-Tools": told(ITEMS), "Other": told(ITEMS[:2]), "Solo": bare(ITEMS[:1])})
    with browser(header_snapshot, tmp_path, [doc]) as b:
        count(b, WRITE, 2)
        count(b, GET, 3)
        later(b)
        b.key()
        count(b, WRITE, 4)
        count(b, GET, 6)
        assert sorted(json.loads(r[1])["project"] for r in sent(b, WRITE)) == [
            "Meta-Tools", "Meta-Tools", "Other", "Other"]
        b.evaluate("location.hash = '#/ideas'")
        later(b)
        b.key()
        count(b, GET, 7)                                 # read on another page, nothing asked
        settle(b)
        count(b, WRITE, 4)
        b.evaluate("location.hash = '#/'")
        count(b, WRITE, 6)                               # asked once it is on show again
        count(b, GET, 9)
        b.evaluate("location.hash = '#/ideas'")
        b.evaluate("location.hash = '#/'")
        settle(b)
        count(b, WRITE, 6)                               # returning does not ask again


def test_a_read_in_flight_at_a_visit_is_followed_by_another(header_snapshot, tmp_path):
    """SPEC-0975 AC4."""
    with browser(header_snapshot, tmp_path, [stories({}, {})]) as b:
        count(b, GET, 1)
        b.evaluate(f"window.__docs = [{{_wait: 1200, periods: {{}}}}, {json.dumps(stories({}, {}))}]")
        later(b)
        b.key()
        count(b, GET, 2)
        later(b)
        b.key()                                          # while that read is in flight
        count(b, VISIT, 3)
        count(b, GET, 3)


# ---- SPEC-0975: the line ------------------------------------------------------------------------

LINE_JS = """
var rows = function () { return all("#h-away .aw").map(function (n) {
  return Array.from(n.children, function (c) { return c.textContent; }); }); };
var says = function () { return texts("#h-away .aw-say"); };
var writes = function () { return log().filter(function (e) { return e.url === "/api/story/write"; })
  .map(function (e) { return JSON.parse(e.body).project + ":" + JSON.parse(e.body).period; }); };
var reads = function () { return log().filter(function (e) { return e.m === "GET"; }).map(function (e) { return e.at; }); };
"""


def lined(away, show=True, start="2026-12-28T23:00:00+00:00", to="2026-12-29T07:50:00+00:00"):
    doc = stories(away, {}, to=to)
    doc["away"] = {"from": start, "to": to}
    doc["periods"]["away"]["from"] = start
    doc["line"] = {"show": show}
    return doc


def line_page(snapshot, tmp_path, monkeypatch, answers, script, **kw):
    return story_page(snapshot, tmp_path, monkeypatch, answers, LINE_JS + script, address="#/", **kw)


def test_the_line_has_a_row_and_a_sentence_per_project(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0975 AC5, AC6, AC7, AC8: an untouched page; the opening sentence appears by itself."""
    solo = bare(ITEMS[:1], "writing", slot=3)                    # now is empty: the title
    away = {"Zed": told(ITEMS[1:3], state="writing", slot=0), "My Writing": bare(ITEMS[1:3], "writing", slot=1),
            "Plain": bare([ITEMS[3], ITEMS[1]], slot=2), "Solo": solo}
    done = {**away, "My Writing": told(ITEMS[1:3], slot=1), "Zed": told(ITEMS[1:3], state="writing", slot=0)}
    more = {**done, "Zed": told(ITEMS[1:3], slot=0), "Solo": bare(ITEMS[1:3], slot=3)}   # a second item
    w = lined({**away, "Zed": told(ITEMS[1:3], slot=0)})
    got = line_page(header_snapshot, tmp_path, monkeypatch, [lined(away), w, w, w, lined(done), lined(more)],
                    """out.shown = shown("#h-away");
                       out.order = $("#h-away").compareDocumentPosition($("#h-strip")) & 4;
                       out.head = texts("#h-away .aw-hd > *"); out.early = says();
                       out.one = texts("#h-away .aw-c")[3];
                       out.classes = all("#h-away .aw-pj").map(function (n) { return n.className; });
                       out.color = getComputedStyle($("#h-away .aw-pj")).backgroundColor;
                       out.hide = texts("#h-away .aw-hide");
                       await sleep(3000); out.after = says(); out.title = $("#h-away .aw-say").title;
                       await sleep(30000); out.rows = rows(); out.writes = writes(); out.reads = reads();""",
                    delay=2000)
    assert got["shown"] and got["order"] == 4, got
    assert got["head"] == ["While you were away", "11 pm to 7:50 am"], got
    assert got["one"] == "1 item", got
    opening, being = "Two things got better.", "The story is being written…"
    assert got["early"] == [opening, being, "", "Title 4"], got          # nothing before the read
    assert got["after"] == [opening, being, "now 3", "Title 4"] and got["title"] == opening, got
    assert got["rows"] == [["Zed", "2 items", opening, "Read"], ["My Writing", "2 items", opening, "Read"],
                           ["Plain", "2 items", "now 3", "Read"], ["Solo", "2 items", "now 3", "Read"]], got
    assert got["classes"][0] == "aw-pj pj-s1" and got["color"] != "rgba(0, 0, 0, 0)", got
    assert got["hide"] == ["Hide"]
    assert sorted(got["writes"][:3]) == ["My Writing:away", "Plain:away", "Zed:away"], got
    assert got["writes"][3:] == ["Solo:away"], got               # once, when the poll brought it
    gaps = [b - a for a, b in zip(got["reads"], got["reads"][1:])]
    # load, one for each POST that ended, two polls while a story is written, the second item's
    # POST; then none
    assert len(got["reads"]) == 7 and 5000 <= got["reads"][4] - got["reads"][0] < 5600, got
    assert 5000 <= gaps[4] < 5600, got


@pytest.mark.parametrize("start,when", [("2026-12-27T23:00:00+00:00", "Sun 11 pm to Tue 7:50 am"),
                                        ("2026-12-28T07:50:00+00:00", "7:50 am to 7:50 am")],
                         ids=["over-a-day", "exactly-a-day"])
def test_the_line_names_the_days_only_beyond_24_hours(header_snapshot, tmp_path, monkeypatch, start, when):
    """SPEC-0975 AC5."""
    got = line_page(header_snapshot, tmp_path, monkeypatch, [lined({"Solo": bare(ITEMS[:1])}, start=start)],
                    """out.when = $("#h-away small").textContent; out.writes = writes();""")
    assert got == {"when": when, "writes": []}, got


@pytest.mark.parametrize("doc", [lined({"Meta-Tools": told(ITEMS)}, show=False), lined({})],
                         ids=["show-false", "no-projects"])
def test_there_is_no_line_when_there_is_nothing_to_say(header_snapshot, tmp_path, monkeypatch, doc):
    """SPEC-0975 AC5, AC9."""
    got = line_page(header_snapshot, tmp_path, monkeypatch, [doc],
                    """await sleep(12000); out.shown = shown("#h-away"); out.log = log().map(function (e) { return e.m; });""")
    assert got == {"shown": False, "log": ["GET"]}, got


def test_read_opens_the_story_of_that_project_since_you_left(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0975 AC9."""
    doc = lined({"My Project": told(ITEMS)})
    got = line_page(header_snapshot, tmp_path, monkeypatch, [doc],
                    """$("#h-away .aw-read").click(); await sleep(500);
                       out.hash = location.hash; out.story = shown("#story"); out.line = shown("#h-away");
                       out.period = texts("#story .st-seg [aria-pressed=true]");
                       await go("#/"); await sleep(500); out.back = shown("#h-away"); out.writes = writes();""")
    assert got["hash"] == "#/story/My%20Project" and got["story"] and not got["line"], got
    assert got["period"] == ["Since you left"] and got["back"], got
    assert got["writes"] == ["My Project:away"] * 2, got        # the line's and the page's, none on return


def test_hide_takes_the_line_away_and_a_read_in_flight_does_not_bring_it_back(header_snapshot, tmp_path,
                                                                              monkeypatch):
    """SPEC-0975 AC9."""
    writing = lined({"Meta-Tools": bare(ITEMS, "writing")})
    hidden = lined({"Meta-Tools": bare(ITEMS, "writing")}, show=False)
    got = line_page(header_snapshot, tmp_path, monkeypatch, [writing],
                    """window.__docs = [Object.assign({_wait: 2000}, window.__docs[0]), %s];
                       window.__hide = [500, 403, 200];
                       $("#h-away .aw-hide").click(); await sleep(100); out.failed = shown("#h-away");
                       while (reads().length < 3) await sleep(100);     // a poll, still in flight
                       var n = reads().length;
                       $("#h-away .aw-hide").click(); await sleep(100); out.gone = shown("#h-away");
                       await sleep(2500); out.late = shown("#h-away"); out.followed = reads().length - n;
                       await sleep(12000); out.stays = shown("#h-away"); out.quiet = reads().length - n;
                       out.hides = log().filter(function (e) { return e.url === "/api/story/hide"; })
                         .map(function (e) { return e.csrf === "fresh"; });""" % json.dumps(hidden))
    assert got == {"failed": True, "gone": False, "late": False, "followed": 1, "stays": False,
                   "quiet": 1, "hides": [False, False, True]}, got


# ---- SPEC-0975: the line's layout ---------------------------------------------------------------

AWAY_MEASURE = """
setTimeout(function () {
  var d = document.documentElement, main = document.getElementById("main");
  var line = document.getElementById("h-away"), rows = line.querySelector(".aw-rows");
  var got = JSON.stringify({ shown: line.getClientRects().length > 0,
    rows: line.querySelectorAll(".aw").length, tall: d.scrollHeight - window.innerHeight,
    wide: d.scrollWidth - window.innerWidth, inner: main.scrollHeight - main.clientHeight,
    across: main.scrollWidth - main.clientWidth, box: rows.getBoundingClientRect().height,
    scrolls: rows.scrollHeight > rows.clientHeight, height: window.innerHeight,
    below: rows.lastElementChild.getBoundingClientRect().bottom - rows.getBoundingClientRect().bottom,
    buttons: Array.from(line.querySelectorAll("button"), function (b) { return b.getBoundingClientRect().height; }) });
  var out = document.body.appendChild(document.createElement("pre"));    /* after measuring */
  out.id = "layout";
  out.textContent = got;
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 1500);
"""


@pytest.mark.parametrize("width,height", [(1280, 680), (1440, 900), (1920, 1080), (390, 844)])
def test_the_line_adds_no_scroll_and_fits_a_phone(header_snapshot, tmp_path, width, height):
    """SPEC-0975 AC10, SPEC-0978 AC3, AC4: eight projects, over crowded home pages."""
    away = {f"Project-{n}-with-a-long-name": told(ITEMS, slot=n) for n in range(8)}
    for n, needs, queued in ((0, 0, 0), (4, 2, 15), (12, 3, 15)):
        snap = crowded(header_snapshot, n, needs, queued)
        stub = page(snap, AWAY_MEASURE, story=("#/", [lined(away)], 100, 200))
        (tmp_path / "away.html").write_text(stub, encoding="utf-8")
        frame = tmp_path / f"frame{n}.html"
        frame.write_text(
            '<!doctype html><body style="margin:0"><script>addEventListener("message", function (e) {'
            'var p = document.body.appendChild(document.createElement("pre")); p.id = "layout";'
            'p.textContent = e.data; });</script>'
            f'<iframe src="away.html" style="border:0;width:{width}px;height:{height}px"></iframe></body>',
            encoding="utf-8")
        got = measure(frame, max(width, 800))
        assert got["shown"] and got["rows"] == 8 and got["wide"] <= 0 and got["across"] <= 0, (n, got)
        assert len(got["buttons"]) == 9, got
        if width > 820:
            assert got["tall"] <= 0 and got["inner"] <= 0, (n, got)
            assert got["box"] <= min(144, got["height"] * 0.2) + 0.5 and got["scrolls"], (n, got)
        else:
            assert min(got["buttons"]) >= 43.5, (n, got)
            assert got["box"] > min(144, got["height"] * 0.2) and not got["scrolls"], (n, got)
            assert got["below"] <= 0.5, (n, got)


def test_the_home_page_is_redrawn_when_the_line_comes_and_goes(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0975 AC10: the line appears after the home page was drawn, and Hide takes it away."""
    late = {**lined({f"P{n}": told(ITEMS) for n in range(8)}), "_wait": 3000}
    got = line_page(crowded(header_snapshot, 4, 2, 15), tmp_path, monkeypatch, [late],
                    """var dock = function () { return all("#h-body > *").map(function (n) { return Math.round(n.getBoundingClientRect().height); }).join(); };
                       var tall = function () { return $("#main").scrollHeight - $("#main").clientHeight; };
                       await sleep(1000); out.before = [shown("#h-away"), dock()];
                       await sleep(5000); out.line = [shown("#h-away"), dock()]; out.tall = tall();
                       $("#h-away .aw-hide").click(); await sleep(500); out.after = [shown("#h-away"), dock()];""")
    assert [got[k][0] for k in ("before", "line", "after")] == [False, True, False], got
    assert got["line"][1] != got["before"][1] and got["after"][1] == got["before"][1] and got["tall"] <= 0, got


def test_each_line_name_has_its_projects_color(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0978 AC1: the server sends a story slot 0-7, and `project_slots` holds slot + 1."""
    names = [f"P{n}" for n in range(8)]
    snap = crowded(header_snapshot, 8, 0, 8)
    snap["project_slots"] = {name: n + 1 for n, name in enumerate(names)}
    for rows in (snap["active"], snap["backlog"]["rows"], snap["delivered"]):
        for n, row in enumerate(rows):
            row.update(project=names[n], identity={"project": names[n], "kind": "work",
                                                   "idea_id": f"IDEA-{n}", "spec_id": f"SPEC-{n:04d}"})
    away = {name: told(ITEMS, slot=n) for n, name in enumerate(names)}
    got = line_page(snap, tmp_path, monkeypatch, [lined(away)],
                    """await sleep(1500);
                       var paint = function (n) { return getComputedStyle(n).backgroundColor; };
                       out.line = all("#h-away .aw-pj").map(function (n) {
                         return [n.textContent, n.className, paint(n)]; });
                       out.tags = all(".pj").filter(function (n) { return !n.closest("#h-away"); }).map(function (n) {
                         return [n.textContent, n.className, paint(n)]; });""", size=(1920, 1080))
    tags = {name: (classes.split(), color) for name, classes, color in got["tags"]}
    assert [row[0] for row in got["line"]] == names and set(names) <= set(tags), got
    for n, (name, classes, color) in enumerate(got["line"]):
        assert classes == f"aw-pj pj-s{n + 1}" and f"pj-s{n + 1}" in tags[name][0], (name, got)
        assert color != "rgba(0, 0, 0, 0)" and color == tags[name][1], (name, got)
    assert len({color for _, _, color in got["line"]}) == 8, got


def test_a_line_name_without_a_slot_is_grey(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0978 AC2: `slot` absent, and `slot` null."""
    absent = told(ITEMS)
    del absent["slot"]
    got = line_page(header_snapshot, tmp_path, monkeypatch,
                    [lined({"Absent": absent, "Null": told(ITEMS, slot=None)})],
                    """var probe = document.body.appendChild(document.createElement("i"));
                       probe.style.background = "var(--grey)";
                       out.grey = getComputedStyle(probe).backgroundColor;
                       out.line = all("#h-away .aw-pj").map(function (n) {
                         return [n.textContent, n.className, getComputedStyle(n).backgroundColor]; });""")
    assert got["grey"] != "rgba(0, 0, 0, 0)", got
    assert got["line"] == [[name, "aw-pj pj-none", got["grey"]] for name in ("Absent", "Null")], got


def test_the_line_is_not_polled_while_another_page_is_on_show(header_snapshot, tmp_path, monkeypatch):
    """SPEC-0975 AC7."""
    writing = lined({"Meta-Tools": bare(ITEMS, "writing")})
    got = line_page(header_snapshot, tmp_path, monkeypatch, [writing],
                    """await go("#/ideas"); var n = reads().length; await sleep(20000); out.away = reads().length - n;
                       await go("#/"); await sleep(6000); out.back = reads().length - n; out.writes = writes().length;""")
    assert got == {"away": 0, "back": 1, "writes": 1}, got


@pytest.mark.parametrize("read_fails,status", [(True, 200), (False, 500)], ids=["read-fails", "write-refused"])
def test_the_line_reads_until_a_read_after_its_write_succeeds(header_snapshot, tmp_path, monkeypatch,
                                                              read_fails, status):
    """SPEC-0975 AC6, AC7: a failed read after the write is tried again in 5 s; a refused write is
    read all the same."""
    none = lined({"Plain": bare([ITEMS[3], ITEMS[1]])})
    got = line_page(header_snapshot, tmp_path, monkeypatch, [none, None, none] if read_fails else [none],
                    """await sleep(1500); out.before = says(); await sleep(20000); out.after = says();
                       out.reads = reads(); out.writes = writes();""", status=status)
    reads_ = got["reads"]
    assert got["after"] == ["now 3"] and got["writes"] == ["Plain:away"], got
    if read_fails:
        assert got["before"] == [""] and len(reads_) == 3 and 5000 <= reads_[2] - reads_[1] < 5600, got
    else:
        assert got["before"] == ["now 3"] and len(reads_) == 2, got


# ---- SPEC-1005: the picture popup -----------------------------------------------------------------

WIDE = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='2000' height='1200'%3E"
        "%3Crect width='2000' height='1200' fill='red'/%3E%3C/svg%3E")
POPUP = """(function () {
  var box = function (s) {
    var r = document.querySelector(s).getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, width: r.width, height: r.height };
  };
  var stage = document.querySelector(".picview-stage"), caption = document.querySelector(".picview-caption");
  var root = document.documentElement;
  return { view: root.clientWidth, page: root.scrollWidth, window: innerHeight,
    dialog: box(".picview"), stage: box(".picview-stage"), img: box(".picview-stage img"),
    fit: getComputedStyle(stage.firstChild).objectFit, caption: caption.textContent,
    captionHeight: caption.clientHeight, captionText: caption.scrollHeight,
    scroll: [stage.scrollLeft, stage.scrollTop], room: [stage.scrollWidth, stage.scrollHeight],
    buttons: Array.from(document.querySelectorAll(".picview-btn"), function (b) {
      var r = b.getBoundingClientRect();
      return { height: r.height, left: r.left, right: r.right, border: getComputedStyle(b).borderTopWidth };
    }) };
})()"""


def press(browser, key, code, text=""):
    for kind in ("keyDown" if text else "rawKeyDown", "keyUp"):
        browser.send("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": key,
                                                "windowsVirtualKeyCode": code, "text": text})


@pytest.mark.parametrize("width", [390, 1280])
def test_the_picture_popup_fits_and_returns_to_the_same_place(header_snapshot, tmp_path, width):
    binary = chromium()
    if not binary:
        pytest.skip("no headless Chromium on this box")
    out = tmp_path / "popup.html"
    out.write_text(page(header_snapshot, ""), encoding="utf-8")
    gone = "!document.querySelector('.picview') && history.state === null"
    with Browser(binary, tmp_path / "profile", out.as_uri(), size=(width, 800)) as b:
        b.wait("!!window.nwPicView && !!document.querySelector('#h-body *')")
        # over the home page, whose `body.home button` rules the popup's buttons outrank
        caption = "a long caption " * 200
        b.evaluate(f"""window.nwPicView.open(document, [{{ url: "{WIDE}", caption: "{caption}",
            role: "evidence" }}, {{ url: "{WIDE}" }}], 0, null)""")
        b.wait("document.querySelector('.picview-stage img').naturalWidth === 2000")
        fit = b.evaluate(POPUP)
        assert fit["page"] <= fit["view"] == width
        assert fit["dialog"]["width"] >= width - 20
        assert fit["fit"] == "contain" and fit["img"] == fit["stage"]
        assert fit["stage"]["width"] >= width - 24 and fit["stage"]["height"] >= 300
        assert fit["caption"].endswith(" · evidence")
        assert fit["captionHeight"] <= fit["window"] / 4 + 1 < fit["captionText"]
        assert len(fit["buttons"]) == 3
        for button in fit["buttons"]:
            assert button["height"] >= 44 and button["border"] == "1px", button
            assert 0 <= button["left"] and button["right"] <= width, button

        colors = {}
        for theme in ("light", "dark"):
            colors[theme] = b.evaluate(
                f"document.documentElement.setAttribute('data-theme', '{theme}'),"
                "getComputedStyle(document.querySelector('.picview')).backgroundColor")
        assert colors == {"light": "rgb(255, 255, 255)", "dark": "rgb(24, 27, 33)"}

        middle = (fit["stage"]["left"] + fit["stage"]["width"] / 2,
                  fit["stage"]["top"] + fit["stage"]["height"] / 2)
        b.click(*middle)
        b.wait("document.querySelector('.picview').classList.contains('is-full')")
        full = b.evaluate(POPUP)
        assert (full["img"]["width"], full["img"]["height"]) == (2000, 1200)
        assert full["room"][0] >= 2000 and full["room"][1] >= 1200
        assert full["scroll"][0] > 0 and full["scroll"][1] > 0          # the tapped point is in view
        assert full["page"] <= full["view"]
        before = full["scroll"][0]
        press(b, "ArrowRight", 39)
        b.wait(f"document.querySelector('.picview-stage').scrollLeft > {before}")
        b.click(*middle)
        b.wait("!document.querySelector('.picview').classList.contains('is-full')")
        press(b, "ArrowRight", 39)
        b.wait("document.querySelector('.picview-count').textContent === 'Picture 2 of 2'")
        press(b, "Escape", 27)
        b.wait(gone)

        # a thumbnail of `strip` on a page that scrolls: a click, Enter, and every way back
        b.evaluate("""(function () {
          document.body.className = "";
          var tall = function () { var d = document.createElement("div"); d.style.height = "2000px"; return d; };
          var strip = window.nwPanels.strip(document, { key: "k", files: [{ sha256: "a".repeat(64), caption: "shot" }] });
          strip.id = "mine";
          document.body.append(tall(), strip, tall());
          strip.scrollIntoView({ block: "center" });
          window.thumb = strip.querySelector("a");
        })()""")
        at = b.evaluate("scrollY")
        link = b.evaluate("(function () { var r = thumb.getBoundingClientRect();"
                          " return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        tabs = len(b.send("Target.getTargets")["targetInfos"])
        back = "scrollY === %s && document.activeElement === thumb && history.scrollRestoration === 'auto'" % at
        for way in ("back", "Escape", "outside", "Close"):
            if way == "Escape":
                press(b, "Enter", 13, "\r")                 # the thumbnail has the focus
            else:
                b.click(*link)
            b.wait("!!document.querySelector('.picview[open]')")
            assert b.evaluate("scrollY") == at
            b.wheel(width / 2, 400)
            if way == "back":
                b.evaluate("history.back()")
            elif way == "Escape":
                press(b, "Escape", 27)
            elif way == "outside":
                b.click(1, 1)                               # the backdrop
            else:
                b.evaluate("document.querySelector('.picview-close').click()")
            b.wait(gone)
            b.wait(back)
        assert len(b.send("Target.getTargets")["targetInfos"]) == tabs
