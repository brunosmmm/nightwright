"""SPEC-0685: which changes a loop gate round selects its tests from.

After a green loop round the next one selects from the changes since that round's head (a
*delta* round): the gates get `NW_GREEN_BASE=<sha>` and `tools/affected_tests.py` diffs against
it. `offer` decides that before a loop run, `record` says on the `gate` event what ran, and
`chain` proves from the ledger that a delta round ends an unbroken run of green rounds starting
with a whole-branch one, which is the only way it may stand for a close gate (SPEC-0359).
Every doubt selects from the whole branch, or runs the close gate."""
from __future__ import annotations

import hashlib
import json
import re

from . import gitops as git
from . import project as P

ENV = "NW_GREEN_BASE"
FEATURE = "green_base"          # `nw worker info` features: this worker's allowlist has `ENV`
KEY = "gate_selection"          # the offer, on the run's own copy of the campaign state
AFFECTED_TOOL = "tools/affected_tests.py"     # SPEC-0357: `--json [--closure] --changed`
_SHA_RE = re.compile(r"^[0-9a-f]{40,64}\Z")
_TOOL_PATH = re.compile(r"(?<![\w./-])(tools/[\w./-]+\.py)\b")


def reuse_machinery(*gates) -> set[str]:
    """The paths whose change would let a branch judge its own selection or reuse: the selector
    (`AFFECTED_TOOL`) and every `tools/*.py` a gate's command runs."""
    out = {AFFECTED_TOOL}
    for g in gates:
        out |= set(_TOOL_PATH.findall(str((g or {}).get("cmd") or "")))
    return out


def gates_sha(gates) -> str:
    return hashlib.sha256(json.dumps(gates, sort_keys=True, default=str).encode()).hexdigest()


def not_linear(repo, base_ref, a, b) -> str | None:
    """Why `b` is not `a` plus the branch's own commits, else None: `a` is not an ancestor (a
    rebase or an amend), or the base branch, or any other, was merged in between."""
    if not git.is_ancestor(repo, a, b):
        return f"{a[:10]} is not an ancestor of {b[:10]} (rebased or amended)"
    if git.git(repo, "rev-list", "--merges", "-n", "1", f"{a}..{b}").stdout.strip():
        return f"a merge commit since {a[:10]}"
    if git.merge_base(repo, base_ref, a) != git.merge_base(repo, base_ref, b):
        return f"the branch took in {base_ref} commits since {a[:10]}"
    return None


def offer(project_cfg: dict, state: dict, worktree) -> dict:
    """`{base, why, gates_sha, clean}` for a loop run about to start: `base` is the head of the
    green round it may build on, or None with `why`. `clean`: the worktree has no uncommitted or
    untracked file, so the run's `head` names exactly the tree it tests."""
    gates = P.gates_for(project_cfg, "loop")
    out = {"base": None, "why": None, "gates_sha": gates_sha(gates), "clean": False}
    try:
        out["clean"] = git.is_clean(worktree, untracked=True)
        out["base"], out["why"] = _decide(gates, out["gates_sha"], state, worktree)
    except Exception as e:                      # fails closed: the whole branch
        out["base"], out["why"] = None, f"cannot decide: {e}"[:300]
    return out


def _decide(gates, fingerprint, state, worktree) -> tuple[str | None, str | None]:
    if state.get("full_suite"):
        return None, "the campaign runs the full suite"
    lg = state.get("last_green_loop")
    if not isinstance(lg, dict) or not lg.get("ok"):
        return None, "no loop round has passed yet, or the last one was red"
    last = state.get("last_gate")
    if not isinstance(last, dict) or last.get("gate_seq") != lg.get("gate_seq") \
            or not last.get("ok"):
        return None, "a close gate or spec check ran after the last green loop round"
    prev = lg.get("selection_detail")
    if not isinstance(prev, dict):
        return None, "the last green round has no selection record"
    if prev.get("gates_sha") != fingerprint:
        return None, "a gate definition changed since the last green round"
    if not prev.get("clean"):
        return None, "the last green round ran on uncommitted changes"
    green = lg.get("head")
    if not isinstance(green, str) or not _SHA_RE.match(green):
        return None, "the last green round has no head"
    why = not_linear(worktree, (state.get("repo") or {}).get("base") or "main", green,
                     git.rev_parse(worktree))
    if why:
        return None, why
    changed = git.git(worktree, "diff", "--name-only", "--no-renames", "-z", green) \
        .stdout.split("\0")
    tools = set(changed) & reuse_machinery(*gates)
    if tools:
        return None, f"the selection tooling changed: {', '.join(sorted(tools))}"
    return green, None


