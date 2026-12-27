"""The user's disk quota and the largest entries of a temp folder (SPEC-0713). Read-only: the
owners named here are a hint for the human, never a reason to delete something."""
from __future__ import annotations

import ctypes
import os
import re
import stat
import struct
import sys
import time
from pathlib import Path

from . import store

_SYS_QUOTACTL_FD = 443              # the same number on every Linux architecture nw runs on
_Q_GETQUOTA_USER = 0x800007 << 8    # QCMD(Q_GETQUOTA, USRQUOTA)
_DQBLK = struct.Struct("=8QI")      # struct if_dqblk (linux/quota.h)
_MB = 1024 * 1024
SCAN_S = 2.0                        # the whole of `largest`
LARGEST = 5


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


def largest(cfg, root) -> dict:
    """`{largest: [{path, mb, owner, run?}], largest_partial?}` for the biggest entries of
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
        for n, p in top:
            name, session = os.path.basename(p), p.startswith(claude + os.sep)
            owner = "unknown"
            if session:
                owner = "queue" if name.endswith(cids) else "session"
            elif name.startswith(f"nw-ssh-{os.getuid()}-"):
                owner = "queue"
            rows.append({"path": p, "mb": round(n / _MB), "owner": owner})
        runs, read_all = _runs_naming(
            cfg, [r["path"] for r in rows if r["owner"] == "unknown"], deadline)
        for r in rows:
            if r["path"] in runs:
                r.update(owner="queue", run=runs[r["path"]])
        out = {"largest": rows}
        if not (complete and read_all):
            out["largest_partial"] = True
        return out
    except Exception:
        return {}
