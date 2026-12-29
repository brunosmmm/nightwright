"""`nw idea care` (SPEC-0885): what nw closed, what it asks about, undo and keep."""

from __future__ import annotations

import json

import click

from .. import completion as C


@click.group("care", invoke_without_command=True)
@click.option("--project", "-p", default=None, shell_complete=C.complete_project,
              help="only this project's ideas")
@click.option("--json", "as_json", is_flag=True, help="machine-readable output")
@click.pass_context
def care_group(ctx, project, as_json):
    """List the ideas nw closed, the ones it asks about and its flags."""
    if ctx.invoked_subcommand:
        return
    from . import idea_care as IC
    doc = IC.view(ctx.obj, project)
    if as_json:
        click.echo(json.dumps(doc, indent=2, ensure_ascii=False))
        return
    click.echo("Closed by nw:")
    for row in doc["closed"]:
        click.echo(f"  {row['idea']}  {row['date']}  {row['title']}\n"
                   f"    {row['by']} · evidence: {row['evidence']}\n    undo: {row['undo']}")
    click.echo("nw asks about:" if doc["asks"] else "nw asks about: nothing")
    for row in doc["asks"]:
        click.echo(f"  {row['idea']}  {row['class'].replace('_', ' ')}  {row['title']}\n"
                   f"    {row['evidence']}\n    {row['close']}\n    {row['keep']}")
    click.echo("Flags:" if doc["flags"] else "Flags: none")
    for row in doc["flags"]:
        click.echo(f"  {row['idea']}  {row['kind']}: {row['reference']}")
    click.echo(f"Marked for a new check: {doc['marked']} · checks today: "
               f"{doc['checks_today']} of {doc['daily_checks']}")
    for problem in doc["problems"]:
        click.echo(f"Problem: {problem}")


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
    click.echo(f"{idea_id.upper()} reopened as {state}")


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
    click.echo(f"{idea_id.upper()} is kept")