def env(state: dict) -> dict[str, str]:
    """The gate env of an offered base (`KEY` on the run's copy of the state), else `{}`."""
    base = ((state or {}).get(KEY) or {}).get("base")
    return {ENV: base} if base else {}


def worker_env(state: dict, worker: dict | None) -> dict[str, str]:
    """`env` for a job header: only to a worker whose cached `info` lists `FEATURE`. An older
    build refuses a header with an env key it does not know, so it gets none and its gates
    select from the whole branch."""
    info = (worker or {}).get("info")
    feats = info.get("features") if isinstance(info, dict) else None
    return env(state) if isinstance(feats, list) and FEATURE in feats else {}


def _reports(results) -> list[dict]:
    """The selection reports among gate results (`GateResult`s or their ledger dicts)."""
    out = [r.get("report") if isinstance(r, dict) else r.report for r in results or ()]
    return [r for r in out if isinstance(r, dict) and "base_sha" in r]


def record(results, offered: dict | None) -> dict:
    """What the `gate` event says: `selection` (`branch` | `delta`), `selection_base` (the sha
    diffed against) and `selection_detail` (the offer). The selector's own report decides: an
    older selector or worker that ignored the offer ran the whole branch. With an offer and no
    report nobody can say, so `selection` is left out."""
    offered = dict(offered or {"base": None, "why": "the job record has no selection offer"})
    reports = _reports(results)
    delta = next((r for r in reports if r.get("selection") == "delta"), None)
    out: dict = {"selection_detail": offered}
    if delta is not None:
        out["selection"], out["selection_base"] = "delta", delta["base_sha"]
        return out
    if offered.get("base"):
        if not reports:
            offered["why"] = "no gate wrote a selection report"
            return out
        offered["why"] = reports[0].get("selection_why") \
            or f"the worker or the selector does not know {ENV}"
    out["selection"] = "branch"
    if reports and reports[0].get("base_sha"):
        out["selection_base"] = reports[0]["base_sha"]
    return out


class Broken(Exception):
    """The chain of green rounds cannot be proven."""


def chain(events, green: dict, src_name: str) -> list[dict]:
    """The rounds behind the delta round `green` (`last_green_loop`), oldest first, from the
    campaign's `gate` ledger events. Walking back from it, each round must be green, clean, run
    with the same gate definitions, and hold a green `src_name` result whose report names the
    round's head; a delta round's base must be the head of the gate event just before it. The
    walk ends at a whole-branch round. `Broken` says what is missing."""
    events = [e for e in events if e.get("type") == "gate"]
    i = next((n for n in range(len(events) - 1, -1, -1)
              if events[n].get("gate_seq") == green.get("gate_seq")
              and events[n].get("head") == green.get("head")), None)
    if i is None:
        raise Broken(f"gate round {green.get('gate_seq')} is not in the ledger")
    want = events[i].get("selection_detail")
    want = want.get("gates_sha") if isinstance(want, dict) else None
    out: list[dict] = []
    while True:
        ev = events[i]
        seq, detail = ev.get("gate_seq"), ev.get("selection_detail")
        res = next((r for r in ev.get("results") or []
                    if isinstance(r, dict) and r.get("name") == src_name), None) or {}
        report = res.get("report")
        if not ev.get("ok") or not res.get("ok") \
                or any(r.get("interrupted") for r in ev.get("results") or []):
            raise Broken(f"round {seq} is not a green {src_name!r} round")
        if not isinstance(detail, dict) or not want or detail.get("gates_sha") != want:
            raise Broken(f"round {seq} ran other gate definitions, or does not say which")
        if not detail.get("clean"):
            raise Broken(f"round {seq} ran on uncommitted changes")
        if not isinstance(report, dict) or not ev.get("head") \
                or report.get("head_sha") != ev["head"]:
            raise Broken(f"round {seq} has no selection report for its head")
        out.append(ev)
        if (report.get("selection") or "branch") == "branch":
            return out[::-1]
        i -= 1
        if i < 0 or not report.get("base_sha") or events[i].get("head") != report["base_sha"]:
            raise Broken(f"delta round {seq} does not follow a round at its base "
                         f"{str(report.get('base_sha'))[:10]}")


def merged_report(rounds, src_name: str) -> dict:
    """`{full, tests}` over a proven chain: every test file some round of it ran. One that a
    later delta did not select was not affected since, so its green result still holds."""
    reports = [r["report"] for ev in rounds for r in ev["results"] if r.get("name") == src_name]
    return {"full": any(r.get("full") for r in reports),
            "tests": sorted({t for r in reports for t in r.get("tests") or []})}
