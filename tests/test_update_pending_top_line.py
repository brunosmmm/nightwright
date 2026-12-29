"""SPEC-0971: a pending restart onto new code reads `update pending` in the dashboard's top
lines, and the runner card shows the server's one sentence about it."""
import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fixtures.dashboard_data import seed
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast

STATIC = Path(SN.__file__).parent / "static"
NEEDS_NODE = pytest.mark.skipif(not shutil.which("node"), reason="needs node")
NOW = dt.datetime(2026, 11, 3, 13, 30).astimezone()


def at(hour, minute):
    return NOW.replace(hour=hour, minute=minute).isoformat()


# ---- server -------------------------------------------------------------------------------

@pytest.fixture
def cfg(tmp_path):
    cfg = seed(tmp_path)["cfg"]
    ideas = tmp_path / "data" / "ideas.org"
    ideas.write_text("".join(f"* IDEA work {n}\n:PROPERTIES:\n:ID: IDEA-{n}\n:END:\n"
                             for n in (12, 5)))
    cfg["org_files"] = [str(ideas)]
    for cid, extra in (("WORK", {"spec_id": "SPEC-0034", "idea": {"id": "IDEA-12"}}),
                       ("BARE", {"spec_id": None, "kind": "idea", "idea": {"id": "IDEA-5"}}),
                       ("MERGE", {"spec_id": None, "kind": "merge",
                                  "merge_branch": "feat-x"})):
        S.create_campaign(cfg, {"id": cid, "kind": "implement", "project": "Meta-Tools",
                                "state": "IMPLEMENTING", "created_at": at(9, 0), **extra})
    return cfg


def section(cfg, monkeypatch, draining=None, runner_code=None):
    """The `runner` section of a built document over this lease."""
    lease = {"held": True, "pid": 42, "host": "h", "stale": False, "draining": draining}
    payload = {"lease": lease, "runner_code": runner_code}
    monkeypatch.setattr(Q, "dashboard_payload", lambda *a, **k: payload)
    return SN.build(cfg, now=NOW)["health"]["runner"]


def drain(*rows, until=None, **more):
    return {"reason": "code_changed", "blockers": list(rows), "until": until, **more}


def close(cid="WORK", until=None):
    return {"campaign": cid, "kind": "close", "until": until}


@pytest.mark.parametrize("draining,runner_code", [
    (None, None), (None, {"stale": False}), ({"reason": "stop"}, {"stale": False})])
def test_no_update_without_a_code_change_drain_or_stale_code(cfg, monkeypatch, draining,
                                                             runner_code):
    assert section(cfg, monkeypatch, draining, runner_code)["update"] is None


@pytest.mark.parametrize("draining", [None, {"reason": "stop", "until": at(13, 0)}])
def test_stale_code_with_no_drain_for_new_code_has_not_begun_and_is_not_late(cfg, monkeypatch,
                                                                             draining):
    assert section(cfg, monkeypatch, draining, {"stale": True})["update"] == {
        "late": False, "line": "Update pending: the restart has not begun; time unknown."}


@pytest.mark.parametrize("until,late,when", [
    (at(14, 5), False, "expected 14:05"),
    (at(13, 5), True, "late, was expected 13:05"),
    (NOW.isoformat(), True, "late, was expected 13:30"),       # "not after now"
    (None, False, "time unknown"),
    (NOW.replace(hour=14, minute=5).astimezone(dt.timezone.utc).isoformat(), False,
     "expected 14:05")])                                        # shown in server-local time
def test_a_close_is_expected_late_or_unknown(cfg, monkeypatch, until, late, when):
    got = section(cfg, monkeypatch, drain(close(until=until), until=until))["update"]
    assert got == {"late": late,
                   "line": f"Update pending: waits for the close of IDEA-012 / SPEC-0034; {when}."}


def test_a_row_without_an_end_makes_the_time_unknown_unless_late(cfg, monkeypatch):
    rows = [close(until=at(14, 5)), {"campaign": "BARE", "kind": "implement"}]
    names = "the close of IDEA-012 / SPEC-0034, the implement of IDEA-005 / no spec yet"
    got = section(cfg, monkeypatch, drain(*rows, until=at(14, 5)))["update"]
    assert got == {"late": False, "line": f"Update pending: waits for {names}; time unknown."}
    got = section(cfg, monkeypatch, drain(*rows, until=at(13, 5)))["update"]
    assert got == {"late": True,
                   "line": f"Update pending: waits for {names}; late, was expected 13:05."}


