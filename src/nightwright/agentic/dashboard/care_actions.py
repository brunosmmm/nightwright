"""Undo, Close and Keep open from the Ideas page (SPEC-0894), and Accept and Reject of a
proposal (SPEC-0898): `POST /api/care/<IDEA-n>/plan|apply`.

Undo and Keep open are `idea_care`'s own (`nw idea care undo|keep`), Accept and Reject
`idea_sort`'s (`nw idea care accept|reject`), Close the idea close, as a person's: confirmed with a
plan token, as `idea_actions` is. Not imported by any queue-side module."""
from __future__ import annotations

import hashlib
import json
import time

from ... import explore as EX
from ... import org_write as OW
from .. import idea_care as IC
from .. import idea_sort as IS
from .. import store
from . import answers as ANS
from . import idea_actions as IA

PROPOSAL_FORMS = tuple(f"{verb}-{kind}" for verb in ("accept", "reject") for kind in IS.KINDS)
FORMS = ("undo", "close", "keep", *PROPOSAL_FORMS)
DECIDED_BY = "a person on the Ideas page"


def parse_request(body, *, apply: bool) -> tuple[str, str | None]:
    """`(form, plan token or None on a plan)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    extra = sorted(set(body) - ({"form", "plan_token"} if apply else {"form"}))
    if extra:
        raise ANS._bad(f"fields not allowed: {', '.join(extra)}")
    form, token = body.get("form"), body.get("plan_token")
    if form not in FORMS:
        raise ANS._bad(f"form must be one of {', '.join(FORMS)}")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return form, token


def _reason(entry) -> str:
    return (f"Closed from the Ideas page on nw's question: {IC.ask_class(entry['class'])}. "
            f"{entry['evidence']}")


def _proposal_effect(verb, kind, entry) -> str:
    value = entry["value"]
    if verb == "reject":
        what = "pair" if kind == "duplicate" else "value"
        return f"The idea is not changed otherwise; nw does not propose this {what} again."
    if kind == "project":
        return f"The idea's project is set to {value}."
    if kind == "epic":
        return f"The idea's epic is set to {value}; the epic's spec is not changed."
    return (f"The idea is dropped as a duplicate of {value} ({entry['value_title']}); "
            "Undo on this page reopens it.")


def _plan(cfg, iid, form) -> tuple[dict, dict, str, list[str]]:
    """`(closed, asked or proposal entry, what the token is bound to, summary, effects)`, or a
    409. Writes nothing."""
    verb, _, kind = form.partition("-")          # `kind` only for a proposal
    try:
        if kind:
            entry = next((p for p in IC.view(cfg)["proposals"]
                          if (p["idea"], p["kind"]) == (iid, kind)), None)
        else:
            listed = IC.view(cfg, proposals=False)["closed" if form == "undo" else "asks"]
            entry = next((e for e in listed if e["idea"] == iid), None)
        if entry is None:
            raise IA._refused(f"{iid} has no standing {kind} proposal" if kind
                              else f"{iid} is not on the list of ideas nw closed" if form == "undo"
                              else f"nw asks nothing about {iid}")
        task = IC._find(cfg, iid)               # a write goes by id
        if task is None:
            raise IA._refused(f"{iid}: no single idea with this id")
        summary = EX.idea_summary_text(cfg, task)
    except (ValueError, OSError, SystemExit) as e:
        raise IA._refused(str(e))
    spec = (task.properties.get("SPEC") or "").strip()
    if kind:
        head = f"{verb.title()} the {kind} {entry['value']} for {iid}: {task.heading}"
        effects = [_proposal_effect(verb, kind, entry)]
    elif form == "undo":
        previous = entry["previous_state"]
        if previous not in IC._active(cfg):
            previous = "EXPORTED" if previous == "EXPORTED" else "IDEA"
        head = f"Undo nw's close of {iid}: {task.heading}"
        effects = [f"The idea is reopened as {previous}.", "nw does not close it again.",
                   "Its log records that a person undid the close."]
    elif form == "keep":
        head = f"Keep {iid} open: {task.heading}"
        effects = ["The idea stays open, and nw does not close it.",
                   "nw's question about it is removed.", "Its log records that it is kept."]
    else:
        if store.list_campaigns(cfg, idea_id=iid) or (
                spec and store.list_campaigns(cfg, spec_id=spec)):
            raise IA._refused(f"{iid} has a live campaign: close it when that has finished")
        head = f"Close {iid}: {task.heading}"
        effects = ["The idea is dropped.", f"Close reason: {_reason(entry)}",
                   *([f"It has {spec}, which is not changed."] if spec else [])]
    sha = hashlib.sha256(json.dumps([task.state, task.heading, summary, entry],
                                    sort_keys=True, default=str).encode("utf-8")).hexdigest()
    record = {"id": f"care:{iid}:{form}", "created": sha, "status": form, "answered_at": spec}
    return entry, record, head, effects


def plan(cfg, idea_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    form, _ = parse_request(body, apply=False)
    _, record, summary, effects = _plan(cfg, idea_id, form)
    token, _exp = ANS.mint_token(csrf, identity, record, "{}", now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def apply(cfg, idea_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check again, then the token, then the write, under one org lock."""
    now = time.time() if now is None else now
    form, token = parse_request(body, apply=True)
    with OW.org_write_lock(cfg):
        entry, record, *_ = _plan(cfg, idea_id, form)
        try:
            ANS.check_token(csrf, token, identity, record, "{}", now)
        except ANS.Refusal as r:
            if r.result != "bad_plan_token":
                raise
            raise ANS.Refusal(409, {"error": "the idea or the plan changed since the preview: "
                                             "preview it again", "status": "changed",
                                    "reason": "bad_plan_token"}, result="bad_plan_token")
        try:
            verb, _, kind = form.partition("-")
            if kind:
                act = IS.accept if verb == "accept" else IS.reject
                done = act(cfg, idea_id, kind, decided_by=DECIDED_BY, env={})
                return {"summary": f"{idea_id}: {'' if verb == 'accept' else 'rejected '}{done}"}
            if form == "undo":
                state = IC.undo(cfg, idea_id, decided_by=DECIDED_BY, env={})
                return {"summary": f"{idea_id} is reopened as {state}"}
            if form == "keep":
                IC.keep(cfg, idea_id, decided_by=DECIDED_BY, env={})
                return {"summary": f"{idea_id} is kept open"}
            EX.close_idea(cfg, idea_id, "drop", reason=_reason(entry))
            return {"summary": f"{idea_id} is closed"}
        except (ValueError, SystemExit) as e:
            raise IA._refused(str(e))
