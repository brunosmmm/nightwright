"""`nw mailbox send|follow|list|thread` (SPEC-0183): conductor <-> steward messaging."""
from __future__ import annotations

import os
import subprocess
import sys

import click
from rich.table import Table
from rich.text import Text

from . import cli_constants as K
from .. import completion as C
from .. import render as R
from .. import worknames as WN
from ..console import console
from ..report import _dump_json
from . import federation as FED
from . import hosts as H
from . import mailbox as M
from . import store as S


@C._soft
def complete_address(ctx, param, incomplete):
    """Mailbox addresses: conductor, human, steward:<each project>."""
    return C._items(M.known_addresses(C._cfg_from_ctx(ctx)), incomplete)


@click.group("mailbox")
def mailbox_group():
    """Conductor <-> steward mailbox (SPEC-0183): file-based inboxes with cursors.

    \b
    nw mailbox send --to steward:Meta-Tools --kind question "why parked?"
    nw mailbox follow --to conductor        one JSON line per new message (Monitor)
    nw mailbox list --to conductor --unanswered
    """


@mailbox_group.command("send")
@click.option("--to", "to", required=True, shell_complete=complete_address,
              help="recipient: conductor | human | steward:<Project> "
                   "(with hosts enrolled: human@<host> | steward:<Project>@<host>)")
@click.option("--from", "frm", default=None, shell_complete=complete_address,
              help="sender (default: $NW_MAILBOX_ADDR)")
@click.option("--kind", type=click.Choice(K.MAILBOX_KINDS), default="info", show_default=True)
@click.option("--campaign", "campaign_ids", multiple=True, shell_complete=C.complete_campaign_id,
              help="campaign this message is about (repeatable; --action takes one)")
@click.option("--cause", default=None,
              help="question to a steward: a short slug for what went wrong")
@click.option("--option", "options", multiple=True,
              help="question to a steward, or --needs-user yes: an answer the human could choose "
                   "(repeatable)")
@click.option("--recommend", type=int, default=None,
              help="question to a steward, or --needs-user yes: the number of the recommended "
                   "--option")
@click.option("--needs-user", "needs_user", type=click.Choice(["yes", "no"]), default=None,
              help="steward reply about a parked campaign (required): does it wait for the user? "
                   "yes opens a card for the human")
@click.option("--no-campaign", is_flag=True,
              help="do not infer a campaign from --re or the text")
@click.option("--action", "action", type=click.Choice(["park", "resume"]), default=None,
              help="ask the host runner to park/resume --campaign (steward:<P>@<host> only)")
