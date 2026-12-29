"""The user's disk quota and the largest entries of a temp folder (SPEC-0713), and who uses them.
The owners named here are a hint for the human, never a reason to delete something.

SPEC-0887: also the marked temp folders of nw's own commands (`made_folder`), the test whether a
live process uses a folder, and the pause note `<agentic>/temp-space.json`."""
from __future__ import annotations

import contextlib
import ctypes
import datetime as dt
import json
import os
import re
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

from ..export import _atomic_write
from . import store

_SYS_QUOTACTL_FD = 443              # the same number on every Linux architecture nw runs on
_Q_GETQUOTA_USER = 0x800007 << 8    # QCMD(Q_GETQUOTA, USRQUOTA)
_DQBLK = struct.Struct("=8QI")      # struct if_dqblk (linux/quota.h)
_MB = 1024 * 1024
SCAN_S = 2.0                        # the whole of `largest`
LARGEST = 5
MARKER = ".nw-made.json"            # SPEC-0887: says that nw made the folder, and which process
MADE_SCHEMA = "nw.made.v1"
NOTE = "temp-space.json"
NOTE_EVERY_S = 60                   # the pause note is rewritten at most this often
LARGEST_EVERY_S = 300               # and its `largest` measured at most this often
PROC = "/proc"
_TMP_ENV = (b"TMPDIR=", b"CLAUDE_CODE_TMPDIR=")


def _quota_block(path) -> bytes | None:
    """The kernel's `if_dqblk` of this user on `path`'s filesystem; None when it has none."""
    if not sys.platform.startswith("linux") or os.geteuid() == 0:
        return None                                     # root is not held to a quota
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        buf = ctypes.create_string_buffer(128)
        rc = ctypes.CDLL(None, use_errno=True).syscall(
            ctypes.c_long(_SYS_QUOTACTL_FD), ctypes.c_int(fd), ctypes.c_uint(_Q_GETQUOTA_USER),
            ctypes.c_uint(os.getuid()), buf)
        return buf.raw if rc == 0 else None
    finally:
        os.close(fd)


def user_quota(path) -> dict:
    """`{free_mb, limit_mb, free_inodes, limit_inodes}`, each pair present only when that limit is
    set; the smaller of the hard and soft limit counts. `{}` without a readable quota."""
    try:
        raw = _quota_block(path)
        if raw is None:
            return {}
        bhard, bsoft, used, ihard, isoft, inodes, _, _, _ = _DQBLK.unpack_from(raw)
    except Exception:                   # a quota that cannot be read is no quota
        return {}
    out = {}
    blocks = min((v for v in (bhard, bsoft) if v), default=0)       # KiB; `used` is in bytes
    if blocks:
        out.update(limit_mb=blocks / 1024, free_mb=max(0.0, blocks / 1024 - used / _MB))
    files = min((v for v in (ihard, isoft) if v), default=0)
    if files:
        out.update(limit_inodes=files, free_inodes=max(0, files - inodes))
    return out


def _size(path, dev, deadline) -> tuple[int, bool]:
    """(bytes used on `dev` under `path`, whether the walk finished). Follows no links."""
    total, todo = 0, [path]
    try:
        st = os.lstat(path)
        if st.st_dev != dev:
            return 0, True
        total = st.st_blocks * 512
        if not stat.S_ISDIR(st.st_mode):
            return total, True
    except OSError:
        return 0, True
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    if time.monotonic() > deadline:
                        return total, False
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_dev != dev:
                        continue
                    total += st.st_blocks * 512
                    if stat.S_ISDIR(st.st_mode):
                        todo.append(e.path)
        except OSError:
            continue
    return total, True


def _runs_naming(cfg, paths, deadline) -> tuple[dict, bool]:
    """{path: `<campaign>/<run>`} of the newest campaign run whose stream names the path, and
    whether every stream was read in time."""
    found, streams = {}, []
    for f in store.campaigns_dir(cfg).glob("*/runs/*/stream.jsonl"):
        try:
            streams.append((f.stat().st_mtime, f))
        except OSError:
            continue
    left = {p: os.fsencode(p) for p in paths}
    for _, f in sorted(streams, reverse=True):
        if not left:
            break
        try:
            with open(f, "rb") as fh:
                tail = b""
                while left and (chunk := fh.read(_MB)):
                    if time.monotonic() > deadline:
                        return found, False
                    text = tail + chunk
                    for p in [p for p, raw in left.items()
                              if raw in text and re.search(re.escape(raw) + rb"(?![\w.-])", text)]:
                        found[p] = f"{f.parents[2].name}/{f.parent.name}"
                        del left[p]
                    tail = text[-4096:]
        except OSError:
            continue
    return found, True