def test_at_most_two_rows_are_named_and_kinds_use_the_restart_words(cfg, monkeypatch):
    rows = [{"campaign": "WORK", "kind": "write_spec"}, {"campaign": "MERGE", "kind": "resolve"},
            {"campaign": "BARE", "kind": "gate"}, {"campaign": "BARE", "kind": "gate"}]
    line = section(cfg, monkeypatch, drain(*rows))["update"]["line"]
    merge = Q.campaign_label(S.read_state(cfg, "MERGE"))
    assert line == ("Update pending: waits for the spec writer of IDEA-012 / SPEC-0034, "
                    f"the conflict resolve of {merge} and 2 more; time unknown.")
    third = section(cfg, monkeypatch, drain(*rows[:3]))["update"]["line"]
    assert " and 1 more; " in third
    assert "more" not in section(cfg, monkeypatch, drain(*rows[:2]))["update"]["line"]


@pytest.mark.parametrize("row,name", [
    ({"campaign": "Meta-Tools", "kind": "sentinel"}, "the sentinel run of Meta-Tools"),
    ({"campaign": "Meta-Tools (perf)", "kind": "cadence"},
     "the cadence run of Meta-Tools (perf)")])
def test_a_sentinel_or_cadence_row_is_named_by_what_it_carries(cfg, monkeypatch, row, name):
    line = section(cfg, monkeypatch, drain(row))["update"]["line"]
    assert line == f"Update pending: waits for {name}; time unknown."


def test_the_rows_are_the_blockers_else_what_the_drain_waits_on(cfg, monkeypatch):
    waiting = [{"campaign": "BARE", "kind": "implement"}]
    got = section(cfg, monkeypatch, drain(waiting_on=waiting))["update"]
    assert "the implement of IDEA-005 / no spec yet;" in got["line"]
    got = section(cfg, monkeypatch, drain(close(), waiting_on=waiting))["update"]
    assert "the close of IDEA-012" in got["line"] and "implement" not in got["line"]
    got = section(cfg, monkeypatch, drain(waiting_on=[]), {"stale": True})["update"]
    assert got == {"late": False,
                   "line": "Update pending: waits for nothing in flight; time unknown."}


# ---- browser ------------------------------------------------------------------------------

def node(script):
    return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                     text=True).stdout)


def snap(dev=True, draining=None, stale=False, update=None, lease=None, **more):
    runner = {"lease": lease or {"held": True, "stale": False}, "ran": True,
              "draining": draining, "runner_code": {"stale": stale}, "update": update}
    health = {"runner": runner, **more.pop("health", {})}
    if dev:
        health["develops_nw"] = True
    return {"health": health, **more}


def tops(snaps):
    """`[home dot, home words, header level, header words]` of each snapshot."""
    return node(f"""
var home = require({json.dumps(str(STATIC / "home.js"))});
var app = require({json.dumps(str(STATIC / "app.js"))});
console.log(JSON.stringify({json.dumps(snaps)}.map(function (s) {{
  var t = home.troubleModel(s, "ok"), a = app.assess(s, "ok");
  return [t.dot, t.msg, a.level, a.reason];
}})));""")


CODE = {"reason": "code_changed"}
CALM = ["g", "update pending", "grey", "update pending"]
LATE = ["w", "update pending", "amber", "update pending"]


@NEEDS_NODE
def test_a_pending_update_alone_is_grey_and_amber_only_when_late():
    on_time = {"late": False, "line": "Update pending: waits for X; expected 14:05."}
    late = {"late": True, "line": "Update pending: waits for X; late, was expected 13:05."}
    assert tops([snap(draining=CODE, update=on_time), snap(stale=True, update=on_time),
                 snap(draining=CODE, stale=True), snap(stale=True),       # an older server
                 snap(draining=CODE, update=late), snap(draining=CODE, stale=True, update=late)]
                ) == [CALM, CALM, CALM, CALM, LATE, LATE]