@click.option("--reason", default="", help="the park reason or resume note (with --action)")
@click.option("--re", "re_", default=None, help="message id this replies to")
@click.option("--no-reply", is_flag=True, help="no reply expected (default for answer/info)")
@click.option("--json", "as_json", is_flag=True, help="emit the nw.message.v1 envelope")
@click.argument("text", nargs=-1, required=True)
@click.pass_obj
def mailbox_send(cfg, to, frm, kind, campaign_ids, cause, options, recommend, needs_user,
                 no_campaign, action, reason, re_, no_reply, as_json, text):
    """Append a message to TO's inbox (mail to the conductor also wakes its event stream).
    Without --campaign the campaign of the --re message, or the one campaign the text names, is
    stamped (SPEC-0431). An explicit --campaign, including an empty one, is stored as given.
    --no-campaign skips inference and conflicts with --campaign. A steward's reply to the conductor
    about a parked campaign needs --needs-user yes|no (SPEC-0769)."""
    frm = frm or os.environ.get("NW_MAILBOX_ADDR")
    if not frm:
        raise click.UsageError("sender required: pass --from or set NW_MAILBOX_ADDR")
    campaign = campaign_ids[0] if campaign_ids else None
    campaigns = list(dict.fromkeys(c for c in campaign_ids if c))
    if campaign is not None and no_campaign:
        raise click.UsageError("--no-campaign conflicts with --campaign")
    body = " ".join(text)
    if reason and not action:
        raise click.UsageError("--reason needs --action")
    remote = "@" in to and bool(H.load(cfg))
    steward = to.strip().lower().startswith("steward:") and not remote
    question = steward and kind == "question"
    if cause and not question:
        raise click.UsageError("--cause needs --kind question to steward:<Project>")
    if (options or recommend is not None) and not (question or needs_user == "yes"):
        raise click.UsageError("--option and --recommend need --kind question to "
                               "steward:<Project>, or --needs-user yes")
    reply = (not remote and to.strip() == "conductor" and (kind == "answer" or bool(re_))
             and frm.strip().lower().startswith("steward:") and "@" not in frm)
    if needs_user and not reply:
        raise click.UsageError("--needs-user needs a reply: --kind answer or --re, from "
                               "steward:<Project> to conductor")
    if any(not o.strip() for o in options):
        raise click.UsageError("empty --option")
    if recommend is not None:
        from . import escalations as ESC
        try:
            ESC._check_recommend(recommend, [{"n": i} for i, _ in enumerate(options, 1)])
        except ValueError as e:
            raise click.UsageError(str(e))
    if len(campaigns) > 1 and (action or remote):
        raise click.UsageError("--action and a remote address take exactly one --campaign")
    act = None
    if action:                             # SPEC-0533: the host runner runs it from its tick
        if not campaign or no_campaign:
            raise click.UsageError("--action needs --campaign (and not --no-campaign)")
        if not remote:
            raise click.UsageError("--action needs a remote address "
                                   "(steward:<Project>@<host>) and an enrolled host")
        act = {"verb": action, "campaign": campaign, "reason": reason}
    if remote:          # SPEC-0532: only an explicit @<host> leaves this machine
        try:
            frm = M.validate_address(cfg, frm)
            rec = FED.enqueue_remote(cfg, to=to, frm=frm, text=body, kind=kind,
                                     campaign=campaign, re=re_,
                                     needs_reply=False if no_reply else None, action=act)
        except (ValueError, OSError) as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json(rec)
            return
        console.print(f"queued {rec['msg_uid']} → {rec['to']}@{to.rpartition('@')[2]}",
                      highlight=False)
        return
    project, parked = None, []
    if reply:                               # SPEC-0769: checked before anything is written
        try:
            frm = M.validate_address(cfg, frm)
        except ValueError as e:
            raise click.ClickException(str(e))
        project = frm.partition(":")[2]
        parked = _parked_of_reply(cfg, project, campaigns, re_, body, no_campaign)
        _check_needs_user(needs_user, parked, body)
    campaign_from = None
    if campaign is None and not no_campaign:
        replied = M.find_message(cfg, re_) if re_ else None
        re_campaign = replied.get("campaign") if replied else None
        # inherit only a campaign whose state is a JSON object inside the campaigns root
        # (missing, unreadable, non-object, or a path outside the store falls through)
        if S.campaign_state(cfg, re_campaign) is None:
            re_campaign = None
        if re_campaign:
            campaign, campaign_from = re_campaign, "re"
        else:
            campaign = S.sole_campaign_named(cfg, body)
            campaign_from = "text" if campaign else None
    asked = None
    if needs_user == "yes":                 # the record first: no mail without its card
        from . import steward_questions as SQ
        try:
            asked = SQ.asks(cfg, project, parked, text=body, re_=re_, options=options,
                            recommend=recommend)
        except (ValueError, OSError) as e:
            raise click.ClickException(f"could not open the escalation: {e}; no mail was sent")
    try:
        rec = M.send(cfg, to=to, frm=frm, text=body, kind=kind, campaign=campaign,
                     re=re_, needs_reply=False if no_reply else None,
                     campaign_from=campaign_from,
                     campaigns=campaigns if len(campaigns) > 1 else None, cause_key=cause,
                     options=list(options), recommendation=recommend, needs_user=needs_user,
                     covered_by=asked and asked["covered_by"],
                     covered_campaigns=asked and asked["covered_campaigns"])
    except (ValueError, OSError) as e:
        ids = ", ".join(asked["escalations"]) if asked else ""
        raise click.ClickException(
            f"{e}; {ids} was written for this reply: send it again to join it" if ids else str(e))
    reader = None
    if rec["to"].startswith("steward:") and kind in ("question", "request"):
        from . import events as E
        if E.reader_holder(cfg, f"mailbox:{rec['to']}") is None:      # SPEC-0718: say so now
            from . import steward_wake as SW
            woken, why = SW.wake(cfg, rec["to"], rec["id"])
            reader = {"followed": False, "woken": woken, "why": why}
    if as_json:
        _dump_json({**rec, **({"reader": reader} if reader else {}),
                    **({"escalations": asked["escalations"]} if asked else {})})
        return
    console.print(f"[green]✓[/] {rec['id']}  {rec['kind']} → {rec['to']}"
                  + (f" \\[{campaign}, inferred from {campaign_from}]" if campaign_from else ""),
                  highlight=False)
    if asked:
        ids = ", ".join(asked["escalations"])
        by = f" ({asked['covered_by']} already asks)" if asked["covered_by"] else ""
        console.print(f"needs you: {ids}" if ids else
                      f"no card opened or joined: every campaign is already covered{by}",
                      markup=False, highlight=False, soft_wrap=True)
    if reader:
        console.print(f"nobody is following {rec['to']}\n"
                      f"{'woken' if reader['woken'] else 'not woken'}: {reader['why']}",
                      markup=False, highlight=False, soft_wrap=True)


