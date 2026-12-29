"""`nw escalations list|show|answer|applied|withdraw` (SPEC-0232, SPEC-0235, SPEC-0766): the
human's view of escalation records."""
from __future__ import annotations

import os

import click
from rich.table import Table
from rich.text import Text

from .. import completion as C
from .. import identity as I
from .. import render as R
from .. import worknames as WN
from ..console import console
from ..report import _dump_json
from . import cli_scope as CS
from . import escalations as ESC
from . import events as E
from . import mailbox as M
from . import store


@C._soft
def complete_escalation_id(ctx, param, incomplete):
    return C._items([r["id"] for r in ESC.list_all(C._cfg_from_ctx(ctx))], incomplete)


def _answerer(cfg, esc_id, by, env) -> tuple[str | None, str | None]:
    """SPEC-0704: `(by, relayed_by)` of an answer. A human-only record defaults to the agent this
    session is (`$NW_MAILBOX_ADDR`, then its registered reader), so an agent never answers as the
    human; any other agent session answers for the human, as a relay."""
    from .cli_campaign import _session_reader
    if not ESC.human_only(ESC.read(cfg, esc_id)):
        return by, None
    me = None
    addr = (env.get("NW_MAILBOX_ADDR") or "").strip()
    if addr:
        try:
            me = M.validate_address(cfg, addr)
        except ValueError:
            pass
    sid = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if me in (None, "human") and sid:
        me = _session_reader(cfg, sid)
    if me not in (None, "human"):
        if by and by.strip() == "human":
            raise ValueError(f"this session is {me}, not the human; answer {esc_id} with "
                             f"--by {me} --human-said \"<the human's words>\"")
        return by or me, None
    human = not by or by.strip() == "human"
    return by, "agent:session" if human and env.get("CLAUDECODE") == "1" else None


@click.group("escalations")
def escalations_group():
    """Escalations to the human (SPEC-0232): questions the conductor could not decide.

    \b
    nw escalations list                open escalations
    nw escalations show ESC-0001       the question, options, recommendation and facts
    nw escalations answer ESC-0001 --choose 2 --yes     (or --text, or --waive/--attest)
    nw escalations answer ESC-0001 --auto --by conductor --yes   (a due one, SPEC-0425)
    nw escalations applied ESC-0001 --result "…" --yes   (no campaign: carried out)
    nw escalations withdraw ESC-0001 --reason "…" --yes
    """


def _age(rec, now) -> str:
    s = E._age_s(rec.get("created"), now)
    if s is None:
        return "?"
    return f"{int(s // 3600)}h" if s >= 3600 else f"{int(s // 60)}m" if s >= 60 else f"{int(s)}s"


def _print_work(cfg, namer, rec, label: str = "") -> None:
    """SPEC-0693: the tag and name line: the campaign's, else what the record carries. `label`
    precedes the subject of a question without a campaign (SPEC-0704)."""
    cid = rec.get("campaign")
    if not cid:                                         # without an idea or spec, only the tag
        if names := WN.record_names(cfg, rec):
            console.print(Text.assemble(label, WN.tag_and_name(names)))
    elif (names := namer.known(cid)) is not None:
        console.print(WN.tagged(names, cfg=cfg))
    elif names := WN.record_names(cfg, rec):             # campaign gone: the record's own
        console.print(WN.tag_and_name(names))


@escalations_group.command("list")
@click.option("--all", "show_all", is_flag=True, help="every status, not only open")
@click.option("--unapplied", "only_unapplied", is_flag=True,
              help="only the answered ones that are not yet applied")
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="only this project's records (default: the session's)")
@click.option("--all-projects", is_flag=True,
              help="every project (the conductor, or a caller that is not an agent)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.escalation.list.v1 JSON")
