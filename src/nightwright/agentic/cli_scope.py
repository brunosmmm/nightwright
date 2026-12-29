"""Whose events and escalations `nw queue events` and `nw escalations list` show (SPEC-0863):
a session sees its project's; the conductor and a caller that is not an agent may ask for all.
This stops mistakes, it is not a security boundary: the files are the same user's.

Only the standard library is imported at load: `chat_question_guard` uses `repo_project`."""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# any of these set means an agent session
AGENT_VARS = ("CLAUDECODE", "CURSOR_AGENT", "CLAUDE_CODE_SESSION_ID", "CURSOR_CONVERSATION_ID",
              "PI_SESSION_ID", "NW_PERSONA", "NW_PERSONA_RUN", "NW_CAMPAIGN", "NW_RUN_ID")

# runner, watchdog and usage limit health: in every project's view, whatever their project
HEALTH_TYPES = frozenset((
    "runner_dead", "lease_stale", "runner_journal_silent", "runner_draining",
    "runner_config_invalid", "temp_pressure", "temp_removed", "private_tmp_off",
    "worker_drained", "runner_behind",
    "worker_updated", "worker_update_failed", "host_unreachable", "host_reachable",
    "host_cursor_reset", "code_changed", "code_reloaded", "usage_limit_started",
    "usage_limit_ended"))

# SPEC-0883: types nw never writes with what the view needs, so `--type` cannot get them there.
# A project view needs a project, a campaign, an escalation or a steward sender; `--campaign`
# needs a campaign. The `code_*` and digest lines a follower makes itself are left out.
NEVER_IN_PROJECT = frozenset((
    "conductor_ping", "conductor_unresponsive", "orders_unconfirmed", "host_mail_rejected",
    "conductor_role_taken"))
NEVER_IN_CAMPAIGN = NEVER_IN_PROJECT | frozenset((
    "runner_dead", "lease_stale", "runner_journal_silent", "runner_draining",
    "runner_config_invalid", "temp_pressure", "temp_removed", "private_tmp_off",
    "usage_limit_started",
    "usage_limit_ended", "worker_drained", "worker_updated", "worker_update_failed",
    "runner_behind",
    "host_unreachable", "host_reachable", "host_cursor_reset", "launch_stale", "sentinel",
    "cadence", "gate_job", "red_main", "red_main_cleared", "red_main_fix_opened", "order_live"))

_STEWARD = "steward:"
_CAMPAIGN_HINT = "`nw queue events --campaign ID` reads one campaign, whatever its project."


def _main_tree(root: Path) -> Path:
    """The main working tree of `root` when it is a linked worktree, else `root`. `uv run nw` in a
    nightwright worktree registers the internal project there."""
    try:
        text = (root / ".git").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):       # the usual `.git` directory, or none
        return root
    gitdir = (root / text.removeprefix("gitdir:").strip()).resolve()
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return root


def repo_project(cwd, cfg=None):
    """`(cfg, name)` of the registered project `cwd` belongs to, else None. A linked worktree
    counts as its repository's main working tree. Loads the config only inside a repository."""
    if not cwd or not isinstance(cwd, str):
        return None
    r = subprocess.run(["git", "-C", cwd, "rev-parse", "--path-format=absolute",
                        "--show-toplevel", "--git-common-dir"], capture_output=True, text=True)
    if r.returncode:
        return None
    top, common = (Path(p) for p in r.stdout.splitlines()[:2])
    root = (common.parent if common.name == ".git" else top).resolve()

    from ..config import load_config
    from ..rules import registered_projects, resolve_research_context
    cfg = load_config() if cfg is None else cfg
    for name in registered_projects(cfg):
        try:
            theirs = resolve_research_context(cfg, name).get("root")
        except ValueError:                  # one bad entry (a wrong `nw_checkout`) hides only itself
            continue
        if theirs and _main_tree(Path(theirs).resolve()) == root:
            return cfg, name
    return None


def session_address(cfg, env) -> str | None:
    """`conductor` or `steward:<P>`: `NW_MAILBOX_ADDR`, else the registered reader of the Claude
    Code session. None for any other session."""
    from . import mailbox as M
    addr = (env.get("NW_MAILBOX_ADDR") or "").strip()
    if addr:
        try:
            addr = M.validate_address(cfg, addr)
        except ValueError:
            addr = None
        if addr and addr != "human":
            return addr
    sid = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if sid:
        from .cli_campaign import _session_reader
        return _session_reader(cfg, sid)
    return None


def every_scope(env) -> bool:
    """A post-merge command check (`postcheck._command_env`): not a session, so it reads every
    project whatever identity the queue runner was started with."""
    return env.get("NW_EVENT_SCOPE") == "all"


@dataclass(frozen=True)
class Scope:
    project: str | None = None          # None: every project
    steward: str | None = None          # the session's `steward:<P>` address
    agent: bool = False
    silent: bool = False                # never print the "narrowed" line

    def narrowed_note(self, hidden=None) -> str | None:
        """The stderr line of a result narrowed to a project, else None. Scripts get none."""
        if not self.project or self.silent or not (self.agent or sys.stderr.isatty()):
            return None
        more = "" if hidden is None else f"; {hidden} escalation(s) hidden"
        return (f"showing project {self.project} only{more} "
                "(--all-projects shows every project)")


