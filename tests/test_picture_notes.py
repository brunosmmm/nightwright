"""SPEC-0791: the picture notes of four roles, the switch, and the comparison of a picture's files
and marks with the files that changed."""
import os
import subprocess
from pathlib import Path

import pytest

from test_agentic_e2e import make_cfg, make_repo, script
from test_agentic_personas import _cfg, _project_cfg, _state
from nightwright import pictures as PIC
from nightwright.agentic import personas as PS
from nightwright.agentic import picture_notes as PN
from nightwright.agentic import sessions as SS
from nightwright.agentic import spec_review as SR
from nightwright.agentic.profiles import resolve_profile

pytestmark = pytest.mark.fast

TEMPLATES = Path(PN.__file__).resolve().parent / "personas"
ROLES = ("spec_writer", "spec_reviewer", "implementer", "conformance_reviewer")
NOT_COMPARED = "The files were not compared."


def _read(name):
    return (TEMPLATES / name).read_text(encoding="utf-8").strip()


def _switch(root, value="true"):
    folder = Path(root) / "docs" / "specs" / "map"
    folder.mkdir(parents=True, exist_ok=True)
    line = "" if value is None else f"pictures: {value}\n"
    (folder / "_map.yaml").write_text(f"{line}covers: [src/**]\n")


def _request(tmp_path, persona, root, state=None):
    cfg = _cfg(tmp_path)
    project = {**_project_cfg(), "_root": str(root)}
    return PS.build_request(cfg, resolve_profile(cfg), project, state or _state(tmp_path),
                            persona, run_dir=tmp_path / "r")


def _flat(text):
    return " ".join(text.split())


# ---- the note -------------------------------------------------------------------------------

@pytest.mark.parametrize("persona", ROLES)
def test_note_is_the_role_text_and_the_shared_rules(tmp_path, persona):
    _switch(tmp_path)
    note = PN.note(persona, tmp_path)
    role, rules = _read(f"pictures_{persona}.md"), _read("picture_rules.md")
    assert note.startswith(role) and note.endswith(rules)
    if persona != "conformance_reviewer":
        assert note == f"{role}\n\n{rules}"


@pytest.mark.parametrize("value", ["false", "yes please", "1", ""])
def test_note_is_empty_when_the_switch_is_off(tmp_path, value):
    _switch(tmp_path, value)
    assert [PN.note(p, tmp_path) for p in ROLES] == ["", "", "", ""]


@pytest.mark.parametrize("persona", ROLES)
def test_a_map_without_the_key_gives_the_note_and_the_prompt(tmp_path, persona):    # SPEC-0793
    root = tmp_path / "root"
    _switch(root, None)
    role, rules = _read(f"pictures_{persona}.md"), _read("picture_rules.md")
    note = PN.note(persona, root)
    assert note.startswith(role) and note.endswith(rules)
    prompt = _request(tmp_path, persona, root).prompt
    assert "\n\n" + role in prompt and prompt.endswith(rules + "\n")


@pytest.mark.parametrize("persona", ROLES)
def test_a_project_without_a_map_gets_no_note_in_the_prompt(tmp_path, persona):    # SPEC-0793
    prompt = _request(tmp_path, persona, tmp_path / "root").prompt
    assert _read(f"pictures_{persona}.md") not in prompt and _read("picture_rules.md") not in prompt


def test_the_shared_rules_stand_alone_and_state_the_limits():                     # SPEC-0793
    rules = _flat(_read("picture_rules.md"))
    assert ('The format is shown below, and the "Picture blocks" section of '
            "`docs/specs/SCHEMA.md` says more where the project has one.") in rules
    for needle in ("`part`, `inside` and each name at most 40",
                   "a link label at most 40 (and 4 words)",
                   "`says`, `where` and each field at most 60", "`file` at most 120",
                   "at most 6 `fields`", "at most 20 `links`"):
        assert needle in rules, needle


def test_note_is_empty_without_a_map_a_root_or_a_role(tmp_path):
    assert PN.note("implementer", tmp_path) == ""
    assert PN.note("implementer", None) == ""
    _switch(tmp_path)
    assert PN.note("test_reviewer", tmp_path) == ""


