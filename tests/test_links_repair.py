"""SPEC-0683: `nw links repair` and `nw links restore`."""
import json
import os
import shutil

import pytest
from click.testing import CliRunner

from identity_fixtures import Store
from nightwright import links_repair as LR
from nightwright.cli import cli

pytestmark = pytest.mark.fast


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(tmp_path)
    (store.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: store.cfg)
    monkeypatch.chdir(tmp_path)
    return store


def run(*args):
    return CliRunner().invoke(cli, ["links", *args])


def plan(*args):
    result = run("repair", "--json", *args)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def apply(*args):
    return plan("--yes", *args)


def changed(doc):
    return {(c["id"], c["field"]): c["value"] for c in doc["changes"]}


def skipped(doc):
    return {(s["id"], s["field"]): s["reason"] for s in doc["skipped"]}


def snapshot(store):
    return {p: p.read_bytes() for p in store.root.rglob("*")
            if p.is_file() and not p.name.endswith(".lock")
            and not {"link-repair", "backups", "cache"} & set(p.parts)}


def board_outbox(store):
    return store.outbox / "boardwright"


def campaign(store, cid, spec_id, *, state="MERGED", **fields):
    return store.campaign(cid, state=state, spec_id=spec_id, **fields)


def state_of(store, cid):
    path = store.root / "data" / "agentic" / "campaigns" / cid / "state.json"
    return json.loads(path.read_text())


def test_every_source_fills_its_link(store):
    store.spec("SPEC-0001", parent="none")                          # claimed by :SPEC:
    store.idea("IDEA-001", spec="SPEC-0001")
    store.spec("SPEC-0002", parent="none")                          # named by a campaign
    store.idea("IDEA-002")
    campaign(store, "c-2", "SPEC-0002", idea={"id": "IDEA-002"})
    store.spec("SPEC-0003", parent="none", source_idea="IDEA-003")  # campaign from the spec
    store.idea("IDEA-003")
    campaign(store, "c-3", "SPEC-0003")
    campaign(store, "c-1", "SPEC-0001")                             # campaign from the claim
    store.spec("SPEC-0004", parent="none", source_request="REQ-4")  # campaign from the request
    store.idea("IDEA-004", req="REQ-4")
    campaign(store, "c-4", "SPEC-0004")
    store.spec("SPEC-0005")                                         # nothing names it
    doc = plan()
    got = changed(doc)
    assert got[("SPEC-0001", "source_idea")] == "IDEA-001"
    assert got[("SPEC-0002", "source_idea")] == "IDEA-002"
    assert got[("c-1", "idea.id")] == "IDEA-001"
    assert got[("c-3", "idea.id")] == "IDEA-003"
    assert got[("c-4", "idea.id")] == "IDEA-004"
    assert got[("IDEA-001", ":PROJECT:")] == "Meta-Tools"           # from its spec
    assert got[("IDEA-002", ":PROJECT:")] == "Meta-Tools"           # from its campaign
    assert got[("SPEC-0005", "source_idea")] == got[("SPEC-0005", "parent")] == "none"
    assert ("SPEC-0004", "source_idea") not in got                  # never beside source_request
    assert doc["summary"]["campaign_idea"] == {"both": 0, "spec": 2, "idea": 1, "none": 0,
                                               "conflict": 0}
    assert doc["schema"] == "nw.links.repair.v1"
    assert all(os.path.isabs(c["path"]) and c["sources"] for c in doc["changes"])


