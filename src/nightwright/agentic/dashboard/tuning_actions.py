"""The home page's writes for setting advice (SPEC-0974): `POST /api/tuning/<id>/plan|apply`.

The forms are `apply`, `undo` and `dismiss`, confirmed with a plan token as the queue order's
actions are; the writes are `tuning_store`'s. Not imported by any queue-side module."""
from __future__ import annotations

import json
import time

from .. import tuning as T
from .. import tuning_store as TS
from . import answers as ANS
from . import parked as PK

FORMS = ("apply", "undo", "dismiss")


def parse_request(body, *, apply: bool) -> tuple[str, str | None]:
    """`(form, plan_token)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    form = body.get("form")
    if form not in FORMS:
        raise ANS._bad(f"form must be one of {', '.join(FORMS)}")
    extra = sorted(set(body) - {"form"} - ({"plan_token"} if apply else set()))
    if extra:
        raise ANS._bad(f"fields not allowed with form {form}: {', '.join(extra)}")
    token = body.get("plan_token")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return form, token


def _refused(reason: str) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": reason, "status": "not_applied"})


def _bound(cfg, rid: str, form: str) -> tuple[dict, dict, str]:
    """The record, and what the token is bound to: the record, the form and its values."""
    try:
        rec = TS.check_action(cfg, rid, form)
    except TS.Refused as e:
        raise _refused(str(e))
    bound = {"id": rid, "created": rec["created_at"], "status": form, "answered_at": ""}
    return rec, bound, json.dumps([form, rec["from"], rec["to"]])


def plan(cfg, target, body, identity, csrf, now: float | None = None) -> dict:
    """What would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    form, _ = parse_request(body, apply=False)
    rec, bound, canon = _bound(cfg, target, form)
    token, _exp = ANS.mint_token(csrf, identity, bound, canon, now)
    return {"summary": f"{form.capitalize()}: {T.recommendation_text(rec)}",
            "effects": [], "plan_token": token}


def apply(cfg, target, body, identity, csrf, now: float | None = None) -> dict:
    """Check the token, then the write."""
    now = time.time() if now is None else now
    form, token = parse_request(body, apply=True)
    _rec, bound, canon = _bound(cfg, target, form)
    try:
        ANS.check_token(csrf, token, identity, bound, canon, now)
    except ANS.Refusal as r:
        raise ANS.Refusal(r.status, {"error": "the confirmation does not fit this request or is "
                                              "too old: try again",
                                     "reason": r.result}, result=r.result)
    try:
        getattr(TS, form)(cfg, target, PK.BY)
    except TS.Refused as e:
        raise _refused(str(e))
    done = {"apply": "Applied", "undo": "Undone", "dismiss": "Dismissed"}[form]
    return {"summary": f"{done} {target}"}
