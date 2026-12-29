"""`nw queue events` (SPEC-0181) and `nw queue conduct-status` (SPEC-0182): the conductor's
alert stream and its one-call situation report. Kept apart from `cli_queue.py` so the queue's
own commands and these can change independently."""
from __future__ import annotations

import os
import subprocess
import sys

import click
from rich.table import Table

from .. import completion as C
from .. import render as R
from .. import worknames as WN
from ..console import console
from ..report import _dump_json
from . import cli_scope as CS
from . import conductor_role as CR
from . import events as E
from . import queue as Q
from . import quiet as QT
from . import store
from .cli_queue import _dur


def conduct_status(cfg, *, recent=10) -> dict:
    """`nw.conduct.status.v1`: what a freshly woken conductor needs, from facts on disk."""
    try:
        E.sync(cfg)
    except E.EventsLocked as e:                     # SPEC-0695: report what is on disk
        from ..render import warn
        warn(f"warning: {e}")
    payload = Q.queue_payload(cfg)
    items = payload["items"]
    try:
        from . import mailbox as M
        unanswered = M.unanswered(cfg, "conductor")
    except (ImportError, AttributeError):
        unanswered = []
    return {
        "schema": "nw.conduct.status.v1",
        "lease": payload["lease"],
        "slots": payload["slots"],
        "conductor_pid": E.reader_holder(cfg, "conductor"),
        "role": CR.status(cfg, os.environ),                  # SPEC-0888
        "stewards": [{"address": f["reader"][len("mailbox:"):], "pid": f["pid"],
                      "lag": f["lag"]}
                     for f in E.followers(cfg) if f["kind"] == "mailbox" and f["held"]],
        "counts": {
            "active": sum(1 for i in items if i["state"] in Q.ACTIVE_STATES),
            "queued": sum(1 for i in items if i["state"] == "QUEUED"),
            "parked": sum(1 for i in items if i["state"] == "PARKED"),
        },
        "parked": [{"campaign": i["campaign"], "spec_id": i["spec_id"] or i["idea_id"],
                    "label": i["label"], "project": i["project"],
                    "park": i["park"], "cost_usd": i["cost_usd"], "loops": i["loops"]}
                   for i in items if i["state"] == "PARKED"],
        "active": [{"campaign": i["campaign"], "spec_id": i["spec_id"] or i["idea_id"],
                    "label": i["label"], "state": i["state"],
                    "loops": i["loops"], "cost_usd": i["cost_usd"],
                    "updated_age_s": i["updated_age_s"]}
                   for i in items if i["state"] in Q.ACTIVE_STATES],
        "unanswered_mail": unanswered,
        "recent_events": E.read_since(cfg, 0, last=recent),
        "herdr_watch": _herdr_watch_status(cfg),             # SPEC-0365
        "launch": _launch_freshness(cfg),                    # SPEC-0424
        "dashboard": _dashboard_status(cfg),                 # SPEC-0427
    }


def _dashboard_status(cfg) -> dict | None:
    """SPEC-0427: the dashboard service in one dict (installed, active, url, problems), or None
    when there is no unit and no live server, or anything went wrong. Lazy import: the queue
    side never loads the dashboard package (SPEC-0400 invariant 2)."""
    try:
        from .dashboard import lifecycle as LC
        return LC.brief(cfg)
    except Exception:
        return None


def _launch_freshness(cfg) -> list:
    try:
        from . import launch as LA
        return LA.freshness(cfg)
    except Exception:
        return []


def _herdr_supervisor(cfg):
    """SPEC-0365: the conductor follower's `nw herdr watch` supervisor, or None (gated off,
    or anything at all went wrong: the event stream never depends on it)."""
    try:
        from . import herdr_autowatch as AW
        sup = AW.Supervisor(cfg)
        return sup if sup.start() else None
    except Exception:
        return None


def _herdr_watch_status(cfg) -> dict | None:
    try:
        from . import herdr_autowatch as AW
        return AW.status(cfg)
    except Exception:
        return None


def _scope(cfg, project, all_projects) -> CS.Scope:
    """SPEC-0863: the caller's scope; a refusal prints nothing on stdout."""
    try:
        return CS.resolve(cfg, project=project, all_projects=all_projects)
    except ValueError as e:
        raise click.ClickException(str(e))


def _follow_scope(cfg, reader, project, all_projects):
    """SPEC-0863: `(accept, scope)` of `--follow --for READER`. Both are None for the conductor's
    watch, which is itself the request for every project."""
    if reader != "conductor":
        scope = _scope(cfg, project, all_projects)
        return CS.View(cfg, scope), scope
    if project is not None:
        raise click.UsageError("--for conductor delivers every project; drop --project")
    if not CS.every_scope(os.environ):
        address = CS.session_address(cfg, os.environ)
        if address and address.startswith("steward:"):
            raise click.ClickException(
                f"this session is {address}: --for conductor is the conductor's watch. "
                "`nw queue events --follow` (no --for) watches your project.")
    return None, None