def test_skip_reasons_write_nothing(store):
    store.spec("SPEC-0001", source_idea="IDEA-001", parent="none")  # spec vs :SPEC:
    store.idea("IDEA-001")
    store.idea("IDEA-002", spec="SPEC-0001")
    campaign(store, "c-conflict", "SPEC-0001")
    store.spec("SPEC-0002", created="2026-01-01")                   # claimant fails the date rule
    store.idea("IDEA-003", spec="SPEC-0002", epic="SPEC-0009")
    campaign(store, "c-reused", "SPEC-0002")
    store.spec("SPEC-0003", source_idea="IDEA-004", parent="none", created="2026-01-01")
    store.idea("IDEA-004")                                          # spec's idea fails the rule
    store.idea("IDEA-005", spec="SPEC-0003", created="2025-12-01")
    campaign(store, "c-misnamed", "SPEC-0003")
    store.spec("SPEC-0004", source_idea="none", parent="none")
    campaign(store, "c-none", "SPEC-0004")
    doc = plan()
    got, why = changed(doc), skipped(doc)
    assert why[("c-conflict", "idea.id")] == "conflict"
    assert why[("c-reused", "idea.id")] == "reused_id"
    assert why[("c-misnamed", "idea.id")] == "reused_id"
    assert why[("c-none", "idea.id")] == "no_source"
    assert why[("SPEC-0002", "source_idea")] == why[("SPEC-0002", "parent")] == "reused_id"
    assert not [k for k in got if k[0] == "SPEC-0002" or k[0].startswith("c-")]
    assert why[("IDEA-002", ":EPIC:")] == "no_source"
    counts = doc["summary"]["campaign_idea"]
    assert counts["conflict"] == 1 and counts["none"] == 3


def test_two_claimants_are_a_conflict(store):
    store.spec("SPEC-0001")
    store.idea("IDEA-001", spec="SPEC-0001", epic="none")
    store.idea("IDEA-002", spec="SPEC-0001")
    doc = plan()
    assert skipped(doc)[("SPEC-0001", "source_idea")] == "conflict"
    assert ("SPEC-0001", "source_idea") not in changed(doc)


def members(store):
    store.epic("SPEC-0100", "existing IDEA-003", "SPEC-0004 — the older form",
               source_idea="none")
    store.spec("SPEC-0001", source_idea="IDEA-001", parent="SPEC-0100")   # `parent` only
    store.idea("IDEA-001", project="Meta-Tools")
    store.spec("SPEC-0002", source_idea="IDEA-002")                       # `:EPIC:` only
    store.idea("IDEA-002", project="Meta-Tools", epic="SPEC-0100")
    store.spec("SPEC-0003", source_idea="IDEA-003")                       # Breakdown by idea
    store.idea("IDEA-003", project="Meta-Tools")
    store.spec("SPEC-0004", source_idea="IDEA-004")                       # Breakdown by spec id
    store.idea("IDEA-004", project="Meta-Tools")
    store.spec("SPEC-0005", source_idea="IDEA-005", parent="SPEC-0100")   # two specs, one idea
    store.spec("SPEC-0006", source_idea="IDEA-005")
    store.idea("IDEA-005", project="Meta-Tools")


def test_epic_members_get_both_sides_and_bodies_stay(store):
    members(store)
    body = "## Context\n\n---\nparent:\n"
    path = store.spec("SPEC-0007", source_idea="IDEA-001", body=body)
    before = path.read_bytes()
    got = changed(apply())
    for spec in ("SPEC-0002", "SPEC-0003", "SPEC-0004", "SPEC-0006", "SPEC-0007"):
        assert got[(spec, "parent")] == "SPEC-0100", spec
    for idea in ("IDEA-001", "IDEA-003", "IDEA-004", "IDEA-005"):
        assert got[(idea, ":EPIC:")] == "SPEC-0100", idea
    assert ("SPEC-0100", "parent") not in got
    assert path.read_bytes() == before.replace(b"\n---\n##", b"\nparent: SPEC-0100\n---\n##")


def test_two_epics_and_an_unknown_epic(store):
    store.epic("SPEC-0100", "existing IDEA-001", source_idea="none")
    store.epic("SPEC-0101", "SPEC-0001 — listed here", source_idea="none")
    store.spec("SPEC-0001", source_idea="IDEA-001")
    store.idea("IDEA-001", project="Meta-Tools")
    store.spec("SPEC-0002", source_idea="IDEA-002", parent="SPEC-0404")
    store.spec("SPEC-0003", source_idea="IDEA-002")
    store.idea("IDEA-002", project="Meta-Tools")
    doc = plan()
    why = skipped(doc)
    assert why[("SPEC-0001", "parent")] == why[("IDEA-001", ":EPIC:")] == "conflict"
    assert why[("SPEC-0003", "parent")] == why[("IDEA-002", ":EPIC:")] == "unexpressible"
    assert not {("SPEC-0001", "parent"), ("SPEC-0003", "parent")} & set(changed(doc))


