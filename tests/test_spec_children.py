"""An epic's children in other projects' repos (SPEC-0813): the reader."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from identity_fixtures import Store

from nightwright import spec_children as SC

pytestmark = pytest.mark.fast

SRC = Path(__file__).resolve().parent.parent / "src"
EPIC = "Meta-Tools/SPEC-0001"


def _remainders(*lines):
    return "## Split remainders\n\n" + "".join(f"- {line}\n" for line in lines)


def _board(store, sid, **kw):
    return store.spec(sid, where=store.board / "docs" / "specs", **kw)


def _project(store, name, repo_path):
    store.cfg["outbox_targets"][name] = {"repo_path": str(repo_path)}


def _ids(repos):
    return [(project, sid) for project, sid, _ in repos.children("SPEC-0001")]


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.epic("SPEC-0001")
    return store


def test_children_and_remainders_by_exact_qualified_parent(store):
    store.spec("SPEC-0002", parent="SPEC-0001", body=_remainders("Local — stays local"))
    _board(store, "SPEC-0002", parent=EPIC, body=_remainders("Later — the rest"))
    _board(store, "SPEC-0003", parent="SPEC-0001", body=_remainders("Bare — no"))
    _board(store, "SPEC-0004", parent="Other/SPEC-0001", body=_remainders("Other — no"))
    _board(store, "SPEC-0005", parent="Meta-Tools/SPEC-0009")
    _board(store, "SPEC-0001", body=_remainders("Same number — no"))

    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")

    assert _ids(repos) == [("boardwright", "SPEC-0002")]
    assert repos.children("SPEC-0001")[0][2]["parent"] == EPIC
    assert repos.remainders("SPEC-0001") == [("boardwright/SPEC-0002", "- Later — the rest")]
    assert "boardwright" in repos.read and repos.unreadable == set()


def test_a_remainder_is_settled_by_specs_of_the_childs_repo_only(store):
    store.spec("SPEC-0007", status="done")
    _board(store, "SPEC-0002", parent=EPIC, status="done",
           body=_remainders("SPEC-0007 — Follow up"))
    assert SC.OtherRepos.load(store.cfg, "Meta-Tools").remainders("SPEC-0001") == [
        ("boardwright/SPEC-0002", "- SPEC-0007 — Follow up")]
    _board(store, "SPEC-0007", status="done")
    assert SC.OtherRepos.load(store.cfg, "Meta-Tools").remainders("SPEC-0001") == []


def test_a_shared_directory_is_read_once_and_the_epics_own_is_skipped(store):
    _board(store, "SPEC-0002", parent=EPIC, body=_remainders("Later — the rest"))
    store.spec("SPEC-0003", parent=EPIC)                    # in the epic's own directory
    _project(store, "bw", store.board)
    _project(store, "twin", store.repo)

    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")

    assert _ids(repos) == [("boardwright", "SPEC-0002")]
    assert len(repos.remainders("SPEC-0001")) == 1
    assert repos.read >= {"boardwright", "bw", "twin", "Meta-Tools"}
    assert repos.unreadable == set()


def test_an_unreadable_project_is_listed_and_nothing_is_raised(store, tmp_path):
    _board(store, "SPEC-0002", parent=EPIC)
    broken, folder = tmp_path / "broken", tmp_path / "folder"
    store.spec("SPEC-0002", where=broken / "docs" / "specs", parent=EPIC)
    (broken / "docs" / "specs" / "0003-bad.md").write_text("---\nid: [\n---\n")
    (folder / "docs" / "specs" / "0001-a-directory.md").mkdir(parents=True)
    (tmp_path / "bare").mkdir()
    for name, path in (("broken", broken), ("folder", folder), ("gone", tmp_path / "gone"),
                       ("bare", tmp_path / "bare"), ("norepo", "")):
        _project(store, name, path)
    store.cfg["outbox_targets"]["odd"] = {"repo_path": 5}

    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")

    assert repos.unreadable == {"broken", "folder", "gone", "odd"}
    assert repos.read == {"Meta-Tools", "boardwright"}
    assert _ids(repos) == [("boardwright", "SPEC-0002")]    # nothing of a half-read project
    assert SC.project_of(store.cfg, store.board / "docs" / "specs") == "boardwright"
    assert SC.project_of(store.cfg, tmp_path / "elsewhere") is None     # "odd" is passed over


def test_files_that_are_not_specs_are_skipped(store):
    directory = store.board / "docs" / "specs"
    (directory / "0001-notes.md").write_text("no front matter\n")
    (directory / "0002-list.md").write_text("---\n- a\n---\n")
    (directory / "0003-no-id.md").write_text(f"---\nparent: {EPIC}\n---\n")
    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")
    assert repos.children("SPEC-0001") == []
    assert "boardwright" in repos.read and repos.unreadable == set()


def test_project_of(store, tmp_path):
    _project(store, "AAA", store.repo)                      # the internal project wins a tie
    assert SC.project_of(store.cfg, store.specs) == "Meta-Tools"
    assert SC.project_of(store.cfg, store.board / "docs" / "specs") == "boardwright"
    assert SC.project_of(store.cfg, tmp_path / "elsewhere") is None


def test_an_unreadable_registry_is_not_an_error(store):
    (Path(store.cfg["config_dir"]) / "mappings.yaml").write_text("a: [")
    assert SC.project_of(store.cfg, store.specs) is None
    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")
    assert repos.read == set() and repos.children("SPEC-0001") == []


def test_a_missing_dependency_is_raised(store, monkeypatch):
    monkeypatch.setitem(sys.modules, "nightwright.specs", None)
    with pytest.raises(ImportError):
        SC.project_of(store.cfg, store.specs)
    with pytest.raises(ImportError):
        SC.OtherRepos.load(store.cfg, "Meta-Tools")


def _python(code, *args):
    """Run `code` in a fresh interpreter over this checkout's `src/`."""
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-c", code, *args], env=env, capture_output=True,
                          text=True)