@click.pass_obj
def escalations_list(cfg, show_all, only_unapplied, project, all_projects, as_json):
    """Escalations, newest first: the open ones and those answered but not yet applied
    (--all for every status; --json without --all or --unapplied has the open ones only).

    A session sees its project's records, and a steward also those it asked (SPEC-0863)."""
    if project is not None and all_projects:
        raise click.UsageError("--project and --all-projects are exclusive")
    try:
        scope = CS.resolve(cfg, project=project, all_projects=all_projects)
    except ValueError as e:
        raise click.ClickException(str(e))
    recs = ESC.list_all(cfg)
    if only_unapplied:
        recs = [r for r in recs if ESC.unapplied(cfg, r)]
    elif not show_all:
        recs = [r for r in recs if r.get("status") == "open"
                or (not as_json and ESC.unapplied(cfg, r))]

    listed = len(recs)
    recs = [r for r in recs if CS.shows_record(scope, r)]
    line = scope.narrowed_note(hidden=listed - len(recs))
    if line:
        click.echo(line, err=True)

    def status(r):
        return "answered, not yet applied" if ESC.unapplied(cfg, r) else r.get("status", "?")

    if as_json:
        _dump_json({"schema": "nw.escalation.list.v1",
                    "escalations": I.with_identity(cfg, recs)})
        return
    if not recs:
        console.print("[dim]no escalations[/]" if show_all else
                      "[dim]no unapplied escalations[/]" if only_unapplied else
                      "[dim]no open escalations[/]")
        return
    import datetime as dt
    now = dt.datetime.now().astimezone()
    namer = WN.Namer(cfg)
    if console.width < WN.STACK_BELOW:                              # SPEC-0693: blocks
        for i, r in enumerate(recs):
            if i:
                console.print()
            console.print("  ".join((r["id"], status(r), _age(r, now),
                                     ESC.topic_of(r) or "-", ESC.auto_marker(r, now),
                                     f"options {len(r.get('options') or [])}")),
                          markup=False, highlight=False)
            cid = r.get("campaign")
            _print_work(cfg, namer, r)
            if cid:
                console.print(cid, markup=False, highlight=False)
            if ESC.unapplied(cfg, r):
                console.print(f"carried out by: {ESC.carrier_of(r)}", markup=False,
                              highlight=False)
            console.print(Text(str(r.get("question", ""))))
        return
    table = Table(title=f"Escalations  ({len(recs)} shown)")
    for col in ("id", "age", "campaign", "status", "topic", "auto", "question", "options"):
        table.add_column(col, max_width=60 if col == "question" else None, overflow="fold",
                         no_wrap=col in ("id", "status", "age", "topic", "auto", "campaign"))
    for r in recs:
        cid = r.get("campaign")
        if not cid:
            work = WN.tag_and_name(WN.record_names(cfg, r)) or "-"
        elif namer.known(cid) is not None:
            work = WN.campaign_cell(namer, cid, stacked=False)
        else:                                           # campaign gone: the record's own
            own = WN.tag_and_name(WN.record_names(cfg, r))
            work = Text(" ").join([own, Text(cid)]) if own else Text(cid)
        shown = status(r) + (f"\n{ESC.carrier_of(r)}" if ESC.unapplied(cfg, r) else "")
        table.add_row(r["id"], _age(r, now), work, shown,
                      ESC.topic_of(r) or "-", ESC.auto_marker(r, now),
                      r.get("question", ""), str(len(r.get("options") or [])))
    console.print(table)


