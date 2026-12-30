"""SPEC-0888: one session holds the conductor's role. The role has a number, kept in
`<agentic>/conductor/role.json`, that only grows. An agent session that does not hold it is
refused the `nw` commands that act as conductor; a person at a terminal never is.
This stops a confused session, not a hostile one: the files are the same user's."""
from __future__ import annotations

import functools
import json
import os
import socket
import time

import click

from ..skill_note import SESSION_VARS
from .cli_scope import AGENT_VARS

# what the runner must not carry: it is not a session, nor is anything it starts
RUNNER_DROP = (*AGENT_VARS, "NW_MAILBOX_ADDR")
FOLLOWER_WAIT_S = 15.0
EVENT = "conductor_role_taken"
_RUNNERS = {"PI_SESSION_ID": "pi", "CURSOR_CONVERSATION_ID": "cursor",
            "CLAUDE_CODE_SESSION_ID": "claude"}
_TAKE = "nw queue conductor-take"


class Refused(ValueError):
    pass


def is_agent(env) -> bool:
    return any(env.get(k) for k in AGENT_VARS)


def session_of(env) -> tuple[str, str]:
    """`(session id, runner)` from the first set session variable, else `("", "")`."""
    return next(((env[k], _RUNNERS[k]) for k in SESSION_VARS if env.get(k)), ("", ""))


def _dir(cfg):
    from .conductor_cost import conductor_dir
    return conductor_dir(cfg)


def role_path(cfg):
    return _dir(cfg) / "role.json"


def read(cfg) -> dict | None:
    """The role record; None while the role is free; `{}` when the file cannot be read."""
    try:
        rec = json.loads(role_path(cfg).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}
    ok = (isinstance(rec, dict) and type(rec.get("term")) is int
          and isinstance(rec.get("session_id"), str) and rec["session_id"])
    return rec if ok else {}


def number(rec) -> int:
    """The role's number: 0 while free, -1 for a record that cannot be read."""
    return 0 if rec is None else rec.get("term", -1)


def _since(rec) -> str:
    return str(rec.get("since") or "?")[:16].replace("T", " ")


def describe(rec) -> str:
    return (f"session {str(rec.get('session_id'))[:8]} ({rec.get('runner')} on "
            f"{rec.get('host')}) since {_since(rec)} (number {rec.get('term')})")


def refusal(rec) -> str:
    if not rec:
        return ("refused: the conductor role record cannot be read, so nobody is known to hold "
                f"it. Stop acting as conductor. If the human wants this session to conduct: {_TAKE}")
    return (f"refused: the conductor role is held by {describe(rec)}. Stop acting as conductor. "
            f"If the human wants this session to conduct again: {_TAKE}")


def was_conductor(cfg, sid: str) -> bool:
    from .conductor_cost import sessions
    return bool(sid) and any(r["session_id"] == sid for r in sessions(cfg, "conductor"))


def check(cfg, env, acting_as: str) -> None:
    """Return, or raise `Refused`: whether this caller may act as `acting_as`."""
    if not is_agent(env):
        return
    rec = read(cfg)
    if rec is None:
        return
    sid = session_of(env)[0]
    if sid and rec.get("session_id") == sid:
        return
    actor = (acting_as or "").strip()
    if actor.lower().startswith("steward:"):
        return
    if actor == "conductor" or was_conductor(cfg, sid):
        raise Refused(refusal(rec))


def _last_event_term(cfg) -> int:
    from . import events as E
    found = E.read_since(cfg, 0, types=[EVENT], last=1)
    term = (found[-1].get("data") or {}).get("term") if found else 0
    return term if type(term) is int else 0


def take(cfg, env, *, reason=None, only_if_free=False) -> tuple[dict, bool]:
    """Give the role to the calling session with the next number: `(record, changed)`. The
    conductor's cursor lock is held meanwhile, so no ack of the old holder lands afterwards.
    `only_if_free` (a follower's first claim) refuses when someone else holds it."""
    from . import conductor_cost as CC
    from . import events as E
    sid, runner = session_of(env)
    if not sid:
        raise Refused(f"no session id: {_TAKE} is for an agent session (one of "
                      f"{', '.join(SESSION_VARS)} must be set)")
    with E._locked(_dir(cfg) / "role.lock"):
        held = read(cfg)
        if held and held["session_id"] == sid:
            return held, False
        if only_if_free and held is not None:
            raise Refused(refusal(held))
        # events.lock before the cursor lock, the order `events.sync` takes them in
        with E._locked(E._lock_path(cfg), give_up=False), E._cursor_lock(cfg, "conductor"):
            term = 1 + max((held or {}).get("term", 0), _last_event_term(cfg))
            rec = {"term": term, "session_id": sid, "runner": runner,
                   "host": socket.gethostname(), "since": E.store.now_iso()}
            previous = {k: held.get(k) for k in ("term", "session_id", "since")} if held else None
            E._atomic_write(role_path(cfg), json.dumps(rec) + "\n")
            E._append_locked(cfg, EVENT, by="conductor",
                             data={**{k: rec[k] for k in ("term", "session_id", "runner", "host")},
                                   "previous": previous, "reason": reason})
        try:    # here too: the follower's own record knows Claude Code sessions only
            CC.record_session(cfg, "conductor", env, session_id=sid,
                              source="follower" if only_if_free else "take")
        except Exception:
            if not only_if_free:            # a session record never breaks a follower
                raise
    return rec, True


