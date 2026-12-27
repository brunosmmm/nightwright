"""`nw gate test` (SPEC-0798): a gate job for a campaign agent's heavy tests.

It tests a snapshot of the worktree as it is (untracked and conflicted files included, nothing
in the worktree changed), runs the project's `agent_tests` setup and then each command on a
worker, and never runs anything on this computer. The job runs in the detached `gate _exec`
child, so the command can return (exit 5) before the agent's tool call times out and be
re-attached. Agent jobs have a slot line of their own (`gate_jobs.agent_slots`), and the jobs
of a run are cancelled when its private TMPDIR is removed."""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import click

from . import dep_cache as DC
from . import gate_jobs as J
from . import otel as OT
from . import project as P
from .journey import INFRA_LABELS

PERSONAS = ("implementer", "conflict_resolver")
ALLOWED_TOOL = "Bash(nw gate test*)"
RUN_HERE = "not run on a worker: run the command on this computer instead"
DEFAULT_TIMEOUT_S = 1200
DEFAULT_BLOCK_S = 540.0
TAIL_LINES = 200
TAIL_BYTES = 256 * 1024          # the most of a log that is read for its last lines
EXIT_RUNNING = 5
SETUP = "setup-"
DEPS = "dependencies"            # SPEC-0804: the cache step's label
POLL_S = 0.5


# ---- the agent's instructions ----------------------------------------------------------------

_HOW = """\
## Heavy tests: run them on a worker box (SPEC-0798)

This project's heavy tests (`heavy`):
{heavy}

To run one on a worker: `nw gate test --cmd '<command>'` (repeat `--cmd` for several), with the Bash
tool's timeout set to 600000 ms. It tests your files as they are now, uncommitted and untracked
ones included, at the repository root of a fresh checkout on a worker, after the project's setup.
- Exit 0: passed. Exit 1: failed; the output ends each failed step's log.
- Exit 5: still running; run `nw gate test --attach <id>` (same timeout) until it ends.
- Exit 2, 3 or 4: it did not run on a worker; run the command on this computer.
Run small, quick test files on this computer as before."""

_WHAT = {
    "implementer": """\
`heavy` says where to run a test, not which tests you may run. Of the tests your instructions
already allow, run those matching the list, and any browser test, with `nw gate test --cmd …`.
Do not run the affected selection or the full suite, neither locally, nor through `nw gate run`,
nor through `nw gate test`.""",
    "conflict_resolver": """\
Run the test files that cover the files you resolved. Send those matching `heavy`, any browser
test, and a whole-suite run if you choose one, through `nw gate test`.""",
}


def prompt_section(cfg, project_cfg, persona: str) -> str | None:
    """The prompt section of `persona`, or None: only for `PERSONAS`, in a project with an
    `agent_tests` block whose gates may run remotely, on a host with gate jobs enabled."""
    at = (project_cfg or {}).get("agent_tests")
    if persona not in PERSONAS or not at or project_cfg.get("remote_gates") is False \
            or not J.settings(cfg)["enabled"]:
        return None
    heavy = "\n".join(f"- `{h}`" for h in at["heavy"])
    return _HOW.replace("{heavy}", heavy) + "\n\n" + _WHAT[persona]


# ---- the snapshot ----------------------------------------------------------------------------

def _git(top, *args, env=None) -> str:
    p = subprocess.run(["git", "-C", str(top), *args], capture_output=True, text=True, env=env)
    if p.returncode != 0:
        raise J.JobError(2, f"git {args[0]} failed: {(p.stderr or p.stdout).strip()[-500:]}")
    return p.stdout.strip()


