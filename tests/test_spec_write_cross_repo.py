"""SPEC-0807: a child idea in another project's repo than its epic: the spec writer finds the
epic, and `parent: <Project>/<id>` is accepted by the writer's checks and the linter."""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from identity_fixtures import Store
from nightwright import org as ORG
from nightwright import spec_links as SL
from nightwright.agentic import queue as Q
from nightwright.agentic import spec_write as SW

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
EPIC, VALUE, CHILD = "SPEC-0785", "Meta-Tools/SPEC-0785", "boardwright"
IDEA = {"id": "IDEA-001"}


@pytest.fixture
def store(tmp_path):
    ORG.invalidate_tasks_cache()
    s = Store(tmp_path)
    s.cfg["org_todo_keywords"] = ["TODO", "IDEA", "|", "DONE"]     # `_idea_task` reads states
    shutil.copy(ROOT / "docs/specs/spec.schema.json", s.board / "docs/specs")
    return s


def here(store):
    return store.board / "docs" / "specs"


def task(store):
    ORG.invalidate_tasks_cache()
    return Q._idea_task(store.cfg, "IDEA-001")


def child_idea(store, **props):
    store.idea("IDEA-001", project=CHILD, **props)


def find(store, **kw):
    return SW.find_epic(store.cfg, store.board, CHILD, EPIC, task(store), **kw)


def spec_text(parent, number=2):
    body = "".join(f"\n## {h}\n\n{'- [ ] it works' if h == 'Acceptance criteria' else 'None.'}\n"
                   for h in SW.REQUIRED_HEADINGS)
    return (f"---\nid: SPEC-{number:04d}\ntitle: A thing\nstatus: proposed\nowner: user\n"
            "created: 2026-12-27\nkind: feature\nsource_idea: IDEA-001\n"
            f"parent: {parent}\n---\n{body}")


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def write_and_validate(store, parent) -> list:
    """What `validate_spec_change` says of a writer that wrote `parent`."""
    if not (store.board / ".git").exists():
        git(store.board, "init", "-q")
        git(store.board, "add", "-A")
        git(store.board, "commit", "-q", "--allow-empty", "-m", "base")
    path = "docs/specs/0002-a-thing.md"
    (store.board / path).unlink(missing_ok=True)
    value, _file = find(store)
    sw = SW.snapshot(store.board, mode="write", number=2, path=path)
    sw["parent"] = value
    (store.board / path).write_text(spec_text(parent))
    return SW.validate_spec_change(store.board, sw, {**IDEA, "epic": EPIC})


