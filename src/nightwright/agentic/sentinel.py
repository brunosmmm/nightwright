"""Close-tier reuse bookkeeping and the full-suite sentinel on the base branch (SPEC-0359).

SPEC-0847: the sentinel is also the daily check of every registered project that has a required
close gate (`set_up`, `candidates`); a project that merges by pull request is checked at its
remote base (`check_ref`, `fetch`), and a red commit is run once more and then left until it
changes (`backoff`).

A close gate with `reuse_from` may skip its run when the rebase is clean (`close._reuse_loop_green`).
What that static reasoning can miss is caught here: every reused close that *merges* is recorded
as a suspect in `<agentic>/projects/<project>/gate_reuse.json`, and once enough have piled up (or
one is old) the queue runner runs the project's close gates on the base HEAD in a dedicated
detached worktree. A green run settles the suspects its tested sha contains; a red one sets
`force_full_close` (every later close of the project runs its gates) and opens a red episode
(SPEC-0420, `redmain`: fix forward, revert, hold merges, escalate at most once).

State file: `{reuses_since_green, last_green_sha, last_green_at, due_since, force_full_close,
suspects: [{campaign, merge_sha}]}`. Every read-modify-write holds `gate_reuse.json.lock`. A
missing file is rebuilt from the queue's `sentinel` events and the campaigns' `close` events; an
unreadable one is left in place and declines reuse (R1) until a sentinel run rewrites it.

Runs of one project are serialized by a non-blocking flock on `<agentic>/sentinel/<project>.lock`
(a second run raises `Busy`). Each finished run is noted in `<project>.last.json` so the runner
does not resubmit a red or failed run at the same base sha before `RETRY_S`, nor a green one, nor
one whose red result was cleared by `nw queue sentinel clear`, until the base moves.

SPEC-0379: the sentinel is also due on a clock (`time_due`): the base moved since the last result
and that result is older than `agentic.sentinel.interval_hours` (default 24; 0 / false / null
turn it off). A run takes a worker-box gate slot whenever a worker is placeable (SPEC-0374's
`workers.campaign_gate_pools`) and runs there, waiting out a worker's update (SPEC-0812); the
local pool only when none is."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from ..export import _atomic_write
from . import events as E
from . import git_net as GN
from . import gate_slots
from . import gates as G
from . import local_memory as LM
from . import gitops as git
from . import project as P
from . import store

STATE_FILE = "gate_reuse.json"
UNREADABLE = f"{STATE_FILE} unreadable"
RETRY_S = 3600          # a red / failed run at an unmoved base is retried after this long
AWAITED_RETRY_S = 300   # SPEC-0680: the same for a failed run a red episode waits on
FETCH_S = 3600          # SPEC-0847: a remote base is fetched at most once, and trusted, this long
FETCH_TIMEOUT_S = 60
PR_POLICIES = ("pr", "draft-pr")
MAIN_CHECK_FILE = "main_check.json"
DEFAULT_INTERVAL_HOURS = 24.0   # SPEC-0379: `agentic.sentinel.interval_hours` when unset
_KEYS = ("reuses_since_green", "last_green_sha", "last_green_at", "due_since",
         "force_full_close", "suspects")


class Unreadable(ValueError):
    """`gate_reuse.json` exists but is not valid JSON of the expected shape."""


class Busy(ValueError):
    """Another sentinel run of the project holds its run lock."""


class AdoptFailed(ValueError):
    """SPEC-0655: a `standalone` record that cannot be adopted; it was cancelled and removed."""


def empty_state() -> dict:
    return {"reuses_since_green": 0, "last_green_sha": None, "last_green_at": None,
            "due_since": None, "force_full_close": False, "suspects": []}


def project_dir(cfg, project) -> Path:
    return store.agentic_dir(cfg) / "projects" / E._safe(str(project))


def state_path(cfg, project) -> Path:
    return project_dir(cfg, project) / STATE_FILE


@contextmanager
def locked(cfg, project):
    """The project lock every read-modify-write of `gate_reuse.json` holds (flock, like
    `events._locked`); not reentrant."""
    with E._locked(project_dir(cfg, project) / f"{STATE_FILE}.lock"):
        yield


def settings(project_cfg: dict | None) -> tuple[dict, dict]:
    """(`close`, `sentinel`) sections with their defaults."""
    pcfg = project_cfg or {}
    return ({**P.PROJECT_DEFAULTS["close"], **(pcfg.get("close") or {})},
            {**P.PROJECT_DEFAULTS["sentinel"], **(pcfg.get("sentinel") or {})})


def _valid(rec) -> bool:
    if not isinstance(rec, dict) or any(k not in rec for k in _KEYS):
        return False
    n = rec["reuses_since_green"]
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        return False
    if not isinstance(rec["force_full_close"], bool) or not isinstance(rec["suspects"], list):
        return False
    return all(isinstance(s, dict) and s.get("merge_sha") for s in rec["suspects"])


def _read(path: Path) -> dict | None:
    """The state, None when the file is missing; Unreadable when it is not valid."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Unreadable(f"{UNREADABLE}: {e}")
    try:
        rec = json.loads(text)
    except ValueError as e:
        raise Unreadable(f"{UNREADABLE}: {e}")
    if not _valid(rec):
        raise Unreadable(f"{UNREADABLE}: unexpected shape")
    return rec


def _write(path: Path, st: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps({k: st.get(k) for k in _KEYS}, indent=2) + "\n")


def _ts(value) -> float | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _now(now) -> float:
    return dt.datetime.now().timestamp() if now is None else float(now)


def _iso(now) -> str:
    return store.now_iso(dt.datetime.fromtimestamp(_now(now)).astimezone())


# ---- due / overdue (section 5) ---------------------------------------------------------------

def is_due(st: dict, scfg: dict, now=None) -> bool:
    """Due: `after_reuses` reuses since the last green, or one reuse and no green sentinel within
    `max_age_s` (an unknown `last_green_at` counts as older)."""
    n = int(st.get("reuses_since_green") or 0)
    if n >= int(scfg["after_reuses"]):
        return True
    if n < 1:
        return False
    at = _ts(st.get("last_green_at"))
    return at is None or _now(now) - at > float(scfg["max_age_s"])