@NEEDS_NODE
def test_another_cause_keeps_its_color_and_words_and_the_update_is_said_once():
    parked = {"conductor_handling": [{}, {}]}
    down = {"held": False}
    temp = {"health": {"temp": {"free": "502 MB free"}}}
    late = {"late": True, "line": "x"}
    out = tops([snap(draining=CODE, stale=True, **parked),
                snap(stale=True, draining={"reason": "stop"}),
                snap(stale=True, lease=down),
                snap(draining=CODE, lease=down, update=late),
                snap(stale=True, **temp)])
    for row, (dot, level, cause) in zip(out, [
            ("w", "amber", "2 parked"), ("w", "amber", "runner stopping, no new work"),
            ("r", "red", "runner down"), ("r", "red", "runner down"),
            ("w", "amber", "temporary space is low")]):
        assert (row[0], row[2]) == (dot, level), row
        for words in (row[1], row[3]):
            assert cause in words and words.count("update pending") == 1, row
            assert "stale code" not in words and "restarting" not in words, row
    # where `stale code` stood: after the drain words
    assert out[1][1] == out[1][3] == "runner stopping, no new work, update pending"


@NEEDS_NODE
def test_without_develops_nw_and_for_a_stop_drain_the_lines_are_as_before():
    updating = "nw is updating; new work starts shortly"
    stopping = "runner stopping, no new work"
    late = {"late": True, "line": "x"}
    assert tops([snap(dev=False, stale=True, update=late),
                 snap(dev=False, draining=CODE, stale=True, update=late),
                 snap(dev=False, draining={"reason": "stop"}),
                 snap(draining={"reason": "stop"})]) == [
        ["ok", "all good", "green", "all good"],
        ["ok", updating, "green", updating],
        ["w", stopping, "amber", stopping],
        ["w", stopping, "amber", stopping]]


SENTENCE = ("The runner is restarting on new nw code and takes no new work until then. "
            "Nothing to do.")
STOPPING = "It finishes the running work and stops. Start it again after that."


@NEEDS_NODE
def test_the_runner_card_shows_the_servers_line_in_place_of_the_restart_sentence():
    js = (STATIC / "home.js").read_text()
    start = js.index("    runner: function () {")
    body = js[start:js.index("\n    /* SPEC-0846", start)].strip().rstrip(",")
    line = "Update pending: waits for the close of IDEA-12 / SPEC-34; expected 14:05."
    update = {"late": False, "line": line}
    snaps = [snap(draining=CODE, update=update), snap(stale=True, update=update),
             snap(draining={"reason": "stop"}, stale=True, update=update),
             snap(draining=CODE),                                        # an older server
             snap(dev=False, draining=CODE, update=update),
             snap(dev=False, draining={"reason": "stop"}, update=update)]
    out = node(f"""
var home = require({json.dumps(str(STATIC / "home.js"))});
var develops = home.develops, nwUpdating = home.nwUpdating, UPDATING = home.UPDATING;
function list(x) {{ return x || []; }}
function isErr(x) {{ return !!(x && x.error); }}
function el(tag, cls, kids) {{ return [].concat(kids || []).join(""); }}
function h3(x) {{ return x || ""; }}
var h4 = h3, btn = el, add = el, aged = el, dur = String, spelled = null, env = {{}};
function kv() {{ return ""; }}
function foot() {{ return ""; }}
function configRows() {{ return []; }}
function tempLines() {{ return []; }}
function num(x) {{ return x === undefined ? null : x; }}
function stoppedStewards() {{ return []; }}
var PHONE = "phone", view;
function runnerInfo() {{ return {{health: view.snap.health, runner: view.snap.health.runner, beat: 1}}; }}
var cards = {{{body}}};
console.log(JSON.stringify({json.dumps(snaps)}.map(function (s) {{
  return [false, true].map(function (dead) {{
    view = {{snap: s, trouble: {{dead: dead}}}};
    return cards.runner().filter(Boolean);
  }});
}})));""")
    for i, (shown, sentence, stopping) in enumerate([
            (1, 0, 0), (1, 0, 0), (1, 0, 1), (0, 1, 0), (0, 0, 0), (0, 0, 1)]):
        for card in out[i]:                                  # a live and a stopped runner
            assert (card.count(line), card.count(SENTENCE), card.count(STOPPING)) == \
                (shown, sentence, stopping), (i, card)
