"""`nw idea care` (SPEC-0885, SPEC-0896): what nw closed, asks about and proposes; undo, keep,
accept and reject."""

from __future__ import annotations

import json

import click

from .. import completion as C
from ..console import console


def _print(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


@click.group("care", invoke_without_command=True)
@click.option("--project", "-p", default=None, shell_complete=C.complete_project,
              help="only this project's ideas")
@click.option("--json", "as_json", is_flag=True, help="machine-readable output")
@click.pass_context
def care_group(ctx, project, as_json):
    """List the ideas nw closed, the ones it asks about, its proposals and its flags."""
    if ctx.invoked_subcommand:
        return
    from . import idea_care as IC
    doc = IC.view(ctx.obj, project)
    if as_json:
        click.echo(json.dumps(doc, indent=2, ensure_ascii=False))
        return
    _print("Closed by nw:")
    for row in doc["closed"]:
        _print(f"  {row['idea']}  {row['date']}  {row['title']}\n"
                   f"    {row['by']} · evidence: {row['evidence']}\n    undo: {row['undo']}")
    _print("nw asks about:" if doc["asks"] else "nw asks about: nothing")
    for row in doc["asks"]:
        _print(f"  {row['idea']}  {row['class'].replace('_', ' ')}  {row['title']}\n"
                   f"    {row['evidence']}\n    {row['close']}\n    {row['keep']}")
    _print("Proposals:" if doc["proposals"] else "Proposals: none")
    for row in doc["proposals"]:
        value = f"{row['value']} {row['value_title']}".rstrip()
        _print(f"  {row['idea']}  {row['kind']}: {value}  ({row['title']})\n"
                   f"    {row['why']} · by {row['by']}\n    {row['accept']}\n    {row['reject']}")
    _print("Flags:" if doc["flags"] else "Flags: none")
    for row in doc["flags"]:
        if row["kind"] == "duplicate":
            _print(f"  {row['idea']}, {row['reference']}  duplicate: {row['title']}")
        else:
            _print(f"  {row['idea']}  {row['kind']} ({row['reference']}): {row['title']}")
    _print(f"Marked for a new check: {doc['marked']} · checks today: "
               f"{doc['checks_today']} of {doc['daily_checks']}")
    for problem in doc["problems"]:
        _print(f"Problem: {problem}")


@care_group.command("undo")
@click.argument("idea_id", shell_complete=C.complete_nw_closed_id)
@click.option("--decided-by", default=None, help="who decided, when someone else carries it out")
@click.pass_obj
def undo_cmd(cfg, idea_id, decided_by):
    """Reopen an idea nw closed; nw does not close it again."""
    from . import idea_care as IC
    try:
        state = IC.undo(cfg, idea_id, decided_by=decided_by)
    except ValueError as e:
        raise click.ClickException(str(e))
    _print(f"{idea_id.upper()} reopened as {state}")


@care_group.command("keep")
@click.argument("idea_id", shell_complete=C.complete_idea_id)
@click.option("--decided-by", default=None, help="who decided, when someone else carries it out")
@click.pass_obj
def keep_cmd(cfg, idea_id, decided_by):
    """Keep an idea: nw never closes it."""
    from . import idea_care as IC
    try:
        IC.keep(cfg, idea_id, decided_by=decided_by)
    except ValueError as e:
        raise click.ClickException(str(e))
    _print(f"{idea_id.upper()} is kept")


def _proposal_command(name: str, text: str, said: str):
    @care_group.command(name, help=text)
    @click.argument("idea_id", shell_complete=C.complete_idea_id)
    @click.argument("kind", type=click.Choice(("project", "epic", "duplicate")))
    @click.option("--decided-by", default=None, help="who decided, when someone else carries it out")
    @click.pass_obj
    def command(cfg, idea_id, kind, decided_by):
        from . import idea_sort as IS
        try:
            done = getattr(IS, name)(cfg, idea_id, kind, decided_by=decided_by)
        except ValueError as e:
            raise click.ClickException(str(e))
        _print(f"{idea_id.upper()}: {said}{done}")


_proposal_command("accept", "Apply a proposal: set the project or epic, or close a duplicate.", "")
_proposal_command("reject", "Reject a proposal; nw does not make it again.", "rejected ")
