"""SPEC-0792: a steward that stops watching its mailbox while its project has campaigns is woken
and, when that does not help, becomes one dashboard item.

A lapse of `steward:<P>`: a campaign of the project is not terminal, a registered session of it is
alive and nobody follows its mailbox. The runner tick keeps one episode per lapse in
`<data_dir>/agentic/steward_watch.json`, wakes the session after `steward_unfollowed_s` and files
one human-only `steward_unwatched` escalation after `steward_unfollowed_item_s`, which it withdraws
when the lapse ends. It imports no herdr module (SPEC-0361): the wake is `nw mailbox wake` in a
child process. It changes no campaign's state or park."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import subprocess
import sys

from . import conductor_cost as CC
from . import decisions as DEC
from . import escalations as ESC
from . import events as E
from . import mailbox as M
from . import store
from . import usage_limits as UL

KIND = "steward_unwatched"
BY = "tick"
RETRY_S = 60                # a failed wake is retried no sooner than this
GAP_MIN_S = 60              # a shorter pause between ticks is never a gap, whatever the delay
WAKE_TIMEOUT_S = 30
OPTIONS = ("I will get the steward watching again",
           "leave it until the mailbox is followed again")


def state_path(cfg):
    return store.agentic_dir(cfg) / "steward_watch.json"


def load(cfg) -> dict:
    """`{address: episode}`; {} when the file is absent or unreadable."""
    try:
        data = json.loads(state_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save(cfg, entries: dict) -> None:
    path = state_path(cfg)
    if not entries and not path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _failed(cfg, what, e) -> None:
    from . import queue as Q
    with contextlib.suppress(Exception):
        Q.journal(cfg, "steward_watch_failed", what=what,
                  error=f"{type(e).__name__}: {e}"[:300])


def _age(entry: dict, key: str, now) -> float | None:
    at = DEC.parse_ts(entry.get(key))
    return None if at is None else (now - at).total_seconds()


def _run_wake(cfg, addr, *args) -> dict:
    """`{woken, why}` of `nw mailbox wake` in a child process: the child imports herdr."""
    proc = subprocess.run([sys.executable, "-P", "-m", "nightwright", "mailbox", "wake", "--to",
                           addr, *args, "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=WAKE_TIMEOUT_S)
    if proc.returncode != 0:
        said = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(f"nw mailbox wake exit {proc.returncode}: {said[-1] if said else ''}")
    out = json.loads(proc.stdout)
    return {"woken": out["woken"] is True, "why": str(out["why"])}


def _lapse_end(cfg, addr, project, states: list) -> str | None:
    """Why `steward:<project>` has no lapse, or None when it has one."""
    if not states:
        return f"no campaign of {project} is open or parked"
    if not any(CC.session_alive(row) for row in CC.sessions(cfg, addr)):
        return f"no steward session of {project} is alive"
    if E.reader_holder(cfg, f"mailbox:{addr}") is not None:
        return "the mailbox is followed again"
    return None


def _question(cfg, addr, project, age, states, why, now) -> str:
    """Worded once, when the question is filed (SPEC-0874: a covered steward is out of usage)."""
    since = f"{int(age)} s" if age < 120 else f"{int(age // 60)} min"
    until = UL.covering(cfg, addr, "steward", now)
    out_of = (f"The steward of {project} is out of usage until {UL.clock_words(until, now)}. "
              if until else "")
    unread = len(M.read_inbox(cfg, addr, E.cursor_get(cfg, f"mailbox:{addr}")))
    return "\n".join([
        f"{out_of}Nobody has followed the mailbox of {addr} for {since} while campaigns of "
        f"{project} are open or parked:",
        *(f"- {cid}: {state}" for cid, state in states),
        f"Unread in its mailbox: {unread}",
        f"Last wake: {why or 'none was tried'}",
        f"Run /nw-steward in the steward session of {project}."])


def _file(cfg, project, question) -> str:
    plan = ESC.plan_escalate(cfg, None, question=question, options=OPTIONS, frm="conductor",
                             kind=KIND, topic="scope", project=project, another=True)
    return ESC.apply_escalate(cfg, plan)["id"]


def _end(cfg, entries, addr, records, reason) -> None:
    for rec in records:
        with contextlib.suppress(ValueError):               # closed meanwhile
            ESC.withdraw(cfg, rec["id"], reason, BY)
    if entries.pop(addr, None) is not None:
        _save(cfg, entries)


def _lapse(cfg, entries, addr, project, states, records, now, delay, item_after, wake) -> None:
    entry = entries.get(addr) or {}
    unseen = _age(entry, "seen_at", now)
    if unseen is None or unseen > max(delay, GAP_MIN_S) or DEC.parse_ts(entry.get("since")) is None:
        # new, or the runner was not watching. Only `_end` forgets the record: a lapse nobody
        # saw end files no second one, also after its record was answered or withdrawn
        entry = {"since": store.now_iso(now), "tried_at": None, "woken_at": None, "why": None,
                 "escalation_id": entry.get("escalation_id")}
    entries[addr] = entry
    entry["seen_at"] = store.now_iso(now)
    if records and not entry.get("escalation_id"):
        entry["escalation_id"] = records[-1]["id"]          # the oldest: adopt, never file twice
    _save(cfg, entries)
    age = _age(entry, "since", now)
    if age < delay:
        return
    tried = _age(entry, "tried_at", now)
    if not entry.get("woken_at") and (tried is None or tried >= RETRY_S):
        entry["tried_at"] = store.now_iso(now)
        _save(cfg, entries)                                 # before the call: it may raise
        try:
            got = wake(cfg, addr)
            if got["woken"]:
                entry["woken_at"] = store.now_iso(now)
            entry["why"] = f"{'woken' if got['woken'] else 'not woken'}: {got['why']}"
        except Exception as e:                              # noqa: BLE001
            entry["why"] = f"not woken: {type(e).__name__}: {e}"[:300]
            _failed(cfg, addr, e)
        _save(cfg, entries)
    if item_after and age >= max(item_after, delay) and not entry.get("escalation_id"):
        entry["escalation_id"] = _file(
            cfg, project, _question(cfg, addr, project, age, states, entry.get("why"), now))
        _save(cfg, entries)


def tick(cfg, now=None, *, wake=None) -> None:
    """Once per runner tick, outside any item lock. A failure is journaled, stops nothing else
    and is retried on the next tick."""
    now = now or dt.datetime.now().astimezone()
    wake = wake or _run_wake
    try:
        from . import queue as Q
        settings = E.settings(cfg)
        delay = float(settings["steward_unfollowed_s"])
        item_after = float(settings["steward_unfollowed_item_s"])
        entries = load(cfg)
        records: dict = {}                                  # project -> open records, newest first
        for rec in ESC.list_all(cfg, "open"):
            if rec.get("kind") == KIND and rec.get("project"):
                records.setdefault(rec["project"], []).append(rec)
        campaigns: dict = {}
        for st in store.list_campaigns(cfg):                # terminal states are left out
            campaigns.setdefault(st.get("project") or Q.INTERNAL_PROJECT, []).append(
                (st.get("id"), st.get("state")))
        projects = [*records, *(campaigns if delay else [])]
        addrs = set(entries) | {f"{M._STEWARD}{p}" for p in projects}
    except Exception as e:                                  # noqa: BLE001
        _failed(cfg, "scan", e)
        return
    for addr in sorted(addrs):
        try:
            project = addr.removeprefix(M._STEWARD)
            mine = records.get(project, [])
            states = sorted(campaigns.get(project, []))
            ended = (_lapse_end(cfg, addr, project, states) if delay else
                     "the steward watch is off (agentic.events.steward_unfollowed_s is 0)")
            if ended:
                _end(cfg, entries, addr, mine, ended)
            else:
                _lapse(cfg, entries, addr, project, states, mine, now, delay, item_after, wake)
        except Exception as e:                              # noqa: BLE001
            _failed(cfg, addr, e)
