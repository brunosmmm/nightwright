"""SPEC-0676: one store with two projects, and every surface names each item alike: its project,
idea and spec, or the words that say which one is missing."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from identity_fixtures import Store
from nightwright import worknames as WN
from nightwright.agentic import events as E
from nightwright.agentic.dashboard import campaign as CAMPAIGN
from nightwright.agentic.dashboard import ideas_build as IDEAS
from nightwright.agentic.dashboard import roadmap as ROADMAP
from nightwright.agentic.dashboard import snapshot as SNAPSHOT
from nightwright.cli import cli

pytestmark = pytest.mark.integration

MT, BW = "Meta-Tools", "boardwright"
WORKNAMES_JS = (Path(__file__).resolve().parents[1]
                / "src/nightwright/agentic/dashboard/static/worknames.js")

# the open pieces of work: the key of each -> the one name every surface must give it
NAMES = {
    "SPEC-0655": f"{MT} IDEA-1630 / SPEC-0655",                     # epic by `parent`
    "IDEA-1132": f"{MT} IDEA-1132 / no spec yet",                   # epic by `:EPIC:`
    "IDEA-1217": f"{MT} IDEA-1217 / no spec yet",                   # epic by a Breakdown line
    "SPEC-0492": f"{MT} no idea / SPEC-0492",                       # no idea, no epic
    "BOARDWRIGHT-0002": f"{BW} IDEA-1608 / BOARDWRIGHT-0002",       # waits on the other project
    "IDEA-1777": "no project IDEA-1777 / no spec yet",
}
CAMPAIGNS = {"IDEA-1630-20261220-aaaa": "SPEC-0655", "IDEA-1132-20261220-bbbb": "IDEA-1132",
             "SPEC-0492-20261220-cccc": "SPEC-0492",
             "BOARDWRIGHT-0002-20261220-dddd": "BOARDWRIGHT-0002"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(tmp_path)
    (s.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    (s.repo / "src" / "nightwright").mkdir(parents=True)              # the ideas build wants a checkout
    (s.repo / "pyproject.toml").touch()
    s.epic("SPEC-0651", "existing IDEA-1217", source_idea="none", parent="none")
    s.spec("SPEC-0655", source_idea="IDEA-1630", parent="SPEC-0651")
    s.spec("SPEC-0492")
    s.spec("BOARDWRIGHT-0002", where=s.board / "docs" / "specs", source_idea="IDEA-1608",
           parent="none")
    s.idea("IDEA-1630", state="SPECCED", project=MT, spec="SPEC-0655")
    s.idea("IDEA-1132", project=MT, epic="SPEC-0651", after="IDEA-1630")
    s.idea("IDEA-1217", state="INCUBATE", project=MT, after="IDEA-1630")
    s.idea("IDEA-1608", state="SPECCED", project=BW, spec="BOARDWRIGHT-0002", after="IDEA-1630")
    s.idea("IDEA-1777", state="INCUBATE", epic="none", after="IDEA-1630")             # no :PROJECT:
    for cid, key in CAMPAIGNS.items():
        project, idea, _, spec = NAMES[key].replace("no idea", "none").split(maxsplit=3)
        s.campaign(cid, project=project, kind=None if spec == key else "idea",
                   spec_id=spec if spec == key else None,
                   idea=None if idea == "none" else {"id": idea})
    monkeypatch.setattr(WN, "_data_dir", lambda: s.cfg["data_dir"])
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    monkeypatch.setattr("nightwright.console.console._width", 200)      # a name on one line
    return s


def _run(*args):
    res = CliRunner().invoke(cli, list(args))
    assert res.exit_code == 0, res.output + repr(res.exception)
    return res.output


def _roadmap_items(store):
    doc = ROADMAP.build(store.cfg).doc
    return doc, {i["id"]: i for i in doc["map"]["items"]}


def test_the_dashboard_documents_name_every_item_alike(store):
    _doc, items = _roadmap_items(store)
    assert {key: WN.plain_name(i) for key, i in items.items()} == NAMES

    snapshot = SNAPSHOT.build(store.cfg)
    queued = {r["campaign"]: r["identity"] for r in snapshot["backlog"]["rows"]}
    assert {c: WN.plain_name(n) for c, n in queued.items()} == \
        {c: NAMES[key] for c, key in CAMPAIGNS.items()}
    for cid, key in CAMPAIGNS.items():
        state = CAMPAIGN.build(store.cfg, cid)["state"]
        assert WN.plain_name(state["identity"]) == NAMES[key], cid

    listed = {}
    for row in IDEAS.build(store.cfg)["list"]["ideas"]:
        spec = row["spec"]
        listed[row["id"]] = WN.plain_name({
            "project": None if row["project"] == "(no project)" else row["project"],
            "idea_id": row["id"], "spec_id": spec["id"] if isinstance(spec, dict) else None})
        assert isinstance(spec, dict) or spec == "no spec yet"
    assert set(listed.values()) == {n for n in NAMES.values() if "no idea" not in n}


def test_the_page_script_words_the_names_as_the_terminal_does(store):
    node = shutil.which("node")
    assert node, "node is required"
    _doc, items = _roadmap_items(store)
    script = ("const n=require(process.argv[1]);console.log(JSON.stringify("
              "JSON.parse(process.argv[2]).map(x=>n.workName(x,''))))")
    rows = [items[key] for key in NAMES]
    out = subprocess.run([node, "-e", script, str(WORKNAMES_JS), json.dumps(rows)],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [WN.work_name(r) for r in rows]
    assert all(name.endswith(said) for name, said in zip(NAMES.values(), json.loads(out)))


def test_the_terminal_names_every_item_alike(store):
    roadmap = _run("queue", "roadmap")                      # plain lines: project, then the name
    for key in CAMPAIGNS.values():
        assert f"  {NAMES[key]}  " in roadmap, roadmap
    for args in (("queue", "list"), ("queue", "backlog"), ("campaign", "list"), ("ideas",),
                 ("queue", "unqueued")):
        out = _run(*args)
        keys = {"ideas": [k for k in NAMES if k != "SPEC-0492"],
                "queue unqueued": ["IDEA-1217", "IDEA-1777"]}.get(" ".join(args),
                                                                  CAMPAIGNS.values())
        for key in keys:
            project, work = next((p, NAMES[key][len(p) + 1:]) for p in (MT, BW, "no project")
                                 if NAMES[key].startswith(p))
            assert project in out and work in out, (args, key, out)
    names = WN.Cached(store.cfg)
    for cid, key in CAMPAIGNS.items():                      # the text of a message or an event
        assert f"{cid} ({NAMES[key]})" == WN.campaign_ref(store.cfg, cid)
        assert NAMES[key] in E.summary_line({"id": 1, "type": "queued", "campaign": cid},
                                            names=names)


def test_the_roadmap_holds_epic_members_of_either_side_and_every_wait(store):
    doc, items = _roadmap_items(store)
    [epic] = doc["map"]["epics"]
    assert (epic["key"], epic["total"], epic["finished"]) == (f"{MT}/SPEC-0651", 3, 0)
    assert {k for k, i in items.items() if i["epic"] == epic["key"]} == \
        {"SPEC-0655", "IDEA-1132", "IDEA-1217"}
    for key in ("IDEA-1132", "IDEA-1217"):                  # an arrow each
        assert items[key]["needs"] == ["SPEC-0655"] and not items[key]["remote_waits"]
    for key in ("BOARDWRIGHT-0002", "IDEA-1777"):           # a link to the other project
        assert items[key]["remote_waits"] == [
            {"ref": "IDEA-1630", "project": MT, "key": f"{MT}/SPEC-0655"}]
    assert items["SPEC-0655"]["holds"] == 4


def test_every_missing_link_is_reported(store):
    doc = json.loads(_run("links", "check", "--json"))
    assert {(f["code"], f["id"]) for f in doc["findings"]} == {
        ("missing_idea", "SPEC-0492"), ("missing_epic", "SPEC-0492"),
        ("missing_project", "IDEA-1777")}       # a recorded `none` is a decision, not a gap