def test_the_role_texts_ask_for_what_the_design_says():
    writer = _flat(_read("pictures_spec_writer.md"))
    assert "`### Map changes`" in writer and "`picture: none`" in writer and "`part`" in writer
    reviewer = _flat(_read("pictures_spec_reviewer.md"))
    for needle in ("every fact", "was needed and is missing", "`does`", "`### Map changes`",
                   "`major`", "`suggested_fix`"):
        assert needle in reviewer
    implementer = _flat(_read("pictures_implementer.md"))
    for needle in ("`### Map changes`", "`owns`", "`### As shipped`",
                   "Never edit the block outside it"):
        assert needle in implementer
    # SPEC-0808: the records rule
    for text in (writer, implementer, reviewer):
        assert "When the project has `docs/specs/map/_records.yaml`" in text
        assert "adds, removes or renames a kind of stored record" in text
        assert "changes where one is kept" in text and "how records relate" in text
    assert "`### Map changes`" in writer.split("_records.yaml`:", 1)[1]
    assert "apply that to `_records.yaml` in the same change" in implementer
    assert "holds that change under `### Map changes`" in reviewer
    conformance = _flat(_read("pictures_conformance_reviewer.md"))
    for needle in ("A false fact in a picture, or a part description that is no longer true, is "
                   "`must_fix`", "`### As shipped`", "not findings",
                   "A red-base fix has no spec and so no picture to check",
                   "do not ask it to edit `docs/specs/`"):
        assert needle in conformance
    rules = _read("picture_rules.md")
    assert '"Picture blocks" section of `docs/specs/SCHEMA.md`' in _flat(rules)
    assert "`docs/specs/map/`" in _flat(rules)


# ---- the prompts ----------------------------------------------------------------------------

@pytest.mark.parametrize("persona", ROLES)
def test_build_request_adds_the_note_only_when_on(tmp_path, monkeypatch, persona):
    root = tmp_path / "root"
    _switch(root, "false")
    off = _request(tmp_path, persona, root).prompt
    assert _read(f"pictures_{persona}.md") not in off and _read("picture_rules.md") not in off
    with monkeypatch.context() as m:
        m.setattr(PN, "note", lambda *a, **k: "")
        assert _request(tmp_path, persona, root).prompt == off
    _switch(root)
    on = _request(tmp_path, persona, root).prompt
    assert on.startswith(off.rstrip("\n") + "\n\n" + _read(f"pictures_{persona}.md"))
    assert on.endswith(_read("picture_rules.md") + "\n")


@pytest.mark.parametrize("persona", ROLES)
@pytest.mark.parametrize("on", [True, False])
def test_a_continued_session_and_its_fallback_get_the_note(tmp_path, monkeypatch, persona, on):
    root = tmp_path / "root"
    _switch(root, "true" if on else "false")
    monkeypatch.setattr(SS, "managed", lambda state, p: True)
    monkeypatch.setattr(SS, "shape", lambda *a, **k: {
        "prompt": "CONTINUED", "fresh_prompt": "FRESH", "resume_session": "s-1"})
    req = _request(tmp_path, persona, root)
    for sent, was in ((req.prompt, "CONTINUED"), (req.fresh_prompt, "FRESH")):
        if not on:
            assert sent == was
            continue
        assert sent.startswith(was + "\n\n" + _read(f"pictures_{persona}.md"))
        assert sent.endswith(_read("picture_rules.md") + "\n")


@pytest.mark.parametrize("value", ["true", None])     # None: a map with no key (SPEC-0793)
def test_nw_spec_review_adds_the_reviewers_note_only_when_on(tmp_path, monkeypatch, value):
    repo = make_repo(tmp_path, review=False)
    verdict = {"verdict": "approve", "size": "s", "tone": "cost-effective", "rationale": "ok",
               "findings": [], "suggested_splits": []}
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [
        {"persona": "spec_reviewer", "verdict": verdict, "cost_usd": 0.1}] * 3))
    seen, real = [], SR.select_runner

    class Spy:
        def __init__(self, runner):
            self.runner = runner

        def run(self, req):
            seen.append(req.prompt)
            return self.runner.run(req)

    monkeypatch.setattr(SR, "select_runner", lambda c, **k: Spy(real(c, **k)))
    SR.review_spec(cfg, "SPEC-0001")                        # no map
    _switch(repo, "false")
    SR.review_spec(cfg, "SPEC-0001")
    _switch(repo, value)
    SR.review_spec(cfg, "SPEC-0001")
    off, false, on = seen
    assert _read("pictures_spec_reviewer.md") not in off and _read("picture_rules.md") not in off
    assert false == off
    assert on == PN.append(off, PN.note("spec_reviewer", repo))
    assert _read("pictures_spec_reviewer.md") in on


# ---- compare ---------------------------------------------------------------------------------

def _content(*parts, kind="design change"):
    return {"part": "P", "pictures": [{"type": kind, "title": "t", "parts": list(parts)}]}


@pytest.mark.parametrize("file", ["src/pkg/a.py", "a.py", "pkg/a.py", "pkg", "src/pkg", "pkg/"])
def test_compare_matches_a_path_a_name_and_a_folder(file):
    marked = _content({"name": "A", "mark": "changed", "file": file})
    assert PIC.compare(marked, {"src/pkg/a.py": "M"}, ["src/pkg/a.py"]) == []
    plain = _content({"name": "A", "file": file})
    assert PIC.compare(plain, {}, ["src/pkg/a.py"]) == []


