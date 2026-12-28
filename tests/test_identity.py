"""SPEC-0677: the identity resolver, the literal `none` and its readers."""
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from identity_fixtures import Store
from nightwright import identity as ID
from nightwright import links_repair as LR
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import specmeta
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import spec_write as SW
from nightwright.cli import cli
from nightwright.spec_links import link_value

pytestmark = [pytest.mark.fast, pytest.mark.tree_guard]
ROOT = Path(__file__).resolve().parent.parent
NR = "not recorded"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def index(store):
    return ID.Index(store.cfg)


def check_shape(record):
    for key in ("project", "kind", "epic", "epic_project", "idea_id", "spec_id"):
        assert isinstance(record[key], str) and record[key], (key, record)
    assert isinstance(record["conflicts"], list)
    if isinstance(record["waits"], list):
        for wait in record["waits"]:
            assert set(wait) == {"ref", "ref_kind", "project", "idea_id", "spec_id", "met"}
            assert all(wait[k] for k in ("ref", "ref_kind", "project", "idea_id", "spec_id"))
    else:
        assert record["waits"] in ("none", NR)


def test_each_kind_and_record_shape(store):
    store.spec("SPEC-0001", parent="none", source_idea="none", depends_on=[])
    idx = index(store)
    after = [{"ref": "SPEC-0001", "kind": "spec"}]
    for state, kind in (({"kind": "merge"}, "merge"), ({"kind": "split"}, "merge"),
                        ({"kind": "revert"}, "repair"), ({"kind": "fixforward"}, "repair"),
                        ({"kind": "spec", "spec_id": "SPEC-0001"}, "work")):
        record = idx.of_campaign({"id": "c", "state": "QUEUED", "after": after, **state})
        check_shape(record)
        assert record["kind"] == kind and record["project"] == "Meta-Tools"
        [wait] = record["waits"]
        assert (wait["ref"], wait["met"]) == ("SPEC-0001", False)
        if kind != "work":
            assert [record[k] for k in ("epic", "idea_id", "spec_id")] == ["none"] * 3
    record = idx.of_spec("Meta-Tools", "SPEC-0001")
    assert (record["epic"], record["idea_id"], record["waits"]) == ("none", "none", "none")


def test_epic_spec_without_a_parent_reads_none(store):
    store.epic("SPEC-0001")
    idx = index(store)
    record = idx.of_spec("Meta-Tools", "SPEC-0001")
    assert (record["epic"], record["epic_project"]) == ("none", "none")
    codes = {(f["code"], f["id"]) for f in idx.check()["findings"]}
    assert ("missing_epic", "SPEC-0001") not in codes


def test_missing_links_read_not_recorded(store):
    store.spec("SPEC-0001")
    store.idea("IDEA-001")
    store.idea("IDEA-002", spec="SPEC-0099")
    idx = index(store)
    record = idx.of_spec("Meta-Tools", "SPEC-0001")
    check_shape(record)
    assert [record[k] for k in ("epic", "epic_project", "idea_id", "waits")] == [NR] * 4
    [idea] = idx.of_idea("IDEA-001")
    assert (idea["project"], idea["spec_id"], idea["epic"]) == (NR, "none", NR)
    assert idx.of_idea("IDEA-002")[0]["spec_id"] == NR
    assert idx.of_idea("IDEA-777") == []
    check_shape(idx.of_spec("Meta-Tools", "SPEC-4242"))


