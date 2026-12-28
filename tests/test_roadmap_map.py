"""SPEC-0681: the `projects`, `map` and `ideas` keys of `nw.dashboard.roadmap.v1` and the stored
project color slots."""
import json

import pytest
from click.testing import CliRunner

from identity_fixtures import Store, without_names_files
from nightwright import project_colors as PC
from nightwright.agentic import roadmap_map as RM
from nightwright.agentic import roadmap_view as RV
from nightwright.cli import cli

pytestmark = pytest.mark.fast

MT, BW = "Meta-Tools", "boardwright"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def build(store):
    doc = RV.build(store.cfg)
    assert "map" in doc, "the map failed to build (see the log)"
    return doc


def by_key(entries):
    return {e["key"]: e for e in entries}


def items(doc):
    return by_key(doc["map"]["items"])


def rows(doc):
    out, todo = {}, [r for s in doc["sections"] for r in s["rows"]]
    while todo:
        row = todo.pop()
        out[row["key"]] = row
        todo += row["children"]
    return out


def outbox(store, sid, **kw):
    return store.spec(sid, where=store.outbox / BW, **kw)


def repo(store, sid, **kw):
    return store.spec(sid, where=store.board / "docs" / "specs", **kw)


def camp(store, cid, sid=None, *, state="QUEUED", project=MT, **fields):
    if sid:
        fields = {"spec_id": sid, **fields}
    return store.campaign(cid, state=state, project=project, **fields)


def idea_camp(store, cid, iid, **kw):
    return camp(store, cid, kind="idea", idea={"id": iid}, **kw)


def slot_file(store):
    return store.root / "data" / PC.FILE


