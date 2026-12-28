"""The dependency cache of agent test jobs (SPEC-0804).

A job's first step (`step_command`) runs `restore`, and on a miss the project's install commands
and then `save`. An entry is `<NW_DEP_CACHE_DIR>/<key>/` with `manifest.json` (its mtime is the
last use) and `files/`, a copy of the installed directories. `evict` (part of `nw worker gc`)
bounds what a worker keeps.

A virtual environment names the checkout it was installed in (SPEC-0806): `save` records which of
its files do, and `restore` rewrites them in the job's copy to that job's checkout.

`restore` and `save` hold a shared flock on the repository's cache directory and never remove or
rename a file of a finished entry; only `evict` does, under the exclusive lock. The cache may only
save time: whatever goes wrong here, the install runs."""
from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote_to_bytes, urlsplit

MARK = "nw-dep-cache: "                 # the step log's status line
DIR_ENV, PY_ENV = "NW_DEP_CACHE_DIR", "NW_DEP_CACHE_PY"
MODULE = "nightwright.agentic.dep_cache"
FORMAT = 2
MISS = 10                               # `restore`'s exit code: run the install
STATE = ".nw-dep-cache.json"            # in the job's TMPDIR, from `restore` to `save`
BAD = "bad"
TMP = "tmp-"
DEFAULT_KEEP_DAYS = 14.0
DEFAULT_MAX_GB = 20.0
URL_SAFE = {"-url": "/", "-uv-url": "/!$&'()*+,;=:@[]^|"}    # pip's and uv's percent-encoding
LONGER = rb"(?![A-Za-z0-9_.\-\x80-\xff])"   # after a root: else it is a longer path
SHEBANG_MAX = 255                                  # what the kernel reads of a `#!` line


class Skip(Exception):
    """Why nothing is saved for this job."""


# ---- the step --------------------------------------------------------------------------------

def step_command(cache: dict) -> str:
    """The shell of the job's `dependencies` step. Without the worker's variables, or a helper
    that imports (a worker running older code), it is the install alone."""
    spec = base64.b64encode(json.dumps({k: cache[k] for k in ("install", "key", "toolchain",
                                                              "paths")}).encode()).decode()
    install = " && ".join(f"(\n{c}\n)" for c in cache["install"])
    py = f'"${PY_ENV}" -P'
    failed = shlex.quote(f"{MARK}installed, not saved: the cache helper failed")
    return (f"nw_install() {{\n{install}\n}}\n"
            f'if [ -n "${{{DIR_ENV}:-}}" ] && [ -n "${{{PY_ENV}:-}}" ] && '
            f"{py} -c 'import {MODULE}' >/dev/null 2>&1; then\n"
            f"  if ! {py} -m {MODULE} restore {spec}; then\n"
            f"    nw_install && {{ {py} -m {MODULE} save {spec} || echo {failed}; }}\n"
            f"  fi\n"
            f"else\n"
            f"  nw_install\n"
            f"fi")


# ---- key -------------------------------------------------------------------------------------

def _os_release() -> list:
    try:
        rel = platform.freedesktop_os_release()
    except OSError:
        return ["", ""]
    return [rel.get("ID", ""), rel.get("VERSION_ID", "")]


def compute_key(spec: dict) -> str:
    """The key of `spec` in the checkout at the current directory; `Skip` when a key file is
    missing or a toolchain command fails."""
    tools = []
    for cmd in spec["toolchain"]:
        p = subprocess.run(["/bin/sh", "-c", cmd], stdin=subprocess.DEVNULL, capture_output=True)
        if p.returncode != 0:
            raise Skip(f"toolchain command failed: {cmd}")
        tools.append([hashlib.sha256(p.stdout).hexdigest(), hashlib.sha256(p.stderr).hexdigest()])
    files = []
    for name in spec["key"]:
        try:
            files.append([name, hashlib.sha256(Path(name).read_bytes()).hexdigest()])
        except OSError:
            raise Skip(f"cannot read key file {name}")
    doc = {"format": FORMAT, "machine": platform.machine(), "system": platform.system(),
           "os": _os_release(), "toolchain": tools, "install": spec["install"],
           "paths": spec["paths"], "key": files}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


# ---- files -----------------------------------------------------------------------------------