def test_shared_numbers_resolve_per_project_and_bare_epic_rule(store):
    board = store.outbox / "boardwright"
    store.epic("SPEC-0001")
    store.epic("SPEC-0002")
    repo = store.board / "docs" / "specs"
    store.epic("SPEC-0001", where=repo)
    store.idea("IDEA-001", project="boardwright", epic="SPEC-0001")
    store.idea("IDEA-002", project="boardwright", epic="SPEC-0002")
    store.idea("IDEA-003", epic="SPEC-0001")
    store.spec("BOARDWRIGHT-0003", where=board, source_idea="IDEA-002", parent="SPEC-0002")
    idx = index(store)
    assert idx.of_idea("IDEA-001")[0]["epic_project"] == "boardwright"
    assert idx.of_idea("IDEA-003")[0]["epic_project"] == "Meta-Tools"
    record = idx.of_spec("boardwright", "BOARDWRIGHT-0003")
    assert (record["epic"], record["epic_project"]) == ("SPEC-0002", "Meta-Tools")
    assert [m["record"]["idea_id"] for m in idx.epic_members("boardwright", "SPEC-0001")] \
        == ["IDEA-001"]
    assert idx.of_spec("boardwright", "SPEC-0001")["project"] == "boardwright"


def test_repo_copy_wins_and_keeps_outbox_only_keys(store):
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright", source_idea="IDEA-001")
    store.spec("BOARDWRIGHT-0001", where=store.board / "docs" / "specs", status="done")
    store.idea("IDEA-001", project="boardwright")
    idx = index(store)
    assert idx.of_spec("boardwright", "BOARDWRIGHT-0001")["idea_id"] == "IDEA-001"
    assert idx.specs["boardwright", "BOARDWRIGHT-0001"].fm["status"] == "done"


def test_reused_idea_id_is_not_linked_and_several_specs(store):
    store.spec("SPEC-0001", source_idea="IDEA-001", created="2026-11-01")
    store.spec("SPEC-0002", source_idea="IDEA-002")
    store.spec("SPEC-0003", source_idea="IDEA-002")
    store.spec("SPEC-0004", source_request="REQ-1")
    store.spec("SPEC-0005")
    store.idea("IDEA-001", created="2026-12-01")
    store.idea("IDEA-002")
    store.idea("IDEA-003", req="REQ-1")
    store.idea("IDEA-004", spec="SPEC-0005")
    idx = index(store)
    assert idx.of_spec("Meta-Tools", "SPEC-0001")["idea_id"] == NR
    assert [r["spec_id"] for r in idx.of_idea("IDEA-002")] == ["SPEC-0002", "SPEC-0003"]
    assert idx.of_spec("Meta-Tools", "SPEC-0004")["idea_id"] == "IDEA-003"
    assert idx.of_spec("Meta-Tools", "SPEC-0005")["idea_id"] == "IDEA-004"


def _parent(value):
    return ("parent", value, "none" if value == "none" else "Meta-Tools")


def _epic_prop(value):
    return (":EPIC:", value, "none" if value == "none" else "Meta-Tools")


BREAKDOWN = ("breakdown SPEC-0001", "SPEC-0001", "Meta-Tools")


@pytest.mark.parametrize("parent,epic,listed,sources", [
    ("SPEC-0001", "SPEC-0002", False, [_parent("SPEC-0001"), _epic_prop("SPEC-0002")]),
    ("none", "SPEC-0001", False, [_parent("none"), _epic_prop("SPEC-0001")]),
    ("none", None, True, [_parent("none"), BREAKDOWN]),
    ("SPEC-0001", "none", False, [_parent("SPEC-0001"), _epic_prop("none")]),
    (None, "none", True, [BREAKDOWN, _epic_prop("none")]),
])
def test_epic_conflicts_name_each_source(store, parent, epic, listed, sources):
    store.epic("SPEC-0001", *(["existing IDEA-001"] if listed else []))
    store.epic("SPEC-0002")
    store.spec("SPEC-0003", source_idea="IDEA-001", **({"parent": parent} if parent else {}))
    store.idea("IDEA-001", **({"epic": epic} if epic else {}))
    record = index(store).of_spec("Meta-Tools", "SPEC-0003")
    assert (record["epic"], record["epic_project"]) == ("conflict", "conflict")
    [conflict] = record["conflicts"]
    assert conflict["field"] == "epic"
    assert [(v["source"], v["value"], v["project"]) for v in conflict["values"]] == sources