def test_live_records_are_never_written(store):
    worktree = store.root / "wt"
    branch = store.spec("SPEC-0001", where=worktree / "docs" / "specs")
    base = store.spec("BOARDWRIGHT-0001", where=board_outbox(store))
    copy = store.spec("BOARDWRIGHT-0001", where=store.board / "docs" / "specs")
    store.idea("IDEA-001", spec="SPEC-0001")
    store.idea("IDEA-002", spec="BOARDWRIGHT-0001")
    store.campaign("c-live", state="IMPLEMENTING", spec_id="SPEC-0001",
                   repo={"worktree": str(worktree), "root": str(store.repo)},
                   spec={"rel_path": "docs/specs/0001-s.md"})
    store.campaign("c-board", state="QUEUED", spec_id="BOARDWRIGHT-0001", project="boardwright",
                   idea={"id": "IDEA-002"})
    before = [p.read_bytes() for p in (branch, base, copy)]
    doc = apply("--include-checkouts")
    assert doc["changes"] == []
    why = skipped(doc)
    for key in (("SPEC-0001", "source_idea"), ("BOARDWRIGHT-0001", "source_idea"),
                ("BOARDWRIGHT-0001", "parent"), ("c-live", "idea.id"), ("IDEA-001", ":PROJECT:"),
                ("IDEA-002", ":EPIC:")):
        assert why[key] == "live_campaign", key
    assert [p.read_bytes() for p in (branch, base, copy)] == before


def test_checkouts_and_only(store):
    base = store.spec("BOARDWRIGHT-0001", where=board_outbox(store))
    copy = store.spec("BOARDWRIGHT-0001", where=store.board / "docs" / "specs")
    store.spec("SPEC-0001")
    store.idea("IDEA-001")
    doc = plan()
    assert {s["reason"] for s in doc["skipped"]
            if s["kind"] == "checkout"} == {"foreign_checkout"}
    assert {c["kind"] for c in doc["changes"]} == {"internal", "outbox"}
    untouched = copy.read_bytes()
    assert {c["kind"] for c in apply("--only", "outbox")["changes"]} == {"outbox"}
    assert b"source_idea: none" in base.read_bytes() and copy.read_bytes() == untouched
    assert b"source_idea" not in (store.specs / "0001-s.md").read_bytes()
    assert {c["kind"] for c in apply("--include-checkouts", "--only", "outbox")["changes"]} \
        == {"checkout"}
    assert b"source_idea: none" in copy.read_bytes()
    assert run("repair", "--only", "nope").exit_code == 2


def everything(store):
    members(store)
    store.spec("BOARDWRIGHT-0001", where=board_outbox(store), status="done", updated="2026-01-02")
    store.idea("IDEA-006", spec="BOARDWRIGHT-0001", updated="[2026-12-02 Wed 10:00]")
    campaign(store, "c-6", "BOARDWRIGHT-0001", project="boardwright",
             updated_at="2026-12-21T00:00:00", idea={"summary": "kept"}, extra=[1])


def test_writes_preserve_and_a_second_run_is_empty(store):
    everything(store)
    spec = board_outbox(store) / "BOARDWRIGHT-0001-s.md"
    before, state = spec.read_bytes(), state_of(store, "c-6")
    untouched = snapshot(store)
    plan()
    assert run("repair").exit_code == 0 and "plan only" in run("repair").output
    assert snapshot(store) == untouched and not (store.root / "data" / "link-repair").exists()

    doc = apply()
    assert doc["failed"] == [] and doc["backup"]
    assert spec.read_bytes() == before.replace(
        b"\n---\n", b"\nsource_idea: IDEA-006\nparent: none\n---\n")
    ideas = (store.org / "ideas.org").read_text()
    assert ideas.count(":UPDATED:") == 1 and ":UPDATED: [2026-12-02 Wed 10:00]" in ideas
    assert ":PROJECT: boardwright" in ideas
    after = state_of(store, "c-6")
    assert after == {**state, "idea": {"summary": "kept", "id": "IDEA-006",
                                       "heading": "IDEA-006"}}
    again = apply()
    assert again["changes"] == [] and again["backup"] is None
    assert len(list((store.root / "data" / "link-repair").iterdir())) == 1


