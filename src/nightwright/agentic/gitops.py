"""Git worktree / branch operations for campaigns (SPEC-0172).

A thin subprocess wrapper, no shell, no GitPython. Every function takes the repository (or
worktree) path explicitly and returns a structured value or raises `GitError`. `ff_merge` is
the only operation that touches a main checkout and it never forces; `rebase` aborts on
conflict and leaves the worktree exactly as it was. Commit identity comes from the env the
caller passes (tests set GIT_AUTHOR_* / GIT_COMMITTER_*), never from a global config edit."""
from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import gitrefs

_DEFAULT_TIMEOUT = 300
_NETWORK_TIMEOUT = 1800
_TAIL_LINES = 20


class GitError(RuntimeError):
    """A git / gh command failed. `tail` is the last lines of its combined output."""

    def __init__(self, cmd: list[str], code: int, tail: str):
        self.cmd = list(cmd)
        self.code = code
        self.tail = tail
        super().__init__(f"{' '.join(self.cmd)} exited {code}:\n{tail}")


@dataclass(frozen=True)
class RebaseResult:
    ok: bool
    conflicts: tuple[str, ...]
    head: str
    regenerated: tuple[str, ...] = ()


def _tail(text: str, n: int = _TAIL_LINES) -> str:
    lines = (text or "").rstrip("\n").splitlines()
    return "\n".join(lines[-n:])


def _run(cmd: list[str], *, cwd=None, check=True, timeout=_DEFAULT_TIMEOUT, env=None, input=None,
         binary=False):
    merged_env = None if env is None else {**os.environ, **env}
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=not binary, timeout=timeout,
                           env=merged_env, input=input)
    except subprocess.TimeoutExpired as e:
        raise GitError(cmd, -1, f"timed out after {timeout}s") from e
    except OSError as e:
        raise GitError(cmd, -1, str(e)) from e
    if check and r.returncode != 0:
        out = (r.stdout or r.stdout[:0]) + (r.stderr or r.stderr[:0])
        if binary:
            out = out.decode("utf-8", "replace")
        raise GitError(cmd, r.returncode, _tail(out))
    return r


def git(repo, *args, check=True, timeout=_DEFAULT_TIMEOUT, env=None,
        input=None, binary=False) -> subprocess.CompletedProcess:
    """Run `git -C <repo> *args`; raise `GitError` on non-zero exit when `check`. With
    `binary`, stdout/stderr and `input` are bytes (no decoding, no newline translation)."""
    return _run(["git", "-C", str(repo), *args], check=check, timeout=timeout, env=env,
                input=input, binary=binary)


# ---- read-only --------------------------------------------------------------------------

def current_branch(repo) -> str | None:
    """Short branch name, or None when HEAD is detached."""
    found = gitrefs.short_branch(repo)
    if found is not gitrefs.UNKNOWN:
        return found
    r = git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    return r.stdout.strip() or None if r.returncode == 0 else None


def rev_parse(repo, ref="HEAD") -> str:
    return gitrefs.known(repo, ref) or \
        git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()


def ref_sha(repo, ref) -> str | None:
    """What `rev-parse --verify -q <ref>` prints, or None (SPEC-0985)."""
    found = gitrefs.resolve(repo, ref)
    if found is not gitrefs.UNKNOWN:
        return found
    r = git(repo, "rev-parse", "--verify", "-q", ref, check=False)
    return r.stdout.strip() or None if r.returncode == 0 else None


def status_porcelain(repo, untracked=True) -> list[str]:
    args = ["status", "--porcelain"]
    if not untracked:
        args.append("--untracked-files=no")
    return [ln for ln in git(repo, *args).stdout.splitlines() if ln.strip()]


def status_porcelain_paths(repo, untracked=True) -> set[str]:
    """Paths from `git status --porcelain -z` (both sides of a rename)."""
    args = ["status", "--porcelain", "-z"]
    if not untracked:
        args.append("--untracked-files=no")
    parts = git(repo, *args).stdout.split("\0")
    paths, i = set(), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if not entry or len(entry) < 4:
            continue
        paths.add(entry[3:])
        if entry[0] in "RC" and i < len(parts) and parts[i]:
            paths.add(parts[i])
            i += 1
    return paths


def is_clean(repo, untracked=False) -> bool:
    return not status_porcelain(repo, untracked=untracked)


def diff_stat(worktree, base) -> dict:
    """`{files, insertions, deletions}` for `base...HEAD`."""
    out = git(worktree, "diff", "--shortstat", f"{base}...HEAD").stdout.strip()
    stat = {"files": 0, "insertions": 0, "deletions": 0}
    for part in out.split(","):
        words = part.strip().split()
        if len(words) < 2 or not words[0].isdigit():
            continue
        n = int(words[0])
        if words[1].startswith("file"):
            stat["files"] = n
        elif words[1].startswith("insertion"):
            stat["insertions"] = n
        elif words[1].startswith("deletion"):
            stat["deletions"] = n
    return stat


def diff_text(worktree, base, max_lines=1500) -> str:
    """`git diff base...HEAD`, cut to `max_lines` with a note saying how much was dropped."""
    lines = git(worktree, "diff", f"{base}...HEAD").stdout.splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[:max_lines] + [f"… diff truncated: {len(lines) - max_lines} more "
                                          f"line(s); run `git diff {base}...HEAD` for the rest"])


def changed_files(repo, base, head="HEAD", *, renames=True) -> list[str]:
    """Paths touched between `base` and `head` (`git diff --name-only base...head`).
    `renames=False` passes `--no-renames`, so a moved file lists both its old and new path
    (SPEC-0234: a deletion must not hide behind a rename)."""
    args = ["diff", "--name-only", "-z"] + ([] if renames else ["--no-renames"])    # -z: no C-quoting
    return [p for p in git(repo, *args, f"{base}...{head}").stdout.split("\0") if p]


