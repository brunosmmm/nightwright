"""SPEC-0870 §2: the `work` snapshot section, `nw queue suggest`'s list.

`suggest.view()` reads specs, ideas and git, so a snapshot build never waits for it: the last
result is held and recomputed on one background thread. `watermark()` includes `signature()`, a
counter that moves with each new result."""
from __future__ import annotations

import os
import threading
import time

from ... import paths
from ...config import load_config
from ...rules import project_shown
from .. import events as E
from .. import suggest as S

HOLD_S = 300                    # a result this old is computed again
GAP_S = 30                      # and not sooner than this after the last start


class _Held:
    def __init__(self):
        self.lock = threading.Lock()
        self.entries: list = []
        self.error: str | None = None
        self.moves = 0
        self.writes = 0             # a computation started before a write is discarded
        self.due = False            # a write asked for a recompute, whatever the gap
        self.inputs = None
        self.config = None          # the user config's stat at the first look
        self.started = None
        self.finished = None
        self.thread: threading.Thread | None = None


_HELD: dict[str, _Held] = {}
_HELD_LOCK = threading.Lock()


def held(cfg) -> _Held:
    with _HELD_LOCK:
        return _HELD.setdefault(str(cfg.get("data_dir")), _Held())


def _stat(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _config_file() -> str:
    return os.path.join(paths.config_dir(), "config.yaml")


def _inputs(cfg) -> tuple:
    from ...org import _iter_org_paths
    return (_stat(S.store_path(cfg)), _stat(E.events_path(cfg)), _stat(_config_file()),
            tuple((str(p), _stat(p)) for p in _iter_org_paths(cfg)))


def _start(cfg, h: _Held) -> None:
    """Start the one background computation; the caller holds `h.lock`."""
    if h.thread is None:
        h.thread = threading.Thread(target=_compute, args=(cfg, h), name="nw-work-suggestions",
                                    daemon=True)
        h.thread.start()


def _compute(cfg, h: _Held) -> None:
    while True:
        with h.lock:
            writes, h.due, h.started = h.writes, False, time.monotonic()
        entries, error = [], None
        try:
            if _stat(_config_file()) != h.config:       # the server's cfg is from its start
                cfg = {**cfg, "agentic": load_config().get("agentic")}
            entries = S.view(cfg, shown=lambda name: project_shown(cfg, name))["suggestions"]
        except (Exception, SystemExit) as e:    # noqa: BLE001 - the section fails alone
            error = f"{type(e).__name__}: {e}"
        with h.lock:
            if writes != h.writes:
                continue
            if (entries, error) != (h.entries, h.error):    # the same list is no new result
                h.moves += 1
            h.entries, h.error, h.finished = entries, error, time.monotonic()
            h.thread = None
            return


def _poll(cfg) -> _Held:
    """Start a computation when the held result is due."""
    h = held(cfg)
    if not os.path.isdir(str(cfg.get("data_dir"))):
        return h
    inputs = _inputs(cfg)
    with h.lock:
        now = time.monotonic()
        if h.started is None:
            h.config = _stat(_config_file())
        stale = (h.finished is None or inputs != h.inputs or now - h.finished >= HOLD_S)
        if h.thread is None and (h.due or stale and (h.started is None
                                                     or now - h.started >= GAP_S)):
            h.inputs = inputs
            _start(cfg, h)
    return h


def signature(cfg) -> int:
    """The part of `snapshot.watermark()` for this section."""
    try:
        return _poll(cfg).moves
    except Exception:                   # noqa: BLE001 - the build reports it
        return -1


def section(cfg) -> dict:
    """`{"suggestions": [...]}`, empty before the first result."""
    h = _poll(cfg)
    with h.lock:
        if h.error:
            return {"error": h.error}
        return {"suggestions": [dict(e) for e in h.entries]}


def drop(cfg, key: str) -> None:
    """A write handled `key`: take it out of the held result at once, then compute again."""
    h = held(cfg)
    with h.lock:
        h.writes += 1
        h.entries = [e for e in h.entries if e["key"].lower() != key.lower()]
        h.moves += 1
        if h.started is None:       # nothing was computed yet: the next look does it
            return
        h.due = True
        _start(cfg, h)
