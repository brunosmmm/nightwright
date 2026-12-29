"""SPEC-0887: the dashboard says that low temporary space stops new work."""
import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from nightwright.agentic import events as E
from nightwright.agentic import store as S
from nightwright.agentic import tmp_space as TS
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast

STATIC = Path(SN.__file__).parent / "static"
NEEDS_NODE = pytest.mark.skipif(not shutil.which("node"), reason="needs node")
LIMITS = {"tmp_min_free_mb": 512, "tmp_min_free_inodes_pct": 10}
PRESSURE = {"path": "/tmp", "free_mb": 502, "free_inodes": 9, "free_inodes_pct": 90.0,
            "thresholds": LIMITS}
TEMP = {**PRESSURE, "free": "502 MB free", "removed": {"count": 3, "mb": 120},
        "largest": [{"path": f"/tmp/d{i}", "mb": 1331 if not i else 230, "who": f"who{i}"}
                    for i in range(6)]}


@pytest.mark.parametrize("free_mb,pct,words", [
    (502, 90.0, "502 MB free"), (900, 9.4, "9% of inodes free"), (502, 9.0, "502 MB free"),
    (900, None, "900 MB free")])
def test_the_free_words_name_inodes_only_when_only_they_are_short(free_mb, pct, words):
    assert E.temp_why({**PRESSURE, "free_mb": free_mb, "free_inodes_pct": pct}) == words


@pytest.mark.parametrize("age_s,path,kept", [(30, "/tmp", True), (601, "/tmp", False),
                                             (30, "/elsewhere", False)])
def test_health_temp_takes_the_folders_from_a_fresh_note(tmp_path, monkeypatch, age_s, path,
                                                         kept):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(E, "temp_pressure", lambda cfg: None)
    assert SN._temp(cfg) is None
    monkeypatch.setattr(E, "temp_pressure", lambda cfg: dict(PRESSURE))
    assert SN._temp(cfg) == {**PRESSURE, "free": "502 MB free", "largest": [], "removed": None}
    at = dt.datetime.now().astimezone() - dt.timedelta(seconds=age_s)
    rows = [{"path": "/tmp/x", "mb": 1, "owner": "unknown", "who": "owner not known"}]
    TS.note_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    TS.note_path(cfg).write_text(json.dumps({"at": S.now_iso(at), "path": path, "largest": rows,
                                             "removed": {"count": 1, "mb": 2}}))
    got = SN._temp(cfg)
    assert got["largest"] == (rows if kept else [])
    assert got["removed"] == ({"count": 1, "mb": 2} if kept else None)


def node(script):
    return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                     text=True).stdout)


def snap(temp, **health):
    lease = {"held": True, "stale": False}
    return {"health": {"runner": {"lease": lease, "ran": True}, "temp": temp, **health}}


@NEEDS_NODE
@pytest.mark.parametrize("free", ["502 MB free", "9% of inodes free"])
def test_the_top_line_and_the_shared_header_say_why(free):
    words = f"not starting new work: temporary space is low ({free})"
    down = {"lease": {"held": False}, "ran": True}
    snaps = [snap({**TEMP, "free": free}), snap(None),
             snap({**TEMP, "free": free}, runner=down), snap({"error": "OSError: x"})]
    out = node(f"""
var home = require({json.dumps(str(STATIC / "home.js"))});
var app = require({json.dumps(str(STATIC / "app.js"))});
console.log(JSON.stringify({json.dumps(snaps)}.map(function (s) {{
  var t = home.troubleModel(s, "ok", 0), a = app.assess(s, "ok");
  return [t.dot, t.msg, a.level, a.reason];
}})));""")
    assert out[0] == ["w", words, "amber", words]
    assert out[1] == ["ok", "all good", "green", "all good"]
    assert out[2][0] == "r" and words in out[2][1]
    assert out[2][2] == "red" and words in out[2][3]
    assert "temporary" not in out[3][1] + out[3][3] and "section in error" in out[3][1]


@NEEDS_NODE
def test_the_runner_card_lists_the_folders_and_what_nw_removed():
    js = (STATIC / "home.js").read_text()
    start = js.index("    runner: function () {")
    body = js[start:js.index("\n    /* SPEC-0846", start)].strip().rstrip(",")
    head = js[js.index("function tempOf("):js.index("function errorList(")]
    snaps = [snap(TEMP), snap(None), snap({**TEMP, "removed": None, "largest": []})]
    out = node("""
function list(x) { return x || []; }
function isErr(x) { return !!(x && x.error); }
var WORDS = {temp: ""};
function el(tag, cls, kids) { return [].concat(kids || []).join(""); }
function h3(x) { return x || ""; }
var h4 = h3, btn = el, add = el, aged = el, dur = String, spelled = null, env = {};
function kv() { return ""; }
function foot() { return ""; }
function configRows() { return []; }
function develops() { return false; }
function nwUpdating() { return false; }
function num(x) { return x === undefined ? null : x; }
function stoppedStewards() { return []; }
var UPDATING = "", PHONE = "phone", view;
function runnerInfo() { return {health: view.snap.health, runner: view.snap.health.runner, beat: 1}; }
""" + head + "var cards = {" + body + "};\n" + f"""
console.log(JSON.stringify({json.dumps(snaps)}.map(function (s) {{
  var views = [false, true].map(function (dead) {{
    view = {{snap: s, trouble: {{dead: dead}}}};
    return cards.runner().filter(Boolean);
  }});
  return views;
}})));""")
    want = ["Temporary space is low in /tmp", "d0 \u2014 1.3 GB \u2014 who0",
            *[f"d{i} \u2014 230 MB \u2014 who{i}" for i in range(1, 5)],
            "nw removed 3 of its own folders (120 MB)"]
    for card in out[0]:                                     # a live and a stopped runner
        assert [line for line in card if line in want] == want
        assert not any("d5" in line for line in card)       # five at most
    assert not any("emporary" in line for card in out[1] for line in card)
    for card in out[2]:
        assert want[0] in card and not any("nw removed" in line for line in card)


def test_the_cause_has_words_on_the_dashboard():
    assert 'temp_space: "for temporary space"' in (STATIC / "worknames.js").read_text()
