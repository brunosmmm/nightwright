"""SPEC-0788: the system map, its check and the three places that run it."""
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import cli as CLI
from nightwright import pictures
from nightwright import system_map as SM
from nightwright.agentic import project as P

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
MAP = "docs/specs/map"
BASE_MAP = 'title: t\ncovers:\n  - src/**\n  - tools/**\n'


@pytest.fixture(autouse=True)
def _no_nw_base(monkeypatch):
    monkeypatch.delenv("NW_BASE", raising=False)    # a gate run sets it


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def put(repo, rel, text):
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return path


def lines(n):
    return "x\n" * n


def entry(name="A", owns=("src/a/**",), extra=""):
    return (f"name: {name}\ndoes: does things\n" + extra
            + ("owns:\n" + "".join(f"  - '{o}'\n" for o in owns) if owns else ""))


def commit(repo, message="c"):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def make(tmp_path, *, files=None, maps=None, branch="main"):
    """A repository with a map on `branch`, checked out on `work`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, text in {"src/a/one.py": lines(3), **(files or {})}.items():
        put(repo, rel, text)
    for name, text in {"_map.yaml": BASE_MAP, "a.yaml": entry(), **(maps or {})}.items():
        put(repo, f"{MAP}/{name}", text)
    git(repo, "init", "-q", "-b", branch)
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "work")
    return repo


def errors(repo, base=None):
    return SM.check(repo, base)["errors"]


# ---- the format --------------------------------------------------------------------------------

def problems(tmp_path, maps):
    for name, text in maps.items():
        put(tmp_path, f"{MAP}/{name}", text)
    return SM.load_map(tmp_path)["problems"]


def test_load_map_reads_both_formats(tmp_path):
    put(tmp_path, f"{MAP}/_map.yaml", BASE_MAP)
    put(tmp_path, f"{MAP}/a.yaml", entry("Agent runs", owns=()))
    put(tmp_path, f"{MAP}/b.yaml",
        entry("N" * 40, extra="in: Agent runs\nuses:\n  Store: one two three four\n  Agent runs: ''\n")
        .replace("does things", "d" * 80))
    put(tmp_path, f"{MAP}/c.yaml", entry("Store", owns=(), extra="kind: store\n"))
    put(tmp_path, f"{MAP}/d.yaml", entry("Out", owns=(), extra="kind: outside\n"))
    doc = SM.load_map(tmp_path)
    assert doc["problems"] == []
    assert doc["title"] == "t" and doc["covers"] == ["src/**", "tools/**"]
    by_name = {e["name"]: e for e in doc["entries"]}
    assert list(by_name) == ["Agent runs", "N" * 40, "Store", "Out"]
    inner = by_name["N" * 40]
    assert inner["in"] == "Agent runs" and inner["kind"] == "part" and inner["owns"] == ["src/a/**"]
    assert inner["uses"] == {"Store": "one two three four", "Agent runs": ""}
    assert by_name["Store"]["kind"] == "store"


def test_title_is_optional(tmp_path):
    assert problems(tmp_path, {"_map.yaml": "covers: ['src/**']\n", "a.yaml": entry()}) == []


@pytest.mark.parametrize("maps, needle", [
    ({"_map.yaml": "title: t\n"}, "'covers' must be a non-empty list"),
    ({"_map.yaml": "covers: []\n"}, "'covers' must be a non-empty list"),
    ({"_map.yaml": "covers: src/**\n"}, "'covers' must be a non-empty list"),
    ({"_map.yaml": "covers: ['src/**', 3]\n"}, "'covers' must be a non-empty list"),
    ({"_map.yaml": BASE_MAP + "color: red\n"}, "unknown key 'color'"),
    ({"_map.yaml": "title: 3\ncovers: ['src/**']\n"}, "'title' must be text"),
    ({"_map.yaml": "- a\n"}, "not a mapping"),
    ({"a.yaml": "name: [\n"}, "not valid YAML"),
    ({"a.yaml": b"\xff\n"}, "not valid YAML"),
    ({"a.yaml": ""}, "not a mapping"),
    ({"a.yaml": entry(extra="at: [1, 2]\n")}, "unknown key 'at'"),
    ({"a.yaml": "does: d\nowns: [x]\n"}, "'name' is required"),
    ({"a.yaml": entry("N" * 41)}, "'name' is required: 1 to 40"),
    ({"a.yaml": "name: A\nowns: [x]\n"}, "'does' is required"),
    ({"a.yaml": entry().replace("does things", "d" * 81)}, "'does' is required: 1 to 80"),
    ({"a.yaml": entry(extra="kind: box\n")}, "'kind' must be one of"),
    ({"a.yaml": entry(extra="in: 3\n")}, "'in' must be the name"),
    ({"a.yaml": entry(extra="uses: [B]\n")}, "'uses' must map"),
    ({"a.yaml": entry(extra="uses:\n  A: 3\n")}, "needs a name and a label"),
    ({"a.yaml": entry(extra="uses:\n  A: one two three four five\n")}, "more than 4 words"),
    ({"a.yaml": entry() .replace("owns:\n  - 'src/a/**'\n", "owns: src/**\n")},
     "'owns' must be a list"),
    ({"a.yaml": entry(), "b.yaml": entry()}, "duplicate name 'A'"),
    ({"a.yaml": entry(extra="in: Nowhere\n")}, "'in' names no entry: 'Nowhere'"),
    ({"a.yaml": entry(extra="uses:\n  Nowhere: ''\n")}, "'uses' names no entry: 'Nowhere'"),
    ({"a.yaml": entry("A"), "b.yaml": entry("B", extra="in: A\n"),
      "c.yaml": entry("C", extra="in: B\n")}, "one level only"),
    ({"a.yaml": entry(owns=())}, "a part needs 'owns'"),
])
def test_format_rules(tmp_path, maps, needle):
    found = problems(tmp_path, {"_map.yaml": BASE_MAP, **maps})
    assert any(needle in p and p.startswith(f"{MAP}/") for p in found), found


def test_yaml_files_without_map_file_are_a_problem(tmp_path):
    [problem] = problems(tmp_path, {"a.yaml": entry()})
    assert "_map.yaml: missing" in problem


def test_no_map_folder_or_no_yaml_is_no_map(tmp_path):
    assert SM.load_map(tmp_path) is None
    put(tmp_path, f"{MAP}/notes.txt", "x")
    assert SM.load_map(tmp_path) is None
    assert SM.check(tmp_path) == {"errors": [], "warnings": [], "unplaced": []}
    assert SM.unplaced(tmp_path) == []


PATTERNS = ["src/**", "src/*.py", "src/a?/x.py", "src/**/x.py", "src/a/", "src/a/b.py", "**/x.py",
            "tools/spec_*", "/src/a/*", "src/**b/x.py"]
PATHS = ["src/x.py", "src/a/x.py", "src/ab/x.py", "src/a/b/x.py", "src/a/b.py", "src/a",
         "x.py", "deep/x.py", "tools/spec_lint.py", "tools/sub/spec_x", "lib/src/a/b.py"]


@pytest.mark.parametrize("pattern", PATTERNS)
def test_patterns_agree_with_gate_paths(pattern):
    for path in PATHS:
        assert bool(SM.pattern_re(pattern).match(path)) is P.path_matches([pattern], path), path


@pytest.mark.parametrize("pattern, inside, deeper", [
    ("x.py", "x.py", "deep/x.py"), ("tools/", "tools/a", "deep/tools/a")])
def test_patterns_are_anchored_at_the_root(pattern, inside, deeper):
    assert SM.pattern_re(pattern).match(inside)
    assert not SM.pattern_re(pattern).match(deeper)


# ---- the file rules ----------------------------------------------------------------------------

@pytest.mark.parametrize("text, fails", [
    (lines(400), True), (lines(399), False),
    (lines(399) + "no newline", True), (lines(398) + "no newline", False)])
def test_new_file_size_boundary(tmp_path, text, fails):
    repo = make(tmp_path)
    put(repo, "src/big.py", text)                      # untracked
    result = SM.check(repo)
    assert [p for p, _ in result["unplaced"]] == ["src/big.py"]
    assert bool(result["errors"]) is fails
    out = []
    assert SM.run(repo, echo=out.append) == int(fails)
    listed = "system map: not placed yet: src/big.py" in out
    assert listed is not fails
    if fails:
        assert "src/big.py" in out[-1] and "owns" in out[-1]        # errors come last


@pytest.mark.parametrize("state", ["untracked", "staged", "committed"])
def test_uncommitted_and_committed_files_are_judged(tmp_path, state):
    repo = make(tmp_path)
    put(repo, "src/big.py", lines(400))
    if state != "untracked":
        git(repo, "add", "-A")
    if state == "committed":
        git(repo, "commit", "-q", "-m", "more")
    assert "src/big.py (400 lines)" in errors(repo)[0]


def test_ignored_binary_placed_and_uncovered_files_pass(tmp_path):
    repo = make(tmp_path, files={".gitignore": "src/ignored.py\n"})
    put(repo, "src/ignored.py", lines(500))
    put(repo, "src/blob.bin", b"\0" + lines(500).encode())
    put(repo, "src/a/big.py", lines(500))
    put(repo, "tests/test_big.py", lines(500))
    result = SM.check(repo)
    assert result["errors"] == [] and result["unplaced"] == [("src/blob.bin", None)]


def test_a_file_already_at_base_does_not_fail(tmp_path):
    repo = make(tmp_path, files={"src/old.py": lines(500)})
    put(repo, "src/old.py", lines(600))
    assert SM.check(repo) == {"errors": [], "warnings": [], "unplaced": []}
    assert SM.unplaced(repo) == [("src/old.py", 600)]


def test_new_folder_names_only_the_topmost(tmp_path):
    repo = make(tmp_path)
    put(repo, "src/new/x.py", "x\n")
    put(repo, "src/new/deeper/big.py", lines(500))
    [error] = errors(repo)
    assert "new folder src/new/ " in error


def test_new_folder_nested_in_an_old_one(tmp_path):
    repo = make(tmp_path)
    put(repo, "src/a/sub/x.py", "x\n")               # placed by src/a/**
    assert errors(repo) == []
    put(repo, f"{MAP}/a.yaml", entry(owns=("src/a/one.py",)))
    [error] = errors(repo)
    assert "new folder src/a/sub/ " in error


def test_new_folder_with_a_placed_file_or_outside_covers_passes(tmp_path):
    repo = make(tmp_path, maps={"a.yaml": entry(owns=("src/a/**", "src/new/x.py"))})
    put(repo, "src/new/y.py", "y\n")
    put(repo, "src/new/x.py", "x\n")
    put(repo, "tests/new/t.py", "x\n")
    put(repo, "docs/design/new/big.md", lines(500))
    assert errors(repo) == []


@pytest.mark.parametrize("how", ["remove", "rename"])
def test_pattern_the_item_emptied_fails(tmp_path, how):
    repo = make(tmp_path, maps={"a.yaml": entry(owns=("src/a/one.py", "src/a/two.py"))},
                files={"src/a/two.py": "2\n"})
    if how == "remove":
        (repo / "src/a/one.py").unlink()             # unstaged deletion
    else:
        git(repo, "mv", "src/a/one.py", "src/a/uno.py")
    assert any("pattern 'src/a/one.py' matches no file" in e for e in errors(repo))


def test_dead_patterns_new_fail_and_old_warn(tmp_path):
    repo = make(tmp_path, maps={"a.yaml": entry(owns=("src/a/**", "src/gone.py"))})
    result = SM.check(repo)
    assert result["errors"] == []
    assert any("'src/gone.py' matches no file" in w for w in result["warnings"])
    put(repo, f"{MAP}/a.yaml", entry(owns=("src/a/**", "src/gone.py", "src/never.py")))
    [error] = errors(repo)
    assert "'src/never.py'" in error


def test_dead_pattern_of_a_new_entry_fails(tmp_path):
    repo = make(tmp_path)
    put(repo, f"{MAP}/b.yaml", entry("B", owns=("src/nothing.py",)))
    assert "'src/nothing.py'" in errors(repo)[0]


@pytest.mark.parametrize("change", ["none", "edited", "untracked", "deleted"])
def test_format_problem_fails_only_when_the_map_changed(tmp_path, change):
    repo = make(tmp_path, maps={"b.yaml": entry("B", owns=("src/a/one.py",),
                                                extra="uses:\n  Nobody: ''\n"),
                                "c.yaml": entry("C", owns=("src/a/one.py",))})
    if change == "edited":
        put(repo, f"{MAP}/a.yaml", entry() + "# edited\n")
    elif change == "untracked":
        put(repo, f"{MAP}/notes.txt", "x\n")
    elif change == "deleted":
        (repo / MAP / "c.yaml").unlink()
    result = SM.check(repo)
    where = result["warnings"] if change == "none" else result["errors"]
    assert any("Nobody" in line for line in where)
    assert bool(result["errors"]) is (change != "none")


# ---- the base ----------------------------------------------------------------------------------

def test_no_repository_skips_the_file_rules(tmp_path):
    put(tmp_path, f"{MAP}/_map.yaml", BASE_MAP)
    put(tmp_path, f"{MAP}/a.yaml", entry(owns=("src/none.py",)))
    put(tmp_path, "src/big.py", lines(500))
    result = SM.check(tmp_path)
    assert result["errors"] == []
    assert result["warnings"] == ["files not checked (not a git repository)"]
    assert SM.run(tmp_path, echo=lambda _: None) == 0
    put(tmp_path, f"{MAP}/b.yaml", "name: B\n")
    assert SM.run(tmp_path, echo=lambda _: None) == 1


def test_git_missing_skips_the_file_rules(tmp_path, monkeypatch):
    repo = make(tmp_path)
    monkeypatch.setattr(SM.shutil, "which", lambda name: None)
    assert SM.check(repo)["warnings"] == ["files not checked (git is missing)"]


def test_no_ref_skips_the_file_rules(tmp_path):
    repo = make(tmp_path, branch="trunk")
    put(repo, "src/big.py", lines(500))
    result = SM.check(repo)
    assert result["errors"] == []
    assert "no merge base" in result["warnings"][0]
    assert errors(repo, "trunk")                       # a given base is used


def remote_ref(repo, name, target):
    """Point `origin/<name>` at `target`, without a remote."""
    git(repo, "update-ref", f"refs/remotes/origin/{name}", target)


def origin_head(repo, name, target):
    """`origin/HEAD` -> `origin/<name>` at `target`."""
    remote_ref(repo, name, target)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{name}")


def ahead_of_main(repo):
    """Commit a large unplaced file on `work`: `main` stays behind it."""
    put(repo, "src/big.py", lines(400))
    commit(repo, "merged by others")


@pytest.mark.parametrize("point", [
    lambda repo: remote_ref(repo, "main", "work"),
    lambda repo: origin_head(repo, "trunk", "work")], ids=["origin/main", "origin/HEAD"])
def test_a_remote_ref_ahead_of_a_stale_main_is_the_base(tmp_path, point):
    repo = make(tmp_path)
    ahead_of_main(repo)
    assert errors(repo)                                # only the stale main: the file is new
    point(repo)
    git(repo, "checkout", "-q", "-b", "item")
    assert SM.check(repo) == {"errors": [], "warnings": [], "unplaced": []}


def test_every_resolving_ref_counts_not_only_the_first(tmp_path):
    repo = make(tmp_path)
    origin_head(repo, "main", "main")                  # the remote refs are the stale ones
    ahead_of_main(repo)
    git(repo, "branch", "-f", "main", "work")
    assert SM.check(repo) == {"errors": [], "warnings": [], "unplaced": []}


@pytest.mark.parametrize("point", [
    lambda repo: remote_ref(repo, "main", "trunk"),
    lambda repo: origin_head(repo, "trunk", "trunk")], ids=["origin/main", "origin/HEAD"])
def test_a_remote_ref_alone_is_enough_for_a_base(tmp_path, point):
    repo = make(tmp_path, branch="trunk")              # no `main`
    point(repo)
    put(repo, "src/big.py", lines(400))
    result = SM.check(repo)
    assert result["warnings"] == []
    [error] = result["errors"]
    assert "src/big.py (400 lines)" in error


def test_bad_base_is_an_error(tmp_path):
    repo = make(tmp_path)
    [error] = errors(repo, "no-such-ref")
    assert error.startswith("--base no-such-ref:")
    assert SM.run(repo, "no-such-ref", echo=lambda _: None) == 1


def test_nw_base_is_used_when_it_resolves(tmp_path, monkeypatch):
    repo = make(tmp_path)
    put(repo, "src/big.py", lines(500))
    commit(repo)
    assert errors(repo)
    monkeypatch.setenv("NW_BASE", "work")              # the file is at this base
    assert errors(repo) == []
    assert errors(repo, "main")                        # a given base wins
    monkeypatch.setenv("NW_BASE", "no-such-ref")
    assert errors(repo)                                # falls back to main


# ---- the entry points --------------------------------------------------------------------------

def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def both(repo, capsys, *args):
    """`(exit code, output)` of `tools/system_map.py` and of `nw spec map`."""
    tool = load(ROOT / "tools" / "system_map.py", "system_map_tool")
    capsys.readouterr()
    code = tool.main(["--root", str(repo), *args])
    first = (code, capsys.readouterr().out)
    res = CliRunner().invoke(CLI.cli, ["spec", "map", "--root", str(repo), *args])
    return first, (res.exit_code, res.output)


def test_tool_and_command_agree(tmp_path, capsys, monkeypatch):
    repo = make(tmp_path, files={"src/old.py": lines(2)})
    put(repo, "src/small.py", "x\n")
    put(repo, "src/big.py", lines(400))
    tool, command = both(repo, capsys, "--unplaced")
    assert tool == command
    assert tool[0] == 1 and "3 unplaced file(s)" in tool[1]
    for name in ("src/old.py", "src/small.py", "src/big.py"):
        assert name in tool[1]
    tool, command = both(repo, capsys)
    assert tool == command and "src/old.py" not in tool[1]
    tool, command = both(repo, capsys, "--base", "no-such-ref")
    assert tool == command and tool[0] == 1
    monkeypatch.chdir(repo / "src")                    # the default root is the repository
    res = CliRunner().invoke(CLI.cli, ["spec", "map"])
    assert res.exit_code == 1 and "src/big.py" in res.output


def test_tool_refuses_a_root_that_is_not_a_folder(tmp_path):
    tool = load(ROOT / "tools" / "system_map.py", "system_map_tool_2")
    with pytest.raises(SystemExit) as exit_:
        tool.main(["--root", str(tmp_path / "none")])
    assert exit_.value.code == 2


def test_no_map_is_silent_everywhere(tmp_path, capsys):
    put(tmp_path, "src/big.py", lines(500))
    assert both(tmp_path, capsys, "--unplaced") == ((0, ""), (0, ""))
    assert both(tmp_path, capsys, "--base", "no-such-ref") == ((0, ""), (0, ""))


def lint_tree(tmp_path, *, with_map=True):
    """A lint-clean project with its own copy of the linter."""
    repo = tmp_path / "proj"
    for rel in ("tools/spec_lint.py", "docs/specs/spec.schema.json",
                "src/nightwright/system_map.py", "src/nightwright/spec_links.py",
                "src/nightwright/yamlio.py", "src/nightwright/postmerge.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, repo / rel)
    put(repo, "docs/specs/0001-t.md",
        "---\nid: SPEC-0001\ntitle: t\nstatus: draft\nowner: user\ncreated: 2026-11-02\n"
        "kind: policy\nsource_idea: none\nparent: none\n---\n\n## Context\n\nc\n\n## Decision\n\n"
        "d\n\n## Acceptance criteria\n\n- [ ] a\n\n## Test plan\n\nN/A\n\n"
        "## Definition of done\n\n- [ ] x\n")
    put(repo, "docs/LEDGER.md", "")
    lint = load(repo / "tools/spec_lint.py", "lint_tree")
    put(repo, "docs/LEDGER.md", f"# L\n\n{lint.BEGIN}\n{lint.END}\n")
    if with_map:
        put(repo, f"{MAP}/_map.yaml", "covers: ['src/**']\n")
        put(repo, f"{MAP}/a.yaml", entry(owns=("src/nightwright/**",)))
    git(repo, "init", "-q", "-b", "main")

    def run(*args):
        return subprocess.run([sys.executable, "tools/spec_lint.py", *args], cwd=repo,
                              capture_output=True, text=True)

    assert run("--write-ledger").returncode == 0
    commit(repo)
    return repo, run


def test_spec_lint_runs_the_check(tmp_path):
    repo, run = lint_tree(tmp_path)
    assert run().returncode == 0
    put(repo, "src/big.py", lines(500))
    res = run()
    assert res.returncode == 1 and "src/big.py" in res.stdout and "1 spec(s) OK" in res.stdout
    assert run("--no-map").returncode == 0 and "system map" not in run("--no-map").stdout
    assert run("--write-ledger").returncode == 0              # never runs the check
    assert run("--base", "main").returncode == 1              # --base is passed on
    lint = load(repo / "tools/spec_lint.py", "lint_validate")
    assert lint.validate(lint.load_specs()) == []


def test_spec_lint_reports_both_kinds_of_error(tmp_path):
    repo, run = lint_tree(tmp_path)
    put(repo, "src/big.py", lines(500))
    put(repo, "docs/specs/0002-bad.md", "no frontmatter\n")
    res = run()
    assert res.returncode == 1 and "problem(s)" in res.stderr and "src/big.py" in res.stdout
    assert run("--no-map").returncode == 1


def test_spec_lint_outbox_does_not_run_the_check(tmp_path):
    repo, run = lint_tree(tmp_path)
    put(repo, "src/big.py", lines(500))
    (tmp_path / "outbox").mkdir()
    res = run("--outbox", str(tmp_path / "outbox"))
    assert res.returncode == 0, res.stderr
    assert "system map" not in res.stdout + res.stderr


def test_spec_lint_without_a_map_is_unchanged(tmp_path):
    repo, run = lint_tree(tmp_path, with_map=False)
    put(repo, "src/big.py", lines(500))
    res = run()
    assert res.returncode == 0 and "system map" not in res.stdout + res.stderr
    assert res.stdout == run("--no-map").stdout


# ---- rows and quiet (SPEC-0805) ----------------------------------------------------------------

def drawn_map(tmp_path, keys):
    """A map of a part `A` with `B` inside, and `C` that `A` uses, with `keys` in `_map.yaml`."""
    for name, text in {"_map.yaml": BASE_MAP + keys, "a.yaml": entry(extra="uses:\n  C: sends\n"),
                       "b.yaml": entry("B", extra="in: A\n"), "c.yaml": entry("C")}.items():
        put(tmp_path, f"{MAP}/{name}", text)
    return SM.load_map(tmp_path)


def test_rows_and_quiet_are_read(tmp_path):
    doc = drawn_map(tmp_path, "rows:\n  system:\n    - [A, ~, C]\n    - ['', B]\n    - []\n"
                              "  A:\n    - [~, C]\n    - [B]\nquiet:\n  - [A, C]\n")
    assert doc["problems"] == []                      # an entry missing from the rows is none
    assert doc["rows"] == {"system": [["A", "", "C"], ["", "B"], []], "A": [["", "C"], ["B"]]}
    assert doc["quiet"] == [["A", "C"]]


@pytest.mark.parametrize("keys", ["", "rows:\nquiet:\n", "rows: {}\nquiet: []\n"])
def test_a_map_without_rows_and_quiet_has_them_empty(tmp_path, keys):
    doc = drawn_map(tmp_path, keys)
    assert (doc["problems"], doc["rows"], doc["quiet"]) == ([], {}, [])


def test_a_view_of_an_entry_with_nothing_inside_is_ignored(tmp_path):
    doc = drawn_map(tmp_path, "rows:\n  C:\n    - [A]\n")
    assert (doc["problems"], doc["rows"]) == ([], {})


SHAPE = "'rows' must map a view to a list of rows"
PAIRS = "'quiet' must be a list of pairs of names"


@pytest.mark.parametrize("keys, needle, rows, quiet", [
    ("rows: [A]\n", SHAPE, {}, []),
    ("rows:\n  system: A\n", SHAPE, {}, []),
    ("rows:\n  system:\n    - A\n    - [C]\n", SHAPE, {"system": [["C"]]}, []),
    ("rows:\n  system:\n    - [3, C]\n", SHAPE, {"system": [["", "C"]]}, []),
    ("rows:\n  system:\n    - [[A], C]\n", SHAPE, {"system": [["", "C"]]}, []),
    ("rows:\n  system:\n    - [A, ~, ~, ~, C]\n", "more than 4 places", {"system": [["A", "", "", ""]]}, []),
    ("rows:\n  Nowhere:\n    - [A]\n", "view 'Nowhere' names no entry", {}, []),
    ("rows:\n  system:\n    - [Nowhere, C]\n", "names no entry: 'Nowhere'", {"system": [["", "C"]]}, []),
    ("rows:\n  system:\n    - [C, A]\n    - [C]\n", "names 'C' twice", {"system": [["C", "A"], [""]]}, []),
    ("quiet: A\n", PAIRS, {}, []),
    ("quiet:\n  - [A]\n  - [A, C]\n", PAIRS, {}, [["A", "C"]]),
    ("quiet:\n  - [A, C, B]\n", PAIRS, {}, []),
    ("quiet:\n  - [A, 3]\n", PAIRS, {}, []),
    ("quiet:\n  - AC\n", PAIRS, {}, []),
    ("quiet:\n  - [C, A]\n", "pair 'C', 'A' matches no `uses`", {}, []),
    ("quiet:\n  - [Nowhere, C]\n", "matches no `uses`", {}, []),
])
def test_each_problem_of_rows_and_quiet(tmp_path, keys, needle, rows, quiet):
    doc = drawn_map(tmp_path, keys)
    assert len(doc["problems"]) == 1, doc["problems"]
    assert needle in doc["problems"][0] and doc["problems"][0].startswith(f"{MAP}/_map.yaml: ")
    assert (doc["rows"], doc["quiet"]) == (rows, quiet)


# ---- nightwright's own map ---------------------------------------------------------------------

def test_own_map_loads_and_holds_the_named_parts():
    """Format and names only: file coverage is the loop gate's job, never a merge's."""
    doc = SM.load_map(ROOT)
    assert doc["problems"] == []
    assert doc["covers"] == ["src/**", "tools/**"]
    by_name = {e["name"]: e for e in doc["entries"]}
    main = ["Command line and terminal app", "Dashboard", "Ideas and specs", "Queue", "Questions",
            "Agent runs", "Tests", "Merging", "History"]
    outside = ["Claude, Cursor or Pi", "Test server", "Your repositories"]
    inner = ["Prompt builder", "Launcher", "Remote runs", "Sessions", "Run wrapper",
             "Private /tmp", "Run folder"]
    assert set(by_name) == {*main, *outside, *inner, "Dependency cache", "Work suggestions",
                            "Post-merge checks", "Remote git", "System timeline",
                            "Resource meter", "Idea care", "Usage levels", "Dry project watch",
                            "Item summaries", "Stories", "Setting advice", "Attachments"}
    assert by_name["Attachments"]["in"] == "History"                              # SPEC-0993
    assert by_name["Attachments"]["kind"] == "store"
    assert by_name["Queue"]["uses"]["Attachments"] == "saves pictures"
    assert by_name["Agent runs"]["uses"]["Attachments"] == "cleans answers with"
    assert by_name["Prompt builder"]["uses"]["Attachments"] == "asks for, reads pictures"
    assert by_name["Questions"]["uses"]["Attachments"] == "reads and stores"       # SPEC-1002
    assert by_name["Command line and terminal app"]["uses"]["Attachments"] == "lists and stores"
    assert by_name["Ideas and specs"]["uses"]["Attachments"] == "reads pictures"
    assert by_name["Setting advice"]["in"] == "Queue"                             # SPEC-0974
    assert by_name["Setting advice"]["uses"] == {"History": "reads",
                                                 "Tests": "reads and sets slots"}
    assert by_name["Queue"]["uses"]["Setting advice"] == "recomputes"
    for name in ("Dashboard", "Command line and terminal app"):
        assert by_name[name]["uses"]["Setting advice"] == "reads and applies"
    assert by_name["Stories"]["in"] == "Queue"                                    # SPEC-0965
    assert by_name["Stories"]["uses"] == {                                        # SPEC-0970
        "Item summaries": "reads", "Launcher": "starts a call", "System timeline": "reads",
        "Questions": "reads", "History": "reads", "Queue": "reads campaigns"}
    assert by_name["Dashboard"]["uses"]["Stories"] == "reads and asks"
    assert by_name["Dry project watch"]["in"] == "Queue"                          # SPEC-0901
    assert by_name["Usage levels"]["in"] == "Queue"
    assert by_name["Remote git"]["in"] == "Merging"
    assert by_name["Work suggestions"]["in"] == "Queue"
    assert by_name["Idea care"]["in"] == "Queue"
    assert by_name["Item summaries"]["in"] == "Queue"
    assert by_name["Item summaries"]["uses"] == {                             # SPEC-0906
        "Ideas and specs": "reads", "Your repositories": "reads the change",
        "Launcher": "starts a call"}
    assert by_name["Command line and terminal app"]["uses"]["Item summaries"] == "reads and asks"
    assert by_name["Dashboard"]["uses"]["Idea care"] == "reads and answers"  # SPEC-0898
    assert by_name["Post-merge checks"]["in"] == "Queue"
    assert by_name["Dependency cache"]["in"] == "Tests"
    assert by_name["System timeline"]["in"] == "History"
    assert by_name["Resource meter"]["in"] == "History"
    for name in main:
        assert by_name[name]["kind"] == "part" and by_name[name]["in"] is None, name
    for name in outside:
        assert by_name[name]["kind"] == "outside" and by_name[name]["in"] is None, name
    for name in inner:
        assert by_name[name]["in"] == "Agent runs", name
    assert by_name["Run folder"]["kind"] == "store"


# `at` of the mockup's `MAP.system` and `MAP.runs` (docs/design/spec-pictures/pictures.js),
# [column, row] from 1; its "Worker server" is the map's "Test server"
MOCKUP = {
    "system": {"Command line and terminal app": (1, 1), "Dashboard": (3, 1), "Ideas and specs": (1, 2),
               "Queue": (2, 2), "Questions": (3, 2), "Agent runs": (1, 3), "Tests": (2, 3),
               "Merging": (3, 3), "History": (4, 3), "Claude, Cursor or Pi": (1, 4),
               "Test server": (2, 4), "Your repositories": (3, 4)},
    "Agent runs": {"Queue": (2, 1), "Prompt builder": (1, 2), "Launcher": (2, 2),
                   "Remote runs": (3, 2), "Sessions": (1, 3), "Run wrapper": (2, 3),
                   "Test server": (3, 3), "Private /tmp": (1, 4), "Claude, Cursor or Pi": (2, 4),
                   "Run folder": (3, 4)},
}


def test_own_map_has_the_mockups_places_and_quiet_arrows():
    """Containment only: a later entry or quiet pair does not fail."""
    doc = SM.load_map(ROOT)
    assert doc["problems"] == []
    for view, wanted in MOCKUP.items():
        at = {name: (column, row) for row, places in enumerate(doc["rows"][view], 1)
              for column, name in enumerate(places, 1) if name}
        assert {name: at.get(name) for name in wanted} == wanted, view
    for pair in [["Agent runs", "Command line and terminal app"],
                 ["Command line and terminal app", "Tests"], ["Dashboard", "Queue"],
                 ["Dashboard", "Ideas and specs"], ["Merging", "Tests"],
                 ["Launcher", "Private /tmp"]]:
        assert pair in doc["quiet"], pair


def test_base_completes_branch_names(tmp_path, monkeypatch):
    from nightwright import completion as C
    repo = make(tmp_path)
    monkeypatch.chdir(repo)
    assert [i.value for i in C.complete_git_ref(None, None, "")] == ["main", "work"]
    assert [i.value for i in C.complete_git_ref(None, None, "wo")] == ["work"]
    monkeypatch.chdir(tmp_path)
    assert C.complete_git_ref(None, None, "") == []


# ---- edges -------------------------------------------------------------------------------------

def test_a_map_added_by_the_item_is_judged(tmp_path):
    """No map at base: every dead pattern is new, but old large files stay quiet."""
    repo = tmp_path / "repo"
    put(repo, "src/old.py", lines(500))
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "base")
    put(repo, f"{MAP}/_map.yaml", BASE_MAP)
    put(repo, f"{MAP}/a.yaml", entry(owns=("src/nothing.py",)))
    [error] = errors(repo)
    assert "'src/nothing.py'" in error


def test_a_broken_map_at_base_does_not_break_the_check(tmp_path):
    repo = make(tmp_path, maps={"b.yaml": "name: [\n"})
    put(repo, f"{MAP}/b.yaml", entry("B", owns=("src/a/one.py",)))
    assert SM.check(repo) == {"errors": [], "warnings": [], "unplaced": []}


def test_deleted_links_and_nested_repositories(tmp_path):
    repo = make(tmp_path, files={"src/gone.py": "x\n", "src/long.py": lines(500)})
    (repo / "src/gone.py").unlink()
    (repo / "src/link.py").symlink_to("long.py")
    (repo / "src/nested").mkdir()
    git(repo / "src/nested", "init", "-q")
    put(repo, "src/nested/x.py", lines(500))
    assert SM.unplaced(repo) == [("src/link.py", None), ("src/long.py", 500)]
    assert errors(repo) == []


def test_unreadable_base_skips_the_file_rules(tmp_path, monkeypatch):
    repo = make(tmp_path, maps={"b.yaml": "name: B\n"})
    put(repo, "src/big.py", lines(500))
    real = SM._git
    monkeypatch.setattr(SM, "_git", lambda root, *args, **kw: (
        None if args[0] == "ls-tree" else real(root, *args, **kw)))
    result = SM.check(repo)
    assert result["warnings"] == ["files not checked (the files cannot be read)"]
    assert result["errors"] and all("b.yaml" in e for e in result["errors"])


def test_a_base_without_common_history_is_an_error(tmp_path):
    repo = make(tmp_path)
    git(repo, "checkout", "-q", "--orphan", "other")
    commit(repo, "orphan")
    git(repo, "checkout", "-q", "work")
    assert errors(repo, "other") == ["--base other: no merge base with other"]


def test_command_refuses_a_root_that_is_not_a_folder(tmp_path):
    res = CliRunner().invoke(CLI.cli, ["spec", "map", "--root", str(tmp_path / "none")])
    assert res.exit_code == 2


def test_linter_copy_without_the_module(tmp_path, monkeypatch):
    lint = load(ROOT / "tools" / "spec_lint.py", "lint_copy")
    monkeypatch.setattr(lint, "ROOT", tmp_path)                 # no src/ to load from
    repo = make(tmp_path)
    put(repo, "src/big.py", lines(500))
    monkeypatch.setattr(lint, "SPECS", repo / "docs" / "specs")
    assert lint.check_system_map() == 1                          # the installed package
    monkeypatch.setitem(sys.modules, "nightwright.system_map", None)
    monkeypatch.delattr("nightwright.system_map")
    assert lint.check_system_map() == 0


def test_schema_doc_describes_the_map():
    text = (ROOT / "docs/specs/SCHEMA.md").read_text(encoding="utf-8")
    section = text.split("## System map", 1)[1].split("\n## ", 1)[0]
    for needle in ("docs/specs/map/", "_map.yaml", "covers", "owns", "uses", "kind",
                   "400 or more lines", "new folder", "matching no file", "--no-map"):
        assert needle in section, needle


# ---- SPEC-0791: the pictures switch -----------------------------------------------------------

@pytest.mark.parametrize("line, on", [("pictures: true\n", True), ("pictures: false\n", False),
                                      ("", True), ("pictures: 1\n", False),
                                      ("pictures: 'false'\n", False),
                                      ("pictures: 'true'\n", False), ("pictures:\n", False)])
def test_pictures_switch(tmp_path, line, on):
    put(tmp_path, f"{SM.MAP_DIR}/_map.yaml", f"{line}covers: [src/**]\n")
    put(tmp_path, f"{SM.MAP_DIR}/a.yaml", entry())
    assert SM.pictures_on(tmp_path) is on
    found = [p for p in SM.load_map(tmp_path)["problems"] if "'pictures'" in p]
    assert bool(found) is (line not in ("", "pictures: true\n", "pictures: false\n"))
    assert not [p for p in SM.load_map(tmp_path)["problems"] if "unknown key" in p]


@pytest.mark.parametrize("text", ["", "- covers\n", "pictures\n"])
def test_pictures_stay_off_for_a_map_file_that_is_not_a_mapping(tmp_path, text):    # SPEC-0793
    put(tmp_path, f"{SM.MAP_DIR}/_map.yaml", text)
    assert SM.pictures_on(tmp_path) is False


def test_pictures_stay_off_without_a_map_file_or_with_bad_bytes(tmp_path):        # SPEC-0793
    put(tmp_path, f"{SM.MAP_DIR}/a.yaml", entry())
    assert SM.pictures_on(tmp_path) is False                # entries but no _map.yaml
    (tmp_path / SM.MAP_DIR / "_map.yaml").write_bytes(b"\xff\xfe covers")
    assert SM.pictures_on(tmp_path) is False


def test_pictures_switch_never_raises(tmp_path):
    assert SM.pictures_on(tmp_path) is False                # no map
    assert SM.pictures_on(None) is False
    put(tmp_path, f"{SM.MAP_DIR}/_map.yaml", "pictures: [true\n")
    assert SM.pictures_on(tmp_path) is False                # not YAML
    (tmp_path / SM.MAP_DIR / "_map.yaml").unlink()
    (tmp_path / SM.MAP_DIR / "_map.yaml").mkdir()           # unreadable
    assert SM.pictures_on(tmp_path) is False


def test_nightwrights_own_map_turns_pictures_on():
    root = Path(__file__).resolve().parent.parent
    assert SM.pictures_on(root) is True
    builder = next(e for e in SM.load_map(root)["entries"] if e["name"] == "Prompt builder")
    assert builder["does"] == "Role, spec, earlier findings and picture rules"
    assert "src/nightwright/agentic/picture_notes.py" in builder["owns"]
    schema = (root / "docs" / "specs" / "SCHEMA.md").read_text(encoding="utf-8")
    assert "pictures: true                         # optional boolean, default true:" in schema
    flat = " ".join(schema.split())
    assert "`pictures` is on by default" in flat
    assert "unless the key says `false`, which turns it off." in flat
    assert "This is on by default; `pictures: false` in `_map.yaml` turns it off" in flat
    assert "default false: agents write pictures" not in schema


# ---- SPEC-0808: the list of stored records --------------------------------------------------

RECORDS = """title: What is kept
says: Plain files.
records:
  - name: Idea
    where: ideas file
    fields: [title, summary]
  - name: Spec
