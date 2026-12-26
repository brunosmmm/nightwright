"""SPEC-0677: the identity resolver, the literal `none` and its readers."""
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from identity_fixtures import Store
from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import specmeta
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
    for state, kind in (({"kind": "merge"}, "merge"), ({"kind": "split"}, "merge"),
                        ({"kind": "revert"}, "repair"), ({"kind": "fixforward"}, "repair"),
                        ({"kind": "spec", "spec_id": "SPEC-0001"}, "work")):
        record = idx.of_campaign({"id": "c", "state": "QUEUED", **state})
        check_shape(record)
        assert record["kind"] == kind and record["project"] == "Meta-Tools"
        if kind != "work":
            assert [record[k] for k in ("epic", "idea_id", "spec_id")] == ["none"] * 3
    record = idx.of_spec("Meta-Tools", "SPEC-0001")
    assert (record["epic"], record["idea_id"], record["waits"]) == ("none", "none", "none")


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


@pytest.mark.parametrize("parent,epic,listed", [
    ("SPEC-0001", "SPEC-0002", False),
    ("none", "SPEC-0001", False),
    ("none", None, True),
    ("SPEC-0001", "none", False),
    (None, "none", True),
])
def test_epic_conflicts_name_each_source(store, parent, epic, listed):
    store.epic("SPEC-0001", *(["existing IDEA-001"] if listed else []))
    store.epic("SPEC-0002")
    store.spec("SPEC-0003", source_idea="IDEA-001", **({"parent": parent} if parent else {}))
    store.idea("IDEA-001", **({"epic": epic} if epic else {}))
    record = index(store).of_spec("Meta-Tools", "SPEC-0003")
    assert (record["epic"], record["epic_project"]) == ("conflict", "conflict")
    [conflict] = record["conflicts"]
    assert conflict["field"] == "epic" and len(conflict["values"]) == 2
    assert all(v["value"] and v["project"] and v["source"] for v in conflict["values"])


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
        store.spec(sid, parent="none", source_idea="none")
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
