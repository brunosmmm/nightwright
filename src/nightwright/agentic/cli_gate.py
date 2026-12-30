"""`nw gate` (SPEC-0381): standalone remote gate jobs -- gate a worktree or a branch on a worker
box without a campaign. `run` creates (or reuses) a GATEJOB and either runs it in this process
(`--wait`) or in a detached child (`--detach`, the hidden `_exec`); `status`, `logs`, `cancel`
and `list` read and steer the records under `<agentic>/gatejobs/`."""
from __future__ import annotations

import functools
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import click

from . import attachments as ATT
from . import cli_constants as K
from . import gate_agent_tests as AT
from .. import completion as C
from ..console import console
from ..report import _dump_json
from . import gate_jobs as J
from . import otel as OT
from .journey import INFRA_LABELS
from .scoped_signals import stop_on_signals as _stop_on_signals


@click.group("gate")
def gate_group():
    """Standalone remote gate jobs (SPEC-0381): run a project's gates on a worker.

    \b
    nw gate run                        gate this worktree's commit on a worker, wait
    nw gate run --branch B --detach    gate a branch tip in the background
    nw gate status GATEJOB-0001        a job's state (--json: nw.gatejob.v1)
    nw gate logs GATEJOB-0001 [GATE]   its gate logs
    nw gate cancel GATEJOB-0001        stop a waiting or running job
    nw gate test --cmd CMD             an agent's heavy tests, on its current files
    nw gate cadence run JOB            force a cadence job on the runner's next start
    """