_WAITING = ("asking the user", "waiting for the user")


def _parked_of_reply(cfg, project, campaigns, re_, body, no_campaign) -> list:
    """The PARKED campaigns of `project` that a steward's reply is about (SPEC-0769 §1): the
    --campaign values and those of the --re message, else the one the text names."""
    from . import queue as Q
    replied = (M.find_message(cfg, re_) if re_ else None) or {}
    more = replied.get("campaigns")
    named = [*campaigns, replied.get("campaign"), *(more if isinstance(more, list) else [])]
    named = list(dict.fromkeys(c for c in named if isinstance(c, str) and c))
    if not named and not no_campaign:
        named = [c for c in [S.sole_campaign_named(cfg, body)] if c]
    out = []
    for cid in named:
        st = S.campaign_state(cfg, cid)
        if st and st.get("state") == "PARKED" \
                and (st.get("project") or Q.INTERNAL_PROJECT) == project:
            out.append(cid)
    return out


def _check_needs_user(needs_user, parked, body) -> None:
    if parked and not needs_user:
        raise click.UsageError(
            f"a reply about a parked campaign ({', '.join(parked)}) needs --needs-user yes or "
            "--needs-user no: does it wait for the user?")
    said = " ".join(body.split()).casefold()
    if needs_user == "no" and any(p in said for p in _WAITING):
        raise click.UsageError("the text says it waits for the user: send --needs-user yes")
    if needs_user == "yes" and not parked:
        raise click.UsageError("--needs-user yes needs a reply about a parked campaign of this "
                               "project (--campaign or --re)")
    if needs_user == "yes" and not body.strip():
        raise click.UsageError("empty message text")


PREFLIGHT_TIMEOUT_S = 60


