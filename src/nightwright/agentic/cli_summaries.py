"""SPEC-0906: `nw queue summaries` — the short plain summaries of merged items. `summaries` reads
them and calls no model; `summaries write` writes the missing ones."""
from __future__ import annotations

import json

import click

from .. import completion as C
from ..console import console
from . import item_summaries as S

WRITE_SCHEMA = "nw.item_summaries.write.v1"


def _print(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _options(fn):
    fn = click.option("--json", "as_json", is_flag=True, help="emit JSON")(fn)
    fn = click.option("--since", type=click.IntRange(min=1, max=36500), default=None,
                      metavar="DAYS",
                      help=f"items merged in the last DAYS days (default {S.SINCE_DAYS})")(fn)
    return click.option("--project", default=None, shell_complete=C.complete_project,
                        help="only this project's items")(fn)


def _dump_json(doc: dict) -> None:
    click.echo(json.dumps(doc, indent=2, ensure_ascii=False))


def _show(cfg, project, since, as_json) -> None:
    view = S.listing(cfg, project=project, since=since or S.SINCE_DAYS)
    problems = S.settings_for(cfg)[1]
    if as_json:
        out = {**view, "problems": problems} if problems else view
        _dump_json(out)
        return
    for problem in problems:
        _print(f"setting: {problem}")
    shown = None
    for rec in view["items"]:
        if rec["project"] != shown:
            shown = rec["project"]
            _print(f"{shown}:")
        notice = "you would notice" if rec["noticeable"] else "you would not notice"
        _print(f"{rec['campaign']}  {str(rec['merged_at'])[:10]}  {rec['title']}")
        _print(f"    before: {rec['before']}")
        _print(f"    now: {rec['now']}  ({notice})")
        if rec["trouble"]:
            _print(f"    trouble: {rec['trouble']}")
    if view["missing"]:
        _print(f"no summary yet ({len(view['missing'])}): {' '.join(view['missing'])}"
               " (nw queue summaries write)")
    for rec in view["failed"]:
        _print(f"failed: {rec['campaign']} ({rec['project']}): {rec['problem']}")
    if not any(view[key] for key in ("items", "missing", "failed")):
        _print("no merged items")


def attach(queue_group):
    """Register `summaries` on the `queue` group."""

    @queue_group.group("summaries", invoke_without_command=True)
    @_options
    @click.pass_context
    def queue_summaries(ctx, project, since, as_json):
        """Short plain summaries of merged items (SPEC-0906); calls no model.

        \b
        nw queue summaries [--project P] [--since DAYS] [--json]
        nw queue summaries write [--project P] [--since DAYS] [--retry] [--json]"""
        if ctx.invoked_subcommand is None:
            _show(ctx.obj, project, since, as_json)
        elif project or since or as_json:
            raise click.UsageError("give the options after `write`")

    @queue_summaries.command("write")
    @_options
    @click.option("--retry", is_flag=True, help="ask the failed items again")
    @click.pass_obj
    def queue_summaries_write(cfg, project, since, as_json, retry):
        """Write the missing summaries of merged items.

        Calls a cheap model, with every tool off, in small batches until no item is left, a call
        fails, a usage limit holds or the daily limit (`agentic.item_summaries.daily_usd`) is
        reached."""
        try:
            out = S.write(cfg, project=project, since=since or S.SINCE_DAYS, retry=retry)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": WRITE_SCHEMA, **out})
        else:
            for problem in out["problems"]:
                _print(f"setting: {problem}")
            _print(f"calls {len(out['calls'])}  written {out['written']}  "
                   f"skipped {len(out['skipped'])}  cost ${out['cost_usd']:.4f}")
            _print(f"stopped: {out['stopped']}")
        if any(call["status"] == "failed" for call in out["calls"]):
            raise SystemExit(1)
