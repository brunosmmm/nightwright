"""Answer the cheap `git rev-parse` questions from the repository's files (SPEC-0985): the commit
of `HEAD` or of a local branch, and where an operation marker would be.

It starts no process, caches nothing and imports nothing from nightwright. It answers only what it
can answer exactly as git would; `UNKNOWN` means "ask git". It does not check that the object of a
ref exists and does not apply git's repository ownership check."""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

UNKNOWN = object()

_ENV = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_NAMESPACE")
_MARKERS = frozenset(("rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "MERGE_HEAD",
                      "REVERT_HEAD", "sequencer", "BISECT_LOG", "BISECT_START"))
_HEADS = "refs/heads/"
_OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_HEX_NAME = re.compile(r"[0-9a-fA-F]{4,}")          # git could read it as a commit id
_BAD_NAME = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|/\.|\.lock/")


class _Ask(Exception):
    """The files do not settle the answer."""


_UNSURE = (_Ask, OSError, ValueError)


def _read(path) -> bytes | None:
    """The content of `path`, or None when it does not exist."""
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _is_file(path) -> bool:
    """Something other than a folder is at `path`."""
    try:
        return not stat.S_ISDIR(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _oid(data: bytes) -> str:
    data = data.rstrip()
    if not _OID.fullmatch(data):
        raise _Ask
    return data.decode("ascii")


def _check_name(name: str) -> None:
    if (not name or name == "@" or name.startswith(("-", "/", "."))
            or name.endswith(("/", ".", ".lock")) or _BAD_NAME.search(name)):
        raise _Ask


def _dirs(repo) -> tuple[Path, Path]:
    if any(var in os.environ for var in _ENV):
        raise _Ask
    dot = Path(repo) / ".git"
    if dot.is_dir():
        gitdir = dot
    else:                                            # a linked worktree
        data = _read(dot)
        if data is None or not data.startswith(b"gitdir: "):
            raise _Ask
        gitdir = Path(repo) / os.fsdecode(data[len(b"gitdir: "):].rstrip(b"\r\n"))
    data = _read(gitdir / "commondir")
    common = gitdir if data is None else gitdir / os.fsdecode(data.rstrip(b"\r\n"))
    if not (gitdir / "HEAD").is_file() or os.path.lexists(common / "reftable"):
        raise _Ask
    return gitdir, common


def _packed(common) -> bytes:
    data = _read(common / "packed-refs") or b""
    if data and not data.endswith(b"\n"):
        raise _Ask
    return data


def _branch(common, name: str) -> str | None:
    """The id of branch `name`, or None. The loose file first, then `packed-refs`: in that order a
    concurrent `git pack-refs` cannot hide the ref."""
    _check_name(name)
    ref = _HEADS + name
    path = common / ref
    if path.is_symlink():
        raise _Ask
    data = _read(path)
    if data is not None:
        return _oid(data)
    packed = _packed(common)
    end = packed.find(b" " + os.fsencode(ref) + b"\n")
    if end < 0:
        return None
    return _oid(packed[packed.rfind(b"\n", 0, end) + 1:end])


def _any_ref(gitdir, common, refs) -> bool:
    """One of `refs` exists, loose or packed."""
    if any(_is_file(folder / ref) for ref in refs for folder in (gitdir, common)):
        return True
    packed = _packed(common)
    return any(b" " + os.fsencode(ref) + b"\n" in packed for ref in refs)


def _head(gitdir, common) -> str:
    path = gitdir / "HEAD"
    data = None if path.is_symlink() else _read(path)
    if data is None:
        raise _Ask
    prefix = b"ref: " + _HEADS.encode()
    if not data.startswith(prefix):
        return _oid(data)                            # detached
    found = _branch(common, os.fsdecode(data[len(prefix):].rstrip()))
    if found is None:                                # unborn
        raise _Ask
    return found


def dirs(repo):
    """`(gitdir, commondir)` of the checkout at `repo`, or `UNKNOWN`."""
    try:
        return _dirs(repo)
    except _UNSURE:
        return UNKNOWN


def resolve(repo, ref):
    """The commit id of `ref` in `repo`; None when the ref certainly does not exist; `UNKNOWN`
    when git has to be asked. `ref` is `HEAD`, `refs/heads/<name>` or a short branch name, each
    with an optional `^{commit}`."""
    try:
        gitdir, common = _dirs(repo)
        name = str(ref).removesuffix("^{commit}")
        if name == "HEAD":
            return _head(gitdir, common)
        if name.startswith(_HEADS):
            found = _branch(common, name[len(_HEADS):])
            # without the branch git goes on to these spellings of the same words
            if found is None and _any_ref(gitdir, common, [
                    f"refs/{name}", f"refs/tags/{name}", f"refs/heads/{name}",
                    f"refs/remotes/{name}", f"refs/remotes/{name}/HEAD"]):
                return UNKNOWN
            return found
        _check_name(name)
        # a short name: git takes each of these before refs/heads/<name>
        if (name.startswith("refs/") or _HEX_NAME.fullmatch(name)
                or _any_ref(gitdir, common, [name, f"refs/{name}", f"refs/tags/{name}"])):
            return UNKNOWN
        found = _branch(common, name)
        return UNKNOWN if found is None else found
    except _UNSURE:
        return UNKNOWN


def known(repo, ref) -> str | None:
    """The commit id when the files settle it, else None: the caller then asks git."""
    found = resolve(repo, ref)
    return found if isinstance(found, str) else None


def marker(repo, name: str):
    """Where git keeps the operation marker `name` of this checkout, or `UNKNOWN`."""
    if name not in _MARKERS:
        return UNKNOWN
    found = dirs(repo)
    return UNKNOWN if found is UNKNOWN else found[0] / name
