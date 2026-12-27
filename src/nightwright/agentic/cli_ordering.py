"""SPEC-0741: `nw queue order` — the suggested queue order changes, with a time estimate
(SPEC-0749): `list` computes and shows, writing nothing; `apply`, `dismiss` and `stats` work on
the record (SPEC-0751)."""
from __future__ import annotations

import json
import shlex

import click

from .. import completion as C
from ..console import console
from . import ordering_facts as F
from . import ordering_store as ST

SCHEMA = "nw.queue.order.v1"
APPLY_SCHEMA = "nw.queue.order.apply.v1"
DISMISS_SCHEMA = "nw.queue.order.dismiss.v1"
STATS_SCHEMA = "nw.queue.order.stats.v1"


def _view(cfg, project) -> dict:
    unread = []
    try:
        rec = ST.load(cfg)                          # no lock, no write
    except ST.RecordError as e:
        rec, unread = None, [f"{e} (computed without it: dismissed results show)"]
    facts, found = ST.compute(cfg, rec)
    problems = unread + list(facts["problems"])
    if project:                                     # a project with no campaign has settings too
        problems += [p for p in F.mode_for(cfg, project)[1] if p not in problems]
    return {"schema": SCHEMA, "problems": problems,
            **{key: [r for r in rows if not project or r["project"] == project]
               for key, rows in found.items()}}


def _command(result: dict) -> str:
    if move := result["edit"].get("prioritize"):
        return f"nw queue prioritize {shlex.quote(move['campaign'])} {move['priority']}"
    wait = result["edit"]["add_wait"]
    return f"nw queue after {shlex.quote(wait['campaign'])} --add {shlex.quote(wait['ref'])}"


def _print(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _minutes(seconds) -> str:
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m"


def _estimate_text(estimate) -> str:
    if estimate is None:
        return "estimate: none"
    return f"estimate: {_minutes(estimate['before_s'])} -> {_minutes(estimate['after_s'])}"


def _echo(result: dict) -> None:
    mark = " (never automatic)" if result["never_automatic"] else ""
    mark += " (locked)" if result.get("locked") else ""
    _print(f"{result['id']}  {result['rule']}  {result['target']} <- {result['other']}{mark}")
    _print(f"    {result['reason']}")


def _dump_json(view: dict) -> None:
    click.echo(json.dumps(view, indent=2, ensure_ascii=False))


def _show(cfg, project, as_json) -> None:
    view = _view(cfg, project)
    if as_json:
        _dump_json(view)
        return
    _echo_problems(view["problems"])
    if not view["suggestions"]:
        _print("no suggestions")
    for result in view["suggestions"]:
        _echo(result)
        _print(f"    {_estimate_text(result['estimate'])}")
        _print(f"    {_command(result)}")
    if view["notices"]:
        _print("\nnotices:")
        for result in view["notices"]:
            _echo(result)


def _echo_problems(problems) -> None:
    for problem in problems:
        _print(problem if problem.startswith(ST.UNREADABLE) else f"setting: {problem}")


def _actor(cfg, by) -> str:
    from .cli_queue import _actor as actor          # lazy: cli_queue imports this module
    try:
        return actor(cfg, by)
    except ValueError as e:
        raise click.ClickException(str(e))


def _echo_items(items) -> None:
    for item in items:
        edit = f"  {item['target']}" if "target" in item else ""
        edit += f" <- {item['other']}" if item.get("other") else ""
        reason = f": {item['reason']}" if item.get("reason") else ""
        _print(f"{item['id']}{edit}  {item['status']}{reason}")


def _options(fn):
    fn = click.option("--json", "as_json", is_flag=True, help=f"emit {SCHEMA} JSON")(fn)
    return click.option("--project", default=None, shell_complete=C.complete_project,
                        help="only this project's campaigns")(fn)


def attach(queue_group):
    """Register `order` on the `queue` group."""

    @queue_group.group("order", invoke_without_command=True)
    @_options
    @click.pass_context
    def queue_order(ctx, project, as_json):
        """Suggested waits and priority changes (SPEC-0741, SPEC-0749), from known facts.

        \b
        nw queue order [list] [--project P] [--json]    (writes nothing)
        nw queue order apply [ID...] [--yes]            (SPEC-0751, as are the next two)
        nw queue order dismiss ID...
        nw queue order stats [--project P] [--json]"""
        if ctx.invoked_subcommand is None:
            _show(ctx.obj, project, as_json)
        elif project or as_json:
            raise click.UsageError("give --project and --json after `list`")

    @queue_order.command("list")
    @_options
    @click.pass_obj
    def queue_order_list(cfg, project, as_json):
        """List the suggestions, and the notices apart."""
        _show(cfg, project, as_json)

    @queue_order.command("apply")
    @click.argument("ids", nargs=-1, shell_complete=C.complete_order_result_id)
    @_options
    @click.option("--yes", "do_write", is_flag=True, help="apply (default is dry-run)")
    @click.option("--by", default=None, shell_complete=C.complete_actor,
                  help="who acts (default: $NW_MAILBOX_ADDR, then human)")
    @click.option("--why", default=None, metavar="TEXT", help="why, recorded with the edit")
    @click.option("--for-human", "for_human", is_flag=True,
                  help="relaying a person's order: automatic reordering leaves it alone")
    @click.pass_obj
    def queue_order_apply(cfg, ids, project, as_json, do_write, by, why, for_human):
        """Apply suggestions to QUEUED campaigns (SPEC-0751; dry-run unless --yes).

        Without IDs, every current suggestion but the never automatic and locked ones."""
        actor = _actor(cfg, by)
        try:
            out = ST.apply(cfg, ids, project=project, write=do_write, by=actor, why=why,
                           for_human=for_human)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": APPLY_SCHEMA, **out, "by": actor, "written": do_write})
        else:
            _echo_problems(out["problems"])
            _echo_items(out["items"])
            if not out["items"]:
                _print("no suggestions")
            elif not do_write:
                _print("dry run: nothing written (pass --yes)")
        if any(item["status"] == "refused" for item in out["items"]):
            raise SystemExit(1)

    @queue_order.command("dismiss")
    @click.argument("ids", nargs=-1, required=True, shell_complete=C.complete_order_result_id)
    @click.option("--by", default=None, shell_complete=C.complete_actor,
                  help="who acts (default: $NW_MAILBOX_ADDR, then human)")
    @click.option("--json", "as_json", is_flag=True, help=f"emit {DISMISS_SCHEMA} JSON")
    @click.pass_obj
    def queue_order_dismiss(cfg, ids, by, as_json):
        """Keep results away until their deciding facts change (SPEC-0751)."""
        actor = _actor(cfg, by)
        try:
            items = ST.dismiss(cfg, ids, by=actor)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": DISMISS_SCHEMA, "items": items, "by": actor})
        else:
            _echo_items(items)
        if any(item["status"] == "refused" for item in items):
            raise SystemExit(1)

    @queue_order.command("stats")
    @_options
    @click.pass_obj
    def queue_order_stats(cfg, project, as_json):
        """Count the recorded results by rule and status (SPEC-0751)."""
        try:
            out = ST.stats(cfg, project)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": STATS_SCHEMA, **out})
            return
        for rule, counts in [*out["rules"].items(), ("total", out["totals"])]:
            _print(f"{rule}  " + "  ".join(f"{status} {n}" for status, n in counts.items()))