def raw_diff(repo, a, b) -> str:
    """SPEC-0991: `a` to `b` as paths, modes and blob ids; equal output means the same change."""
    return git(repo, "diff", "--raw", "--no-renames", "--no-abbrev", "-z", a, b).stdout


def docs_only_violations(paths, allow, exact=()) -> list[str]:
    """SPEC-0234: the `paths` no `allow` entry covers. An entry covers a path equal to it, or
    (when it ends in `/`) any path under that directory prefix. SPEC-0992: a `*` in an entry
    matches within one path segment, never `/`. A path in `exact` (the `merge.regenerate`
    targets, which are names and not patterns) is covered only by equality."""
    covers = [re.compile("[^/]*".join(map(re.escape, e.split("*")))
                         + (".*" if e.endswith("/") else ""), re.DOTALL) for e in allow]
    return [p for p in paths if p not in exact and not any(c.fullmatch(p) for c in covers)]


def ahead_behind(worktree, base) -> tuple[int, int]:
    """(ahead, behind) of HEAD relative to `base`."""
    out = git(worktree, "rev-list", "--left-right", "--count", f"HEAD...{base}").stdout.split()
    return int(out[0]), int(out[1])


# ---- worktrees / branches ---------------------------------------------------------------

def worktree_add(repo, path, branch, base) -> Path:
    """`git worktree add -b <branch> <path> <base>`; errors if `path` or `branch` exists."""
    path = Path(path).resolve()
    if path.exists():
        raise GitError(["git", "worktree", "add", str(path)], 1, f"{path} already exists")
    if branch_exists(repo, branch):
        raise GitError(["git", "worktree", "add", "-b", branch], 1, f"branch {branch} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(path), base)
    return path


def branch_exists(repo, branch) -> bool:
    return ref_sha(repo, f"refs/heads/{branch}") is not None


def worktree_for_branch(repo, branch) -> Path | None:
    """The worktree (the main checkout included) that has `branch` checked out, or None."""
    for wt in worktree_list(repo):
        if wt["branch"] is not None and wt["branch"] == branch:
            return wt["path"]
    return None


def worktree_list(repo) -> list[dict]:
    """`git worktree list --porcelain` as dicts: `path` (resolved), `head`, `branch` (short name,
    None when detached) and the `bare` / `detached` / `locked` / `prunable` flags. The main
    worktree comes first (SPEC-0275). Read from the repository's files when they settle it
    (SPEC-0987)."""
    found = gitrefs.worktrees(repo)
    if found is not gitrefs.UNKNOWN:
        return found
    out, cur = [], None
    for line in git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur = {"path": Path(val).resolve(), "head": None, "branch": None, "bare": False,
                   "detached": False, "locked": False, "prunable": False}
            out.append(cur)
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key in ("bare", "detached", "locked", "prunable"):
            cur[key] = True
    return out


def main_checkout(path) -> Path:
    """The main checkout of the repository `path` is in; `path` itself when that cannot be told or
    the repository is bare. An `nw` run from a linked worktree finds its own project there
    (SPEC-0967)."""
    try:
        first = worktree_list(path)[0]
    except (GitError, OSError, IndexError):
        return Path(path)
    return Path(path) if first["bare"] else first["path"]


def hidden_changes(worktree) -> list[str]:
    """Tracked files flagged skip-worktree or assume-unchanged whose file on disk differs from
    the index: local edits `git status` (and `git worktree remove`) do not see (SPEC-0275)."""
    flagged = {ln[2:] for ln in git(worktree, "ls-files", "-v", "-z").stdout.split("\0")
               if ln[:1] == "S" or ln[:1].islower()}
    if not flagged:
        return []
    staged = {}
    for ln in git(worktree, "ls-files", "-s", "-z").stdout.split("\0"):
        meta, _, path = ln.partition("\t")
        if path in flagged:
            staged[path] = meta.split()[1]
    present = sorted(p for p in staged if os.path.lexists(Path(worktree) / p))
    if not present:
        return []
    shas = git(worktree, "hash-object", "--stdin-paths",
               input="".join(f"{p}\n" for p in present)).stdout.split()
    return [p for p, sha in zip(present, shas) if sha != staged[p]]


def is_ancestor(repo, rev, base) -> bool:
    """`rev` is reachable from `base` (`merge-base --is-ancestor`); False when either is unknown."""
    return git(repo, "merge-base", "--is-ancestor", rev, base, check=False).returncode == 0


def worktree_add_existing(repo, path, branch) -> Path:
    """`git worktree add <path> <branch>` for a branch that already exists; errors if `path`
    exists."""
    path = Path(path).resolve()
    if path.exists():
        raise GitError(["git", "worktree", "add", str(path)], 1, f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", str(path), branch)
    return path


def worktree_remove(repo, path, force=False, prune=True) -> None:
    """`git worktree remove`, then (unless `prune` is False) a repo-wide `git worktree prune`.
    git removes the entry of an already-deleted directory too."""
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    git(repo, *args, str(path))
    if prune:
        git(repo, "worktree", "prune")


def branch_delete(repo, branch, force=False) -> None:
    git(repo, "branch", "-D" if force else "-d", branch)


def commit_all(worktree, message, env=None) -> str | None:
    """`add -A` then commit; None when nothing is staged."""
    git(worktree, "add", "-A", env=env)
    if git(worktree, "diff", "--cached", "--quiet", check=False, env=env).returncode == 0:
        return None
    git(worktree, "commit", "-q", "-m", message, env=env)
    return rev_parse(worktree)


# ---- stale index.lock (SPEC-0244) -----------------------------------------------------------

_LOCK_POLL_S = 0.5


def index_lock_path(worktree) -> Path:
    """Where git keeps this worktree's `index.lock` (for a linked worktree, under the main
    repo's `.git/worktrees/<name>/`)."""
    out = git(worktree, "rev-parse", "--git-path", "index.lock").stdout.strip()
    p = Path(out)
    return p if p.is_absolute() else Path(worktree) / p


def lock_holders(lock, worktree, *, proc=Path("/proc")) -> list[int] | None:
    """Pids (not ours) that hold `lock` open or have their cwd in `worktree`; None when
    `proc` is not a directory, so holders cannot be determined. A pid whose entries vanish or
    cannot be read (another user's) is skipped."""
    proc = Path(proc)
    if not proc.is_dir():
        return None
    lock_real = os.path.realpath(lock)
    wt_real = os.path.realpath(worktree)
    me = os.getpid()
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            hit = os.path.realpath(os.readlink(entry / "cwd"))
            hit = hit == wt_real or hit.startswith(wt_real + os.sep)
            if not hit:
                for fd in (entry / "fd").iterdir():
                    try:
                        if os.path.realpath(os.readlink(fd)) == lock_real:
                            hit = True
                            break
                    except OSError:
                        continue                # this descriptor closed under us
        except OSError:
            continue
        if hit:
            found.append(int(entry.name))
    return sorted(found)


def clear_stale_index_lock(worktree, *, wait_s=10, proc=Path("/proc"), clock=time) -> dict | None:
    """Remove `worktree`'s `index.lock` when no live process holds it open or works in the
    worktree. Returns None when there is no lock (at any check), else
    `{"path", "removed", "reason", "holders"}`: removed, or kept with a `reason` of
    "unverifiable" (no /proc), "held" (still held after `wait_s`) or "error: <e>". Every
    0.5 s the lock is stat'ed and the holders re-read; nothing from an earlier look is trusted."""
    lock = index_lock_path(worktree)
    start = clock.monotonic()
    while True:
        if not os.path.lexists(lock):
            return None
        holders = lock_holders(lock, worktree, proc=proc)
        out = {"path": str(lock), "removed": False, "reason": None, "holders": holders}
        if holders is None:
            out["reason"] = "unverifiable"
            return out
        if not holders:
            try:
                lock.unlink()
            except FileNotFoundError:
                return None
            except OSError as e:
                out["reason"] = f"error: {e}"
                return out
            out["removed"] = True
            return out
        if clock.monotonic() - start >= wait_s:
            out["reason"] = "held"
            return out
        clock.sleep(_LOCK_POLL_S)


def commit_tracked(worktree, message, env=None) -> str | None:
    """`add -u` (tracked changes; paths already staged stay staged, new files among them) then
    commit; None when nothing is staged. Unlike `commit_all` it never picks up untracked
    residue such as `.orig` backups (SPEC-0252)."""
    git(worktree, "add", "-u", env=env)
    if git(worktree, "diff", "--cached", "--quiet", check=False, env=env).returncode == 0:
        return None
    git(worktree, "commit", "-q", "-m", message, env=env)
    return rev_parse(worktree)


# ---- history rewriting / integration ------------------------------------------------------

_REGEN_MAX_STEPS = 50


def _conflicted(worktree) -> tuple[str, ...]:
    return tuple(sorted(
        ln.strip() for ln in
        git(worktree, "diff", "--name-only", "--diff-filter=U", check=False).stdout.splitlines()
        if ln.strip()))


def run_regenerate(worktree, cmd) -> None:
    """Run one `merge.regenerate` command (`sh -c`) in `worktree` (SPEC-0191); `GitError` with
    the output tail when it exits non-zero or cannot run (SPEC-0255 shares it with close)."""
    res = _run(["sh", "-c", cmd], cwd=str(worktree), check=False, timeout=_DEFAULT_TIMEOUT)
    if res.returncode != 0:
        raise GitError(["sh", "-c", cmd], res.returncode,
                       _tail((res.stdout or "") + (res.stderr or "")))


def rebase(worktree, onto, *, regenerate=None) -> RebaseResult:
    """`git rebase <onto>`; on conflict collect the unmerged paths, abort, and verify the
    worktree is back at its pre-rebase HEAD.

    `regenerate` maps repo-relative path -> shell command (SPEC-0191). When every conflicted
    path of a step is declared there, each is checked out from one side, regenerated by its
    command in the worktree, staged, and the rebase continues (bounded). Any other conflict,
    or a failing command, aborts exactly as without it."""
    regenerate = dict(regenerate or {})
    before = rev_parse(worktree)
    r = git(worktree, "rebase", onto, check=False)
    regenerated: list[str] = []
    steps = 0
    while r.returncode != 0:
        conflicts = _conflicted(worktree)
        ok = bool(conflicts) and all(c in regenerate for c in conflicts) \
            and steps < _REGEN_MAX_STEPS
        if ok:
            steps += 1
            try:
                for path in conflicts:
                    git(worktree, "checkout", "--theirs", "--", path)
                    run_regenerate(worktree, regenerate[path])
                    git(worktree, "add", "--", path)
            except GitError:
                ok = False
            else:
                regenerated.extend(p for p in conflicts if p not in regenerated)
                r = git(worktree, "rebase", "--continue", check=False,
                        env={"GIT_EDITOR": "true"})
                continue
        git(worktree, "rebase", "--abort", check=False)
        after = rev_parse(worktree)
        if after != before:
            raise GitError(["git", "rebase", "--abort"], 1,
                           f"worktree HEAD {after} differs from pre-rebase {before}")
        if not conflicts:
            raise GitError(["git", "rebase", onto], r.returncode, _tail(r.stdout + r.stderr))
        return RebaseResult(False, conflicts, after)
    return RebaseResult(True, (), rev_parse(worktree), tuple(regenerated))


# ---- rebase-conflict resolver support (SPEC-0221) -------------------------------------------------

def merge_base(repo, a, b) -> str:
    return git(repo, "merge-base", a, b).stdout.strip()


def _git_path_exists(worktree, names) -> bool:
    for name in names:
        path = gitrefs.marker(worktree, name)
        if path is gitrefs.UNKNOWN:
            r = git(worktree, "rev-parse", "--git-path", name, check=False)
            path = Path((r.stdout or "").strip())
            if r.returncode != 0 or not path.name:
                continue
            if not path.is_absolute():
                path = Path(worktree) / path
        if path.exists():
            return True
    return False


def rebase_in_progress(worktree) -> bool:
    return _git_path_exists(worktree, ("rebase-merge", "rebase-apply"))


def sequencer_in_progress(worktree) -> bool:
    """A cherry-pick, merge, revert or multi-commit sequence is under way (SPEC-0252)."""
    return _git_path_exists(worktree, ("CHERRY_PICK_HEAD", "MERGE_HEAD", "REVERT_HEAD",
                                       "sequencer"))


def bisect_in_progress(worktree) -> bool:
    return _git_path_exists(worktree, ("BISECT_LOG", "BISECT_START"))


def operations_in_progress(worktree) -> list[str]:
    """The unfinished git operations of `worktree`, by name (SPEC-0768)."""
    out = ["rebase"] if rebase_in_progress(worktree) else []
    if sequencer_in_progress(worktree):
        out += [name for marker, name in (("MERGE_HEAD", "merge"),
                                          ("CHERRY_PICK_HEAD", "cherry-pick"),
                                          ("REVERT_HEAD", "revert"), ("sequencer", "sequence"))
                if _git_path_exists(worktree, (marker,))]
    if bisect_in_progress(worktree):
        out.append("bisect")
    return out


def head_ref(worktree) -> str | None:
    """Full ref HEAD is attached to (`refs/heads/x`), or None when detached."""
    found = gitrefs.head_ref(worktree)
    if found is not gitrefs.UNKNOWN:
        return found
    r = git(worktree, "symbolic-ref", "-q", "HEAD", check=False)
    return r.stdout.strip() or None if r.returncode == 0 else None


def restore_branch(worktree, branch, pre_head) -> None:
    """Put the campaign branch back, checked out, at `pre_head` with a clean tree and no
    rebase in progress. Only the campaign branch ref moves; raises `GitError` when the end
    state cannot be reached."""
    if rebase_in_progress(worktree):
        git(worktree, "rebase", "--abort", check=False)
    ref = f"refs/heads/{branch}"
    if head_ref(worktree) != ref:
        git(worktree, "checkout", "-f", branch)
    if ref_sha(worktree, ref) != pre_head or status_porcelain(worktree, untracked=False):
        git(worktree, "reset", "--hard", pre_head)
    clean_untracked(worktree)
    if rebase_in_progress(worktree) or head_ref(worktree) != ref \
            or rev_parse(worktree) != pre_head or status_porcelain(worktree, untracked=False):
        raise GitError(["git", "restore", branch], 1,
                       f"cannot restore {branch} to {pre_head}: "
                       f"HEAD {rev_parse(worktree)}, ref {head_ref(worktree)}")


def clean_untracked(worktree) -> None:
    """Remove untracked, non-ignored leftovers (`.orig` backups, scratch files) so the close
    snapshot cannot commit a resolver's residue onto the campaign branch."""
    git(worktree, "clean", "-fdq")


def save_untracked(worktree, store_dir) -> None:
    """SPEC-0775: copy the untracked, non-ignored files of `worktree` into a new numbered batch
    under `store_dir`, ahead of a `clean_untracked`. An earlier batch is never overwritten."""
    listed = git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    # a nested repository is listed as `dir/`; `git clean -fd` leaves it alone
    paths = [p for p in listed.split("\0") if p and not p.endswith("/")]
    if not paths:
        return
    store_dir = Path(store_dir)
    store_dir.mkdir(parents=True, exist_ok=True)
    taken = [int(d.name) for d in store_dir.iterdir() if d.name.isdigit()]
    batch = store_dir / str(max(taken, default=0) + 1)
    for rel in paths:
        dest = batch / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(worktree) / rel, dest, follow_symlinks=False)


def _same_entry(a: Path, b: Path) -> bool:
    if a.is_symlink() or b.is_symlink():
        return a.is_symlink() and b.is_symlink() and os.readlink(a) == os.readlink(b)
    return a.is_file() and b.is_file() and a.read_bytes() == b.read_bytes()


def put_back_untracked(store_dir, worktree) -> list[str]:
    """SPEC-0775: move what `save_untracked` kept back into `worktree`, newest batch first.
    Nothing there is overwritten: a saved file whose path now holds something else stays in the
    store, and its stored path is returned."""
    store_dir, worktree = Path(store_dir), Path(worktree)
    if not store_dir.is_dir():
        return []
    kept: list[str] = []
    batches = sorted((d for d in store_dir.iterdir() if d.name.isdigit()),
                     key=lambda d: int(d.name), reverse=True)
    for batch in batches:
        for root, dirs, files in os.walk(batch):
            links = [d for d in dirs if (Path(root) / d).is_symlink()]
            for name in [*files, *links]:
                src = Path(root) / name
                rel = src.relative_to(batch)
                target = worktree / rel
                blocked = any(os.path.lexists(worktree / p) and
                              ((worktree / p).is_symlink() or not (worktree / p).is_dir())
                              for p in rel.parents if p != Path("."))
                if not blocked and not os.path.lexists(target):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(src, target)
                elif not blocked and _same_entry(src, target):
                    src.unlink()
                else:
                    kept.append(str(src))
    for root, _dirs, _files in os.walk(store_dir, topdown=False):
        if not os.listdir(root):
            os.rmdir(root)
    return sorted(kept)


_RANGE_DIFF_RE = re.compile(
    r"^\s*(?:-|\d+):\s+([0-9a-f]+|-+)\s+([=!<>])\s+(?:-|\d+):\s+([0-9a-f]+|-+)")


@dataclass
class ResolutionCheck:
    """Outcome of `verify_resolution`: `failed` names the first failed check (None = verified);
    `extra` are new commits that pair with no old one, `absorbed` old campaign commits whose
    change `HEAD` already holds; each is `{"sha": <full sha>, "subject": ...}`. `superseded`
    (SPEC-0259) are old campaign commits the resolver declared dropped, each with its `reason`."""
    failed: str | None = None
    extra: list = field(default_factory=list)
    absorbed: list = field(default_factory=list)
    superseded: list = field(default_factory=list)


def _commit_patch(worktree, commit) -> bytes:
    """`commit`'s binary diff against its first parent, from plumbing with every output-shaping
    option pinned so user or repo diff config (`diff.noprefix`, colour, external diff, textconv)
    cannot change what `git apply` is fed. Bytes, so CRLF and non-UTF-8 content survive."""
    return git(worktree, "diff-tree", "-p", "--binary", "--full-index", "--no-color",
               "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
               f"{commit}^", commit, binary=True).stdout


def _apply_check(worktree, tree, diff, reverse) -> bool:
    from .tmp_space import made_folder      # lazy: spec_lint loads gitops without orgparse
    with made_folder("git") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(worktree, "read-tree", tree, env=env)
        args = ["-c", "apply.whitespace=nowarn", "apply", "--cached", "--check"] \
            + (["--reverse"] if reverse else [])
        return git(worktree, *args, check=False, env=env, input=diff,
                   binary=True).returncode == 0


def _patch_applies(worktree, commit, tree, reverse) -> bool:
    """Whether `commit`'s binary diff against its first parent applies (or, with `reverse`,
    reverse-applies) to `tree`, checked in a temporary index so the worktree and the real
    index are never touched. An empty diff applies. A patch that does not even apply to the
    commit's own parent is unusable, not a "no": that raises `GitError` (fail closed)."""
    diff = _commit_patch(worktree, commit)
    if not diff:
        return True
    if _apply_check(worktree, tree, diff, reverse):
        return True
    if not _apply_check(worktree, f"{commit}^", diff, reverse=False):
        raise GitError(["git", "apply", "--check"], 1,
                       f"the patch of {commit[:10]} does not apply to its own parent")
    return False


def _removed_by_target(worktree, commit, item, merge) -> bool:
    """Whether the side `merge` brought in (its second parent) removed the line of `item` too:
    it holds no more copies than `commit` left, and fewer than the merge base did."""
    ours, theirs = commit_parents(worktree, merge)
    base = git(worktree, "merge-base", ours, theirs).stdout.strip()

    def copies(tree):
        return _TreeView(worktree, commit, tree).counts(item.path)[item.line]

    return copies(theirs) <= item.m and copies(theirs) < copies(base)


def _already_undone(worktree, commit, pre_head, merges, generated=()) -> bool:
    """Whether the branch had undone `commit` by `pre_head` (SPEC-0774), so that undoing it again
    after the rebase loses nothing: its patch forward-applies there and does not reverse-apply,
    or the later merges of `merges` (`(sha, own-change items)`) undid all of it, as a conflict
    resolved to the other side does. All of it means every copy of every line it added was
    discarded, and every copy of a line it removed was restored or, for a commit that also adds
    lines, removed by the merged side too. A commit that only removes lines needs them restored.
    `generated` paths do not count."""
    if _patch_applies(worktree, commit, pre_head, reverse=True):
        return False
    own = [i for i in _own_items(worktree, commit, f"{commit}^^{{tree}}")
           if i.path not in generated]
    view = _TreeView(worktree, commit, pre_head)
    # `git apply` does not check a file's old mode, so a mode change still held is asked here
    if any(i.kind == "mode" and (view.entry(i.path) or ("",))[0] == i.entry[0] for i in own):
        return False
    if _patch_applies(worktree, commit, pre_head, reverse=False):
        return True
    if any(i.kind not in ("+", "-") for i in own):
        return False
    later = [(sha, items) for sha, items in merges if is_ancestor(worktree, commit, sha)]
    undone: Counter = Counter()         # (path, line, kind) -> copies the later merges changed
    for _sha, items in later:
        for i in items:
            if i.kind in ("+", "-"):
                undone[i.path, i.line, i.kind] += abs(i.m - i.a)
    added = [i for i in own if i.kind == "+"]
    kept_removed = [i for i in own if i.kind == "-" and undone[i.path, i.line, "+"] < i.a - i.m]
    if not added:
        return bool(own) and not kept_removed
    if any(undone[i.path, i.line, "-"] < i.m - i.a for i in added):
        return False
    return all(any(_removed_by_target(worktree, commit, i, sha) for sha, _items in later)
               for i in kept_removed)


def _is_empty(worktree, commit) -> bool:
    return git(worktree, "rev-parse", f"{commit}^{{tree}}").stdout \
        == git(worktree, "rev-parse", f"{commit}^^{{tree}}").stdout


def _commit_entry(worktree, sha) -> dict:
    raw = git(worktree, "log", "-1", "--format=%s", sha, binary=True).stdout
    return {"sha": sha, "subject": raw.decode("utf-8", "replace").strip()}


def commit_files(worktree, shas) -> list:
    """Sorted paths the commits `shas` touch (SPEC-0259: the files of a dropped commit). For a
    two-parent merge, the paths where its tree differs from the automatic merge (SPEC-0774); for
    an octopus merge, the paths that differ from its first parent."""
    paths: set = set()
    for sha in shas:
        parents = commit_parents(worktree, sha)
        if len(parents) == 2:
            trees = [auto_merge_tree(worktree, sha), f"{sha}^{{tree}}"]
        elif parents[2:]:
            trees = [parents[0], sha]
        else:
            trees = ["--root", sha]
        out = git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z",
                  "--no-renames", *trees, binary=True).stdout
        paths.update(p.decode("utf-8", "replace") for p in out.split(b"\0") if p)
    return sorted(paths)