@contextlib.contextmanager
def made_folder(what):
    """A temp folder of one of nw's own commands: `nw-<what>-XXXXXXXX/` holds the marker and an
    empty `work/`, which is yielded. A killed maker leaves a folder the cleanup can prove is
    nw's (SPEC-0887)."""
    from . import runproc as RP
    with tempfile.TemporaryDirectory(prefix=f"nw-{what}-") as folder:
        marker = {"schema": MADE_SCHEMA, "path": os.path.realpath(folder), "pid": os.getpid(),
                  "started": RP.start_ticks(os.getpid())}
        Path(folder, MARKER).write_text(json.dumps(marker), encoding="utf-8")
        work = os.path.join(folder, "work")
        os.mkdir(work)
        yield work


def _nw_service(pid) -> bool:
    """Whether the process is nw's runner or dashboard."""
    try:
        argv = os.fsdecode(Path(PROC, str(pid), "cmdline").read_bytes()).split("\0")
    except OSError:
        return False
    for i, arg in enumerate(argv[:4]):
        if os.path.basename(arg) in ("nw", "nightwright"):
            rest = argv[i + 1:i + 4]
            return rest[:2] == ["queue", "run"] or "dashboard" in rest[:2]
    return False


def own_pids(cfg) -> set:
    """This process and the runner that holds the lease."""
    from . import lease
    pids = {os.getpid()}
    try:
        if lease.is_held(cfg):
            pids.add((lease.read_lease(cfg) or {}).get("pid"))
    except Exception:
        pass
    return pids


def _process_paths(pid) -> tuple[list, str | None]:
    """(`TMPDIR`s, working directory and open files of a process, its working directory). What
    cannot be read is passed over."""
    base, paths, cwd = os.path.join(PROC, str(pid)), [], None
    try:
        cwd = os.readlink(os.path.join(base, "cwd"))
        paths.append(cwd)
    except OSError:
        pass
    try:
        for item in Path(base, "environ").read_bytes().split(b"\0"):
            if item.startswith(_TMP_ENV):
                value = os.fsdecode(item.split(b"=", 1)[1])
                if os.path.isabs(value):
                    paths.append(os.path.realpath(value))
    except OSError:
        pass
    try:
        names = os.listdir(os.path.join(base, "fd"))
    except OSError:
        names = []
    for name in names:
        try:
            paths.append(os.readlink(os.path.join(base, "fd", name)))
        except OSError:
            continue
    return paths, cwd


def folder_users(folders, *, skip=(), deadline=None) -> tuple[dict, bool] | None:
    """({folder: [(pid, cwd)]}, whether every process was read in time) for the live processes of
    this user that use each folder or something inside it. None when processes cannot be listed."""
    try:
        pids = sorted(int(n) for n in os.listdir(PROC) if n.isdigit())
    except OSError:
        return None
    real = {f: os.path.realpath(f) for f in folders}
    found = {f: [] for f in folders}
    for pid in pids:
        if deadline is not None and time.monotonic() > deadline:
            return found, False
        try:
            if os.stat(os.path.join(PROC, str(pid))).st_uid != os.getuid():
                continue
        except OSError:
            continue
        if pid in skip or _nw_service(pid):
            continue
        paths, cwd = _process_paths(pid)
        for f, r in real.items():
            if any(p == r or p.startswith(r + os.sep) for p in paths):
                found[f].append((pid, cwd))
    return found, True


def _roles(cfg) -> dict:
    """{claude_pid: `conductor` | `helper of <project>`} of the live recorded sessions."""
    from . import conductor_cost as CC
    from ..rules import registered_projects
    out = {}
    try:
        readers = [(f"steward:{p}", f"helper of {p}") for p in registered_projects(cfg)]
        for reader, label in [*readers, ("conductor", "conductor")]:
            for row in CC.sessions(cfg, reader):
                if CC.session_alive(row):
                    out[row["claude_pid"]] = label
    except Exception:
        pass
    return out


