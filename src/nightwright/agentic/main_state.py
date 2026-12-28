"""SPEC-0846: what was checked on each project's main, one state per registered project.

`statuses` only reads the records nw already keeps (the red episode, the sentinel's last green and
last run, the cadence jobs, the merge record): it starts no check, takes no lock and writes
nothing. It reads the base tip from git's ref files, so a dashboard build starts no subprocess
(SPEC-0661), and `signature` covers what it read for the dashboard's watermark. `passing`, the one green state, needs a passing check recorded for the exact commit at
the tip of the base branch. The merge record `<agentic>/projects/<project>/main_check.json`
(`{sha, at}`) is written by `record_merge` from the close (`close._record_main_check`)."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path

from ..rules import registered_projects
from . import cadence as CAD
from . import events as E
from . import git_net as GN
from . import gitops as git
from . import project as P
from . import red_area as RA
from . import redmain as RM
from . import remote_jobs as RJ
from . import sentinel as SN
from . import store

NO_TESTS = "no tests"                   # the `not_set_up` reason without a close-tier gate
UNREADABLE = "could not be read"
UNFINISHED = "the last check did not finish"
CLEARED = "the last failure was cleared"
PARTLY = "not every test has run on main's newest commit"
MOVED = "main has changed"
WORDS = {"failing": "failing", "not_checked": "not checked", "never": "never checked",
         "not_set_up": "not set up", "checking": "checking now", "passing": "passing"}
ORDER = ("failing", "not_checked", "never", "not_set_up", "checking", "passing")
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_WATCHED: dict = {}     # agentic dir -> the ref and config files the last `statuses` read
LOCKS = Path("/proc/locks")             # SPEC-0860: the kernel's table of file locks


def record_path(cfg, project) -> Path:
    return SN.main_check_path(cfg, project)


def _close_gates(project_cfg) -> set:
    return {(g["name"], g["cmd"], g.get("cwd", ".")) for g in P.gates_for(project_cfg, "close")}


def record_merge(cfg, project, project_cfg, root, merged, gate_run) -> None:
    """Note that `merged`, now the base at `root`, passed its checks: only when every close-tier
    gate ran and passed on exactly that commit in `gate_run` (a reused or skipped gate has no
    result) and at least one of them is required (SPEC-0847). `project_cfg` is what the run used;
    a close gate that `merged` itself adds or changes in the config has not run. Otherwise the
    record is left as it is. Raises OSError or ValueError."""
    if not project or gate_run is None or gate_run.interrupted or gate_run.head != merged \
            or gate_run.reused or not SN.set_up(project_cfg):
        return
    ran = _close_gates(project_cfg)
    if not {name for name, _, _ in ran} <= {r.name for r in gate_run.results
                                             if r.ok and not r.interrupted}:
        return
    if not _close_gates(P.load_project_config(P.config_path(root))) <= ran:
        return
    SN.write_main_check(cfg, project, merged)


def _json(path: Path) -> dict | None:
    """The object in `path`, None when the file is missing; OSError or ValueError otherwise."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: not an object")
    return doc


def _cadence_rows(cfg, project) -> dict:
    doc = CAD._read_doc(CAD.state_path(cfg, project))
    if doc is None:
        return {}
    if doc is False or not all(isinstance(r, dict) for r in doc["jobs"].values()):
        raise ValueError("cadence state: unexpected shape")
    return doc["jobs"]


def _ts(value) -> float:
    return SN._ts(value) or 0.0


def _newest(times):
    return max((t for t in times if t), key=_ts, default=None)


def _oldest(times):
    return min((t for t in times if t), key=_ts, default=None)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _tip(root, base, watch: set) -> str:
    """The commit of the branch `base`, from the ref files; git answers what they cannot."""
    gitdir = Path(root) / ".git"
    if gitdir.is_file():                                        # a linked worktree
        gitdir = Path(root) / _text(gitdir).removeprefix("gitdir:").strip()
    common = gitdir / _text(gitdir / "commondir").strip()       # itself without the file
    names = [base] if base.startswith("refs/") else [f"refs/heads/{base}", f"refs/remotes/{base}"]
    for name in names:
        loose, packed = common / name, common / "packed-refs"
        watch.update((loose, packed))
        sha = _text(loose).strip() or next(
            (ln.split()[0] for ln in _text(packed).splitlines() if ln.split()[1:] == [name]), "")
        if _SHA.fullmatch(sha):
            return sha
    return git.rev_parse(root, base)