def test_waits_met_for_each_ref_kind(store):
    board = store.outbox / "boardwright"
    store.spec("SPEC-0001", status="done", source_idea="IDEA-001")
    store.spec("SPEC-0002")
    store.spec("SPEC-0003", depends_on=["SPEC-0001", "SPEC-0002", "SPEC-0099"])
    store.spec("BOARDWRIGHT-0001", where=board, depends_on=["SPEC-0001"])
    store.idea("IDEA-001", state="PROMOTED", spec="SPEC-0001")
    store.idea("IDEA-002", after="IDEA-001 SPEC-0002")
    store.campaign("done-c", state="MERGED", kind="spec", spec_id="SPEC-0001")
    store.campaign("open-c", kind="spec", spec_id="SPEC-0002")
    waiter = store.campaign("w", kind="spec", spec_id="SPEC-0003",
                            after=[{"ref": "done-c", "kind": "campaign"},
                                   {"ref": "open-c", "kind": "campaign"}])
    idx = index(store)
    record = idx.of_campaign(waiter)
    check_shape(record)
    assert {w["ref"]: w["met"] for w in record["waits"]} == {
        "SPEC-0001": True, "SPEC-0002": False, "SPEC-0099": None,
        "done-c": True, "open-c": False}
    [idea] = idx.of_idea("IDEA-002")
    assert {w["ref"]: w["met"] for w in idea["waits"]} == {"IDEA-001": True, "SPEC-0002": False}
    # a bare SPEC id of another project's spec resolves in that project only
    [bare] = idx.of_spec("boardwright", "BOARDWRIGHT-0001")["waits"]
    assert bare["met"] is None and bare["spec_id"] == NR


def test_cross_project_waits(store):
    board = store.outbox / "boardwright"
    store.spec("BOARDWRIGHT-0001", where=board, status="done", source_idea="IDEA-001")
    store.spec("BOARDWRIGHT-0002", where=board)
    store.spec("BOARDWRIGHT-0003", where=board)
    # delivered in the target project's repo only: `_idea_met` must look there
    store.spec("SPEC-0007", where=store.board / "docs" / "specs", status="done")
    store.idea("IDEA-001", state="SPECCED", project="boardwright", spec="BOARDWRIGHT-0001")
    store.idea("IDEA-002", state="SPECCED", project="boardwright", spec="SPEC-0007")
    store.campaign("merged-b", state="MERGED", project="boardwright", kind="spec",
                   spec_id="BOARDWRIGHT-0003")
    store.spec("SPEC-0001", depends_on=["BOARDWRIGHT-0001", "BOARDWRIGHT-0002",
                                        "BOARDWRIGHT-0003"])
    store.idea("IDEA-003", after="IDEA-002")
    waiter = store.campaign("w", kind="spec", spec_id="SPEC-0001",
                            after=[{"ref": "merged-b", "kind": "campaign"}])
    idx = index(store)
    waits = {w["ref"]: w for w in idx.of_campaign(waiter)["waits"]}
    assert {ref: w["met"] for ref, w in waits.items()} == {
        "BOARDWRIGHT-0001": True, "BOARDWRIGHT-0002": False, "BOARDWRIGHT-0003": True,
        "merged-b": True}
    assert {w["project"] for w in waits.values()} == {"boardwright"}
    [wait] = idx.of_idea("IDEA-003")[0]["waits"]
    assert (wait["project"], wait["met"]) == ("boardwright", True)