@escalations_group.command("show")
@click.argument("esc_id", metavar="ID", shell_complete=complete_escalation_id)
@click.option("--json", "as_json", is_flag=True, help="emit the nw.escalation.v1 record")
@click.pass_obj
def escalations_show(cfg, esc_id, as_json):
    """One escalation in full."""
    try:
        rec = ESC.read(cfg, esc_id)
    except ValueError as e:
        raise click.ClickException(str(e))
    counts, why = ESC.human_decision(rec)
    if as_json:
        _dump_json({**I.with_identity(cfg, [rec])[0],
                    "human_decision": {"counts": counts, "why": why}})
        return
    console.print(Text.assemble((f"{rec['id']}  ", "bold"), (rec.get("status", "?"), "cyan"),
                                f"  by {rec.get('by')}  {rec.get('created')}"), highlight=False)
    if rec.get("campaign"):
        console.print(f"campaign: {rec['campaign']}", highlight=False)
    if rec.get("campaigns"):
        console.print(f"campaigns: {', '.join(rec['campaigns'])}", highlight=False)
    _print_work(cfg, WN.Namer(cfg), rec, label="about: ")
    if len(ESC.askers(rec)) > 1:
        console.print(f"asked by: {', '.join(ESC.askers(rec))}", highlight=False)
    console.print(f"\n{rec['question']}\n", highlight=False)
    for o in rec.get("options") or []:
        mark = "  (recommended)" if o["n"] == rec.get("recommendation") else ""
        console.print(f"  {o['n']}. {o['label']}{mark}", highlight=False)
    if rec.get("facts"):
        console.print("\nfacts:")
        for f in rec["facts"]:
            console.print(f"  - {f}", highlight=False)
    park = rec.get("park")
    if park:
        console.print(f"\npark: {park.get('escalated_from') or '(none)'} → "
                      f"{park.get('resume_to')}  [{park.get('mode')}]", highlight=False)
    if rec.get("answer"):
        a = rec["answer"]
        console.print(f"\nanswered by {rec.get('answered_by')} at {rec.get('answered_at')}: "
                      f"{ESC.summarize(a)}", highlight=False)
        relay = ESC.relay_note(a, rec.get("answered_by"))
        if relay:
            console.print(Text(relay), highlight=False)
    console.print(Text(f"\nhuman decision: {'yes' if counts else 'no'} — {why}"), highlight=False)
    if rec.get("answer"):
        console.print(Text(f"answered from: {ESC.answered_from(rec)}"), highlight=False)
    console.print(f"carried out by: {ESC.carrier_of(rec)}", highlight=False)
    done = rec.get("apply")
    if ESC.unapplied(cfg, rec):
        console.print("answered, not yet applied", highlight=False)
    elif rec.get("status") == "answered" and isinstance(done, dict):
        console.print(Text(f"applied by {done.get('applied_by')} at {done.get('applied_at')}: "
                           f"{done.get('result')}"), highlight=False)
    auto = rec.get("auto") if isinstance(rec.get("auto"), dict) else None
    console.print(f"\ntopic: {ESC.topic_of(rec) or '-'}  auto: "
                  + (f"{'eligible' if auto['eligible'] else 'not eligible'} ({auto.get('why')})"
                     + (f", due {auto['due_at']}" if auto.get("due_at") else "")
                     + (f", announced {auto['announced_at']}" if auto.get("announced_at") else "")
                     if auto else "none (predates SPEC-0425 timeouts)"), highlight=False)
    if (rec.get("answer") or {}).get("auto"):
        alt = next((o["n"] for o in rec.get("options") or []
                    if o["n"] != rec["answer"].get("choice")), "N")
        console.print(f"auto-applied: reverse with nw escalations answer {rec['id']} "
                      f"--choose {alt} --yes", highlight=False)
    for h in rec.get("answer_history") or []:
        ha = h.get("answer") or {}
        console.print(f"earlier answer by {h.get('answered_by')} at {h.get('answered_at')}"
                      f"{' (auto, reversed)' if ha.get('auto') else ''}: "
                      f"{ESC.summarize(ha) if ha else '?'}", highlight=False)
    if rec.get("withdrawn"):
        w = rec["withdrawn"]
        console.print(f"\nwithdrawn by {w.get('by')}: {w.get('reason')}", highlight=False)


@escalations_group.command("answer")
@click.argument("esc_id", metavar="ID", shell_complete=complete_escalation_id)
@click.option("--choose", default=None, help="an option: its number or its label")
@click.option("--text", default=None, help="a free-text answer")
@click.option("--waive", "waive", multiple=True,
              help="override: a finding id of the stored review (any severity); repeatable")