# ---- a merge commit's own change (SPEC-0774) ----------------------------------------------

_GITLINK = "160000"


@dataclass(frozen=True)
class OwnItem:
    """One piece of a merge commit's own change. `kind` is `+` or `-` (a line the merge holds
    more or fewer times than the automatic tree: `a` times there, `m` times in the merge), or the
    entry kinds `binary`, `deleted`, `mode` and `added` (an empty file). `entry` is the merge's
    `(mode, oid)` of the path, None for a deletion."""
    path: str
    kind: str
    entry: tuple | None
    line: bytes = b""
    a: int = 0
    m: int = 0


@dataclass
class OwnChange:
    """`tree` is the automatic merge of the two parents, `items` what the branch still carried."""
    tree: str
    items: list = field(default_factory=list)


def commit_parents(worktree, commit) -> list[str]:
    return git(worktree, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]


def auto_merge_tree(worktree, merge) -> str:
    """The tree git's automatic merge of the two parents of `merge` writes, conflict markers and
    all (what `git show --remerge-diff` computes). Exit 1 means conflicts; anything else but 0
    raises `GitError` (fail closed)."""
    cmd = ("-c", "merge.conflictStyle=merge", "merge-tree", "--write-tree",
           *commit_parents(worktree, merge))
    r = git(worktree, *cmd, check=False)
    lines = r.stdout.splitlines()
    if r.returncode not in (0, 1) or not lines:
        raise GitError(["git", *cmd], r.returncode, _tail(r.stderr or r.stdout))
    return lines[0].strip()


