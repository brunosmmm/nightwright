"""`nw campaign list|show|log|note|runs|run|tail` (SPEC-0171, SPEC-0199, SPEC-0362) and the hidden `prompt` (SPEC-0174). `attach`
is called by `nightwright.agentic.cli.register` with the `campaign` group."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

import click
from rich.table import Table
from rich.text import Text

from . import cli_constants as K
from .. import completion as C
from .. import identity as I
from .. import render as R
from .. import worknames as WN
from ..console import console
from ..report import _dump_json
from . import auto_decisions as AD
from . import queue as Q
from . import campaign_export as CE
from . import flow as FL
from . import artifacts as ART
from . import attachments as ATT
from . import flowread as FLR
from . import history as H
from . import schemas as SC
from . import persona_gate as PG
from . import runs as RN
from . import store
from . import timeline as TL
from . import waits as WT
from . import workers as WK


def _campaign_dir_exists(cfg, campaign) -> bool:
    """True only for a single-name campaign directory under the campaigns root (SPEC-0566)."""
    root = store._contained_campaign_dir(cfg, campaign)
    return root is not None and root.is_dir()


def _campaign_arg(cfg, ref) -> str:
    """The campaign id for a campaign-or-spec-id argument (SPEC-0577). A spec id prints the
    resolution on stderr, so stdout (JSON, transcripts) is unchanged."""
    try:
        cid, from_spec = store.resolve_campaign_ref(cfg, ref)
    except ValueError as e:
        raise click.ClickException(str(e))
    if from_spec:
        st = store.campaign_state(cfg, cid) or {}
        how = ("newest open campaign for %s" if st.get("state") not in store.TERMINAL_STATES
               else "newest campaign for %s; none open") % ref
        R.note(f"campaign {cid} ({how})")
    return cid


def _history_cache_unwritable_warn(cfg) -> None:
    from . import history_cache as HC
    if not HC.cache_wanted(cfg, None):
        return
    if HC._not_writable(cfg, None) or HC.consume_cache_write_fallback():
        R.err_console.print(Text("cache: not writable"))


def _summary(st: dict, cfg=None, backlog=None) -> dict:
    """`nw.campaigns.v1` entry. With `cfg`, the SPEC-0356 row fields (title, priority,
    depends_on, blocked_by, waiting_on, park_reason) ride along; `backlog` is one
    `backlog_view` keyed by campaign (QUEUED readiness), read once per invocation."""
    counters = st.get("counters") or {}
    cost = st.get("cost") or {}
    out = {
        "id": st.get("id"), "spec_id": st.get("spec_id"), "project": st.get("project"),
        "label": Q.campaign_label(st),
        "kind": st.get("kind"), "idea_id": (st.get("idea") or {}).get("id"),
        "profile": st.get("profile"), "state": st.get("state"),
        "loops": counters.get("loops", 0), "runs": counters.get("runs", 0),
        "cost_usd": cost.get("total_usd", 0.0), "cap_usd": cost.get("cap_usd"),
        "estimated_usd": cost.get("estimated_usd") or 0.0,
        "park": st.get("park"), "created_at": st.get("created_at"),
        "updated_at": st.get("updated_at"),
    }
    if cfg is not None:
        rv = Q.row_view(cfg, st, (backlog or {}).get(st.get("id")))
        out.update({k: rv[k] for k in ("title", "priority", "depends_on", "blocked_by",
                                       "waiting_on", "park_reason")})
    hold = Q.hold_line(st)                            # SPEC-0631
    if hold:
        out["hold"] = hold
    return out


def _list_table(title: str, items: list[dict], width: int, backlog=None) -> "Table":
    """SPEC-0356: `nw campaign list` fitted to `width` (ids and states never cut, a title on
    every row; the `spec` column is gone: the title and the id carry it). `backlog` (keyed by
    campaign) gives a ready QUEUED row its `✓ ready`, as in `nw queue list`."""
    from .cli_queue import _blocked_cell, _blocked_col, _campaign_cell, _col
    from . import listview as LV
    stacked = width < WN.STACK_BELOW
    rows = []
    for r in items:
        cost = f"${r['cost_usd']:.2f}" + (f"/{r['cap_usd']:.0f}" if r["cap_usd"] else "")
        src = {**r, "campaign": str(r["id"])}
        rows.append({"campaign": _campaign_cell(src, stacked=stacked),
                     "state": Text(str(r["state"]), style=R.state_style(r["state"])),
                     "title": Text(str(r.get("title") or "—")),
                     "blocked_by": _blocked_cell({**r, "backlog": (backlog or {}).get(r["id"])},
                                                 stacked),
                     "park": Text(" · ".join(filter(None, (str(r.get("park_reason") or ""),
                                                          r.get("hold")))), style="yellow"),
                     "pri": str(r.get("priority")), "cost": cost,
                     "loops": str(r["loops"]),
                     "age": str(r["updated_at"] or "")})
    cols = [_col("campaign", "id", fixed=True), _col("state", "state", fixed=True),
            _col("title", "title", flex=True),
            _blocked_col(items, "blocked by"),
            _col("park", "park", fold="[{}] ", hide_empty=True),
            _col("pri", "pri", justify="right"), _col("cost", "cost"),
            _col("loops", "loops"), _col("age", "updated")]
    return LV.render(title, cols, WN.grouped(list(zip(items, rows))), width)


_VERDICT_STYLES = {"done": "green", "pass": "green", "approve": "green", "blocked": "red",
                   "fail": "red", "escalate": "red", "invalid": "dim", "—": "dim"}


def _cost_text(rec: dict) -> str:
    if rec.get("cost_usd") is not None:
        return f"${rec['cost_usd']:.2f}"
    if rec.get("charged_usd") is not None:
        return f"${rec['charged_usd']:.2f}*"
    return ""


def _sources_suffix(cfg, st: dict) -> str:
    """` (builtin + config.yaml)`: the files that shaped the campaign's profile (SPEC-0238);
    empty for a campaign from before they were recorded."""
    from . import profiles as PR
    sources = st.get("profile_sources") or []
    if not sources:
        return ""
    return " (" + " + ".join(PR.short_origin(cfg, o, project=st.get("project"))
                              for o in sources) + ")"


def _flag(value, style) -> Text:
    return Text("yes", style=style) if value else Text("")


def _model_text(rec: dict) -> str:
    return "/".join(str(x) for x in (rec.get("model"), rec.get("effort")) if x)


def _duration_text(rec: dict) -> str:
    d = rec.get("duration_s")
    return f"{d:.0f}s" if isinstance(d, (int, float)) else ""


def _used(rec: dict) -> dict:
    """SPEC-0884: what a run used; empty when it was not measured."""
    used = (rec.get("resources") or {}).get("used")
    return used if isinstance(used, dict) else {}


def _memory_text(rec: dict) -> str:
    mb = _used(rec).get("max_rss_mb")
    return f"{mb:.0f} MB" if isinstance(mb, (int, float)) else ""


def _cpu_text(rec: dict) -> str:
    s = _used(rec).get("cpu_s")
    return f"{s:.0f}s" if isinstance(s, (int, float)) else ""


def _used_text(rec: dict) -> str:
    """SPEC-0884: every number of a measured run, on one line."""
    used = _used(rec)
    parts = [f"peak {_memory_text(rec)}" if _memory_text(rec) else "",
             f"cpu {_cpu_text(rec)}" if _cpu_text(rec) else ""]
    if "disk_read_mb" in used or "disk_write_mb" in used:
        parts.append(f"disk {used.get('disk_read_mb', 0):.0f} MB read, "
                     f"{used.get('disk_write_mb', 0):.0f} MB written")
    if used.get("stall_s"):
        parts.append("stalled " + ", ".join(f"{k} {v:.1f}s" for k, v in used["stall_s"].items()))
    if used.get("oom_kills"):
        parts.append(f"{used['oom_kills']} killed for memory")
    return ", ".join(p for p in parts if p)


def _runs_table(cid: str, runs: list[dict]) -> Table:
    table = R.section_table(f"Runs  ({cid}; {len(runs)})")
    measured = any(_used(r) for r in runs)                  # SPEC-0884
    for col in ("run", "persona", "model/effort", "started", "duration", "cost", "exit",
                "is_error", "timed_out", "transient", "verdict",
                *(("peak", "cpu") if measured else ())):
        table.add_column(col)
    for r in runs:
        vs = r["verdict_status"]
        status = "" if r["status"] == "done" else f" ({r['status']})"
        table.add_row(
            r["run_id"] + status, str(r["persona"] or ""), _model_text(r),
            str(r["started_at"] or ""), _duration_text(r), _cost_text(r),
            "" if r["exit_code"] is None else str(r["exit_code"]),
            _flag(r["is_error"], "red"), _flag(r["timed_out"], "red"),
            _flag(r["transient"], "yellow"), Text(vs, style=_VERDICT_STYLES.get(vs, "")),
            *((_memory_text(r), _cpu_text(r)) if measured else ()))
    return table


def _print_run(rec: dict) -> None:
    def kv(key, value):
        console.print(Text.assemble("  ", (f"{key:<14}", "dim"), " ", str(value)), highlight=False)

    vs = rec["verdict_status"]
    verdict = rec["verdict"] if isinstance(rec["verdict"], dict) else {}
    style = _VERDICT_STYLES.get(vs, "")
    console.print(Text.assemble(
        (str(rec["run_id"]), "bold"), "  ", str(rec["campaign"]), "  ", (str(vs), style),
        "  (", str(rec["source"]), ", ", str(rec["status"]), ")"), highlight=False)
    kv("persona", f"{rec['persona'] or '-'}  {_model_text(rec)}")
    kv("started", f"{rec['started_at'] or '-'}  ({_duration_text(rec) or '-'})")
    kv("exit", f"{rec['exit_code']}  is_error={rec['is_error']}  timed_out={rec['timed_out']}  "
               f"interrupted={rec['interrupted']}  transient={rec['transient']}")
    kv("cost", f"{_cost_text(rec) or '-'}  (budget {rec['max_budget_usd']})")
    if _used(rec):
        kv("used", _used_text(rec))
    if verdict.get("summary"):
        kv("summary", verdict["summary"])
    for key in ("must_fix", "blockers"):
        for item in rec[key]:
            kv(key, item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
    if rec["result_tail"]:
        kv("error tail", rec["result_tail"])
    if rec["permission_denials"]:
        kv("denials", json.dumps(rec["permission_denials"], ensure_ascii=False)[:800])
    if rec["stderr_tail"]:
        console.print(Text("  stderr tail", style="dim"))
        for line in rec["stderr_tail"]:
            console.print(Text("    " + line), highlight=False)
    for key, path in rec["paths"].items():
        kv(key, path)


_NAME_OK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.")


_TONE_STYLE = {"head": "bold", "group": "bold cyan", "ok": "green", "bad": "red",
               "warn": "yellow", "info": "blue", "dim": "dim"}


def _print_story(story, expand) -> None:
    """The SPEC-0433 story under the header: collapsed unless `expand`."""
    rows = TL.text_lines(story, expand=expand)
    if not rows:
        console.print("  [dim]no events[/]")
        return
    console.print()
    for indent, text, tone in rows:
        whole = tone == "path"                  # SPEC-1004: a path is never split
        console.print(Text("  " * (indent + 1) + text, style=_TONE_STYLE.get(tone, "")),
                      highlight=False, soft_wrap=whole, overflow="ignore" if whole else "fold")
    if not expand:
        console.print(Text("  (-x expands details · --raw shows raw events · "
                           "nw campaign log for the full ledger)", style="dim"), highlight=False)


def _session_reader(cfg, sid) -> str | None:
    """The `conductor` / `steward:<P>` reader the Claude Code session `sid` is registered as in
    `conductor_cost.sessions` (SPEC-0299), or None."""
    from . import conductor_cost as CC
    from . import mailbox as M
    try:
        text = CC._sessions_path(cfg).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for raw in reversed(text.splitlines()):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("session_id") == sid:
            try:
                reader = M.validate_address(cfg, row.get("reader"))
            except ValueError:
                continue
            if reader != "human":
                return reader
    return None


def note_actor(cfg, env, author=None) -> tuple[str, str]:
    """SPEC-0425: `(by, author)` of a `nw campaign note`, first match wins: `--author X` →
    `agent:X`; `NW_PERSONA` → `agent:<persona>`; `NW_PERSONA_RUN=1` → `agent:persona`; a valid
    `NW_MAILBOX_ADDR` → that address; a `CLAUDE_CODE_SESSION_ID` registered for the conductor or
    a steward → that reader; `CLAUDECODE=1` → `agent:session`; else `human`. `author` is `by`
    without the `agent:` prefix."""
    from . import mailbox as M

    def agent(name):
        return f"agent:{name}", name
    if author:
        return agent(author)
    persona = (env.get("NW_PERSONA") or "").strip()
    if persona and set(persona) <= _NAME_OK:
        return agent(persona)
    if env.get("NW_PERSONA_RUN") == "1":
        return agent("persona")
    addr = (env.get("NW_MAILBOX_ADDR") or "").strip()
    if addr:
        try:
            a = M.validate_address(cfg, addr)
            return a, a
        except ValueError:
            pass
    sid = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if sid:
        reader = _session_reader(cfg, sid)
        if reader:
            return reader, reader
    if env.get("CLAUDECODE") == "1":
        return agent("session")
    return "human", "human"


def _export_dir(cfg, out, now) -> Path:
    """The directory an export goes into, created. An explicit `--out` must be missing or empty;
    the default is timestamped, with `-2`, `-3`, … when it exists. Never reuses an export."""
    if out:
        path = Path(out).expanduser()
        if path.exists() and (not path.is_dir() or any(path.iterdir())):
            raise click.ClickException(f"--out {out} is not empty")
        path.mkdir(parents=True, exist_ok=True)
        return path
    root = store.agentic_dir(cfg) / "exports"
    root.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        path = root / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path
    raise click.ClickException(f"could not find a free export directory under {root}")


def _flow_overlay(cfg, cid) -> dict:
    """SPEC-0609: the reads behind `nw campaign flow <campaign>`; writes nothing."""
    state = store.campaign_state(cfg, cid)
    if state is None:
        raise click.ClickException(f"campaign {cid} not found")
    ledger, gaps = H.read_ledger_with_gaps(cfg, cid)
    return FLR.campaign_overlay(cfg, cid, state, ledger, now=dt.datetime.now().astimezone(),
                                gaps=gaps)


def _artifacts(cfg, cid) -> dict:
    """SPEC-0613: the reads behind `nw campaign artifacts`; writes nothing."""
    state = store.campaign_state(cfg, cid)
    if state is None:
        raise click.ClickException(f"campaign {cid} not found")
    try:
        ledger, gaps = H.read_ledger_with_gaps(cfg, cid)
    except OSError as e:
        raise click.ClickException(f"cannot read the ledger of {cid}: {e}")
    return ART.summary(cfg, cid, state, ledger, gaps=gaps)


def _print_artifacts(doc) -> None:
    """One block per loop; all data goes out as plain text (no markup, no control characters)."""
    from .dashboard.campaign import clean

    def say(line):
        console.print(Text(clean(line)), soft_wrap=True)

    def known(value):
        return "not recorded" if value is None else str(value)

    for gap in doc["gaps"]:
        say(f"gap: {gap}")
    if not doc["recorded"]:
        say("artifacts not recorded")
        return
    for lp in doc["loops"]:
        say(f"loop {lp['loop']}" + (" (overwritten: only the latest files are shown)"
                                    if lp["overwritten"] else ""))
        broken = {name.split("-", 1)[0]: name for name in lp["unreadable"]}
        packet, col = lp["packet"], lp["collation"]
        if packet is None:
            say("  packet: " + ("unreadable" if "packet" in broken else "not recorded"))
        else:
            prior = packet["prior"]
            say(f"  packet: mode {known(packet['mode'])} · prior findings open {prior['open']}"
                f" · fixed {prior['fixed']} · waived {prior['waived']}")
            say(f"  coverage: covered {known(packet['covered'])} · partial "
                f"{known(packet['partial'])} · none {known(packet['none'])}")
            for ac in packet["acs"]:
                say(f"    {ac['id']}: {known(ac['coverage'])}")
        if col is None:
            say("  findings: " + ("unreadable" if "findings" in broken else "not recorded"))
        else:
            say(f"  findings ({col['status']}): raised {col['raised']} · merged {col['merged']}"
                f" · in {col['in_scope']} · out {col['out_of_scope']}")
        for r in lp["reviewers"]:
            say(f"  {r['persona']}: verdict {known(r['verdict'])} · score {known(r['score'])}"
                f" · findings {known(r['findings'])} · in {known(r['in_scope'])}"
                f" · out {known(r['out_of_scope'])}")
        for o in (col or {}).get("out") or []:
            say(f"  out of scope {o['id']}: {o['title']} · "
                f"{o['idea_id'] or 'follow-up not filed'}")
        for name in lp["unreadable"]:
            say(f"  {name} unreadable")


def _flow_recorded(value, fmt) -> Text:
    return Text("not recorded" if value is None else fmt.format(value))


def _print_flow_definition(doc) -> None:
    nodes = Table("node", "level", "states", "personas", title=f"Flow {doc['id']}")
    for node in doc["nodes"]:
        name = f"  {node['id']}" if node["parent"] else node["id"]
        nodes.add_row(Text(name), Text(node["level"]), Text(", ".join(node["states"])),
                      Text(", ".join(node["personas"]) or "-"))
    console.print(nodes)
    for edge in doc["edges"]:
        label = f" ({edge['label']})" if edge["label"] else ""
        note = "" if edge["counted"] else " [not counted]"
        console.print(Text(f"{edge['from']} -> {edge['to']}{label}{note}"))


def _print_flow_overlay(doc) -> None:
    limit = "?" if doc["loop_max"] is None else doc["loop_max"]
    console.print(Text(f"{doc['campaign']}  {doc['state'] or '-'}  loops {doc['loops']}/{limit}"))
    console.print(Text(doc["caption"]))
    badge = doc["badge"]
    if badge:
        owner = f" ({badge['owner']})" if badge["owner"] else ""
        console.print(Text(f"{badge['kind']}{owner} at {badge['leaf'] or badge['node'] or '-'}: "
                           f"{badge['reason'] or '-'}"))
    table = Table("node", "visits", "time", "cost", "runs", "unrecorded", title="Nodes")
    for node in FL.definition()["nodes"]:
        row = doc["nodes"][node["id"]]
        lit = node["id"] in (doc["current"], doc["current_leaf"])
        name = f"{'  ' if node['parent'] else ''}{node['id']}{' *' if lit else ''}"
        spent = _flow_recorded(row["time_s"], "{}s")
        if row["time_s"] is not None and row["time_basis"] == "agent":
            spent.append(" agent")
        if node["id"] == doc["dominant"]:
            spent.append(" (most time)")
        table.add_row(Text(name), Text(str(row["visits"])), spent,
                      _flow_recorded(row["cost_usd"], "${:.2f}"), Text(str(row["runs"])),
                      Text(str(row["cost_unrecorded_runs"])))
    console.print(table)
    if doc["unplaced"]["runs"]:
        cost = doc["unplaced"]["cost_usd"]
        console.print(Text(f"unplaced: {doc['unplaced']['runs']} runs, cost "
                           f"{'not recorded' if cost is None else f'${cost:.2f}'}"))
    console.print(Text("edges:"))
    for eid, count in doc["edges"].items():
        console.print(Text(f"  {eid}  {count}"))
    if doc["other"]:
        console.print(Text("other transitions:"))
        for row in doc["other"]:
            console.print(Text(f"  {row['from']} -> {row['to']}  {row['count']}"))
    if doc["gaps"]:
        console.print(Text("gaps:"))
        for gap in doc["gaps"]:
            console.print(Text(f"  {gap}"))


def _print_flow_aggregate(doc) -> None:
    """SPEC-0614: all data goes out as plain text (no markup, no control characters)."""
    from .dashboard.campaign import clean

    def say(line):
        console.print(Text(clean(line)), soft_wrap=True)

    say(doc["caption"])
    say("filters: " + " ".join(f"{key}={value or '-'}" for key, value in doc["filters"].items()))
    size = doc["sample"]["campaigns"]
    if doc["sample"]["with_gaps"]:
        say(f"with gaps: {doc['sample']['with_gaps']}")
    edges = Table("edge", "count", "campaigns", title="Edges")
    for eid, count in doc["edges"].items():
        edges.add_row(Text(eid), Text(str(count)), Text(str(doc["edge_campaigns"][eid])))
    console.print(edges)

    def covered(value, shown, campaigns):
        return Text(f"{'not recorded' if value is None else shown} {campaigns}/{size}")

    nodes = Table("node", "visits", "time", "cost", "runs", "unrecorded", title="Nodes")
    for node in FL.definition()["nodes"]:
        row = doc["nodes"][node["id"]]
        name = f"{'  ' if node['parent'] else ''}{node['id']}"
        unit = "s agent" if row["time_basis"] == "agent" else "s"
        spent = covered(row["time_s"], f"{row['time_s']}{unit}", row["time_campaigns"])
        if node["id"] == doc["dominant"]:
            spent.append(" (most time)")
        cost = row["cost_usd"]
        nodes.add_row(Text(name), Text(str(row["visits"])), spent,
                      covered(cost, f"${cost or 0:.2f}", row["cost_campaigns"]),
                      Text(str(row["runs"])), Text(str(row["cost_unrecorded_runs"])))
    console.print(nodes)
    if doc["unplaced"]["runs"]:
        cost = doc["unplaced"]["cost_usd"]
        say(f"unplaced: {doc['unplaced']['runs']} runs, cost "
            f"{'not recorded' if cost is None else f'${cost:.2f}'}")
    if doc["other"]:
        say("other transitions:")
        for row in doc["other"]:
            say(f"  {row['from']} -> {row['to']}  {row['count']} in {row['campaigns']} campaigns")
    if doc["unreadable"]:
        say("unreadable campaigns:")
        for row in doc["unreadable"]:
            say(f"  {row['campaign']}  {row['reason']}")


def waits_options(fn):
    """`--since`, `--until` and `--json` of the two `waits` commands (SPEC-0664)."""
    for opt in (click.option("--json", "as_json", is_flag=True, help="emit the waits JSON"),
                click.option("--until", help="period end: ISO date/timestamp or an age (24h, 7d)"),
                click.option("--since", help="period start: ISO date/timestamp or an age")):
        fn = opt(fn)
    return fn


def waits_period(since, until, now) -> dict:
    try:
        return {"since": WT.parse_when(since, now), "until": WT.parse_when(until, now),
                "now": now}
    except ValueError as e:
        raise click.BadParameter(str(e))


def print_waits(doc) -> None:
    """The text form of an `nw.waits.v1` or `nw.waits.project.v1` document, as plain text (no
    markup, no control characters)."""
    from .dashboard.campaign import clean

    def say(line, to=console):
        to.print(Text(clean(line)), soft_wrap=True)

    def took(s):
        s = int(round(s))
        h, m = divmod(s // 60, 60)
        return f"{h}h {m:02d}m" if h else f"{m}m {s % 60:02d}s"

    def cause(c, detail=None):
        return WT.CAUSES[c] + (f" ({detail})" if detail else "")

    def limit(backend):                  # SPEC-0872: with the reset time while the limit holds
        return (doc.get("limit_labels") or {}).get(backend) or f"usage limit ({backend})"

    def ranked(totals):
        """`[(words, seconds)]`, the longest first; one row per limited backend."""
        rows = [(cause(c), s) for c, s in totals["causes"].items() if s and c != "usage_limit"]
        rows += [(limit(b), s) for b, s in (totals.get("limits") or {}).items() if s]
        return sorted(rows, key=lambda kv: -kv[1])

    total = doc["totals"]
    say(f"{doc.get('campaign') or doc['project']}: working {took(total['work_s'])}, "
        f"waiting {took(total['wait_s'])}")
    for words, s in ranked(total):
        say(f"  {words}: {took(s)}")
    segs, current = doc.get("segments") or [], doc.get("current") or {}
    for n, seg in enumerate(segs):
        if seg["kind"] != "wait":
            continue
        if seg["cause"] != "usage_limit":
            words = cause(seg["cause"], seg["detail"])
        elif n == len(segs) - 1 and current.get("label") and not doc.get("until") \
                and seg["detail"] == current.get("detail"):      # the wait in force, not clipped
            words = current["label"]
        else:
            words = f"usage limit ({seg['detail']})"
        say(f"{seg['start']}  {seg['end']}  {words}")
    for row in doc.get("campaigns") or []:
        top = ranked(row["totals"])
        largest = f", mostly {top[0][0]} {took(top[0][1])}" if top else ""
        say(f"{row['campaign']}  {row['state']}  working {took(row['totals']['work_s'])}, "
            f"waiting {took(row['totals']['wait_s'])}{largest}")
    for gap in doc["gaps"]:
        say(f"gap: {gap}", R.err_console)


def attach(campaign_group):
    """Register the campaign subcommands on `campaign_group` (SPEC-0171)."""

    @campaign_group.command("waits")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @waits_options
    @click.pass_obj
    def campaign_waits(cfg, campaign, since, until, as_json):
        """Working and waiting time of CAMPAIGN, waiting split by cause (SPEC-0664)."""
        cid = _campaign_arg(cfg, campaign)
        period = waits_period(since, until, dt.datetime.now().astimezone())
        try:
            doc = WT.campaign_report(cfg, cid, **period)
        except (ValueError, OSError) as e:
            raise click.ClickException(str(e))
        _dump_json(doc) if as_json else print_waits(doc)

    @campaign_group.command("list")
    @click.option("--all", "include_terminal", is_flag=True,
                  help="include MERGED / HANDED_OFF / ABANDONED campaigns")
    @click.option("--project", shell_complete=C.complete_project, help="filter by project")
    @click.option("--spec", "spec_id", shell_complete=C.complete_any_spec_id,
                  help="filter by spec id")
    @click.option("--state", shell_complete=C.complete_campaign_state, help="filter by state")
    @click.option("--json", "as_json", is_flag=True, help="emit nw.campaigns.v1 JSON")
    @click.pass_obj
    def campaign_list(cfg, include_terminal, project, spec_id, state, as_json):
        """Campaigns, newest first (non-terminal unless --all)."""
        rows = store.list_campaigns(cfg, include_terminal=include_terminal, project=project,
                                    spec_id=spec_id, state=state)
        backlog = ({b["campaign"]: b for b in Q.backlog_view(cfg)}
                   if any(s.get("state") == "QUEUED" for s in rows) else {})
        items = [_summary(s, cfg, backlog) for s in rows]
        if as_json:
            _dump_json({"schema": "nw.campaigns.v1", "campaigns": items})
            return
        scope = "all" if include_terminal else "open"
        WN.Namer(cfg).annotate(items)
        console.print(_list_table(f"Campaigns  ({scope}; {len(rows)} shown)", items,
                                  console.width, backlog))

    @campaign_group.command("show")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.option("--raw", is_flag=True,
                  help="the last raw ledger events instead of the story (SPEC-0433)")
    @click.option("--expand", "-x", is_flag=True,
                  help="also print each story line's details (findings, gate results, raw notes)")
    @click.option("--json", "as_json", is_flag=True,
                  help="emit nw.campaign.v1 JSON (last_events plus the nw.campaign.story.v1 story)")
    @click.pass_obj
    def campaign_show(cfg, campaign, raw, expand, as_json):
        """State of one campaign plus its story: the ledger grouped by loop and phase, one line
        per run, gate, review round and rebase (SPEC-0433). `--raw` shows the last raw events.
        CAMPAIGN is a campaign id, or a spec id (its newest open campaign)."""
        campaign = _campaign_arg(cfg, campaign)
        try:
            st = dict(store.read_state(cfg, campaign))
        except ValueError as e:
            raise click.ClickException(str(e))
        st["schema"] = "nw.campaign.v1"
        st["last_events"] = store.read_ledger(cfg, campaign, tail=5)
        wt_path = (st.get("repo") or {}).get("worktree")
        st["worktree_present"] = bool(wt_path and os.path.isdir(wt_path))
        st["remote_gate"] = Q.remote_gate_view(cfg, st)                # SPEC-0356
        st["cost_by_worker"] = PG.cost_by_worker(                      # SPEC-0345
            store.read_ledger(cfg, campaign, types=["run.end"]))
        settings, problems = AD.effective(cfg, st.get("project"))       # SPEC-0675
        st["auto_decisions"] = {**settings, "problems": problems}
        st.setdefault("judgements", [])                                 # SPEC-0710
        events = store.read_ledger(cfg, campaign)
        machine = WK.shown_place(cfg, None, events)                     # SPEC-0862
        story = None
        if as_json or not raw:
            story = TL.story(events, campaign=campaign, state=st, now=store.now_iso(),
                             machine=machine, pictures=ATT.story_pictures(cfg, st))
        if as_json:
            st["story"] = story
            ask = {"campaign": campaign, "project": st.get("project"),
                   "spec_id": st.get("spec_id"), "idea_id": (st.get("idea") or {}).get("id")}
            _dump_json(I.with_identity(cfg, [st], [ask])[0])        # SPEC-0729
            return
        r = _summary(st)
        namer = WN.Namer(cfg)
        names = namer.campaign(r["id"], r)
        # SPEC-0682: tag and name lead, on a line of their own
        console.print(Text.assemble(WN.project_tag(names.get("project")), "  ",
                                    (WN.work_name(names, fallback=r["label"]), "bold")),
                      highlight=False)
        console.print(f"[bold]{r['id']}[/]  {r['state']}  profile {r['profile'] or '-'}"
                      + _sources_suffix(cfg, st), highlight=False)
        cap = f" / ${r['cap_usd']:.2f}" if r["cap_usd"] else ""
        est = f" (~${r['estimated_usd']:.2f} est.)" if r["estimated_usd"] > 0 else ""
        console.print(f"  loops {r['loops']}  runs {r['runs']}  cost ${r['cost_usd']:.2f}{est}{cap}")
        costs = st["cost_by_worker"]
        if costs and (machine or set(costs) != {"local"}):             # SPEC-0862
            console.print("  cost by worker  " + "  ".join(
                f"{machine if k == 'local' else k} ${v:.2f}" for k, v in sorted(costs.items())),
                highlight=False)
        rg_line = Q.remote_gate_line(st["remote_gate"], machine=machine)
        if rg_line:
            console.print(Text("  " + rg_line), highlight=False)
        sizing = st.get("sizing") or {}
        if sizing:                                                     # SPEC-0219
            src = f" ({sizing['source']})" if sizing.get("source") else ""
            console.print(f"  size {sizing.get('size') or '-'}  tone {sizing.get('tone') or '-'}  "
                          f"profile {r['profile'] or '-'}{src}", highlight=False)
            console.print(f"  sizing: {sizing.get('reason') or '-'}"
                          + (f" — {sizing['rationale']}" if sizing.get("rationale") else ""),
                          highlight=False)
        repo = st.get("repo") or {}
        if repo:
            missing = "" if st["worktree_present"] else " (missing)"
            console.print(f"  branch {repo.get('branch') or '-'}  worktree {wt_path or '-'}{missing}")
        merge = st.get("merge") or {}
        if st.get("kind") == "merge":                                  # SPEC-0233
            console.print(f"  merge {merge.get('branch')} (requested by "
                          f"{merge.get('requested_by')}; head at request "
                          f"{str(merge.get('head_at_request') or '-')[:10]}; worktree "
                          f"{'created' if merge.get('own_worktree') else 'adopted'})",
                          highlight=False)
        split = st.get("split") or {}
        if st.get("kind") == "split":                                  # SPEC-0290
            console.print(f"  split of {split.get('original')} into "
                          f"{len(split.get('parts') or [])} parts", highlight=False)
            for i, part in enumerate(split.get("parts") or [], 1):
                sid = part.get("spec_id")
                name = (WN.work_name(namer.spec(r["project"], sid)) if sid else "(pending)")
                console.print(Text(f"  part {i}: {name}  {part.get('title')}"), highlight=False)
        lr = st.get("last_review") or {}
        if lr.get("verdict") is not None:
            adv = lr.get("advisory") or []
            majors = sum(1 for f in adv if f.get("severity") == "major")
            console.print(f"  review: score {lr.get('score')}  {lr['verdict']}  "
                          f"advisory {len(adv)} ({majors} major)")
        fu = (st.get("close") or {}).get("followups") or {}
        if fu.get("idea_id"):
            console.print(f"  follow-ups {fu['idea_id']} "
                          f"({len(fu.get('filed') or [])} listed, {len(fu.get('capped') or [])} "
                          f"capped)", highlight=False)
        for f in fu.get("capped") or []:
            console.print(Text(f"  [capped] {f.get('severity')} {f.get('title')}",
                               style="yellow"), highlight=False)
        for f in fu.get("filed") or []:
            console.print(Text(f"  follow-up {f.get('idea_id')} {f.get('severity')} "
                               f"{f.get('title')}"), highlight=False)
        for f in fu.get("unfiled") or []:
            console.print(Text(f"  [unfiled] {f.get('severity')} {f.get('title')}: "
                               f"{f.get('error')}", style="yellow"), highlight=False)
        for f in fu.get("waived") or []:
            console.print(Text(f"  [waived] {f.get('severity')} {f.get('title')}: "
                               f"{f.get('waive_reason')}"), highlight=False)
        for f in fu.get("dropped") or []:                              # SPEC-0688
            console.print(Text(f"  [dropped] {f.get('severity')} {f.get('title')}: "
                               f"{f.get('why')}"), highlight=False)
        for line in AD.show_lines(cfg, st):                            # SPEC-0675
            console.print(Text(f"  {line}"), highlight=False)
        from . import remainders as RMD
        for line in RMD.show_lines(cfg, st):                           # SPEC-0702
            console.print(Text(f"  {line}"), highlight=False)
        if st.get("park"):
            p = st["park"]
            console.print(f"  [yellow]parked[/] {p.get('reason')}: {p.get('detail', '')}  "
                          f"→ resume to {p.get('resume_to')}")
        hold = Q.hold_line(st)                                        # SPEC-0631
        if hold:
            console.print(Text(f"  {hold}", style="yellow"), highlight=False)
        if raw:
            for ev in st["last_events"]:
                console.print(Text("  ") + R.campaign_event(ev), highlight=False)
            return
        _print_story(story, expand)

    @campaign_group.command("log")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.option("--type", "types", multiple=True, help="only these event types (repeatable)")
    @click.option("--tail", type=int, default=None, help="last N events")
    @click.option("--json", "as_json", is_flag=True, help="emit nw.campaign.log.v1 JSON")
    @click.pass_obj
    def campaign_log(cfg, campaign, types, tail, as_json):
        """The campaign's append-only ledger. CAMPAIGN is a campaign id, or a spec id (its
        newest open campaign)."""
        campaign = _campaign_arg(cfg, campaign)
        try:
            store.read_state(cfg, campaign)
        except ValueError as e:
            raise click.ClickException(str(e))
        events = store.read_ledger(cfg, campaign, types=types or None, tail=tail)
        if as_json:
            _dump_json({"schema": "nw.campaign.log.v1", "campaign": campaign, "events": events})
            return
        for ev in events:
            console.print(R.campaign_event(ev), highlight=False)
        if not events:
            console.print("[dim]no events[/]")

    @campaign_group.command("flow")
    @click.argument("campaign", required=False, shell_complete=C.complete_campaign_id)
    @click.option("--json", "as_json", is_flag=True,
                  help="emit nw.flow.v1, nw.flow.overlay.v1 with CAMPAIGN, or "
                       "nw.flow.aggregate.v1 with --aggregate")
    @click.option("--aggregate", is_flag=True, help="sum the flow across campaigns")
    @click.option("--project", shell_complete=C.complete_project,
                  help="only this project (with --aggregate)")
    @click.option("--since", help="closed (else created) on or after this date (with --aggregate)")
    @click.option("--until", help="closed (else created) on or before this date (with "
                                  "--aggregate)")
    @click.pass_obj
    def campaign_flow(cfg, campaign, as_json, aggregate, project, since, until):
        """The agentic flow (nodes and edges), CAMPAIGN laid over it (SPEC-0609), or with
        --aggregate many campaigns laid over it (SPEC-0614). CAMPAIGN is a campaign id, or a
        spec id (its newest open campaign)."""
        if aggregate and campaign is not None:
            raise click.UsageError("--aggregate takes no CAMPAIGN")
        if not aggregate and (project, since, until) != (None, None, None):
            raise click.UsageError("--project, --since and --until need --aggregate")
        if aggregate:
            try:
                doc = FLR.AggregateReader(cfg).read(project=project, since=since, until=until)
            except ValueError as e:
                raise click.UsageError(str(e))
            show = _print_flow_aggregate
        elif campaign is None:
            doc, show = FL.definition(), _print_flow_definition
        else:
            doc, show = _flow_overlay(cfg, _campaign_arg(cfg, campaign)), _print_flow_overlay
        if as_json:
            _dump_json(doc)
            return
        show(doc)

    @campaign_group.command("artifacts")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.option("--json", "as_json", is_flag=True, help="emit nw.flow.artifacts.v1")
    @click.pass_obj
    def campaign_artifacts(cfg, campaign, as_json):
        """What CAMPAIGN's review personas passed between them, per loop (SPEC-0613). CAMPAIGN
        is a campaign id, or a spec id (its newest open campaign)."""
        doc = _artifacts(cfg, _campaign_arg(cfg, campaign))
        if as_json:
            _dump_json(doc)
            return
        _print_artifacts(doc)

    @campaign_group.command("history")
    @click.argument("campaign", required=False, shell_complete=C.complete_campaign_id)
    @click.option("--list", "as_list", is_flag=True, help="list all campaign histories")
    @click.option("--rebuild-cache", "rebuild_cache", is_flag=True, help="rebuild the history cache")
    @click.option("--project", help="filter the list by project")
    @click.option("--state", type=click.Choice(["merged", "handed_off", "abandoned", "live", "all"]),
                  default="all", show_default=True)
    @click.option("--spec", "spec_id", help="filter the list by spec id")
    @click.option("--since", help="closed/created at or after YYYY-MM-DD or ISO-8601")
    @click.option("--until", help="closed/created at or before YYYY-MM-DD or ISO-8601")
    @click.option("--min-cost", type=float, help="minimum campaign cost in USD")
    @click.option("--json", "as_json", is_flag=True)
    @click.pass_context
    def campaign_history(ctx, campaign, as_list, rebuild_cache, project, state, spec_id, since,
                         until, min_cost, as_json):
        cfg = ctx.obj
        """Derived history for exactly one CAMPAIGN, --list, or --rebuild-cache.

        List, records, and CAMPAIGN use cache=None: the pure reader unless config
        agentic.history.cache is true (and cache_dir is set; SPEC-0536).
        --rebuild-cache always builds under cache_dir."""
        modes = sum(bool(x) for x in (campaign, as_list, rebuild_cache))
        if modes != 1:
            raise click.UsageError(
                "exactly one of CAMPAIGN, --list, and --rebuild-cache is required")
        if rebuild_cache:
            cmdline = click.core.ParameterSource.COMMANDLINE
            extra = {p for p in (
                "as_list", "rebuild_cache", "project", "state", "spec_id", "since", "until",
                "min_cost", "campaign", "as_json",
            ) if ctx.get_parameter_source(p) == cmdline}
            if "state" in extra and state == "all":
                extra.discard("state")
            if extra - {"as_json", "rebuild_cache"}:
                raise click.UsageError("--rebuild-cache accepts --json only")
            from . import history_cache as HC
            if HC._writable_root(cfg, True) is None:
                raise click.ClickException("cache: not writable")
            def progress(done, total):
                if done % 50 == 0 and sys.stderr.isatty():
                    R.err_console.print(Text(f"history: {done}/{total}"))
            try:
                result = H.rebuild_cache(cfg, progress=progress)
            except OSError:
                raise click.ClickException("cache: not writable")
            if as_json:
                _dump_json(result)
                return
            console.print(
                Text(f"history cache rebuilt: {result['campaigns']} campaigns, "
                     f"{result['records']} records"),
                highlight=False,
            )
            return
        try:
            if as_list:
                def progress(done, total):
                    if done % 50 == 0 and sys.stderr.isatty():
                        R.err_console.print(Text(f"history: {done}/{total}"))
                rows = H.filter_index(
                    H.history_index(cfg, progress=progress), project=project, state=state,
                    spec=spec_id, since=since, until=until, min_cost=min_cost,
                )
                _history_cache_unwritable_warn(cfg)
                if as_json:
                    _dump_json({"schema": SC.HISTORY_INDEX_SCHEMA, "rows": rows})
                    return
                from . import listview as LV
                from .cli_queue import _col
                views = [dict(row) for row in rows]
                WN.Namer(cfg).annotate(views)
                stacked = console.width < WN.STACK_BELOW
                cells = [{"campaign": WN.identity_cell(row, stacked=stacked),
                          "state": str(row.get("state") or ""),
                          "cost": f"${float(row.get('cost_usd') or 0):.2f}",
                          "dominant": str((row.get("dominant") or {}).get("wall") or "")}
                         for row in views]
                console.print(LV.render(
                    f"Campaign history ({len(rows)})",
                    [_col("campaign", "campaign", fixed=True), _col("state", "state", fixed=True),
                     _col("cost", "cost"), _col("dominant", "dominant", rank=7)],
                    WN.grouped(list(zip(views, cells))), console.width))
                return
            doc = H.campaign_history(cfg, campaign)
            _history_cache_unwritable_warn(cfg)
        except ValueError as exc:
            if campaign and (not _campaign_dir_exists(cfg, campaign)
                             or H._campaign_dir(cfg, campaign) is None):
                raise click.ClickException(f"campaign {campaign} not found")
            raise click.UsageError(str(exc))
        if as_json:
            _dump_json(doc)
            return
        header = doc["header"]
        # SPEC-0693: tag and name on their own first line
        console.print(WN.tagged(WN.Namer(cfg).campaign(header["campaign"]), cfg=cfg))
        console.print(Text(
            f"{header['campaign']}  {header.get('state') or '-'}  "
            f"{header.get('project') or '-'}  loops {header.get('loops')}/{header.get('loop_max')}"
        ))
        phases = Table("phase", "wall", "share", "bar", "run", "gate", "gate-wait",
                       "runner-down", "other", "cost", "runs")
        wall = max(1, header.get("wall_s") or 0)
        for row in doc["phases"]:
            share = row["wall_s"] / wall
            phases.add_row(
                Text(row["phase"]), Text(str(row["wall_s"])), Text(f"{share:.0%}"),
                Text("█" * round(share * 12)), Text(str(row["run_s"])), Text(str(row["gate_s"])),
                Text(str(row["gate_wait_s"])), Text(str(row["runner_down_s"])),
                Text(str(row["other_s"])), Text(f"${row['cost_usd']:.2f}"),
                Text(str(row["runs"])),
            )
        console.print(phases)
        dominant = doc["dominant"]
        console.print(Text(f"dominant: wall={dominant['wall'] or '-'} "
                           f"cost={dominant['cost'] or '-'} working={dominant['working'] or '-'}"))
        for row in doc["timeline"][-30:]:
            console.print(Text(f"{row.get('ts') or '-'}  {row.get('kind') or '-'}  "
                               f"{row.get('summary') or ''}"))
        if doc["runs"]:
            table = Table("run", "persona", "phase", "status", "cost", title="Runs")
            for row in doc["runs"]:
                table.add_row(*(Text(str(value or "")) for value in (
                    row["run_id"], row["persona"], row["phase"], row["status"],
                    f"${float(row.get('cost_usd') or 0):.2f}",
                )))
            console.print(table)
        if doc["gaps"]:
            console.print(Text("gaps:"))
            for gap in doc["gaps"]:
                console.print(Text(f"  {gap}"))

    @campaign_group.command("records")
    @click.option("--campaign")
    @click.option("--agent", multiple=True)
    @click.option("--kind", multiple=True)
    @click.option("--project")
    @click.option("--severity", multiple=True)
    @click.option("--status", multiple=True)
    @click.option("--since")
    @click.option("--until")
    @click.option("--query")
    @click.option("--limit", type=click.IntRange(min=0), default=None)
    @click.option("--json", "as_json", is_flag=True)
    @click.pass_obj
    def campaign_records(cfg, campaign, agent, kind, project, severity, status, since, until,
                         query, limit, as_json):
        """Search derived findings and decisions across campaigns."""
        try:
            rows = H.history_records(
                cfg, campaign=campaign, agent=agent or None, kind=kind or None, project=project,
                severity=severity or None, status=status or None, since=since, until=until,
                query=query, limit=limit if limit is not None else (None if as_json else 200),
            )
            _history_cache_unwritable_warn(cfg)
        except ValueError as exc:
            raise click.UsageError(str(exc))
        if as_json:
            _dump_json({"schema": SC.HISTORY_RECORD_SCHEMA, "records": rows})
            return
        for row in rows:
            console.print(Text("  ".join(str(row.get(key) or "-") for key in (
                "ts", "source", "kind", "agent", "campaign", "severity", "status", "title"
            ))))

    @campaign_group.command("runs")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.option("--json", "as_json", is_flag=True, help="emit nw.campaign.runs.v1 JSON")
    @click.pass_obj
    def campaign_runs(cfg, campaign, as_json):
        """One row per persona run: cost, exit, errors, transient?, verdict status. CAMPAIGN
        is a campaign id, or a spec id (its newest open campaign)."""
        campaign = _campaign_arg(cfg, campaign)
        try:
            runs = RN.campaign_runs(cfg, campaign)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": "nw.campaign.runs.v1", "campaign": campaign, "runs": runs})
            return
        if not runs:
            console.print("[dim]no runs yet[/]")
            return
        console.print(_runs_table(campaign, runs))

    @campaign_group.command("run")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.argument("run")
    @click.option("--json", "as_json", is_flag=True, help="emit nw.campaign.run.v1 JSON")
    @click.pass_obj
    def campaign_run(cfg, campaign, run, as_json):
        """One run in full: verdict, must_fix / blockers, error / stderr tails, file paths.
        RUN is a run id (001-implementer) or a unique prefix (001). CAMPAIGN is a campaign id,
        or a spec id (its newest open campaign)."""
        campaign = _campaign_arg(cfg, campaign)
        try:
            rec = RN.campaign_run(cfg, campaign, run)
        except ValueError as e:
            raise click.ClickException(str(e))
        if as_json:
            _dump_json({"schema": "nw.campaign.run.v1", "campaign": campaign, "run": rec})
            return
        _print_run(rec)

    @campaign_group.command("tail")
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.option("--run", "run", default=None,
                  help="run id (001-implementer) or unique prefix; default the newest run")
    @click.option("--follow", "-f", is_flag=True, help="keep reading until the run ends")
    @click.option("--raw", is_flag=True, help="print the stream-json lines as they are")
    @click.option("--follow-campaign", is_flag=True,
                  help="follow the campaign across its runs until interrupted (the herdr run "
                       "pane viewer, SPEC-0366); --run/--follow are ignored")
    @click.pass_obj
    def campaign_tail(cfg, campaign, run, follow, raw, follow_campaign):
        """A persona run as a readable transcript (SPEC-0362): tool calls with a short result
        summary, assistant text, running cost vs budget, the final result. Reads
        runs/<run>/stream.jsonl; a run launched without stream capture shows its result.
        CAMPAIGN is a campaign id, or a spec id (its newest open campaign)."""
        from . import tail as TL
        campaign = _campaign_arg(cfg, campaign)
        if follow_campaign:
            import signal

            from .scoped_signals import scoped

            def _bye(signum, frame):
                raise KeyboardInterrupt
            # SPEC-0528: the handlers end with the command (an in-process run keeps none)
            with scoped({signal.SIGTERM: _bye, signal.SIGHUP: _bye}):
                try:
                    rc = TL.follow_campaign(cfg, campaign, raw=raw, out=console)
                except ValueError as e:
                    raise click.ClickException(str(e))
                except KeyboardInterrupt:
                    rc = 130
            sys.exit(rc)
        try:
            run_dir = TL.resolve(cfg, campaign, run)
        except ValueError as e:
            raise click.ClickException(str(e))
        try:
            sys.exit(TL.tail(cfg, run_dir, follow=follow, raw=raw, out=console))
        except KeyboardInterrupt:
            sys.exit(130)

    @campaign_group.command("note")
    @click.argument("args", nargs=-1, required=True)
    @click.option("--author", default=None,
                  help="persona or agent name; recorded as by=agent:<author>")
    @click.pass_obj
    def campaign_note(cfg, args, author):
        """Append a note. CAMPAIGN defaults to $NW_CAMPAIGN (set inside persona runs).

        \b
        nw campaign note SPEC-0170-20261026-a3f9 "checked the fixture"
        NW_CAMPAIGN=… nw campaign note "found the cause" --author implementer
        """
        env_id = os.environ.get("NW_CAMPAIGN")
        args = list(args)
        if len(args) >= 2 and _campaign_dir_exists(cfg, args[0]):
            campaign, text = args[0], " ".join(args[1:])
        elif env_id:
            campaign, text = env_id, " ".join(args)
        else:
            raise click.UsageError(
                "campaign required: pass CAMPAIGN before the text or set NW_CAMPAIGN")
        try:
            store.read_state(cfg, campaign)
        except ValueError as e:
            raise click.ClickException(str(e))
        by, who = note_actor(cfg, os.environ, author)
        rec = store.append_event(cfg, campaign, "note", {"text": text, "author": who}, by=by)
        console.print(f"[green]✓[/] note #{rec['seq']} ← {campaign}")

    @campaign_group.command("export")
    @click.option("--format", "fmt", type=click.Choice(K.EXPORT_FORMATS), default="jsonl",
                  show_default=True, help="jsonl and csv always; parquet needs pyarrow")
    @click.option("--out", "out", type=click.Path(file_okay=False), default=None,
                  help="export directory (must not exist or be empty); default "
                       "<data_dir>/agentic/exports/<YYYYMMDD-HHMMSS>/")
    @click.option("--project", shell_complete=C.complete_project, help="only this project")
    @click.option("--since", type=click.DateTime(["%Y-%m-%d"]), default=None,
                  help="only campaigns created on or after YYYY-MM-DD (configured timezone)")
    @click.option("--terminal-only", is_flag=True, help="only MERGED / HANDED_OFF / ABANDONED")
    @click.option("--table", type=click.Choice(K.EXPORT_TABLES), default=None,
                  help="with --stdout: the one table to print")
    @click.option("--stdout", "to_stdout", is_flag=True,
                  help="print --table as jsonl or csv instead of writing files")
    @click.option("--json", "as_json", is_flag=True, help="emit the manifest as JSON")
    @click.pass_obj
    def campaign_export(cfg, fmt, out, project, since, terminal_only, table, to_stdout, as_json):
        """Export campaigns, runs and findings as flat tables (nw.campaign.export.v1) for
        analysing how well specs were sized. Read-only; every run is a full snapshot.

        \b
        nw campaign export                          jsonl files under <data_dir>/agentic/exports/
        nw campaign export --format csv --out /tmp/x --since 2026-10-01
        nw campaign export --table campaigns --stdout | duckdb -c "select * from read_json_auto('/dev/stdin')"
        """
        if to_stdout and not table:
            raise click.ClickException("--stdout needs --table campaigns|runs|findings")
        if table and not to_stdout:
            raise click.ClickException("--table is only used with --stdout")
        if to_stdout and fmt == "parquet":
            raise click.ClickException("--stdout supports jsonl or csv")
        if to_stdout and out:
            raise click.ClickException("--out and --stdout are exclusive")
        if fmt == "parquet" and not CE.have_pyarrow():
            raise click.ClickException(
                "--format parquet needs pyarrow (pip install pyarrow); use jsonl or csv")
        now = dt.datetime.now().astimezone()
        tables = CE.export_tables(cfg, project=project, since=since.date() if since else None,
                                  terminal_only=terminal_only, now=now)
        if to_stdout:
            sys.stdout.write(CE.render(tables[table], CE.COLUMNS[table], fmt))
            return
        existed = bool(out) and Path(out).expanduser().exists()
        out_dir = _export_dir(cfg, out, now)
        filters = {"project": project, "since": since.date().isoformat() if since else None,
                   "terminal_only": terminal_only}
        try:
            manifest = CE.write_export(tables, out_dir, fmt, filters=filters)
        except Exception as e:
            # never leave a half-written export: the directory was new or empty before.
            # Best effort and limited to our own files, so cleanup cannot mask `e`.
            for p in (*(out_dir / f"{n}.{fmt}" for n in CE.TABLES), out_dir / "manifest.json",
                      *out_dir.glob(".nw-export-*")):
                try:
                    p.unlink()
                except OSError:
                    pass
            if not existed:
                try:
                    out_dir.rmdir()
                except OSError:
                    pass
            raise click.ClickException(f"export failed, nothing written: {e}")
        if as_json:
            _dump_json({**manifest, "out": str(out_dir)})
            return
        console.print(f"[green]✓[/] exported to {out_dir}", highlight=False)
        for name, t in manifest["tables"].items():
            console.print(f"  {t['file']:<16} {t['rows']} rows", highlight=False)

    @campaign_group.command("prompt", hidden=True)
    @click.argument("campaign", shell_complete=C.complete_campaign_id)
    @click.argument("persona", type=click.Choice(K.PERSONA_NAMES))
    @click.pass_obj
    def campaign_prompt(cfg, campaign, persona):
        """Print the prompt a persona would get for this campaign, without running it
        (SPEC-0174). Debugging aid; byte-identical to what the runner saves as prompt.md."""
        from . import personas as PS
        from .profiles import resolve_profile

        try:
            st = store.read_state(cfg, campaign)
            profile = resolve_profile(cfg, st.get("profile"),
                                      project_root=(st.get("repo") or {}).get("root"))
        except ValueError as e:
            raise click.ClickException(str(e))
        project_cfg = None
        if st.get("project"):
            try:
                from . import project as P
                project_cfg = P.project_config(cfg, st["project"])
            except ValueError:
                project_cfg = None       # no .nw/project.yaml yet: render without context files
        previous = store.read_ledger(cfg, campaign, types=["run.end"], tail=2)
        ctx = PS.build_context(cfg, st, project_cfg, loop_max=profile.get("loop_max"),
                               previous=previous,
                               extra=PS.persona_extra(st, persona, project_cfg))
        import sys
        sys.stdout.write(PS.build_prompt(persona, ctx))

    return campaign_group
