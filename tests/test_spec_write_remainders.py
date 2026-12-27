"""SPEC-0746: the queue writers declare split remainders. The baseline `snapshot` records, the
checks on the `## Split remainders` section, the lines a revise removes and the prompt texts."""
import re
import subprocess
from pathlib import Path

import pytest

from nightwright.agentic import spec_write as SW
from nightwright.agentic.gitops import GitError

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
PATH = "docs/specs/0002-thing.md"
ORIG = "docs/specs/0005-big-thing.md"

UNFILED = "- CSV export — write the rows as CSV"
IDEA_LINE = "- IDEA-7 — Import — read the rows back"
SPEC_LINE = "- SPEC-0009 — The dashboard"
DROPPED = "- dropped: not wanted — Email digest"
DEFERRED = "- deferred: IDEA-8 — later"
TRACKED = [IDEA_LINE, SPEC_LINE, DROPPED, DEFERRED]
IDEA = {"id": "IDEA-1", "epic": ""}


def section(lines):
    return "## Split remainders\n\n" + ("\n".join(lines) if lines else "None.") + "\n"


def spec(lines=(), **fm):
    head = {"id": "SPEC-0002", "source_idea": "IDEA-1", **fm}
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in head.items()) + "---\n\n" + section(lines)


def _git(repo, *args):
    subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                    "-c", "commit.gpgsign=false", *args], cwd=repo, check=True, capture_output=True)


def make_repo(tmp_path, files):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    return repo


def record(tmp_path, before, mode="revise", *, k=1, brief=None):
    """A `state.spec_write` record taken over a repo whose baseline file has the lines `before`."""
    base = ORIG if mode == "split" else PATH
    repo = make_repo(tmp_path, {base: spec(before)})
    sw = SW.snapshot(repo, mode=mode, number=2, path=PATH, original=ORIG, brief=brief)
    if mode == "split":
        sw["split"] = {"k": k, "original": "SPEC-0005"}
    return sw


def check(sw, after, fm=None, idea=IDEA):
    return SW._remainder_problems(section(after), fm or {"source_idea": "IDEA-1"}, "SPEC-0002",
                                  idea, sw)


def rejected(problems, *needles):
    assert problems, "accepted"
    assert all(p.startswith("split remainders:") for p in problems), problems
    for needle in needles:
        assert any(needle in p for p in problems), (needle, problems)


# ---- the baseline ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["write", "revise", "split", "amend"])
def test_snapshot_records_the_lines_at_head_per_mode(tmp_path, mode):
    repo = make_repo(tmp_path, {PATH: spec([UNFILED]), ORIG: spec([IDEA_LINE])})
    # only what is committed counts
    (repo / PATH).write_text(spec([SPEC_LINE]))
    (repo / ORIG).write_text(spec([SPEC_LINE]))
    brief = {"suggested_splits": [{"title": "a"}, {"title": "b"}]}
    sw = SW.snapshot(repo, mode=mode, number=2, path=PATH, original=ORIG, brief=brief)
    want = {"write": [], "revise": [("unfiled", None, "CSV export", UNFILED)],
            "amend": [("unfiled", None, "CSV export", UNFILED)],
            "split": [("idea", "IDEA-7", "Import", IDEA_LINE)]}[mode]
    assert [(b["kind"], b["ref"], b["title"], b["line"]) for b in sw["remainders_before"]] == want
    assert sw["suggested_splits"] == (2 if mode == "revise" else 0)


def test_snapshot_records_a_malformed_line(tmp_path):
    sw = record(tmp_path, ["- only a title"])
    assert sw["remainders_before"] == [
        {"kind": "malformed", "ref": None, "title": None, "line": "- only a title"}]


def test_an_unreadable_baseline_file_fails_the_snapshot(tmp_path):
    repo = make_repo(tmp_path, {})
    with pytest.raises(GitError):
        SW.snapshot(repo, mode="revise", number=2, path=PATH)


# ---- the section and the grammar ---------------------------------------------------------------

def _content(mode, body, tmp_path):
    sw = {"mode": mode, "remainders_before": [], "fm_before": {},
          "expected_fm": {"id": "SPEC-0002", "status": "accepted", "kind": "feature",
                          "supersedes": [], "depends_on": []}, "split": {"k": 1}}
    text = f"---\nid: SPEC-0002\n---\n\n{body}"
    return [p for p in SW._content_problems(tmp_path, text, "SPEC-0002", IDEA, sw)
            if "plit remainders" in p]