def _nul_fields(worktree, *args) -> list[str]:
    out = git(worktree, *args, binary=True).stdout
    return [os.fsdecode(f) for f in out.split(b"\0") if f]


class _TreeView:
    """Lookups of the paths of `merge` in another tree, following files renamed since."""

    def __init__(self, worktree, merge, tree):
        self.worktree = worktree
        self.entries: dict = {}             # path -> (mode, oid)
        for rec in _nul_fields(worktree, "ls-tree", "-r", "-z", "--full-tree", tree):
            meta, path = rec.split("\t", 1)
            mode, _type, oid = meta.split()
            self.entries[path] = (mode, oid)
        self.renames: dict = {}
        fields = iter(_nul_fields(worktree, "diff-tree", "-r", "-z", "-M", "--name-status",
                                  f"{merge}^{{tree}}", f"{tree}^{{tree}}"))
        for status in fields:
            path = next(fields)
            if status.startswith("R"):
                self.renames[path] = next(fields)
        self._counts: dict = {}

    def entry(self, path):
        return self.entries.get(self.renames.get(path, path))

    def counts(self, path) -> Counter:
        entry = self.entry(path)
        if entry is None or entry[0] == _GITLINK:
            return Counter()
        if entry[1] not in self._counts:
            self._counts[entry[1]] = _line_counts(self.worktree, entry[1])
        return self._counts[entry[1]]