def test_other_repos_are_read_without_orgparse(store):
    """The gates run a bare `python3`, which has no `orgparse`."""
    _board(store, "SPEC-0002", parent=EPIC)
    code = ("import json, sys\n"
            "sys.modules['orgparse'] = None\n"
            "from nightwright import spec_children as SC\n"
            "cfg = json.loads(sys.argv[1])\n"
            "print(SC.project_of(cfg, cfg['specs_dir']))\n"
            "repos = SC.OtherRepos.load(cfg, 'Meta-Tools')\n"
            "print([(p, s) for p, s, _ in repos.children('SPEC-0001')], sorted(repos.unreadable))\n")

    run = _python(code, json.dumps(store.cfg))

    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == ["Meta-Tools", "[('boardwright', 'SPEC-0002')] []"]


def test_specs_hides_no_other_missing_module():
    run = _python("import sys\nsys.modules['nightwright.org'] = None\nimport nightwright.specs\n")
    assert run.returncode != 0
    assert "ModuleNotFoundError" in run.stderr and "nightwright.org" in run.stderr


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.email=t@example.com", "-c", "user.name=t",
                    *args], check=True, capture_output=True)


def _repo_with_worktree(root, worktree):
    """Commit all of `root` and add a linked worktree on a branch."""
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "c")
    _git(root, "worktree", "add", "-q", "-b", "side", str(worktree))


def test_linked_worktrees_stand_for_the_main_working_tree(store, tmp_path, monkeypatch):
    _board(store, "SPEC-0002", parent=EPIC)
    wt, board_wt = tmp_path / "wt", tmp_path / "board-wt"
    _repo_with_worktree(store.repo, wt)
    _repo_with_worktree(store.board, board_wt)
    _board(store, "SPEC-0003", parent=EPIC)                                     # main tree only
    store.spec("SPEC-0004", where=board_wt / "docs" / "specs", parent=EPIC)     # a branch only
    _project(store, "boardwright", board_wt)
    monkeypatch.setenv("GIT_DIR", str(store.board / ".git"))                    # as in a hook

    assert SC.project_of(store.cfg, wt / "docs" / "specs") == "Meta-Tools"
    assert SC.project_of(store.cfg, board_wt / "docs" / "specs") == "boardwright"
    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")
    assert _ids(repos) == [("boardwright", "SPEC-0002"), ("boardwright", "SPEC-0003")]