def test_campaign_wait_takes_its_ids_from_the_target(store):
    store.spec("SPEC-0001", source_idea="IDEA-001")
    store.spec("SPEC-0002")
    store.idea("IDEA-001")
    for cid, fields in (("named", {"kind": "spec", "spec_id": "SPEC-0001"}),
                        ("bare", {"kind": "spec", "spec_id": "SPEC-0002"}),
                        ("merge", {"kind": "merge"})):
        store.campaign(cid, **fields)
    waiter = store.campaign("w", kind="spec", spec_id="SPEC-0099", after=[
        {"ref": ref, "kind": "campaign"} for ref in ("named", "bare", "merge")])
    ids = {w["ref"]: (w["idea_id"], w["spec_id"])
           for w in index(store).of_campaign(waiter)["waits"]}
    assert ids == {"named": ("IDEA-001", "SPEC-0001"), "bare": (NR, "SPEC-0002"),
                   "merge": ("none", "none")}


def test_branch_only_done_spec_is_not_met_until_merged(store):
    worktree = store.root / "wt"
    store.spec("SPEC-0005", where=worktree / "docs" / "specs", status="done")
    store.spec("SPEC-0006", depends_on=["SPEC-0005"])
    store.idea("IDEA-001", state="SPECCED", spec="SPEC-0005")
    store.idea("IDEA-002", after="IDEA-001")
    store.campaign("live", kind="spec", spec_id="SPEC-0005",
                   repo={"worktree": str(worktree), "root": str(store.repo)},
                   spec={"rel_path": "docs/specs/0005-s.md"})
    idx = index(store)
    assert idx.of_spec("Meta-Tools", "SPEC-0005")["spec_id"] == "SPEC-0005"
    [wait] = idx.of_spec("Meta-Tools", "SPEC-0006")["waits"]
    assert wait["met"] is False
    [wait] = idx.of_idea("IDEA-002")[0]["waits"]
    assert wait["met"] is False
    store.campaign("merged", state="MERGED", kind="spec", spec_id="SPEC-0005",
                   created_at="2026-12-21T00:00:00")
    [wait] = index(store).of_spec("Meta-Tools", "SPEC-0006")["waits"]
    assert wait["met"] is True


def test_idea_campaign_keeps_an_unresolved_spec(store):
    store.idea("IDEA-001", spec="SPEC-0888")
    campaign = store.campaign("c", kind="idea", idea={"id": "IDEA-001"})
    idx = index(store)
    assert idx.of_campaign(campaign)["spec_id"] == idx.of_idea("IDEA-001")[0]["spec_id"] == NR


def test_spec_claim_never_overrides_the_specs_own_idea(store):
    store.spec("SPEC-0001", source_idea="IDEA-002")
    store.spec("SPEC-0002", source_idea="none")
    store.spec("SPEC-0003")
    store.idea("IDEA-001", state="SPECCED", spec="SPEC-0001", epic="SPEC-0999")
    store.idea("IDEA-002")
    store.idea("IDEA-003", state="SPECCED", spec="SPEC-0002")
    store.idea("IDEA-004", spec="SPEC-0003")
    store.idea("IDEA-005", spec="SPEC-0003")
    idx = index(store)
    for claimant in ("IDEA-001", "IDEA-003"):
        [record] = idx.of_idea(claimant)
        assert (record["idea_id"], record["spec_id"]) == (claimant, NR)
    assert idx.of_spec("Meta-Tools", "SPEC-0001")["idea_id"] == "IDEA-002"
    assert idx.of_spec("Meta-Tools", "SPEC-0002")["idea_id"] == "none"
    # several claimants: the spec settles on none of them, each still sees it
    assert [r["spec_id"] for r in idx.of_idea("IDEA-005")] == ["SPEC-0003"]
    found = {(f["code"], f["id"]) for f in idx.check()["findings"]}
    assert ("unresolved_epic", "IDEA-001") in found         # the claimant's own links are checked
    assert not any(code == "reused_id_mismatch" for code, _ in found)


