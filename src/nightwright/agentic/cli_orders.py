"""`nw order`: show and edit the order register (SPEC-0701)."""
from __future__ import annotations

import click
from rich.table import Table
from rich.text import Text

from .. import completion as C
from ..console import console
from ..report import _dump_json
from . import orders as O

_OFF = "order tracking is off (agentic.orders.enabled: false)"


def _age(seconds: int) -> str:
    days, rest = divmod(seconds, 86400)
    return f"{days}d {rest // 3600}h" if days else f"{rest // 3600}h {rest % 3600 // 60}m"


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
                          Text(f"{late['reason']} {late['subject']} ({late['cause']}) since "
                               f"{late['since']}" if late else "-"),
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