def wait_for_follower(cfg, timeout_s=None) -> int | None:
    """Wait for the conductor's reader lock to come free. The holder's pid when it does not."""
    from . import events as E
    end = time.monotonic() + (FOLLOWER_WAIT_S if timeout_s is None else timeout_s)
    while True:
        pid = E.reader_holder(cfg, "conductor")
        if pid is None or time.monotonic() >= end:
            return pid
        time.sleep(0.2)


class Watch:
    """A follower's view of the role: the number it started with. A person's never loses it."""

    def __init__(self, cfg, env, rec):
        self.cfg, self.agent, self.term = cfg, is_agent(env), number(rec)

    def lost(self) -> dict | None:
        """The record to report once the number differs, else None."""
        if not self.agent:
            return None
        rec = read(self.cfg)
        return None if number(rec) == self.term else (rec or {})


def watch(cfg, env, *, claim=False) -> Watch:
    """The `Watch` of a follower that has its reader lock; `Refused` when another session holds
    the role. With `claim`, an agent session with an id takes a free role."""
    rec = read(cfg)
    if is_agent(env):
        sid = session_of(env)[0]
        if rec is None:
            if claim and sid:
                rec = take(cfg, env, reason="first follower", only_if_free=True)[0]
        elif not sid or rec.get("session_id") != sid:
            raise Refused(refusal(rec))
    return Watch(cfg, env, rec)


def lost_line(rec, *, as_json=True) -> str:
    """The line a follower prints before it exits because the role moved."""
    rec = rec or {}
    if as_json:
        return json.dumps({"type": "role_lost", "term": rec.get("term"),
                           "session_id": rec.get("session_id"),
                           "since": rec.get("since")}) + "\n"
    who = describe(rec) if rec else "nobody known"
    return f"role_lost: the conductor role is held by {who}. Do not re-arm; stop conducting.\n"


def status(cfg, env) -> dict | None:
    """The role for `conductor-brief` and `conduct-status`; None while it is free."""
    rec = read(cfg)
    if rec is None:
        return None
    if not rec:
        return {"unreadable": True}
    return {**{k: rec.get(k) for k in ("term", "session_id", "runner", "host", "since")},
            "is_caller": rec["session_id"] == session_of(env)[0]}


def status_line(st: dict | None) -> str:
    if st is None:
        return "role: free"
    if st.get("unreadable"):
        return f"role: the record cannot be read; {_TAKE} rewrites it"
    return f"role: {describe(st)}" + (", this session" if st["is_caller"] else "")


# ---- which commands are checked ------------------------------------------------------------

def _paths(text: str) -> frozenset:
    """`"queue: add park"` lines: each name after the colon is under the group before it."""
    out = set()
    for line in text.strip().splitlines():
        group, _, names = line.rpartition(":")
        out.update(" ".join((*group.split(), n)) for n in names.split())
    return frozenset(out)


# changes state: checked when it starts
GUARDED = _paths("""
    : add done override state snapshot migrate-from-wt ingest-meetings refresh-meetings map
    : tui serve release-archive export
    backups: prune
    backlog: add close edit reopen
    campaign: note export
    completion: install
    dashboard: install uninstall
    dashboard ntfy: enroll remove test
    dashboard push: test
    escalations: answer applied withdraw
    gate: run test cancel
    gate cadence: run
    herdr: watch
    hosts: add enrol unenrol rm on off
    idea: after backfill-stamps capture clock-in clock-out close epic explore kind log mark-explored
    idea: normalize-logs normalize-questions priority project publish questions reopen retitle
    idea: spec-link state summary tags workstream
    idea ext: clear set
    idea care: accept keep reject undo
    ideas: backfill-origin export group-followups
    links: repair restore
    mailbox: send follow
    order: add file act drop
    projects: add init rename
    queue: abandon add after amend apply-judgement backend conductor-launch decision disk-clean
    queue: escalate events gates gc install main-dirty-apply merge park prioritize quiet restart
    queue: resume run steward-launch stop sweep-prs tick undo-judgement uninstall waive-advisory
    queue conductor-session: add
    queue jobs: bump cancel class hold release requeue top
    queue order: apply dismiss scout undo
    queue sentinel: clear resume-fix run
    queue summaries: write
    queue suggest: cleanup hide unhide
    sheet: record
    skills: install
    system suggest: apply dismiss undo
    spec: export generate new postmerge postmortem pull-clock pull-status reconcile release
    spec: reserve review seed-children status sweep fit-log
    worker: cancel config-set gc idle-off idle-on submit update slurm-ctl
    workers: add bootstrap clear-cooldown config drain gc off on rm set update
""")

