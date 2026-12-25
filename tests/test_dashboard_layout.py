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

import pytest

from fixtures.dashboard_data import DRILL, seed_drill, seed_flow
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import snapshot as SN
from waits import WAIT_S

pytestmark = pytest.mark.fast

STATIC = Path(__file__).resolve().parent.parent / "src/nightwright/agentic/dashboard/static"
SCRIPTS = ("flow.js", "lanes.js", "runpage.js", "runpanels.js", "runitems.js", "home.js", "app.js")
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
    roadmap: box('.status a[href="#/roadmap"]'), updated: box("#updated") };
  $("live").focus();
  got.focused = { updated: box("#updated"), top: box("#topbar"),
                  scroll: document.documentElement.scrollWidth };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify(got);
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def page(snapshot, measure_js=MEASURE, stored=None, drill=None):
    """index.html with its stylesheet and scripts inlined, and `snapshot` behind `fetch`.
    `stored` is the theme in `localStorage` before theme.js runs; `drill` answers a campaign."""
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


def measure(document, width, scheme=None):
    binary = chromium()
    if not binary:
        pytest.skip("no headless Chromium on this box")
    profile = document.parent / f"profile-{document.stem}-{width}"
    dom = subprocess.run(
        [binary, "--headless", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
         f"--user-data-dir={profile}", f"--window-size={width},900",
         "--virtual-time-budget=5000", "--dump-dom", document.as_uri()],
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
  out.textContent = JSON.stringify({ tall: d.scrollHeight - window.innerHeight, wide: d.scrollWidth - window.innerWidth,
    inner: main.scrollHeight - main.clientHeight, cut: cut, small: small, cards: all(".it").length,
    more: all(".more").length });
  if (window.parent !== window) window.parent.postMessage(out.textContent, "*");
}, 500);
"""


def crowded(base, n, needs, queued):
    """`base` with `n` running items, `needs` escalations, `queued` rows and as many delivered."""
    row = dict((base["active"] or [{}])[0])
    snap = json.loads(json.dumps(base))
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


@pytest.mark.parametrize("width,height", [(1280, 680), (1440, 900), (1920, 1080), (390, 844)])
def test_home_fits_one_screen_and_stacks_on_a_phone(header_snapshot, tmp_path, width, height):
    """SPEC-0661 AC1 / AC3."""
    for n, needs, queued, trouble in ((0, 0, 0, False), (1, 0, 0, False), (4, 2, 15, False),
                                      (8, 1, 0, True), (12, 3, 15, True), (20, 3, 15, False)):
        snap = crowded(header_snapshot, n, needs, queued)
        if trouble:                                             # a dead runner and a red main
            snap["health"]["runner"] = {"lease": {"held": False}, "last_heartbeat_at": None}
            snap["main"] = {"red": [{"project": "P", "opened_at": snap["generated_at"]}]}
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
        if width > 820:
            assert got["tall"] <= 0 and got["inner"] <= 0, what
            assert got["cards"] + got["more"] >= min(n, 1), what
        else:
            assert got["cards"] == n and not got["small"], what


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


@pytest.fixture(scope="module")
def header_snapshot(tmp_path_factory):
    snapshot = SN.build(seed_flow(tmp_path_factory.mktemp("header") / "data")["cfg"])
    snapshot.update(needs_you=[], conductor_handling=[], waiting=[])
    return snapshot


def header(snapshot, tmp_path, width, stored=None, long_reason=False, drill=None):
    """The header's measures, with the runner and conductor up (the one-line "all good") or a
    health reason with everything amber in it. Under 500 px the page is measured in a frame that
    wide, as a headless window may not get so narrow; `drill` opens that campaign."""
    runner = {"lease": {"held": True, "stale": long_reason}, "draining": long_reason,
              "runner_code": {"stale": long_reason}}
    doc = {**snapshot, "inbox": {}, "health": {"runner": runner, "conductor": {"pid": 1}}}
    if long_reason:
        doc["inbox"] = {"escalations": {"error": "unreadable"}, "parks": [{}, {}, {}]}
        doc["health"]["stewards"] = {"error": "unreadable"}
    out = tmp_path / "header.html"
    out.write_text(page(doc, HEADER_MEASURE, stored, drill), encoding="utf-8")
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
        assert got["reason"].startswith("runner down, 3 need you, draining, stale code, "), got["reason"]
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
    assert len(got["rounds"]) == 3 and min(got["rounds"] + got["ident"]) >= 44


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


def stepped_campaign(base):
    """`base` with three rounds: closing fails and gate triage asks for a fix (thin line,
    let-through), a review that Triage passes on with no waiver, and a newest one that merged
    after gate triage."""
    people = ["correctness", "adversarial_reviewer", "spec_fit"]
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
    for n in (1, 2, 3):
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
            visit("close", n, [], ok=n == 3)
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


@pytest.mark.parametrize("width", [1280, 390])
def test_the_drawing_keeps_its_texts_in_their_boxes_and_the_thin_label_clear(
        header_snapshot, campaign_doc, tmp_path, width):
    """SPEC-0649: at the drawing's least height."""
    doc = stepped_campaign(campaign_doc)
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
    assert first["regate"]["text"] == "final checks failed"
    assert newest["regate"]["text"] == "final checks failed, then merged"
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
  got.opened = [".run-mark", ".tc-bar"].map(function (s) {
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
    """SPEC-0650: side by side when wide; stacked on a phone, where the chart swipes, rows are tap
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
        assert 280 <= got["pane"]["height"] <= 360
    else:
        assert got["pane"]["top"] >= got["time"]["bottom"]
        assert got["chart"][1] > got["chart"][0] >= 1 and got["chart"][1] >= 900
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
    assert got["pane"] <= (360 if width == 1280 else 0.7 * 844 + 1), got
    assert len(got["controls"]["runs"]) >= 30, got
    for name, heights in got["controls"].items():
        assert heights, name
        if width == 390:
            assert min(heights) >= 44, (name, heights)

