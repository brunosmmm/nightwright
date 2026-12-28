"""An epic's rejected children are decided, not delivered (SPEC-0644); children in other repos
count too (SPEC-0813)."""
import importlib.util
import itertools
import json
import pathlib
import subprocess
import sys

import pytest

import nightwright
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


# ---- children in other repos (SPEC-0813) --------------------------------------------------------

EPIC = "Meta-Tools/SPEC-0001"
REMAINDER = "## Split remainders\n\n- Later — the rest\n"


def _spec(directory, n, status, *, kind="feature", parent="none", body="", title=None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{n:04d}-s{n}.md").write_text(
        f"---\nid: SPEC-{n:04d}\ntitle: \"{title or f'T{n}'}\"\nstatus: {status}\nkind: {kind}\n"
        f"owner: user\ncreated: 2026-01-01\nsource_idea: none\nparent: {parent}\n---\n\n"
        "## Context\n\nx\n\n## Decision\n\nx\n\n## Acceptance criteria\n\n- [x] a\n\n"
        f"## Test plan\n\nx\n\n## Definition of done\n\n- [x] b\n\n{body}")


class World:
    """This checkout (a git repo), `boardwright` beside it, their config and the linter."""

    def __init__(self, root, monkeypatch):
        self.root = root
        self.repo, self.board = root / "repo", root / "boardwright"
        self.specs, self.far_specs = self.repo / "docs" / "specs", self.board / "docs" / "specs"
        self.ledger_path = self.repo / "docs" / "LEDGER.md"
        self.cfg_dir = root / "cfg"
        for d in (self.specs, self.far_specs, self.cfg_dir):
            d.mkdir(parents=True)
        monkeypatch.setenv("NW_CONFIG_DIR", str(self.cfg_dir))
        monkeypatch.setenv("NW_DATA_DIR", str(root / "data"))
        self.mod = _linter()
        monkeypatch.setattr(self.mod, "SPECS", self.specs)
        monkeypatch.setattr(self.mod, "LEDGER", self.ledger_path)
        self.ledger_path.write_text(f"# Ledger\n\n{self.mod.BEGIN}\n\n{self.mod.END}\n")
        self.config()
        self.git("init", "-q", "-b", "main")

    def config(self, *, specs_dir=None, **projects):
        """`projects`: name -> repo path, beside this checkout; default `boardwright`."""
        projects = projects or {"boardwright": self.board}
        (self.cfg_dir / "config.yaml").write_text(json.dumps({
            "specs_dir": str(specs_dir or self.specs),
            "outbox_targets": {n: {"repo_path": str(p)} for n, p in projects.items()}}))

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@example.com",
                        "-c", "user.name=t", *args], check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def epic(self, status, n=1):
        _spec(self.specs, n, status, kind="epic")

    def child(self, n, status):
        _spec(self.specs, n, status, parent="SPEC-0001")

    def far(self, n, status, *, where=None, **kw):
        _spec(where or self.far_specs, n, status, **{"parent": EPIC, **kw})

    def write(self):
        assert self.mod.write_ledger(self.mod.load_specs()) == 0

    def ledger(self):
        return self.ledger_path.read_text().splitlines()

    def far_lines(self):
        return [line for line in self.ledger() if line.startswith("  - _In ")]

    def lint(self, capsys, *, base=True):
        capsys.readouterr()
        commit, why = self.mod.merge_base() if base else (None, "none")
        problems = self.mod.validate(self.mod.load_specs(), commit, why)
        return problems, [line for line in capsys.readouterr().err.splitlines()
                          if line.startswith("warning: ")]

    def close(self):
        """Commit the epic as in progress, then set it done: a closing change."""
        self.epic("in-progress")
        self.write()
        self.commit()
        self.epic("done")
        self.write()


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _unfinished(world):
    world.child(2, "done")
    world.far(2, "done", body=REMAINDER)
    world.far(3, "proposed")


OPEN_KID = "0001-s1.md: epic 'done' but children not finished: boardwright/SPEC-0003"
OPEN_REMAINDER = ("0001-s1.md: epic 'done' but open remainder in boardwright/SPEC-0002: "
                  "- Later — the rest")