def _registered(cfg, name: str) -> str:
    from ..rules import registered_projects
    known = registered_projects(cfg)
    hit = {n.casefold(): n for n in known}.get(name.strip().casefold())
    if not hit:
        raise ValueError(f"unknown project {name!r}; known: {', '.join(known)}")
    return hit


def resolve(cfg, *, project=None, all_projects=False, env=None, cwd=None) -> Scope:
    """The scope of this caller for `--project` / `--all-projects`, or ValueError with the reason
    it is refused."""
    env = os.environ if env is None else env
    if project is not None:
        project = _registered(cfg, project)
    if every_scope(env):
        return Scope(project=project, silent=True)
    address = session_address(cfg, env)
    steward = address if address and address.startswith(_STEWARD) else None
    agent = bool(address) or any(env.get(k) for k in AGENT_VARS)
    conductor = address == "conductor"

    own, why = None, ""
    if steward:
        own, why = steward[len(_STEWARD):], f"its steward address is {steward}"
    else:
        try:
            found = repo_project(os.getcwd() if cwd is None else str(cwd), cfg)
        except OSError:                     # no git, or the directory is gone
            found = None
        if found:
            own, why = found[1], "its checkout"

    def scoped(p):
        return Scope(project=p, steward=steward, agent=agent)

    def refused(what):
        who = (f"this session belongs to project {own} ({why})" if own else
               "this session belongs to no registered project")
        name_one = "" if own else "Name one with --project NAME. "
        return ValueError(f"{who}, so it cannot read {what}: only the conductor and a caller "
                          f"that is not an agent may. {name_one}{_CAMPAIGN_HINT}")

    if all_projects:
        if agent and not conductor:
            raise refused("every project")
        return scoped(None)
    if project:
        if agent and not conductor and own and project != own:
            raise refused(f"project {project}")
        return scoped(project)
    if own:
        return scoped(own)
    if conductor:
        raise ValueError("the conductor's checkout is no registered project: pass "
                         "--project NAME or --all-projects")
    if agent:
        raise ValueError("this session belongs to no registered project: name one with "
                         f"--project NAME. {_CAMPAIGN_HINT}")
    return scoped(None)


def never_shown_note(types, *, project=None, campaign=None) -> str | None:
    """The stderr line naming the `--type` values that the `--campaign` view, else the view of
    `project`, can never hold. None when there is none, or when the view is every project."""
    if campaign:
        never, view = NEVER_IN_CAMPAIGN, "--campaign"
        why = "it shows that campaign's events only"
    elif project:
        never, view = NEVER_IN_PROJECT, f"project {project}'s view"
        why = "only --all-projects does, for the conductor or a caller that is not an agent"
    else:
        return None
    named = [t for t in dict.fromkeys(types) if t in never]
    if not named:
        return None
    them = "it" if len(named) == 1 else "them"
    return f"--type {', '.join(named)}: {view} never shows {them} ({why})"


def shows_record(scope: Scope, rec: dict) -> bool:
    """An escalation record of the scoped project, or one this steward asked."""
    if not scope.project or rec.get("project") == scope.project:
        return True
    from .escalations import askers
    return bool(scope.steward) and scope.steward in askers(rec)


class View:
    """The events a scope holds: call it with an event."""

    def __init__(self, cfg, scope: Scope):
        self.cfg, self.scope = cfg, scope
        self._campaigns: dict = {}          # campaign -> project (it never changes)

    def _record(self, ev) -> dict:
        esc = (ev.get("data") or {}).get("escalation_id")
        if not isinstance(esc, str):
            return {}
        from . import escalations as ESC
        try:
            return ESC.read(self.cfg, esc)
        except (ValueError, OSError):
            return {}

    def _campaign_project(self, cid) -> str | None:
        if not cid:
            return None
        if cid not in self._campaigns:
            from . import store
            try:
                found = store.read_state(self.cfg, cid).get("project")
            except (ValueError, OSError):
                found = None
            if not found:
                return None
            self._campaigns[cid] = found
        return self._campaigns[cid]

    def project_of(self, ev) -> str | None:
        """The first of: the `project` key, the campaign's, the escalation record's, the steward
        sender of a message."""
        found = (ev.get("project") or self._campaign_project(ev.get("campaign"))
                 or self._record(ev).get("project"))
        if not found and ev.get("type") == "message":
            frm = str((ev.get("data") or {}).get("from") or "")
            if frm.startswith(_STEWARD):
                found = frm[len(_STEWARD):]
        return found or None

    def __call__(self, ev) -> bool:
        if not self.scope.project or ev.get("type") in HEALTH_TYPES:
            return True
        if self.project_of(ev) == self.scope.project:
            return True
        if not self.scope.steward:
            return False
        from .escalations import askers       # answers to what it asked about another project
        return self.scope.steward in askers(self._record(ev))
