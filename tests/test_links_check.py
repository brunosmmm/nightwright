"""SPEC-0677: `nw links check`."""
import json

import pytest
from click.testing import CliRunner

from identity_fixtures import Store
from nightwright.cli import cli

pytestmark = pytest.mark.fast


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: store.cfg)
    return store


def run(*args):
    return CliRunner().invoke(cli, ["links", "check", *args])


def broken(store):
    store.epic("SPEC-0001", "existing IDEA-009", parent="none", source_idea="none")
    store.epic("SPEC-0002", "existing IDEA-009", parent="none", source_idea="none")
    store.spec("SPEC-0003")                                             # missing idea, epic
    store.spec("SPEC-0004", source_idea="IDEA-404", parent="SPEC-0404")
    store.spec("SPEC-0005", source_idea="IDEA-005", parent="none", created="2026-01-01",
               depends_on=["SPEC-0999"])
    store.idea("IDEA-005")
    store.idea("IDEA-006", spec="SPEC-0888", epic="none")   # its `SPEC-` id makes it Meta-Tools
    store.idea("IDEA-010", epic="none")                     # no :PROJECT:, no work
    store.idea("IDEA-009", project="Meta-Tools")
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright")
    for iid, state in (("IDEA-007", "PROMOTED"), ("IDEA-008", "DROPPED")):     # closed: not listed
        store.idea(iid, state=state, spec="SPEC-0777", epic="SPEC-0778", after="IDEA-999")


