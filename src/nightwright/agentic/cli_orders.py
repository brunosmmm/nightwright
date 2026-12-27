"""`nw order`: show and edit the order register (SPEC-0701)."""
from __future__ import annotations

import os

import click
from rich.table import Table
from rich.text import Text

from .. import completion as C
from ..console import console
from ..report import _dump_json
from . import mailbox as M
from . import order_actions as OA
from . import orders as O

_OFF = "order tracking is off (agentic.orders.enabled: false)"


def _age(seconds: int) -> str:
    days, rest = divmod(seconds, 86400)
    return f"{days}d {rest // 3600}h" if days else f"{rest // 3600}h {rest % 3600 // 60}m"


def _late(late: dict) -> str:
    text = f"{late['reason']} {late['subject']} ({late['cause']}) since {late['since']}"
    if late["event"]:                                               # SPEC-0760
        act = late["action"]
        text += f"; event {late['event']}; " + (
            f"action: {act['action']} (by {act['by']} at {act['at']})" if act else "no action")
        if late["owns_until"]:
            text += f"; queue owns until {late['owns_until']}"
    return text


@click.group("order")
def order_group():
    """What a person ordered, its parts and whether each is live (SPEC-0701)."""


@order_group.command("status")
@click.argument("ref", required=False, shell_complete=C.complete_any_spec_id)
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="only this project's orders")
@click.option("--json", "as_json", is_flag=True, help="print nw.order.status.v1")
@click.pass_obj
def order_status(cfg, ref, project, as_json):
    """The open orders, or the order REF names or is a part of (closed ones too)."""
    try:
        doc = O.status(cfg, ref, project=project)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    if as_json:
        _dump_json(doc)
        return
    if not doc["tracking"]:
        console.print(_OFF, markup=False)
    if not doc["orders"]:
        console.print("no open orders", markup=False)
    for o in doc["orders"]:
        closed = (f"  live {o['live_at']}" if o["live_at"]
                  else f"  dropped: {o['dropped']['why']}" if o["dropped"] else "")
        console.print(Text(f"{o['ref']}  {o['project']}  owner {o['owner']}  "
                           f"age {_age(o['age_s'])}  ({o['source']}){closed}"
                           + ("  unconfirmed" if o["unconfirmed"] else "")),
                      soft_wrap=True)
        table = Table(box=None, pad_edge=False)
        for column in ("part", "state", "campaign", "late", "first forecast", "title"):
            table.add_column(column)
        for p in o["parts"]:
            part = "(unfiled)" if p["state"] == "unfiled" else p["id"]
            state = p["state"] + (f" (abandoned by {p['abandoned_by']})"
                                  if p["abandoned_by"] else "")
            late, first = p["late"], p["first_forecast"]
            table.add_row(Text(part), Text(state), Text(p["campaign"] or "-"),
                          Text(_late(late) if late else "-"),
                          Text(f"{first['low']} to {first['high']}" if first else "-"),
                          Text(p["title"] or ""))
        console.print(table)


@order_group.command("add")
@click.argument("ref", shell_complete=C.complete_any_spec_id)
@click.option("--why", required=True, metavar="TEXT", help="what the human asked for")
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="which project's REF")
@click.pass_obj
def order_add(cfg, ref, why, project):
    """Record an order for REF (an idea, spec or campaign id)."""
    try:
        got = O.add(cfg, ref, why, project=project)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    console.print(f"{got['action']} order {got['order']['ref']} ({got['order']['project']})",
                  markup=False)
    if dropped := got["order"]["dropped"]:      # SPEC-0762: nothing left, closed at once
        console.print(f"dropped: {dropped['why']}", markup=False, soft_wrap=True)


@order_group.command("drop")
@click.argument("ref", shell_complete=C.complete_any_spec_id)
@click.option("--why", required=True, metavar="TEXT", help="why it is no longer wanted")
@click.option("--by", default="human", shell_complete=C.complete_actor, help="who acts")
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="which project's REF")
@click.pass_obj
def order_drop(cfg, ref, why, by, project):
    """Close an order the human no longer wants."""
    try:
        got = O.drop(cfg, ref, why, by=by, project=project)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    console.print(f"dropped order {got['ref']} ({got['project']})", markup=False)


@order_group.command("act")
@click.argument("event_id", type=int)
@click.argument("text")
@click.option("--queue-owns", "queue_owns", is_flag=True,
              help="the queue is already resolving it: quiet for 15 minutes, once")
@click.option("--by", default=None, shell_complete=C.complete_actor,
              help="who acts (default: $NW_MAILBOX_ADDR, then human)")
@click.pass_obj
def order_act(cfg, event_id, text, queue_owns, by):
    """Record what was done about the order_late event EVENT_ID (SPEC-0760)."""
    try:
        by = M.validate_address(cfg, by or os.environ.get("NW_MAILBOX_ADDR") or "human")
        got = OA.act(cfg, event_id, text, queue_owns=queue_owns, by=by)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    d = got["data"]
    console.print(f"recorded on {d['order']} {d['part']} ({d['reason']})"
                  + (", which has ended" if d["ended"] else ""), markup=False, soft_wrap=True)


@order_group.command("file")
@click.argument("ref", metavar="ORDER", shell_complete=C.complete_any_spec_id)
@click.option("--title", default=None, help="which unfiled part, when there are several")
@click.option("--json", "as_json", is_flag=True, help="print the result as JSON")
@click.pass_obj
def order_file(cfg, ref, title, as_json):
    """File ORDER's unfiled part as an idea and print the line that tracks it (SPEC-0760)."""
    try:
        got = OA.file(cfg, ref, title=title)
    except (ValueError, OSError) as e:
        raise click.ClickException(str(e))
    if as_json:
        _dump_json(got)
        return
    for text in (got["idea"], got["line"]):          # verbatim: the line goes into the spec
        console.print(text, markup=False, emoji=False, highlight=False, soft_wrap=True)