def test_bare_parent_resolves_by_where_the_spec_lives(store):
    repo = store.board / "docs" / "specs"
    store.epic("SPEC-0001")
    store.epic("SPEC-0002")
    store.epic("SPEC-0001", where=repo)
    store.idea("IDEA-001", project="boardwright")
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright", parent="SPEC-0001",
               source_idea="IDEA-001")
    store.spec("SPEC-0005", where=repo, parent="SPEC-0001")
    store.spec("SPEC-0006", where=repo, parent="SPEC-0002")     # only Meta-Tools has it
    idx = index(store)
    for sid in ("BOARDWRIGHT-0001", "SPEC-0005"):
        record = idx.of_spec("boardwright", sid)
        assert (record["epic"], record["epic_project"]) == ("SPEC-0001", "boardwright")
    assert idx.of_spec("boardwright", "SPEC-0006")["epic"] == NR


def test_breakdown_line_with_a_reused_id_links_by_the_date_rule(store):
    store.epic("SPEC-0001", "existing IDEA-001")
    store.idea("IDEA-001", state="PROMOTED", created="2026-12-01")
    store.idea("IDEA-001", created="2027-01-05")                # the id, reused after the epic
    [member] = index(store).epic_members("Meta-Tools", "SPEC-0001")
    assert member["state"] == "finished"


def test_bare_spec_claimed_back_by_the_internal_spec(store):
    store.spec("SPEC-0001", source_idea="IDEA-001")
    store.spec("SPEC-0001", where=store.board / "docs" / "specs")
    store.idea("IDEA-001", state="SPECCED", project="boardwright", spec="SPEC-0001")
    idx = index(store)
    [record] = idx.of_idea("IDEA-001")
    assert (record["project"], record["spec_id"]) == ("Meta-Tools", "SPEC-0001")
    assert idx.of_spec("boardwright", "SPEC-0001")["idea_id"] == NR


def test_secondary_claimant_is_not_a_second_member(store):
    store.epic("SPEC-0001")
    store.spec("SPEC-0002", source_idea="IDEA-001", parent="SPEC-0001")
    store.spec("SPEC-0003", source_idea="IDEA-001", parent="none")
    store.idea("IDEA-001")
    store.idea("IDEA-002", state="PROMOTED", spec="SPEC-0002", epic="SPEC-0001")
    store.idea("IDEA-003", spec="SPEC-0003", epic="SPEC-0001")  # its spec is not in the epic
    members = index(store).epic_members("Meta-Tools", "SPEC-0001")
    assert [(m["record"]["idea_id"], m["record"]["spec_id"]) for m in members] == [
        ("IDEA-001", "SPEC-0002"), ("IDEA-003", NR)]


def test_bad_sources_never_raise(store, monkeypatch):
    store.spec("SPEC-0001", status="superseded")
    store.spec("SPEC-0002", supersedes=5)
    store.spec("SPEC-0003", depends_on=["SPEC-0001"])
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright", source_idea="IDEA-001")
    store.idea("IDEA-001", project="boardwright")
    assert not index(store).unreadable
    copy = store.spec("BOARDWRIGHT-0001", where=store.board / "docs" / "specs")
    copy.write_text("---\nid: [unclosed\n---\n")
    idx = index(store)
    assert idx.unreadable
    assert idx.of_spec("boardwright", "BOARDWRIGHT-0001")["idea_id"] == "IDEA-001"
    [wait] = idx.of_spec("Meta-Tools", "SPEC-0003")["waits"]
    assert wait["met"] is False
    idx.check()

    def missing(_cfg):
        raise ValueError("no specs directory")

    monkeypatch.setattr(ID, "_specs_dir", missing)
    idx = index(store)
    assert idx.unreadable and idx.of_spec("Meta-Tools", "SPEC-0003")["spec_id"] == NR
    idx.check()


def test_dropped_members(store):
    store.epic("SPEC-0001")
    store.spec("SPEC-0002", status="rejected", parent="SPEC-0001")
    store.spec("SPEC-0003", status="superseded", parent="SPEC-0001")
    store.idea("IDEA-001", state="DROPPED", epic="SPEC-0001")
    members = index(store).epic_members("Meta-Tools", "SPEC-0001")
    assert [m["state"] for m in members] == ["dropped"] * 3