links:
  - [Idea, Spec, becomes]
  - [Spec, Idea]
rows:
  - [Idea, ~, Spec]
"""


def records_of(tmp_path, text):
    for name, body in (("_map.yaml", BASE_MAP), ("_records.yaml", text)):
        put(tmp_path, f"{MAP}/{name}", body)
    found = SM.load_map(tmp_path)
    assert all(p.startswith(f"{MAP}/_records.yaml: ") for p in found["problems"]), found["problems"]
    return found


def test_a_good_list_of_records_is_read_and_is_no_entry(tmp_path):
    found = records_of(tmp_path, RECORDS)
    assert found["problems"] == [] and found["entries"] == []
    assert found["records"] == {
        "title": "What is kept", "says": "Plain files.",
        "records": [{"name": "Idea", "where": "ideas file", "fields": ["title", "summary"]},
                    {"name": "Spec", "where": None, "fields": []}],
        "links": [["Idea", "Spec", "becomes"], ["Spec", "Idea", ""]],
        "rows": [["Idea", "", "Spec"]]}


def test_a_map_without_the_list_has_no_records(tmp_path):
    put(tmp_path, f"{MAP}/_map.yaml", BASE_MAP)
    assert SM.load_map(tmp_path)["records"] is None


def test_only_the_names_are_needed(tmp_path):
    found = records_of(tmp_path, "records: [{name: A}]")
    assert found["problems"] == []
    assert found["records"] == {"title": None, "says": None, "links": [], "rows": [],
                                "records": [{"name": "A", "where": None, "fields": []}]}


@pytest.mark.parametrize("text", [
    "{", "- a list", "title: t", "records: []", "records: no", "records: [{where: w}]",
    "records: [just text]"])
def test_a_list_with_no_usable_record_gives_none_and_says_why(tmp_path, text):
    found = records_of(tmp_path, text)
    assert found["records"] is None and found["problems"]


TWO = "records: [{name: A}, {name: B}]\n"


@pytest.mark.parametrize("text,needle,key,left", [
    (TWO + "mark: new", "unknown key 'mark'", "links", []),
    ("records: [{name: A, mark: new}, {name: B}]", "unknown key 'mark'", "records", ["A", "B"]),
    (TWO + f"title: {'t' * 71}", "'title'", "title", None),
    (TWO + "title: ''", "'title'", "title", None),
    (TWO + f"says: {'s' * 121}", "'says'", "says", None),
    (f"records: [{{name: {'n' * 41}}}, {{name: B}}]", "'name' is required", "records", ["B"]),
    ("records: [{name: A}, {name: A}, {name: B}]", "duplicate name 'A'", "records", ["A", "B"]),
    (f"records: [{{name: A, where: {'w' * 61}}}]", "'where'", "where", None),
    (f"records: [{{name: A, fields: [ok, {'f' * 61}, 3]}}]", "each of 'fields'", "fields", ["ok"]),
    ("records: [{name: A, fields: text}]", "must be a list", "fields", []),
    ("records: [{name: A, fields: [a, b, c, d, e, f, g]}]", "more than 6", "fields",
     list("abcdef")),
    ("records: [" + ", ".join(f"{{name: R{n}}}" for n in range(25)) + "]", "more than 24",
     "records", [f"R{n}" for n in range(24)]),
    (TWO + "links: {A: B}", "must be a list", "links", []),
    (TWO + "links: [[A], [A, B]]", "[from, to]", "links", [["A", "B", ""]]),
    (TWO + "links: [[A, 3]]", "[from, to]", "links", []),
    (TWO + "links: [[A, C]]", "names no record: 'C'", "links", []),
    (TWO + "links: [[C, A]]", "names no record: 'C'", "links", []),
    (TWO + "links: [[A, A]]", "linked to itself", "links", []),
    (TWO + "links: [[A, B, a b c d e]]", "at most 4 words", "links", [["A", "B", ""]]),
    (TWO + f"links: [[A, B, {'l' * 41}]]", "at most 4 words", "links", [["A", "B", ""]]),
    (TWO + "links: [[A, B, 3]]", "at most 4 words", "links", [["A", "B", ""]]),
    (TWO + "links: [" + ", ".join(["[A, B]"] * 41) + "]", "more than 40", "links",
     [["A", "B", ""]] * 40),
    (TWO + "rows: A", "must be a list of rows", "rows", []),
    (TWO + "rows: [A, [B]]", "list of rows", "rows", [["B"]]),
    (TWO + "rows: [[A, ~, ~, ~, B]]", "more than 4 places", "rows", [["A", "", "", ""]]),
    (TWO + "rows: [[C, B]]", "names no record: 'C'", "rows", [["", "B"]]),
    (TWO + "rows: [[[A], B]]", "names no record", "rows", [["", "B"]]),
    (TWO + "rows: [[A], [A, B]]", "names 'A' twice", "rows", [["A"], ["", "B"]]),
])
def test_each_broken_rule_is_a_problem_and_the_rest_is_kept(tmp_path, text, needle, key, left):
    found = records_of(tmp_path, text)
    assert any(needle in p for p in found["problems"]), found["problems"]
    kept = found["records"]
    if key in ("where", "fields"):
        value = kept["records"][0][key]
    else:
        value = kept[key]
    if key == "records":
        value = [r["name"] for r in value]
    assert value == left


def test_the_limits_themselves_are_accepted(tmp_path):
    name, label = "n" * 40, "l" * 40
    found = records_of(tmp_path, f"title: {'t' * 70}\nsays: {'s' * 120}\n"
                       f"records: [{{name: {name}, where: {'w' * 60}, fields: [{'f' * 60}]}}, "
                       f"{{name: B}}]\nlinks: [[{name}, B, {label}], [B, {name}, a b c d]]")
    assert found["problems"] == [] and len(found["records"]["links"]) == 2


@pytest.mark.parametrize("field,limit", [("name", 40), ("where", 60), ("fields", 60),
                                         ("label", 40), ("words", 4)])
def test_the_limits_shared_with_picture_blocks_are_equal(tmp_path, field, limit):
    """SPEC-0808: the reader does not import `pictures.py`, so both are asked."""
    for over in (0, 1):
        value = " ".join(["w"] * (limit + over)) if field == "words" else "x" * (limit + over)
        a, b = {"name": "A"}, {"name": "B"}
        link = ["A", "B"]
        if field == "name":
            a["name"] = link[0] = value
        elif field == "where":
            a["where"] = value
        elif field == "fields":
            a["fields"] = [value]
        else:
            link.append(value)
        block = {"part": "P", "pictures": [{"type": "stored data", "title": "t",
                                            "records": [a, b], "links": [link]}]}
        block_refused = bool(pictures._check(json.dumps(block), 1)[1])
        root = tmp_path / str(over)
        root.mkdir()
        list_refused = bool(records_of(root, json.dumps(
            {"records": [a, b], "links": [link]}))["problems"])
        assert (block_refused, list_refused) == (bool(over), bool(over)), (field, over)


@pytest.mark.parametrize("change", ["map", "records", "none"])
def test_a_broken_list_fails_only_when_the_map_changed(tmp_path, change):
    repo = make(tmp_path, maps={"_records.yaml": "records: []"})
    if change == "map":
        put(repo, f"{MAP}/_map.yaml", BASE_MAP + "# edited\n")
    elif change == "records":
        put(repo, f"{MAP}/_records.yaml", "records: []\n# edited\n")
    found = SM.check(repo)
    hit = [e for e in found["errors"] if "_records.yaml" in e]
    warned = [w for w in found["warnings"] if "_records.yaml" in w]
    assert (bool(hit), bool(warned)) == ((False, True) if change == "none" else (True, False))


def test_the_repositorys_own_list_of_records():
    found = SM.load_map(ROOT)
    assert found["problems"] == []
    data = found["records"]
    assert [r["name"] for r in data["records"]] == [
        "Idea", "Spec", "Queue item", "Question", "Agent run", "Usage limit", "Usage level",
        "System period",
        "Machine sample", "Step", "Test result", "Past conflicts", "Main check", "Refused sign-in", "Phone set-up", "Phone answer code",
        "Event", "Skill load note", "Suggestion", "Idea care note", "Temp space note", "Conductor role",
        "Dry project note", "Story"]
    assert data["title"] == "nightwright: what is stored"
    assert data["says"] == "Records live in plain files. Each box is one kind of record."
    assert {r["name"]: (r["where"], r["fields"]) for r in data["records"]} == {
        "Idea": ("ideas file (org)", ["title and summary", "project, epic", "open questions, log",
                                      "where it came from", "what nw did to it",
                                      "pictures kept in the data folder"]),       # SPEC-1002
        "Spec":("docs/specs, in the project", ["design", "acceptance criteria", "status"]),
        "Queue item": ("campaign folder", ["state, priority and reviewers", "branch", "cost so far",
                                           "summary: before and now, would you notice, trouble",
                                           "summary: model and cost",
                                           "summary spend today, in the data folder"]),
        "Question": ("escalations folder", ["options", "answer, and who gave it",
                                            "attached pictures"]),                # SPEC-1002
        "Agent run": ("in the item's folder", ["role, model", "which backend ran it",
                                               "verdict, and pictures kept in the data folder",
                                               "cost", "what it used",
                                               "provider, billing and plan use"]),
        "Usage limit": ("usage limits file", ["backend and kind", "start and end", "reset time",
                                              "runs cut and when work resumed"]),
        "Usage level": ("usage levels and runs files", ["backend and limit",
                                              "percent used and reset time",
                                              "past points per dollar",
                                              "when steps were held",
                                              "cost and time of runs"]),
        "System period": ("system timeline file", ["what and why", "start and end",
                                                   "machine, backend or project",
                                                   "whether nw planned a stop"]),
        "Machine sample": ("machine and Slurm node samples files",
                           ["when", "which machine", "memory, cpu and pressure",
                            "agents and tests running", "whether no job ran meanwhile",
                            "for a Slurm node: load, CPUs and free memory"]),
        "Step": ("the item's ledger", ["what happened", "when, and by whom",
                                       "a decision and its reason"]),
        "Test result": ("in the item's folder", ["command", "passed or failed", "what it used",
                                                  "pictures kept in the data folder"]),
        "Past conflicts": ("data folder", ["files each merged item changed",
                                           "conflicts and repair time"]),
        "Main check": ("project folder", ["commit that passed", "when"]),
        "Refused sign-in": ("data folder", ["repository and remote", "reading or writing",
                                            "what git said", "when"]),
        "Phone set-up": ("dashboard folder", ["which device", "where to send", "server address",
                                              "locked key for sending"]),
        "Phone answer code": ("dashboard folder", ["the question and option, as a hash",
                                                   "used or not"]),
        "Event": ("one stream for all items", ["what a person or agent should notice"]),
        "Skill load note": ("one file per session", ["skill", "its text, as a fingerprint",
                                                    "its plugin, if it has one"]),
        "Suggestion": ("data folder", ["verdict and evidence",       # SPEC-0974: advice too
                                       "setting advised and its promised gain",
                                       "hidden or dismissed, and by whom",
                                       "applied change and its later check", "spend today"]),
        "Idea care note": ("data folder", ["marks and flags", "offers and proposals",
                                           "last base seen", "projects corrected"]),
        "Temp space note": ("data folder", ["how much is free",
                                            "largest folders and who uses them",
                                            "what nw removed"]),
        "Conductor role": ("conductor folder", ["holding session", "its number", "since when"]),
        "Dry project note": ("data folder", ["dry since and what was sent",
                                             "quiet mark, by whom and why"]),
        "Story": ("data folder", ["project and period", "sentences and their items",
                                  "model and cost", "your last visit and time away",
                                  "spend today",
                                      "time away already sent to your phone"])}
    assert data["links"] == [
        ["Story", "Queue item", "tells about"],
        ["Idea care note", "Idea", "is about"],
        ["Idea", "Spec", "becomes"], ["Spec", "Queue item", "is built by"],
        ["Queue item", "Question", "may ask many"], ["Queue item", "Agent run", "has many"],
        ["Queue item", "Step", "has many"], ["Usage limit", "Agent run", "cut"],
        ["Usage limit", "System period", "is shown as"],
        ["Usage level", "System period", "is shown as"],
        ["Agent run", "Usage level", "adds cost to"],
        ["Queue item", "Test result", "has many"],
        ["Queue item", "Main check", "may leave"],
        ["Step", "Event", "some become"], ["Idea", "Suggestion", "may be offered as"],
        ["Question", "Phone answer code", "has many"],
        ["Conductor role", "Event", "changes become"]]
    assert data["rows"] == [["Idea", "Spec", "Queue item", "Suggestion"],
                            ["Question", "Agent run", "Step", "Test result"],
                            ["Main check", "Refused sign-in", "Usage limit", "Event"],
                            ["Skill load note", "Phone set-up", "Phone answer code"],
                            ["Temp space note", "Conductor role", "System period", "Machine sample"], ["Dry project note", "Story", "Usage level"]]


def test_the_schema_describes_the_list_of_records():
    text = (ROOT / "docs" / "specs" / "SCHEMA.md").read_text(encoding="utf-8")
    section = text.split("## System map", 1)[1].split("\n## ", 1)[0]
    assert "`_records.yaml`" in section and "except `_records.yaml`, is one entry" in section