def _in_session(role: str):
    """Run a command body inside `otel.session` (SPEC-0599): telemetry starts first and is
    flushed in a `finally`, so the body's `sys.exit(...)` paths still export."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapped(cfg, *a, **kw):
            with OT.session(cfg, role):
                return fn(cfg, *a, **kw)
        return wrapped
    return deco


def _report(cfg, rec: dict, as_json: bool, reused: bool = False) -> int:
    out = J.payload(cfg, rec, reused=reused)
    if as_json:
        _dump_json(out)
        return out["exit"] if out["exit"] is not None else 0
    st = out["status"]
    where = f" on {out['worker']}" if out["worker"] else ""
    dur = f" in {out['duration']}s" if out["duration"] is not None else ""
    # SPEC-0641: an infra outcome (OOM kill, ...) is not a red test, so say which it was.
    labels = [None if g["ok"] or not g.get("infra")
              else INFRA_LABELS.get(g["infra"], g["infra"]) for g in out["gates"]]
    why = dict.fromkeys(label for g, label in zip(out["gates"], labels)
                        if label and g["required"])
    infra = f" ({', '.join(why)})" if why else ""
    console.print(f"{out['id']}: {st}{infra}{where}{dur}"
                  + (" (reused a running job)" if reused else ""), highlight=False)
    for g, label in zip(out["gates"], labels):
        mark = "ok" if g["ok"] else (label or ("FAIL" if g["required"] else "fail"))
        if not (g["ok"] or g["required"]):
            mark += " (optional)"
        console.print(f"  {g['name']}: {mark}  {g.get('log') or ''}", highlight=False)
    if out["failing"]:
        console.print("failing: " + ", ".join(out["failing"][:20]), highlight=False)
    if out["changed"]:
        console.print("gates changed files on the worker: " + ", ".join(out["changed"][:10]),
                      highlight=False)
    if out["error"] and st not in ("passed", "failed"):
        console.print(out["error"], highlight=False)
    console.print(f"logs: {out['log_dir']}", highlight=False)
    pictures = Path(out["log_dir"]) / ATT.GATE_PICTURES      # SPEC-1003
    for p in sorted(pictures.iterdir()) if pictures.is_dir() else []:
        kind = "pictures" if p.is_dir() else "pictures refused" if p.suffix == ".refused" else ""
        if kind:
            console.print(f"{kind}: {p}", highlight=False, markup=False, soft_wrap=True)
    return out["exit"] if out["exit"] is not None else 0


@gate_group.command("run")
@click.option("--project", default=None, help="registered project (default: the cwd's)")
@click.option("--worktree", "worktree", default=None, type=click.Path(file_okay=False),
              help="worktree to gate (default: cwd); HEAD, or a stash commit of a dirty tree")
@click.option("--branch", default=None, help="gate this branch's tip instead of a worktree")
@click.option("--base", default=None, help="base ref for NW_BASE (default: merge.base)")
@click.option("--tier", default="loop", type=click.Choice(K.GATE_TIERS), show_default=True,
              help="which project gates run")
@click.option("--cmd", "cmds", multiple=True,
              help="ad-hoc gate command (repeatable; replaces the project gates)")
@click.option("--cpus", type=int, default=None,
              help="Slurm cpus for --cmd gates, capped by agentic.gate_jobs.adhoc.max_cpus "
                   "(default 3)")
@click.option("--mem", default=None,
              help="Slurm memory for --cmd gates, e.g. 12G or 512M, capped by "
                   "agentic.gate_jobs.adhoc.max_mem (default 3G)")
@click.option("--licenses", multiple=True, metavar="NAME[:N]",
              help="Slurm licenses for --cmd gates (repeatable), only those listed in "
                   "agentic.gate_jobs.adhoc.licenses")
@click.option("--by", default=None,
              help="requester (default: $NW_MAILBOX_ADDR, else $USER@<project>)")
@click.option("--wait/--detach", default=True, help="block for the result (default) or not")
@click.option("--wait-s", type=float, default=None,
              help="seconds to wait for a token and a worker slot before exit 3 (default: "
                   "agentic.gate_jobs.wait_s, 1800)")
@click.option("--timeout-s", "gate_timeout_s", type=int, default=1200, show_default=True,
              help="per-gate timeout for ad-hoc --cmd gates (SPEC-0490)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.gatejob.v1 JSON")
@click.pass_obj
@_in_session("gate")
def gate_run(cfg, project, worktree, branch, base, tier, cmds, cpus, mem, licenses, by, wait,
             wait_s, gate_timeout_s, as_json):
    """Gate a worktree or a branch on a worker, without a campaign (SPEC-0381).

    Exit 0 green, 1 red, 2 cannot start, 3 worker unavailable (no placeable worker or no slot
    within --wait-s), 4 transport failure, 130 cancelled. Gates run only on workers.

    \b
    Example: nw gate run --project Meta-Tools --worktree . --tier close --json
    Heavy one-off job (SPEC-0571): nw gate run --cmd 'python solve.py' --cpus 8 --mem 12G
    --licenses jerome_target:1  (caps: agentic.gate_jobs.adhoc)"""
    if worktree and branch:
        raise click.UsageError("--worktree and --branch are exclusive")
    if (cpus is not None or mem is not None or licenses) and not cmds:
        raise click.UsageError("--cpus/--mem/--licenses need --cmd; project gates declare "
                               "`resources:` in .nw/project.yaml")
    if not J.settings(cfg)["enabled"]:
        console.print("standalone gate jobs are disabled (agentic.gate_jobs.enabled: false)")
        OT.record_exit(None, "adhoc" if cmds else tier, 2)
        sys.exit(2)
    J.gc(cfg)
    try:
        target = J.resolve(cfg, project=project, worktree=worktree, branch=branch, base=base,
                           tier=tier, cmds=cmds, gate_timeout_s=gate_timeout_s,
                           cpus=cpus, mem=mem, licenses=licenses)
    except J.JobError as e:
        console.print(f"nw gate run: {e.message}", highlight=False)
        OT.record_exit(None, "adhoc" if cmds else tier, e.code)
        sys.exit(e.code)
    if not J.worker_pools(cfg):
        console.print("worker unavailable: no placeable gate worker (nw workers list); "
                      "standalone gates run only on workers", highlight=False)
        OT.record_exit(target["project"], OT.tier_label(target), 3)
        sys.exit(3)
    if wait_s is None:
        wait_s = float(J.settings(cfg)["wait_s"])
    rec, reused = J.create(cfg, target, J.requester(by, target["project"]))
    if reused:
        if not wait:
            sys.exit(_report(cfg, rec, as_json, reused=True))
        with _stop_on_signals() as stop:
            rec = J.follow(cfg, rec["id"], stop=stop)
        sys.exit(_report(cfg, rec, as_json, reused=True))
    if not wait:
        log = J.job_dir(cfg, rec["id"]) / "exec.log"
        with open(log, "ab") as fh:
            p = subprocess.Popen([sys.executable, "-m", "nightwright", "gate", "_exec", rec["id"],
                                  "--wait-s", str(wait_s)], stdin=subprocess.DEVNULL,
                                 stdout=fh, stderr=subprocess.STDOUT, start_new_session=True,
                                 env=os.environ.copy())
        rec = J.update(cfg, rec["id"], pid=p.pid)
        sys.exit(_report(cfg, rec, as_json))
    with _stop_on_signals() as stop:
        rec = J.execute(cfg, rec["id"], stop=stop, wait_s=wait_s)
    sys.exit(_report(cfg, rec, as_json))


@gate_group.command("test")
@click.option("--cmd", "cmds", multiple=True, help="test command to run on a worker (repeatable)")
@click.option("--attach", default=None, metavar="GATEJOB-N", shell_complete=C.complete_gate_job,
              help="follow a test job that was still running")
@click.option("--project", default=None, shell_complete=C.complete_project,
              help="registered project (default: the cwd's)")
@click.option("--worktree", default=None, type=click.Path(file_okay=False),
              help="worktree whose files are tested (default: cwd)")
@click.option("--base", default=None, shell_complete=C.complete_git_ref,
              help="base ref for NW_BASE (default: $NW_BASE, else merge.base)")
@click.option("--wait-s", type=float, default=None,
              help="seconds to wait for a worker slot before exit 3 (default: "
                   "agentic.gate_jobs.agent.wait_s, 300)")
@click.option("--timeout-s", type=click.IntRange(min=1), default=None,
              help="per-step timeout (default: agent_tests.timeout_s, 1200)")
@click.option("--block-s", type=float, default=AT.DEFAULT_BLOCK_S, show_default=True,
              help="seconds to follow the job before exit 5")
@click.pass_obj
@_in_session("gate")
def gate_test(cfg, cmds, attach, project, worktree, base, wait_s, timeout_s, block_s):
    """Run heavy tests of this worktree's current files on a worker (SPEC-0798).

    Uncommitted and untracked files are included; the worktree is not changed. Runs the
    project's `agent_tests.setup` first. The tests run only on workers.

    \b
    Exit 0 passed, 1 failed, 2 cannot start, 3 no worker or slot, 4 transport failure,
    5 still running (re-attach), 130 cancelled.
    Example: nw gate test --cmd 'npm test'   then: nw gate test --attach GATEJOB-0007"""
    sys.exit(AT.run(cfg, cmds=cmds, attach=attach, project=project, worktree=worktree,
                    base=base, wait_s=wait_s, timeout_s=timeout_s, block_s=block_s))


@gate_group.command("_exec", hidden=True)
@click.argument("job_id")
@click.option("--wait-s", type=float, default=K.GATE_DEFAULT_WAIT_S)
@click.pass_obj
@_in_session("gate")
def gate_exec(cfg, job_id, wait_s):
    """Run a recorded job (the `--detach` child)."""
    with _stop_on_signals() as stop:
        rec = J.execute(cfg, job_id, stop=stop, wait_s=wait_s)
    sys.exit(J.EXIT.get(rec.get("status"), 2))


def _get(cfg, job_id) -> dict:
    try:
        J.job_dir(cfg, job_id)
    except ValueError as e:
        raise click.UsageError(str(e))
    rec = J.read(cfg, job_id)
    if rec is None:
        raise click.ClickException(f"no gate job {job_id}")
    return rec


@gate_group.command("status")
@click.argument("job_id")
@click.option("--json", "as_json", is_flag=True, help="emit nw.gatejob.v1 JSON")
@click.pass_obj
def gate_status(cfg, job_id, as_json):
    """A gate job's state; exits with its exit code once it has ended."""
    sys.exit(_report(cfg, _get(cfg, job_id), as_json))


