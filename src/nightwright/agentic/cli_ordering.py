"""SPEC-0741: `nw queue order` — the suggested queue order changes, with a time estimate
(SPEC-0749). Computes and shows; writes nothing."""
from __future__ import annotations

import json
import shlex

import click

from .. import completion as C
from ..console import console
from . import ordering as O
from . import ordering_facts as F

SCHEMA = "nw.queue.order.v1"


def _view(cfg, project) -> dict:
    facts, schedule = F.gather(cfg)
    found = O.compute(facts, schedule)
    problems = list(facts["problems"])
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
    for problem in view["problems"]:
        _print(f"setting: {problem}")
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
        Writes nothing.

        \b
        nw queue order [list] [--project P] [--json]"""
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
