"""SPEC-0985 and SPEC-0987: HEAD, ref, worktree and operation-marker lookups without a git
process, and the diffs and listings kept by commit id."""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from nightwright import idea_link, spec_numbers
from nightwright.agentic import close as CL
from nightwright.agentic import codewatch as CW
from nightwright.agentic import gitops as G
from nightwright.agentic import gitrefs as R
from nightwright.agentic import orders as ORD
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import ordering_history as H
from nightwright.agentic import ordering_store as OS
from nightwright.agentic import spec_write as SW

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


# ---- SPEC-0987: HEAD's branch, the refs and the worktrees against git ---------------------------

_READERS = ("head_ref", "short_branch", "refs", "worktrees")


@contextlib.contextmanager
def _ask_git(monkeypatch):
    """The new reader functions decline, so the helpers run their git commands."""
    with monkeypatch.context() as m:
        for name in _READERS:
            m.setattr(R, name, lambda *a: R.UNKNOWN)
        yield


def _git_says(place, monkeypatch) -> dict:
    head = _run(place, "symbolic-ref", "-q", "HEAD", check=False)
    short = _run(place, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    lines = _git(place, "for-each-ref", "--format=%(refname) %(objectname) %(symref)",
                 "refs/heads/", "refs/remotes/").splitlines()
    refs = [(f[0], f[1]) for f in (line.split() for line in lines)
            if not (len(f) == 3 and f[0].endswith("/HEAD"))]
    with _ask_git(monkeypatch):
        trees = G.worktree_list(place)
    return {"head_ref": head.stdout.strip() if head.returncode == 0 else None,
            "short_branch": short.stdout.strip() if short.returncode == 0 else None,
            "refs": refs, "worktrees": trees}


def _as_git(place, monkeypatch, declined=()):
    """Exactly the readers of `declined` say UNKNOWN; the others answer as git does."""
    expected = None
    for name in _READERS:
        got = getattr(R, name)(place)
        if name in declined:
            assert got is R.UNKNOWN, name
            continue
        expected = expected or _git_says(place, monkeypatch)
        assert got == expected[name], name


def _detached(repo):
    _git(repo, "checkout", "-q", "--detach")
    return ()


def _shadowed(repo):
    """A tag and a remote ref named like each branch: git prints a longer short name."""
    for name in ("main", "wt-branch"):
        _git(repo, "tag", name, "side")
        _git(repo, "update-ref", f"refs/remotes/{name}", "side")
    return ("short_branch",)


def _tracking(repo):
    for name in ("origin/main", "origin/a/b", "up/main"):
        _git(repo, "update-ref", f"refs/remotes/{name}", "side")
    _git(repo, "branch", "a/b")
    _git(repo, "branch", "a-b")                      # sorts before a/b
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return ()


def _packed_refs(repo):
    _tracking(repo)
    _git(repo, "tag", "-a", "-m", "v", "v1")
    _git(repo, "pack-refs", "--all")
    return ()


def _newer_than_packed(repo):
    _packed_refs(repo)
    _commit(repo, "newer.txt")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (repo / ".git" / "refs" / "heads" / "side.lock").write_text("junk")
    return ()


def _other_symbolic(repo):
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/side")
    return ("refs",)


def _many_worktrees(repo):
    """Locked, deleted (prunable), deleted but locked, detached; added out of path order."""
    for name in ("z/wt", "b/wt", "a/wt", "gone", "kept", "loose"):
        args = ["--detach"] if name == "loose" else ["-b", name.replace("/", "-")]
        _git(repo, "worktree", "add", "-q", *args, str(repo.parent / name))
    _git(repo, "worktree", "lock", "--reason", "why", str(repo.parent / "b" / "wt"))
    _git(repo, "worktree", "lock", str(repo.parent / "kept"))
    shutil.rmtree(repo.parent / "gone")
    shutil.rmtree(repo.parent / "kept")
    return ()


def _conflicted_rebase(repo):
    _conflict(repo)
    path = repo.parent / "rebasing"
    _git(repo, "worktree", "add", "-q", "-b", "mine", str(path), "main")
    assert _run(path, "rebase", "other", check=False).returncode != 0
    return ()


@pytest.mark.parametrize("state", [
    lambda repo: (), _detached, _shadowed, _tracking, _packed_refs, _newer_than_packed,
    _other_symbolic, _many_worktrees, _conflicted_rebase,
], ids=["attached", "detached", "shadowed", "tracking", "packed", "newer", "symbolic",
        "worktrees", "rebase"])
@pytest.mark.parametrize("linked", [False, True])
def test_the_readers_answer_as_git(repo, monkeypatch, linked, state):
    other = _linked(repo) if linked else repo
    declined = state(repo)
    if linked and state is _detached:
        _detached(other)
    _as_git(other, monkeypatch, declined)
    if state is _conflicted_rebase:
        _as_git(repo.parent / "rebasing", monkeypatch)


def test_worktrees_states_are_the_expected_ones(repo):
    _many_worktrees(repo)
    got = {w["path"].relative_to(repo.parent.resolve()).as_posix(): w for w in R.worktrees(repo)}
    assert list(got) == ["repo", "a/wt", "b/wt", "gone", "kept", "loose", "z/wt"]
    assert got["b/wt"]["locked"] and got["gone"]["prunable"] and got["loose"]["detached"]
    assert got["kept"]["locked"] and not got["kept"]["prunable"]


def test_a_short_name_git_lengthens(repo, monkeypatch):
    _shadowed(repo)
    assert G.current_branch(repo) == _git(repo, "symbolic-ref", "--short", "HEAD") != "main"


def test_an_unborn_branch(tmp_path, monkeypatch):
    r = _init(tmp_path / "unborn")
    _as_git(r, monkeypatch, ("worktrees",))
    assert R.head_ref(r) == "refs/heads/main" and R.refs(r) == []


def test_head_on_a_symbolic_branch_or_outside_heads(repo, monkeypatch):
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/side")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/alias")
    _as_git(repo, monkeypatch, _READERS)
    (repo / ".git" / "HEAD").write_text("ref: refs/remotes/o/x\n")
    for name in _READERS:
        assert name == "refs" or getattr(R, name)(repo) is R.UNKNOWN, name