def _line_counts(worktree, oid) -> Counter:
    lines = git(worktree, "cat-file", "blob", oid, binary=True).stdout.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    return Counter(lines)


def _countable(line: bytes, parents) -> bool:
    """False for a conflict marker line `merge-tree` wrote and for a line without a letter or
    digit: neither says anything a merge commit has to keep."""
    text = line.decode("utf-8", "replace").rstrip("\r")
    if text == "=======":
        return False
    if text[:8] in ("<<<<<<< ", ">>>>>>> ") and \
            any(text[8:] == p or text[8:].startswith(p + ":") for p in parents):
        return False
    return any(ch.isalnum() for ch in text)


def _own_items(worktree, merge, tree) -> list:
    """Every `OwnItem` of the difference between the automatic `tree` and `merge`'s tree."""
    raw = _nul_fields(worktree, "diff-tree", "-r", "-z", "--no-renames", "--full-index",
                      tree, f"{merge}^{{tree}}")
    if not raw:
        return []
    binary = set()
    for rec in _nul_fields(worktree, "diff-tree", "-r", "-z", "--numstat", "--no-renames",
                           "--no-ext-diff", "--no-textconv", tree, f"{merge}^{{tree}}"):
        added, _deleted, path = rec.split("\t", 2)
        if added == "-":
            binary.add(path)
    parents = commit_parents(worktree, merge)
    items = []
    for meta, path in zip(raw[0::2], raw[1::2]):
        old_mode, new_mode, old_oid, new_oid, status = meta.lstrip(":").split()
        if status == "D":
            items.append(OwnItem(path, "deleted", None))
            continue
        entry = (new_mode, new_oid)
        if status != "A" and old_mode != new_mode:
            items.append(OwnItem(path, "mode", entry))
        if status != "A" and old_oid == new_oid:
            continue
        if path in binary or new_mode == _GITLINK or (status != "A" and old_mode == _GITLINK):
            items.append(OwnItem(path, "binary", entry))
            continue
        before = Counter() if status == "A" else _line_counts(worktree, old_oid)
        after = _line_counts(worktree, new_oid)
        if status == "A" and not after:
            items.append(OwnItem(path, "added", entry))
        for line in dict.fromkeys([*after, *before]):
            a, m = before[line], after[line]
            if a != m and _countable(line, parents):
                items.append(OwnItem(path, "+" if m > a else "-", entry, line, a, m))
    return items