ALL_REJECTED = "0001-s1.md: epic 'done' but every child was rejected"


@pytest.mark.parametrize("new_epic", [False, True])
def test_closing_change_fails_on_other_repo_children(world, capsys, new_epic):
    _unfinished(world)
    if new_epic:                                    # the base has no such epic at all
        bad = world.specs / "0009-bad.md"           # and a spec there that cannot be parsed
        bad.write_text("---\nid: [\n---\n")
        world.commit()
        bad.unlink()
        world.epic("done")
        world.write()
    else:
        world.close()
    problems, warnings = world.lint(capsys)
    assert problems == [OPEN_KID, OPEN_REMAINDER]
    assert warnings == []


def test_the_linter_checks_other_repos_without_orgparse(world):
    """As the spec-lint gate runs it: a bare `python3` has no `orgparse`."""
    _unfinished(world)
    world.close()
    code = ("import importlib.util, json, pathlib, sys\n"
            "sys.modules['orgparse'] = None\n"
            "s = importlib.util.spec_from_file_location('spec_lint', sys.argv[1])\n"
            "mod = importlib.util.module_from_spec(s)\n"
            "s.loader.exec_module(mod)\n"
            "mod.SPECS, mod.LEDGER = map(pathlib.Path, sys.argv[2:])\n"
            "specs = mod.load_specs()\n"
            "mod.write_ledger(specs)\n"
            "print(json.dumps(mod.validate(specs, *mod.merge_base())))\n")
    world.ledger_path.write_text(f"{world.mod.BEGIN}\n{world.mod.END}\n")    # no committed line

    run = subprocess.run([sys.executable, "-c", code, str(LINT), str(world.specs),
                          str(world.ledger_path)], capture_output=True, text=True)

    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.splitlines()[-1]) == [OPEN_KID, OPEN_REMAINDER]
    assert len(world.far_lines()) == 1


def test_closing_change_fails_when_every_child_of_every_repo_is_rejected(world, capsys):
    world.child(2, "rejected")
    world.far(2, "rejected")
    world.close()
    assert world.lint(capsys)[0] == [ALL_REJECTED]


@pytest.mark.parametrize("base", ["done", "renamed", "none", "unreadable"])
def test_without_a_closing_change_other_repos_only_warn(world, capsys, base):
    _unfinished(world)
    world.epic("done")
    world.write()
    if base in ("done", "renamed"):
        world.commit()
    if base == "renamed":
        (world.specs / "0001-s1.md").rename(world.specs / "0001-renamed.md")
        world.write()
    if base == "unreadable":
        capsys.readouterr()
        problems = world.mod.validate(world.mod.load_specs(), "0" * 40)
        warnings = [w for w in capsys.readouterr().err.splitlines() if w.startswith("warning: ")]
    else:
        problems, warnings = world.lint(capsys, base=base != "none")
    assert problems == []
    if base == "renamed":
        warnings = [w.replace("0001-renamed.md", "0001-s1.md") for w in warnings]
    assert warnings == [f"warning: {OPEN_KID}", f"warning: {OPEN_REMAINDER}"]


@pytest.mark.parametrize("gone", [False, True])
def test_done_epic_losing_its_only_delivered_other_repo_child_warns(world, capsys, gone):
    """`gone`: the child is deleted, so only the merge base's ledger still shows another repo."""
    world.child(2, "rejected")
    world.far(2, "done")
    world.epic("done")
    world.write()
    world.commit()
    if gone:
        (world.far_specs / "0002-s2.md").unlink()
    else:
        world.far(2, "rejected")
    world.write()
    assert bool(world.far_lines()) is not gone
    assert world.lint(capsys) == ([], [f"warning: {ALL_REJECTED}"])


@pytest.mark.parametrize("then", ["readable", "unreadable", "no config"])
def test_delivered_other_repo_child_beside_rejected_local_ones(world, capsys, then):
    world.child(2, "rejected")
    world.far(2, "done")
    world.close()
    if then == "unreadable":
        world.config(boardwright=world.root / "gone")
    elif then == "no config":
        (world.cfg_dir / "config.yaml").write_text("a: [")
    problems, warnings = world.lint(capsys)
    assert problems == []
    unread = [w for w in warnings if "without reading boardwright" in w]
    assert len(unread) == (0 if then == "readable" else 1)