def linter(directory):
    spec = importlib.util.spec_from_file_location("spec_lint_cross", ROOT / "tools/spec_lint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.SPECS = Path(directory)
    module.SCHEMA = Path(directory) / "spec.schema.json"
    return module


def lint_errors(directory) -> str:
    lint = linter(directory)
    return "\n".join(str(e) for e in lint.validate(lint.load_specs()))


def test_schema_doc_describes_the_qualified_form():
    doc = (ROOT / "docs/specs/SCHEMA.md").read_text()
    assert "`SPEC-NNNN` \\| `<Project>/<id>` \\| `none`" in doc
    assert "**Epic in another project**" in doc


def test_split_ref_reads_only_the_qualified_form():
    assert SL.split_ref("Meta-Tools/SPEC-0785") == ("Meta-Tools", EPIC)
    assert SL.split_ref("my_repo.v2/PROJ-0001") == ("my_repo.v2", "PROJ-0001")
    for bare in (EPIC, "none", "a/b/SPEC-0785", "Meta-Tools/SPEC-785", "/SPEC-0785", ""):
        assert SL.split_ref(bare) == (None, bare)


def test_epic_in_another_repo_is_found_quoted_and_accepted(store):
    store.epic(EPIC, "existing IDEA-001: the child")
    store.spec("SPEC-0700", parent=EPIC, title="Sibling at home")
    store.spec("SPEC-0001", where=here(store), parent=VALUE, title="Sibling abroad",
               owner="user", source_idea="none")
    child_idea(store, epic=EPIC)
    value, path = find(store)
    assert value == VALUE and path == store.specs / "0785-s.md"
    text = SW.epic_context(store.board, value, path)
    assert f"`parent: {VALUE}`" in text and "in the project Meta-Tools" in text
    assert "- SPEC-0700: Sibling at home" in text and "- SPEC-0001: Sibling abroad" in text
    assert "## Breakdown / sub-specs" in text                          # the epic's own text
    rules = SW.write_rules("write", {"number": 2, "path": "p", "parent": value}, IDEA, None)
    assert f"`parent: {VALUE}`" in rules

    assert write_and_validate(store, VALUE) == []
    assert "is not kind" not in (errors := lint_errors(here(store)))
    assert "unknown spec" not in errors and "parent" not in errors
    for wrong in (EPIC, "Other/SPEC-0785"):
        assert any(f"parent must be {VALUE}" in p for p in write_and_validate(store, wrong))


def test_a_local_non_epic_with_the_same_number_is_passed_over(store):
    store.epic(EPIC)
    store.spec(EPIC, where=here(store))
    child_idea(store, epic=EPIC)
    assert find(store)[0] == VALUE
    assert write_and_validate(store, VALUE) == []
    assert "is not kind 'epic'" not in lint_errors(here(store))
    (here(store) / "0002-a-thing.md").write_text(spec_text(EPIC))      # the control
    assert "is not kind 'epic'" in lint_errors(here(store))


@pytest.mark.parametrize("home,child,want", [
    (True, False, VALUE), (False, False, EPIC), (False, True, EPIC), (True, True, None)])
def test_two_epics_with_one_number(store, home, child, want):
    line = "existing IDEA-001: the child"
    store.epic(EPIC, *([line] if home else []))
    store.epic(EPIC, *([line] if child else []), where=here(store))
    child_idea(store, epic=EPIC)
    if want:
        assert find(store)[0] == want
        return
    with pytest.raises(ValueError, match="is ambiguous") as e:
        find(store)
    assert f"{CHILD}/{EPIC}" in str(e.value) and VALUE in str(e.value)


def test_a_third_project_s_epic_needs_a_breakdown_line(store):
    third = store.root / "third" / "docs" / "specs"
    store.cfg["outbox_targets"]["third"] = {"repo_path": str(store.root / "third")}
    store.epic(EPIC, where=third)
    child_idea(store, epic=EPIC)
    with pytest.raises(ValueError, match="not found"):
        find(store)
    (third / "0785-s.md").unlink()
    store.epic(EPIC, "existing IDEA-001", where=third)
    assert find(store)[0] == "third/SPEC-0785"


def test_a_missing_epic_names_every_repo_looked_in(store):
    store.spec(EPIC)                                        # not an epic
    store.cfg["outbox_targets"]["gone"] = {"repo_path": str(store.root / "gone")}
    child_idea(store, epic=EPIC)
    with pytest.raises(ValueError) as e:
        find(store)
    msg = str(e.value)
    assert msg.startswith(f":EPIC: {EPIC} not found in {CHILD} ({here(store)})")
    assert f"Meta-Tools ({store.specs})" in msg
    assert f"gone ({store.root / 'gone' / 'docs/specs'}) unreadable" in msg
    assert f"Meta-Tools's {EPIC} is not kind: epic" in msg and "not an epic spec" not in msg
    (here(store) / "0785-s.md").write_text("---\nid: [\n---\n")     # may be the epic
    with pytest.raises(ValueError) as e:
        find(store)
    assert f"{CHILD} ({here(store)}) unreadable" in str(e.value)


def test_an_own_epic_missing_from_the_worktree_is_reported_as_such(store, tmp_path):
    store.epic(EPIC, where=here(store))
    store.epic(EPIC)                        # the internal one must not stand in for it
    child_idea(store, epic=EPIC)
    worktree = tmp_path / "worktree"
    (worktree / "docs" / "specs").mkdir(parents=True)
    with pytest.raises(ValueError, match="main checkout .* but not in the campaign's worktree"):
        SW.find_epic(store.cfg, worktree, CHILD, EPIC, task(store))


def test_an_own_epic_only_on_a_live_branch_is_not_replaced_by_another_repo_s(store, tmp_path):
    branch = tmp_path / "branch"
    store.epic(EPIC, where=branch / "docs" / "specs")
    store.campaign("c-epic", state="IMPLEMENTING", project=CHILD, spec_id=EPIC,
                   repo={"root": str(store.board), "worktree": str(branch)},
                   spec={"rel_path": "docs/specs/0785-s.md"})
    store.epic(EPIC)                        # the internal one must not stand in for it
    child_idea(store, epic=EPIC)
    with pytest.raises(ValueError, match="only on a live campaign's branch") as e:
        find(store)
    assert str(branch / "docs" / "specs" / "0785-s.md") in str(e.value)


def test_a_same_repo_epic_is_unchanged(store):
    store.epic(EPIC, where=here(store))
    store.spec("SPEC-0001", where=here(store), parent=EPIC, title="Sibling")
    child_idea(store, epic=EPIC)
    value, path = find(store)
    assert value == EPIC
    text = SW.epic_context(store.board, value, path)
    assert f"`parent: {EPIC}`.\n\nSpecs already under this epic:\n- SPEC-0001: Sibling\n\n" in text
    assert "another repository" not in text


def test_a_child_known_only_from_a_breakdown_line(store):
    store.epic(EPIC, "existing IDEA-001: the child")
    store.spec(EPIC, where=here(store))         # makes `breakdown_epic` give none
    child_idea(store)
    assert Q._idea_record_epic(store.cfg, task(store), CHILD) == EPIC
    assert find(store)[0] == VALUE
    (here(store) / "0002-old.md").write_text("---\nid: SPEC-0002\ncreated: 2026-12-27\nsource_idea: IDEA-001\n---\n")
    link = Q._amend_link_idea(store.cfg, {"project": CHILD, "spec": {
        "id": "SPEC-0002", "rel_path": "docs/specs/0002-old.md"}}, store.board)
    assert link == {"id": "IDEA-001", "epic": EPIC}
    assert SW._amend_links({}, link, VALUE)["parent"] == VALUE
    assert SW._amend_problems({}, {"parent": VALUE}, link, VALUE) == []
    assert SW._amend_problems({}, {"parent": EPIC}, link, VALUE)
    rules = SW.write_rules("amend", {"path": "p", "fm_before": {}, "link_idea": link,
                                     "parent": VALUE}, IDEA, None)
    assert f"`parent: {VALUE}`" in rules


def test_a_breakdown_line_gives_no_epic_when_two_list_the_idea_or_it_is_outbound(store):
    """SPEC-0807: without `:EPIC:`, only one epic that is in a repo counts."""
    child_idea(store)
    store.epic("BW-0001", "existing IDEA-001", where=store.outbox / CHILD)
    assert Q._idea_record_epic(store.cfg, task(store), CHILD) is None
    (store.outbox / CHILD / "BW-0001-s.md").unlink()
    store.epic(EPIC, "existing IDEA-001")
    assert Q._idea_record_epic(store.cfg, task(store), CHILD) == EPIC
    store.epic("SPEC-0786", "existing IDEA-001")
    assert Q._idea_record_epic(store.cfg, task(store), CHILD) is None


@pytest.mark.parametrize("rule", [{"pattern": "^(SPEC-[0-9]{4}|none)$"}, {"enum": ["none"]}])
def test_a_schema_that_rejects_the_qualified_value(store, rule):
    schema = here(store) / "spec.schema.json"
    schema.write_text(json.dumps({"properties": {"parent": rule}}))
    with pytest.raises(ValueError) as e:
        SW.check_parent_schema(store.board, VALUE)
    assert VALUE in str(e.value) and str(schema) in str(e.value)
    SW.check_parent_schema(store.board, EPIC)               # a bare value is not judged here
    schema.write_text("{}")
    SW.check_parent_schema(store.board, VALUE)              # no `parent` rule: nothing rejects


def test_a_repo_with_no_schema_takes_the_qualified_value(store):
    """SPEC-0814: a project with no copy of the schema has no `parent` rule to widen."""
    store.epic(EPIC, "existing IDEA-001: the child")
    (here(store) / "spec.schema.json").unlink()
    child_idea(store, epic=EPIC)
    assert find(store)[0] == VALUE
    SW.check_parent_schema(store.board, VALUE)
    assert write_and_validate(store, VALUE) == []
    assert any(f"parent must be {VALUE}" in p for p in write_and_validate(store, EPIC))


def test_a_local_epic_of_the_same_number_does_not_count_the_child(store):
    directory = here(store)
    store.epic(EPIC, where=directory, status="done", owner="user", source_idea="none")
    def child(parent):
        store.spec("SPEC-0002", where=directory, parent=parent, owner="user", source_idea="none",
                   kind="feature")
        lint = linter(directory)
        specs = lint.load_specs()
        return "\n".join(map(str, lint.validate(specs))), lint.render_block(specs)

    local_errors, local_block = child(EPIC)                 # the control: a child of this epic
    errors, block = child(VALUE)
    assert "SPEC-0002" in local_errors and "SPEC-0002" not in errors    # not an unfinished child
    assert block != local_block, block                                  # nor in its rollup
    store.epic(EPIC, "existing IDEA-001", where=directory)
    found = SL.link_conflicts([
        ("0785-s.md", {"id": EPIC, "kind": "epic"},
         "## Breakdown / sub-specs\n\n- [ ] existing IDEA-001\n"),
        ("0002-s.md", {"id": "SPEC-0002", "parent": VALUE, "source_idea": "IDEA-001"}, "")])
    assert found and "conflicts with the Breakdown" in found[0]["message"]
