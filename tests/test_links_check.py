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
    store.idea("IDEA-006", spec="SPEC-0888", epic="none")               # no :PROJECT:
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
    assert {("missing_project", "IDEA-006"), ("missing_idea", "SPEC-0003"),
            ("missing_epic", "SPEC-0003"), ("unresolved_idea", "SPEC-0004"),
            ("unresolved_epic", "SPEC-0004"), ("unresolved_spec", "IDEA-006"),
            ("unresolved_wait", "SPEC-0005"), ("reused_id_mismatch", "SPEC-0005"),
            ("conflicting_epic", "IDEA-009")} <= found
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
    store.idea("IDEA-001", project="elsewhere")
    result = run("--project", "elsewhere", "--json")
    assert result.exit_code == 0, result.output
    assert [f["id"] for f in json.loads(result.output)["findings"]] == ["IDEA-001"]


def test_strict_is_clean_without_findings(store):
    store.spec("SPEC-0001", source_idea="none", parent="none")
    result = run("--strict")
    assert result.exit_code == 0, result.output
    assert result.output.startswith("0 broken link(s)")