def test_spec_write_reads_none_as_no_link():
    fm = {"id": "SPEC-0001", "status": "proposed", "owner": "user", "parent": "none"}
    idea = {"id": "IDEA-001"}
    assert SW._front_matter_problems({**fm, "source_idea": "IDEA-001"}, "SPEC-0001", idea) == []
    request = {"request_only": True, "source_request": "REQ-01234567"}
    assert SW._front_matter_problems(           # SPEC-0707: request-only takes no line at all
        {**fm, "source_request": "REQ-01234567"}, "SPEC-0001", request) == []
    part = {"id": "SPEC-0002", "status": "proposed", "source_idea": "none"}
    expected = {**part, "kind": None, "supersedes": [], "depends_on": []}
    assert SW._split_problems({**part, "parent": "none"}, expected) == []
    assert SW._split_problems({**part, "parent": "none"}, {**expected, "parent": "none"}) == []


def test_spec_lint_accepts_none(store, monkeypatch):
    spec = importlib.util.spec_from_file_location("lint_1673", ROOT / "tools" / "spec_lint.py")
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    body = "".join(f"## {name}\n\ntext\n\n" for name in lint.REQUIRED_SECTIONS)
    store.spec("SPEC-0001", body=body, owner="user", parent="none", source_idea="none")
    monkeypatch.setattr(lint, "SPECS", store.specs)
    problems = lint.validate(lint.load_specs())     # the ledger check reads the real ledger
    assert [p for p in problems if not p.startswith("LEDGER.md")] == []


def test_spec_schema_accepts_parent_none():
    fm = {"id": "SPEC-0001", "title": "t", "status": "proposed", "owner": "user",
          "created": "2026-12-20", "parent": "none", "source_idea": "none"}
    assert SW._schema_problems(ROOT, fm) == []
    # the schema was really applied: without jsonschema or the file the check returns nothing
    [problem] = SW._schema_problems(ROOT, {**fm, "parent": "nope"})
    assert "parent" in problem


def test_roadmap_reads_none_as_no_link(store):
    path = store.spec("SPEC-0001", status="done", parent="none", source_idea="none")
    assert RV._closed_fields(path.read_text())["parent"] == "none"     # the fast path still holds
    rows = {"SPEC-0001": {"parent": None}}
    RV._parents(store.specs, {"SPEC-0001": ({"parent": "none"}, "")}, rows, {"SPEC-0001"})
    assert rows["SPEC-0001"]["parent"] is None


def test_cross_project_fixture(store):
    store.spec("SPEC-0001", source_idea="IDEA-1600")
    store.idea("IDEA-1600")
    store.idea("IDEA-1608", project="boardwright", after="IDEA-1600")
    store.spec("BOARDWRIGHT-0002", where=store.outbox / "boardwright", source_idea="IDEA-1608")
    record = index(store).of_spec("boardwright", "BOARDWRIGHT-0002")
    assert record["project"] == "boardwright" and record["idea_id"] == "IDEA-1608"
    [wait] = record["waits"]
    assert (wait["idea_id"], wait["spec_id"], wait["met"]) == ("IDEA-1600", "SPEC-0001", False)


def test_spec_0651_fixture(store):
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
    members = index(store).epic_members("Meta-Tools", "SPEC-0651")
    assert len(members) == 10
    assert sum(m["state"] == "finished" for m in members) == 6
    waits = {m["record"]["idea_id"]: m["record"]["waits"]
             for m in members if m["state"] == "open"}
    assert waits.pop("IDEA-1630") == NR
    assert sorted(waits) == ["IDEA-1132", "IDEA-1217", "IDEA-1337"]
    for [wait] in waits.values():
        assert (wait["ref"], wait["met"]) == ("IDEA-1630", False)