def _item_holds(view, item, bound) -> bool:
    """Whether the tree of `view` holds `item`; `bound` is the least (`+`) or most (`-`) number
    of times its line may occur there."""
    entry = view.entry(item.path)
    if entry == item.entry:
        return True
    if item.kind == "+":
        return view.counts(item.path)[item.line] >= bound
    if item.kind == "-":
        return view.counts(item.path)[item.line] <= bound
    if item.kind == "mode":
        return entry is not None and entry[0] == item.entry[0]
    if item.kind == "added":
        return entry is not None
    return False            # `binary` and `deleted` hold only as the same (or absent) entry


def merge_own_change(worktree, merge, pre_head, generated=()) -> OwnChange:
    """The own change of the two-parent commit `merge` (SPEC-0774): what its tree changed from
    the automatic merge of its parents, cut to the part `pre_head` still carried. Something the
    branch rewrote afterwards is left out: that commit is checked in its own right. So are the
    `generated` paths (the project's `merge.regenerate`): their content is rebuilt after the
    rebase, so a merge's version of it cannot and need not be reproduced."""
    tree = auto_merge_tree(worktree, merge)
    items = [i for i in _own_items(worktree, merge, tree) if i.path not in generated]
    if items:
        view = _TreeView(worktree, merge, pre_head)
        items = [i for i in items if _item_holds(view, i, i.m)]
    return OwnChange(tree, items)


