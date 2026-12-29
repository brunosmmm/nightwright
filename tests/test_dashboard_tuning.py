"""SPEC-0974: the snapshot's `tuning` section, its three actions and the home page's lines."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from nightwright.agentic import tuning_store as TS
from nightwright.agentic.dashboard import snapshot as SN
from test_dashboard_answers import Srv
from tuning_world import CONFIG, cfg_for, record_use

pytestmark = pytest.mark.fast

STATIC = Path(SN.__file__).parent / "static"


@pytest.fixture
def world(tmp_path):
    cfg = cfg_for(tmp_path)
    record_use(cfg)
    rid, = TS.recompute(cfg)["records"]
    srv = Srv(cfg)
    yield cfg, srv, rid, tmp_path / "dotfiles.yaml"
    srv.close()


def do(srv, rid, form):
    st, plan = srv.post(f"/api/tuning/{rid}/plan", {"form": form})
    assert st == 200 and plan["summary"].lower().startswith(form), plan
    return srv.post(f"/api/tuning/{rid}/apply", {"form": form, "plan_token": plan["plan_token"]})


def test_the_snapshot_reads_the_store_and_writes_nothing(world):
    cfg, _srv, rid, real = world
    before = TS.path(cfg).read_bytes()
    section = SN.build(cfg)["tuning"]
    assert "tuning" in SN.TOP_KEYS and section["note"] is None
    assert [(line["id"], line["actions"]) for line in section["lines"]] == \
        [(rid, ["apply", "dismiss"])]
    assert TS.path(cfg).read_bytes() == before and real.read_text() == CONFIG


def test_apply_and_undo_from_the_dashboard(world):
    cfg, srv, rid, real = world
    st, body = do(srv, rid, "apply")
    assert st == 200 and body["summary"] == f"Applied {rid}", body
    assert "slots: 3    # two" in real.read_text()
    assert do(srv, rid, "undo")[0] == 200 and real.read_text() == CONFIG
    st, body = srv.post(f"/api/tuning/{rid}/plan", {"form": "undo"})
    assert st == 409 and "undone" in body["error"]


def test_dismiss_from_the_dashboard(world):
    cfg, srv, rid, real = world
    assert do(srv, rid, "dismiss")[0] == 200
    assert TS.load(cfg)["records"][rid]["status"] == "dismissed" and real.read_text() == CONFIG


@pytest.mark.parametrize("form", ["apply", "dismiss", "undo"])
def test_an_unauthenticated_or_unconfirmed_request_changes_nothing(world, form):
    cfg, srv, rid, real = world
    if form == "undo":
        TS.apply(cfg, rid, "me")
    before = (real.read_text(), TS.path(cfg).read_bytes())
    for kw in ({"csrf": False}, {"origin": False}):
        for step in ("plan", "apply"):
            st, _ = srv.post(f"/api/tuning/{rid}/{step}", {"form": form}, **kw)
            assert st == 403, (kw, step, st)
    st, _ = srv.post(f"/api/tuning/{rid}/apply", {"form": form})
    assert st == 400
    st, _ = srv.post(f"/api/tuning/{rid}/apply", {"form": form, "plan_token": "nonsense"})
    assert st >= 400
    assert (real.read_text(), TS.path(cfg).read_bytes()) == before


def test_bad_requests(world):
    _cfg, srv, rid, _real = world
    assert srv.post(f"/api/tuning/{rid}/plan", {"form": "auto"})[0] == 400
    assert srv.post(f"/api/tuning/{rid}/plan", {"form": "apply", "to": 9})[0] == 400
    assert srv.post("/api/tuning/tn-00000000/plan", {"form": "apply"})[0] == 409
    assert srv.req("GET", f"/api/tuning/{rid}/plan")[0] in (404, 405)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_home_page_draws_the_lines_inside_the_slot_area():
    js = (STATIC / "home.js").read_text()
    panel = js[js.index("    slots: function () {"):js.index("    gates: function () {")]
    assert "tuningLines()" in panel                       # inside the slots' own panel
    start = js.index("  function tuningLines() {")
    fn = js[start:js.index("  function pooled()", start)]
    lines = [{"id": "tn-1", "actions": ["apply", "dismiss"], "text": "ONE", "evidence": "EV"},
             {"id": "tn-2", "actions": ["undo"], "text": "TWO"},
             {"id": None, "actions": [], "text": "THREE"}]
    out = subprocess.run(["node", "-e", """
function list(x) { return x || []; }
function isErr(x) { return !!(x && x.error); }
function el(tag, cls, kids) { return {text: [].concat(kids || [])
  .map(function (k) { return k && k.text !== undefined ? k.text : k || ""; }).join(" ").trim()}; }
var clicks = [], calls = [];
function btn(cls, label, fn) { clicks.push(fn); return {text: "[" + label + "]"}; }
var h = {tune: function (id, form) { calls.push([id, form]); return Promise.resolve({ok: true}); },
         refetch: function () {}};
var view = {};
""" + fn + """
function draw(t) { view.snap = {tuning: t}; return tuningLines().map(function (n) { return n.text; }); }
var drawn = draw(%s);
clicks.forEach(function (c) { c(); });
console.log(JSON.stringify([drawn, calls, draw({lines: [], note: "NOTE"}), draw({error: "x"}),
                            draw({lines: [], note: null})]));
""" % json.dumps({"lines": lines, "note": None})],
        check=True, capture_output=True, text=True).stdout
    drawn, calls, note, error, nothing = json.loads(out)
    assert drawn == ["ONE EV [Apply] [Dismiss]", "TWO  [Undo]", "THREE"]
    assert calls == [["tn-1", "apply"], ["tn-1", "dismiss"], ["tn-2", "undo"]]
    assert (note, error, nothing) == (["NOTE"], [], [])
    app = (STATIC / "app.js").read_text()
    assert "tune: function (id, form) { return tuneSetting(id, form); }" in app
    assert '"/api/tuning/"' in app


def test_a_token_confirms_only_what_was_planned(world, monkeypatch):
    cfg, srv, rid, real = world
    _st, plan = srv.post(f"/api/tuning/{rid}/plan", {"form": "dismiss"})
    token = plan["plan_token"]
    st, _ = srv.post(f"/api/tuning/{rid}/apply", {"form": "apply", "plan_token": token})
    assert st >= 400 and real.read_text() == CONFIG
    _st, plan = srv.post(f"/api/tuning/{rid}/plan", {"form": "apply"})
    changed = CONFIG.replace("slots: 2", "slots: 5")
    real.write_text(changed)                              # the value changed meanwhile
    st, body = srv.post(f"/api/tuning/{rid}/apply",
                        {"form": "apply", "plan_token": plan["plan_token"]})
    assert st == 409 and "now 5, not 2" in body["error"] and real.read_text() == changed
    real.write_text(CONFIG)

    def refuse(*a):
        raise TS.Refused("changed just now")
    monkeypatch.setattr(TS, "apply", refuse)
    st, body = do(srv, rid, "apply")
    assert st == 409 and body["error"] == "changed just now"


def test_only_an_open_record_is_dismissed(world):
    cfg, _srv, rid, _real = world
    TS.apply(cfg, rid, "me")
    with pytest.raises(TS.Refused, match="applied, not open"):
        TS.dismiss(cfg, rid, "me")