def _lineage(pid):
    """The process and its ancestors."""
    for _ in range(64):
        if pid <= 1:
            return
        yield pid
        try:
            pid = int(Path(PROC, str(pid), "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return


def _user_words(cfg, users, roles) -> str:
    """Who `users` (`[(pid, cwd)]`, not empty) are."""
    for pid, _ in users:
        for p in _lineage(pid):
            if p in roles:
                return roles[p]
    cwd = next((c for _, c in users if c), None)
    if cwd is None:
        return "session"
    try:
        from .gate_agent_tests import project_of
        project = project_of(cfg, cwd)
    except Exception:
        project = None
    return f"session in {project or os.path.basename(cwd) or cwd}"


def largest(cfg, root) -> dict:
    """`{largest: [{path, mb, owner, who, run?}], largest_partial?}` for the biggest entries of
    `root`, in about `SCAN_S`. Claude Code's `claude-<uid>` is listed one level down, per project
    folder, and its `s` folder one more, per session.
    Never raises: the event matters more than this detail."""
    try:
        began = time.monotonic()
        size_by, deadline = began + SCAN_S * 0.6, began + SCAN_S
        root = os.path.abspath(root)
        dev, claude = os.stat(root).st_dev, os.path.join(root, f"claude-{os.getuid()}")
        entries = [os.path.join(root, n) for n in os.listdir(root)]
        for d in (claude, os.path.join(claude, "s")):
            if d in entries and os.path.isdir(d) and not os.path.islink(d):
                entries.remove(d)
                entries += [os.path.join(d, n) for n in os.listdir(d)]
        sized, complete = [], True
        for p in entries:
            n, done = _size(p, dev, size_by)
            complete = complete and done
            sized.append((n, p))
        top = sorted(sized, key=lambda t: (-t[0], t[1]))[:LARGEST]
        # a queue worktree's folder is named after its campaign, and Claude Code names a project
        # folder after the path; ids come from the folder names, no state file is read
        cids = tuple(f"-{d.name}" for d in store.campaigns_dir(cfg).glob("*-*"))
        rows = []
        agentic = os.path.realpath(store.agentic_dir(cfg))
        for n, p in top:
            name, session = os.path.basename(p), p.startswith(claude + os.sep)
            owner = "unknown"
            if session:
                owner = "queue" if name.endswith(cids) else "session"
            elif name.startswith(f"nw-ssh-{os.getuid()}-"):
                owner = "queue"
            if os.path.realpath(p) == agentic or os.path.realpath(p).startswith(agentic + os.sep):
                owner = "queue"
            rows.append({"path": p, "mb": round(n / _MB), "owner": owner})
        # before the streams: reading them may take all of the time that is left
        users = folder_users([r["path"] for r in rows], skip=own_pids(cfg), deadline=deadline)
        users, all_seen = users if users is not None else ({}, True)
        runs, read_all = _runs_naming(
            cfg, [r["path"] for r in rows if r["owner"] == "unknown"], deadline)
        for r in rows:
            if r["path"] in runs:
                r.update(owner="queue", run=runs[r["path"]])
        roles = _roles(cfg) if any(users.values()) else {}
        for r in rows:
            if r["owner"] == "queue":
                name = os.path.basename(r["path"])
                cid = r.get("run") or next((c[1:] for c in cids if name.endswith(c)), None)
                r["who"] = f"queue: {cid}" if cid else "queue"
            elif users.get(r["path"]):
                r["who"] = _user_words(cfg, users[r["path"]], roles)
            else:
                r["who"] = "owner not known"
        out = {"largest": rows}
        if not (complete and read_all and all_seen):
            out["largest_partial"] = True
        return out
    except Exception:
        return {}


# ---- the pause note (SPEC-0887) ---------------------------------------------------------------

def note_path(cfg) -> Path:
    return store.agentic_dir(cfg) / NOTE


def read_note(cfg) -> dict | None:
    try:
        note = json.loads(note_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return note if isinstance(note, dict) else None


def note_age_s(value, now=None) -> float:
    """Seconds since the ISO time `value`; infinite when it is none."""
    try:
        then = dt.datetime.fromisoformat(value)
        return ((now or dt.datetime.now().astimezone()) - then).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def write_note(cfg, pressure: dict, removed: dict | None = None, now=None) -> None:
    """Keep the note of a pause current: `pressure` is the `temp_pressure` result, `removed`
    the `{count, mb}` of a cleanup that just ran. A short-lived cache; never raises."""
    try:
        now = now or dt.datetime.now().astimezone()
        old = read_note(cfg) or {}
        if removed is None and note_age_s(old.get("at"), now) < NOTE_EVERY_S:
            return
        rows, measured = old.get("largest"), old.get("largest_at")
        if old.get("path") != pressure["path"] \
                or note_age_s(measured, now) >= LARGEST_EVERY_S:
            rows = largest(cfg, pressure["path"]).get("largest", [])
            measured = store.now_iso(now)
        note = {"at": store.now_iso(now), "path": pressure["path"],
                "free_mb": pressure.get("free_mb"),
                "free_inodes_pct": pressure.get("free_inodes_pct"),
                "largest": rows, "largest_at": measured,
                "removed": {"count": removed["count"], "mb": removed["mb"],
                            "at": store.now_iso(now)} if removed else old.get("removed")}
        note_path(cfg).parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(note_path(cfg), json.dumps(note, ensure_ascii=False) + "\n")
    except Exception:
        pass


def clear_note(cfg) -> None:
    try:
        note_path(cfg).unlink(missing_ok=True)
    except OSError:
        pass