@pytest.mark.parametrize("mode", ["write", "revise", "split", "amend"])
def test_the_section_is_required_and_parsed_in_every_mode(tmp_path, mode):
    assert _content(mode, "## Context\n\nx\n", tmp_path) == [
        "body: missing section '## Split remainders'"]
    rejected(_content(mode, section(["- only a title"]), tmp_path), "- only a title")
    assert _content(mode, section([]), tmp_path) == []
    assert _content(mode, section([UNFILED, IDEA_LINE, SPEC_LINE]), tmp_path) == []


# ---- the rules ---------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [DROPPED, DEFERRED])
def test_only_a_human_drops_or_defers(tmp_path, line):
    sw = record(tmp_path, [line])
    assert check(sw, [line]) == []
    rejected(check(sw, [line, "- dropped: nah — Other"]), "only a human", "Other")
    rejected(check(sw, [line.replace("later", "much later").replace("not wanted", "no")]),
             "only a human")


@pytest.mark.parametrize("ref,fm,idea", [
    ("SPEC-0002", {}, IDEA),                                        # this spec
    ("SPEC-0005", {}, IDEA),                                        # the split's original
    ("IDEA-3", {"source_idea": "IDEA-3"}, IDEA),                    # the spec's source idea
    ("IDEA-1", {}, IDEA),                                           # the campaign's idea
])
def test_an_added_line_cannot_name_itself(tmp_path, ref, fm, idea):
    sw = record(tmp_path, [], mode="split")
    line = f"- {ref} — Self" + ("" if ref.startswith("SPEC") else " — s")
    rejected(check(sw, [line], fm=fm or {"source_idea": "none"}, idea=idea), ref)
    assert check(sw, [UNFILED], fm=fm, idea=idea) == []


def test_a_line_present_at_the_start_may_name_the_idea(tmp_path):
    sw = record(tmp_path, ["- IDEA-1 — Rest — r"])
    assert check(sw, ["- IDEA-1 — Rest — r"]) == []


@pytest.mark.parametrize("mode", ["revise", "amend"])
@pytest.mark.parametrize("line", TRACKED)
def test_a_tracked_line_stays(tmp_path, mode, line):
    sw = record(tmp_path, [line], mode=mode)
    assert check(sw, [line]) == []
    rejected(check(sw, []), "must stay", line)


def test_a_tracked_line_is_kept_by_its_reference(tmp_path):
    sw = record(tmp_path, [IDEA_LINE, SPEC_LINE])
    assert check(sw, ["- IDEA-7 — Importing — reworded", "- SPEC-0009 — A new title"]) == []


def test_an_unfiled_line_may_gain_an_idea_id_or_go(tmp_path):
    sw = record(tmp_path, [UNFILED])
    assert check(sw, ["- IDEA-40 — csv   Export — write the rows as CSV"]) == []
    assert check(sw, []) == []


def test_split_part_one_keeps_every_line_of_the_original(tmp_path):
    every = [UNFILED, *TRACKED]
    sw = record(tmp_path, every, mode="split", k=1)
    assert check(sw, every) == []
    for i, line in enumerate(every):
        rejected(check(sw, every[:i] + every[i + 1:]), line)


def test_later_split_parts_carry_nothing(tmp_path):
    every = [UNFILED, *TRACKED]
    sw = record(tmp_path, every, mode="split", k=2)
    assert check(sw, []) == []
    assert check(sw, ["- Something new — of this part"]) == []
    for line in [*every, "- csv export — reworded", "- IDEA-8 — Again — same idea"]:
        rejected(check(sw, [line]), "not part 2")


@pytest.mark.parametrize("retry", [False, True])
def test_a_revise_after_a_split_review_declares_the_other_splits(tmp_path, retry):
    brief = {"suggested_splits": [{"title": t} for t in "abc"], "human_notes": ["try again"],
             **({"write_problems": ["x"]} if retry else {})}
    sw = record(tmp_path, [UNFILED], brief=brief)
    two = [UNFILED, "- b — second", "- c — third"]
    assert check(sw, two) == []
    rejected(check(sw, two[:2]), "at least 2 new lines", "got 1")


def test_a_record_without_a_baseline_checks_section_and_grammar_only():
    sw = {"mode": "revise", "suggested_splits": 3}
    assert check(sw, [DROPPED, "- IDEA-1 — Self — s"]) == []
    rejected(check(sw, ["- only a title"]), "- only a title")