def _note(scope, types, campaign=None) -> None:
    line = scope.narrowed_note() if scope is not None else None
    if line:
        R.note(line)
    if CS.every_scope(os.environ):          # a post-merge command check: no line at all
        return
    line = CS.never_shown_note(types, project=scope.project if scope is not None else None,
                               campaign=campaign)
    if line:                                # SPEC-0883: for scripts too
        R.note(line)


PREFLIGHT_TIMEOUT_S = 60


def _preflight(reader) -> bool:
    """SPEC-0881 §1: the code on disk loads, reads the config and the events file, and knows how
    to take the lock over. The same environment and root options as this process. `-P` keeps the
    session's directory off `sys.path`, as for the `nw` script."""
    argv = sys.argv[1:]
    root = argv[:argv.index("queue")] if "queue" in argv else []
    try:
        proc = subprocess.run([sys.executable, "-P", "-m", "nightwright", *root, "queue",
                               "events", "--check-restart"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=PREFLIGHT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _reexec(reader, restart, *, as_json) -> None:
    """Start the follower again in this process (same pid, stdout and reader lock, so the Monitor
    keeps running). When that fails, say `code_changed` and return."""
    sys.stdout.flush()
    try:
        os.set_inheritable(restart.fd, True)
        os.environ[E.RESUME_ENV] = restart.resume_value(reader)
        os.execv(sys.executable, [sys.executable, "-P", "-m", "nightwright", *sys.argv[1:]])
    except OSError:
        os.environ.pop(E.RESUME_ENV, None)
        sys.stdout.write(E.code_changed_line(reader, restart.change, as_json=as_json))
        sys.stdout.flush()


def attach(queue_group):
    """Register `events` and `conduct-status` on the `queue` group."""

    @queue_group.command("events")
    @click.option("--follow", "do_follow", is_flag=True,
                  help="stream new events forever (one line each; for Monitor)")
    @click.option("--for", "reader", default=None,
                  help="reader name for --follow (cursor + one live follower per name)")
    @click.option("--since", type=int, default=None, help="events after this id")
    @click.option("--type", "types", multiple=True, help="only these event types (repeatable)")
    @click.option("--campaign", "campaign", default=None,
                  help="only this campaign's events, whatever its project (not with --for)")
    @click.option("--project", default=None, shell_complete=C.complete_project,
                  help="only this project's events and health events (default: the session's)")
    @click.option("--all-projects", is_flag=True,
                  help="every project (the conductor, or a caller that is not an agent)")
    @click.option("--tail", type=click.IntRange(min=0), default=None,
                  help="last N events (history mode); 0 prints none")
    @click.option("--text", "as_text", is_flag=True, help="one-line summaries instead of JSON")
    @click.option("--from-start", is_flag=True,
                  help="a new --follow reader replays history instead of starting at now")
    @click.option("--poll", "poll_s", type=float, default=None, help="poll interval seconds")
    @click.option("--no-code-watch", is_flag=True,
                  help="--follow never restarts or exits when nightwright's code changes "
                       "(default: with --for, restart in place and print `code_reloaded`, or, "
                       "when that is not safe, print `code_changed` and exit 0 so the Monitor "
                       "owner re-arms; without --for, print `code_changed` and exit 0)")
    @click.option("--check-restart", is_flag=True, hidden=True,
                  help="load the config, read the events file and exit 0: a follower's preflight")
    @click.option("--all", "show_all", is_flag=True,
                  help="--follow delivers every event: no quiet mode, no digest (SPEC-0300)")
    @click.option("--ack", type=int, default=None,
                  help="commit the cursor through this event id. With --follow, commit then "
                       "stream. Without --follow, commit and exit, including while a follower "
                       "holds the reader lock (SPEC-0444, SPEC-0481)")
    @click.pass_obj
    def queue_events(cfg, do_follow, reader, since, types, campaign, project, all_projects, tail,
                     as_text, from_start, poll_s, no_code_watch, check_restart, show_all, ack):
        """The queue's alert stream: parks, merges, failed runs, watchdog signals, mail.

        A session sees its project's events and the health events (runner, watchdog and usage
        limits); --all-projects is for the conductor and for a caller that is not an agent
        (SPEC-0863).

        \b
        nw queue events --tail 20                       recent history
        nw queue events --follow --text                 watch this project (no reader, no cursor)
        nw queue events --follow --for conductor        stays up across wakes (SPEC-0481)
        nw queue events --ack ID --for conductor        commit while that follower is running
        """
        if check_restart:                   # SPEC-0881: no sync, no cursor, no lock
            E.read_since(cfg, 0, last=1)
            return
        if campaign is not None and reader is not None:
            raise click.UsageError("--campaign does not apply with --for READER")
        if ack is not None and not do_follow:
            if not reader:
                raise click.UsageError("--ack needs --for READER")
            try:
                after = E.commit_ack(cfg, reader, ack)
            except ValueError as e:
                raise click.ClickException(str(e))
            _dump_json({"schema": "nw.events.ack.v1", "reader": reader, "after": after})
            return
        if project is not None and all_projects:
            raise click.UsageError("--project and --all-projects are exclusive")
        if campaign and (project is not None or all_projects):
            raise click.UsageError("--campaign reads one campaign whatever its project: drop "
                                   "--project / --all-projects")

        def only_campaign(ev):
            return ev.get("campaign") == campaign

        if do_follow and not reader:                    # SPEC-0863: the helper watch
            if tail is not None or ack is not None:
                raise click.UsageError("--follow without --for has no cursor: --tail and --ack "
                                       "do not apply")
            scope = None if campaign else _scope(cfg, project, all_projects)
            _note(scope, types, campaign)
            try:
                E.watch(cfg, only_campaign if campaign else CS.View(cfg, scope), since=since,
                        from_start=from_start, as_json=not as_text, poll_s=poll_s,
                        types=list(types) or None,
                        **({"code_root": None} if no_code_watch else {}))
            except (KeyboardInterrupt, BrokenPipeError):
                pass
            return
        if do_follow:
            accept, scope = _follow_scope(cfg, reader, project, all_projects)
            _note(scope, types)
            sup = _herdr_supervisor(cfg) if reader == "conductor" else None
            conductor = reader == "conductor"
            result = None
            try:
                result = E.follow(cfg, reader, as_json=not as_text, poll_s=poll_s,
                         types=list(types) or None, from_start=from_start,
                         **({"code_root": None} if no_code_watch
                            else {"preflight": _preflight}),
                         **({"stop": sup.as_stop_hook()} if sup is not None else {}),
                         quiet=QT.enabled_for(cfg, reader) and not show_all,
                         ack=ack, uncommitted=conductor, replay_s=5 if conductor else 0,
                         accept=accept)
            except ValueError as e:
                raise click.ClickException(str(e))
            except (KeyboardInterrupt, BrokenPipeError):
                pass
            finally:
                if sup is not None:
                    sup.stop()
            if isinstance(result, E.Restart):
                _reexec(reader, result, as_json=not as_text)
            return
        scope = None if campaign else _scope(cfg, project, all_projects)
        keep = only_campaign if campaign else CS.View(cfg, scope) if scope.project else None
        try:
            E.sync(cfg)
        except E.EventsLocked as e:                 # SPEC-0695
            raise click.ClickException(str(e))
        evs = [] if tail == 0 else E.read_since(cfg, since or 0, types=list(types) or None,
                                                last=None if keep else tail)
        if keep:                                    # filtered before --tail
            evs = [e for e in evs if keep(e)]
        _note(scope, types, campaign)
        if tail:
            evs = evs[-tail:]
        if as_text:
            namer = WN.Cached(cfg)
            for ev in evs:
                console.print(R.queue_event(ev, namer), highlight=False)
            return
        _dump_json({"schema": "nw.events.v1", "events": evs})

    @queue_group.command("conduct-status")
    @click.option("--json", "as_json", is_flag=True, help="emit nw.conduct.status.v1 JSON")
    @click.pass_obj
    def queue_conduct_status(cfg, as_json):
        """One-call situation report for a woken conductor: lease, slots, parked items,
        active work, unanswered conductor mail, recent events."""
        st = conduct_status(cfg)
        if as_json:
            _dump_json(st)
            return
        lease = st["lease"]
        lease_txt = (f"runner pid {lease['pid']} (heartbeat {lease['heartbeat_age_s']}s)"
                     if lease["held"] else "[red]runner not running[/]")
        cond = f"conductor pid {st['conductor_pid']}" if st["conductor_pid"] else \
            "[yellow]no conductor armed[/]"
        c = st["counts"]
        console.print(f"[bold]Conduct status[/] · {lease_txt} · {cond} · "
                      f"{st['slots']['text']} · queued {c['queued']} · parked {c['parked']}")
        console.print(CR.status_line(st["role"]), markup=False, highlight=False)
        if st["stewards"]:
            console.print("stewards: " + ", ".join(
                f"{s['address']} (pid {s['pid']}, lag {s['lag']})" for s in st["stewards"]),
                highlight=False)
        else:
            console.print("stewards: [dim]none armed[/]")
        if st.get("herdr_watch"):
            from . import herdr_autowatch as AW
            console.print(AW.status_line(st["herdr_watch"]), highlight=False)
        if st.get("dashboard"):
            from rich.markup import escape
            from .dashboard import lifecycle as LC
            d = st["dashboard"]
            line = escape(LC.brief_line(d))
            console.print(line if d["ok"] and d["active"] is not False else f"[yellow]{line}[/]",
                          highlight=False)
        else:
            console.print("dashboard: [dim]not installed (nw dashboard install)[/]")
        namer = WN.Namer(cfg)
        stacked = console.width < WN.STACK_BELOW

        def cell(cid):
            return WN.campaign_cell(namer, cid, stacked=stacked) if cid else "-"

        if st["parked"]:
            t = Table(title="Parked")
            t.add_column("campaign", no_wrap=True)
            for col in ("reason", "detail", "cost"):
                t.add_column(col)
            for p in st["parked"]:
                park = p["park"] or {}
                t.add_row(cell(p["campaign"]), str(park.get("reason")),
                          str(park.get("detail") or "")[:60], f"${p['cost_usd']:.2f}")
            console.print(t)
        if st["unanswered_mail"]:
            t = Table(title="Unanswered conductor mail")
            for col in ("id", "from", "kind", "campaign", "text"):
                t.add_column(col, no_wrap=col == "campaign")
            for m in st["unanswered_mail"]:
                t.add_row(str(m.get("id")), str(m.get("from")), str(m.get("kind")),
                          cell(m.get("campaign")) if m.get("campaign") else "",
                          str(m.get("text") or "")[:70])
            console.print(t)
        if st["recent_events"]:
            t = Table(title="Recent events")
            for col in ("#", "type", "campaign", "data"):
                t.add_column(col, no_wrap=col == "campaign")
            for ev in st["recent_events"]:
                data = " ".join(f"{k}={v}" for k, v in (ev.get("data") or {}).items()
                                if v not in (None, "", []))
                t.add_row(str(ev["id"]), ev["type"], cell(ev.get("campaign")), data[:70])
            console.print(t)

    @queue_group.command("wakeups")
    @click.option("--since", default=None, help="first day, YYYY-MM-DD (inclusive)")
    @click.option("--until", default=None, help="last day, YYYY-MM-DD (inclusive)")
    @click.option("--reader", default="conductor", show_default=True)
    @click.option("--json", "as_json", is_flag=True, help="emit nw.conductor.wakeups.v1 JSON")
    @click.pass_obj
    def queue_wakeups(cfg, since, until, reader, as_json):
        """Conductor wakeups (SPEC-0300): lines delivered vs events held, per merge."""
        try:
            rep = QT.wakeups_report(cfg, since=since, until=until, reader=reader)
        except ValueError as e:
            raise click.UsageError(str(e))
        if as_json:
            _dump_json(rep)
            return
        per = rep["wakeups_per_merge"]
        console.print(f"[bold]Wakeups[/] ({reader}) · delivered {rep['delivered']} "
                      f"(digests {rep['digests']}) · held {rep['held']} · merges {rep['merges']}"
                      f" · per merge {'-' if per is None else per}", highlight=False)
        if rep["by_type"]:
            t = Table(title="By type")
            for col in ("type", "wake", "hold"):
                t.add_column(col)
            for typ, row in sorted(rep["by_type"].items(), key=lambda kv: str(kv[0])):
                t.add_row(str(typ), str(row["wake"]), str(row["hold"]))
            console.print(t)

    @queue_group.command("followers")
    @click.option("--json", "as_json", is_flag=True, help="emit nw.queue.followers.v1 JSON")
    @click.pass_obj
    def queue_followers(cfg, as_json):
        """Who is armed: every event/mailbox reader with its live pid, cursor, lag and age."""
        rows = E.followers(cfg)
        if as_json:
            _dump_json({"schema": "nw.queue.followers.v1", "followers": rows})
            return
        if not rows:
            console.print("[dim]no followers[/]")
            return
        t = Table(title="Followers")
        for col in ("reader", "kind", "pid", "cursor", "lag", "cursor age"):
            t.add_column(col)
        for r in rows:
            lag = f"[yellow]{r['lag']}[/]" if r["lag"] > 0 else str(r["lag"])
            t.add_row(r["reader"], r["kind"], str(r["pid"]) if r["held"] else "[dim]not armed[/]",
                      str(r["after"]), lag, _dur(r["cursor_age_s"]))
        console.print(t)

    return queue_group