# reads, hooks, `conductor-take`, and the children nw itself starts
OPEN = _paths("""
    : agenda digest doctor hub next report review tasks topics
    attachments: list
    campaign: artifacts flow history list log prompt records run runs show tail waits
    completion: bash fish zsh
    dashboard: snapshot status
    dashboard ntfy: phone server-script
    data: usage
    escalations: list show
    gate: _exec list logs stats status
    gate cadence: status
    herdr: status
    hosts: check list
    idea: search show
    idea ext: lint list show
    ideas: list
    links: check
    mailbox: list thread wake
    order: status
    personas: list show validate
    profiles: check list show
    projects: config list waits
    queue: auto-decisions backlog conduct-status conductor-brief conductor-cost conductor-guard
    queue: decisions
    queue: conductor-take flaky followers forecast gate-slots graph list main-dirty-plan
    queue: main-status mvp-report roadmap runner-job runner-log status unit-failed unqueued
    queue: wakeups watch
    queue conductor-session: list
    queue cost-policy: explain
    queue order: list stats
    queue sentinel: status
    sheet: plan
    skills: list
    spec: check-numbers lint reservations schemes verify reviews map
    system: timeline
    worker: attach claude-check cursor-check gate-job have info jobs pi-check poll run-job
    worker: slurm-check slurm-jobs ssh-command
    workers: check list
""")


def leaves(group, prefix=(), *, loaded_only=False):
    """`(path, command)` of every leaf command under `group`. `loaded_only` lists only the
    commands already in the tables, without running a lazy table's loader (SPEC-0687)."""
    commands = group.commands
    items = list(dict.items(commands)) if loaded_only and isinstance(commands, dict) \
        else commands.items()
    for name, cmd in items:
        path = (*prefix, name)
        if isinstance(cmd, click.Group):
            yield from leaves(cmd, path, loaded_only=loaded_only)
        else:
            yield " ".join(path), cmd


# without `--from` or `NW_MAILBOX_ADDR` these act as `conductor`, below the command line
_CONDUCTOR_BY_DEFAULT = frozenset(("queue escalate", "escalations withdraw"))


def _restarted_follower(env, reader: str) -> bool:
    """A follower that re-executed itself (SPEC-0881): its own `watch` decides, so that one that
    lost the role says `role_lost` and exits 0."""
    from .events import RESUME_ENV, _resumed
    return _resumed(env.get(RESUME_ENV, ""), reader)[0] is not None


def _acting_as(path: str, params: dict, env) -> str | None:
    """The actor or reader a guarded command resolves to; None when this call is not checked."""
    default = env.get("NW_MAILBOX_ADDR") or (
        "conductor" if path in _CONDUCTOR_BY_DEFAULT else "human")
    if path == "queue events":
        if (params.get("do_follow") and params.get("reader") == "conductor"
                and _restarted_follower(env, "conductor")):
            return None
        if params.get("check_restart") or not (
                params.get("ack") is not None or (params.get("do_follow") and params.get("reader"))):
            return None
        return params.get("reader") or default
    if path == "mailbox follow":
        to = params.get("to")
        if (to or "").strip() == "conductor" and _restarted_follower(env, "mailbox:conductor"):
            return None
        return to
    if path == "queue quiet" and params.get("project") is None:     # SPEC-0901: it only lists
        return None
    if path == "queue run":
        from .lease import HANDOVER_ENV
        if env.get(HANDOVER_ENV):           # the running runner re-executing itself
            return None
    return params.get("by") or params.get("requested_by") or params.get("frm") or default


def _checked(path, callback):
    @functools.wraps(callback)
    def checked(*args, **kwargs):
        actor = _acting_as(path, kwargs, os.environ) if is_agent(os.environ) else None
        if actor is not None:
            try:
                check(click.get_current_context().obj, os.environ, actor)
            except Refused as e:
                raise click.ClickException(str(e))
        return callback(*args, **kwargs)
    checked.conductor_checked = True
    return checked


def guard(root) -> None:
    """Attach the check to every guarded leaf that is in the tree, once each. It loads nothing:
    whatever loads commands later calls this again."""
    for path, cmd in leaves(root, loaded_only=True):
        if path in GUARDED and not getattr(cmd.callback, "conductor_checked", False):
            cmd.callback = _checked(path, cmd.callback)