def snapshot(top) -> str:
    """A commit of the worktree at `top` as it is on disk (modified, staged, untracked
    non-ignored and conflicted files), child of HEAD, cut through a copy of the index. The
    index, HEAD, refs, stash list and files stay as they are."""
    index = Path(top) / _git(top, "rev-parse", "--git-path", "index")
    with tempfile.TemporaryDirectory(prefix="nw-snapshot-") as d:
        copy = Path(d) / "index"
        if index.exists():
            shutil.copy2(index, copy)       # keeps the mtime git's racy-file check reads
        who = {"NAME": "nw", "EMAIL": "nw@localhost"}
        env = {**os.environ, "GIT_INDEX_FILE": str(copy),
               **{f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in who.items()}}
        _git(top, "add", "-A", env=env)
        tree = _git(top, "write-tree", env=env)
        return _git(top, "commit-tree", tree, "-p", "HEAD", "-m", "nw gate test snapshot",
                    env=env)


# ---- the job ---------------------------------------------------------------------------------

def project_of(cfg, top) -> str | None:
    """The registered project of the checkout at `top`: the one rooted there, else the one
    rooted at its main checkout (the parent of the shared `.git`), so a linked campaign worktree
    finds its project."""
    name = P.find_project_for_cwd(cfg, top)
    if name:
        return name
    common = J._git(top, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common or Path(common).name != ".git":
        return None
    return P.find_project_for_cwd(cfg, Path(common).parent)


def steps(setup: list, cmds: list, *, timeout_s: int, resources: dict | None,
          cache: dict | None = None) -> tuple:
    """`(gates, labels)`: the dependency step of a `cache` block (SPEC-0804; it counts as a
    setup step), then the setup commands, then each test command. A worker runs every gate
    whatever the earlier ones did, so each step first checks that the setup steps before it
    left their marker in the job's TMPDIR."""
    common = {"timeout_s": timeout_s, **({"resources": dict(resources)} if resources else {})}
    gates, labels, done = [], {}, []

    def guard() -> str:
        if not done:
            return ""
        checks = " && ".join(f'[ -e "$TMPDIR/.nw-{n}" ]' for n in done)
        return f'{{ {checks}; }} || {{ echo "not run: a setup step failed"; exit 1; }}\n'

    named = [(f"{SETUP}{i}", c, c) for i, c in enumerate(setup, 1)]
    if cache:
        named.insert(0, (SETUP + DEPS, DEPS, DC.step_command(cache)))
    for name, label, c in named:
        gates.append({"name": name, "cmd": f'{guard()}(\n{c}\n) && : > "$TMPDIR/.nw-{name}"',
                      **common})
        labels[name] = label
        done.append(name)
    for i, c in enumerate(cmds, 1):
        name = f"test-{i}"
        gates.append({"name": name, "cmd": guard() + c, "results": {"format": "pytest"},
                      **common})
        labels[name] = c
    return gates, labels


def resolve(cfg, *, cmds, project=None, worktree=None, base=None, timeout_s=None) -> dict:
    """The job target of `nw gate test`; a precondition that fails raises `J.JobError(2)`."""
    cmds = list(cmds)
    if not cmds or not all(c.strip() for c in cmds):
        raise J.JobError(2, "pass --cmd CMD (non-empty), or --attach GATEJOB-N")
    wt = Path(worktree or os.getcwd()).resolve()
    top = J._git(wt, "rev-parse", "--show-toplevel") if wt.is_dir() else None
    if top is None:
        raise J.JobError(2, f"{wt} is not inside a git repository")
    name = project or project_of(cfg, top)
    if not name:
        raise J.JobError(2, "no registered project here; pass --project")
    try:
        pcfg = P.project_config(cfg, name)
    except ValueError as e:
        raise J.JobError(2, str(e))
    if pcfg.get("remote_gates") is False:
        raise J.JobError(2, f"project {name} sets remote_gates: false")
    at = pcfg.get("agent_tests")
    if not at:
        raise J.JobError(2, f"project {name} has no agent_tests block in .nw/project.yaml")
    cache = at.get("cache")             # its install replaces the worktree setup
    setup = at["setup"] if "setup" in at else [] if cache else pcfg["worktrees"]["setup"]
    gates, labels = steps(setup or [], cmds, resources=at.get("resources"), cache=cache,
                          timeout_s=int(timeout_s or at.get("timeout_s") or DEFAULT_TIMEOUT_S))
    base = base or os.environ.get("NW_BASE") or pcfg["merge"]["base"]
    try:
        commit = snapshot(top)
    except OSError as e:
        raise J.JobError(2, f"cannot snapshot the worktree: {e}")
    campaign = os.environ.get("NW_CAMPAIGN") or None
    run_id = os.environ.get("NW_RUN_ID") or None
    target = J.build_target(
        cfg, project=name, repo=top, worktree=top,
        branch=J._git(top, "rev-parse", "--abbrev-ref", "HEAD") or "HEAD",
        commit=commit, base=base, tier="loop", gates=gates,
        key_extra=[J.AGENT_KIND, campaign, run_id])
    return {**target, "kind": J.AGENT_KIND, "campaign": campaign, "run_id": run_id,
            "labels": labels}


def _spawn(cfg, job_id: str, wait_s: float) -> subprocess.Popen:
    """The detached `gate _exec` child. Its temporary files go to the job's own folder: the
    run's private one is removed with the run."""
    jdir = J.job_dir(cfg, job_id)
    tmp = jdir / "tmp"
    tmp.mkdir(exist_ok=True)
    env = {**os.environ, "TMPDIR": str(tmp), "TMP": str(tmp), "TEMP": str(tmp)}
    with open(jdir / "exec.log", "ab") as fh:
        p = subprocess.Popen([sys.executable, "-m", "nightwright", "gate", "_exec", job_id,
                              "--wait-s", str(wait_s)], stdin=subprocess.DEVNULL, stdout=fh,
                             stderr=subprocess.STDOUT, start_new_session=True, env=env)
    J.update(cfg, job_id, pid=p.pid)
    return p


# ---- follow and report -----------------------------------------------------------------------

def _deps_status(rows: list) -> str | None:
    """What the cache step's last log line says (SPEC-0804); None for a job without the step,
    or one from a worker running older code."""
    row = next((r for r in rows if r["name"] == SETUP + DEPS and r["ok"]), None)
    if row is None:
        return None
    lines = _tail(row.get("log")).rstrip().splitlines()
    return (lines[-1].partition(DC.MARK)[2] or None) if lines else None


def _tail(path) -> str:
    """The last `TAIL_LINES` lines of a log, reading at most its last `TAIL_BYTES` bytes."""
    try:
        with open(path, "rb") as f:
            start = max(0, f.seek(0, os.SEEK_END) - TAIL_BYTES)
            f.seek(start)
            data = f.read(TAIL_BYTES)
    except (OSError, TypeError):
        return "(no log)"
    lines = data.decode("utf-8", errors="replace").splitlines()
    if start and len(lines) > 1:
        lines = lines[1:]                       # the first one is most likely cut
    return "\n".join(lines[-TAIL_LINES:])


def report(cfg, rec: dict) -> int:
    """Print a job that ended (or whose process is gone); the command's exit code."""
    st = J.status_of(rec)
    rows, labels = rec.get("result") or [], rec.get("labels") or {}
    setup = [r for r in rows if r["name"].startswith(SETUP)]
    broken = next((r for r in setup if not r["ok"]), None) if st == "failed" else None
    code = 2 if broken else J.EXIT.get(st, 2)
    where = f" on {rec['worker']}" if rec.get("worker") else ""
    dur = f" in {rec['duration']}s" if rec.get("duration") is not None else ""
    click.echo(f"{rec['id']}: {st}{where}{dur}")
    if setup:
        click.echo(f"setup: {round(sum(r.get('duration_s') or 0 for r in setup), 1)}s")
    if deps := _deps_status(setup):
        click.echo(f"dependencies: {deps}")
    if broken:
        rows = rows[:rows.index(broken) + 1]    # the steps after it did not run
    for r in rows:
        infra = r.get("infra")
        mark = "ok" if r["ok"] else INFRA_LABELS.get(infra, infra) if infra else "FAIL"
        click.echo(f"  {r['name']}: {mark} {r.get('duration_s')}s  ({labels.get(r['name'])})")
    for r in [broken] if broken else [r for r in rows if not r["ok"]]:
        if broken:
            click.echo(f"setup failed: {r['name']} ({labels.get(r['name'])})")
        click.echo(f"--- {r['name']}: last {TAIL_LINES} lines of {r.get('log')}")
        click.echo(_tail(r.get("log")))
    if st == "lost":
        click.echo(f"the job's process is gone; see {J.job_dir(cfg, rec['id']) / 'exec.log'}")
    elif rec.get("error"):
        click.echo(rec["error"])
    if code in (2, 3, 4):
        click.echo(RUN_HERE)
    return code


def follow(cfg, job_id: str, block_s: float, child: subprocess.Popen | None = None) -> int:
    """Follow the job for at most `block_s` seconds: its report, or exit 5."""
    deadline = time.monotonic() + block_s
    while True:
        if child is not None:
            child.poll()                        # reap: a zombie would still look alive
        rec = J.read(cfg, job_id) or {"id": job_id}
        st = J.status_of(rec)
        if st in J.FINAL or st == "lost":
            return report(cfg, J.read(cfg, job_id) or rec)
        if time.monotonic() >= deadline:
            click.echo(f"{job_id}: still {st}; run: nw gate test --attach {job_id}")
            return EXIT_RUNNING
        time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))


