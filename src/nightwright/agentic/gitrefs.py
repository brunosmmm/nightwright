"""Answer the cheap git questions from the repository's files: the commit of `HEAD` or of a local
branch and where an operation marker would be (SPEC-0985), the branch `HEAD` is on, the local and
remote-tracking refs and the worktrees (SPEC-0987).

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
_REF_ROOTS = ("refs/heads", "refs/remotes")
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


def _head_name(gitdir, common) -> str | None:
    """The full ref `HEAD` names, or None when detached. An unborn branch keeps its name."""
    path = gitdir / "HEAD"
    data = None if path.is_symlink() else _read(path)
    if data is None:
        raise _Ask
    if not data.startswith(b"ref:"):
        _oid(data)
        return None
    prefix = b"ref: " + _HEADS.encode()
    if not data.startswith(prefix):
        raise _Ask
    name = os.fsdecode(data[len(prefix):].rstrip())
    name.encode()                                    # not UTF-8: a ValueError
    _branch(common, name)                            # raises when the branch is symbolic
    return _HEADS + name


def _loose(common, folder: str, found: dict) -> None:
    """Add the loose refs under `folder` to `found`: name -> id, None for a symbolic `…/HEAD`."""
    path = common / folder
    if path.is_symlink():
        raise _Ask
    try:
        with os.scandir(path) as it:
            entries = list(it)
    except FileNotFoundError:
        return
    for entry in entries:
        name = f"{folder}/{entry.name}"
        if entry.is_symlink():
            raise _Ask
        if entry.is_dir():
            _loose(common, name, found)
            continue
        if entry.name.endswith(".lock"):
            continue
        _check_name(name)
        name.encode()
        data = _read(common / name)
        if data is None:                             # packed or deleted just now
            continue
        if not data.startswith(b"ref:"):
            found[name] = _oid(data)
        elif name.endswith("/HEAD"):
            found[name] = None
        else:
            raise _Ask


def _refs(common) -> list[tuple[str, str]]:
    if (common / "refs").is_symlink():
        raise _Ask
    loose: dict = {}
    for folder in _REF_ROOTS:
        _loose(common, folder, loose)
    found = {}
    for line in _packed(common).split(b"\n"):        # read after the loose files, as `_branch`
        if not line or line.startswith((b"#", b"^")):
            continue
        oid, _, raw = line.partition(b" ")
        name = raw.decode()
        _check_name(name)
        if name.startswith(tuple(f"{r}/" for r in _REF_ROOTS)):
            found[name] = _oid(oid)
    found.update(loose)
    return sorted((n, i) for n, i in found.items() if i is not None)   # code points = bytes


def _check_config(common) -> None:
    """Decline a configuration that can change what `git worktree list` says."""
    if os.path.lexists(common / "config.worktree"):
        raise _Ask
    section = ""
    for line in (_read(common / "config") or b"").decode().lower().splitlines():
        line = line.strip()
        if line.endswith("\\") or "[include" in line:
            raise _Ask
        if line.startswith("["):
            section, _, line = line[1:].partition("]")
            line = line.strip()
        if section.split()[:1] != ["core"]:
            continue
        key, eq, value = line.partition("=")
        key = key.strip()
        if key == "worktree" or (key == "bare" and not (
                eq and re.split("[#;]", value)[0].strip() in ("false", "no", "off", "0"))):
            raise _Ask


def _checkout(path: Path, gitdir, common) -> dict:
    """One entry of `git worktree list`, its `HEAD` read from `gitdir`."""
    name = _head_name(gitdir, common)
    branch = None if name is None else name[len(_HEADS):]
    head = _oid(_read(gitdir / "HEAD") or b"") if branch is None else _branch(common, branch)
    if head is None:                                 # unborn
        raise _Ask
    return {"path": path.resolve(), "head": head, "branch": branch, "bare": False,
            "detached": branch is None, "locked": False, "prunable": False}


def _worktrees(common) -> list[dict]:
    common = Path(os.path.realpath(common))
    if common.name != ".git":
        raise _Ask
    _check_config(common)
    out = [_checkout(common.parent, common, common)]
    try:
        entries = list((common / "worktrees").iterdir())
    except FileNotFoundError:
        entries = []
    linked = []
    for entry in entries:
        data = None if (entry / "gitdir").is_symlink() else _read(entry / "gitdir")
        if data is None:
            raise _Ask
        target = os.fsdecode(data.rstrip())
        target.encode()
        if not target.endswith("/.git"):
            raise _Ask
        if not os.path.isabs(target):
            target = os.path.normpath(os.path.join(entry, target))
        path = target[:-len("/.git")]
        found = _checkout(Path(path), entry, common)
        found["locked"] = os.path.lexists(entry / "locked")
        found["prunable"] = not found["locked"] and not os.path.lexists(target)
        linked.append((os.fsencode(path), found))
    return out + [found for _, found in sorted(linked, key=lambda pair: pair[0])]


def head_ref(repo):
    """What `git symbolic-ref -q HEAD` prints, None when detached, or `UNKNOWN`."""
    try:
        return _head_name(*_dirs(repo))
    except _UNSURE:
        return UNKNOWN


def short_branch(repo):
    """What `git symbolic-ref --short -q HEAD` prints, None when detached, or `UNKNOWN`."""
    try:
        gitdir, common = _dirs(repo)
        full = _head_name(gitdir, common)
        if full is None:
            return None
        name = full[len(_HEADS):]
        # beside any of these git prints a longer name
        if _any_ref(gitdir, common, [name, f"refs/{name}", f"refs/tags/{name}",
                                     f"refs/remotes/{name}", f"refs/remotes/{name}/HEAD"]):
            return UNKNOWN
        return name
    except _UNSURE:
        return UNKNOWN


def refs(repo):
    """`[(refname, id)]` of `refs/heads/` and `refs/remotes/` in the order of `for-each-ref`,
    symbolic `…/HEAD` refs left out, or `UNKNOWN`."""
    try:
        return _refs(_dirs(repo)[1])
    except _UNSURE:
        return UNKNOWN


def worktrees(repo):
    """The dicts of `gitops.worktree_list`, the main checkout first, or `UNKNOWN`."""
    try:
        return _worktrees(_dirs(repo)[1])
    except _UNSURE:
        return UNKNOWN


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