@gate_group.command("logs")
@click.argument("job_id")
@click.argument("gate", required=False)
@click.option("--tail", "tail_n", type=int, default=0, help="only the last N lines of each log")
@click.pass_obj
def gate_logs(cfg, job_id, gate, tail_n):
    """Print a job's gate logs (one gate's with GATE)."""
    rec = _get(cfg, job_id)
    d = J.job_dir(cfg, rec["id"]) / "gates"
    logs = sorted(p for p in d.glob("*.log")) if d.is_dir() else []
    if gate:
        logs = [p for p in logs if p.stem.split("-", 1)[-1] == gate]
        if not logs:
            raise click.ClickException(f"no log for gate {gate} in {d}")
    if not logs:
        console.print(f"no gate logs yet in {d}", highlight=False)
        return
    for p in logs:
        text = p.read_text(encoding="utf-8", errors="replace")
        if tail_n > 0:
            text = "\n".join(text.splitlines()[-tail_n:])
        click.echo(f"==> {p} <==")
        click.echo(text)


@gate_group.command("cancel")
@click.argument("job_id")
@click.pass_obj
def gate_cancel(cfg, job_id):
    """Stop a waiting or running job (SIGTERM to its process)."""
    rec = _get(cfg, job_id)
    st = J.status_of(rec)
    if st in J.FINAL or st == "lost":
        console.print(f"{job_id} already ended: {st}", highlight=False)
        return
    try:
        os.kill(int(rec["pid"]), signal.SIGTERM)
    except (OSError, TypeError, ValueError) as e:
        raise click.ClickException(f"cannot signal {job_id}'s process {rec.get('pid')}: {e}")
    console.print(f"{job_id}: cancel sent to pid {rec['pid']}", highlight=False)