def _refuse(code: int, message: str, project=None) -> int:
    click.echo(f"nw gate test: {message}")
    click.echo(RUN_HERE)
    OT.record_exit(project, "adhoc", code)
    return code


def run(cfg, *, cmds=(), attach=None, project=None, worktree=None, base=None, wait_s=None,
        timeout_s=None, block_s=DEFAULT_BLOCK_S) -> int:
    """`nw gate test`: the exit code."""
    if attach:
        if cmds:
            return _refuse(2, "--attach and --cmd are exclusive")
        rec = J.read(cfg, attach) if J.ID_RE.match(attach) else None
        if rec is None or rec.get("kind") != J.AGENT_KIND:
            return _refuse(2, f"no test job {attach}")
        return follow(cfg, attach, block_s)
    if not J.settings(cfg)["enabled"]:
        return _refuse(2, "gate jobs are disabled (agentic.gate_jobs.enabled: false)")
    if not J.worker_pools(cfg):
        return _refuse(3, "no placeable gate worker (nw workers list)")
    try:
        J.gc(cfg)
        target = resolve(cfg, cmds=cmds, project=project, worktree=worktree, base=base,
                         timeout_s=timeout_s)
        campaign = target["campaign"]
        by = f"campaign:{campaign}" if campaign else J.requester(None, target["project"])
        rec, reused = J.create(cfg, target, by)
    except J.JobError as e:
        return _refuse(e.code, e.message)
    except OSError as e:                        # a full or read-only data dir is not exit 1
        return _refuse(2, f"cannot create the job: {e}")
    job_id = rec["id"]
    click.echo(f"{job_id}: {'already running' if reused else 'created'}; if this call ends "
               f"first: nw gate test --attach {job_id}")
    child = None
    if not reused:
        wait_s = J.agent_settings(cfg)["wait_s"] if wait_s is None else wait_s
        try:
            child = _spawn(cfg, job_id, float(wait_s))
        except OSError as e:
            with contextlib.suppress(OSError):
                J.update(cfg, job_id, status="error", exit=2, error=f"cannot start the job: {e}")
            return _refuse(2, f"cannot start the job: {e}", target["project"])
    return follow(cfg, job_id, block_s, child)
