"""SPEC-0707: specs carry their idea and epic links. A missing `source_idea` or `parent` fails
lint, the scaffolders write both, and adding an absent one blocks no campaign and voids no review.
The spec-writer and split rules are tested in test_agentic_spec_writer / test_agentic_split."""
import importlib.util
import re
import shutil
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nightwright import export as E
from nightwright import org_write as W
from nightwright import outbox_lint as OL
from nightwright import specs as S
from nightwright.agentic import close as C
from nightwright.agentic import queue as Q
from nightwright.agentic import spec_review as SR
from nightwright.agentic import spec_write as SW
from nightwright.specmeta import split_frontmatter

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REAL_SPECS = ROOT / "docs" / "specs"


def _linter():
    spec = importlib.util.spec_from_file_location("spec_lint", ROOT / "tools" / "spec_lint.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


L = _linter()


def _doc(*lines, status="accepted", body="## Context\n\nWhy.\n"):
    head = ["id: SPEC-0001", "title: T", f"status: {status}", "owner: user",
            "created: 2026-12-01", *lines]
    return "---\n" + "\n".join(head) + "\n---\n\n" + body


# ---- the rule ----------------------------------------------------------------

def _missing(fm):
    spec = {"file": "0001-t.md", "raw_fm_ok": True, "fm": {"id": "SPEC-0001", **fm},
            "sections": {}, "body": "", "text": "", "num": "0001", "id": "SPEC-0001",
            "kind": fm.get("kind", "feature"), "status": fm.get("status", "draft")}
    return sorted(m.group(1) for p in L.validate([spec])
                  if (m := re.search(r"missing '(source_idea|parent)'", p)))


CASES = [
    ({}, ["parent", "source_idea"]),
    ({"source_idea": "", "parent": ""}, ["parent", "source_idea"]),
    ({"source_idea": None, "parent": None}, ["parent", "source_idea"]),
    ({"source_idea": "none", "parent": "none"}, []),
    ({"source_idea": "IDEA-1", "parent": "SPEC-0002"}, []),
    ({"source_idea": "IDEA-1"}, ["parent"]),
    ({"parent": "none"}, ["source_idea"]),
    ({"source_request": "REQ-0ABCDEFG", "parent": "none"}, []),
    ({"source_request": "REQ-0ABCDEFG"}, ["parent"]),
    ({"kind": "epic", "source_idea": "none"}, []),
    ({"kind": "epic"}, ["source_idea"]),
]


@pytest.mark.parametrize("status", ["draft", "accepted", "done", "rejected", "superseded"])
@pytest.mark.parametrize("fm,want", CASES)
def test_spec_lint_reports_each_missing_key(status, fm, want):
    assert _missing({**fm, "status": status}) == want


@pytest.mark.parametrize("status", ["draft", "done", "rejected"])
@pytest.mark.parametrize("fm,want", CASES)
def test_outbox_lint_reports_each_missing_key(tmp_path, status, fm, want):
    lines = [f"{k}: {'' if v is None else v}" for k, v in fm.items()]
    path = tmp_path / "acme" / "ACME-0001-t.md"
    path.parent.mkdir()
    path.write_text(_doc(*lines, status=status).replace("SPEC-0001", "ACME-0001"))
    probs = [p for p in OL.lint_file(path) if p.code == "link-keys"]
    assert all(p.severity == "error" for p in probs)
    assert sorted(re.search(r"'(\w+)'", p.message).group(1) for p in probs) == want


def test_schema_md_states_the_rule():
    text = (REAL_SPECS / "SCHEMA.md").read_text()
    rows = {m.group(1): m.group(0) for m in re.finditer(r"^\| `(\w+)` \|.*$", text, re.M)}
    assert "kind: epic" in rows["parent"] and "lint error (SPEC-0707)" in rows["parent"]
    assert "unless `source_request` is set" in rows["source_idea"]
    assert "lint error (SPEC-0707)" in rows["source_idea"]
    assert "no `source_idea` line, never `none`" in rows["source_request"]
    outbound = " ".join(text.split("## Outbound specs", 1)[1].split("\n## ", 1)[0].split())
    for words in ("`source_idea` is required unless `source_request` is set",
                  "`parent` is required unless `kind: epic`", "`link-keys`"):
        assert words in outbound


# ---- the writers -------------------------------------------------------------

def _cfg(tmp_path, *, bare_templates=False):
    org, specs_dir = tmp_path / "org", tmp_path / "specs"
    for d in (org, specs_dir, tmp_path / "data", tmp_path / "config"):
        d.mkdir()
    for name in ("TEMPLATE.md", "TEMPLATE-epic.md"):
        shutil.copy(REAL_SPECS / name, specs_dir / name)
        if bare_templates:
            f = specs_dir / name
            f.write_text(re.sub(r"^(source_idea|parent): .*\n", "", f.read_text(), flags=re.M))
    (specs_dir / "0900-an-epic.md").write_text(
        _doc("kind: epic", "source_idea: none").replace("SPEC-0001", "SPEC-0900"))
    return {"org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
            "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"],
            "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
            "data_dir": str(tmp_path / "data"), "org_capture_file": str(org / "inbox.org"),
            "org_ideas_file": str(org / "ideas.org"), "specs_dir": str(specs_dir),
            "config_dir": str(tmp_path / "config"), "outbox_dir": str(tmp_path / "outbox"),
            "outbox_targets": {}, "project_axis": "bucket"}