# ---- removed unfiled lines ---------------------------------------------------------------------

def test_gone_lines(tmp_path):
    sw = record(tmp_path, [UNFILED, "- Sync — keep in step", IDEA_LINE, "- only a title"])
    assert SW.gone_remainders(sw, spec(["- IDEA-4 — SYNC — keep", IDEA_LINE,
                                        "- only a title — with a scope"])) == [
        {"title": "CSV export", "line": UNFILED}]
    assert [g["title"] for g in SW.gone_remainders(sw, spec([IDEA_LINE]))] == [
        "CSV export", "Sync", "- only a title"]
    assert SW.gone_remainders({**sw, "mode": "split"}, spec([])) == []


@pytest.mark.parametrize("before", [[], ["None.", UNFILED]])
def test_an_empty_section_or_a_stray_none_is_not_a_removed_line(tmp_path, before):
    repo = make_repo(tmp_path, {PATH: "## Split remainders\n\n" + "\n".join(before) + "\n"})
    sw = SW.snapshot(repo, mode="revise", number=2, path=PATH)
    assert [b["kind"] for b in sw["remainders_before"]] == ["unfiled"] * bool(before)
    assert SW.gone_remainders(sw, spec(before[1:])) == []


# ---- the prompts -------------------------------------------------------------------------------

def _flat(text):
    return " ".join(text.split())


@pytest.mark.parametrize("mode", ["write", "revise", "split", "amend"])
def test_write_rules_state_the_rule(mode):
    sw = {"path": PATH, "number": 2, "fm_before": {},
          "expected_fm": {"id": "SPEC-0002", "status": "accepted", "kind": "feature",
                          "supersedes": ["SPEC-0005"], "depends_on": []},
          "split": {"k": 1, "n": 2, "original": "SPEC-0005",
                    "parts": [{"title": "a", "scope": "s"}, {"title": "b", "scope": "t"}]}}
    rules = SW.write_rules(mode, sw, IDEA, None)
    for words in ("`## Split remainders` is required", "not only a Non-goals bullet", "`None.`",
                  "`dropped:` or `deferred:`", "never remove a tracked line"):
        assert words in rules, words
    if mode == "split":
        assert 'listed under Non-goals as "part of the split of SPEC-0005"' in rules
        assert "get no `## Split remainders` line" in rules
        assert "Copy every line of the original's" in rules
        second = SW.write_rules(mode, {**sw, "split": {**sw["split"], "k": 2}}, IDEA, None)
        assert "Copy no line of the original's" in second and "part of the split of" in second


def test_write_rules_after_a_split_review():
    brief = {"suggested_splits": [{"title": "a"}, {"title": "b"}, {"title": "c"}]}
    rules = SW.write_rules("revise", {"path": PATH, "suggested_splits": 3}, IDEA, brief)
    assert ("add one `## Split remainders` line for each other suggested split (at least 2 new "
            "lines)") in rules
    assert "list the rest under Non-goals" not in rules and "not siblings" in rules
    one = SW.write_rules("revise", {"path": PATH}, IDEA, {"suggested_splits": [{"title": "a"}]})
    assert "not siblings" in one and "new lines" not in one


def test_the_personas_and_the_schema_state_the_rule():
    personas = ROOT / "src/nightwright/agentic/personas"
    writer = _flat((personas / "spec_writer.md").read_text())
    for words in ("Every spec carries `## Split remainders`", "not only a Non-goals bullet",
                  "write `None.`", "Never write `dropped:` or `deferred:`",
                  "Never remove a tracked line",
                  "Another part of the same split is not left-out scope: it gets no line, in any "
                  'mode. It is listed under Non-goals as "part of the split of SPEC-NNNN".',
                  "`supersedes` names the same original"):
        assert words in writer, words
    reviewer = _flat((personas / "spec_reviewer.md").read_text())
    assert re.search(r"\*\*Left-out scope\*\*.*?is a `major` finding", reviewer)
    for words in ("also when it is listed under Non-goals", "Another part of the same split",
                  "A sibling is a Non-goals bullet marked as part of a split, or a spec whose "
                  "`supersedes` names the same original as this one."):
        assert words in reviewer, words
    schema = _flat((ROOT / "docs/specs/SCHEMA.md").read_text())
    assert re.search(r"written by the queue writer must carry the section", schema)
