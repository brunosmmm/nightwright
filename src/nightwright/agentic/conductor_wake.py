"""SPEC-0881 §2: after a usage limit that covered the conductor resets, nudge a conductor whose
watch ended or that left wakes unhandled: one typed line per reset, into the herdr pane of the
registered conductor session.

The state of the latest reset is `<data_dir>/agentic/conductor_wake.json`: `{reset, done,
tried_at, woken_at, why}`. It imports no herdr module (SPEC-0361): the wake is `nw mailbox wake`
in a child process. It uses no model, starts no session and changes no campaign."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os

from . import conductor_cost as CC
from . import decisions as DEC
from . import events as E
from . import steward_watch as SWA
from . import store
from . import usage_limits as UL

ADDR = "conductor"
SETTLE_S = 300              # the session gets this long after a reset to go on by itself
OPEN_S = 6 * 3600           # an older reset wakes nobody
RETRY_S = 60                # the wake runs at most once per this long


def state_path(cfg):
    return store.agentic_dir(cfg) / "conductor_wake.json"


def load(cfg) -> dict:
    """The recorded reset; {} when the file is absent or unreadable."""
    try:
        data = json.loads(state_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(cfg, state: dict) -> None:
    path = state_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _journal(cfg, kind, **fields) -> None:
    from . import queue as Q
    with contextlib.suppress(Exception):
        Q.journal(cfg, kind, **fields)


def _failed(cfg, e) -> None:
    _journal(cfg, "conductor_wake_failed", error=f"{type(e).__name__}: {e}"[:300])


def _run_wake(cfg, reason) -> dict:
    """`{woken, why}` of `nw mailbox wake --to conductor` in a child process."""
    return SWA._run_wake(cfg, ADDR, "--reason", reason)


def _reason(cfg, now) -> str | None:
    """Why the conductor needs a wake (`unwatched` before `unread`), or None."""
    if not any(CC.session_alive(row) for row in CC.sessions(cfg, ADDR)):
        return None
    after = E.cursor_get(cfg, ADDR)
    if E.reader_holder(cfg, ADDR) is None and E.something_waits(cfg, now, after):
        return "unwatched"
    pending = E.cursor_pending(cfg, ADDR)
    return "unread" if pending is not None and pending > after else None


def _tick(cfg, now, wake) -> None:
    state = load(cfg)
    found = UL.last_reset(cfg, ADDR, ADDR, now)
    if found is not None:
        stamp = store.now_iso(found)            # compared as stored: whole seconds
        seen = DEC.parse_ts(state.get("reset"))
        if seen is None or DEC.parse_ts(stamp) > seen:
            state = {"reset": stamp, "done": False, "tried_at": None, "woken_at": None,
                     "why": None}
            _save(cfg, state)
    reset = DEC.parse_ts(state.get("reset"))
    if reset is None or state.get("done"):
        return
    age = (now - reset).total_seconds()
    if not SETTLE_S <= age <= OPEN_S or UL.covering(cfg, ADDR, ADDR, now):
        return
    reason = _reason(cfg, now)
    if reason is None:
        state["done"] = True
        _save(cfg, state)
        return
    tried = DEC.parse_ts(state.get("tried_at"))
    if tried is not None and (now - tried).total_seconds() < RETRY_S:
        return
    state["tried_at"] = store.now_iso(now)
    _save(cfg, state)                           # before the call: it may raise
    woken = False
    try:
        got = wake(cfg, reason)
        woken, why = got["woken"] is True, str(got["why"])
    except Exception as e:                      # noqa: BLE001
        why = f"{type(e).__name__}: {e}"[:300]
        _failed(cfg, e)
    if woken:
        state.update(woken_at=store.now_iso(now), done=True)
    state["why"] = why
    _save(cfg, state)
    _journal(cfg, "conductor_wake", reset=state["reset"], woken=woken, why=why)


def tick(cfg, now=None, *, wake=None) -> None:
    """Once per runner tick. A failure is journaled, stops nothing else and is retried on the
    next tick."""
    try:
        _tick(cfg, now or dt.datetime.now().astimezone(), wake or _run_wake)
    except Exception as e:                      # noqa: BLE001
        _failed(cfg, e)
