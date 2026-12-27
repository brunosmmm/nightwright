"""Queueing an idea from the dashboard (SPEC-0712): `POST /api/ideas/<IDEA-n>/plan|apply`.

The write is `nw queue add IDEA-n`'s own (`queue.plan_add_idea` / `apply_add_idea`, `by="human"`),
then an `info` mail to the conductor, confirmed with a plan token as SPEC-0637's add is. It needs
nothing from the roadmap: no page state and no built document. Not imported by any queue-side
module."""
from __future__ import annotations

import hashlib
import json
import time

from ... import explore as EX
from ... import idea_link as IL
from ... import identity as ID
from . import answers as ANS
from . import parked as PK

BOUND = ("project", "profile", "profile_sha256", "priority", "cap_usd", "loop_max", "base")


def parse_request(body, *, apply: bool) -> str | None:
    """The plan token (None on a plan), or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    extra = sorted(set(body) - ({"plan_token"} if apply else set()))
    if extra:
        raise ANS._bad(f"fields not allowed: {', '.join(extra)}")
    token = body.get("plan_token")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return token


def _refused(reason: str) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": reason, "status": "not_applied"})


def plan_lines(p) -> list[str]:
    """The effect lines of an add plan that a spec and an idea share."""
    cap, loops = p.get("cap_usd"), p.get("loop_max")
    return [f"Profile {p['profile']}, priority {p['priority']}.",
            "No cost cap." if cap is None else f"Cost cap ${float(cap):.2f}.",
            "No fix-loop limit." if loops is None else f"Fix-loop limit {loops}.",
            f"Base branch {p['base']}."]


def slot_line(cfg) -> str:
    from .. import queue as Q
    return ("All slots are busy, so it waits for a free one."
            if Q._active_count(cfg) >= Q.slots_for(cfg) else "A slot is free.")


def _check(cfg, idea_id) -> dict:
    """The add plan, or a 409 that says why the idea cannot be queued now."""
    from .. import queue as Q
    try:
        p = Q.plan_add_idea(cfg, idea_id)
    except (Exception, SystemExit) as e:
        raise _refused(str(e))
    idx = ID.Index(cfg)                     # a spec may claim the idea with no `:SPEC:` on it
    carriers = idx.ideas.get(ID._canon(idea_id))
    keys = idx.specs_of(ID._newest(carriers)) if carriers else []
    if epic := next((k for k in keys if idx._is_epic(k)), None):
        raise _refused(f"{idea_id} is the idea of epic {epic[1]}: its parts are queued, "
                       "not the epic")
    if keys:
        raise _refused(f"{idea_id} already has {keys[0][1]}")
    return p


def _idea(cfg, idea_id) -> tuple[str, str, str]:
    """`(title, state, Summary)`, the Summary being the one the campaign would get."""
    from .. import queue as Q
    try:
        task = Q._idea_task(cfg, idea_id)
        if task is None:
            raise ValueError(f"unknown idea {idea_id}")
        agreed = IL.load_agreed_request(cfg, task)
        summary = agreed.summary if agreed else EX.idea_show_payload(cfg, task)["summary"]
    except (ValueError, OSError, SystemExit) as e:
        raise _refused(str(e))
    return task.heading, task.state or "", str(summary or "")


def _effects(cfg, p, summary) -> list[str]:
    from .. import queue as Q
    at = {"project": p["project"], "repo": {"root": p["repo_root"]}}
    waits = [line for e, line in zip(p.get("after") or [], p.get("after_status") or [])
             if not Q.after_met(cfg, at, e)[0]]
    return [f"The queue writes the spec first: a campaign for {p['idea_id']} is created and "
            "opens into spec writing.",
            f"Project {p['project']}.",
            *plan_lines(p),
            *([*waits, "It is queued now and waits."] if waits else ["It waits for nothing."]),
            slot_line(cfg),
            *([] if summary.strip() else
              ["This idea has no Summary: the spec writer has only the title."])]


def _plan(cfg, idea_id) -> tuple[dict, dict, str, list[str]]:
    """`(add plan, what the token is bound to, summary, effects)`. Writes nothing."""
    p = _check(cfg, idea_id)
    title, state, summary = _idea(cfg, idea_id)
    sha = hashlib.sha256(json.dumps([title, state, summary]).encode("utf-8")).hexdigest()
    bound = {**{k: p.get(k) for k in BOUND},        # not the new campaign id
             "after": [e["ref"] for e in p.get("after") or []]}
    record = {"id": f"idea:{idea_id}", "created": sha, "status": "add",
              "answered_at": json.dumps(bound, sort_keys=True, default=str)}
    return p, record, f"Add {idea_id} to the queue: {title}", _effects(cfg, p, summary)


def plan(cfg, idea_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    parse_request(body, apply=False)
    _, record, summary, effects = _plan(cfg, idea_id)
    token, _exp = ANS.mint_token(csrf, identity, record, "{}", now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def apply(cfg, idea_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check again, then the token, then the write."""
    from .. import queue as Q
    now = time.time() if now is None else now
    token = parse_request(body, apply=True)
    p, record, _, _ = _plan(cfg, idea_id)
    try:
        ANS.check_token(csrf, token, identity, record, "{}", now)
    except ANS.Refusal as r:
        if r.result != "bad_plan_token":
            raise
        raise ANS.Refusal(409, {"error": "the idea or the plan changed since the preview: "
                                         "preview it again", "status": "changed",
                                "reason": "bad_plan_token"}, result="bad_plan_token")
    try:
        state = Q.apply_add_idea(cfg, p, by=PK.BY)
    except ValueError as e:                     # the guard under `add_lock`: a second campaign
        raise _refused(str(e))
    cid = state["id"]
    _, err = PK._mail(cfg, cid, f"The human added {idea_id} to the queue from the dashboard as "
                                f"{cid}. Already applied; nothing to do.", "info")
    return {"summary": f"Added to queue as {cid}", "campaign": cid,
            **({"mail_error": err} if err else {})}