def signature(cfg) -> tuple:
    """A cheap change signal for what `statuses` reads: the records, and the ref and config
    files of its last call. A commit made outside the queue moves it. A lock holder that dies
    changes no file, so it also covers the held run locks and the live standalone jobs."""
    base = store.agentic_dir(cfg)
    if str(base) not in _WATCHED and Path(cfg["data_dir"]).is_dir():
        # the dashboard takes the watermark before its first build: list the same files both times
        try:
            statuses(cfg)
        except Exception:               # noqa: BLE001 - the build reports it; do not retry here
            _WATCHED.setdefault(str(base), set())
    files = [p for pattern in (f"projects/*/{SN.MAIN_CHECK_FILE}", f"projects/*/{SN.STATE_FILE}",
                               "cadence/*.json", "sentinel/*.lock", "sentinel/*.last.json",
                               "signin/*.json")
             for p in base.glob(pattern)]
    out = []
    for p in sorted(files + list(_WATCHED.get(str(base), ()))):
        try:
            st = os.stat(p)
            out.append((str(p), st.st_ino, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append((str(p), None))
    locks = _held_locks()
    out += [("held", p.name) for p in sorted(base.glob("sentinel/*.lock")) if _is_held(p, locks)]
    out += [("job", r["job_id"]) for r in _live_jobs(cfg)]
    return tuple(out)


def _config(cfg, project, watch: set) -> tuple[dict | None, str | None]:
    """(project config, None), or (config or None, why the project is not set up)."""
    try:
        root = P.project_root(cfg, project)
    except ValueError:
        return None, "no repository"
    watch.add(P.config_path(root))
    if not P.config_path(root).is_file():
        return None, f"no {P.CONFIG_RELPATH}"
    try:
        pcfg = P.project_config(cfg, project)
    except (ValueError, OSError):
        return None, f"{P.CONFIG_RELPATH} cannot be read"
    return pcfg, None if P.gates_for(pcfg, "close") else NO_TESTS


def _held_locks() -> set:
    """`(pid, inode)` of every held `flock`, as text; empty when the table cannot be read. By
    inode, not device: on btrfs `stat` and `/proc/locks` give different device numbers."""
    fields = (line.split() for line in _text(LOCKS).splitlines())
    # `1: FLOCK ADVISORY WRITE <pid> <major>:<minor>:<inode> 0 EOF`; a waiter has `->` second
    return {(f[4], f[5].rsplit(":", 1)[-1]) for f in fields if len(f) > 5 and f[1] == "FLOCK"}


def _is_held(path: Path, locks: set) -> bool:
    """The process named in `path` holds the lock on that very file."""
    try:
        inode = os.stat(path).st_ino
    except OSError:
        return False
    return (_text(path).strip(), str(inode)) in locks


def _live_jobs(cfg, project=None) -> list[dict]:
    return [r for r in RJ.standalone(cfg, project) if r.get("state") in RJ.LIVE]


def checking(cfg, project) -> bool:
    """A sentinel or cadence run of `project` is going on: the process its run lock names holds
    that lock, or it has a live standalone remote job. Only reads; taking the lock to probe it
    could make the runner's own run fail with `Busy`."""
    return _is_held(SN._side(cfg, project, ".lock"), _held_locks()) \
        or bool(_live_jobs(cfg, project))


def _episode_fields(cfg, project, red: dict, pcfg) -> dict:
    fixes = [f.get("campaign") for f in red.get("fixes") or [] if not f.get("outcome")]
    held = RM.holding(cfg, project, {}, red=red, project_cfg=pcfg) is not None
    untouched = bool(held and pcfg is not None and RM.settings(cfg)["allow_untouched"]
                     and RA.scheduled_reds(red, pcfg)[0] is not None)
    return {"since": red.get("opened_at"), "fix_campaign": fixes[-1] if fixes else None,
            "recheck": RM.recheck(red), "escalation": red.get("escalation"), "held": held,
            "untouched_may_merge": untouched,
            "nobody": RM.nobody_working(cfg, project, red)}     # SPEC-0856


def _state(cfg, project, watch: set) -> dict:
    """The row of one project; the first matching state wins."""
    unreadable = []

    def read(fn):
        try:
            return fn()
        except (OSError, ValueError):
            unreadable.append(True)
            return None

    def episode():
        _json(RM.path(cfg, project))        # `redmain.read` takes a bad file for no episode
        return RM.read(cfg, project)

    red = read(episode) if RM.enabled(cfg) else None
    sent = read(lambda: SN._read(SN.state_path(cfg, project))) or {}
    last = read(lambda: _json(SN._side(cfg, project, ".last.json"))) or {}
    jobs = read(lambda: _cadence_rows(cfg, project)) or {}
    merge = read(lambda: _json(record_path(cfg, project))) or {}
    pcfg, not_set_up = _config(cfg, project, watch)
    cadence = (pcfg or {}).get("cadence") or []
    rows = {j["name"]: jobs.get(j["name"]) or {} for j in cadence}

    finished = [sent.get("last_green_at"), merge.get("at")]
    unfinished = []
    (finished if last.get("ok") is not None else unfinished).append(last.get("at"))
    for r in rows.values():
        finished.append(r.get("last_green_at"))
        (finished if r.get("last_ok") is not None else unfinished).append(r.get("last_run_at"))
    newest = _newest(finished)
    did_not_finish = _ts(_newest(unfinished)) > _ts(newest)

    def row(state, checked_at=newest, reason=None, **more):
        return {"project": project, "state": state, "checked_at": checked_at, "reason": reason,
                **more}

    if red and red.get("open"):
        return row("failing", **_episode_fields(cfg, project, red, pcfg))
    tip = None
    if pcfg is not None:
        try:
            tip = _tip(pcfg["_root"], SN.check_ref(pcfg), watch)
        except (git.GitError, ValueError, OSError):
            unreadable.append(True)
    if tip:
        red_at = [r.get("last_run_at") for r in rows.values()
                  if r.get("last_ok") is False and r.get("last_run_sha") == tip]
        if last.get("sha") == tip and last.get("ok") is False and not last.get("cleared"):
            red_at.append(last.get("at"))
        if red_at:
            return row("failing", since=_oldest(red_at), fix_campaign=None, recheck=None,
                       escalation=None, held=False, untouched_may_merge=False, nobody=False)
    if not_set_up:
        return row("not_set_up", reason=not_set_up)

    if tip:
        proofs = []
        if sent.get("last_green_sha") == tip:
            proofs.append(sent.get("last_green_at"))
        if merge.get("sha") == tip:
            proofs.append(merge.get("at"))
        gates = P.gates_for(pcfg, "close")
        cmds = {g["cmd"] for g in gates}
        same = [rows[j["name"]] for j in cadence if j["cmd"] in cmds]
        covered = {j["cmd"] for j in cadence}
        if all(g.get("cwd", ".") == "." and g["cmd"] in covered for g in gates) \
                and all(r.get("last_green_sha") == tip for r in same):
            proofs.append(_oldest(r.get("last_green_at") for r in same))
        if proofs:
            return row("passing", checked_at=_newest(proofs))
    if checking(cfg, project):
        return row("checking")
    if unreadable:
        return row("not_checked", reason=UNREADABLE)
    if not newest:
        return row("never", reason=UNFINISHED if unfinished and any(unfinished) else None)
    if did_not_finish:
        reason = UNFINISHED
    elif last.get("sha") == tip and last.get("ok") is False and last.get("cleared"):
        reason = CLEARED
    elif any(r.get("last_green_sha") == tip for r in rows.values()):
        reason = PARTLY
    else:
        reason = MOVED
    return row("not_checked", reason=reason)


def _signin(cfg, project, row: dict, watch: set) -> dict:
    """SPEC-0859: `row` of a pull-request project whose remote nw cannot sign in to."""
    if row["state"] in ("checking", "not_set_up"):
        return row
    pcfg = _config(cfg, project, set())[0]
    if pcfg is None or not SN.is_pr(pcfg):
        return row
    watch.update(GN.evidence_paths(pcfg["_root"], SN._remote(pcfg), SN._base(pcfg)))
    rec, fetched = SN.signin(cfg, project, pcfg)
    if rec is None:
        return row
    why = f"could not sign in to {GN.host_name(rec.get('host'))}"
    at = None if fetched is None else \
        store.now_iso(dt.datetime.fromtimestamp(fetched).astimezone())
    more = {"signin": why, "fetched_at": at}
    if row["state"] in ("never", "not_checked") or (row["state"] == "passing" and at is None):
        more.update(state="not_checked", reason=why)
    return {**row, **more}


def _project(cfg, project, watch: set) -> dict:
    try:
        return _signin(cfg, project, _state(cfg, project, watch), watch)
    except Exception:                   # noqa: BLE001 - one project, never `passing`
        return {"project": project, "state": "not_checked", "checked_at": None,
                "reason": UNREADABLE}


def _open_episodes(cfg, known) -> list[str]:
    """Unregistered projects with an open red episode."""
    if not RM.enabled(cfg):
        return []
    taken = {E._safe(str(p)) for p in known}
    out = []
    for p in (store.agentic_dir(cfg) / "projects").glob(f"*/{RM.FILE}"):
        name = p.parent.name
        try:
            if name not in taken and RM.is_red(cfg, name):
                out.append(name)
        except (OSError, ValueError, TypeError):
            continue
    return out


def _rank(row: dict):
    state = row["state"]
    failing = state == "failing"
    again = failing and bool(row.get("recheck"))
    return (ORDER.index(state), again, _ts(row.get("since")) if failing else 0.0, row["project"])


def statuses(cfg) -> list[dict]:
    """One row `{project, state, checked_at, reason}` per registered project and per project with
    an open red episode, worst first. A `failing` row also has `since`, `fix_campaign`,
    `recheck`, `escalation`, `held`, `untouched_may_merge` and `nobody`."""
    names = list(registered_projects(cfg))
    names += _open_episodes(cfg, names)
    watch: set = set()
    rows = sorted((_project(cfg, p, watch) for p in names), key=_rank)
    _WATCHED[str(store.agentic_dir(cfg))] = watch
    return rows