@contextlib.contextmanager
def _shared(cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    fd = os.open(cache, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def _copy(src, dst) -> None:
    """A copy, never a link: what a job writes must not reach the saved entry."""
    p = subprocess.run(["cp", "-a", "--reflink=auto", "--", str(src), str(dst)],
                       capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        raise OSError(f"cp failed: {p.stderr.strip()[-300:] or p.returncode}")


def _remove(path) -> None:
    if os.path.islink(path) or not os.path.isdir(path):
        with contextlib.suppress(OSError):
            os.unlink(path)
        return
    shutil.rmtree(path, ignore_errors=True)
    if os.path.lexists(path):           # a copied tree may hold read-only directories
        for d, _, _ in os.walk(path):
            with contextlib.suppress(OSError):
                os.chmod(d, os.stat(d).st_mode | stat.S_IRWXU)
        shutil.rmtree(path, ignore_errors=True)


def _rel(name: str) -> Path:
    return Path(PurePosixPath(name))    # no trailing slash, which would follow a symlink


def _say(text: str) -> None:
    print(text, flush=True)


# ---- virtual environments --------------------------------------------------------------------

def _spellings() -> dict:
    """The checkout path as a file may hold it, by name: absolute and resolved, and each as the
    path of a `file:` URL."""
    out = {}
    for name, path in (("abs", os.path.abspath(".")), ("real", os.path.realpath("."))):
        out[name] = path
        for suffix, safe in URL_SAFE.items():
            out[name + suffix] = quote(os.fsencode(path), safe=safe)
    return out


def _occurrences(roots: dict) -> re.Pattern:
    alts = sorted({os.fsencode(r) for r in roots.values()}, key=len, reverse=True)
    return re.compile(b"(?:" + b"|".join(map(re.escape, alts)) + b")" + LONGER)


def _venv_file(name: str, path: str, pattern: re.Pattern, inside) -> bool:
    """Whether a virtual environment's file has to be rewritten after a restore; `Skip` when the
    environment cannot be moved."""
    data = Path(path).read_bytes()
    if os.path.basename(path) == "direct_url.json":
        try:
            doc = json.loads(data)
            url = urlsplit(doc["url"])
            editable = (doc.get("dir_info") or {}).get("editable") is True
            to = os.fsdecode(unquote_to_bytes(url.path))
            copied = url.scheme == "file" and not editable and (
                inside(os.path.normpath(to)) or inside(os.path.realpath(to)))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Skip(f"{name} holds a direct_url.json that cannot be read: {path}")
        if copied:                  # a later job would test this job's code
            raise Skip(f"{name} holds a non-editable install of the checkout's code: {path}")
    if not pattern.search(data):
        return False
    if b"\0" in data:
        raise Skip(f"{name} holds a non-text file with the checkout path: {path}")
    return True


def _rewrite(path: str, pattern: re.Pattern, old: dict, new: dict) -> None:
    """Replace the saved checkout's path with this one in the copied file at `path`. The result
    is a new file with a new mtime, so nothing compiled from the old text counts as current."""
    names = {}
    for name, root in old.items():
        names.setdefault(os.fsencode(root), name)       # equal spellings: the plain one

    def swap(m):
        name = names[m[0]]
        if m.string.endswith(b"file://", 0, m.start()) and not name.endswith("url"):
            name += "-url"
        return os.fsencode(new[name])

    before = Path(path).read_bytes()
    data = pattern.sub(swap, before)
    line = data.split(b"\n", 1)[0]
    if line.startswith(b"#!") and line != before.split(b"\n", 1)[0] and (
            len(line) > SHEBANG_MAX or set(" \t") & set(new["abs"] + new["real"])):
        raise OSError(f"{path}: its #! line cannot name this checkout")
    mode = stat.S_IMODE(os.stat(path).st_mode)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _relocate(manifest: dict) -> None:
    """Make the copied virtual environments work in this checkout; `OSError` when one does not."""
    if manifest["moved"]:
        old, new = manifest["roots"], _spellings()
        pattern = _occurrences(old)
        for path in manifest["moved"]:
            _rewrite(path, pattern, old, new)
    for venv in manifest["venvs"]:
        p = subprocess.run([os.path.join(venv, "bin", "python"), "-c", ""],
                           stdin=subprocess.DEVNULL, capture_output=True)
        if p.returncode != 0:
            raise OSError(f"the interpreter of {venv} does not run")


# ---- restore ---------------------------------------------------------------------------------

def _copy_out(entry: Path, paths: list) -> bool:
    """Copy `entry`'s directories into the checkout; False on a miss. A failed restore leaves
    nothing of itself in the checkout and marks the entry bad, its files left in place (other
    jobs may be copying it under the same shared lock)."""
    if not entry.is_dir() or (entry / BAD).exists():
        return False
    wrote = []                          # the paths and the parents made for them
    try:
        manifest = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
        for name in paths:
            dest = _rel(name)
            wrote += [p for p in reversed(dest.parents) if not os.path.lexists(p)]
            dest.parent.mkdir(parents=True, exist_ok=True)
            wrote.append(dest)
            _copy(entry / "files" / dest, dest)
        _relocate(manifest)
        if (entry / BAD).exists():      # another job's copy of it failed meanwhile
            raise OSError("marked bad during the copy")
    except (OSError, ValueError, KeyError, TypeError) as e:
        for p in reversed(wrote):
            if p.name and os.path.lexists(p):
                _remove(p)
        with contextlib.suppress(OSError):
            (entry / BAD).touch()
        _say(f"dependency cache: restore failed: {e}")
        return False
    with contextlib.suppress(OSError):
        os.utime(entry / "manifest.json")
    return True


def _state_path() -> Path:
    return Path(tempfile.gettempdir()) / STATE


def restore(spec: dict) -> int:
    """0 when the saved directories are in the checkout, else `MISS`, with the key (or why there
    is none) left for `save`."""
    state = {}
    try:
        there = next((p for p in spec["paths"] if os.path.lexists(_rel(p))), None)
        if there is not None:
            raise Skip(f"{there} already in the checkout")
        key = state["key"] = compute_key(spec)
        cache = Path(os.environ[DIR_ENV])
        with _shared(cache):
            if _copy_out(cache / key, spec["paths"]):
                _say(f"{MARK}reused ({key[:12]})")
                return 0
    except Skip as e:
        state["reason"] = str(e)
    except OSError as e:
        state["reason"] = f"cache unavailable: {e}"
    with contextlib.suppress(OSError):
        _state_path().write_text(json.dumps(state), encoding="utf-8")
    return MISS


# ---- save ------------------------------------------------------------------------------------

def _inspect(paths: list, roots: dict) -> tuple:
    """`(disk size, virtual environments, their files to rewrite)` of the directories to save;
    `Skip` when they cannot be saved."""
    pattern = _occurrences(roots)
    here = {os.path.abspath("."), os.path.realpath(".")}

    def inside(target: str) -> bool:
        return any(target == h or target.startswith(h + os.sep) for h in here)

    total, seen, venvs, moved = 0, set(), [], []

    def fail(error):
        raise error

    for name in paths:
        top = _rel(name)
        if top.is_symlink() or not top.is_dir():
            raise Skip(f"{name} is missing after the install, or is not a directory")
        for root, dirs, files in os.walk(top, onerror=fail):     # top down: a venv comes first
            if "pyvenv.cfg" in dirs or "pyvenv.cfg" in files:
                venvs.append(root)
            in_venv = any(root == v or root.startswith(v + os.sep) for v in venvs)
            for n in [".", *dirs, *files]:
                p = os.path.join(root, n)
                st = os.lstat(p)
                if stat.S_ISLNK(st.st_mode):
                    to = os.readlink(p)
                    if os.path.isabs(to) and (inside(os.path.normpath(to))
                                              or inside(os.path.realpath(to))):
                        raise Skip(f"{name} holds an absolute symlink into the checkout")
                elif in_venv and stat.S_ISREG(st.st_mode) and not n.endswith(".pyc"):
                    if _venv_file(name, p, pattern, inside):
                        moved.append(p)
                if (st.st_dev, st.st_ino) not in seen:
                    seen.add((st.st_dev, st.st_ino))
                    total += st.st_blocks * 512
    return total, venvs, moved


def _free(path) -> int:
    return shutil.disk_usage(path).free


def _floor_bytes() -> float:
    from ..config import load_config
    from .worker import min_free_gb
    return min_free_gb(load_config()) * 2**30


def _save(spec: dict) -> str:
    try:
        state = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Skip("no record of the restore")
    if state.get("reason"):
        raise Skip(state["reason"])
    key = state["key"]
    if compute_key(spec) != key:
        raise Skip("a key file or the toolchain changed during the install")
    cache = Path(os.environ[DIR_ENV])
    with _shared(cache):
        entry = cache / key
        if (entry / BAD).exists():
            raise Skip("the saved entry is marked bad")
        if entry.exists():
            raise Skip("already in the cache")
        roots = _spellings()
        size, venvs, moved = _inspect(spec["paths"], roots)
        if _free(cache) - size < _floor_bytes():
            raise Skip("not enough free disk on the worker")
        tmp = Path(tempfile.mkdtemp(prefix=TMP, dir=cache))
        try:
            for name in spec["paths"]:
                dest = tmp / "files" / _rel(name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _copy(_rel(name), dest)
            (tmp / "manifest.json").write_text(json.dumps(
                {"paths": spec["paths"], "size": size, "created": time.time(), "venvs": venvs,
                 "roots": roots, "moved": moved}), encoding="utf-8")
            try:
                os.rename(tmp, entry)       # a finished entry is never empty: this cannot
            except OSError:                 # replace one another job saved first
                if entry.exists():
                    raise Skip("already in the cache")
                raise
        finally:
            if tmp.exists():
                _remove(tmp)
    return f"installed and saved ({key[:12]})"


def save(spec: dict) -> int:
    """Save the installed directories under the key; always 0, the status says what happened."""
    try:
        status = _save(spec)
    except Skip as e:
        status = f"installed, not saved: {e}"
    except Exception as e:                  # the install succeeded: the step must too
        status = f"installed, not saved: the save failed: {' '.join(str(e).split())}"
    _say(MARK + status)
    return 0


# ---- eviction --------------------------------------------------------------------------------

def root_dir(cfg) -> Path:
    return Path(os.path.abspath(cfg["data_dir"])) / "dep-cache"


def _manifest(entry: Path) -> tuple | None:
    """`(last used, size)` of a finished entry, else None."""
    try:
        path = entry / "manifest.json"
        return path.stat().st_mtime, int(json.loads(path.read_text(encoding="utf-8"))["size"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def evict(cfg, now: float | None = None, errors: list | None = None) -> list[str]:
    """Remove `tmp-*` and bad entries, then entries unused for `dep_cache_keep_days`, then the
    least recently used until the total is at most `dep_cache_max_gb`, then more while the free
    disk is below `min_free_gb`. A repository whose lock a job holds keeps everything. Returns
    what went, as `<repo_key>/<name>`."""
    from .worker import _cfg_float, min_free_gb
    root = root_dir(cfg)
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    keep_s = _cfg_float(cfg, "dep_cache_keep_days", DEFAULT_KEEP_DAYS) * 86400
    cap = _cfg_float(cfg, "dep_cache_max_gb", DEFAULT_MAX_GB) * 2**30
    floor = min_free_gb(cfg) * 2**30
    errors = [] if errors is None else errors
    fds, junk, entries, held, removed = [], [], [], 0, []

    def drop(path: Path) -> None:
        name = f"{path.parent.name}/{path.name}"
        try:
            if not path.name.startswith(TMP):       # never leave half an entry under its key
                trash = path.with_name(f"{TMP}gone-{path.name}")
                os.rename(path, trash)
                path = trash
            _remove(path)
            if os.path.lexists(path):
                raise OSError("could not remove it")
        except OSError as e:
            errors.append({"dep_cache": name, "error": str(e)})
            return
        removed.append(name)

    try:
        for repo in sorted(root.iterdir()):
            try:
                fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY)
                fds.append(fd)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                except BlockingIOError:
                    locked = False
                for entry in sorted(repo.iterdir()):
                    if entry.is_symlink() or not entry.is_dir():
                        continue
                    info = _manifest(entry)
                    if locked and (entry.name.startswith(TMP) or (entry / BAD).exists()
                                   or info is None):
                        junk.append(entry)
                    elif info is not None and locked:
                        entries.append((*info, entry))
                    elif info is not None:
                        held += info[1]             # counts towards the cap, stays
            except OSError as e:
                errors.append({"dep_cache": repo.name, "error": str(e)})
        for entry in junk:
            drop(entry)
        entries.sort(key=lambda e: (e[0], str(e[2])))       # least recently used first
        kept = []
        for used, size, entry in entries:
            if used <= now - keep_s:
                drop(entry)
            else:
                kept.append((size, entry))
        total = held + sum(size for size, _ in kept)
        while kept and (total > cap or _free(root) < floor):
            size, entry = kept.pop(0)
            drop(entry)
            total -= size
    finally:
        for fd in fds:
            os.close(fd)
    return removed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=MODULE)
    ap.add_argument("action", choices=("restore", "save"))
    ap.add_argument("spec", help="base64 of the cache block")
    args = ap.parse_args(argv)
    spec = json.loads(base64.b64decode(args.spec))
    return restore(spec) if args.action == "restore" else save(spec)


if __name__ == "__main__":
    sys.exit(main())