def _preflight(addr) -> bool:
    """SPEC-0792 §4: the code on disk loads, reads the config and lists `addr`'s inbox (which
    moves no cursor). The same environment and root options as this process. `-P` keeps the
    session's directory off `sys.path`, as for the `nw` script."""
    argv = sys.argv[1:]
    root = argv[:argv.index("mailbox")] if "mailbox" in argv else []
    try:
        proc = subprocess.run([sys.executable, "-P", "-m", "nightwright", *root, "mailbox",
                               "list", "--to", addr, "--json"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=PREFLIGHT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


@mailbox_group.command("wake", hidden=True)
@click.option("--to", "to", required=True, shell_complete=complete_address)
@click.option("--json", "as_json", is_flag=True, help="print {woken, why} as JSON")
@click.option("--reason", type=click.Choice(["unwatched", "unread"]), default=None, hidden=True,
              help="the conductor's line (SPEC-0881); only TO `conductor` reads it")
@click.pass_obj
def mailbox_wake(cfg, to, as_json, reason):
    """Wake the steward session of TO whose mailbox nobody follows (SPEC-0792), or the
    conductor after a usage limit (SPEC-0881); run by the runner in a child process."""
    try:
        addr = M.validate_address(cfg, to)
    except ValueError as e:
        raise click.ClickException(str(e))
    from . import steward_wake as SW
    woken, why = SW.wake_unwatched(cfg, addr, reason)
    if as_json:
        _dump_json({"woken": woken, "why": why})
        return
    console.print(f"{'woken' if woken else 'not woken'}: {why}", markup=False, highlight=False)


@mailbox_group.command("follow")
@click.option("--to", "to", required=True, shell_complete=complete_address,
              help="inbox to follow")
@click.option("--json/--text", "as_json", default=True,
              help="JSON lines (default) or one-line summaries")
@click.option("--from-start", is_flag=True, help="new reader: start at the first message")
@click.option("--poll", "poll_s", type=float, default=2.0, show_default=True)
@click.option("--no-code-watch", is_flag=True,
              help="never restart or exit when nightwright's code changes (default: restart in "
                   "place and print `code_reloaded`, or print `code_changed` and exit 0 so the "
                   "Monitor owner re-arms)")
@click.pass_obj
def mailbox_follow(cfg, to, as_json, from_start, poll_s, no_code_watch):
    """Stream new messages for TO forever (one line each; cursor persisted; one follower
    per inbox). When nightwright's code changes it restarts itself and prints `code_reloaded`, or,
    when that is not safe, exits with a `code_changed` line."""
    try:
        result = M.follow(cfg, to, as_json=as_json, poll_s=poll_s, from_start=from_start,
                          **({"code_root": None} if no_code_watch
                             else {"preflight": _preflight}))
    except ValueError as e:
        raise click.ClickException(str(e))
    except KeyboardInterrupt:
        return
    if isinstance(result, M.Restart):
        _reexec(cfg, to, result.change, as_json)


def _reexec(cfg, to, change, as_json) -> None:
    """Start the follower again in this process (same pid and stdout, so the Monitor keeps
    running; the persisted cursor resumes). When that fails, say `code_changed` and return."""
    from . import events as E
    sys.stdout.flush()
    reader = f"mailbox:{M.validate_address(cfg, to)}"
    try:
        # SPEC-0888: says this is the same watch; there is no descriptor to hand over
        os.environ[E.RESUME_ENV] = f"{reader}:0:0"
        os.execv(sys.executable, [sys.executable, "-P", "-m", "nightwright", *sys.argv[1:]])
    except OSError:
        os.environ.pop(E.RESUME_ENV, None)
        sys.stdout.write(E.code_changed_line(reader, change, as_json=as_json))
        sys.stdout.flush()


@mailbox_group.command("list")
@click.option("--to", "to", required=True, shell_complete=complete_address,
              help="inbox to list")
@click.option("--unanswered", is_flag=True, help="only messages still needing a reply")
@click.option("--json", "as_json", is_flag=True, help="emit nw.mailbox.list.v1 JSON")
@click.pass_obj
def mailbox_list(cfg, to, unanswered, as_json):
    """Messages in TO's inbox."""
    try:
        addr = M.validate_address(cfg, to)
        msgs = M.unanswered(cfg, addr) if unanswered else M.read_inbox(cfg, addr)
    except ValueError as e:
        raise click.ClickException(str(e))
    if as_json:
        _dump_json({"schema": "nw.mailbox.list.v1", "to": addr, "unanswered": unanswered,
                    "messages": msgs})
        return
    namer = WN.Namer(cfg)
    if console.width < WN.STACK_BELOW:                              # SPEC-0693: blocks
        console.print(f"Mailbox {addr}  ({len(msgs)} shown)", markup=False, highlight=False)
        for msg in msgs:
            head = [msg["id"], msg["kind"], f"from={msg['from']}"]
            if msg.get("re"):
                head.append(f"re={msg['re']}")
            console.print()
            console.print("  ".join(head), markup=False, highlight=False)
            if cid := msg.get("campaign"):
                if names := namer.known(cid):
                    console.print(WN.tagged(names, cfg=cfg))
                console.print(cid, markup=False, highlight=False)
            console.print(Text(str(msg["text"])))
        return
    table = Table(title=f"Mailbox {addr}  ({len(msgs)} shown)")
    for col in ("id", "kind", "from", "campaign", "re", "text"):
        table.add_column(col, no_wrap=col == "campaign")
    for m in msgs:
        cid = m.get("campaign")
        table.add_row(m["id"], m["kind"], m["from"],
                      WN.campaign_cell(namer, cid, stacked=False) if cid else "",
                      m.get("re") or "", Text(str(m["text"])))
    console.print(table)


@mailbox_group.command("thread")
@click.argument("msg_id")
@click.option("--json", "as_json", is_flag=True, help="emit nw.mailbox.thread.v1 JSON")
@click.pass_obj
def mailbox_thread(cfg, msg_id, as_json):
    """A message and all its replies."""
    try:
        msgs = M.thread(cfg, msg_id)
    except ValueError as e:
        raise click.ClickException(str(e))
    if as_json:
        _dump_json({"schema": "nw.mailbox.thread.v1", "id": msg_id, "messages": msgs})
        return
    names = WN.Cached(cfg)
    for m in msgs:
        console.print(R.message(m, names), highlight=False)