def test_restore(store):
    everything(store)
    before = snapshot(store)
    backup = apply()["backup"]
    written = snapshot(store)
    assert run("restore", backup).exit_code == 0 and snapshot(store) == written
    result = run("restore", backup, "--yes")
    assert result.exit_code == 0, result.output
    assert {p: b for p, b in snapshot(store).items() if p in before} == before

    backup = apply()["backup"]
    edited = store.specs / "0002-s.md"
    edited.write_bytes(edited.read_bytes() + b"later\n")
    kept = edited.read_bytes()
    result = run("restore", backup, "--yes")
    assert result.exit_code == 1 and str(edited) in result.output
    assert edited.read_bytes() == kept
    assert {p: b for p, b in snapshot(store).items() if p in before and p != edited} \
        == {p: b for p, b in before.items() if p != edited}


@pytest.mark.parametrize("fail_on", ["spec", "idea", "campaign"])
def test_restore_after_a_failed_write(store, monkeypatch, fail_on):
    everything(store)
    before = snapshot(store)
    with monkeypatch.context() as patch:
        if fail_on == "idea":
            def boom(*a, **kw):
                raise OSError("disk full")
            patch.setattr(LR.OW, "set_property", boom)
        else:
            real = LR._replace
            name = "state.json" if fail_on == "campaign" else "BOARDWRIGHT-0001-s.md"

            def replace(path, data, **kw):
                if path.name == name and "link-repair" not in path.parts:
                    raise OSError("disk full")
                real(path, data, **kw)
            patch.setattr(LR, "_replace", replace)
        result = run("repair", "--json", "--yes")
    assert result.exit_code == 1, result.output
    doc = json.loads(result.output)
    assert doc["failed"] and doc["backup"]
    assert run("restore", doc["backup"], "--yes").exit_code == 0
    assert {p: b for p, b in snapshot(store).items() if p in before} == before


@pytest.mark.parametrize("break_it", ["spec", "state", "root", "context", "ideas"])
def test_refuses_when_a_source_cannot_be_read(store, monkeypatch, break_it):
    store.spec("SPEC-0001")
    store.idea("IDEA-001")
    if break_it == "spec":
        store.spec("SPEC-0002").write_text("---\nid: [unclosed\n---\n")
    elif break_it == "state":
        store.campaign("c-bad")
        (store.root / "data/agentic/campaigns/c-bad/state.json").write_text("{")
    elif break_it == "root":
        shutil.rmtree(store.board)
    elif break_it == "context":
        def broken(cfg, project):
            raise ValueError("no context")
        monkeypatch.setattr("nightwright.identity.resolve_research_context", broken)
    else:
        (store.org / "ideas.org").write_text("")
    before = snapshot(store)
    result = run("repair", "--yes")
    assert result.exit_code == 1, result.output
    assert "nothing written" in result.output and "unreadable source: " in result.output
    assert snapshot(store) == before
    assert not (store.root / "data" / "link-repair").exists()
    assert run("repair").exit_code == 0


def test_add_keys_replaces_only_an_empty_line():
    data = b"---\r\nid: X\r\nsource_idea:\r\n---\r\nbody\n"
    assert LR.add_keys(data, {"source_idea": "none", "parent": "none"}) == \
        b"---\r\nid: X\r\nsource_idea: none\r\nparent: none\r\n---\r\nbody\n"
    for bad in (b"no front matter\n", b"---\nsource_idea: IDEA-001\n---\n"):
        with pytest.raises(ValueError):
            LR.add_keys(bad, {"source_idea": "none"})


def test_breakdown_line_that_fails_the_date_rule_blocks_none(store):
    store.epic("SPEC-0100", "existing IDEA-001", source_idea="none", created="2026-01-01")
    store.spec("SPEC-0001", source_idea="IDEA-001")
    store.idea("IDEA-001", project="Meta-Tools")                    # created after the epic
    doc = plan()
    why = skipped(doc)
    assert why[("SPEC-0001", "parent")] == why[("IDEA-001", ":EPIC:")] == "reused_id"
    assert ("SPEC-0001", "parent") not in changed(doc)
