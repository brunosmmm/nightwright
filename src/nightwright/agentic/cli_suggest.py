"""SPEC-0829: `nw queue suggest` — the suggested backlog work, read from the cached checks, and
`hide` / `unhide`. SPEC-0840: `cleanup` files a checked group of review leftovers as one idea."""
from __future__ import annotations

import json
import os

import click

from .. import completion as C
from .. import explore as EX
from ..console import console
from . import suggest as S
from . import suggest_cleanup as CL
from .cli_campaign import note_actor
from .suggest_filing import CLEANUP_LOCK, file_cleanup  # noqa: F401 — moved (SPEC-0870)


def _print(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _echo(out: dict) -> None:
    idle = out["idle"]
    _print(f"idle since {idle['since']}" if idle["idle"] else f"not idle: {idle['why']}")
    for problem in out["problems"]:
        _print(f"problem: {problem}")
    if not out["suggestions"]:
        _print("no suggestions")
    for entry in out["suggestions"]:
        _print("")
        _print(f"{entry['key']}  [{entry['project']}]  {entry['title']}")
        _print(f"  {entry['action']}: {entry['verdict']}"
               + (f" — {', '.join(entry['reasons'])}" if entry["reasons"] else ""))
        _print(f"  evidence: {entry['evidence']}")
        for member in entry.get("members", ()):
            _print(f"    {member['id']}  {member['verdict']}: {member['evidence']}")
        if entry["command"]:
            _print(f"  run: {entry['command']}")
        if entry["note"]:
            _print(f"  note: {entry['note']}")
    counts = out["counts"]
    _print(f"\nnot listed: {counts['unchecked']} unchecked, {counts['unclear']} unclear, "
           f"{counts['too_few']} clean-ups with too few left, {counts['hidden']} hidden")


def _refuse_agents() -> None:
    if os.environ.get("NW_PERSONA_RUN"):
        raise click.ClickException("hiding or cleaning up a suggestion is a person's choice: "
                                   "refused inside an agent run")


def attach(queue_group):
    """Register `suggest` on the `queue` group."""

    @queue_group.group("suggest", invoke_without_command=True)
    @click.option("--project", default=None, shell_complete=C.complete_project,
                  help="only this project's suggestions")
    @click.option("--json", "as_json", is_flag=True, help=f"emit {S.SCHEMA} JSON")
    @click.pass_context
    def queue_suggest(ctx, project, as_json):
        """Backlog work worth queuing (SPEC-0829).

        Lists what the runner checked while the system was idle. Calls no model and changes
        nothing; a person runs the command shown."""
        if ctx.invoked_subcommand:
            return
        out = S.view(ctx.obj, project=project)
        if as_json:
            click.echo(json.dumps(out, indent=2, ensure_ascii=False))
        else:
            _echo(out)

    @queue_suggest.command("hide")
    @click.argument("key", shell_complete=C.complete_suggestion)
    @click.option("--never", is_flag=True, help="until the item's text changes, not 14 days")
    @click.pass_obj
    def queue_suggest_hide(cfg, key, never):
        """Not now: hide a suggestion for 14 days."""
        _refuse_agents()
        try:
            out = S.hide(cfg, key, by=note_actor(cfg, os.environ)[0], never=never)
        except ValueError as e:
            raise click.ClickException(str(e))
        _print(f"hidden {out['key']} "
               + (f"until {out['until']}" if out["until"] else "until its text changes"))

    @queue_suggest.command("cleanup")
    @click.argument("key", shell_complete=C.complete_cleanup_suggestion)
    @click.pass_obj
    def queue_suggest_cleanup(cfg, key):
        """File a checked clean-up as one idea and close what it folds in; queues nothing."""
        _refuse_agents()
        try:
            out = file_cleanup(cfg, key)
        except ValueError as e:
            raise click.ClickException(str(e))
        _print(f"filed {out['idea_id']}: {out['title']}")
        for iid, how in out["closed"]:
            _print(f"closed {iid} ({how})")
        if out["left"]:
            raise click.ClickException("not closed:\n" + "\n".join(
                f"  {iid}: {error}\n    finish with: {command}"
                for iid, error, command in out["left"]))

    @queue_suggest.command("unhide")
    @click.argument("key", shell_complete=C.complete_hidden_suggestion)
    @click.pass_obj
    def queue_suggest_unhide(cfg, key):
        """Show a hidden suggestion again."""
        _refuse_agents()
        try:
            _print(f"unhidden {S.unhide(cfg, key)}")
        except ValueError as e:
            raise click.ClickException(str(e))