def is_overdue(st: dict, scfg: dict, now=None) -> bool:
    """Overdue: due for longer than `max_age_s` (by `due_since`), or the sentinel is disabled
    and `after_reuses` reuses have accumulated."""
    since = _ts(st.get("due_since"))
    if since is not None and _now(now) - since > float(scfg["max_age_s"]):
        return True
    return (not scfg["enabled"]) and int(st.get("reuses_since_green") or 0) \
        >= int(scfg["after_reuses"])


def _mark_due(st: dict, scfg: dict, now=None) -> bool:
    """Set `due_since` when the due condition first holds; True when it changed."""
    if st.get("due_since") is None and is_due(st, scfg, now):
        st["due_since"] = _iso(now)
        return True
    return False


def interval_hours(cfg) -> float:
    """SPEC-0379: `agentic.sentinel.interval_hours` of the nw config: DEFAULT_INTERVAL_HOURS when
    the key is absent (or `true`); 0.0 (off) for 0, `false`, null or a negative number. A value
    that is not a number raises ValueError."""
    sec = (cfg.get("agentic") or {}).get("sentinel")
    if not isinstance(sec, dict) or "interval_hours" not in sec:
        return DEFAULT_INTERVAL_HOURS
    raw = sec["interval_hours"]
    if raw is None or raw is False:
        return 0.0
    if raw is True:
        return DEFAULT_INTERVAL_HOURS
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"agentic.sentinel.interval_hours must be a number of hours, 0 or "
                         f"false to disable; got {raw!r}")
    return hours if hours > 0 and hours == hours else 0.0


def set_up(project_cfg) -> bool:
    """SPEC-0847: the project has a required close gate (without one nothing can pass)."""
    return any(g.get("required") is not False for g in P.gates_for(project_cfg, "close"))


def main_check_path(cfg, project) -> Path:
    return project_dir(cfg, project) / MAIN_CHECK_FILE


def write_main_check(cfg, project, sha, *, now=None) -> None:
    """SPEC-0847 (shared with SPEC-0846): a merge whose close gates all ran and passed on `sha`.
    OSError propagates."""
    path = main_check_path(cfg, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps({"sha": sha, "at": _iso(now)}, indent=2) + "\n")


def _json(path: Path) -> dict:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _result(last: dict) -> dict | None:
    """`{sha, at, ok}` of the last finished run of a `.last.json` (an old file has no `result`:
    its top-level fields, when the run finished)."""
    if "result" in last:
        return last["result"] if isinstance(last["result"], dict) else None
    if last.get("ok") is True or last.get("ok") is False:
        return {k: last.get(k) for k in ("sha", "at", "ok")}
    return None


def last_results(cfg, project) -> list[tuple]:
    """SPEC-0847: `(sha, at)` (`at` a timestamp or None) of each of the three records of a check
    of the project: the sentinel's run, the last green of `gate_reuse.json` and the merge record.
    Writes nothing; an unreadable record is none."""
    out = []
    result = _result(last_run(cfg, project) or {})
    if result:
        out.append((result.get("sha"), _ts(result.get("at"))))
    st = _json(state_path(cfg, project))
    out.append((st.get("last_green_sha"), _ts(st.get("last_green_at"))))
    merge = _json(main_check_path(cfg, project))
    out.append((merge.get("sha"), _ts(merge.get("at"))))
    return [(sha, at) for sha, at in out if sha or at is not None]


def _last_at(cfg, project) -> float | None:
    return max((at for _sha, at in last_results(cfg, project) if at is not None), default=None)


def time_due(cfg, project, base_sha, *, project_cfg=None, now=None) -> bool:
    """SPEC-0379 / SPEC-0847: the clock trigger. True when `interval_hours` is on, the project's
    sentinel is enabled, `base_sha` is the commit of none of the `last_results`, and the newest
    of them is at least the interval old (or there is none)."""
    hours = interval_hours(cfg)
    if hours <= 0 or not settings(project_cfg)[1]["enabled"]:
        return False
    if base_sha and any(sha == base_sha for sha, _at in last_results(cfg, project)):
        return False
    at = _last_at(cfg, project)
    return at is None or _now(now) - at >= hours * 3600.0


def candidates(cfg) -> list[str]:
    """SPEC-0847: the runner's candidates: `projects` and every registered project with a
    `.nw/project.yaml` (one that does not load is left to the caller to journal). The one with
    the oldest last attempt or result first, one with neither before all."""
    from ..rules import registered_projects
    names = set(projects(cfg))
    for project in registered_projects(cfg):
        try:
            if P.config_path(P.project_root(cfg, project)).is_file():
                names.add(project)
        except (ValueError, OSError):
            continue

    def order(project):
        ats = [_ts((last_run(cfg, project) or {}).get("at")), _last_at(cfg, project)]
        return (max((a for a in ats if a is not None), default=float("-inf")), project)

    return sorted(names, key=order)


# ---- the checked ref (SPEC-0847) -------------------------------------------------------------

def is_pr(project_cfg) -> bool:
    return ((project_cfg or {}).get("merge") or {}).get("policy") in PR_POLICIES


def _remote(project_cfg) -> str:
    return (project_cfg.get("merge") or {}).get("remote") or "origin"


def check_ref(project_cfg) -> str:
    """The ref whose commit is checked: the remote base of a pull-request project, else the local
    base."""
    base = _base(project_cfg)
    return f"{_remote(project_cfg)}/{base}" if is_pr(project_cfg) else base