def _idea(cfg, text, epic=None):
    W.add_idea(cfg, text, extra_props=[("EPIC", epic)] if epic else ())
    return S.resolve_selector(cfg, text)


def _links(path):
    """`{key: [the values of every front matter line of the key]}`."""
    head = path.read_text().split("\n---\n", 1)[0]
    return {k: re.findall(rf"^{k}: (.*)$", head, re.M) for k in ("source_idea", "parent")}


@pytest.mark.parametrize("key", ["source_idea", "parent"])
@pytest.mark.parametrize("name", ["TEMPLATE.md", "TEMPLATE-epic.md"])
def test_templates_carry_both_keys(name, key):
    assert re.findall(rf"^{key}: (.*)$", (REAL_SPECS / name).read_text(), re.M) == ["none"]


@pytest.mark.parametrize("bare", [False, True])
@pytest.mark.parametrize("epic", [False, True])
@pytest.mark.parametrize("parent", [None, "SPEC-0900", "SPEC-9999"])
@pytest.mark.parametrize("outbound", [False, True])
def test_scaffold_from_an_idea(tmp_path, capsys, outbound, parent, epic, bare):
    cfg = _cfg(tmp_path, bare_templates=bare)
    idea = _idea(cfg, "an idea", parent)
    if outbound:
        path, _ = S.scaffold_outbound(cfg, "acme", from_idea=idea.id, epic=epic, force=True)
    else:
        path, _ = S.scaffold_from_idea(cfg, idea.id, epic=epic, force=True)
    want = "SPEC-0900" if parent == "SPEC-0900" else "none"
    assert _links(path) == {"source_idea": [idea.id], "parent": [want]}
    out = capsys.readouterr()
    assert ("writing `parent: none`" in out.out + out.err) == (parent == "SPEC-9999")


@pytest.mark.parametrize("bare", [False, True])
@pytest.mark.parametrize("epic", [False, True])
def test_scaffold_outbound_without_an_idea(tmp_path, epic, bare):
    cfg = _cfg(tmp_path, bare_templates=bare)
    path, _ = S.scaffold_outbound(cfg, "acme", title="Thing", epic=epic)
    assert _links(path) == {"source_idea": ["none"], "parent": ["none"]}


# ---- adding an absent key: close step and amend ------------------------------

@pytest.mark.parametrize("added", [["source_idea: IDEA-1"], ["parent: none"],
                                   ["source_idea: none", "parent: SPEC-0900"]])
def test_spec_drift_accepts_an_added_link(added):
    assert C.spec_drift(_doc(), _doc(*added)) == []


def test_spec_drift_accepts_filling_an_empty_line():
    assert C.spec_drift(_doc("parent:"), _doc("parent: none")) == []


@pytest.mark.parametrize("old,new", [
    (["parent: none"], ["parent: SPEC-0900"]),
    (["parent: none"], []),
    (["source_idea: IDEA-1"], ["source_idea: IDEA-2"]),
    (["source_idea: IDEA-1"], []),
    (["source_idea: none"], []),
    (["source_request: REQ-0ABCDEFG"], ["source_request: REQ-0ABCDEFG", "source_idea: none"]),
])
def test_spec_drift_rejects_other_link_changes(old, new):
    assert C.spec_drift(_doc(*old), _doc(*new))


def test_spec_drift_accepts_a_local_idea_beside_a_request():
    old = ["source_request: REQ-0ABCDEFG"]
    assert C.spec_drift(_doc(*old), _doc(*old, "source_idea: IDEA-1")) == []


def _fm(**kw):
    return {"id": "SPEC-0001", "status": "accepted", **kw}


IDEA = {"id": "IDEA-1", "epic": "SPEC-0900"}
ALONE = {"id": "REQ-0ABCDEFG", "request_only": True}
REQ = {"source_request": "REQ-0ABCDEFG"}


@pytest.mark.parametrize("before,added,idea", [
    ({}, {"source_idea": "IDEA-1", "parent": "SPEC-0900"}, IDEA),
    ({}, {"source_idea": "none", "parent": "none"}, {}),
    (REQ, {"source_idea": "IDEA-1"}, IDEA),
    (REQ, {"parent": "none"}, ALONE),
    ({"parent": None}, {"parent": "SPEC-0900"}, IDEA),
])
def test_amend_accepts_an_added_link(before, added, idea):
    assert SW._amend_problems(_fm(**before), _fm(**{**before, **added}), idea) == []