@click.option("--attest", "attest", multiple=True,
              help="override: an AC finding id (<persona>#ac<j>) or text of an unmet AC "
                   "as met; repeatable")
@click.option("--reason", default=None, help="why (required with --waive / --attest)")
@click.option("--note", default=None, help="optional free text kept with the answer")
@click.option("--by", default=None,
              help="who answers: human | conductor | steward:<Project> (default: human; on a "
                   "human-only question $NW_MAILBOX_ADDR, then this session's reader, then human)")
@click.option("--human-said", "human_said", default=None,
              help="the human's own words, when an agent relays the answer; required for an "
                   "agent on a human-only question (SPEC-0704)")
@click.option("--auto", "auto", is_flag=True,
              help="the conductor applies the recommendation of a due, eligible escalation "
                   "(SPEC-0425; needs --by conductor)")
@click.option("--yes", "do_write", is_flag=True, help="apply (default is dry-run)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.escalation.answer.v1 JSON")
@click.pass_obj
def escalations_answer(cfg, esc_id, choose, text, waive, attest, reason, note, by, human_said,
                       auto, do_write, as_json):
    """Answer an open escalation. Records the answer and wakes whoever applies it: the conductor,
    or the steward that asked a question without a campaign. A campaign stays PARKED until then.
    Exactly one form: --choose, --text, or --waive / --attest with --reason. An auto-applied answer (`--auto`, SPEC-0425) may be reversed once
    by the human or a steward with a new answer."""
    try:
        relayed_by = None
        if not auto:
            by, relayed_by = _answerer(cfg, esc_id, by, os.environ)
        plan = ESC.plan_answer(cfg, esc_id, choose=choose, text=text, waive=waive,
                               attest=attest, reason=reason, note=note, by=by, auto=auto,
                               human_said=human_said, relayed_by=relayed_by,
                               origin=ESC.local_origin(cfg))
        done = ESC.apply_answer(cfg, plan) if do_write else {}
    except ESC.AnswerFormError as e:
        raise click.UsageError(str(e))
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    ev_err = done.get("event_error")
    if ev_err:
        R.warn(f"escalation_answered event not written: {ev_err}; the conductor was not woken")
    mail_err = done.get("mail_error")
    if mail_err:
        R.warn(f"the asker was not mailed: {mail_err}")
    if as_json:
        _dump_json({"schema": "nw.escalation.answer.v1", "id": esc_id,
                    "campaign": plan["campaign"], "by": plan["by"],
                    "answer": plan["answer"], "summary": plan["summary"],
                    "override": plan["override"], "auto": bool(plan.get("auto")),
                    "reverses": plan.get("reverses"), "written": bool(do_write),
                    **({"event_error": ev_err} if ev_err else {}),
                    **({"mail_error": mail_err} if mail_err else {})})
        return
    console.print(f"{esc_id}: {plan['question']}", highlight=False)
    for o in plan["options"]:
        console.print(f"  {o['n']}. {o['label']}", highlight=False)
    rows = {"campaign": plan["campaign"], "by": plan["by"], "answer": plan["summary"]}
    relay = ESC.relay_note(plan["answer"], plan["by"])
    if relay:
        rows["relay"] = relay
    if plan.get("reverses"):
        rows["reverses"] = f"auto answer: {ESC.summarize(plan['reverses'])}"
    ov = plan["override"]
    if ov:
        for w in ov["waive"]:
            rows[f"waive {w['id']}"] = f"{w['severity']} {w['title']}"
        for a in ov["attest"]:
            rows[f"attest {len(rows)}"] = f"{a}  (covers: {'; '.join(ov['reach'][a])})"
        for a in ov["implicitly_attested"]:
            rows[f"implicitly attested {len(rows)}"] = a
    console.print(R.plan(f"answer {esc_id}", rows), highlight=False)
    if not do_write:
        console.print("[yellow]not written — re-run with --yes to commit[/]")
        return
    if plan.get("reverses"):
        console.print(f"[green]✓[/] {esc_id} answered; reverses the auto answer — the "
                      f"conductor undoes what it can, then applies this one")
    elif plan.get("auto"):
        console.print(f"[green]✓[/] {esc_id} auto-applied; the human was mailed and notified")
    else:
        console.print(f"[green]✓[/] {esc_id} answered; {plan['actor']} applies it",
                      highlight=False)


