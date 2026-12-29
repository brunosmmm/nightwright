"""SPEC-0880: `nw system timeline`, the state of the system around the work items."""
from __future__ import annotations

import datetime as dt

import click

from .. import completion as C
from ..console import console
from ..report import _dump_json
from . import cli_scope as CS
from . import system_timeline as ST
from . import waits as WT


@click.group("system")
def system_group():
    """The system around the work items (SPEC-0880)."""


def _clock(stamp) -> str:
    return dt.datetime.fromisoformat(stamp).astimezone().strftime("%m-%d %H:%M") \
        if stamp else "open"


def _line(text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


@system_group.group("suggest", invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def system_suggest(ctx, as_json):
    """Advice on slot and memory settings from measured use (SPEC-0974)."""
    if ctx.invoked_subcommand:
        return
    from . import tuning as T
    from . import tuning_store as TS
    doc = TS.recompute(ctx.obj)
    applied = [r for r in doc["records"].values() if r["status"] == "applied"]
    if as_json:
        _dump_json({"schema": doc["schema"], "computed_at": doc["computed_at"],
                    "findings": doc["findings"], "applied": applied})
        return
    for row in doc["findings"]:
        if row["kind"] == "recommend":
            _line(f"{row['id']}  {T.recommendation_text(row)}")
            _line(f"    evidence: {T.evidence_text(row)}")
        else:
            word = {"not_enough_data": "not enough data", "no_change": "no change",
                    "not_measured": "", "no_limit": "", "limit": "usage limits", "no_room": "no room"}
            said = word[row["kind"]]
            _line(f"{T.label(row)}: {said + ': ' if said else ''}{row['reason']}")
    for rec in applied:
        _line(f"{rec['id']}  {T.label(rec)} applied {_clock(rec['applied_at'])} by {rec['by']}: "
              f"{T.value(rec['setting'], rec['from'])} to {T.value(rec['setting'], rec['to'])}; "
              f"{T.check_text(rec.get('check'))}")


def _act(cfg, verb: str, rid: str, by: str) -> None:
    from . import tuning as T
    from . import tuning_store as TS
    try:
        rec = getattr(TS, verb)(cfg, rid, by)
    except TS.Refused as e:
        raise click.ClickException(str(e))
    now = {"apply": rec["to"], "undo": rec["from"], "dismiss": rec["from"]}[verb]
    done = {"apply": "applied", "undo": "undone", "dismiss": "dismissed"}[verb]
    _line(f"{rid} {done}: {T.label(rec)} is {T.value(rec['setting'], now)}")


def _action(verb: str, text: str):
    @system_suggest.command(verb, help=text)
    @click.argument("rid", metavar="ID", shell_complete=C.complete_tuning_id)
    @click.option("--by", required=True, help="who is doing this", shell_complete=C.complete_actor)
    @click.pass_obj
    def command(cfg, rid, by):
        _act(cfg, verb, rid, by)
    return command


_action("apply", "Write the recommended value.")
_action("undo", "Restore the value from before an apply.")
_action("dismiss", "Do not offer this again for 14 days.")


def _machine_parts(machine: dict) -> list:
    parts = []
    if machine["mem_available_mb"] is not None:
        parts.append(f"lowest available memory {machine['mem_available_mb']} MB")
    for key, name in (("cpu_busy", "cpu busy"), ("cpu_stall", "cpu stall"),
                      ("mem_stall", "memory stall"), ("io_stall", "io stall")):
        if machine[key]:
            parts.append(f"{name} {machine[key]['mean']:.0%} (peak {machine[key]['peak']:.0%})")
    for key in ("agents", "tests"):
        if machine[key] is not None:
            parts.append(f"most {key} {machine[key]}")
    return parts


def _print_nodes(name: str, nodes: dict) -> None:
    parts = [f"{len(nodes)} nodes"]
    loads = [n["load"]["peak"] / n["cpus"] for n in nodes.values() if n["cpus"]]
    if loads:
        parts.append(f"highest load per cpu {max(loads):.2f}")
    free = [n["mem_free_mb"] for n in nodes.values() if n["mem_free_mb"] is not None]
    if free:
        parts.append(f"lowest free memory {min(free)} MB")
    _line(f"worker {name} nodes: " + ", ".join(parts))


def _print_workers(workers: dict) -> None:
    """SPEC-0890: one line per worker box with samples in the window. SPEC-0907: with what the
    box did while no nw job ran on it. SPEC-0964: and one per worker with Slurm node rows."""
    for name, w in workers.items():
        if w["nodes"]:
            _print_nodes(name, w["nodes"])
        if not w["rows"]:
            continue
        parts = [f"{w['rows']} samples", *_machine_parts(w["machine"])]
        if w["monitor"]["share"] is not None:
            parts.append(f"monitor {w['monitor']['share']:.4%} of one cpu")
        if w["idle"]:
            busy, low = w["idle"]["machine"]["cpu_busy"], w["idle"]["machine"]["mem_available_mb"]
            quiet = [f"{w['idle']['rows']} samples"]
            if busy:
                quiet.append(f"cpu busy {busy['mean']:.0%}")
            if low is not None:
                quiet.append(f"lowest available memory {low} MB")
            parts.append(f"idle ({', '.join(quiet)})")
        _line(f"worker {name}: " + ", ".join(parts))


def _print_machine(machine: dict, monitor: dict) -> None:
    """SPEC-0884: the window's machine summary and what sampling it took."""
    if not machine["rows"]:
        _line("machine: no samples")
        return
    _line("machine: " + ", ".join(_machine_parts(machine)))
    if monitor["share"] is not None:
        _line(f"monitor: {monitor['cpu_s']:.3f} s cpu over {monitor['span_s']:.0f} s "
              f"({monitor['share']:.4%} of one cpu)")


def _print(doc: dict) -> None:
    _line(f"system timeline {_clock(doc['since'])} to {_clock(doc['until'])}")
    for p in doc["periods"]:
        if (p["kind"], p["what"]) in (("slots", "free"), ("runner", "up")):
            continue
        subject = " ".join(str(x) for x in (p["pool"], p["machine"], p["backend"],
                                             p["project"]) if x)
        if p["scope"] == "user":
            subject = "user"
        parts = [f"{_clock(p['start'])} to {_clock(p['end'])}", f"{p['kind']} {p['what']}",
                 subject]
        if p["in_use"] is not None:
            parts.append(f"{p['in_use']}/{p['limit']}")
        if p["why"]:
            parts.append(p["why"])
        if p.get("level") is not None:                         # SPEC-0893
            parts.append(f"{p['level']}%")
        if p["cost_h"] is not None:
            parts.append(f"cost {p['cost_h']:.2f} h")
        _line("  ".join(x for x in parts if x))
    _print_machine(doc["machine"], doc["monitor"])
    _print_workers(doc["workers"])
    _line("waiting by cause:")
    for cause, hours in doc["causes"].items():
        _line(f"  {WT.CAUSES.get(cause, cause)}  {hours:.2f} h")
    _line("items:")
    for i in doc["items"]:
        detail = f" ({i['detail']})" if i["detail"] else ""
        _line(f"  {i['campaign']}  {i['project']}  "
              f"{WT.CAUSES.get(i['cause'], i['cause'])}{detail}  {i['hours']:.2f} h")
    if doc["note"]:
        _line(doc["note"])
    for gap in doc["gaps"]:
        _line(f"gap: {gap}")


@system_group.command("timeline")
@click.option("--since", default=None,
              help="start of the window: a date, a timestamp or an age such as 24h (default)")
@click.option("--until", default=None, help="end of the window (default now)")
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="only this project's items (default: the session's)")
@click.option("--all-projects", is_flag=True,
              help="every project's items (the conductor, or a caller that is not an agent)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.system.timeline.v1 JSON")
@click.pass_obj
def timeline(cfg, since, until, project, all_projects, as_json):
    """Periods of system state with the waiting inside each, then the window's waiting by cause
    and by item. Every session sees every period; the items follow its project."""
    if project is not None and all_projects:
        raise click.UsageError("--project and --all-projects are exclusive")
    now = dt.datetime.now().astimezone()
    try:
        since, until = WT.parse_when(since, now), WT.parse_when(until, now)
    except ValueError as e:
        raise click.BadParameter(str(e))
    scope, why = None, None
    try:
        scope = CS.resolve(cfg, project=project, all_projects=all_projects)
    except ValueError as e:
        if project is not None or all_projects:
            raise click.ClickException(str(e))
        why = str(e)
    try:
        failed = None
        ST.sync(cfg)
    except Exception as e:                      # noqa: BLE001 — what is logged is still shown
        failed = f"update failed: {type(e).__name__}: {e}"
    doc = ST.report(cfg, since=since, until=until, scope=scope)
    doc["note"] = why or doc["note"]
    if failed:
        doc["gaps"].append(failed)
    if as_json:
        _dump_json(doc)
        return
    _print(doc)
