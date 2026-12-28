"""SPEC-0770: may a non-fix close merge while main is red only from scheduled tests it does not
touch? Every open red must come from a scheduled job no gate runs, and the branch must touch none
of those jobs' areas: the job's `on_paths`, plus every change for which the worktree's
`tools/affected_tests.py` selects one of the job's failing test files. Every doubt holds."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from . import gitops as git
from . import project as P
from . import redmain as RM

SELECTOR = "tools/affected_tests.py"
SELECTOR_TIMEOUT_S = 120
HOT_THRESHOLD = 1_000_000       # turns off hot-module narrowing (SPEC-0492): the wider selection


@dataclass(frozen=True)
class Verdict:
    episode: int | None
    causes: str | None
    head: str | None
    allowed: bool
    why: str
    jobs: tuple = ()

    def to_dict(self) -> dict:
        return {**asdict(self), "jobs": list(self.jobs)}


def open_sources(red: dict) -> dict[str, list[str]]:
    """`{source: failing ids}` of the episode, its pending source and every deferred one."""
    out: dict[str, list[str]] = {}

    def add(source, failing):
        ids = out.setdefault(str(source), [])
        ids.extend(f for f in map(str, failing or ()) if f not in ids)

    add(RM.source_of(red), red.get("failing"))
    if red.get("pending_source"):
        add(red["pending_source"], red.get("pending_failing"))
    for source, rec in (red.get("deferred_reds") or {}).items():
        add(source, rec.get("failing"))
    return out


def causes(red: dict) -> str:
    """A fingerprint of the open sources and their failing ids."""
    return RM.fingerprint(f"{source}\t{f}" for source, ids in open_sources(red).items()
                          for f in ["", *ids])


def _head(state: dict) -> str:
    repo = state.get("repo") or {}
    return git.rev_parse(repo["root"], repo["branch"])


def matches(verdict, red: dict, state: dict) -> bool:
    """Was `verdict` reached for this episode, these causes and this branch head?"""
    if not isinstance(verdict, dict) or None in (verdict.get("episode"), verdict.get("causes"),
                                                 verdict.get("head")):
        return False
    return (verdict["episode"], verdict["causes"], verdict["head"]) \
        == (red.get("episode"), causes(red), _head(state))


def verdict_for(cfg, state: dict, project_cfg: dict | None, red: dict, *, compute: bool,
                known: dict | None = None) -> dict | None:
    """`known` or the recorded `closing.red_area` when it still matches, else a new decision when
    `compute` (it runs the selector: never on the runner's main thread), else None."""
    if not RM.settings(cfg)["allow_untouched"] or project_cfg is None:
        return None
    for verdict in (known, (state.get("closing") or {}).get("red_area")):
        try:
            if matches(verdict, red, state):
                return verdict
        except Exception:       # decide() below holds and names the error
            pass
    if not compute:
        return None
    root = (state.get("repo") or {}).get("root")
    return decide(cfg, state, project_cfg, red, root=root).to_dict()


def scheduled_reds(red: dict, project_cfg: dict) -> tuple[dict | None, str]:
    """Rule 1, asked before any branch is looked at (SPEC-0846: `main_state` asks it too):
    (`{source: cadence job}`, "") when every open red is from a scheduled job no gate runs, else
    (None, why)."""
    if "deferred_reds" not in red:
        return None, "the episode predates the record of every red source"
    cadence = {j["name"]: j for j in project_cfg.get("cadence") or []}
    gated = {str(g.get("cmd") or "").strip() for g in project_cfg.get("gates") or []}
    eligible = {}
    for source in open_sources(red):
        job = cadence.get(RM.cadence_job(source))
        if job is None or str(job.get("cmd") or "").strip() in gated:
            return None, f"the red of {source} is not from a scheduled job that no gate runs"
        eligible[source] = job
    return eligible, ""


def decide(cfg, state: dict, project_cfg: dict, red: dict, *, root) -> Verdict:
    """The verdict for the branch of `state` in the open episode `red`. Never raises."""
    key = {"episode": None, "causes": None, "head": None}
    jobs: tuple = ()

    def hold(why) -> Verdict:
        return Verdict(**key, allowed=False, why=why, jobs=jobs)

    try:
        key["episode"] = red.get("episode")
        key["causes"] = causes(red)
        repo = state["repo"]
        worktree = Path(repo["worktree"])
        head = git.rev_parse(root, repo["branch"])
        if git.rev_parse(worktree) != head:     # the selector would read another tree
            return hold("the worktree is not at the branch tip")
        key["head"] = head

        eligible, why = scheduled_reds(red, project_cfg)                        # rule 1
        if eligible is None:
            return hold(why)
        sources = open_sources(red)
        jobs = tuple(j["name"] for j in eligible.values())

        from .close import _close_cfg
        base = _close_cfg(state, project_cfg)["base"]
        out = git.git(root, "diff", "-z", "--name-only", "--no-renames",
                      f"{base}...{repo['branch']}").stdout
        changed = [p for p in out.split("\0") if p.strip()]
        if not changed:                                                         # rule 2
            return hold("the changed paths are empty")
        for job in eligible.values():                                           # rule 3
            hit = next((p for p in changed if P.path_matches(job.get("on_paths") or [], p)), None)
            if hit:
                return hold(f"the change to {hit} matches on_paths of the {job['name']} job")
        if SELECTOR in changed:                                                 # rule 4
            return hold(f"the change edits {SELECTOR}")
        if not (worktree / SELECTOR).is_file():
            return hold(f"the worktree has no {SELECTOR}")
        failing: set[str] = set()
        count = 0
        for source, ids in sources.items():                                     # rule 5
            if not ids or len(ids) >= RM.FAILING_MAX:
                return hold(f"{source} has no complete list of failing tests")
            for test_id in ids:
                name = test_id.split("::", 1)[0]
                if not name.endswith(".py") or not (worktree / name).is_file():
                    return hold(f"the failing test {test_id} of {source} names no test file here")
                failing.add(Path(name).as_posix())
            count += len(ids)

        report = _select(worktree, changed)                                     # rule 6
        if report is None:
            return hold("the affected-test selection failed or printed no report")
        if report["full"]:
            return hold(f"the affected-test selection is the full suite: {report.get('reason')}")
        hit = sorted(failing & set(report["tests"]))
        if hit:                                                                 # rule 7
            return hold(f"the change reaches the failing {', '.join(hit)}")
        names = " and ".join(jobs)
        runs, their = ("run", "its") if len(jobs) == 1 else ("runs", "their")
        return Verdict(**key, allowed=True, jobs=jobs, why=(
            f"red only from the scheduled {names} {runs}; the change matches none of {their} "
            f"paths and reaches none of {their} {count} failing tests"))
    except Exception as e:
        return hold(f"the area could not be decided: {e!r}"[:500])


def _select(worktree: Path, changed: list[str]) -> dict | None:
    """The report of the worktree's selector for `changed`, None when there is none. `-I` keeps
    the worktree's `tools/` off `sys.path`, so a branch file cannot shadow its stdlib imports."""
    cmd = [sys.executable, "-I", SELECTOR, "--repo", str(worktree), "--json",
           "--hot-threshold", str(HOT_THRESHOLD)]
    for path in changed:
        cmd += ["--changed", path]
    env = {k: v for k, v in os.environ.items() if k != "NW_GATE_REPORT"}
    r = subprocess.run(cmd, cwd=worktree, env=env, capture_output=True, text=True,
                       timeout=SELECTOR_TIMEOUT_S)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    report = json.loads(r.stdout.strip().splitlines()[-1])
    if not isinstance(report, dict) or not isinstance(report.get("full"), bool) \
            or not isinstance(report.get("tests"), list):
        return None
    return report