def test_write_ledger_lines_hold_ids_statuses_and_counts(world):
    other = world.root / "aproj"
    world.config(boardwright=world.board, aproj=other)
    world.epic("accepted")
    world.far(12, "done", title="SECRET", body=REMAINDER)
    world.far(13, "proposed", title="SECRET")
    world.far(14, "rejected", title="SECRET")
    world.far(2, "superseded", where=other / "docs" / "specs")
    world.write()
    block = world.ledger()
    at = next(i for i, line in enumerate(block) if line.startswith("- **[SPEC-0001]"))
    assert block[at:at + 4] == [
        "- **[SPEC-0001](./specs/0001-s1.md) — T1** · accepted · (0/0 done)",
        "  - _In aproj:_ 1/1 done — SPEC-0002 (superseded)",
        "  - _In boardwright:_ 1/3 done · 1 rejected · 1 remainders open — "
        "SPEC-0012 (done), SPEC-0013 (proposed), SPEC-0014 (rejected)",
        ""]
    assert not any("SECRET" in line or "no child specs" in line for line in block)


def test_other_repo_lines_follow_the_local_child_lines_and_a_read_project_is_replaced(world):
    world.epic("accepted")
    world.child(2, "done")
    world.far(3, "proposed")
    world.write()
    block = world.ledger()
    at = next(i for i, line in enumerate(block) if line.startswith("  - [x] [SPEC-0002]"))
    assert block[at + 1] == "  - _In boardwright:_ 0/1 done — SPEC-0003 (proposed)"
    world.far(3, "done")
    world.write()
    assert world.far_lines() == ["  - _In boardwright:_ 1/1 done — SPEC-0003 (done)"]
    (world.far_specs / "0003-s3.md").unlink()          # read, and no child any more
    world.write()
    assert world.far_lines() == []


@pytest.mark.parametrize("local", [False, True])
def test_freshness_ignores_other_repos_and_not_local_lines(world, capsys, local):
    world.epic("accepted")
    if local:
        world.child(2, "accepted")
    world.write()                                       # no other-repo child yet
    world.far(3, "proposed")
    assert world.lint(capsys)[0] == []
    world.write()
    world.far(3, "done")
    assert world.lint(capsys)[0] == []
    world.child(4, "accepted")                          # a local line is now missing
    assert world.lint(capsys)[0] == ["LEDGER.md: generated block is stale — run `--write-ledger`"]


KEPT = "  - _In boardwright:_ 0/1 done — SPEC-0003 (proposed)"


def _lose(world, monkeypatch, how):
    """Make `boardwright` not readable, `how`."""
    if how == "bad file":
        (world.far_specs / "0009-bad.md").write_text("---\nid: [\n---\n")
    elif how == "unregistered":
        world.config(other=world.root / "other")
    elif how == "no repo":
        world.config(boardwright="")
    elif how == "no directory":
        world.config(boardwright=world.root)
    elif how == "missing repo":
        world.config(boardwright=world.root / "gone")
    elif how == "config":
        (world.cfg_dir / "config.yaml").write_text("a: [")
    elif how == "import":
        monkeypatch.delattr(nightwright, "spec_children", raising=False)
        monkeypatch.setitem(sys.modules, "nightwright.spec_children", None)
    elif how == "checkout":
        world.config(specs_dir=world.root / "elsewhere")


NO_CONSULT = ("config", "import", "checkout")


@pytest.mark.parametrize("how", ["bad file", "unregistered", "no repo", "no directory",
                                 "missing repo", *NO_CONSULT])
def test_write_ledger_keeps_the_line_of_a_project_it_did_not_read(world, monkeypatch, how):
    world.epic("accepted")
    world.far(3, "proposed")
    world.write()
    assert world.far_lines() == [KEPT]
    _lose(world, monkeypatch, how)
    world.write()
    assert world.far_lines() == [KEPT]
    assert not any("no child specs" in line for line in world.ledger())