@gate_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="emit a list of nw.gatejob.v1 JSON")
@click.pass_obj
def gate_list(cfg, as_json):
    """Recent gate jobs, newest last."""
    rows = [J.payload(cfg, r) for r in J.list_jobs(cfg)]
    if as_json:
        _dump_json({"schema": "nw.gatejob.list.v1", "jobs": rows})
        return
    if not rows:
        console.print("[dim]no gate jobs[/]")
        return
    for r in rows:
        console.print(f"{r['id']}  {r['status']:<15} {r['project'] or '-'}@{r['branch'] or '-'}"
                      f"  by {r['requester']}  {r['worker'] or ''}", highlight=False)


@gate_group.command("stats")
@click.option("--project", default=None, help="only this project")
@click.option("--since", default="14d", show_default=True, help="window: 14d, 36h, 90m")
@click.option("--json", "as_json", is_flag=True,
              help="emit nw.gate.stats.v1 JSON (per-gate stats and one row per gate record)")
@click.pass_obj
def stats_cmd(cfg, project, since, as_json):
    """Measured usage per (project, gate) and a suggested request (SPEC-0514).

    Reads the gate records of campaigns and standalone gate jobs. Suggestion: cpus = ceil(p95
    effective cpus), mem = p95 peak memory x 1.25 rounded up to 256M; `over` = the request is
    more than 50% above it, `under` = p95 peak memory exceeds the request. Memory from a
    wait4-measured record is one process, not the tree: marked `~`, never `over`. Read-only;
    edit `.nw/project.yaml` yourself."""
    from . import gate_stats as GS
    try:
        window = GS.parse_since(since)
    except ValueError as e:
        console.print(f"nw gate stats: {e}", highlight=False)
        sys.exit(2)
    rows = GS.collect(cfg, window, project)
    summary = GS.summarize(rows)
    if as_json:
        _dump_json({"schema": GS.SCHEMA, "since": since, "project": project,
                    "gates": summary, "rows": GS.public_rows(rows)})
        return
    if not summary:
        console.print(f"no gate records with resources in the last {since}", highlight=False)
        return
    for g in summary:
        s, r = g["suggested"], g["request"]
        approx = "" if s["mem_exact"] else "~"
        console.print(
            f"{g['project']}/{g['gate']}  n={g['n']}  wall p50/p95 {g['wall_s']['p50']}/"
            f"{g['wall_s']['p95']}s  cpus p50/p95 {g['cpus']['p50']}/{g['cpus']['p95']}  "
            f"rss p50/p95 {g['max_rss_mb']['p50']}/{g['max_rss_mb']['p95']}M "
            f"({g['rss_scope'] or '-'})  request {r['cpus']}c/{GS.fmt_mem(r['mem_mb'])}  "
            f"suggest {s['cpus']}c/{approx}{GS.fmt_mem(s['mem_mb'])}  "
            f"oom={g['oom']}" + (f"  flags={','.join(g['flags'])}" if g["flags"] else ""),
            highlight=False, soft_wrap=True)