def test_loads_once_without_load_tasks(store, monkeypatch):
    store.spec("SPEC-0001", source_idea="IDEA-001", depends_on=["SPEC-0001"])
    store.idea("IDEA-001")
    store.idea("IDEA-002", after="IDEA-001")
    calls = []
    real = ID.idea_heads
    monkeypatch.setattr(ID, "idea_heads", lambda *a: calls.append(1) or real(*a))
    monkeypatch.setattr(ORG, "load_tasks", lambda *a, **k: pytest.fail("load_tasks"))
    idx = index(store)
    idx.of_idea("IDEA-002"), idx.of_spec("Meta-Tools", "SPEC-0001"), idx.check()
    assert len(calls) == 1


def test_unreadable_sources_read_not_recorded(store):
    store.spec("SPEC-0001").write_text("---\nid: [unclosed\n---\n")
    store.spec("SPEC-0002", source_idea="IDEA-001")
    (store.org / "ideas.org").write_bytes(b"\xff\xfe not utf-8")
    store.campaign("bad", kind="spec", spec_id="SPEC-0001")
    (store.root / "data" / "agentic" / "campaigns" / "bad" / "state.json").write_text("{")
    idx = index(store)
    for sid in ("SPEC-0001", "SPEC-0002"):
        record = idx.of_spec("Meta-Tools", sid)
        check_shape(record)
        assert record["idea_id"] == NR
    assert idx.of_idea("IDEA-001")[0]["project"] == NR
    idx.check()


def test_none_is_never_an_id(store):
    for sid in ("SPEC-0001", "SPEC-0002"):
        store.spec(sid, parent="none", source_idea="none",
                   body=f"## Split remainders\n\n- Leftover of {sid} — scope\n")
    specs = specmeta.read_spec_map(sorted(store.specs.glob("*.md")))
    assert specmeta.open_remainders("none", specs) == []
    assert link_value({"parent": " None "}, "parent") is None
    assert link_value({"parent": "SPEC-0001"}, "parent") == "SPEC-0001"
    store.idea("IDEA-001", epic="none", after="none")
    [record] = index(store).of_idea("IDEA-001")
    assert (record["epic"], record["waits"]) == ("none", "none")
    ORG.invalidate_tasks_cache()
    [task] = [t for t in ORG.load_tasks(store.cfg) if t.properties.get("ID") == "IDEA-001"]
    assert task.epic is None and OW.parse_after_refs(task.properties.get("AFTER")) == []


def test_idea_after_none_and_epic_none(store, monkeypatch, capsys):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: store.cfg)
    a = OW.add_idea(store.cfg, "idea a")[2]
    b = OW.add_idea(store.cfg, "idea b")[2]

    def run(*args):
        return CliRunner().invoke(cli, ["idea", *args])

    def prop(name):
        ORG.invalidate_tasks_cache()
        return next(t for t in ORG.load_tasks(store.cfg)
                    if t.properties.get("ID") == a).properties.get(name)

    for extra in (["--add", b], ["--set", b], ["--remove", b], ["--clear"]):
        assert run("after", a, "--none", *extra).exit_code == 2
    assert run("after", a, "--none").exit_code == 0 and prop("AFTER") == "none"
    assert run("after", a, "--remove", b).exit_code == 0 and prop("AFTER") == "none"
    assert run("after", a, "--add", b).exit_code == 0 and prop("AFTER") == b
    result = run("epic", a, "--set", "none")
    assert result.exit_code == 0 and "unknown epic" not in result.output
    assert "unknown epic" not in capsys.readouterr().err and prop("EPIC") == "none"