@pytest.mark.parametrize("before,after,idea", [
    ({"parent": "none"}, {"parent": "SPEC-0900"}, IDEA),
    ({"source_idea": "IDEA-1"}, {}, IDEA),
    ({}, {"source_idea": "IDEA-2"}, IDEA),
    ({}, {"source_idea": "none"}, IDEA),
    ({}, {"parent": "none"}, IDEA),
    ({}, {"parent": "SPEC-0901"}, IDEA),
    ({}, {"owner": "user"}, IDEA),
    (REQ, {**REQ, "source_idea": "none"}, ALONE),
    (REQ, {**REQ, "source_idea": "none"}, IDEA),
    (REQ, {**REQ, "source_idea": "REQ-0ABCDEFG"}, ALONE),
])
def test_amend_rejects_other_link_changes(before, after, idea):
    assert SW._amend_problems(_fm(**before), _fm(**after), idea)


# ---- reviews survive an added key --------------------------------------------

ADDITIONS = [["source_idea: IDEA-1"], ["parent: none"], ["source_idea: none", "parent: none"]]


def _reviewed(tmp_path, *lines, verdict="approve"):
    cfg = _cfg(tmp_path)
    path = Path(cfg["specs_dir"]) / "0001-t.md"
    path.write_text(_doc(*lines))
    sha = SR.spec_sha256(path)
    SR.save_review(cfg, {"spec_id": "SPEC-0001", "spec_sha256": sha, "verdict": verdict,
                         "reviewed_at": "2026-12-01T00:00:00Z", "findings": [],
                         "suggested_splits": [{"title": "a"}, {"title": "b"}]
                         if verdict == "split" else []})
    return cfg, path, sha


def _admission(cfg, path):
    try:
        return SR.check_admissible(cfg, path, "SPEC-0001")["admission"]
    except ValueError:
        return None


def _split_ready(cfg, path, sha):
    state = {"id": "c1", "kind": "split", "spec": {"id": "SPEC-0001", "rel_path": path.name},
             "repo": {"root": str(path.parent)},
             "split": {"original_rel": path.name, "review_sha": sha}}
    return Q.backlog_readiness(cfg, state)


@pytest.mark.parametrize("added", ADDITIONS)
def test_an_added_key_keeps_the_review_current(tmp_path, added):
    cfg, path, sha = _reviewed(tmp_path)
    path.write_text(_doc(*added))
    assert SR.spec_sha256(path) != sha
    assert _admission(cfg, path) == "approved"
    shown = SR.show_payload(cfg, path, "SPEC-0001")
    assert shown["matches_current"] and shown["admission"]["ok"]
    (row,) = SR.all_latest_reviews(cfg)
    assert row["matches_current"] is True
    assert _split_ready(cfg, path, sha) == (True, [])


@pytest.mark.parametrize("old,new", [
    (["parent: none"], ["parent: SPEC-0900"]),
    (["source_idea: IDEA-1"], ["source_idea: IDEA-2", "parent: none"]),
    (["source_idea: IDEA-1"], []),
    ([], ["parent: none", "tags: [x]"]),
])
def test_any_other_edit_makes_the_review_stale(tmp_path, old, new):
    cfg, path, sha = _reviewed(tmp_path, *old)
    path.write_text(_doc(*new))
    assert _admission(cfg, path) is None
    assert SR.show_payload(cfg, path, "SPEC-0001")["matches_current"] is False
    (row,) = SR.all_latest_reviews(cfg)
    assert row["matches_current"] is False
    assert _split_ready(cfg, path, sha) == (False, ["spec changed since the split review"])


@pytest.mark.parametrize("added", ADDITIONS)
def test_an_added_key_does_not_apply_a_revise(tmp_path, added):
    cfg, path, _ = _reviewed(tmp_path, verdict="revise")
    path.write_text(_doc(*added))
    assert _admission(cfg, path) == "revise_pending"


def test_an_added_key_keeps_a_split_review_fresh(tmp_path):
    cfg, path, _ = _reviewed(tmp_path, verdict="split")
    path.write_text(_doc("parent: none"))
    assert _admission(cfg, path) == "split_pending"


def test_an_added_key_keeps_a_legacy_sidecar(tmp_path):
    cfg, path, sha = _reviewed(tmp_path, verdict="revise")
    side = SR.sidecar_path(path, "SPEC-0001")
    side.parent.mkdir(parents=True)
    side.write_text(f'{{"verdict": "approve", "spec_sha256": "{sha}"}}')
    shutil.rmtree(SR.store_path(cfg, "SPEC-0001", sha).parent)
    path.write_text(_doc("parent: none"))
    assert _admission(cfg, path) == "approved"


# ---- export ------------------------------------------------------------------

def test_native_export_is_unchanged_by_the_keys(tmp_path):
    cfg = _cfg(tmp_path)
    path, spec_id = S.scaffold_outbound(cfg, "acme", title="Thing")
    with_keys = path.read_text()
    without = re.sub(r"^(source_idea|parent): .*\n", "", with_keys, flags=re.M)
    assert without != with_keys and split_frontmatter(without)[0]["id"] == spec_id
    out = []
    for name, text in (("before", without), ("after", with_keys)):
        path.write_text(text)
        files = E.export_spec(cfg, spec_id, to=str(tmp_path / name), force=True)
        out.append([f.read_bytes() for f in files])
    assert out[0] == out[1]