@escalations_group.command("applied")
@click.argument("esc_id", metavar="ID", shell_complete=complete_escalation_id)
@click.option("--result", required=True, help="what was done (or why nothing was)")
@click.option("--by", default=None, shell_complete=C.complete_actor,
              help="who records it: the carrier or human (default: this session's address when "
                   "it is the conductor or a steward, else human)")
@click.option("--yes", "do_write", is_flag=True, help="apply (default is dry-run)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.escalation.applied.v1 JSON")
@click.pass_obj
def escalations_applied(cfg, esc_id, result, by, do_write, as_json):
    """Record that an answer was carried out (SPEC-0766); for a record with a campaign only one
    that leaves it parked, while it is still parked on it (SPEC-0821)."""
    try:
        plan = ESC.plan_applied(cfg, esc_id, result=result, by=by)
        if do_write:
            ESC.apply_applied(cfg, plan)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    if as_json:
        _dump_json({"schema": "nw.escalation.applied.v1", **plan, "written": bool(do_write)})
        return
    console.print(R.plan(f"applied {esc_id}", {"by": plan["by"], "carrier": plan["carrier"],
                                               "result": plan["result"]}), highlight=False)
    if not do_write:
        console.print("[yellow]not written — re-run with --yes to commit[/]")
        return
    console.print(f"[green]✓[/] {esc_id} recorded as applied", highlight=False)


@escalations_group.command("withdraw")
@click.argument("esc_id", metavar="ID", shell_complete=complete_escalation_id)
@click.option("--reason", required=True, help="why the escalation is no longer needed")
@click.option("--from", "frm", default=None,
              help="who withdraws (default: $NW_MAILBOX_ADDR, then conductor)")
@click.option("--yes", "do_write", is_flag=True, help="apply (default is dry-run)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.escalation.withdraw.v1 JSON")
@click.pass_obj
def escalations_withdraw(cfg, esc_id, reason, frm, do_write, as_json):
    """Withdraw an open escalation. The campaign stays PARKED (human_decision): resume it
    with `nw queue resume`."""
    try:
        plan = ESC.plan_withdraw(cfg, esc_id, reason=reason,
                                 by=frm or os.environ.get("NW_MAILBOX_ADDR") or "conductor")
        by, rec = plan["by"], ESC.read(cfg, esc_id)
        if do_write:
            rec = ESC.apply_withdraw(cfg, plan)
            rec.pop("campaign_state", None)
            if rec.get("mail_error"):
                R.warn(f"the asker was not mailed: {rec['mail_error']}")
    except ValueError as e:
        raise click.ClickException(str(e))
    cid = rec.get("campaign")
    try:
        st = store.read_state(cfg, cid) if cid else {}
    except (ValueError, OSError):
        st = {}
    cstate = st.get("state")
    hint = None
    if cid and cstate == "PARKED" and (st.get("park") or {}).get("reason") == "human_decision":
        hint = f"{cid} is still PARKED (human_decision); resume it: nw queue resume {cid} --yes"
    if as_json:
        _dump_json({"schema": "nw.escalation.withdraw.v1", "escalation": rec, "reason": reason,
                    "by": by, "campaign_state": cstate, "hint": hint,
                    "written": bool(do_write)})
        return
    console.print(R.plan(f"withdraw {esc_id}", {"campaign": cid, "reason": reason, "by": by}),
                  highlight=False)
    if not do_write:
        console.print("[yellow]not written — re-run with --yes to commit[/]")
        return
    console.print(f"[green]✓[/] {esc_id} withdrawn")
    if hint:
        console.print(hint, highlight=False)