def test_link_fields_are_read_through_spec_links():
    """Source guard: a new direct read of a link field must use `spec_links`."""
    pattern = re.compile(r"""(\.get\(|\[)["'](source_idea|parent|EPIC)["']""")
    allowed = {             # (file, text on the line): not a front-matter read, or a write
        "agentic/cli_campaign.py": ("node[",), "agentic/flow.py": ('n["parent"]', 'c["parent"]'),
        "agentic/roadmap_view.py": ('rows[sid]["parent"] =',),
        "report.py": ('row["parent"] =',), "tui/model.py": ('row.get("parent")',),
        "agentic/queue.py": ('expected["parent"] =',),
        "agentic/spec_write.py": ("got {fm.get(", 'repr(expected["parent"])'),
    }
    source = ROOT / "src" / "nightwright"
    bad = []
    for path in [*source.rglob("*.py"), ROOT / "tools" / "spec_lint.py"]:
        rel = path.relative_to(source).as_posix() if path.is_relative_to(source) else path.name
        if rel == "spec_links.py":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if pattern.search(line) and not any(s in line for s in allowed.get(rel, ())):
                bad.append(f"{rel}:{number}: {line.strip()}")
    assert not bad, bad


# ---- SPEC-0807: an epic in another project's repo -------------------------------------------------

@pytest.mark.parametrize("local", [False, True], ids=["no-local-spec", "local-non-epic"])
def test_a_qualified_parent_epic_and_breakdown_agree(store, local):
    board = store.board / "docs" / "specs"
    store.epic("SPEC-0785", "existing IDEA-001")
    if local:
        store.spec("SPEC-0785", where=board)
    store.idea("IDEA-001", project="boardwright", epic="SPEC-0785")
    store.spec("SPEC-0002", where=board, source_idea="IDEA-001", parent="Meta-Tools/SPEC-0785")
    idx = index(store)
    record = idx.of_spec("boardwright", "SPEC-0002")
    assert (record["epic_project"], record["epic"]) == ("Meta-Tools", "SPEC-0785")
    assert not [f for f in idx.check()["findings"] if f["code"] == "conflicting_epic"]


def test_a_breakdown_line_picks_between_two_epics_of_one_number(store):
    store.epic("SPEC-0785", "existing IDEA-001")
    store.epic("SPEC-0785", where=store.board / "docs" / "specs")
    store.idea("IDEA-001", project="boardwright", epic="SPEC-0785")
    idx = index(store)
    task = idx.ideas["IDEA-001"][0]
    sources = ID.idea_epic_sources(idx, task, "SPEC-0785")          # the queue's link check
    assert ID.epic_fault(idx, sources) == ""
    assert {s["project"] for s in sources} == {"Meta-Tools"}
    assert idx.of_idea("IDEA-001")[0]["epic_project"] == "Meta-Tools"
    repair = SimpleNamespace(index=idx, _home=lambda t: "boardwright")
    assert LR.Plan._idea_ref(repair, task, "SPEC-0785") == ("Meta-Tools", "SPEC-0785")


def test_a_breakdown_line_picks_the_epic_of_an_outbound_spec_s_bare_parent(store):
    store.epic("SPEC-0785", "existing IDEA-001")
    store.epic("SPEC-0785", where=store.board / "docs" / "specs")
    store.idea("IDEA-001", project="boardwright")
    store.spec("BOARDWRIGHT-0003", where=store.outbox / "boardwright", source_idea="IDEA-001",
               parent="SPEC-0785")
    idx = index(store)
    record = idx.of_spec("boardwright", "BOARDWRIGHT-0003")
    assert (record["epic_project"], record["epic"]) == ("Meta-Tools", "SPEC-0785")
    spec = idx.specs["boardwright", "BOARDWRIGHT-0003"]
    repair = SimpleNamespace(index=idx, spec_ideas={spec.key: [idx.ideas["IDEA-001"][0]]},
                             _home=lambda t: "boardwright")
    assert LR.Plan._parent_ref(repair, spec, "SPEC-0785") == ("Meta-Tools", "SPEC-0785")