def fetch(cfg, project, project_cfg, *, now=None, foreground=False) -> None:
    """Fetch the remote base of a pull-request project (nothing for any other), noting the
    attempt and the success in `<project>.fetch.json`. Updates remote-tracking refs only.
    Raises on failure."""
    if not is_pr(project_cfg):
        return
    path = _side(cfg, project, ".fetch.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"at": _iso(now), "ok_at": _json(path).get("ok_at")}
    _atomic_write(path, json.dumps(rec) + "\n")
    root = project_cfg.get("_root") or str(P.project_root(cfg, project))
    GN.fetch(cfg, root, _remote(project_cfg), _base(project_cfg), quiet=True,
             foreground=foreground, timeout_s=FETCH_TIMEOUT_S)
    _atomic_write(path, json.dumps({**rec, "ok_at": _iso(now)}) + "\n")


def signin(cfg, project, project_cfg) -> tuple[dict | None, float | None]:
    """SPEC-0859: (the refused sign-in that blocks fetching a pull-request project's remote,
    when the human has fetched its base since); (None, None) without one. Reads files only."""
    if not is_pr(project_cfg):
        return None, None
    root = project_cfg.get("_root") or str(P.project_root(cfg, project))
    remote = _remote(project_cfg)
    rec = GN.record(cfg, root, remote)
    if rec is None:
        return None, None
    return rec, GN.evidence(root, remote, _base(project_cfg), _ts(rec.get("at")) or 0.0)


def fetched(cfg, project, project_cfg, *, now=None) -> bool:
    """The project's checked ref may be read: not a pull-request project, a fetch of it
    succeeded within the last hour, or (SPEC-0859) nw cannot sign in and the human fetched."""
    if not is_pr(project_cfg) or signin(cfg, project, project_cfg)[1] is not None:
        return True
    at = _ts(_json(_side(cfg, project, ".fetch.json")).get("ok_at"))
    return at is not None and _now(now) - at < FETCH_S


def fetch_wanted(cfg, project, project_cfg, *, now=None) -> bool:
    """A pull-request project is to be fetched now: a check of it could become due, and the last
    attempt is over an hour old. SPEC-0859: never while a refused sign-in stands, and without
    the hour's wait once the configuration it was refused with has changed."""
    from . import cadence as CAD
    from . import redmain as RM
    if not is_pr(project_cfg):
        return False
    t = _now(now)
    rec = signin(cfg, project, project_cfg)[0]
    if rec is not None:
        root = project_cfg.get("_root") or str(P.project_root(cfg, project))
        if rec.get("config") == GN.fingerprint(cfg, root, _remote(project_cfg)):
            return False
    at = _ts(_json(_side(cfg, project, ".fetch.json")).get("at"))
    if rec is None and at is not None and t - at < FETCH_S:
        return False
    jobs = [j for j in project_cfg.get("cadence") or [] if isinstance(j, dict)]
    if any(RM.waits_on(cfg, project, s) for s in
           [RM.SENTINEL] + [f"{RM.CADENCE_PREFIX}{j.get('name')}" for j in jobs]):
        return True
    if jobs and CAD.time_come(cfg, project, jobs, now=t):
        return True
    scfg = settings(project_cfg)[1]
    if not scfg["enabled"] or not set_up(project_cfg):
        return False
    st = _json(state_path(cfg, project))
    if _red_due(cfg, project) or (_valid(st) and is_due(st, scfg, t)):
        return True
    if jobs:
        return False
    last = last_run(cfg, project) or {}
    ran = _ts(last.get("at"))
    if last.get("red_tries") == 1 and (ran is None or t - ran >= RETRY_S):
        return True
    hours = interval_hours(cfg)
    newest = _last_at(cfg, project)
    return hours > 0 and (newest is None or t - newest >= hours * 3600.0)


# ---- rebuild after state loss ------------------------------------------------------------

def _reused_merges(cfg, project) -> list[dict]:
    """`{campaign, merge_sha, ts}` of every merged close of `project` whose gate run reused a
    gate (the `close` ledger event carries `reused`), oldest first."""
    out = []
    for st in store.list_campaigns(cfg, include_terminal=True, project=project):
        try:
            closes = store.read_ledger(cfg, st["id"], types=["close"])
        except (OSError, ValueError):
            continue
        for ev in closes:
            if ev.get("reused") and ev.get("merged_sha"):
                out.append({"campaign": st["id"], "merge_sha": ev["merged_sha"],
                            "ts": ev.get("ts")})
    out.sort(key=lambda m: _ts(m["ts"]) or 0.0)
    return out


def _ancestor(root, rev, tip) -> bool | None:
    """`git merge-base --is-ancestor rev tip`: True (exit 0), False (exit 1), or None when git
    cannot answer (another exit code, a timeout, a missing repo)."""
    if not root or not rev or not tip:
        return None
    try:
        code = git.git(root, "merge-base", "--is-ancestor", str(rev), str(tip),
                       check=False).returncode
    except (git.GitError, ValueError, OSError):
        return None
    return {0: True, 1: False}.get(code)


def _known(root, sha) -> bool:
    """`sha` names a commit git knows (False when git cannot say)."""
    if not root or not sha:
        return False
    try:
        return git.git(root, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
    except (git.GitError, ValueError, OSError):
        return False


def _contains(root, tested_sha, merge_sha) -> bool:
    """`merge_sha` is `tested_sha` or one of its ancestors (False when git cannot say, so the
    suspect is kept)."""
    if not root or not tested_sha or not merge_sha:
        return False
    return merge_sha == tested_sha or _ancestor(root, merge_sha, tested_sha) is True


def rebuild(cfg, project, *, root=None, scfg=None, now=None) -> dict:
    """The state recomputed from the queue's `sentinel` events and the campaigns' reused merges:
    suspects are the reused merges the last green sentinel's sha does not contain (all of them
    without one; by time when git cannot tell), the green fields come from the last green
    sentinel, and `force_full_close` is set after a red last sentinel, or when reused merges
    exist but no sentinel ever ran."""
    runs = [e for e in E.read_since(cfg, 0, types=["sentinel"]) if e.get("project") == project]
    merges = _reused_merges(cfg, project)
    greens = [e for e in runs if (e.get("data") or {}).get("ok") is True]
    st = empty_state()
    green = greens[-1] if greens else None
    suspects = []
    for m in merges:
        if green is not None:
            sha = (green.get("data") or {}).get("sha")
            if _known(root, sha):                               # the sha is known: by ancestry
                if _contains(root, sha, m["merge_sha"]):
                    continue
            elif (_ts(m["ts"]) or 0.0) <= (_ts(green.get("ts")) or 0.0):
                continue
        suspects.append({"campaign": m["campaign"], "merge_sha": m["merge_sha"]})
    st["suspects"] = suspects
    st["reuses_since_green"] = len(suspects)
    if green is not None:
        st["last_green_sha"] = (green.get("data") or {}).get("sha")
        st["last_green_at"] = green.get("ts")
    if runs:
        st["force_full_close"] = (runs[-1].get("data") or {}).get("ok") is False
    else:
        st["force_full_close"] = bool(merges)
    _mark_due(st, scfg or settings(None)[1], now)
    return st


def _load_locked(cfg, project, *, root=None, scfg=None, now=None,
                 rebuild_unreadable=False) -> dict:
    """Under the lock: the state, rebuilt (and written) when missing. An unreadable file raises
    Unreadable unless `rebuild_unreadable` (a sentinel run rewrites it)."""
    path = state_path(cfg, project)
    try:
        st = _read(path)
    except Unreadable:
        if not rebuild_unreadable:
            raise
        st = None
    if st is None:
        st = rebuild(cfg, project, root=root, scfg=scfg, now=now)
        _write(path, st)
    return st


def read(cfg, project, *, root=None, project_cfg=None, now=None) -> dict:
    """The project's state (rebuilt when missing). Raises Unreadable."""
    scfg = settings(project_cfg)[1]
    with locked(cfg, project):
        return dict(_load_locked(cfg, project, root=root, scfg=scfg, now=now))


def reuse_blocker(cfg, project, *, root=None, project_cfg=None, now=None) -> str | None:
    """Why the sentinel forbids reuse right now (rule R1), or None: an unreadable state file, a
    red sentinel (`force_full_close`) or an overdue sentinel."""
    scfg = settings(project_cfg)[1]
    try:
        st = read(cfg, project, root=root, project_cfg=project_cfg, now=now)
    except Unreadable:
        return UNREADABLE
    except OSError as e:
        return f"{STATE_FILE}: {e}"
    if st.get("force_full_close"):
        return "sentinel red: force_full_close is set (nw queue sentinel clear)"
    if is_overdue(st, scfg, now):
        return (f"sentinel overdue (due since {st.get('due_since') or '?'}, "
                f"{st.get('reuses_since_green')} reuses since green)")
    return None


def record_merge(cfg, project, campaign, merge_sha, *, root=None, project_cfg=None,
                 now=None) -> dict | None:
    """SPEC-0359 §4: a reused close merged. The only place the counter grows: one more reuse
    since green, `{campaign, merge_sha}` appended (once per merge sha), `due_since` set when
    this makes the sentinel due. None (nothing written) when the file is unreadable."""
    scfg = settings(project_cfg)[1]
    with locked(cfg, project):
        try:
            st = _load_locked(cfg, project, root=root, scfg=scfg, now=now)
        except Unreadable:
            return None
        if any(s.get("merge_sha") == merge_sha for s in st["suspects"]):
            return st                       # already recorded (a rebuild found it)
        st["suspects"].append({"campaign": campaign, "merge_sha": merge_sha})
        st["reuses_since_green"] = int(st["reuses_since_green"]) + 1
        _mark_due(st, scfg, now)
        _write(state_path(cfg, project), st)
        return st


def check_due(cfg, project, *, root=None, project_cfg=None, now=None) -> bool:
    """The runner's scheduling check: True when the sentinel is due and enabled; records
    `due_since` the first time the due condition is seen."""
    scfg = settings(project_cfg)[1]
    with locked(cfg, project):
        try:
            st = _load_locked(cfg, project, root=root, scfg=scfg, now=now)
        except Unreadable:
            return bool(scfg["enabled"])    # a run rewrites it
        if _mark_due(st, scfg, now):
            _write(state_path(cfg, project), st)
        due = is_due(st, scfg, now)
    # SPEC-0420: a merged fix (or a legacy red to re-check) makes the sentinel due at once
    return bool(scfg["enabled"]) and (due or bool(_red_due(cfg, project)))


def _red_due(cfg, project) -> str | None:
    from . import redmain as RM               # lazy: redmain imports this module
    try:
        return RM.due_reason(cfg, project)
    except (OSError, ValueError):
        return None


def mark_due(cfg, project, *, reason: str, now=None) -> None:
    """SPEC-0420: make the sentinel due on the next idle tick regardless of its reuse count
    (the `due_reason` lives in `red.json`; the next settled run clears it)."""
    from . import redmain as RM
    RM.set_due(cfg, project, reason, now=now)


def clear(cfg, project, *, root=None, project_cfg=None) -> dict:
    """`nw queue sentinel clear`: `force_full_close` and `due_since` off, suspects kept. A red
    last run is marked cleared, so the runner does not rerun it until the base moves."""
    scfg = settings(project_cfg)[1]
    with locked(cfg, project):
        st = _load_locked(cfg, project, root=root, scfg=scfg, rebuild_unreadable=True)
        st["force_full_close"] = False
        st["due_since"] = None
        _write(state_path(cfg, project), st)
        last = last_run(cfg, project)
        if last is not None and last.get("ok") is not True:
            _write_last(cfg, project, {**last, "cleared": True})
        return dict(st)


def projects(cfg) -> list[str]:
    """Projects with sentinel state on disk (the runner's candidates)."""
    d = store.agentic_dir(cfg) / "projects"
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if (p / STATE_FILE).exists())


# ---- the run ----------------------------------------------------------------------------

def worktree_path(cfg, project) -> Path:
    return store.agentic_dir(cfg) / "sentinel" / E._safe(str(project))


def _base(project_cfg) -> str:
    return (project_cfg.get("merge") or {}).get("base") or project_cfg.get("base") or "main"


def _side(cfg, project, suffix: str) -> Path:
    wt = worktree_path(cfg, project)
    return wt.parent / f"{wt.name}{suffix}"


# ---- serialization and the last-run note -----------------------------------------------------

def _holder(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def run_id(project, job=None) -> str:
    """The id of a sentinel (`job` None) or cadence run: its `state["id"]`, its job record's
    `campaign` and its key in `remote_gates._ATTACHED` (SPEC-0655)."""
    if job is not None:
        return f"sentinel-{E._safe(str(project))}-{job}"
    safe = "".join(c if c.isalnum() or c in "._-" else "-" for c in str(project)) or "project"
    return f"sentinel-{safe}"


@contextmanager
def run_lock(cfg, project, adopting=None):
    """The per-project run lock (non-blocking flock on `<agentic>/sentinel/<project>.lock`,
    the holder's pid written into it and emptied before the release, so `main_state.checking`
    can match it against `/proc/locks` without locking). Raises Busy when another run holds it, and (SPEC-0655)
    while the project has a `standalone` job record other than `adopting`'s: that job is
    still a run of the project."""
    path = _side(cfg, project, ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pid = _holder(path)
            raise Busy(f"a sentinel run of {project} is already in progress"
                       + (f" (pid {pid})" if pid else "") + f"; {path} is locked")
        try:
            from . import remote_jobs as RJ
            held = next((r["job_id"] for r in RJ.standalone(cfg, project)
                         if r["job_id"] != adopting), None)
            if held is not None:
                raise Busy(f"a sentinel run of {project} has the remote job {held} still "
                           "recorded; `nw queue run` re-attaches to it")
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode())
            yield
        finally:
            try:
                os.ftruncate(fd, 0)                     # SPEC-0846
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def running(cfg, project) -> bool:
    """A sentinel run of `project` holds the run lock right now (in any process)."""
    try:
        with run_lock(cfg, project):
            return False
    except Busy:
        return True


def last_run(cfg, project) -> dict | None:
    """`{sha, at, ok, error, cleared}` of the last finished run (`ok` None after an exception),
    None when unknown or unreadable."""
    try:
        rec = json.loads(_side(cfg, project, ".last.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) else None


def _write_last(cfg, project, rec: dict) -> None:
    path = _side(cfg, project, ".last.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(rec, indent=2) + "\n")


def red_count(rec: dict, sha, ok) -> tuple:
    """SPEC-0847: `(red_tries, red_sha)` after a run at `sha`: finished red runs at one commit.
    A green run clears them; a run that did not finish changes nothing."""
    tries, red = int(rec.get("red_tries") or 0), rec.get("red_sha")
    if ok is True:
        return 0, None
    if ok is False:
        return (tries + 1 if sha == red else 1), sha
    return tries, red


def _note_run(cfg, project, *, sha, ok, error=None, now=None) -> None:
    prev = last_run(cfg, project) or {}
    tries, red = red_count(prev, sha, ok)
    at = _iso(now)
    result = _result(prev) if ok is None else {"sha": sha, "at": at, "ok": ok}
    try:
        _write_last(cfg, project, {"sha": sha, "at": at, "ok": ok, "error": error,
                                   "cleared": False, "red_tries": tries, "red_sha": red,
                                   "result": result})
    except OSError:
        pass


def confirm_due(cfg, project, base_sha) -> bool:
    """SPEC-0847: the open sentinel episode is `awaiting_refresh` and no run has finished at
    `base_sha` since it opened: one run is allowed, whatever the red count says."""
    from . import redmain as RM
    if not RM.waits_on(cfg, project, RM.SENTINEL):
        return False
    rec = RM.read(cfg, project) or {}
    if not rec.get("awaiting_refresh"):
        return False
    result = _result(last_run(cfg, project) or {}) or {}
    ran, opened = _ts(result.get("at")), _ts(rec.get("opened_at"))
    return not (result.get("sha") == base_sha and ran is not None and opened is not None
                and ran >= opened)


def backoff(cfg, project, base_sha, *, now=None, awaited=False, confirm=False) -> str | None:
    """Why the runner must not start a run of `project` at base `base_sha` now, or None. A run
    is pointless at the sha the last one tested when it was green or its red was cleared; a
    red or failed one is retried there only after `RETRY_S`. A moved base always runs.
    SPEC-0680: with `awaited` (a red episode waits on the run) a failed one (`ok` None) is
    retried after `AWAITED_RETRY_S`. SPEC-0847: a commit run red twice waits for the base to
    move; `confirm` (`confirm_due`) holds back only for a run there that did not finish."""
    last = last_run(cfg, project)
    if not last:
        return None
    red = last.get("red_sha")
    if not confirm and red and red == base_sha and int(last.get("red_tries") or 0) >= 2:
        return f"red twice at {red[:10]}; waiting for the base to move"
    sha = last.get("sha")
    if sha and base_sha and sha != base_sha:
        return None
    if confirm and last.get("ok") is not None:
        return None
    at = sha[:10] if sha else "?"
    if sha and last.get("ok") is True:
        return f"already green at {at}; waiting for the base to move"
    if sha and last.get("cleared"):
        return f"red at {at} was cleared; waiting for the base to move"
    t = _ts(last.get("at"))
    wait = AWAITED_RETRY_S if awaited and last.get("ok") is None else RETRY_S
    if t is not None and _now(now) - t < wait:
        what = "red" if last.get("ok") is False else "failed"
        return (f"{what} at {at}; retry after "
                f"{_iso(t + wait)} or when the base moves")
    return None


def _prepare_worktree(root, wt: Path, base: str, project_cfg: dict) -> str:
    """The detached sentinel worktree at the base HEAD (created, with `worktrees.setup`, when
    missing, when the last setup did not finish, or when the setup commands changed: the
    `<project>.setup.json` marker is written only after every setup command succeeded);
    returns the tested sha."""
    sha = git.rev_parse(root, base)
    setup = list((project_cfg.get("worktrees") or {}).get("setup") or [])
    marker = wt.parent / f"{wt.name}.setup.json"
    want = json.dumps({"setup": setup})
    try:
        ready = (wt / ".git").exists() and marker.read_text(encoding="utf-8") == want
    except OSError:
        ready = False
    if not ready:
        marker.unlink(missing_ok=True)
        if wt.exists():
            git.git(root, "worktree", "remove", "--force", str(wt), check=False)
            shutil.rmtree(wt, ignore_errors=True)
        git.git(root, "worktree", "prune", check=False)
        wt.parent.mkdir(parents=True, exist_ok=True)
        git.git(root, "worktree", "add", "-q", "--detach", str(wt), sha)
        for cmd in setup:
            r = subprocess.run(cmd, shell=True, cwd=str(wt), capture_output=True, text=True)
            if r.returncode != 0:
                out = "\n".join(((r.stdout or "") + (r.stderr or "")).splitlines()[-20:])
                raise git.GitError([cmd], r.returncode, f"{cmd} exited {r.returncode}:\n{out}")
        _atomic_write(marker, want)
    git.git(wt, "checkout", "-q", "--detach", "-f", sha)
    git.git(wt, "reset", "-q", "--hard", sha)
    git.git(wt, "clean", "-fdq")            # not -x: ignored setup output (.venv) stays
    return sha


def _failing(results) -> list[str]:
    ids = []
    for r in results:
        if r.required and not r.ok:
            ids += list((r.summary or {}).get("failing") or [])
    return ids or [r.name for r in results if r.required and not r.ok]


def run(cfg, project, *, project_cfg=None, stop=None, now=None, cut=None, durable=False,
        confirm_episode=False, _hooks=None) -> dict:
    """Run the project's close gates (no `paths` skip, no reuse) on the base HEAD in the
    sentinel worktree under a normal gate slot, then settle the state, all under the project's
    run lock (Busy when another run holds it). Returns
    `{project, ok, sha, suspects, failing, interrupted, results}`; an interrupted run settles
    nothing. A finished run (or one that raised) is noted for `backoff`. `cut` (SPEC-0633) kills
    a running local gate; `stop` must also be set by it, so no further gate starts. `durable`
    (SPEC-0655, the runner's runs) records a remote job for the next runner to adopt.
    `confirm_episode` (SPEC-0679, the manual run) then runs the cadence job of an open cadence
    red episode under the same lock and adds `episode_job` and `red_episode` to the result.
    SPEC-0847: a project that is not `set_up` runs no close gate and records nothing: `ok` None
    with `not_set_up`."""
    from . import redmain as RM
    with run_lock(cfg, project):
        tested = {}
        project_cfg = project_cfg or P.project_config(cfg, project)
        if not set_up(project_cfg):
            out = {"project": project, "ok": None, "sha": None, "interrupted": False,
                   "results": [], "suspects": [], "failing": [], "not_set_up": True}
        else:
            with RM.ending_recheck(cfg, project, RM.SENTINEL):      # SPEC-0686
                out = _noted(cfg, project, tested, stop, now, lambda: _run_locked(
                    cfg, project, project_cfg=project_cfg, stop=stop, now=now, cut=cut,
                    hooks=_hooks or {}, tested=tested, durable=durable))
        if confirm_episode:
            out["episode_job"] = _episode_job(cfg, project, out["interrupted"],
                                              project_cfg=project_cfg, stop=stop, now=now,
                                              cut=cut)
            out["red_episode"] = _open_episode(cfg, project)
        return out


def _open_episode(cfg, project) -> dict | None:
    """`{episode, source}` of the open red episode, None when there is none or red-main is
    off."""
    from . import redmain as RM
    rec = RM.read(cfg, project) if RM.enabled(cfg) else None
    if not rec or not rec.get("open"):
        return None
    return {"episode": rec["episode"], "source": RM.source_of(rec)}


def _episode_job(cfg, project, interrupted, *, project_cfg, stop, now, cut) -> dict | None:
    """SPEC-0679: run the cadence job that opened the open red episode (a close run's green
    never closes it), with the run lock already held. None when no job is needed; a job that
    cannot start or raises reads as `ok` None with `error`, so the close run's result stands."""
    from . import cadence as CAD              # lazy: cadence imports this module
    from . import redmain as RM
    if interrupted or (stop is not None and stop.is_set()):
        return None
    episode = _open_episode(cfg, project)     # read after the close run settled
    job = RM.cadence_job(episode["source"]) if episode else None
    if job is None:
        return None
    out = {"episode": episode["episode"], "job": job, "ok": None, "sha": None,
           "interrupted": False, "error": None, "failing": [], "logs": []}
    try:
        got = CAD.run_held(cfg, project, job, project_cfg=project_cfg, stop=stop, now=now,
                           reason="manual", cut=cut, durable=False)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"[:500]
    else:
        out.update({k: got[k] for k in ("ok", "sha", "interrupted", "error", "failing", "logs")})
    return out


def _noted(cfg, project, tested, stop, now, fn) -> dict:
    """`fn()`'s run, noted for `backoff`."""
    from . import remote_gates as RG
    try:
        out = fn()
    except RG.Detached:                         # SPEC-0655: the run goes on
        raise
    except Exception as e:
        # SPEC-0634: a stop's signal also fails this process's children (a terminal's
        # SIGINT reaches them): an interruption, not a failed run to back off from
        if stop is None or not stop.is_set():
            _note_run(cfg, project, sha=tested.get("sha"), ok=None,
                      error=f"{type(e).__name__}: {e}"[:500], now=now)
        raise
    if not out["interrupted"]:
        _note_run(cfg, project, sha=out["sha"], ok=out["ok"], error=out.get("error"), now=now)
    return out


_ADOPT_FIELDS = ("campaign", "worker", "project", "sha", "seq_or_run", "logs_dir", "gate_defs",
                 "started_at")


def adoptee(cfg, rec: dict) -> tuple[dict, str]:
    """`(project_cfg, root)` of a `standalone` record (SPEC-0655). An unregistered project, an
    unloadable config or a missing field cancels the job, removes the record, aborts its
    cadence row when known, and raises AdoptFailed."""
    try:
        missing = [k for k in _ADOPT_FIELDS if rec.get(k) in (None, "")]
        if missing:
            raise ValueError(f"the record lacks {', '.join(missing)}")
        int(rec["seq_or_run"])
        pcfg = P.project_config(cfg, rec["project"])
        return pcfg, pcfg.get("_root") or str(P.project_root(cfg, rec["project"]))
    except Exception as e:
        from . import cadence as CAD
        from . import remote_gates as RG
        RG.discard(cfg, rec)
        if rec.get("project") and rec.get("job"):
            try:
                CAD.abort(cfg, rec["project"], rec["job"])
            except (OSError, ValueError):
                pass
        raise AdoptFailed(f"{type(e).__name__}: {e}"[:500]) from e


def adopt(cfg, rec: dict, *, stop=None, now=None) -> dict:
    """SPEC-0655: finish the sentinel run of a `standalone` record as `run` would have. A job
    that is lost (or unreachable, late, ...) is a failed run: `ok` None with `error`."""
    from . import redmain as RM
    from . import remote_gates as RG
    project = rec.get("project")
    with run_lock(cfg, project, adopting=rec["job_id"]), \
            RM.ending_recheck(cfg, project, RM.SENTINEL):
        pcfg, root = adoptee(cfg, rec)
        sha, logs = rec["sha"], Path(rec["logs_dir"])

        def finish() -> dict:
            try:
                got = RG.adopt_standalone(rec, cfg, stop=stop)
            except RG.RemoteFailure as f:
                return {"project": project, "sha": sha, "interrupted": False, "ok": None,
                        "results": [], "suspects": [], "failing": [],
                        "error": f"remote sentinel on {rec['worker']} failed "
                                 f"({f.stage}): {f.error}"[:500]}
            return _outcome(cfg, project, pcfg, root, sha, list(got.results), got.interrupted,
                            logs, now, {})
        return _noted(cfg, project, {"sha": sha}, stop, now, finish)


def _run_locked(cfg, project, *, project_cfg, stop, now, cut, hooks, tested,
                durable) -> dict:
    from . import redmain as RM
    started_at = store.now_iso()
    pcfg = project_cfg or P.project_config(cfg, project)
    root = pcfg.get("_root")
    if not root:
        root = str(P.project_root(cfg, project))
    wt = worktree_path(cfg, project)
    sha = _prepare_worktree(root, wt, check_ref(pcfg), pcfg)
    tested["sha"] = sha
    RM.recheck_started(cfg, project, RM.SENTINEL, sha, started_at, root=root)
    if "after_reset" in hooks:
        hooks["after_reset"](sha)
    owner = f"sentinel-{E._safe(str(project))}"
    logs = wt.parent / f"{wt.name}.logs"
    tmp = wt.parent / f"{wt.name}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    seq = G.next_gate_seq_in(logs)
    sent_state = {"id": owner, "project": project, "repo": {"worktree": str(wt), "base": _base(pcfg)}}
    env = gate_env(cfg, project, wt, _base(pcfg), tmp, sent_state)
    ph = {"spec_id": None, "campaign": owner, "worktree": str(wt), "base": _base(pcfg)}
    results, interrupted = [], False
    pools, repool, state = _placement(cfg, project, pcfg, wt, seq)
    slot_waiting(cut, pools is not None)
    priority = 1 if RM.waits_on(cfg, project, RM.SENTINEL) else None     # SPEC-0680
    skip, update_wait = _wait_args(cfg, pools)
    with gate_slots.acquire(cfg, owner, stop=stop, pools=pools, repool=repool, skip=skip,
                            update_wait=update_wait, priority=priority) as hold:
        slot_waiting(cut, False)
        if hold.interrupted:
            interrupted = True
        elif hold.pool is not None:             # SPEC-0379: a worker-box slot, run there
            from . import remote_gates as RG
            if RM.waits_on(cfg, project, RM.SENTINEL):      # SPEC-0633: merges wait for it
                state["job_class"] = "campaign"
            try:
                rec = {"project": project, "job": None, "sha": sha, "reason": None,
                       "started_at": started_at} if durable else None
                run = RG.run_detached(hold.pool, {**pcfg, "gates": P.gates_for(pcfg, "close")},
                                      state, cfg, seq, logs, stop=stop, durable=rec)
            except RG.RemoteFailure as f:
                raise RuntimeError(f"remote sentinel on {hold.pool} failed "
                                   f"({f.stage}): {f.error}"[:500])
            results = list(run.results) if run is not None else []
            interrupted = run is None or run.interrupted
        else:
            close_gates = P.gates_for(pcfg, "close")
            G.cap_local_sizing(cfg, env, close_gates)               # SPEC-0812
            for gate in close_gates:
                if stop is not None and stop.is_set():
                    interrupted = True
                    break
                rel = f"{seq:03d}-{gate['name']}.log"
                results.append(G.run_gate_with_retries(
                    LM.limited(gate, cfg), wt, env, logs / rel, ph, log_rel=rel, stop=stop,
                    cut=cut))
    shutil.rmtree(tmp, ignore_errors=True)
    return _outcome(cfg, project, pcfg, root, sha, results, interrupted, logs, now, hooks)


def gate_env(cfg, project, wt, base, tmp, state) -> dict:
    """The environment of a gate run on the base (sentinel, cadence job, red-main probe)."""
    return {**G.tmp_env(tmp), "NW_DATA_DIR": str(cfg["data_dir"]),
            "NW_CONFIG_DIR": str(cfg.get("config_dir") or ""), "NW_CAMPAIGN": "",
            "NW_SPEC_ID": "", "NW_WORKTREE": str(wt), "NW_BASE": base,
            "NW_SENTINEL": str(project), **G.all_tiers_env(cfg, state, header=True)}


def slot_waiting(cut, waiting: bool) -> None:
    """SPEC-0655: mark a remote-placed run that waits for its gate slot (it has no job yet) on
    its `cut` Event, where `queue._exec_held` reads it."""
    if cut is not None:
        cut.slot_wait = waiting


def _outcome(cfg, project, pcfg, root, sha, results, interrupted, logs, now, hooks) -> dict:
    """A finished run's result dict, settled unless interrupted."""
    interrupted = interrupted or any(r.interrupted for r in results)
    out = {"project": project, "sha": sha, "interrupted": interrupted,
           "ok": bool(results) and not interrupted
           and all(r.ok for r in results if r.required),
           "results": [{"name": r.name, "ok": r.ok, "log": str(logs / r.log)} for r in results],
           "suspects": [], "failing": []}
    if not results and not interrupted:     # SPEC-0847: nothing ran: neither green nor red
        out.update(ok=None, error="the run produced no gate result")
        return out
    if interrupted:
        return out
    if "before_settle" in hooks:
        hooks["before_settle"]()
    failing = [] if out["ok"] else _failing(results)
    red_logs = [str(logs / r.log) for r in results if r.required and not r.ok and r.log]
    settled = settle(cfg, project, sha, out["ok"], failing, root=root, project_cfg=pcfg,
                     now=now, base=check_ref(pcfg), logs=red_logs,
                     gates=[r.name for r in results if r.required and not r.ok])
    out.update(suspects=settled, failing=failing)
    return out


def _wait_args(cfg, pools):
    """SPEC-0812: the `(skip, update_wait)` of a worker-placed run's `acquire`: it holds no slot
    on a draining worker, and its waiter says which update it waits for. Both None when local."""
    from . import workers as WK
    if pools is None:
        return None, None
    return (lambda p: not WK.placeable_by_name(cfg, p)), (lambda: WK.update_hold(cfg))


def _placement(cfg, project, pcfg, wt, seq):
    """SPEC-0379: `(pools, repool, state)` for the run's slot. Worker pools while a worker is
    placeable or draining for an update (`workers.campaign_gate_pools`, SPEC-0812; SPEC-0374: no local overflow unless configured), and the
    campaign-shaped `state` a remote run reads; `(None, None, state)` (local only) when no worker
    is placeable or the project's close gates cannot run remotely (`remote_gates.ineligible`,
    a header the worker would refuse)."""
    from . import remote_gates as RG
    from . import workers as WK
    state = {"id": run_id(project), "project": project, "spec_id": None,
             "repo": {"worktree": str(wt), "base": _base(pcfg)}}
    pools = WK.campaign_gate_pools(cfg)
    if all(name is WK.LOCAL for name, _n in pools):
        return None, None, state
    close_cfg = {**pcfg, "gates": P.gates_for(pcfg, "close")}
    if RG.ineligible(close_cfg, str(wt)) is not None \
            or RG.header_refusal(close_cfg, state, cfg, seq) is not None:
        return None, None, state
    return pools, (lambda: WK.campaign_gate_pools(cfg)), state


def _orphans(root, base, suspects) -> list:
    """Suspects whose merge sha git knows but which are not on the base branch (rewritten away):
    no sentinel run on the base can contain them. Reported on the `sentinel` event, never
    dropped. Empty when the base cannot be read; a suspect git cannot answer for is not one."""
    if not root or not base or not suspects:
        return []
    try:
        tip = git.rev_parse(root, base)
    except (git.GitError, ValueError, OSError):
        return []
    return [s for s in suspects if s.get("merge_sha") and _known(root, s["merge_sha"])
            and _ancestor(root, s["merge_sha"], tip) is False]


def _repeat_red(cfg, project, sha) -> bool:
    """The project's previous `sentinel` event was already red at `sha` (the legacy path)."""
    try:
        runs = [e for e in E.read_since(cfg, 0, types=["sentinel"])
                if e.get("project") == project]
    except (OSError, ValueError):
        return False
    data = (runs[-1].get("data") or {}) if runs else {}
    return data.get("ok") is False and data.get("sha") == sha


def settle(cfg, project, sha, ok, failing=(), *, root=None, project_cfg=None, now=None,
           base=None, logs=(), gates=()) -> list:
    """Record a finished sentinel run at tested sha `sha` (section 5 *Outcome*) and announce
    it; returns the suspects it settled (only those that are `sha` or its ancestors; one git
    cannot answer for stays). With `base`, a green run names on its event (`orphans`) the kept
    suspects that are not on the base branch at all; they stay suspects.

    SPEC-0420: a red run opens or updates the project's red episode (`redmain.on_red`, which
    never escalates; `logs` are the failing gates' log paths for the fix brief) and a green one
    closes it (`redmain.on_green`). With `agentic.red_main.enabled: false` a red run escalates
    as before (`_legacy_escalate`), except at the sha the previous red event already reported."""
    from . import redmain as RM               # lazy: redmain imports this module
    scfg = settings(project_cfg)[1]
    orphans = []
    with locked(cfg, project):
        st = _load_locked(cfg, project, root=root, scfg=scfg, now=now, rebuild_unreadable=True)
        settled = [s for s in st["suspects"] if _contains(root, sha, s.get("merge_sha"))]
        if ok:
            keep = [s for s in st["suspects"] if s not in settled]
            orphans = _orphans(root, base, keep)
            st.update(suspects=keep, reuses_since_green=len(keep), last_green_sha=sha,
                      last_green_at=_iso(now), force_full_close=False, due_since=None)
            if keep:
                _mark_due(st, scfg, now)
        else:
            st["force_full_close"] = True
        _write(state_path(cfg, project), st)
    data = {"project": project, "ok": bool(ok), "sha": sha,
            "suspects": [{"campaign": s.get("campaign"), "merge_sha": s.get("merge_sha")}
                         for s in settled]}
    if not ok:
        data["failing"] = list(failing)
    if orphans:
        data["orphans"] = [{"campaign": s.get("campaign"), "merge_sha": s.get("merge_sha")}
                           for s in orphans]
    red_main = RM.enabled(cfg)
    repeat = not ok and not red_main and _repeat_red(cfg, project, sha)
    try:
        E.append(cfg, "sentinel", project=project, by="sentinel", data=data)
    except (ValueError, OSError):
        pass
    if red_main:
        try:
            if ok:
                RM.on_green(cfg, project, sha, now=now, source=RM.SENTINEL, root=root)
            else:
                RM.on_red(cfg, project, sha, list(failing), root=root, base=base, logs=logs,
                          now=now, source=RM.SENTINEL, gates=list(gates))
        except (OSError, ValueError) as e:       # best effort: the sentinel result stands
            _journal(cfg, project, f"redmain.{'on_green' if ok else 'on_red'} failed: {e}")
    elif not ok and not repeat:
        _legacy_escalate(cfg, project, sha, data["suspects"], list(failing))
    return data["suspects"]


def _journal(cfg, project, error) -> None:
    try:
        from .queue import journal
        journal(cfg, "red_main_failed", project=project, error=str(error)[:500])
    except Exception:
        pass


def _legacy_escalate(cfg, project, sha, suspects, failing) -> dict | None:
    """A campaign-less escalation naming the suspect merges (best effort)."""
    from . import escalations as ESC         # lazy: escalations imports the queue
    names = ", ".join(f"{s['campaign']} ({str(s['merge_sha'])[:10]})" for s in suspects) \
        or "none (no reused merge is in the tested sha)"
    question = (f"Sentinel red on {project} at {sha[:10]}: the full close suite fails on the "
                f"base. Suspect reused merges: {names}. Close-tier reuse is off for {project} "
                f"until a green sentinel (or nw queue sentinel clear --project {project}).")
    facts = [f"failing: {', '.join(failing[:20]) or '?'}"] + \
        [f"suspect: {s['campaign']} merged {s['merge_sha']}" for s in suspects]
    try:
        plan = ESC.plan_escalate(cfg, None, question=question, facts=facts,
                                 options=("fix forward on the base",
                                          "revert the suspect merges",
                                          "clear the flag (nw queue sentinel clear)"),
                                 frm="conductor")
        plan["project"] = project
        return ESC.apply_escalate(cfg, plan)
    except (ValueError, OSError):
        return None
