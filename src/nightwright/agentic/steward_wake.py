"""Wake a steward session whose mailbox follower stopped (SPEC-0718 §1): type one line into the
herdr pane its last follower left, only when that session's Claude process is in the pane's
foreground and herdr reports its agent ready for input, so the Enter can never answer a
permission or question dialog. The message text is never typed. Imports herdr, so only `nw mailbox send` imports
this module, lazily: the queue loop never does (SPEC-0361)."""
from __future__ import annotations

import os

from . import conductor_cost as CC
from . import herdr as H

READY = ("idle", "done")          # herdr: `done` is idle and not yet looked at


def _alive(pid) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def wake(cfg, addr, msg_id, *, client=None) -> tuple[bool, str]:
    """`(woken, why)` for the steward address `addr`. Never raises; types nothing unless every
    check passes."""
    try:
        if (cfg.get("agentic") or {}).get("steward_wake") is False:
            return False, "agentic.steward_wake is off"
        sid = (CC.herdr_panes(cfg).get(addr) or {}).get("session_id")
        pane = (CC.herdr_panes(cfg).get(addr) or {}).get("pane_id")
        if not sid or not pane:
            return False, "no steward session has followed this mailbox from a herdr pane"
        pids = [r.get("claude_pid") for r in CC.sessions(cfg, addr) if r.get("session_id") == sid]
        pid = pids[-1] if pids else None
        if not _alive(pid):
            return False, "no live session is registered for the last follower"
        client = client or H.Client()
        why = H.unavailable(client.env)
        if why:
            return False, why
        reply = client.call_json(H.pane_process_info_args(pane))
        info = (reply or {}).get("process_info")
        if not isinstance(info, dict):
            return False, f"herdr could not describe pane {pane}"
        front = [p.get("pid") for p in info.get("foreground_processes") or []
                 if isinstance(p, dict)]
        if pid not in [*front, info.get("foreground_process_group_id")]:
            return False, f"the session (pid {pid}) is not in pane {pane}"
        shown = (client.call_json(H.pane_get_args(pane)) or {}).get("pane")
        status = shown.get("agent_status") if isinstance(shown, dict) else None
        if status not in READY:
            return False, f"the agent in pane {pane} is {status or 'unreadable'}, not idle"
        line = (f"nw: {msg_id} is waiting for {addr}. Arm the mailbox follower (/nw-steward) "
                f"and answer it.")
        if not client.call(H.pane_run_args(pane, line)):
            return False, f"herdr could not type into pane {pane}"
        return True, f"typed into pane {pane}"
    except Exception as e:                          # noqa: BLE001 - the message is stored
        return False, f"{type(e).__name__}: {e}"[:200]
