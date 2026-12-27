"""SPEC-0692: the names and color slots the dashboard documents carry."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from identity_fixtures import Store
from nightwright import identity as I
from nightwright import worknames
from nightwright.agentic import queue as Q
from nightwright.agentic.dashboard import campaign as CA
from nightwright.agentic.dashboard import identity_doc as ID

pytestmark = pytest.mark.fast

STATIC = Path(__file__).resolve().parents[1] / "src/nightwright/agentic/dashboard/static"
FOUR = ("project", "kind", "idea_id", "spec_id")
#: SPEC-0729's keys for work with no epic and no wait
UNLINKED = {"epic": "not recorded", "epic_project": "not recorded", "waits": "not recorded",
            "conflicts": []}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path)
    board = s.board / "docs" / "specs"
    s.idea("IDEA-001", spec="SPEC-1001")
    s.idea("IDEA-002", spec="BOARDWRIGHT-0002", project="boardwright")
    s.idea("IDEA-003", project="comfort-assistant")
    s.spec("SPEC-1001", source_idea="IDEA-001")
    s.spec("SPEC-1002")
    s.spec("BOARDWRIGHT-0002", where=board, source_idea="IDEA-002")
    s.campaign("IDEA-001-20261220-aaaa", state="IMPLEMENTING", project="Meta-Tools", spec_id="SPEC-1001",
               idea={"id": "IDEA-001"})
    s.campaign("q-1", project="comfort-assistant", idea={"id": "IDEA-003"})
    s.campaign("fix-1", project="Meta-Tools", kind="fixforward")
    s.campaign("merge-1", project="Meta-Tools", kind="merge")
    return s


def row(cid, **more):
    return {"campaign": cid, **more}


BLOCKED = ["waiting on BOARDWRIGHT-0002 (accepted)", "waiting on IDEA-001-20261220-aaaa (after: campaign IDEA-001-20261220-aaaa is X)",
           "spec status is draft"]


def doc():
    # SPEC-1002 is in `waiting_on` only: no sentence names it
    queued = row("q-1", project="comfort-assistant", waiting_on=["SPEC-1002", "BOARDWRIGHT-0002"],
                 blocked_by=BLOCKED)
    return {"active": [row("IDEA-001-20261220-aaaa", project="Meta-Tools", spec_id="SPEC-1001")],
            "needs_you": [row("fix-1", project="Meta-Tools")],
            "conductor_handling": [row("merge-1", project="Meta-Tools")],
            "waiting": [row("IDEA-001-20261220-aaaa", project="Meta-Tools")],
            "delivered": [row("far-1", project="elsewhere", host="box", spec_id="SPEC-9")],
            "backlog": {"count": 1, "top": [queued], "rows": [queued]},
            "recent_events": [{"type": "merged", "campaign": "IDEA-001-20261220-aaaa"}, {"type": "lease_stale"}],
            "inbox": {"escalations": [{"id": "ESC-1", "campaign": "IDEA-001-20261220-aaaa"}],
                      "parks": [row("fix-1", project="Meta-Tools")],
                      "auto_applied": [{"id": "ESC-2", "campaign": "merge-1"}]},
            "spec_reviews": [{"spec_id": "SPEC-1001"}],
            "main": {"red": [{"project": "RatosBar", "fix_campaign": None}]}}


def test_rows_refs_and_slots(store):
    out = ID.annotate(store.cfg, doc())
    links = I.link_map(store.cfg)
    run = out["active"][0]["identity"]
    assert run == {**{k: I.names_of_campaign(links, {
        "project": "Meta-Tools", "spec_id": "SPEC-1001", "idea": {"id": "IDEA-001"}})[k] for k in FOUR},
        **UNLINKED}
    assert run["idea_id"] == "IDEA-001" and run["spec_id"] == "SPEC-1001"
    assert out["needs_you"][0]["identity"]["kind"] == "repair"
    assert out["conductor_handling"][0]["identity"]["kind"] == "merge"
    assert out["delivered"][0]["identity"] == {"project": "elsewhere", "kind": "work",
                                               "idea_id": None, "spec_id": "SPEC-9", **UNLINKED}
    assert out["inbox"]["escalations"][0]["identity"] == run
    assert out["recent_events"][0]["identity"] == run and "identity" not in out["recent_events"][1]
    assert out["waiting"][0]["identity"] == run and "identity" not in out["main"]["red"][0]
    assert out["inbox"]["parks"][0]["identity"]["kind"] == "repair"
    assert out["inbox"]["auto_applied"][0]["identity"]["kind"] == "merge"
    assert ID.annotate(store.cfg, {"waiting": {"error": "boom"}})["waiting"] == {"error": "boom"}
    queued = out["backlog"]["rows"][0]["identity"]
    assert out["backlog"]["top"][0]["identity"] == queued
    assert queued["idea_id"] == "IDEA-003" and queued["spec_id"] == "none"
    want = list(dict.fromkeys(["SPEC-1002", "BOARDWRIGHT-0002", *Q.waiting_on_ids(BLOCKED)]))
    assert list(queued["refs"]) == want == ["SPEC-1002", "BOARDWRIGHT-0002", "IDEA-001-20261220-aaaa"]
    assert queued["refs"]["BOARDWRIGHT-0002"] == {
        "project": "boardwright", "kind": "work", "idea_id": "IDEA-002", "spec_id": "BOARDWRIGHT-0002"}
    assert queued["refs"]["IDEA-001-20261220-aaaa"]["spec_id"] == "SPEC-1001"
    slots = out["project_slots"]
    assert {"Meta-Tools", "boardwright", "comfort-assistant", "elsewhere", "RatosBar"} == set(slots)
    stored = json.loads((Path(store.cfg["data_dir"]) / "project-colors.json").read_text())["slots"]
    assert slots == {p: stored[p] for p in slots} and set(slots.values()) <= set(range(1, 9))


def test_additive_only(store):
    plain, out = doc(), ID.annotate(store.cfg, doc())

    def strip(v):
        if isinstance(v, dict):
            return {k: strip(x) for k, x in v.items() if k not in ("identity", "project_slots")}
        return [strip(x) for x in v] if isinstance(v, list) else v
    assert strip(out) == plain


@pytest.mark.parametrize("copies,project,idea", [
    (1, "Meta-Tools", "IDEA-001"), (2, "not recorded", "not recorded"), (0, "not recorded", "not recorded")])
def test_a_spec_review_takes_the_one_project_that_holds_its_id(store, copies, project, idea):
    sid = "SPEC-1001" if copies else "SPEC-7777"
    links = I.link_map(store.cfg)
    if copies == 2:
        links["specs"][f"boardwright\t{sid}"] = links["specs"][f"Meta-Tools\t{sid}"]
    got = ID.annotate(store.cfg, {"spec_reviews": [{"spec_id": sid}]})["spec_reviews"][0]["identity"]
    assert (got["project"], got["idea_id"], got["spec_id"]) == (project, idea, sid)


def test_unknown_projects_get_no_slot(store):
    out = ID.annotate(store.cfg, {"spec_reviews": [{"spec_id": "SPEC-7777"}],
                                  "delivered": [row("a", host="box", project=p)
                                                for p in ("", "none", "?", "not recorded")]})
    assert out["project_slots"] == {}
    path = Path(store.cfg["data_dir"]) / "project-colors.json"
    stored = json.loads(path.read_text())["slots"] if path.exists() else {}
    assert not {"", "none", "?", "not recorded"} & set(stored)


def test_a_failing_link_map_leaves_identity_out_with_one_warning(store, monkeypatch, caplog):
    monkeypatch.setattr(I, "link_map", lambda cfg: {"specs": {}, "ideas": {}, "unreadable": True})
    out = ID.annotate(store.cfg, doc())
    assert "identity" not in out["active"][0] and out["active"] == doc()["active"]
    assert "Meta-Tools" in out["project_slots"]
    assert len([r for r in caplog.records if r.name == ID.__name__]) == 1


def test_a_damaged_colors_file_fails_nothing(store):
    path = Path(store.cfg["data_dir"]) / "project-colors.json"
    path.write_text("{")
    out = ID.annotate(store.cfg, doc())
    assert out["active"][0]["identity"] and out["project_slots"]["Meta-Tools"]
    assert path.read_text() == "{"


def test_the_campaign_document_names_its_state(store):
    out = CA.build(store.cfg, "IDEA-001-20261220-aaaa")
    assert out["state"]["identity"] == {"project": "Meta-Tools", "kind": "work",
                                        "idea_id": "IDEA-001", "spec_id": "SPEC-1001", **UNLINKED}
    assert out["project_slots"]["Meta-Tools"]


NAMES = [{"idea_id": "IDEA-1630", "spec_id": "SPEC-0655"}, {"idea_id": "IDEA-1132", "spec_id": "none"},
         {"idea_id": "none", "spec_id": "SPEC-0492"}, {"idea_id": "not recorded", "spec_id": None},
         {"kind": "repair", "idea_id": "none", "spec_id": "none"},
         {"kind": "merge", "idea_id": "none", "spec_id": "none"}]
FALLBACKS = ["x", "x", "x", "x", "revert #4", "merge"]


def test_the_two_name_functions_agree():
    node = shutil.which("node")
    assert node, "node is required"
    script = ("const n=require(process.argv[1]);console.log(JSON.stringify(JSON.parse(process.argv[2])"
              ".map((x,i)=>n.workName(x,JSON.parse(process.argv[3])[i]))))")
    r = subprocess.run([node, "-e", script, str(STATIC / "worknames.js"), json.dumps(NAMES),
                        json.dumps(FALLBACKS)], capture_output=True, text=True, check=True)
    assert json.loads(r.stdout) == [worknames.work_name(n, fallback=f)
                                    for n, f in zip(NAMES, FALLBACKS)]


def test_no_color_rule_names_a_project():
    css = (STATIC / "app.css").read_text()
    scripts = "".join(p.read_text() for p in STATIC.glob("*.js"))
    for name in ("boardwright", "comfort-assistant", "RatosBar"):
        assert name not in css and name not in scripts
