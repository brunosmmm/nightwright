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


def placement_env(cfg, addr, environ=None) -> tuple[dict, str | None]:
    """SPEC-0792: the herdr client's environment for a caller outside herdr (the runner), from the
    socket and binary of `addr`'s placement. A placement without them leaves the environment as
    it is, and the second value says why."""
    env = dict(os.environ if environ is None else environ)
    rec = CC.herdr_panes(cfg).get(addr) or {}
    socket, exe = rec.get("socket_path"), rec.get("herdr_bin")
    if not rec:
        return env, None                # `wake` says that no session followed from a pane
    if not socket or not exe:
        return env, "the placement has no herdr socket or binary (written by an older follower)"
    env.update(HERDR_ENV="1", HERDR_SOCKET_PATH=str(socket))
    env["PATH"] = os.pathsep.join(p for p in (os.path.dirname(str(exe)), env.get("PATH")) if p)
    return env, None


def _conductor_line(cfg, reason) -> str | None:
    """SPEC-0881 §3: the conductor's line for `reason`, else None. It carries no event."""
    if reason == "unwatched":
        return ("nw: the usage limit has reset and nobody is following the conductor's events. "
                "Arm the watch again (/nw-conduct) with --ack of the last event you handled. "
                "Start no second conductor.")
    if reason == "unread":
        from . import events as E
        first = E.cursor_get(cfg, "conductor") + 1
        return (f"nw: the usage limit has reset and events from #{first} on are not acked. Handle "
                f"what you have not handled and ack it; arm the watch only if it has ended.")
    return None


def wake_unwatched(cfg, addr, reason=None) -> tuple[bool, str]:
    """`nw mailbox wake` (SPEC-0792 §2): `wake` with the fixed line, through the placement's
    herdr. The conductor address (SPEC-0881) picks its line by `reason`."""
    env, note = placement_env(cfg, addr)
    if addr == "conductor":
        line = _conductor_line(cfg, reason)
        if line is None:
            return False, "the conductor is woken with --reason unwatched or unread"
    else:
        line = (f"nw: nobody is following {addr} while campaigns are open or parked. Arm the "
                f"mailbox follower (/nw-steward) and keep it armed.")
    woken, why = wake(cfg, addr, client=H.Client(env=env), line=line)
    return woken, f"{why}; {note}" if note else why


def wake(cfg, addr, msg_id=None, *, client=None, line=None) -> tuple[bool, str]:
    """`(woken, why)` for the steward address `addr`, or `conductor` (SPEC-0881). Never raises;
    types nothing unless every check passes. `line` is typed instead of the sentence about `msg_id`."""
    try:
        if (cfg.get("agentic") or {}).get("steward_wake") is False:
            return False, "agentic.steward_wake is off"
        sid = (CC.herdr_panes(cfg).get(addr) or {}).get("session_id")
        pane = (CC.herdr_panes(cfg).get(addr) or {}).get("pane_id")
        if not sid or not pane:
            who = "conductor" if addr == "conductor" else "steward"
            return False, f"no {who} session has followed this mailbox from a herdr pane"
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
        line = line or (f"nw: {msg_id} is waiting for {addr}. Arm the mailbox follower "
                        f"(/nw-steward) and answer it.")
        if not client.call(H.pane_run_args(pane, line)):
            return False, f"herdr could not type into pane {pane}"
        return True, f"typed into pane {pane}"
    except Exception as e:                          # noqa: BLE001 - the message is stored
        return False, f"{type(e).__name__}: {e}"[:200]