@pytest.mark.parametrize("how,reason", [
    ("config", "ParserError"), ("import", "ModuleNotFoundError"),
    ("checkout", "no registered project has the spec directory")])
def test_closing_change_without_other_repos_warns_and_raises_nothing(
        world, capsys, monkeypatch, how, reason):
    _unfinished(world)
    world.epic("in-progress", n=5)
    world.epic("in-progress")
    world.write()
    world.commit()
    world.epic("done")
    world.epic("done", n=5)
    world.write()
    _lose(world, monkeypatch, how)
    problems, warnings = world.lint(capsys)
    assert problems == []
    consult = [w for w in warnings if "without consulting other repos" in w]
    assert len(consult) == 1 and "SPEC-0001, SPEC-0005" in consult[0] and reason in consult[0]
    assert [w for w in warnings if w not in consult] == [
        "warning: 0001-s1.md: this change closes the epic without reading boardwright, which has "
        "a committed ledger line under it"]


def test_an_epic_done_before_this_change_has_no_closing_warnings(world, capsys, monkeypatch):
    _unfinished(world)
    world.epic("done")
    world.write()
    world.commit()
    _lose(world, monkeypatch, "config")
    assert world.lint(capsys) == ([], [])


def test_committed_lines_alone_can_reject_every_child(world, capsys, monkeypatch):
    world.far(2, "rejected")
    world.close()
    _lose(world, monkeypatch, "config")
    assert world.lint(capsys)[0] == [ALL_REJECTED]


def test_local_children_alone_still_fail_an_epic_done_before(world, capsys):
    world.child(2, "rejected")
    world.epic("done")
    world.write()
    world.commit()
    assert world.lint(capsys)[0] == [ALL_REJECTED]


def test_committed_lines_alone_only_warn_without_a_closing_change(world, capsys, monkeypatch):
    world.far(2, "rejected")
    world.epic("done")
    world.write()
    world.commit()
    _lose(world, monkeypatch, "config")
    assert world.lint(capsys) == ([], [f"warning: {ALL_REJECTED}"])


def test_each_epic_keeps_its_own_line(world, monkeypatch):
    world.epic("accepted")
    world.epic("accepted", n=5)
    world.epic("accepted", n=6)
    world.far(3, "")
    world.far(4, "done", parent="Meta-Tools/SPEC-0005")
    world.write()
    before = world.ledger()
    assert world.far_lines() == ["  - _In boardwright:_ 0/1 done — SPEC-0003 (no status)",
                                 "  - _In boardwright:_ 1/1 done — SPEC-0004 (done)"]
    _lose(world, monkeypatch, "config")
    world.write()
    assert world.ledger() == before


def test_schema_describes_counting_children_in_other_repos():
    text = " ".join((LINT.parent.parent / "docs" / "specs" / "SCHEMA.md").read_text().split())
    for said in ("**Children in other repos**", "*Done rule:*", "*Ledger:*",
                 "`nw spec verify`, the campaign close audit, the next hints and the dashboard "
                 "tallies count other-repo children and remainders too",
                 "verify and the close audit fail a `done` epic on an unfinished one or an open "
                 "remainder, whether or not the change closes it",
                 "verify warns (`epic_repos`) about what it could not read, and a failing close "
                 "audit names it",
                 "an idea's `:SPEC:` is looked up in the specs of the idea's own project",
                 "` - _In boardwright:_"):
        assert said in text
    assert "still count same-repo children only" not in text
    assert "The done rule, the ledger rollup and the epic tallies count same-repo" not in text


def test_an_unreadable_project_is_named_once_when_an_epic_is_done(world, capsys, monkeypatch):
    world.child(2, "done")
    world.far(3, "proposed")
    world.epic("accepted")
    world.epic("accepted", n=5)
    _lose(world, monkeypatch, "bad file")
    world.write()
    assert world.lint(capsys) == ([], [])
    world.epic("done")
    world.epic("done", n=5)
    world.write()
    assert world.lint(capsys, base=False) == ([], [
        "warning: project boardwright could not be read, so its children are not checked"])