def test_repositories_the_readers_decline(repo, tmp_path, monkeypatch):
    bare = tmp_path / "bare.git"
    _git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    for name in _READERS:
        assert getattr(R, name)(bare) is R.UNKNOWN, name
    of_bare = tmp_path / "of-bare"
    _git(bare, "worktree", "add", "-q", str(of_bare), "side")
    _as_git(of_bare, monkeypatch, ("worktrees",))

    apart = _init(tmp_path / "apart", f"--separate-git-dir={tmp_path / 'store'}")
    _commit(apart, "a.txt")
    _as_git(apart, monkeypatch, ("worktrees",))

    _git(repo, "config", "core.worktree", str(repo))
    _as_git(repo, monkeypatch, ("worktrees",))
    _git(repo, "config", "--unset", "core.worktree")

    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    for name in _READERS:
        assert getattr(R, name)(repo) is R.UNKNOWN, name


def test_a_reftable_repository_declines_the_new_readers(tmp_path):
    r = tmp_path / "rt"
    r.mkdir()
    if _run(r, "init", "-q", "--ref-format=reftable", check=False).returncode != 0:
        pytest.skip("this git cannot create a reftable repository")
    _commit(r, "a.txt")
    for name in _READERS:
        assert getattr(R, name)(r) is R.UNKNOWN, name


@pytest.mark.parametrize("name, text", [
    ("config.worktree", ""),
    ("config", "[include]\n\tpath = other\n"),
    ("config", '[includeIf "gitdir:x"]\n\tpath = other\n'),
    ("config", "[core]\n\tbare = true\n"),
    ("config", "[core] bare\n"),
    ("config", "[alias]\n\tx = a \\\n\tb\n"),
])
def test_a_configuration_that_can_change_the_worktree_list(repo, name, text):
    (repo / ".git" / name).write_text(text)
    assert R.worktrees(repo) is R.UNKNOWN


def test_a_core_bare_that_is_false(repo):
    (repo / ".git" / "config").write_text("[core]\n\tbare = False # no\n[x]\n\tbare = true\n")
    assert [w["branch"] for w in R.worktrees(repo)] == ["main"]


@pytest.mark.parametrize("damage", [
    lambda e: (e / "gitdir").unlink(),
    lambda e: (e / "HEAD").unlink(),
    lambda e: (e / "gitdir").write_text("/somewhere/else\n"),
    lambda e: (e / "HEAD").write_text("ref: refs/heads/unborn\n"),
    lambda e: (e / "HEAD").write_text("junk\n"),
])
def test_a_worktree_entry_that_cannot_be_read(repo, damage):
    _linked(repo)
    damage(repo / ".git" / "worktrees" / "linked")
    assert R.worktrees(repo) is R.UNKNOWN


def test_a_relative_worktree_entry(repo):
    path = _linked(repo)
    (repo / ".git" / "worktrees" / "linked" / "gitdir").write_text("../../../../linked/.git\n")
    assert [w["path"] for w in R.worktrees(repo)] == [repo.resolve(), path.resolve()]


