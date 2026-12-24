"""An epic's rejected children are decided, not delivered (SPEC-0644)."""
import importlib.util
import itertools
import pathlib

import pytest

from nightwright import specmeta

pytestmark = pytest.mark.fast

LINT = pathlib.Path(__file__).resolve().parent.parent / "tools" / "spec_lint.py"
STATUSES = ("draft", "proposed", "accepted", "in-progress", "done", "superseded", "rejected")


def _linter():
    spec = importlib.util.spec_from_file_location("spec_lint", LINT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write(tmp_path, n, status, kind="feature", parent=None):
    extra = f"parent: {parent}\n" if parent else ""
    (tmp_path / f"{n:04d}-s{n}.md").write_text(
        f"---\nid: SPEC-{n:04d}\ntitle: \"T{n}\"\nstatus: {status}\nkind: {kind}\n"
        f"owner: user\ncreated: 2026-01-01\n{extra}---\n\n## Context\n\nx\n"
    )


def _epic(tmp_path, monkeypatch, *children):
    """The linter and its loaded specs for a done epic SPEC-0001 over `children`."""
    mod = _linter()
    monkeypatch.setattr(mod, "SPECS", tmp_path)
    _write(tmp_path, 1, "done", kind="epic")
    for n, status in enumerate(children, 2):
        _write(tmp_path, n, status, parent="SPEC-0001")
    return mod, mod.load_specs()


def _rule_8(mod, specs):
    return [p for p in mod.validate(specs) if "epic 'done'" in p]


def test_done_epic_with_mixed_children_passes(tmp_path, monkeypatch):
    mod, specs = _epic(tmp_path, monkeypatch, "done", "superseded", "rejected")
    assert _rule_8(mod, specs) == []


def test_done_epic_with_an_undecided_child_names_only_that_one(tmp_path, monkeypatch):
    mod, specs = _epic(tmp_path, monkeypatch, "done", "rejected", "accepted")
    assert _rule_8(mod, specs) == [
        "0001-s1.md: epic 'done' but children not finished: SPEC-0004"]


def test_done_epic_with_every_child_rejected_fails(tmp_path, monkeypatch):
    mod, specs = _epic(tmp_path, monkeypatch, "rejected", "rejected")
    assert _rule_8(mod, specs) == ["0001-s1.md: epic 'done' but every child was rejected"]


def test_ledger_counts_and_marks_rejected_children(tmp_path, monkeypatch):
    mod, specs = _epic(tmp_path, monkeypatch, "done", "superseded", "rejected", "accepted")
    block = mod.render_block(specs)
    assert "· done · (2/4 done · 1 rejected)" in block
    for box, n, status in (("x", 2, "done"), ("x", 3, "superseded"), ("-", 4, "rejected"),
                           (" ", 5, "accepted")):
        assert (f"  - [{box}] [SPEC-{n:04d}](./specs/{n:04d}-s{n}.md) T{n} — {status}"
                in block.splitlines())


def test_ledger_count_without_rejected_children(tmp_path, monkeypatch):
    mod, specs = _epic(tmp_path, monkeypatch, "done", "accepted")
    assert "(1/2 done)" in mod.render_block(specs)


def test_linter_copy_matches_specmeta():
    mod = _linter()
    assert mod.DELIVERED_CHILD == specmeta.DELIVERED_CHILD
    assert mod.DECIDED_CHILD == specmeta.DECIDED_CHILD
    values = STATUSES + ("Rejected", "DONE", "", None)
    cases = [[]] + [list(c) for n in (1, 2) for c in itertools.product(values, repeat=n)]
    for case in cases:
        assert mod.epic_tally(case) == specmeta.epic_tally(case), case
