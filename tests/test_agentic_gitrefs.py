"""SPEC-0985: HEAD, local branch and operation-marker lookups without a git process."""
from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

import pytest

from nightwright import idea_link, spec_numbers
from nightwright.agentic import close as CL
from nightwright.agentic import codewatch as CW
from nightwright.agentic import gitops as G
from nightwright.agentic import gitrefs as R
from nightwright.agentic import orders as ORD
from nightwright.agentic import ordering_history as H
from nightwright.agentic import ordering_store as OS

pytestmark = pytest.mark.fast


def _run(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=check)


def _git(repo, *args) -> str:
    return _run(repo, *args).stdout.strip()


def _says(repo, ref) -> str | None:
    """What `git rev-parse --verify -q` answers."""
    r = _run(repo, "rev-parse", "--verify", "-q", ref, check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def _commit(repo, name, text="x\n") -> str:
    (Path(repo) / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _init(path, *args) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main", *args)
    return path


@pytest.fixture
def repo(tmp_path):
    """Two commits on `main`, and `side` at the first one."""
    r = _init(tmp_path / "repo")
    _commit(r, "a.txt")
    _git(r, "branch", "side")
    _commit(r, "b.txt")
    return r


def _linked(repo, branch="wt-branch") -> Path:
    path = repo.parent / "linked"
    _git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    _commit(path, "in-linked.txt")
    return path


@contextlib.contextmanager
def _no_process(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError(f"a process was started: {args}")
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", boom)
        m.setattr(subprocess, "Popen", boom)
        yield


@contextlib.contextmanager
def _record(monkeypatch):
    """The git command lines started inside the block."""
    calls, real = [], subprocess.run

    def run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return real(cmd, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", run)
        yield calls


def _answers(repo, *refs):
    """The reader answers each ref, and as git does."""
    for ref in refs:
        assert R.resolve(repo, ref) == _says(repo, ref), ref


def _declines(repo, *refs):
    for ref in refs:
        assert R.resolve(repo, ref) is R.UNKNOWN, ref


# ---- the reader against git -------------------------------------------------------------------

_REFS = ("HEAD", "main", "side", "refs/heads/main", "refs/heads/side", "HEAD^{commit}",
         "main^{commit}", "refs/heads/side^{commit}")


def test_loose_branches(repo):
    _answers(repo, *_REFS)
    assert R.resolve(repo, "main") != R.resolve(repo, "side")


def test_packed_branches(repo):
    _git(repo, "pack-refs", "--all")
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()
    _answers(repo, *_REFS)
    assert R.resolve(repo, "main") == _git(repo, "rev-parse", "HEAD")


def test_a_loose_ref_wins_over_its_older_packed_line(repo):
    _git(repo, "pack-refs", "--all")
    old = _says(repo, "main")
    new = _commit(repo, "c.txt")
    assert f"{old} refs/heads/main" in (repo / ".git" / "packed-refs").read_text()
    _answers(repo, *_REFS)
    assert R.resolve(repo, "refs/heads/main") == new


@pytest.mark.parametrize("packed", [False, True])
def test_a_missing_branch(repo, packed):
    if packed:
        _git(repo, "pack-refs", "--all")
    assert R.resolve(repo, "refs/heads/gone") is None and _says(repo, "refs/heads/gone") is None
    _declines(repo, "gone")            # a short name could still be a remote's: git says


@pytest.mark.parametrize("packed", [False, True])
def test_a_linked_worktree_from_both_checkouts(repo, packed):
    wt = _linked(repo)
    if packed:
        _git(repo, "pack-refs", "--all")
    for place in (repo, wt):
        _answers(place, "HEAD", "main", "wt-branch", "refs/heads/wt-branch", "refs/heads/main")
    assert R.resolve(wt, "HEAD") != R.resolve(repo, "HEAD")
    gitdir, common = R.dirs(wt)
    assert os.path.realpath(common) == os.path.realpath(repo / ".git")
    assert os.path.realpath(gitdir) == os.path.realpath(_git(wt, "rev-parse", "--git-dir"))


def test_a_relative_gitdir_link(repo):
    wt = _linked(repo)
    (wt / ".git").write_text("gitdir: ../repo/.git/worktrees/linked\n")
    _answers(wt, "HEAD", "refs/heads/main")
    assert R.resolve(wt, "HEAD") == _says(repo, "wt-branch")


def test_detached_head(repo):
    _git(repo, "checkout", "-q", "--detach", "side")
    _answers(repo, "HEAD", "main")
    assert R.resolve(repo, "HEAD") == _says(repo, "side")


def test_unborn_head(tmp_path):
    empty = _init(tmp_path / "empty")
    _declines(empty, "HEAD")
    assert R.resolve(empty, "refs/heads/main") is None and _says(empty, "refs/heads/main") is None
    with pytest.raises(G.GitError):
        G.rev_parse(empty)
    assert G.ref_sha(empty, "HEAD") is None


def test_a_tag_named_like_the_base(repo):
    _git(repo, "tag", "main", "side")
    _declines(repo, "main")
    _answers(repo, "refs/heads/main", "HEAD")
    _git(repo, "pack-refs", "--all")
    _declines(repo, "main")


@pytest.mark.parametrize("shadow", ["refs/refs/heads/gone", "refs/tags/refs/heads/gone",
                                    "refs/heads/refs/heads/gone", "refs/remotes/refs/heads/gone",
                                    "refs/remotes/refs/heads/gone/HEAD"])
def test_a_missing_branch_that_git_finds_under_another_spelling(repo, shadow):
    _git(repo, "update-ref", shadow, "HEAD")
    assert _says(repo, "refs/heads/gone") == _says(repo, "HEAD")
    _declines(repo, "refs/heads/gone")
    assert G.branch_exists(repo, "gone") is True


def _other_ref_first(place, name):
    """Branch `name` exists, and git resolves the short name to another commit."""
    assert _says(place, f"refs/heads/{name}") not in (None, _says(place, name))
    assert R.resolve(place, name) is R.UNKNOWN
    assert G.ref_sha(place, name) == _says(place, name)


@pytest.mark.parametrize("packed", [False, True])
def test_a_ref_under_refs_comes_before_the_branch_of_its_name(repo, packed):
    _git(repo, "branch", "foo", "main")
    _git(repo, "update-ref", "refs/foo", "side")
    if packed:
        _git(repo, "pack-refs", "--all")
        assert not (repo / ".git" / "refs" / "foo").exists()
    _other_ref_first(repo, "foo")


@pytest.mark.parametrize("linked", [False, True])
def test_a_file_in_the_git_folder_comes_before_the_branch_of_its_name(repo, linked):
    place = _linked(repo) if linked else repo         # ORIG_HEAD is each worktree's own
    _git(repo, "update-ref", "refs/heads/ORIG_HEAD", "main")
    _git(place, "update-ref", "ORIG_HEAD", "side")
    _other_ref_first(place, "ORIG_HEAD")


def test_a_symbolic_branch_ref(repo):
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/side")
    _declines(repo, "alias", "refs/heads/alias")


def test_a_symlinked_ref_and_head(repo):
    heads = repo / ".git" / "refs" / "heads"
    (heads / "link").symlink_to("side")
    _declines(repo, "refs/heads/link")
    (repo / ".git" / "HEAD").unlink()
    (repo / ".git" / "HEAD").symlink_to("refs/heads/main")
    _declines(repo, "HEAD")


def test_head_on_a_ref_that_is_no_branch(repo):
    _git(repo, "update-ref", "refs/remotes/o/main", "HEAD")
    (repo / ".git" / "HEAD").write_text("ref: refs/remotes/o/main\n")
    _declines(repo, "HEAD")


def test_hexadecimal_branch_names(repo):
    _git(repo, "branch", "cafe", "side")
    _git(repo, "branch", "abc", "side")
    _declines(repo, "cafe")
    _answers(repo, "refs/heads/cafe", "abc")        # 3 characters are no abbreviated commit id
    _declines(repo, _says(repo, "HEAD"), _says(repo, "HEAD")[:7])


@pytest.mark.parametrize("name", [
    "", "a b", "a~1", "main^", "a:b", "a?", "a*", "a[1]", "a\\b", "a..b", "a@{1}", "@", "-a",
    "/a", "a/", "a.lock", "a\nb", "a//b", "a/.b", "a.lock/b", ".a", "a."])
def test_names_that_are_no_plain_branch_name(repo, name):
    if name:
        _declines(repo, name)
    _declines(repo, "refs/heads/" + name)


@pytest.mark.parametrize("ref", ["HEAD~1", "main^{tree}", "refs/tags/v1", "refs/remotes/o/main",
                                 "ORIG_HEAD", "origin/main"])
def test_other_expressions_are_left_to_git(repo, ref):
    _git(repo, "tag", "v1")
    _git(repo, "reset", "-q", "--soft", "HEAD")     # writes ORIG_HEAD
    _declines(repo, ref)


def test_a_subfolder_and_no_repository(repo, tmp_path):
    (repo / "sub").mkdir()
    (tmp_path / "plain").mkdir()
    for place in (repo / "sub", tmp_path / "plain", tmp_path / "nowhere", repo / "a.txt"):
        _declines(place, "HEAD", "main", "refs/heads/main")
        assert R.dirs(place) is R.UNKNOWN and R.marker(place, "MERGE_HEAD") is R.UNKNOWN


def test_a_bare_repository(repo, tmp_path):
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(bare)], check=True)
    _declines(bare, "HEAD", "refs/heads/main")


@pytest.mark.parametrize("var", ["GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_NAMESPACE"])
def test_git_environment_variables(repo, monkeypatch, var):
    monkeypatch.setenv(var, str(repo / ".git"))
    assert R.resolve(repo, "HEAD") is R.UNKNOWN and R.marker(repo, "MERGE_HEAD") is R.UNKNOWN


def test_a_git_file_that_is_no_link_and_a_git_folder_without_head(repo, tmp_path):
    odd = tmp_path / "odd"
    odd.mkdir()
    (odd / ".git").write_text("something else\n")
    _declines(odd, "HEAD")
    (repo / ".git" / "HEAD").unlink()
    _declines(repo, "main", "refs/heads/main")


@pytest.mark.parametrize("content", ["", "junk\n", "a" * 39 + "\n", "a" * 41 + "\n",
                                     "A" * 40 + "\n"])
def test_a_ref_file_without_an_id(repo, content):
    (repo / ".git" / "refs" / "heads" / "side").write_text(content)
    _declines(repo, "side", "refs/heads/side")


def test_a_sha256_repository(tmp_path):
    r = _init(tmp_path / "r256", "--object-format=sha256")
    _commit(r, "a.txt")
    assert len(R.resolve(r, "HEAD")) == 64
    _answers(r, "HEAD", "main")


def test_a_ref_that_cannot_be_read(repo):
    _git(repo, "branch", "dir/leaf")
    _declines(repo, "refs/heads/dir")          # a folder is there: reading it fails
    (repo / ".git" / "packed-refs").mkdir()
    _declines(repo, "refs/heads/gone")


def test_a_cut_packed_refs_file(repo):
    _git(repo, "pack-refs", "--all")
    path = repo / ".git" / "packed-refs"
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    _declines(repo, "refs/heads/main", "refs/heads/gone", "main")


def test_a_reftable_repository(tmp_path):
    r = tmp_path / "rt"
    r.mkdir()
    made = _run(r, "init", "-q", "-b", "main", "--ref-format=reftable", check=False)
    if made.returncode != 0:
        pytest.skip("this git cannot create a reftable repository")
    head = _commit(r, "a.txt")
    _declines(r, "HEAD", "main", "refs/heads/main", "refs/heads/gone")
    assert R.marker(r, "MERGE_HEAD") is R.UNKNOWN
    assert G.rev_parse(r) == head and G.ref_sha(r, "main") == head
    assert G.branch_exists(r, "main") and not G.branch_exists(r, "gone")
    assert G.operations_in_progress(r) == []


def test_marker_knows_only_the_operation_markers(repo):
    assert R.marker(repo, "index.lock") is R.UNKNOWN
    assert R.marker(repo, "MERGE_HEAD") == repo / ".git" / "MERGE_HEAD"


# ---- the helpers ------------------------------------------------------------------------------

@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_the_helpers_start_no_git_process(repo, monkeypatch, linked, packed):
    place = _linked(repo) if linked else repo
    branch = "wt-branch" if linked else "main"
    if packed:
        _git(repo, "pack-refs", "--all")
    head, tip, side = (_git(place, "rev-parse", r) for r in ("HEAD", branch, "side"))
    with _no_process(monkeypatch):
        assert G.branch_exists(place, branch) is True
        assert G.branch_exists(place, "gone") is False
        assert G.ref_sha(place, "HEAD") == head
        assert G.ref_sha(place, branch) == tip
        assert G.ref_sha(place, "side^{commit}") == side
        assert G.ref_sha(place, "refs/heads/gone") is None
        assert G.rev_parse(place) == head
        assert G.rev_parse(place, branch) == tip
        assert G.rebase_in_progress(place) is False
        assert G.sequencer_in_progress(place) is False
        assert G.bisect_in_progress(place) is False
        assert G.operations_in_progress(place) == []


def _state_gitdir(repo, monkeypatch, tmp_path):
    other = _init(tmp_path / "other")
    _commit(other, "other.txt")
    (other / ".git" / "MERGE_HEAD").write_text(_git(other, "rev-parse", "HEAD") + "\n")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    return repo


def _state_subfolder(repo, monkeypatch, tmp_path):
    (repo / ".git" / "MERGE_HEAD").write_text(_git(repo, "rev-parse", "HEAD") + "\n")
    (repo / "sub").mkdir()
    return repo / "sub"


def _state_symbolic(repo, monkeypatch, tmp_path):
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/side")
    return repo


def _state_tag(repo, monkeypatch, tmp_path):
    _git(repo, "tag", "-a", "-m", "t", "main", "side")
    return repo


def _state_reftable(repo, monkeypatch, tmp_path):
    r = tmp_path / "rt"
    r.mkdir()
    if _run(r, "init", "-q", "-b", "main", "--ref-format=reftable", check=False).returncode:
        pytest.skip("this git cannot create a reftable repository")
    _commit(r, "a.txt")
    _git(r, "branch", "side")
    return r


@pytest.mark.parametrize("state", [_state_gitdir, _state_subfolder, _state_symbolic, _state_tag,
                                   _state_reftable])
def test_the_helpers_return_what_git_returns(repo, monkeypatch, tmp_path, state):
    place = state(repo, monkeypatch, tmp_path)
    for branch in ("main", "side", "alias", "gone"):
        assert G.branch_exists(place, branch) is (_says(place, f"refs/heads/{branch}") is not None)
    for ref in ("HEAD", "main", "side", "alias", "refs/heads/main", "gone"):
        assert G.ref_sha(place, ref) == _says(place, ref), ref
        peeled = _says(place, f"{ref}^{{commit}}")
        if peeled is None:
            with pytest.raises(G.GitError):
                G.rev_parse(place, ref)
        else:
            assert G.rev_parse(place, ref) == peeled, ref
    merging = state in (_state_gitdir, _state_subfolder)     # a MERGE_HEAD where git looks
    assert G.sequencer_in_progress(place) is merging
    assert G.operations_in_progress(place) == (["merge"] if merging else [])


def test_the_helpers_outside_git(tmp_path):
    assert G.ref_sha(tmp_path, "HEAD") is None and not G.branch_exists(tmp_path, "main")
    assert G.operations_in_progress(tmp_path) == []
    with pytest.raises(G.GitError):
        G.rev_parse(tmp_path)


def test_rev_parse_of_a_missing_ref_raises_as_before(repo):
    with pytest.raises(G.GitError) as err:
        G.rev_parse(repo, "refs/heads/gone")
    assert err.value.cmd == ["git", "-C", str(repo), "rev-parse", "--verify",
                             "refs/heads/gone^{commit}"]
    assert err.value.code == 128


def test_worktree_add_refuses_an_existing_branch(repo, tmp_path):
    with pytest.raises(G.GitError, match="branch side already exists"):
        G.worktree_add(repo, tmp_path / "new", "side", "main")
    assert not (tmp_path / "new").exists()


def _conflict(repo):
    """`other` and `main` change the same file."""
    _git(repo, "checkout", "-q", "-b", "other", "side")
    _commit(repo, "b.txt", "other\n")
    _git(repo, "checkout", "-q", "main")


def _rebase(repo):
    assert _run(repo, "rebase", "other", check=False).returncode != 0


def _merge(repo):
    assert _run(repo, "merge", "other", check=False).returncode != 0


def _cherry_pick(repo):
    assert _run(repo, "cherry-pick", "other", check=False).returncode != 0


def _bisect(repo):
    _git(repo, "bisect", "start")


def _all_markers(place):
    return (G.rebase_in_progress(place), G.sequencer_in_progress(place),
            G.bisect_in_progress(place), G.operations_in_progress(place))


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("start, expected", [
    (_rebase, (True, False, False, ["rebase"])),
    (_merge, (False, True, False, ["merge"])),
    (_cherry_pick, (False, True, False, ["cherry-pick"])),
    (_bisect, (False, False, True, ["bisect"])),
])
def test_markers_during_an_operation(repo, monkeypatch, linked, start, expected):
    _conflict(repo)
    place = repo
    if linked:
        _git(repo, "checkout", "-q", "side")
        place = repo.parent / "linked"
        _git(repo, "worktree", "add", "-q", str(place), "main")
    start(place)
    with _no_process(monkeypatch):
        got = _all_markers(place)
    with monkeypatch.context() as m:                # the answer git's own paths give
        m.setattr(R, "marker", lambda *a: R.UNKNOWN)
        by_git = _all_markers(place)
    assert got == by_git == expected


def test_refs_moved_packed_and_deleted_between_calls(repo, monkeypatch):
    first = G.rev_parse(repo, "side")
    with _no_process(monkeypatch):
        assert G.ref_sha(repo, "side") == first
    _git(repo, "update-ref", "refs/heads/side", "main")
    moved = G.ref_sha(repo, "side")
    assert moved == _says(repo, "main") != first
    _git(repo, "pack-refs", "--all")
    assert G.ref_sha(repo, "side") == moved and G.branch_exists(repo, "side")
    _git(repo, "branch", "-q", "-D", "side")
    assert not G.branch_exists(repo, "side")
    assert G.ref_sha(repo, "refs/heads/side") is None
    with pytest.raises(G.GitError):
        G.rev_parse(repo, "side")


# ---- the call sites ---------------------------------------------------------------------------

def test_ordering_reads_the_base_head_without_git(repo, monkeypatch):
    head = _says(repo, "main")
    with _no_process(monkeypatch):
        assert OS._head(str(repo), "main") == head
        assert OS._head(str(repo), "refs/heads/gone") == ""
        assert OS._head("", "main") == ""
    assert OS._head(str(repo), "gone") == ""


def test_ordering_history_picks_the_first_base_that_exists(repo, monkeypatch):
    with _no_process(monkeypatch):
        assert H._base_in(str(repo), "refs/heads/gone", None, "main") == "main"
    assert H._base_in(str(repo), "gone", "nope") == "gone"


def test_done_commits_of_a_missing_base_are_none(repo, monkeypatch):
    with _no_process(monkeypatch):
        assert ORD._done_commits(str(repo), "refs/heads/gone", "docs/specs") == {}


def test_codewatch_reads_head_without_git(repo, monkeypatch):
    head = _says(repo, "HEAD")
    monkeypatch.setattr(CW, "code_checkout", lambda: repo)
    with _no_process(monkeypatch):
        assert CW.code_sha() == head
        assert CW.code_changes(repo, head) == (head, [])
    since = _says(repo, "side")
    with _record(monkeypatch) as calls:
        assert CW.code_changes(repo, since, paths=("b.txt",)) == (head, ["b.txt"])
    assert calls and not any("rev-parse" in c for c in calls)


def test_codewatch_asks_git_when_the_files_do_not_settle_it(repo, tmp_path, monkeypatch):
    (repo / "sub").mkdir()
    monkeypatch.setattr(CW, "code_checkout", lambda: repo / "sub")
    assert CW.code_sha() == _says(repo, "HEAD")
    assert CW.code_changes(tmp_path / "nowhere", "0" * 40) == (None, [])


def test_idea_link_reads_a_ref_tip_without_git(repo, monkeypatch):
    head = _says(repo, "main")
    with _no_process(monkeypatch):
        assert idea_link._ref_tip(repo, "refs/heads/main") == head
    assert idea_link._ref_tip(repo, "refs/heads/gone") is None
    (repo / "sub").mkdir()
    assert idea_link._ref_tip(repo / "sub", "refs/heads/main") == head


def test_the_close_rebase_check_starts_no_rev_parse(repo, monkeypatch):
    with _no_process(monkeypatch):
        CL._abort_leftover_rebase(repo)
    _conflict(repo)
    _rebase(repo)
    with _record(monkeypatch) as calls:
        CL._abort_leftover_rebase(repo)
    assert [c[3:] for c in calls] == [["rebase", "--abort"]]
    assert not (repo / ".git" / "rebase-merge").exists()


@pytest.mark.parametrize("linked", [False, True])
def test_spec_numbers_resolves_with_one_process(repo, monkeypatch, linked):
    place = _linked(repo) if linked else repo
    specs = place / "docs" / "specs"                # it need not exist yet
    top = os.path.realpath(_git(place, "rev-parse", "--show-toplevel"))
    common = os.path.realpath(_git(place, "rev-parse", "--path-format=absolute",
                                   "--git-common-dir"))
    with _record(monkeypatch) as calls:
        got = spec_numbers._resolve({}, specs)
    assert len(calls) == 1 and "rev-parse" in calls[0]
    specs = Path(os.path.realpath(specs))
    assert got == (specs, f"{common}::docs/specs", top, "docs/specs")


def test_spec_numbers_outside_git(tmp_path, monkeypatch):
    specs = Path(os.path.realpath(tmp_path)) / "docs" / "specs"
    with _record(monkeypatch) as calls:
        assert spec_numbers._resolve({}, specs) == (specs, str(specs), None, None)
    assert len(calls) == 1