@pytest.mark.parametrize("damage", [
    lambda git: (git / "refs" / "heads" / "side").write_text("junk\n"),
    lambda git: (git / "refs" / "heads" / "a..b").write_text("0" * 40 + "\n"),
    lambda git: (git / "refs" / "heads" / "ln").symlink_to("side"),
    lambda git: (git / "refs" / "remotes").symlink_to("heads"),
    lambda git: (git / "packed-refs").write_text("0" * 40 + " refs/heads/cut"),
    lambda git: (git / "packed-refs").write_text("junk refs/heads/x\n"),
    lambda git: (git / "refs" / "heads" / os.fsdecode(b"\xff")).write_text("1" * 40 + "\n"),
])
def test_a_ref_that_cannot_be_listed(repo, damage):
    damage(repo / ".git")
    assert R.refs(repo) is R.UNKNOWN


def _link_away(path):
    """`path` becomes a symbolic link to a file with its content."""
    kept = path.with_name(path.name + "-kept")
    path.rename(kept)
    path.symlink_to(kept.name)


@pytest.mark.parametrize("name", ["HEAD", "worktrees/linked/HEAD", "worktrees/linked/gitdir"])
def test_a_symlinked_head_or_worktree_link(repo, name):
    _linked(repo)
    _link_away(repo / ".git" / name)
    assert R.worktrees(repo) is R.UNKNOWN
    if name == "HEAD":
        assert R.head_ref(repo) is R.UNKNOWN and R.short_branch(repo) is R.UNKNOWN


# ---- SPEC-0987: the helpers ---------------------------------------------------------------------

def _helpers(place, branch) -> list:
    at = str(place)
    return [G.worktree_list(place), G.worktree_for_branch(place, branch),
            G.worktree_for_branch(place, "gone"), G.worktree_for_branch(place, None),
            G.main_checkout(place), G.head_ref(place), G.current_branch(place),
            spec_numbers._worktree_paths(at), spec_numbers._scan_refs(at),
            idea_link._symbolic_head(place), idea_link._repo_worktree_roots(place),
            idea_link._nw_backlog_checked_out(place)]


@pytest.mark.parametrize("linked", [False, True])
def test_the_helpers_start_no_worktree_or_ref_process(repo, monkeypatch, linked):
    place = _linked(repo) if linked else repo
    branch = "wt-branch" if linked else "main"
    _git(repo, "worktree", "add", "-q", "--detach", str(repo.parent / "loose"))
    _tracking(repo)
    with _ask_git(monkeypatch):
        expected = _helpers(place, branch)
    assert expected[1] == place.resolve() and expected[3] is None and expected[-1] is False
    with _no_process(monkeypatch):
        assert _helpers(place, branch) == expected
    with _record(monkeypatch) as calls:
        assert spec_numbers._own_refs(str(place)) == (branch, None)
    assert [c[3] for c in calls] == ["rev-parse"]       # the upstream half alone


@pytest.mark.parametrize("linked", [False, True])
def test_a_checked_out_backlog_branch_is_seen_without_git(repo, monkeypatch, linked):
    _linked(repo, "nw-backlog")
    with _no_process(monkeypatch):
        assert idea_link._nw_backlog_checked_out(repo) is True


def test_the_helpers_ask_git_where_the_reader_declines(repo, monkeypatch):
    _linked(repo)
    _tracking(repo)
    expected = _helpers(repo, "main")
    sub = repo / "sub"                                  # no `.git` of its own
    sub.mkdir()
    for name in _READERS:
        assert getattr(R, name)(sub) is R.UNKNOWN
    with _record(monkeypatch) as calls:
        got = _helpers(sub, "main")
        assert spec_numbers._own_refs(str(sub)) == ("main", None)
    # `main_checkout` and the lists are git's, from the subfolder
    assert got == expected
    assert {"worktree", "symbolic-ref", "for-each-ref"} <= {c[3] for c in calls}


def test_the_helpers_fail_as_before_outside_git(tmp_path):
    with pytest.raises(G.GitError):
        G.worktree_list(tmp_path)
    with pytest.raises(G.GitError):
        G.worktree_for_branch(tmp_path, "main")
    assert G.main_checkout(tmp_path) == tmp_path
    assert G.head_ref(tmp_path) is None and G.current_branch(tmp_path) is None
    assert spec_numbers._worktree_paths(str(tmp_path)) == []
    assert spec_numbers._scan_refs(str(tmp_path)) == []
    assert spec_numbers._own_refs(str(tmp_path)) == (None, None)
    assert idea_link._symbolic_head(tmp_path) is None
    assert idea_link._repo_worktree_roots(tmp_path) == [tmp_path.resolve()]
    assert idea_link._nw_backlog_checked_out(tmp_path) is True


