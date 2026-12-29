"""The lock and the daily spend of a background model call, shared by the order scout (SPEC-0757)
and the work suggestions (SPEC-0829). Each caller names its own lock file and keeps the spend as
`{"date", "usd"}` under `spend` in its own document."""
from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path


def acquire(cfg, name: str, wait: bool = True) -> int | None:
    """The held lock's fd of `<data_dir>/<name>`; None when not `wait` and it is held. Free the
    lock with `release`."""
    path = Path(cfg["data_dir"]) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def release(fd: int) -> None:
    """Unlock, then close. Closing alone leaves the lock held while a child process still has a
    duplicate of the descriptor (between its fork and its exec)."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextmanager
def flock(cfg, name: str, wait: bool = True):
    """Hold the lock; yields False, without it, when not `wait` and it is held."""
    fd = acquire(cfg, name, wait)
    try:
        yield fd is not None
    finally:
        if fd is not None:
            release(fd)


def spent(doc: dict, today: str) -> float:
    return float(doc["spend"]["usd"]) if doc["spend"].get("date") == today else 0.0


def reserve(cfg, lock: str, load, save, call_usd: float, daily_usd: float, today: str) -> bool:
    """Add `call_usd` to today's spend, unless that would pass `daily_usd`."""
    with flock(cfg, lock):
        doc = load(cfg)
        total = round(spent(doc, today) + call_usd, 6)
        if total > daily_usd:
            return False
        doc["spend"] = {"date": today, "usd": total}
        save(cfg, doc)
    return True


def settle(doc: dict, call_usd: float, cost: float | None, today: str) -> None:
    """Replace a reservation with the call's cost; it stays when the cost is unknown."""
    if cost is not None and doc["spend"].get("date") == today:
        doc["spend"]["usd"] = round(max(0.0, spent(doc, today) - call_usd + cost), 6)
