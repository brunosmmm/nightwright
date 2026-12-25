"""SPEC-0640: the home page's In flight rows as a browser lays them out, narrow and wide. The
page's own files are inlined into one document with `fetch` answering a snapshot, and measured in
a headless Chromium; skipped where none is installed. SPEC-0646: the header and its theme picker."""
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from fixtures.dashboard_data import seed_flow
from nightwright.agentic.dashboard import snapshot as SN
from waits import WAIT_S

pytestmark = pytest.mark.fast

STATIC = Path(__file__).resolve().parent.parent / "src/nightwright/agentic/dashboard/static"
SCRIPTS = ("flow.js", "lanes.js", "app.js")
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
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, height: r.height };
  };
  var out = document.body.appendChild(document.createElement("pre"));
  out.id = "layout";
  out.textContent = JSON.stringify({
    view: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth,
    background: getComputedStyle(document.body).backgroundColor,
    theme: document.getElementById("theme").value,
    reason: document.getElementById("reason").textContent,
    top: box("#topbar"), status: box(".status"), select: box("#theme"), updated: box("#updated"),
    live: box("#live"), link: box(".navlink") });
}, 500);
"""


def page(snapshot, measure_js=MEASURE, stored=None):
    """index.html with its stylesheet and scripts inlined, and `snapshot` behind `fetch`.
    `stored` is the theme in `localStorage` before theme.js runs."""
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
    stub = ("window.TextDecoder = undefined;"          # no live stream, polling only
            f"window.fetch = async function () {{ return new Response({data}, "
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


def test_narrow_rows_stack_and_nothing_scrolls_sideways(document):
    got = measure(document, 390)
    if got["view"] > 390:
        pytest.skip("this Chromium has a wider minimum window")
    assert got["scroll"] <= got["view"]
    assert got["facts"]["top"] >= got["main"]["bottom"] - 1          # facts under the track
    for item in ("spec", "current", "end"):
        assert got[item]["width"] >= got["track"]["width"] - 1, item  # each its own line
    assert len({c["top"] for c in got["chips"]}) > 1                  # chips wrap
    assert all(c["right"] <= got["view"] for c in got["chips"])


def test_wide_rows_have_the_facts_beside_the_track(document):
    got = measure(document, 1500)
    assert got["scroll"] <= got["view"]
    assert got["facts"]["left"] >= got["main"]["right"] - 1
    assert got["current"]["width"] < got["track"]["width"] / 2
    assert got["spec"]["left"] < got["current"]["left"] < got["end"]["left"]


@pytest.fixture(scope="module")
def header_snapshot(tmp_path_factory):
    snapshot = SN.build(seed_flow(tmp_path_factory.mktemp("header") / "data")["cfg"])
    snapshot.update(needs_you=[], conductor_handling=[], waiting=[])
    return snapshot


def header(snapshot, tmp_path, width, stored=None, long_reason=False):
    """The header's measures, with the runner and conductor up (the one-line "all good") or a
    health reason with everything amber in it."""
    runner = {"lease": {"held": True, "stale": long_reason}, "draining": long_reason,
              "runner_code": {"stale": long_reason}}
    doc = {**snapshot, "inbox": {}, "health": {"runner": runner, "conductor": {"pid": 1}}}
    if long_reason:
        doc["inbox"] = {"escalations": {"error": "unreadable"}, "parks": [{}, {}, {}]}
        doc["health"]["stewards"] = {"error": "unreadable"}
    out = tmp_path / "header.html"
    out.write_text(page(doc, HEADER_MEASURE, stored), encoding="utf-8")
    return measure(out, width)


@pytest.mark.parametrize("stored,background", [("dark", "rgb(15, 17, 21)"),
                                               ("light", "rgb(244, 245, 247)")])
def test_a_stored_theme_colours_the_page(header_snapshot, tmp_path, stored, background):
    got = header(header_snapshot, tmp_path, 1280, stored)
    assert (got["background"], got["theme"]) == (background, stored)


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("long_reason", [False, True])
def test_the_header_holds_the_picker_and_groups_the_pill_with_the_link(
        header_snapshot, tmp_path, width, long_reason):
    got = header(header_snapshot, tmp_path, width, long_reason=long_reason)
    if got["view"] > width:
        pytest.skip("this Chromium has a wider minimum window")
    assert got["theme"] == "auto"
    assert got["scroll"] <= got["view"]
    assert got["select"]["height"] >= 44
    assert got["select"]["right"] >= got["status"]["right"] - 1          # at the right end
    assert got["updated"]["right"] <= got["select"]["left"]              # the same line
    assert got["updated"]["top"] < got["select"]["bottom"]
    assert got["updated"]["bottom"] > got["select"]["top"]
    assert got["link"]["right"] >= got["status"]["right"] - 1
    assert 0 <= got["link"]["left"] - got["live"]["right"] <= 10         # the status gap
    if long_reason:
        assert got["reason"].startswith("stale lease, draining, stale code, "), got["reason"]
        assert "in error" in got["reason"]
    else:
        assert got["reason"] == "all good"
        assert got["top"]["height"] <= 100