def test_changes_between_two_calls_are_seen(repo):
    assert G.current_branch(repo) == "main" and len(G.worktree_list(repo)) == 1
    _git(repo, "checkout", "-q", "side")
    assert G.current_branch(repo) == "side" and G.head_ref(repo) == "refs/heads/side"

    def names():
        return [r for r, _ in spec_numbers._scan_refs(str(repo))]
    _git(repo, "branch", "new")
    assert "refs/heads/new" in names()
    _git(repo, "branch", "-D", "new")
    assert "refs/heads/new" not in names()

    path = repo.parent / "added"
    _git(repo, "worktree", "add", "-q", "-b", "added", str(path))
    assert G.worktree_for_branch(repo, "added") == path.resolve()
    _git(repo, "worktree", "lock", str(path))
    assert G.worktree_list(repo)[1]["locked"] is True
    _git(repo, "worktree", "unlock", str(path))
    shutil.rmtree(path)
    assert G.worktree_list(repo)[1]["prunable"] is True
    assert spec_numbers._worktree_paths(str(repo)) == [os.path.realpath(repo)]
    _git(repo, "worktree", "remove", str(path))
    assert G.worktree_for_branch(repo, "added") is None


# ---- SPEC-0987: answers fixed by commit ids -------------------------------------------------------

def _topic(repo):
    """`topic`, at the commit of `main`, not checked out."""
    _git(repo, "branch", "topic")


def _advance(repo, branch, name):
    _git(repo, "checkout", "-q", branch)
    _commit(repo, name)
    _git(repo, "checkout", "-q", "main")


def _facts(repo, base="main"):
    return OF._diff(str(repo), base, "topic"), OF._base_files(str(repo), base)


def _ran(calls) -> list:
    return sorted(c[3] for c in calls if c[3] in ("diff", "ls-tree"))


def test_a_branch_at_the_base_starts_no_diff(repo, monkeypatch):
    _topic(repo)
    with _record(monkeypatch) as calls:
        assert OF._diff(str(repo), "main", "topic") == []
    assert calls == []


def test_a_diff_and_a_listing_are_asked_once_for_the_same_commits(repo, monkeypatch):
    _topic(repo)
    _advance(repo, "topic", "t.txt")
    with _record(monkeypatch) as calls:
        first = _facts(repo)
        first[0].append("mutated")
        first[1].add("mutated")
        assert _facts(repo) == (["t.txt"], {"a.txt", "b.txt"})
    assert _ran(calls) == ["diff", "ls-tree"]
    _advance(repo, "topic", "t2.txt")
    with _record(monkeypatch) as calls:
        assert _facts(repo) == (["t.txt", "t2.txt"], {"a.txt", "b.txt"})
    assert _ran(calls) == ["diff"]
    _commit(repo, "m.txt")
    with _record(monkeypatch) as calls:
        assert _facts(repo) == (["t.txt", "t2.txt"], {"a.txt", "b.txt", "m.txt"})
    assert _ran(calls) == ["diff", "ls-tree"]
    assert OF._listed.cache_info().maxsize == 64 and OF._changed.cache_info().maxsize == 256


def test_a_failed_diff_or_listing_is_asked_again(repo, monkeypatch):
    _topic(repo)
    _advance(repo, "topic", "t.txt")
    real = subprocess.run

    def failing(cmd, *args, **kwargs):
        if cmd[3] in ("diff", "ls-tree"):
            return subprocess.CompletedProcess(cmd, 128, "", "boom")
        return real(cmd, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", failing)
        assert _facts(repo) == ([], set())
    with _record(monkeypatch) as calls:
        assert _facts(repo) == (["t.txt"], {"a.txt", "b.txt"})
    assert _ran(calls) == ["diff", "ls-tree"]


def test_a_base_without_an_id_is_asked_every_time(repo, monkeypatch):
    _topic(repo)
    _advance(repo, "topic", "t.txt")
    with _record(monkeypatch) as calls:
        for _ in range(2):
            assert _facts(repo, "main~0") == (["t.txt"], {"a.txt", "b.txt"})
    assert _ran(calls) == ["diff", "diff", "ls-tree", "ls-tree"]
    assert OF._base_files(str(repo), "gone") == set()


@pytest.mark.parametrize("committed", [False, True])
def test_changed_paths_diffs_head_only_when_it_moved(repo, monkeypatch, committed):
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("changed\n")
    expected = {"a.txt": "M"}
    if committed:
        _commit(repo, "c.txt")
        (repo / "c.txt").unlink()                       # only the second diff still names it
        expected["c.txt"] = "D"
    with _record(monkeypatch) as calls:
        assert SW.changed_paths(repo, head, ()) == expected
    assert sum("diff" in c for c in calls) == (2 if committed else 1)
    with monkeypatch.context() as m:
        m.setattr(R, "known", lambda *a: None)
        with _record(monkeypatch) as calls:
            assert SW.changed_paths(repo, head, ()) == expected
    assert sum("diff" in c for c in calls) == 2