@gate_group.group("cadence")
def cadence_group():
    """Cadence jobs (SPEC-0491): when a project's heavy tests are due."""


@cadence_group.command("status")
@click.option("--project", default=None, help="registered project (default: the cwd's)")
@click.option("--json", "as_json", is_flag=True, help="emit nw.cadence.status.v1 JSON")
@click.pass_obj
def cadence_status(cfg, project, as_json):
    """Per-job merge counters, last run and what is due (read-only; never seeds the state)."""
    from . import cadence as CAD
    from . import gitops as git
    from . import project as P
    name = project or P.find_project_for_cwd(cfg, os.getcwd())
    try:
        if not name:
            raise ValueError("no registered project here; pass --project")
        pcfg = P.project_config(cfg, name)
    except ValueError as e:
        console.print(f"nw gate cadence status: {e}", highlight=False)
        sys.exit(2)
    base = (pcfg.get("merge") or {}).get("base") or pcfg.get("base") or "main"
    try:
        base_sha = git.rev_parse(pcfg["_root"], base)
    except Exception:
        base_sha = None
    rows = CAD.status_rows(cfg, name, project_cfg=pcfg, base_sha=base_sha)
    if as_json:
        _dump_json({"schema": CAD.STATUS_SCHEMA, "project": name, "jobs": rows})
        return
    if not rows:
        console.print(f"{name}: no cadence jobs", highlight=False)
        return
    for r in rows:
        console.print("  ".join(f"{k}={json.dumps(r[k]) if k != 'name' else r[k]}"
                                for k in CAD.STATUS_KEYS), highlight=False, soft_wrap=True)


@cadence_group.command("run")
@click.argument("job")
@click.option("--project", default=None, help="registered project (default: the cwd's)")
@click.pass_obj
def cadence_run(cfg, job, project):
    """Force JOB (SPEC-0493): the queue runner's next cadence start for this project runs it."""
    from . import cadence as CAD
    from . import lease as L
    from . import project as P
    from . import sentinel as SN
    from .gitops import GitError
    name = project or P.find_project_for_cwd(cfg, os.getcwd())
    try:
        if not name:
            raise ValueError("no registered project here; pass --project")
        pcfg = P.project_config(cfg, name)
        CAD._find_job(pcfg, job)
        SN.fetch(cfg, name, pcfg, foreground=True)  # SPEC-0847: a pull-request remote base
        CAD.force(cfg, name, job)
    except (GitError, ValueError, OSError) as e:
        console.print(f"nw gate cadence run: {getattr(e, 'tail', None) or e}", highlight=False,
                      markup=False)
        sys.exit(2)
    if L.is_held(cfg):
        console.print(f"{name}: cadence job {job} forced; queued for the runner's next cadence "
                      "start (an earlier project's due job can take the slot first)",
                      highlight=False)
    else:
        console.print(f"{name}: cadence job {job} forced, but no runner is up; it runs once "
                      "`nw queue` runs", highlight=False)