@pytest.mark.parametrize("file", ["b.py", "kg/a.py", "a", "other"])
def test_compare_reports_a_file_that_matches_nothing_once(file):
    content = _content({"name": "A", "mark": "new", "file": file})
    assert PIC.compare(content, {"src/pkg/x.py": "M"}, ["src/pkg/a.py", "src/pkg/x.py"]) \
        == [f"`A`: `{file}` matches no file of the project."]


def test_compare_reports_a_mark_without_a_change_and_a_change_without_a_mark():
    content = _content({"name": "A", "mark": "new", "file": "a.py"},
                       {"name": "B", "file": "b.py"}, {"name": "C"})
    assert PIC.compare(content, {"b.py": "M"}, ["a.py", "b.py"]) == [
        "`A` is marked new, but no changed file matches `a.py`.",
        "`B` has no mark, but a file matching `b.py` changed."]


def test_compare_counts_a_deleted_file_as_changed():
    content = _content({"name": "A", "mark": "removed", "file": "a.py"})
    assert PIC.compare(content, {"a.py": "D"}, []) == []


def test_compare_ignores_other_pictures_and_no_content():
    other = _content({"name": "A", "mark": "new", "file": "a.py"}, kind="stored data")
    assert PIC.compare(other, {}, []) == []
    assert PIC.compare(None, {"a.py": "M"}, []) == []


def test_compare_says_a_mismatch_of_two_pictures_once():
    content = _content({"name": "A", "mark": "new", "file": "a.py"})
    content["pictures"] *= 2
    assert PIC.compare(content, {}, ["a.py"]) == [
        "`A` is marked new, but no changed file matches `a.py`."]


# ---- the changed files -----------------------------------------------------------------------

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_CONFIG_NOSYSTEM": "1"}


def _block(*parts):
    lines = "".join(f"      - {{{p}}}\n" for p in parts)
    return ("```nw-picture\npart: P\npictures:\n  - type: design change\n    title: t\n"
            f"    parts:\n{lines}```\n")


PARTS = ("name: Committed, mark: changed, file: committed.py",
         "name: Uncommitted, mark: changed, file: edited.py",
         "name: Untracked, mark: new, file: untracked.py",
         "name: Renamed from, mark: removed, file: old_name.py",
         "name: Renamed to, mark: new, file: new_name.py",
         "name: Silent, file: silent.py",
         "name: Idle, mark: changed, file: idle.py")


def _work(tmp_path, spec):
    """The state's worktree: a commit, an edit and an untracked file on `nw/x`, and `main` moved
    on after the branch point."""
    st = _state(tmp_path, state="REVIEWING")
    wt = Path(st["repo"]["worktree"])

    def git(*args):
        subprocess.run(["git", "-C", str(wt), *args], check=True, capture_output=True,
                       env={**os.environ, **ENV})
    (wt / st["spec"]["rel_path"]).write_text(spec)
    for name in ("committed.py", "edited.py", "old_name.py", "silent.py", "idle.py"):
        (wt / name).write_text(f"# {name}\n")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "nw/x")
    git("checkout", "-q", "main")                   # others land on `main`: not this branch's
    (wt / "idle.py").write_text("landed on main\n")
    git("commit", "-q", "-a", "-m", "landed")
    git("checkout", "-q", "nw/x")
    (wt / "committed.py").write_text("changed\n")
    (wt / "silent.py").write_text("changed\n")
    git("mv", "old_name.py", "new_name.py")
    git("commit", "-q", "-a", "-m", "change")
    (wt / "edited.py").write_text("changed\n")
    (wt / "untracked.py").write_text("new\n")
    return st, wt


def _listed(prompt):
    section = prompt.split("\n### Picture against changed files\n\n", 1)[1]
    return section.split("\n\n", 1)[0].splitlines()


def test_the_conformance_prompt_lists_the_mismatches(tmp_path):
    st, wt = _work(tmp_path, _block(*PARTS))
    _switch(tmp_path / "root")
    prompt = _request(tmp_path, "conformance_reviewer", tmp_path / "root", st).prompt
    assert _listed(prompt) == [
        "- `Silent` has no mark, but a file matching `silent.py` changed.",
        "- `Idle` is marked changed, but no changed file matches `idle.py`."]


def test_the_block_under_as_shipped_is_the_one_compared(tmp_path):
    spec = (_block(*PARTS) + "\n## As shipped\n\n"
            + _block("name: Committed, mark: changed, file: committed.py",
                     "name: Silent, mark: changed, file: silent.py",
                     "name: Idle, file: idle.py"))
    st, wt = _work(tmp_path, spec)
    _switch(tmp_path)
    note = PN.note("conformance_reviewer", tmp_path, worktree=wt, base="main",
                   spec_path=wt / st["spec"]["rel_path"])
    assert _listed(note) == ["No mismatch."]