def test_every_code_json_and_writes_nothing(store):
    broken(store)

    def snapshot():
        return {p: p.read_bytes() for p in store.root.rglob("*") if p.is_file()}

    before = snapshot()
    result = run("--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["schema"] == "nw.links.v1"
    found = {(f["code"], f["id"]) for f in doc["findings"]}
    assert {("missing_project", "IDEA-010"), ("missing_idea", "SPEC-0003"),
            ("missing_epic", "SPEC-0003"), ("unresolved_idea", "SPEC-0004"),
            ("unresolved_epic", "SPEC-0004"), ("unresolved_spec", "IDEA-006"),
            ("unresolved_wait", "SPEC-0005"), ("reused_id_mismatch", "SPEC-0005"),
            ("conflicting_epic", "IDEA-009")} <= found
    assert ("missing_project", "IDEA-006") not in found                 # SPEC-0849
    explained = {("missing_idea", "SPEC-0004"), ("missing_epic", "SPEC-0004"),
                 ("missing_idea", "SPEC-0005"), ("missing_epic", "IDEA-009")}
    assert not explained & found
    assert not {"IDEA-007", "IDEA-008"} & {ident for _code, ident in found}
    assert all(f["project"] and f["id"] and f["source"] for f in doc["findings"])
    conflict = next(f for f in doc["findings"] if f["code"] == "conflicting_epic")
    assert "Breakdown line" in conflict["detail"]
    assert doc["summary"]["waits_not_recorded"] > 0
    assert snapshot() == before


def test_project_strict_and_text(store):
    broken(store)
    result = run("--project", "boardwright", "--json")
    findings = json.loads(result.output)["findings"]
    assert findings and {f["project"] for f in findings} == {"boardwright"}
    assert run().exit_code == 0 and "broken link(s)" in run().output
    assert run("--strict").exit_code == 1
    assert run("--project", "nope").exit_code == 1


def test_missing_epic_by_project(store):
    """SPEC-0850: a missing epic is a finding only for nightwright's own or an unknown project."""
    store.spec("SPEC-0001", source_idea="none")
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright", source_idea="none")
    store.idea("IDEA-001", project="Meta-Tools")
    store.idea("IDEA-002", project="boardwright")
    store.idea("IDEA-003")                                              # no :PROJECT:
    store.idea("IDEA-004", project="boardwright", epic="SPEC-0404")
    store.epic("SPEC-0002", "existing IDEA-005", parent="none", source_idea="none")
    store.idea("IDEA-005", project="boardwright", epic="none")
    found = {(f["code"], f["id"]) for f in json.loads(run("--json").output)["findings"]}
    assert {i for code, i in found if code == "missing_epic"} == {"SPEC-0001", "IDEA-001",
                                                                  "IDEA-003"}
    assert {("unresolved_epic", "IDEA-004"), ("conflicting_epic", "IDEA-005")} <= found


def test_idea_claim_that_fails_the_date_rule(store):
    store.spec("SPEC-0001", source_idea="none", parent="none", created="2026-01-01")
    store.idea("IDEA-001", state="SPECCED", spec="SPEC-0001", project="Meta-Tools", epic="none")
    findings = json.loads(run("--json").output)["findings"]
    assert [(f["code"], f["id"]) for f in findings] == [("reused_id_mismatch", "IDEA-001")]


def test_closed_idea_listed_by_two_breakdowns(store):
    for sid in ("SPEC-0001", "SPEC-0002"):
        store.epic(sid, "existing IDEA-001", parent="none", source_idea="none")
    store.idea("IDEA-001", state="PROMOTED", project="Meta-Tools")     # not an open item
    [finding] = json.loads(run("--json").output)["findings"]
    assert (finding["code"], finding["id"]) == ("conflicting_epic", "IDEA-001")
    assert "SPEC-0001, SPEC-0002" in finding["detail"]


def test_project_named_only_by_an_idea(store):
    store.idea("IDEA-001", project="elsewhere", epic="SPEC-0404")
    result = run("--project", "elsewhere", "--json")
    assert result.exit_code == 0, result.output
    assert [f["id"] for f in json.loads(result.output)["findings"]] == ["IDEA-001"]


def test_strict_is_clean_without_findings(store):
    store.spec("SPEC-0001", source_idea="none", parent="none")
    result = run("--strict")
    assert result.exit_code == 0, result.output
    assert result.output.startswith("0 broken link(s)")


def ended(store, cid, *, state="MERGED", spec_id="SPEC-0900", rel="docs/specs/0900-gone.md", **kw):
    """A campaign as the queue writes it; `repo` and `spec` may be overridden."""
    fields = {"spec_id": spec_id, "repo": {"root": str(store.repo)}, "spec": {"rel_path": rel}}
    return store.campaign(cid, state=state, **{**fields, **kw})


def findings(*args):
    result = run("--json", *args)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["findings"]


@pytest.mark.parametrize("state", ["MERGED", "HANDED_OFF", "ABANDONED"])
def test_ended_campaign_that_names_no_spec(store, state):
    ended(store, "c-1", state=state)
    [found] = findings()
    path = store.root / "data" / "agentic" / "campaigns" / "c-1" / "state.json"
    assert found == {"code": "unresolved_campaign_spec", "project": "Meta-Tools", "id": "c-1",
                     "source": str(path), "detail": f"{state}: spec_id SPEC-0900 names no spec"}


def test_ended_campaign_without_rel_path(store):
    ended(store, "c-1", spec={})
    assert [f["code"] for f in findings()] == ["unresolved_campaign_spec"]


def test_campaign_spec_exclusions(store):
    store.spec("SPEC-0001", source_idea="none", parent="none")
    elsewhere = store.repo / "kept" / "0900-kept.md"
    elsewhere.parent.mkdir()
    elsewhere.write_text("kept")
    ended(store, "live", state="QUEUED")
    ended(store, "no-spec-id", spec_id=None)
    ended(store, "known", spec_id="SPEC-0001")
    ended(store, "file-in-root", rel="kept/0900-kept.md")
    ended(store, "no-checkout", repo={"root": str(store.root / "absent")})
    ended(store, "no-root", repo={})
    assert findings() == []


def test_campaign_that_names_no_idea(store):
    store.idea("IDEA-001", project="Meta-Tools", epic="none")
    store.idea("IDEA-002", state="PROMOTED", project="Meta-Tools")
    store.campaign("missing", idea={"id": "IDEA-404"})
    store.campaign("missing-ended", state="ABANDONED", idea={"id": "IDEA-405"})
    store.campaign("open", idea={"id": "IDEA-001"})
    store.campaign("closed", state="MERGED", idea={"id": "IDEA-2"})
    store.campaign("request", idea={"id": "REQ-0001", "request_only": True})
    store.campaign("no-idea", idea={})
    found = {f["id"]: (f["code"], f["detail"]) for f in findings()}
    assert found == {
        "missing": ("unresolved_campaign_idea", "QUEUED: idea IDEA-404 names no idea"),
        "missing-ended": ("unresolved_campaign_idea", "ABANDONED: idea IDEA-405 names no idea")}


def test_campaign_with_both_findings_in_another_project(store):
    ended(store, "c-1", project="boardwright", spec_id="BOARDWRIGHT-0009",
          repo={"root": str(store.board)}, idea={"id": "IDEA-404"})
    assert [(f["code"], f["project"], f["id"]) for f in findings("--project", "boardwright")] == [
        ("unresolved_campaign_spec", "boardwright", "c-1"),
        ("unresolved_campaign_idea", "boardwright", "c-1")]


def test_breakdown_line_that_names_no_idea(store):
    path = store.epic("SPEC-0001", "existing IDEA-404", "existing IDEA-404 again",
                      "existing IDEA-001", "existing IDEA-002", "supersedes IDEA-405",
                      parent="none", source_idea="none", status="done")
    store.idea("IDEA-001", project="Meta-Tools")
    store.idea("IDEA-002", state="DROPPED", project="Meta-Tools")
    [found] = findings()
    assert found == {"code": "unresolved_breakdown", "project": "Meta-Tools", "id": "SPEC-0001",
                     "source": str(path), "detail": "Breakdown names IDEA-404, which is no idea"}


def test_new_codes_text_strict_project_and_writes_nothing(store):
    store.spec("BOARDWRIGHT-0001", where=store.outbox / "boardwright", source_idea="none",
               parent="none")
    store.epic("SPEC-0001", parent="none", source_idea="none")
    items = json.loads(run("--json").output)["summary"]["items"]
    store.epic("SPEC-0002", "existing IDEA-404", parent="none", source_idea="none")
    ended(store, "c-1", idea={"id": "IDEA-405"})

    def snapshot():
        return {p: p.read_bytes() for p in store.root.rglob("*") if p.is_file()}

    before = snapshot()
    codes = {"unresolved_campaign_spec", "unresolved_campaign_idea", "unresolved_breakdown"}
    doc = json.loads(run("--json").output)
    assert {f["code"] for f in doc["findings"]} == codes
    assert doc["summary"]["items"] == items + 1          # the second epic only, no campaign or line
    text = run("--strict")
    assert text.exit_code == 1, text.output
    assert "unresolved_campaign_spec  Meta-Tools  c-1  " in text.output
    assert "3 broken link(s): " in text.output
    assert {f["code"] for f in findings("--project", "Meta-Tools")} == codes
    other = run("--project", "boardwright", "--strict")
    assert other.exit_code == 0, other.output
    assert snapshot() == before


def test_project_named_only_by_a_campaign(store):
    ended(store, "c-1", project="gone")             # unregistered, no spec, named by no idea
    result = run("--project", "gone", "--json")
    assert result.exit_code == 0, result.output
    assert [(f["code"], f["id"]) for f in json.loads(result.output)["findings"]] == [
        ("unresolved_campaign_spec", "c-1")]


def test_campaign_spec_is_looked_up_in_its_own_project(store):
    store.spec("SPEC-0001", source_idea="none", parent="none")
    store.spec("SPEC-0002", where=store.board / "docs" / "specs", source_idea="none",
               parent="none")
    for cid, spec_id in (("internal-only", "SPEC-0001"), ("own", "SPEC-0002")):
        ended(store, cid, project="boardwright", spec_id=spec_id, repo={"root": str(store.board)})
    assert [(f["code"], f["id"]) for f in findings()] == [
        ("unresolved_campaign_spec", "internal-only")]


def test_breakdown_findings_per_epic_and_reused_id(store):
    for _ in range(2):                                  # neither predates the epics
        store.idea("IDEA-001", state="PROMOTED", created="2026-12-25", project="Meta-Tools")
    store.epic("SPEC-0001", "existing IDEA-404", "existing IDEA-001", parent="none",
               source_idea="none")
    store.epic("BOARDWRIGHT-0001", "existing IDEA-404", where=store.outbox / "boardwright",
               parent="none", source_idea="none")
    assert sorted((f["code"], f["project"], f["id"]) for f in findings()) == [
        ("unresolved_breakdown", "Meta-Tools", "SPEC-0001"),
        ("unresolved_breakdown", "boardwright", "BOARDWRIGHT-0001")]