def _lost_items(worktree, merge, items, target_sha) -> list:
    """The `items` of `merge` that `HEAD` does not hold. The merge's version sits on the old
    base, so a line's count is judged against the rebase target's: a copy the target removed or
    added elsewhere in the file does not reject a correct port."""
    if not items:
        return []
    head = _TreeView(worktree, merge, rev_parse(worktree))
    target = _TreeView(worktree, merge, target_sha)
    lost = []
    for i in items:
        bound = i.m
        if i.kind in "+-" and head.entry(i.path) != i.entry:
            t = target.counts(i.path)[i.line]
            bound = min(i.m, t + (i.m - i.a)) if i.kind == "+" else max(i.m, t - (i.a - i.m))
        if not _item_holds(head, i, bound):
            lost.append(i)
    return lost


_LOST_MAX_FILES = 10
_LOST_MAX_LINES = 3
_LOST_LINE_MAX_CHARS = 80


def _shown(text) -> str:
    raw = text if isinstance(text, bytes) else os.fsencode(text)
    return raw.decode("utf-8", "replace")


def _describe_lost(lost) -> str:
    """`<path>: <+|-><line>; …`: every file up to 10 and then a count, at most 3 lines quoted."""
    by_path: dict = {}
    for i in lost:
        by_path.setdefault(i.path, []).append(i)
    parts, quoted = [], 0
    for path, items in list(by_path.items())[:_LOST_MAX_FILES]:
        lines = [i for i in items if i.kind in "+-"]
        if not lines:
            parts.append(f"{_shown(path)} (file content, mode or deletion)")
            continue
        take = lines[:1] if quoted < _LOST_MAX_LINES else []
        quoted += len(take)
        parts.append(f"{_shown(path)}: " + ", ".join(
            i.kind + _shown(i.line)[:_LOST_LINE_MAX_CHARS] for i in take) if take
            else _shown(path))
    if len(by_path) > _LOST_MAX_FILES:
        parts.append(f"{len(by_path) - _LOST_MAX_FILES} more file(s)")
    return "; ".join(parts)


