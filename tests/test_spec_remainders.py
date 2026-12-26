"""Split remainders are declared, and an epic cannot close over open ones (SPEC-0665)."""
import importlib.util
import inspect
import pathlib

import pytest

from nightwright import specmeta, verify, workflow
from nightwright.agentic import close

pytestmark = pytest.mark.fast

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _linter():
    spec = importlib.util.spec_from_file_location("spec_lint", ROOT / "tools" / "spec_lint.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LINT = _linter()
IMPLEMENTATIONS = pytest.mark.parametrize("impl", (specmeta, LINT), ids=("specmeta", "linter"))
S = "SPEC-{:04d}".format


def body(*lines):
    return "## Split remainders\n\n" + "\n".join(lines) + "\n\n## Definition of done\n\n- [ ] x\n"


# ---- grammar ------------------------------------------------------------------------------------

@IMPLEMENTATIONS
@pytest.mark.parametrize("line, kind, ref, title, scope, reason", [
    ("- Unit — the systemd unit", "unfiled", None, "Unit", "the systemd unit", None),
    ("- Unit — a — b (project: X)", "unfiled", None, "Unit", "a — b (project: X)", None),
    ("- IDEA-7 — Unit — the unit — and more", "idea", "IDEA-7", "Unit", "the unit — and more", None),
    ("- SPEC-0007 — Unit", "spec", "SPEC-0007", "Unit", None, None),
    ("- dropped: no — longer needed — Unit", "dropped", None, "Unit", None, "no — longer needed"),
    ("- deferred: IDEA-7 — done in repo X", "deferred", "IDEA-7", None, None, "done in repo X"),
])
def test_each_line_form(impl, line, kind, ref, title, scope, reason):
    entries, problems = impl.parse_remainders(body(line))
    assert problems == []
    assert entries == [{"kind": kind, "ref": ref, "title": title, "scope": scope,
                        "reason": reason, "line": line}]


@IMPLEMENTATIONS
def test_none_no_section_and_continuation_lines(impl):
    assert impl.parse_remainders(body("None.")) == ([], [])
    assert impl.parse_remainders("## Context\n\n- not a remainder\n") == ([], [])
    entries, problems = impl.parse_remainders(body("- Unit — the", "  systemd unit", "",
                                                   "- Other — more"))
    assert problems == []
    assert [e["scope"] for e in entries] == ["the systemd unit", "more"]


@IMPLEMENTATIONS
@pytest.mark.parametrize("lines", [
    ("- Unit",), ("- Unit —",), ("Some prose.",), ("None.", "- Unit — x"), ("* Unit — x",),
    ("- IDEA-7 — Unit",), ("- SPEC-0007",), ("- SPEC-0007 — Unit — more",),
    ("- dropped: — Unit",), ("- dropped: no reason title",),
    ("- deferred: later",), ("- deferred: IDEA-7",), ("",),
])
def test_malformed_lines(impl, lines):
    _, problems = impl.parse_remainders(body(*lines))
    assert problems and all(p["line"] and p["problem"] for p in problems)


@IMPLEMENTATIONS
def test_a_second_line_with_the_same_title_is_a_problem(impl):
    entries, problems = impl.parse_remainders(body("- The unit — a", "- IDEA-7 — the  Unit — b"))
    assert len(entries) == 1
    assert [p["line"] for p in problems] == ["- IDEA-7 — the  Unit — b"]


# ---- accounting ---------------------------------------------------------------------------------

def world(**specs):
    """`{id: (fm, body)}` from `s1=("done", [lines], {fm})` entries."""
    out = {}
    for key, value in specs.items():
        status, lines, fm = (*value, *([], {})[len(value) - 1:])
        sid = S(int(key[1:]))
        out[sid] = ({"id": sid, "status": status, **fm}, body(*lines) if lines else "")
    return out


KID = {"parent": S(1)}


@IMPLEMENTATIONS
def test_line_kinds(impl):
    specs = world(
        s1=("done", ["- Unfiled — x", "- broken", "- dropped: no — Gone",
                     "- deferred: IDEA-1 — later", "- SPEC-0002 — Built", "- SPEC-0003 — Open",
                     "- SPEC-0099 — Missing", "- IDEA-2 — Done idea — x",
                     "- IDEA-3 — Half idea — x", "- IDEA-4 — No spec — x"]),
        s2=("rejected",), s3=("accepted",),
        s4=("done", [], {"source_idea": "IDEA-2"}),
        s5=("done", [], {"source_idea": "IDEA-3"}),
        s6=("draft", [], {"source_idea": "IDEA-3"}))
    assert [line for _, line in impl.open_remainders(S(1), specs)] == [
        "- broken", "- Unfiled — x", "- SPEC-0003 — Open", "- SPEC-0099 — Missing",
        "- IDEA-3 — Half idea — x", "- IDEA-4 — No spec — x"]


@IMPLEMENTATIONS
def test_referenced_specs_are_followed_transitively_and_cycles_end(impl):
    specs = world(
        s1=("done", ["- SPEC-0002 — B"]),
        s2=("done", ["- IDEA-3 — C — x", "- SPEC-0001 — A"]),
        s3=("done", ["- Deep — x", "- SPEC-0002 — B"], {"source_idea": "IDEA-3"}))
    assert impl.open_remainders(S(1), specs) == [(S(3), "- Deep — x")]


@IMPLEMENTATIONS
def test_rejected_children_count(impl):
    specs = world(s1=("done", [], {"kind": "epic"}), s2=("rejected", ["- Left — x"], KID))
    assert impl.open_remainders(S(1), specs) == [(S(2), "- Left — x")]


@IMPLEMENTATIONS
@pytest.mark.parametrize("carrying", [
    "- Left — x", "- left  — reworded", "- IDEA-5 — Renamed — x"])
def test_a_superseded_line_counts_once_when_carried(impl, carrying):
    original = "- IDEA-5 — Left — x" if "IDEA-5" in carrying else "- Left — x"
    specs = world(
        s1=("done", [], {"kind": "epic"}),
        s2=("superseded", [original], {**KID, "superseded_by": S(3)}),
        s3=("done", [carrying], {**KID, "supersedes": [S(2)]}))
    assert impl.open_remainders(S(1), specs) == [(S(3), carrying)]


@IMPLEMENTATIONS
def test_a_superseded_line_no_successor_carries_still_counts_once(impl):
    specs = world(
        s1=("done", [], {"kind": "epic"}),
        s2=("superseded", ["- Left — x"], {**KID, "superseded_by": S(3)}),
        s3=("done", ["None."], {"supersedes": [S(2)]}),
        s4=("done", ["None."], {"supersedes": [S(2)]}))
    assert impl.open_remainders(S(1), specs) == [(S(2), "- Left — x")]
    # a successor outside the epic carries it: counted there
    specs[S(3)] = (specs[S(3)][0], body("- Left — x"))
    assert impl.open_remainders(S(1), specs) == [(S(3), "- Left — x")]


@IMPLEMENTATIONS
def test_a_superseded_reference_needs_settled_successors(impl):
    specs = world(
        s1=("done", ["- SPEC-0002 — B"]),
        s2=("superseded", [], {"superseded_by": S(3)}),
        s3=("done",),
        s4=("accepted", [], {"supersedes": [S(2)]}))
    assert impl.open_remainders(S(1), specs) == [(S(1), "- SPEC-0002 — B")]
    specs[S(4)][0]["status"] = "done"
    assert impl.open_remainders(S(1), specs) == []


@IMPLEMENTATIONS
@pytest.mark.parametrize("successor, owner", [(["- broken"], 3), (["None."], 2)])
def test_a_superseded_malformed_line_is_skipped_only_when_carried(impl, successor, owner):
    specs = world(
        s1=("done", [], {"kind": "epic"}),
        s2=("superseded", ["- broken"], {**KID, "superseded_by": S(3)}),
        s3=("done", successor, {**KID, "supersedes": [S(2)]}))
    assert impl.open_remainders(S(1), specs) == [(S(owner), "- broken")]


@IMPLEMENTATIONS
def test_a_line_is_carried_over_two_successors(impl):
    specs = world(
        s1=("done", [], {"kind": "epic"}),
        s2=("superseded", ["- Left — x"], {**KID, "superseded_by": S(3)}),
        s3=("superseded", ["None."], {"superseded_by": S(4)}),
        s4=("done", ["- Left — x"]))
    assert impl.open_remainders(S(1), specs) == [(S(4), "- Left — x")]


@IMPLEMENTATIONS
def test_specs_that_supersede_each_other_lose_no_line(impl):
    specs = world(
        s1=("done", [], {"kind": "epic"}),
        s2=("superseded", ["- Left — x"], {**KID, "superseded_by": S(3)}),
        s3=("superseded", ["- Left — x"], {**KID, "superseded_by": S(2)}))
    assert impl.open_remainders(S(1), specs) == [(S(2), "- Left — x"), (S(3), "- Left — x")]


def test_body_of_supplies_the_bodies_and_only_for_specs_reached():
    specs = world(s1=("done", ["- SPEC-0002 — B"]), s2=("done", ["- Deep — x"]), s3=("done",))
    asked = []

    def body_of(sid):
        asked.append(sid)
        return specs[sid][1]

    bare = {sid: (fm, "") for sid, (fm, _) in specs.items()}
    assert specmeta.open_remainders(S(1), bare, body_of) == [(S(2), "- Deep — x")]
    assert asked == [S(1), S(2)]


def test_linter_copy_is_specmeta():
    for name in ("_remainder_blocks", "_parse_remainder", "_title_key", "parse_remainders",
                 "_id_list", "open_remainders"):
        assert inspect.getsource(getattr(LINT, name)) == inspect.getsource(getattr(specmeta, name))
    assert LINT._SEP == specmeta._SEP
    assert LINT._SPEC_REF_RE.pattern == specmeta._SPEC_REF_RE.pattern
    assert LINT._IDEA_REF_RE.pattern == specmeta._IDEA_REF_RE.pattern


# ---- linter, ledger, verify, next hint, drift ---------------------------------------------------

def write(tmp_path, n, status, kind="feature", parent=None, sections=""):
    extra = f"parent: {parent}\n" if parent else ""
    path = tmp_path / f"{n:04d}-s{n}.md"
    path.write_text(
        f"---\nid: {S(n)}\ntitle: \"T{n}\"\nstatus: {status}\nkind: {kind}\n"
        f"owner: user\ncreated: 2026-01-01\n{extra}---\n\n## Context\n\nx\n\n{sections}")
    return path


def epic(tmp_path, status="done", tick="x", line="None."):
    """An epic over one done child, with one Breakdown box and one child remainder line."""
    path = write(tmp_path, 1, status, kind="epic",
                 sections=f"## Breakdown / sub-specs\n\n- [{tick}] a\n\n" + body("None."))
    write(tmp_path, 2, "done", parent=S(1), sections=body(line))
    return path


def lint(tmp_path, monkeypatch):
    monkeypatch.setattr(LINT, "SPECS", tmp_path)
    specs = LINT.load_specs()
    return [p for p in LINT.validate(specs) if "epic 'done'" in p], LINT.render_block(specs)


def test_linter_and_ledger_report_open_scope(tmp_path, monkeypatch):
    epic(tmp_path, tick=" ", line="- Left — x")
    problems, block = lint(tmp_path, monkeypatch)
    assert problems == [
        "0001-s1.md: epic 'done' but 1 Breakdown box(es) unticked",
        "0001-s1.md: epic 'done' but open remainder in SPEC-0002: - Left — x"]
    assert "(1/1 done · 1 breakdown open · 1 remainders open)" in block


def test_linter_passes_an_accounted_epic(tmp_path, monkeypatch):
    epic(tmp_path, line="- dropped: no — Left")
    problems, block = lint(tmp_path, monkeypatch)
    assert problems == []
    assert "(1/1 done)" in block


def test_linter_passes_an_unfinished_epic_with_open_scope(tmp_path, monkeypatch):
    epic(tmp_path, status="accepted", tick=" ", line="- Left — x")
    problems, block = lint(tmp_path, monkeypatch)
    assert problems == []
    assert "(1/1 done · 1 breakdown open · 1 remainders open)" in block


@pytest.mark.parametrize("status, expected", [("done", "fail"), ("accepted", "warn")])
def test_verify_epic_remainders(tmp_path, status, expected):
    path = epic(tmp_path, status=status, line="- Left — x")
    check = _check(verify.verify_spec_file(path, specs_dir=tmp_path), "epic_remainders")
    assert check["status"] == expected
    assert "SPEC-0002: - Left — x" in str(check)


def _check(result, name):
    return next(c for c in result["checks"] if name in c.values())


def test_verify_without_open_scope_or_for_a_non_epic(tmp_path):
    path = epic(tmp_path)
    result = verify.verify_spec_file(path, specs_dir=tmp_path)
    assert _check(result, "epic_remainders")["status"] == "pass"
    child = verify.verify_spec_file(tmp_path / "0002-s2.md", specs_dir=tmp_path)
    assert _check(child, "epic_remainders")["status"] == "skip"


@pytest.mark.parametrize("line, extend", [("- Left — x", True), ("None.", False)])
def test_next_hint_extends_an_epic_with_open_remainders(tmp_path, line, extend):
    path = epic(tmp_path, line=line)
    fm, text = specmeta.split_frontmatter(path.read_text())
    cfg = {"specs_dir": str(tmp_path)}
    assert workflow._epic_needs_extend(cfg, S(1), fm, text, path) is extend


@pytest.mark.parametrize("new", ["- dropped: not needed — Left", "- deferred: IDEA-7 — later"])
def test_spec_drift_reports_a_dropped_or_deferred_line(tmp_path, new):
    old = write(tmp_path, 1, "accepted", sections=body("- IDEA-7 — Left — x")).read_text()
    hunks = close.spec_drift(old, old.replace("- IDEA-7 — Left — x", new))
    assert any(new in h for h in hunks)


@pytest.mark.parametrize("name", ["TEMPLATE.md", "TEMPLATE-epic.md"])
def test_templates_declare_an_empty_section(name):
    text = (ROOT / "docs" / "specs" / name).read_text()
    assert specmeta.sections(text)["Split remainders"] == "None."
