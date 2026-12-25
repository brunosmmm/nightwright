"""SPEC-0647: the structured facts of one campaign, read from its ledger events
(`nw.campaign.facts.v1`): review rounds, gate checks, stage visits, decisions, parks, resumes and
commits. Nothing is parsed out of story or note text; a value the ledger lacks is None; every
list is in ledger order. Pure: no filesystem, config or clock access."""
from __future__ import annotations

from . import history as H
from . import personas as PS
from . import store

SCHEMA = "nw.campaign.facts.v1"
TEXT_MAX = 20_000
# an unscored round stays open here: a park, and the slot wait a resume may pass through
_ROUND_HELD = frozenset({"REVIEWING", "PARKED", "WAITING"})


def _text(value):
    return value[:TEXT_MAX] if isinstance(value, str) else None


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _head(ev) -> dict:
    return {"seq": ev.get("seq"), "ts": ev.get("ts")}


def _reviewer(persona, start, end) -> dict:
    """One persona's latest run in a round; no result while it runs or when unusable."""
    out = {"persona": persona, "run_id": start.get("run_id"), "verdict": None, "score": None,
           "findings": None}
    verdict = end.get("verdict") if end and end.get("verdict_ok") is True else None
    if isinstance(verdict, dict):
        found = verdict.get("findings", [])
        out.update(verdict=verdict.get("verdict"), score=verdict.get("score"),
                   findings=len(found) if isinstance(found, list) else None)
    return out


def _round(r, ends) -> dict:
    outcome, score, pass_score = r.get("outcome"), r.get("score"), r.get("pass_score")
    reviewers = [_reviewer(persona, start, ends.get(str(start.get("run_id"))))
                 for persona, start in r["starts"].items()]
    passed = None if outcome is None else outcome == "pass"
    # without a `review_outcome` a reviewer may not have started yet
    every = bool(r["scored"] and reviewers and all(x["verdict"] == "pass" for x in reviewers))
    return {"n": r["n"], "loop": r["loop"], "started_at": r["started_at"],
            "ended_at": r.get("ended_at"), "score": score, "pass_score": pass_score,
            "outcome": outcome, "passed": passed, "all_reviewers_passed": every,
            "failed_on_score": bool(every and passed is False and _number(score)
                                    and _number(pass_score) and score < pass_score),
            "reviewers": reviewers}


def _rounds(events, reviewers) -> list:
    names = set(PS.REVIEWER_PERSONAS) | set(reviewers)
    rounds, ends, current, state, loop = [], {}, None, "QUEUED", 1

    def new(started_at):
        rounds.append({"n": len(rounds) + 1, "loop": loop, "started_at": started_at,
                       "starts": {}, "scored": False})
        return rounds[-1]

    for ev in events:
        kind = ev.get("type")
        if kind == "transition":
            state = ev.get("to") or state
            if current is not None and state not in _ROUND_HELD:
                current["ended_at"], current = ev.get("ts"), None
            loop += H.is_fix_loop(ev)
        elif kind == "run.start":
            persona = ev.get("persona")
            if isinstance(persona, str) and persona in names:
                if current is None and state == "REVIEWING":
                    current = new(ev.get("ts"))
                if current is not None:
                    current["starts"][persona] = ev
        elif kind == "run.end" and ev.get("run_id"):
            ends[str(ev["run_id"])] = ev
        elif kind == "review_outcome":
            r = current if current is not None else new(None)
            r.update(scored=True, ended_at=ev.get("ts"), score=ev.get("score"),
                     pass_score=ev.get("pass_score"), outcome=ev.get("outcome"))
            current = None
    return [_round(r, ends) for r in rounds]


def _check(result) -> dict | None:
    if not isinstance(result, dict) or not isinstance(result.get("name"), str):
        return None
    if result.get("interrupted"):
        outcome = "interrupted"
    elif result.get("infra") or result.get("infra_error"):
        outcome = "infra"
    elif result.get("timed_out"):
        outcome = "timeout"
    else:
        outcome = "pass" if result.get("ok") else "fail"
    return {"name": result["name"], "required": result.get("required"), "result": outcome,
            "seconds": result.get("duration_s")}


def _gate(ev) -> dict:
    results = ev.get("results")
    checks = [_check(r) for r in results] if isinstance(results, list) else []
    return {**_head(ev), **{k: ev.get(k) for k in ("gate_seq", "ok", "started_at", "duration_s",
                                                   "worker")},
            "checks": [c for c in checks if c is not None]}


def _visits(state, events, now) -> list:
    start, end = H.visit_bounds(state, events, now)
    visits = H.phase_visits(state, events, start, end)
    starts = [(H._parse_ts(e.get("ts")), e["run_id"]) for e in events
              if e.get("type") == "run.start" and e.get("run_id")]
    unfinished = state.get("state") not in store.TERMINAL_STATES
    out = []
    for i, v in enumerate(visits):
        is_open = (unfinished and i == len(visits) - 1 and v.state == state.get("state")
                   and v.end == H._aware(end))
        # half-open: a run starting at a shared second belongs to the visit that begins then
        runs = [rid for at, rid in starts
                if at and v.start <= at and (at < v.end or (is_open and at == v.end))]
        out.append({"phase": v.phase, "state": v.state, "round": v.loop + 1,
                    "start": store.now_iso(v.start), "end": store.now_iso(v.end),
                    "open": is_open, "runs": runs})
    return out


def _decision(ev) -> dict | None:
    if ev.get("type") == "note":
        decision = ev.get("decision")
        if not isinstance(decision, dict):
            return None
        kind, text = decision.get("kind"), ev.get("text")
    else:                                                # human_decision
        kind = ev.get("kind")
        text = next((ev[k] for k in ("label", "text", "reason", "choice")
                     if ev.get(k) not in (None, "")), None)
        text = None if text is None else str(text)
    return {**_head(ev), "by": ev.get("by"), "kind": kind, "text": _text(text)}


def _commit(ev) -> dict:
    message = _text(ev.get("message"))
    lines = message.strip().splitlines() if message else []
    return {**_head(ev), "sha": ev.get("sha"), "subject": lines[0] if lines else None}


def facts(state, events, *, now, reviewers=()) -> dict:
    """The facts of the campaign with `state` and ledger `events`; an open visit ends at `now`.
    `reviewers` names further reviewer personas (project-declared ones)."""
    events = [e for e in events if isinstance(e, dict)]

    def of(*types):
        return [e for e in events if e.get("type") in types]

    return {
        "schema": SCHEMA,
        "rounds": _rounds(events, reviewers),
        "gates": [_gate(e) for e in of("gate")],
        "visits": _visits(state, events, now),
        "decisions": [d for e in of("note", "human_decision") if (d := _decision(e))],
        "parks": [{**_head(e), "by": e.get("by"), "reason": _text(e.get("reason")),
                   "detail": _text(e.get("detail")), "resume_to": e.get("resume_to")}
                  for e in of("park")],
        "resumes": [{**_head(e), "by": e.get("by"), "to": e.get("to"),
                     "note": _text(e.get("note")), "cap_usd": e.get("cap_usd"),
                     "loops_reset": e.get("loops_reset")} for e in of("resume")],
        "commits": [_commit(e) for e in of("commit")],
    }