def verify_resolution(worktree, branch, target_sha, fork, pre_head,
                      declared_dropped=(), generated=()) -> ResolutionCheck:
    """Runner-side check of a resolver's work (SPEC-0221, SPEC-0252): `failed` names the first
    failed check, None when the branch is attached, rebased onto `target_sha`, still accounts
    for every campaign commit and is tracked-clean. A campaign commit is accounted for when
    range-diff pairs it, `git cherry` finds it in the target, it was empty, or its change
    reverse-applies to `HEAD` (absorbed). A merge commit (SPEC-0774) is accounted for when `HEAD`
    holds its own change (`merge_own_change`), which is none for a plain merge of the target. New
    unpaired commits are allowed (`extra`) unless one reverts a campaign commit the branch had
    not already undone at `pre_head`. SPEC-0259: `declared_dropped` is `(sha, reason)` pairs the resolver
    declared superseded; a commit nothing else accounts for is accepted on that declaration
    (`superseded`), an undeclared one still fails. `generated` are the project's regenerated
    paths, which a merge's own change does not cover."""
    def fail(why):
        return ResolutionCheck(failed=why)

    generated = frozenset(posixpath.normpath(p) for p in generated)

    if head_ref(worktree) != f"refs/heads/{branch}":
        return fail("HEAD is not attached to the campaign branch")
    if rebase_in_progress(worktree):
        return fail("a rebase is still in progress")
    if git(worktree, "ls-files", "-u").stdout.strip():
        return fail("unmerged paths remain")
    if git(worktree, "merge-base", "--is-ancestor", target_sha, "HEAD", check=False).returncode:
        return fail("the rebase target is not an ancestor of HEAD")
    old_commits = git(worktree, "rev-list", "--reverse", f"{fork}..{pre_head}").stdout.split()
    new_commits = git(worktree, "rev-list", f"{target_sha}..HEAD").stdout.split()
    out = ""
    if old_commits and new_commits:             # range-diff refuses an empty range
        # `-s`: only the pair headers matter; the diff-of-diffs body holds raw file content
        raw = git(worktree, "range-diff", "-s", "--no-color", "--creation-factor=95",
                  f"{fork}..{pre_head}", f"{target_sha}..HEAD", binary=True).stdout
        out = raw.decode("utf-8", "replace")
    paired: dict = {}                   # old sha -> the new commit range-diff pairs it with
    for line in out.splitlines():
        m = _RANGE_DIFF_RE.match(line)
        if not m:
            continue
        old, mark, new = m.groups()
        if mark in "=!":
            paired[rev_parse(worktree, old)] = rev_parse(worktree, new)
    # the `>` lines of range-diff, by full sha: new commits nothing pairs with
    added = [n for n in reversed(new_commits) if n not in paired.values()]
    cherry_gone = {ln.split()[1] for ln in
                   git(worktree, "cherry", target_sha, pre_head).stdout.splitlines()
                   if ln.startswith("-") and len(ln.split()) > 1}
    declared: dict = {}                 # full sha of an old campaign commit -> declared reason
    for sha, reason in declared_dropped:
        r = git(worktree, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False)
        full = r.stdout.strip() if r.returncode == 0 else None
        if full in old_commits:
            declared.setdefault(full, reason)
    absorbed, superseded = [], []
    guarded = []                        # (old campaign sha, commit whose patch to guard)
    merges = []                         # (two-parent merge sha, its own-change items)
    for c in old_commits:
        parents = commit_parents(worktree, c)
        if len(parents) > 1:            # a rebase never replays a merge commit (SPEC-0774)
            if len(parents) == 2:
                items = merge_own_change(worktree, c, pre_head, generated).items
                merges.append((c, items))
                lost = _lost_items(worktree, c, items, target_sha)
                if not lost:
                    absorbed.append(_commit_entry(worktree, c))
                    continue
            if c in declared:
                superseded.append({**_commit_entry(worktree, c), "reason": declared[c]})
                continue
            subject = _commit_entry(worktree, c)["subject"]
            if len(parents) > 2:
                return fail(f"merge commit {c[:10]} ({subject}) has {len(parents)} parents and "
                            "cannot be checked")
            return fail(f"merge commit {c[:10]} ({subject}) made changes of its own that are "
                        f"missing after the resolution: {_describe_lost(lost)}")
        empty = _is_empty(worktree, c)
        if c in paired:
            # a resolution may have rewritten the patch (`!`): guard the new one, which is
            # what the branch carries
            if not empty and not _is_empty(worktree, paired[c]):
                guarded.append((c, paired[c]))
            continue
        if not empty:
            guarded.append((c, c))
        if c in cherry_gone or empty or _patch_applies(worktree, c, "HEAD", reverse=True):
            absorbed.append(_commit_entry(worktree, c))
            continue
        if c in declared:
            guarded.pop()               # non-empty, so just guarded; a dropped commit is not expected
            superseded.append({**_commit_entry(worktree, c), "reason": declared[c]})
            continue
        subject = _commit_entry(worktree, c)["subject"]
        return fail(f"campaign commit {c[:10]} ({subject}) is missing after the resolution")
    extra = []
    for e in added:
        for c, patch in guarded:
            if _patch_applies(worktree, patch, f"{e}^", reverse=True) \
                    and _patch_applies(worktree, patch, e, reverse=False) \
                    and not _already_undone(worktree, c, pre_head, merges, generated):
                return fail(f"extra commit {e[:10]} ({_commit_entry(worktree, e)['subject']}) "
                            f"reverts campaign commit {c[:10]}")
        extra.append(_commit_entry(worktree, e))
    if status_porcelain(worktree, untracked=False):
        return fail("the worktree is dirty")
    return ResolutionCheck(None, extra, absorbed, superseded)


def ff_merge(repo, branch) -> str:
    """`git merge --ff-only <branch>` in `repo`; returns the new HEAD sha."""
    git(repo, "merge", "--ff-only", branch)
    return rev_parse(repo)


def gh_pr_create(worktree, *, base, head, title, body_file, draft=False, labels=(),
                 timeout_s=_NETWORK_TIMEOUT) -> str:
    """`gh pr create …` with cwd=worktree; returns the PR URL (last line of stdout)."""
    exe = shutil.which("gh")
    if not exe:
        raise GitError(["gh", "pr", "create"], -1, "gh not found on PATH")
    cmd = [exe, "pr", "create", "--base", base, "--head", head, "--title", title,
           "--body-file", str(body_file)]
    if draft:
        cmd.append("--draft")
    for label in labels:
        cmd += ["--label", label]
    r = _run(cmd, cwd=str(worktree), timeout=timeout_s)
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    if not lines:
        raise GitError(cmd, 0, "gh printed no URL")
    return lines[-1]


def gh_pr_view(url, *, timeout_s=30) -> dict:
    """`gh pr view <url> --json state,mergedAt,mergeCommit` (SPEC-0283); returns
    `{"state": "OPEN"|"MERGED"|"CLOSED", "merged_at", "merge_sha"}`. A short timeout, not
    `_NETWORK_TIMEOUT`: this is a status lookup run from the follower. Raises `GitError` when
    `gh` is missing, fails, times out or prints invalid JSON."""
    exe = shutil.which("gh")
    if not exe:
        raise GitError(["gh", "pr", "view"], -1, "gh not found on PATH")
    cmd = [exe, "pr", "view", str(url), "--json", "state,mergedAt,mergeCommit"]
    r = _run(cmd, timeout=timeout_s)
    try:
        data = json.loads(r.stdout)
        state = str(data["state"]).upper()
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise GitError(cmd, 0, f"gh printed invalid JSON: {_tail(r.stdout, 3)}") from e
    commit = data.get("mergeCommit")
    return {"state": state, "merged_at": data.get("mergedAt") or None,
            "merge_sha": (commit.get("oid") if isinstance(commit, dict) else None) or None}
