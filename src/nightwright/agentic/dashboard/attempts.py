"""SPEC-0640: a campaign's build attempts and where it stands, for the home page's In flight rows.

A pure function of the parsed state and ledger: it reads no file and writes nothing."""
from __future__ import annotations

from .. import cost_policy

STAGES = ("spec", "build", "tests", "review", "close", "delivered")
_VISITS = {"SPEC_WRITING": "spec", "SPEC_REVIEW": "spec", "IMPLEMENTING": "build",
           "GATING": "tests", "TRIAGING": "tests", "REVIEWING": "review", "CLOSING": "close",
           "MERGED": "delivered", "HANDED_OFF": "delivered"}
_STAGE_OF = {**_VISITS, "DIVERGENCE_TRIAGE": "review"}
_OTHER_STAGES = ("build", "tests", "review", "close", "delivered")
_KIND_STAGES = {"idea": STAGES, "merge": ("close", "delivered"), "revert": ("close", "delivered"),
                "split": ("spec", "close", "delivered"),
                "fixforward": ("build", "tests", "close", "delivered")}
_LIMIT_PARKS = frozenset({"loop_exhausted", "round_budget", "diverging"})
# entering one of these accepts the work: a retry, a waiver or a resume past a send-back
_ACCEPTING = ("GATING", "REVIEWING", "CLOSING")
_FAILED_FROM = {"GATING": "tests", "CLOSING": "closing"}
# where a limit park stopped an attempt with no failure mark; elsewhere nothing ran to name
_STOPPED_IN = {"GATING": "tests", "TRIAGING": "tests", "CLOSING": "closing"}


def _seq(event) -> int:
    return int(event.get("seq") or 0)


def _walk(state: dict, ledger: list, outcomes: list) -> tuple:
    """`(attempts, last working state)`. An attempt is `{n, end, score, to_fix}`; `end` is None
    while it is open (not sent back)."""
    by_seq = {o["seq"]: o for o in outcomes}
    attempts: list = []
    mark = working = None                 # mark: how the open attempt failed, until it is ruled on
    escalated = None                      # a `park` event's `escalated_from`

    def is_open():
        return bool(attempts) and attempts[-1]["end"] is None

    def reopen():
        if attempts and not is_open():
            attempts[-1].update(end=None, score=None, to_fix=None)

    for ev in sorted(ledger, key=_seq):
        kind = ev.get("type")
        if kind in ("review_outcome", "note"):
            out = by_seq.get(_seq(ev))
            if not out or not attempts:
                continue
            found = {"score": out["score"], "to_fix": out["major"] + out["must_fix"]}
            if out["outcome"] == "pass":           # on an ended attempt: a human waiver
                attempts[-1].update(end=None, **found)
            elif out["outcome"] == "fix" and is_open():
                attempts[-1].update(end="review", **found)
                mark = None
            continue
        if kind == "park":
            escalated = ev.get("escalated_from")
        elif kind == "resume" and ev.get("to") in _ACCEPTING:
            mark = None                   # also when it first waits for a slot
            reopen()
        if kind != "transition":
            continue
        to = ev.get("to")
        if to == "PARKED":
            reason = ev.get("reason")
            if reason == "human_decision":        # a limit park under a pending escalation
                reason = escalated
            if reason in _LIMIT_PARKS and is_open():
                attempts[-1]["end"] = mark or _STOPPED_IN.get(working, "limit")
                mark = None
        elif to == "TRIAGING":
            if is_open():
                mark = _FAILED_FROM.get(working or ev.get("from"), mark)
        elif to in _ACCEPTING:
            mark = None
            reopen()
        elif to in ("IMPLEMENTING", "DIVERGENCE_TRIAGE"):
            if mark and is_open():
                attempts[-1]["end"] = mark
                mark = None
            if to == "IMPLEMENTING" and not is_open():
                attempts.append({"n": len(attempts) + 1, "end": None, "score": None,
                                 "to_fix": None})
        if to in _STAGE_OF:
            working = to
    if state.get("state") == "WAITING" \
            and (state.get("waiting") or {}).get("resume_to") in _ACCEPTING:
        reopen()
    return attempts, working


def _at(state: dict, working):
    """The stage the campaign is at; parked or waiting, the one it will resume at, else the one
    it stopped in."""
    st = state.get("state")
    if st in ("QUEUED", "OPENING"):
        return None
    if st in ("PARKED", "WAITING"):
        held = state.get("park" if st == "PARKED" else "waiting") or {}
        return _STAGE_OF.get(held.get("resume_to")) or _STAGE_OF.get(working)
    if st == "ABANDONED":
        return _STAGE_OF.get(working)
    return _STAGE_OF.get(st)


def _tests_passed(moves: list) -> bool:
    """SPEC-0673: whether a gate run led on to review or close, with no later build, gate run
    or failed gate. A wait between the two is not a step."""
    passed, previous = False, None
    for ev in sorted(moves, key=_seq):
        to = ev.get("to")
        if to == "WAITING":
            continue
        if to in ("REVIEWING", "CLOSING") and previous == "GATING":
            passed = True
        elif to in ("IMPLEMENTING", "GATING", "TRIAGING"):
            passed = False
        previous = to
    return passed


def progress(state: dict, ledger: list, *, loop_max=None, pass_score=None) -> dict:
    """The snapshot's `progress` of one campaign. `loop_max` and `pass_score` are its resolved
    profile's, None when that could not be resolved. Holds no age or clock."""
    outcomes = cost_policy.review_outcomes(ledger)
    attempts, working = _walk(state, ledger, outcomes)
    moves = [e for e in ledger if e.get("type") == "transition"]
    visited = {_VISITS.get(s) for s in [e.get("to") for e in moves] + [state.get("state")]}
    base = _KIND_STAGES.get(state.get("kind"), _OTHER_STAGES)
    revisions = sum(1 for e in moves if e.get("reason") == "spec_revise")
    if pass_score is None and outcomes:
        pass_score = outcomes[-1].get("pass_score")
    loops = int((state.get("counters") or {}).get("loops") or 0)
    parked = state.get("state") == "PARKED"
    return {
        "stages": [s for s in STAGES if s in base or s in visited],
        "spec_rounds": 1 + revisions if "spec" in visited else 0,
        "pass_score": pass_score,
        "fix_rounds_left": None if loop_max is None else max(0, loop_max - loops),
        "at": _at(state, working),
        "park_reason": (state.get("park") or {}).get("reason") if parked else None,
        "attempts": attempts,
        "ran": [s for s in STAGES if s in visited],
        "tests_passed": _tests_passed(moves),
    }