def check_no_blanks(value, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            check_no_blanks(v, k)
    elif isinstance(value, list):
        for v in value:
            check_no_blanks(v, key)
    else:
        assert key == "updated" or value not in (None, ""), key


def test_each_piece_of_work_is_one_item(store):
    store.spec("SPEC-0001", source_idea="IDEA-1001", title="'First: the long part'")
    store.idea("IDEA-1001", state="SPECCED", spec="SPEC-0001")
    store.spec("SPEC-0002", status="done")
    store.spec("SPEC-0000", status="accepted")
    outbox(store, "BOARDWRIGHT-0001", status="draft")
    repo(store, "SPEC-0009", status="in-progress")
    camp(store, "c-old", "SPEC-0001", state="ABANDONED")
    camp(store, "c-one", "SPEC-0001", state="PARKED")
    store.idea("IDEA-1002", title="IDEA with a live campaign", project=BW)
    idea_camp(store, "c-idea", "IDEA-1002", state="IMPLEMENTING", project=BW)
    camp(store, "c-merge", kind="merge", merge={"branch": "topic"})
    store.idea("IDEA-1003", after="IDEA-1004")          # waits on IDEA-1004
    store.idea("IDEA-1004")                             # so both are items
    store.idea("IDEA-1005")                             # neither: stays in `ideas`
    store.idea("IDEA-1006", state="DROPPED", after="IDEA-1005")

    doc = build(store)
    got = items(doc)
    assert sorted(got) == [f"{MT}/SPEC-0001", f"{MT}/c-merge", f"{BW}/BOARDWRIGHT-0001",
                           f"{BW}/IDEA-1002", f"{BW}/SPEC-0009", "not recorded/IDEA-1003",
                           "not recorded/IDEA-1004"]
    spec = got[f"{MT}/SPEC-0001"]
    assert (spec["kind"], spec["idea_id"], spec["spec_id"]) == ("spec", "IDEA-1001", "SPEC-0001")
    assert (spec["state"], spec["section"], spec["started"]) == ("PARKED", "parked", True)
    assert (spec["title"], spec["short_title"]) == ("First: the long part", "First")
    assert spec["row"] == f"{MT}/SPEC-0001" and spec["row"] in rows(doc)
    idea = got[f"{BW}/IDEA-1002"]
    assert (idea["kind"], idea["state"], idea["section"], idea["started"]) == (
        "idea", "IMPLEMENTING", "running", True)
    assert idea["row"] in rows(doc) and idea["title"] == "IDEA with a live campaign"
    merge = got[f"{MT}/c-merge"]
    assert (merge["kind"], merge["spec_id"], merge["idea_id"]) == ("campaign", "none", "none")
    assert merge["row"] in rows(doc)
    bare = got["not recorded/IDEA-1004"]
    assert (bare["section"], bare["state"], bare["row"]) == ("idea", "none", "none")
    assert got[f"{BW}/BOARDWRIGHT-0001"]["section"] == "needs_acceptance"
    assert got[f"{BW}/BOARDWRIGHT-0001"]["row"] == "none"
    assert (got[f"{BW}/SPEC-0009"]["section"], got[f"{BW}/SPEC-0009"]["started"]) == (
        "unattended", True)
    assert [i["id"] for i in doc["ideas"]] == ["IDEA-1005"]
    check_no_blanks({k: doc[k] for k in ("projects", "map", "ideas")})


def test_every_unmet_wait_is_in_one_bucket(store):
    store.epic("SPEC-0100")
    store.epic("SPEC-0200")
    store.spec("SPEC-0001", parent="SPEC-0100")
    # no epic, on an epic item; transitively on SPEC-0001
    store.spec("SPEC-0002", parent="none", depends_on=["SPEC-0001"])
    store.spec("SPEC-0003", parent="SPEC-0200", depends_on=["SPEC-0002", "SPEC-0001"])
    store.spec("SPEC-0004", depends_on=["SPEC-0005"])                       # a cycle
    store.spec("SPEC-0005", depends_on=["SPEC-0004"])
    store.spec("SPEC-0006", status="rejected")
    store.spec("SPEC-0007", status="done")
    store.spec("SPEC-0008", depends_on=["SPEC-0006", "SPEC-0007", "SPEC-0999"])
    store.spec("SPEC-0010", source_idea="IDEA-1010")    # held only by another project
    store.idea("IDEA-1010")
    store.spec("SPEC-0011", source_idea="IDEA-1011")    # waits on an idea and a campaign
    store.idea("IDEA-1011", after="IDEA-1020 IDEA-1030")
    # an idea of another project on an idea that has a spec; a bare SPEC id resolves at home only
    store.idea("IDEA-1020", project=BW, after="IDEA-1010 SPEC-0010")
    store.idea("IDEA-1030", state="DROPPED")
    camp(store, "c-dead", kind="merge", state="ABANDONED", merge={"branch": "dead"})
    camp(store, "c-merge", kind="merge", merge={"branch": "topic"})
    camp(store, "c-eleven", "SPEC-0011", after=[{"ref": "c-merge", "kind": "campaign"}, {"ref": "c-dead", "kind": "campaign"}])
    camp(store, "c-two", "SPEC-0005", after=[{"ref": "IDEA-1020", "kind": "idea"}])
    outbox(store, "BOARDWRIGHT-0001", source_idea="IDEA-1021")
    store.idea("IDEA-1021", project=BW, after="IDEA-1010")
    store.idea("IDEA-1050", after="BOARDWRIGHT-0001", project=MT)
    idea_camp(store, "c-fifty", "IDEA-1050", after=[{"ref": "c-gone", "kind": "campaign"}])

    got = items(build(store))
    one, two = got[f"{MT}/SPEC-0001"], got[f"{MT}/SPEC-0002"]
    assert two["needs"] == ["SPEC-0001"]
    assert got[f"{MT}/SPEC-0003"]["needs"] == ["SPEC-0001", "SPEC-0002"]    # no reduction
    assert one["holds"] == 2 and two["holds"] == 1
    assert got[f"{MT}/SPEC-0004"]["needs"] == ["SPEC-0005"]
    five = got[f"{MT}/SPEC-0005"]
    assert five["needs"] == ["SPEC-0004"]
    assert five["remote_waits"] == [{"ref": "IDEA-1020", "project": BW, "key": f"{BW}/IDEA-1020"}]
    assert got[f"{MT}/SPEC-0004"]["holds"] == 1 and five["holds"] == 1
    eight = got[f"{MT}/SPEC-0008"]
    assert eight["other_waits"] == [{"ref": "SPEC-0006", "why": "dropped"},
                                    {"ref": "SPEC-0999", "why": "not found"}]
    assert (eight["needs"], eight["remote_waits"], eight["section"]) == ([], [], "blocked")
    eleven = got[f"{MT}/SPEC-0011"]
    assert eleven["needs"] == ["c-merge"]
    assert [w["key"] for w in eleven["remote_waits"]] == [f"{BW}/IDEA-1020"]
    assert eleven["other_waits"] == [{"ref": "IDEA-1030", "why": "dropped"},
                                     {"ref": "c-dead", "why": "not on the map"}]
    twenty = got[f"{BW}/IDEA-1020"]
    assert twenty["remote_waits"] == [
        {"ref": "IDEA-1010", "project": MT, "key": f"{MT}/SPEC-0010"}]
    assert twenty["other_waits"] == [{"ref": "SPEC-0010", "why": "not found"}]
    ten = got[f"{MT}/SPEC-0010"]
    # IDEA-1020, BOARDWRIGHT-0001, and through them SPEC-0005, 0004, 0011 and IDEA-1050
    assert ten["holds"] == 6 and ten["needs"] == []
    last = got[f"{MT}/IDEA-1050"]
    assert [w["key"] for w in last["remote_waits"]] == [f"{BW}/BOARDWRIGHT-0001"]
    assert last["other_waits"] == [{"ref": "c-gone", "why": "not found"}]
    assert f"{MT}/SPEC-0100" not in got and one["epic"] == f"{MT}/SPEC-0100"
    assert two["epic"] == "none" and ten["epic"] == "not recorded"


def test_a_wait_on_a_built_idea_points_at_its_open_parts(store):              # SPEC-0744
    store.idea("IDEA-1001", state="PROMOTED", spec="SPEC-0001", project=MT)
    store.spec("SPEC-0001", status="done", source_idea="IDEA-1001",
               body="## Split remainders\n\n- IDEA-1002 — Two — x\n- IDEA-1003 — Three — x\n")
    store.idea("IDEA-1002", state="SPECCED", spec="SPEC-0002", project=MT)
    store.spec("SPEC-0002", source_idea="IDEA-1002")
    store.idea("IDEA-1003", project=MT)
    store.idea("IDEA-1004", after="IDEA-1001", project=MT)
    got = items(build(store))
    assert got[f"{MT}/IDEA-1004"]["needs"] == ["IDEA-1003", "SPEC-0002"]
    assert got[f"{MT}/IDEA-1004"]["other_waits"] == []


def test_a_wait_on_an_idea_with_specs_and_on_an_epic(store):
    store.idea("IDEA-1001", state="SPECCED", spec="SPEC-0001")
    store.spec("SPEC-0001", source_idea="IDEA-1001")
    store.spec("SPEC-0002", source_idea="IDEA-1001")
    store.spec("SPEC-0003", source_idea="IDEA-1003")
    store.idea("IDEA-1003", after="IDEA-1001")
    store.epic("SPEC-0100")
    store.epic("SPEC-0200", depends_on=["SPEC-0100"])
    store.epic("SPEC-0300")                                         # nothing joins it
    camp(store, "c-epic", "SPEC-0100", state="ABANDONED")
    store.spec("SPEC-0004")
    camp(store, "c-four", "SPEC-0004", after=[{"ref": "c-epic", "kind": "campaign"}])
    got = items(build(store))
    assert got[f"{MT}/SPEC-0003"]["needs"] == ["SPEC-0001", "SPEC-0002"]
    assert got[f"{MT}/SPEC-0200"]["needs"] == ["SPEC-0100"]
    assert got[f"{MT}/SPEC-0004"]["needs"] == ["SPEC-0100"]
    assert got[f"{MT}/SPEC-0100"]["section"] == "open_projects"
    assert f"{MT}/SPEC-0300" not in got


def test_spec_0651_and_an_outbox_epic(store):
    store.epic("SPEC-0651", *[f"existing IDEA-{n}" for n in
                              (961, 761, 1173, 1631, 1630, 1217, 1337)],
               "an unseeded line", "another one")
    for sid, idea in (("SPEC-0665", "IDEA-961"), ("SPEC-0666", "IDEA-761"),
                      ("SPEC-0668", "IDEA-1173"), ("SPEC-0669", "IDEA-1631")):
        store.spec(sid, status="done", source_idea=idea)
        store.idea(idea, state="PROMOTED")
    for sid, idea in (("SPEC-0664", "IDEA-1635"), ("SPEC-0671", "IDEA-1636")):
        store.spec(sid, status="done", source_idea=idea, parent="SPEC-0651")
        store.idea(idea, state="PROMOTED")
    store.spec("SPEC-0655", source_idea="IDEA-1630")
    store.idea("IDEA-1630", state="SPECCED", spec="SPEC-0655")
    store.idea("IDEA-1132", epic="SPEC-0651", after="IDEA-1630")
    store.idea("IDEA-1217", after="IDEA-1630")
    store.idea("IDEA-1337", after="IDEA-1630")
    outbox(store, "BOARDWRIGHT-0005", kind="epic")
    store.spec("SPEC-0012", status="rejected", parent="SPEC-0651")      # an 11th, dropped

    doc = build(store)
    epics, got = by_key(doc["map"]["epics"]), items(doc)
    epic = epics[f"{MT}/SPEC-0651"]
    assert (epic["finished"], epic["dropped"], epic["total"]) == (6, 1, 10)
    assert epic["started"] == sum(i["started"] for i in got.values() if i["epic"] == epic["key"])
    assert epic["row"] == f"{MT}/SPEC-0651" and epic["row"] in rows(doc)
    # the map counts the Breakdown members that are ideas; the row's parts do not
    assert rows(doc)[epic["row"]]["parts"]["total"] == 3
    assert sorted(i["id"] for i in got.values() if i["epic"] == epic["key"]) == [
        "IDEA-1132", "IDEA-1217", "IDEA-1337", "SPEC-0655"]
    out = epics[f"{BW}/BOARDWRIGHT-0005"]
    assert (out["row"], out["finished"], out["total"]) == ("none", 0, 0)


def test_an_open_idea_is_an_item_of_the_unfinished_epic_it_names(store):
    store.epic("SPEC-0100", "existing IDEA-1002", "existing IDEA-1006")
    store.epic("SPEC-0200", status="done")
    store.epic("SPEC-0300", status="rejected")
    store.idea("IDEA-1001", epic="SPEC-0100", project=BW)           # by `:EPIC:`
    store.idea("IDEA-1002", project=BW)                             # by the Breakdown only
    store.idea("IDEA-1003", project=BW)                             # no epic
    store.idea("IDEA-1004", epic="SPEC-0200", project=BW)           # a done epic
    store.idea("IDEA-1005", epic="SPEC-0300", project=BW)           # a rejected epic
    store.idea("IDEA-1006", epic="SPEC-0200", project=BW)           # two epics: conflict

    doc = build(store)
    got = items(doc)
    assert sorted(got) == [f"{BW}/IDEA-1001", f"{BW}/IDEA-1002"]
    for item in got.values():
        assert (item["kind"], item["section"], item["epic"], item["holds"]) == (
            "idea", "idea", f"{MT}/SPEC-0100", 0)
    assert sorted(i["id"] for i in doc["ideas"]) == [f"IDEA-100{n}" for n in (3, 4, 5, 6)]
    assert [(p["name"], p["items"], p["ideas"]) for p in doc["projects"]] == [(BW, 2, 4)]


def test_a_review_follow_up_is_an_item_only_with_a_wait(store):
    """SPEC-0731"""
    store.epic("SPEC-0100")
    store.idea("IDEA-1001", epic="SPEC-0100", title="the leftovers, retitled by hand",
               origin="review-leftover C-1")                            # SPEC-0857
    store.idea("IDEA-1002", epic="SPEC-0100", title="wtfug:C-2 [SPEC-0002] review follow-ups",
               origin="review-leftover C-2")
    store.idea("IDEA-1003", epic="SPEC-0100", title="nwfug:C-3 [SPEC-0003] review follow-ups",
               origin="review-leftover C-3", after="IDEA-1004")
    store.idea("IDEA-1004", epic="SPEC-0100")
    store.idea("IDEA-1005", epic="SPEC-0100", title="nwfug:C-5 [SPEC-0003] a title only")

    doc = build(store)
    assert {i["id"] for i in items(doc).values()} == {"IDEA-1003", "IDEA-1004", "IDEA-1005"}
    assert {i["id"]: i["follow_up"] for i in doc["ideas"]} == {"IDEA-1001": True, "IDEA-1002": True}


def test_a_researched_idea_is_closed_and_dropped_from_its_epic(store):
    store.epic("SPEC-0100")
    store.idea("IDEA-1001", state="RESEARCHED", epic="SPEC-0100")
    store.idea("IDEA-1002", state="RESEARCHED", after="IDEA-1003")
    store.idea("IDEA-1003", epic="SPEC-0100")
    store.spec("SPEC-0001", depends_on=["IDEA-1001"])

    doc = build(store)
    got = items(doc)
    assert sorted(got) == [f"{MT}/SPEC-0001", "not recorded/IDEA-1003"]
    assert got[f"{MT}/SPEC-0001"]["other_waits"] == [{"ref": "IDEA-1001", "why": "not on the map"}]
    assert doc["ideas"] == []
    epic = by_key(doc["map"]["epics"])[f"{MT}/SPEC-0100"]
    assert (epic["finished"], epic["dropped"], epic["total"]) == (0, 1, 1)


def test_ideas_and_projects(store):
    store.idea("IDEA-1001", created="2026-12-01", title="old", project=BW)
    store.idea("IDEA-1002", created="2026-12-01", title="nwfu:abc a finding", explored="2",
               origin="review-leftover 0123456789ab")
    store.idea("IDEA-999", state="INCUBATE", created="2026-12-01", title="[#A] tagged :x:y:",
               project=BW)
    store.idea("IDEA-1003", created="2026-11-01", updated="[2026-12-05 Sat 09:00]",
               title="t" * 200, project=BW)
    store.idea("IDEA-1004", state="PROMOTED")
    store.spec("SPEC-0001")
    store.spec("SPEC-0002", source_idea="IDEA-1005")
    store.idea("IDEA-1005")
    camp(store, "c-park", "SPEC-0002", state="PARKED")
    outbox(store, "BOARDWRIGHT-0001")

    doc = build(store)
    ideas = doc["ideas"]
    assert [i["id"] for i in ideas] == ["IDEA-1003", "IDEA-1002", "IDEA-1001", "IDEA-999"]
    got = {i["id"]: i for i in ideas}
    assert got["IDEA-1003"]["title"] == "t" * 160
    assert got["IDEA-999"]["title"] == "tagged" and got["IDEA-999"]["explored"]
    assert got["IDEA-1002"].pop("identity")["idea_id"] == "IDEA-1002"       # SPEC-0729
    assert got["IDEA-1002"] == {"id": "IDEA-1002", "project": "not recorded",
                                "title": "nwfu:abc a finding", "explored": True,
                                "follow_up": True, "updated": "[2026-12-01 Tue 10:00]"}
    assert (got["IDEA-1001"]["explored"], got["IDEA-1001"]["follow_up"]) == (False, False)
    assert doc["projects"] == [
        {"name": MT, "slot": 0, "parked": 1, "running": 0, "queued": 0, "items": 2, "ideas": 0},
        {"name": BW, "slot": 1, "parked": 0, "running": 0, "queued": 0, "items": 1, "ideas": 3},
        {"name": "not recorded", "slot": "none", "parked": 0, "running": 0, "queued": 0,
         "items": 0, "ideas": 1}]
    assert json.loads(slot_file(store).read_text()) == {
        "schema": "nw.projectcolors.v1", "slots": {MT: 1, BW: 2}}


def test_sections_are_unchanged_and_two_builds_match(store):
    store.spec("SPEC-0001")
    store.spec("SPEC-0002", depends_on=["SPEC-0001"], source_idea="IDEA-1001")
    store.idea("IDEA-1001")
    store.idea("IDEA-1002")
    camp(store, "c-one", "SPEC-0001")
    plain = RV.build(store.cfg, with_map=False)
    assert not {"projects", "map", "ideas"} & set(plain)
    assert not slot_file(store).exists()
    first, second = build(store), build(store)
    assert json.dumps(first) == json.dumps(second)
    todo = [r for section in first["sections"] for r in section["rows"]]
    while todo:                                         # SPEC-0729 adds only `identity` here
        row = todo.pop()
        assert row.pop("identity")["project"]
        todo += row["children"]
    assert {k: first[k] for k in plain} == plain


def test_an_unreadable_spec_is_listed_unless_clearly_closed(store):
    for n, status in ((1, "accepted"), (2, "done")):
        store.spec(f"SPEC-000{n}").write_text(f"---\nid: SPEC-000{n}\nstatus: {status}\ntitle: [x\n---\n")
    got = items(build(store))
    assert list(got) == [f"{MT}/SPEC-0001"] and got[f"{MT}/SPEC-0001"]["section"] == "blocked"


def test_a_failing_map_leaves_the_sections(store, monkeypatch):
    store.spec("SPEC-0001")

    def boom(*_a):
        raise RuntimeError("no map")

    monkeypatch.setattr(RM, "build", boom)
    doc = RV.build(store.cfg)
    assert "map" not in doc and doc["sections"]


def test_cli_json_has_the_map_and_text_does_not_build_it(store, monkeypatch):
    store.spec("SPEC-0001")
    calls = []
    real = RM.build
    monkeypatch.setattr(RM, "build", lambda *a: calls.append(1) or real(*a))
    monkeypatch.setattr("nightwright.cli.load_config", lambda *a, **k: store.cfg)
    text = CliRunner().invoke(cli, ["queue", "roadmap"])
    assert text.exit_code == 0 and not calls, text.output
    out = CliRunner().invoke(cli, ["queue", "roadmap", "--json"])
    assert out.exit_code == 0 and calls, out.output
    assert json.loads(out.output)["map"]["items"]


def test_waits_on_work_that_is_on_the_map_only_through_its_campaign(store):
    tree = store.root / "worktree"
    store.spec("SPEC-0001", where=tree / "docs" / "specs", status="done", source_idea="IDEA-1001",
               parent="SPEC-0100")
    store.epic("SPEC-0100")
    store.idea("IDEA-1001")
    camp(store, "c-branch", "SPEC-0001", state="GATING",
         repo={"root": str(store.repo), "worktree": str(tree), "base": "main", "branch": "nw/x"},
         spec={"rel_path": "docs/specs/0001-s.md", "internal": True})
    store.spec("SPEC-0002", depends_on=["SPEC-0001"])
    store.idea("IDEA-1003", project=BW, after="IDEA-1001")
    store.idea("IDEA-1004", state="DROPPED")                # closed, with a live campaign
    idea_camp(store, "c-closed", "IDEA-1004", state="IMPLEMENTING")
    store.spec("SPEC-0003", source_idea="IDEA-1005")
    store.idea("IDEA-1005", after="IDEA-1004")

    doc = build(store)
    got = items(doc)
    branch = got[f"{MT}/SPEC-0001"]
    assert (branch["kind"], branch["section"], branch["holds"]) == ("spec", "running", 2)
    assert (got[f"{MT}/SPEC-0002"]["needs"], got[f"{MT}/SPEC-0002"]["other_waits"]) == (
        ["SPEC-0001"], [])
    other = got[f"{BW}/IDEA-1003"]
    assert [w["key"] for w in other["remote_waits"]] == [f"{MT}/SPEC-0001"]
    assert other["other_waits"] == []
    assert got[f"{MT}/SPEC-0003"]["needs"] == ["IDEA-1004"]
    epic = by_key(doc["map"]["epics"])[f"{MT}/SPEC-0100"]
    assert (epic["finished"], epic["total"]) == (0, 1)      # not finished until merged


def test_an_idea_campaign_joins_the_item_of_its_one_spec(store):
    store.spec("SPEC-0001", source_idea="IDEA-1001")
    store.idea("IDEA-1001", state="SPECCED", spec="SPEC-0001")
    store.spec("SPEC-0002")
    idea_camp(store, "c-idea", "IDEA-1001", state="IMPLEMENTING",
              after=[{"ref": "SPEC-0002", "kind": "spec"}])
    doc = build(store)
    got = items(doc)
    assert sorted(got) == [f"{MT}/SPEC-0001", f"{MT}/SPEC-0002"]
    one = got[f"{MT}/SPEC-0001"]
    assert (one["kind"], one["state"], one["needs"]) == ("spec", "IMPLEMENTING", ["SPEC-0002"])
    assert rows(doc)[one["row"]]["campaign"] == "c-idea"


def test_several_campaigns_of_one_spec_and_a_wait_on_itself(store):
    store.spec("SPEC-0001", depends_on=["SPEC-0001"])
    store.spec("SPEC-0002")
    store.spec("SPEC-0003")
    camp(store, "c-gone", "SPEC-0001", state="ABANDONED")
    camp(store, "c-old", "SPEC-0001", state="PARKED", after=[{"ref": "SPEC-0002", "kind": "spec"}])
    camp(store, "c-new", "SPEC-0001", state="IMPLEMENTING", created_at="2026-12-21T00:00:00",
         after=[{"ref": "SPEC-0003", "kind": "spec"}, {"ref": "c-gone", "kind": "campaign"}])
    got = items(build(store))
    one = got[f"{MT}/SPEC-0001"]
    assert (one["state"], one["needs"], one["holds"]) == (
        "IMPLEMENTING", ["SPEC-0002", "SPEC-0003"], 0)
    assert one["other_waits"] == [{"ref": "SPEC-0001", "why": "not on the map"},
                                  {"ref": "c-gone", "why": "not on the map"}]


def test_a_second_idea_that_claims_a_spec_puts_its_waits_on_it(store):
    store.epic("SPEC-0100", status="done")
    store.spec("SPEC-0001", source_idea="IDEA-1001", parent="SPEC-0100")
    store.idea("IDEA-1001")
    store.idea("IDEA-1002", state="SPECCED", spec="SPEC-0001", after="IDEA-1003")
    store.idea("IDEA-1003")
    doc = build(store)
    got = items(doc)
    assert sorted(got) == [f"{MT}/SPEC-0001", "not recorded/IDEA-1003"]
    assert [w["key"] for w in got[f"{MT}/SPEC-0001"]["remote_waits"]] == [
        "not recorded/IDEA-1003"]
    assert doc["ideas"] == []
    # a finished epic is listed because an item names it
    assert by_key(doc["map"]["epics"])[f"{MT}/SPEC-0100"]["row"] == "none"


def test_projects_order_and_counts(store):
    for name, count in (("zulu", 1), ("yankee", 3), ("xray", 1), ("whiskey", 1), ("bravo", 1),
                        ("alpha", 1)):
        for n in range(1, count + 1):
            store.spec(f"{name.upper()}-000{n}", where=store.outbox / name)
    camp(store, "c-park", "ZULU-0001", state="PARKED", project="zulu")
    camp(store, "c-run", "YANKEE-0001", state="IMPLEMENTING", project="yankee")
    camp(store, "c-queue", "YANKEE-0002", project="yankee")
    camp(store, "c-wait", "YANKEE-0003", state="WAITING", project="yankee")
    for n, name in ((1001, "xray"), (1002, "xray"), (1003, "whiskey")):
        store.idea(f"IDEA-{n}", project=name)
    store.idea("IDEA-1004", after="IDEA-1005")              # two items with no project
    store.idea("IDEA-1005")
    got = build(store)["projects"]
    assert [p["name"] for p in got] == ["zulu", "yankee", "not recorded", "xray", "whiskey",
                                        "alpha", "bravo"]
    counts = {p["name"]: (p["parked"], p["running"], p["queued"], p["items"], p["ideas"])
              for p in got}
    assert counts["zulu"] == (1, 0, 0, 1, 0)
    assert counts["yankee"] == (0, 1, 2, 3, 0)
    assert counts["not recorded"] == (0, 0, 0, 2, 0)
    assert counts["xray"] == (0, 0, 0, 1, 2)


def test_the_slot_file_is_written_only_for_a_new_project(store, monkeypatch):
    path = slot_file(store)
    path.write_text(json.dumps({"slots": {MT: 1}, "note": "mine"}))
    PC.slots(store.cfg, [MT, BW])
    assert json.loads(path.read_text()) == {
        "schema": "nw.projectcolors.v1", "slots": {MT: 1, BW: 2}, "note": "mine"}
    real = PC.store._flocked

    def another_writer_first(lock):
        path.write_text(json.dumps({"slots": {MT: 1, BW: 2, "new": 7}}))
        return real(lock)

    monkeypatch.setattr(PC.store, "_flocked", another_writer_first)
    assert PC.slots(store.cfg, ["new"]) == {"new": 6}       # kept, not assigned again
    monkeypatch.setattr(PC, "_atomic_write", lambda *a, **k: pytest.fail("written"))
    monkeypatch.setattr(PC.store, "_flocked", lambda *a: pytest.fail("locked"))
    assert PC.slots(store.cfg, [MT, "new"]) == {MT: 0, "new": 6}


def test_an_existing_spec_0682_file_is_read_and_extended(store):
    path = slot_file(store)
    path.write_text(json.dumps({"schema": "nw.projectcolors.v1", "slots": {BW: 2, "x": 8}}))
    assert PC.slots(store.cfg, [MT, BW, "x"]) == {MT: 0, BW: 1, "x": 7}
    assert json.loads(path.read_text())["slots"] == {BW: 2, "x": 8, MT: 1}


def test_a_slot_is_kept_and_the_ninth_project_shares_the_least_used(store):
    cfg = store.cfg
    # `Alpha` sorts before `Meta-Tools`: the internal project still comes first
    assert PC.slots(cfg, ["beta", MT, "Alpha"]) == {MT: 0, "Alpha": 1, "beta": 2}
    assert PC.slots(cfg, ["aaa", "beta"]) == {"aaa": 3, "beta": 2}
    path = slot_file(store)
    doc = json.loads(path.read_text())
    doc["slots"]["beta"] = 7                                                    # a human edit
    path.write_text(json.dumps(doc))
    got = PC.slots(cfg, ["beta", "c", "d", "e", "f"])
    assert got == {"beta": 6, "c": 2, "d": 4, "e": 5, "f": 7}
    assert PC.slots(cfg, ["ninth"]) == {"ninth": 0}
    assert PC.slots(cfg, ["tenth"]) == {"tenth": 1}


@pytest.mark.parametrize("content", ["{not json", '["a"]', '{"a": 1}', '{"slots": [1]}',
                                     '{"slots": {"a": 9}}', '{"slots": {"a": true}}'])
def test_an_unreadable_slot_file_is_left_alone(store, content):
    path = slot_file(store)
    path.write_text(content)
    store.spec("SPEC-0001")
    assert build(store)["projects"][0]["slot"] == 0
    assert path.read_text() == content


def test_an_unwritable_slot_file_does_not_fail_the_build(store, monkeypatch):
    def refuse(*_a, **_k):
        raise PermissionError("read-only")

    monkeypatch.setattr(PC, "_atomic_write", refuse)
    store.spec("SPEC-0001")
    assert build(store)["projects"][0]["slot"] == 0
    assert not slot_file(store).exists()


# ---- SPEC-0712: the `action` mark ----------------------------------------------------------

def actions(doc):
    """`{idea id: action or None}` over `ideas` and the idea items of the map."""
    entries = [*doc["ideas"], *(i for i in doc["map"]["items"] if i["kind"] == "idea")]
    return {e["id"]: e.get("action") for e in entries}


def offered(iid):
    return {"kind": "add", "idea": iid}


@pytest.fixture
def projects(monkeypatch):
    """Every project's config loads except `broken`'s; the loads, in order."""
    loads = []

    def load(_cfg, name):
        loads.append(name)
        if name == "broken":
            raise ValueError("no config")
        return {}

    monkeypatch.setattr(RM.P, "project_config", load)
    return loads


def test_an_open_idea_that_can_be_queued_is_offered_add(store, projects):
    store.cfg["default_project"] = MT                        # SPEC-0849
    store.idea("IDEA-1001")                                  # no project: the default
    store.idea("IDEA-1002", state="INCUBATE", project=BW)
    store.idea("IDEA-1003", state="SPECCED", project=BW)
    store.idea("IDEA-1004", after="IDEA-1002", project=BW)   # an unmet wait: both are map items
    store.idea("IDEA-1005", project=BW)
    idea_camp(store, "c-done", "IDEA-1005", state="ABANDONED")
    idea_camp(store, "c-merged", "IDEA-1001", state="MERGED")
    doc = build(store)
    assert actions(doc) == {i: offered(i) for i in
                            (f"IDEA-100{n}" for n in range(1, 6))}
    assert f"{BW}/IDEA-1004" in items(doc)
    assert {i["project"] for i in doc["ideas"] if i["id"] == "IDEA-1001"} <= {"not recorded"}
    assert sorted(projects) == [MT, BW]                      # each config loaded once


def test_no_add_for_a_live_campaign_a_spec_a_broken_project_or_another_id(store, projects):
    store.idea("IDEA-1001", project=BW)
    idea_camp(store, "c-live", "IDEA-1001", state="PARKED")
    store.idea("IDEA-1002")
    store.spec("SPEC-0001", source_idea="IDEA-1002")
    store.idea("IDEA-1003", project="broken")
    store.idea("IDEA-1004", project="broken")
    store.idea("NOTE-7")
    store.idea("IDEA-1005")                                  # its campaign already has a spec
    idea_camp(store, "c-spec", "IDEA-1005", state="IMPLEMENTING", spec_id="SPEC-0009")
    got = actions(build(store))
    assert {"IDEA-1001", "IDEA-1003", "IDEA-1004"} <= set(got) and not any(got.values()), got
    assert projects.count("broken") == 1


def test_the_marking_admits_nothing_and_writes_nothing(store, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("admission ran in the build")

    monkeypatch.setattr(RM.Q, "plan_add_idea", boom)
    monkeypatch.setattr(RM.Q, "plan_add", boom)
    store.idea("IDEA-1001")
    (store.repo / ".nw").mkdir()
    (store.repo / ".nw" / "project.yaml").write_text("schema: nw.project.v1\nproject: Meta-Tools\n")

    def files():
        return without_names_files(
            {str(p): p.read_bytes() for p in sorted(store.root.rglob("*")) if p.is_file()})

    before = files()
    doc = RM.build(store.cfg, {}, save_colors=False)
    assert [i["id"] for i in doc["ideas"]] == ["IDEA-1001"] and files() == before


def test_an_epic_carries_the_idea_it_came_from(store):
    """SPEC-0789: `idea_id` is the epic spec's `source_idea` when that is an idea id."""
    store.epic("SPEC-0100", source_idea="IDEA-1001")
    store.epic("SPEC-0200")
    store.epic("SPEC-0300", source_idea="none")
    store.epic("SPEC-0400", source_idea="notes.org:12")

    epics = by_key(build(store)["map"]["epics"])
    assert {key.split("/")[1]: e["idea_id"] for key, e in epics.items()} == {
        "SPEC-0100": "IDEA-1001", "SPEC-0200": "none", "SPEC-0300": "none", "SPEC-0400": "none"}