def test_a_worktree_of_a_bare_repository_stands_for_itself(store, tmp_path):
    _repo_with_worktree(store.board, tmp_path / "first")
    bare, wt = tmp_path / "bare.git", tmp_path / "of-bare"
    _git(tmp_path, "clone", "-q", "--bare", str(store.board), str(bare))
    _git(bare, "worktree", "add", "-q", str(wt), "main")
    (wt / "docs" / "specs").mkdir(parents=True, exist_ok=True)
    _project(store, "boardwright", wt)
    assert SC.project_of(store.cfg, wt / "docs" / "specs") == "boardwright"


def test_project_of_a_worktree_with_no_configured_specs_dir(tmp_path):
    root, wt, config = tmp_path / "nw", tmp_path / "wt", tmp_path / "cfg"
    shutil.copytree(SRC / "nightwright", root / "src" / "nightwright",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "pyproject.toml").write_text("")
    (root / "docs" / "specs").mkdir(parents=True)
    (root / "docs" / "specs" / "0001-a.md").write_text("x\n")
    config.mkdir()
    _repo_with_worktree(root, wt)
    code = ("import sys\n"
            "from nightwright import spec_children, specs\n"
            "cfg = {'config_dir': sys.argv[1]}\n"
            "print(specs._specs_dir(cfg))\n"
            "print(spec_children.project_of(cfg, sys.argv[2]))\n")
    env = {**os.environ, "PYTHONPATH": str(wt / "src"), "NW_CACHE_DIR": str(tmp_path / "cache")}

    run = subprocess.run([sys.executable, "-c", code, str(config), str(wt / "docs" / "specs")],
                         env=env, cwd=tmp_path, capture_output=True, text=True)

    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == [str(wt.resolve() / "docs" / "specs"), "Meta-Tools"]


def test_own_names_the_other_names_of_the_epics_directory(store):
    _project(store, "twin", store.repo)
    assert SC.OtherRepos.load(store.cfg, "Meta-Tools").own == {"twin"}
    assert SC.OtherRepos.load(store.cfg, "twin").own == {"Meta-Tools"}
    assert SC.OtherRepos.load(store.cfg, "boardwright").own == set()


def test_status_under_every_name_of_a_read_directory(store, tmp_path):
    """SPEC-0819"""
    _board(store, "SPEC-0002", status="done")
    _project(store, "bw", store.board)
    _project(store, "gone", tmp_path / "nowhere")
    repos = SC.OtherRepos.load(store.cfg, "Meta-Tools")

    assert repos.status("boardwright", "SPEC-0002") == "done"
    assert repos.status("bw", "SPEC-0002") == "done"
    assert repos.status("boardwright", "SPEC-0009") == ""          # no such spec
    assert repos.status("gone", "SPEC-0002") == ""                 # not read
    assert repos.status("never-registered", "SPEC-0002") == ""


@pytest.mark.parametrize("project", ["Meta-Tools", "boardwright"])
def test_the_internal_directory_is_listed_only_to_be_read(store, monkeypatch, project):
    """SPEC-0696: the epic's own directory is never listed; another one is listed to be read."""
    real, listed = os.listdir, []

    def listdir(path="."):
        listed.append(Path(path).resolve())
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    repos = SC.OtherRepos.load(store.cfg, project)
    assert (store.specs.resolve() in listed) is (project != "Meta-Tools")
    assert "Meta-Tools" in repos.read and repos.unreadable == set()


@pytest.mark.parametrize("fault", ["cannot be listed", "cannot be located"])
def test_an_unreadable_internal_directory_is_listed_for_another_projects_epic(store, monkeypatch,
                                                                             fault):
    if fault == "cannot be listed":
        real = os.listdir

        def listdir(path="."):
            if Path(path).resolve() == store.specs.resolve():
                raise PermissionError(path)
            return real(path)

        monkeypatch.setattr(os, "listdir", listdir)
    else:
        def lost(cfg):
            raise ValueError("cannot locate the internal specs directory")

        monkeypatch.setattr("nightwright.specs._specs_dir", lost)
    repos = SC.OtherRepos.load(store.cfg, "boardwright")
    assert repos.unreadable == {"Meta-Tools"} and "Meta-Tools" not in repos.read