@pytest.mark.parametrize("spec", ["no block here\n", "```nw-picture\npart: P\npicture: none\n```\n"])
def test_without_a_design_change_picture_the_list_is_left_out(tmp_path, spec):
    st, wt = _work(tmp_path, spec)
    _switch(tmp_path)
    note = PN.note("conformance_reviewer", tmp_path, worktree=wt, base="main",
                   spec_path=wt / st["spec"]["rel_path"])
    assert "\n### Picture against changed files" not in note and NOT_COMPARED not in note
    assert note.startswith(_read("pictures_conformance_reviewer.md"))


def test_a_red_base_fix_has_no_comparison_section(tmp_path):
    st = _state(tmp_path, state="REVIEWING", kind="fixforward", spec={"rel_path": None},
                spec_id=None, red_episode=1, red_brief="fix it")
    _switch(tmp_path / "root")
    prompt = _request(tmp_path, "conformance_reviewer", tmp_path / "root", st).prompt
    assert _read("pictures_conformance_reviewer.md") in prompt
    assert "\n### Picture against changed files" not in prompt and NOT_COMPARED not in prompt


@pytest.mark.parametrize("broken", ["base", "worktree", "spec", "not utf-8", "file list"])
def test_what_cannot_be_read_is_not_compared_and_does_not_raise(tmp_path, monkeypatch, broken):
    st, wt = _work(tmp_path, _block(*PARTS))
    _switch(tmp_path)
    args = {"worktree": wt, "base": "main", "spec_path": wt / st["spec"]["rel_path"]}
    if broken == "base":
        args["base"] = "no-such-ref"                        # git fails
    elif broken == "worktree":
        args["worktree"] = tmp_path / "gone"
    elif broken == "spec":
        args["spec_path"] = wt / "gone.md"
    elif broken == "file list":
        monkeypatch.setattr(PN.system_map, "_current_files", lambda root: None)
    else:
        args["spec_path"].write_bytes(b"\xff\xfe")
    note = PN.note("conformance_reviewer", tmp_path, **args)
    assert _listed(note) == [NOT_COMPARED]


# ---- arrows and words (SPEC-0822) -----------------------------------------------------------

WORDS = "(free, available, own, all, always, only)"


def test_the_rules_and_both_reviewers_ask_for_the_arrow_and_word_checks():
    text = _read("picture_rules.md")
    rules = _flat(text)
    assert ("For each arrow, and each step from one actor to another, find the function that does "
            "the call, read or write (for unbuilt work, the one the spec's Design names). If it "
            "belongs to another box of the picture, the arrow goes through that box.") in rules
    assert (f"Compare each condition or limit in a title or text {WORDS} with the one in the code "
            "or the spec") in rules
    assert len(text.splitlines()) <= 87
    reviewer = _flat(_read("pictures_spec_reviewer.md"))
    assert ("For every arrow and step, find the function that does the call, read or write, and "
            "check that the arrow goes through the box that owns it.") in reviewer
    assert f"Compare every condition or limit {WORDS} with the one in the code or the spec" in reviewer
    # the `major` sentence still closes the list, so it covers the new bullet
    assert reviewer.index(WORDS) < reviewer.index("Each failure is a `major` finding")
    conformance = _flat(_read("pictures_conformance_reviewer.md"))
    assert ("For every arrow and step, find the built function that does the call, read or write: "
            "the arrow goes through the box that owns it.") in conformance
    assert f"Compare every condition or limit {WORDS} with the built code." in conformance


def _effective(number):
    specs = Path(__file__).resolve().parents[1] / "docs" / "specs"
    [path] = specs.glob(f"{number}-*.md")
    content, problems = PIC.read(path.read_text(encoding="utf-8"))
    assert problems == []
    [picture] = content["pictures"]
    return picture


def test_the_effective_picture_of_spec_0804_trims_through_the_dependency_cache():
    links = [tuple(link) for link in _effective("0804")["links"]]
    ends = [link[:2] for link in links]
    assert ("Worker clean-up", "Saved installs") not in ends
    assert ("Worker clean-up", "Dependency cache", "asks to trim") in links
    assert ("Dependency cache", "Saved installs", "reads, writes, trims") in links


def test_the_effective_picture_of_spec_0812_says_in_service():
    picture = _effective("0812")
    assert picture["title"] == "With no other worker in service, gates wait out an update, to a limit"
    said = [step["says"] for step in picture["steps"]]
    assert "becomes due with no other worker in service" in said
    assert not any("free" in says for says in said)


def test_the_effective_picture_of_spec_0798_says_agent_jobs_share_the_slots():
    says = {part["name"]: part.get("says") for part in _effective("0798")["parts"]}
    assert says["Tests"] == "Snapshots the files; agent jobs get a limit, share slots"
