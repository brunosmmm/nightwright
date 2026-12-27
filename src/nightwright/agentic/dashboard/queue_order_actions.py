"""The home page's writes to the queue order (SPEC-0802): `POST /api/queue-order/plan|apply`.

The forms are `move` (`campaign`, `before`), `undo` and `undo_all` (`order_hand`), confirmed with
a plan token as SPEC-0429's answers are. Not imported by any queue-side module."""
from __future__ import annotations

import json
import time

from .. import order_hand as OH
from . import answers as ANS
from . import parked as PK

FORMS = ("move", "undo", "undo_all")


def parse_request(body, *, apply: bool) -> tuple[dict, str | None]:
    """`(the form and its arguments, plan_token)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    form = body.get("form")
    if form not in FORMS:
        raise ANS._bad(f"form must be one of {', '.join(FORMS)}")
    args = ("campaign", "before") if form == "move" else ()
    extra = sorted(set(body) - {"form", *args} - ({"plan_token"} if apply else set()))
    if extra:
        raise ANS._bad(f"fields not allowed with form {form}: {', '.join(extra)}")
    if form == "move":
        if not isinstance(body.get("campaign"), str) or "before" not in body \
                or not isinstance(body["before"], (str, type(None))):
            raise ANS._bad("a move needs campaign and before (a campaign or null)")
        if body["before"] == body["campaign"]:
            raise ANS._bad("before must be another campaign")
    token = body.get("plan_token")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return {"form": form, **{k: body[k] for k in args}}, token


def _refused(reason: str) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": reason, "status": "not_applied"})


def _bound(cfg, req: dict) -> tuple[dict, str]:
    """What the token is bound to: the form, its arguments and, for an undo, the newest move."""
    if req["form"] != "move":
        req = {**req, "newest": OH.newest_move(cfg)}
    return ({"id": "queue-order", "created": "", "status": req["form"], "answered_at": ""},
            json.dumps(req, sort_keys=True))


def plan(cfg, _target, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    req, _ = parse_request(body, apply=False)
    try:
        if req["form"] == "move":
            got = OH.move(cfg, req["campaign"], req["before"], by=PK.BY, write=False)
            summary = f"Move {req['campaign']} from {got['from']} to {got['to']}"
            effects = ["The queue is admitted in the new order."]
        else:
            summary = ("Undo all your moves" if req["form"] == "undo_all"
                       else "Undo your last move")
            effects = ["The queue goes back to the order it had before."]
        record, canon = _bound(cfg, req)
    except OH.Refused as e:
        raise _refused(str(e))
    token, _exp = ANS.mint_token(csrf, identity, record, canon, now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def apply(cfg, _target, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check the token, then the write."""
    now = time.time() if now is None else now
    req, token = parse_request(body, apply=True)
    try:
        record, canon = _bound(cfg, req)
        try:
            ANS.check_token(csrf, token, identity, record, canon, now)
        except ANS.Refusal as r:
            raise ANS.Refusal(r.status, {"error": "the confirmation does not fit this request or "
                                                  "is too old: try again",
                                         "reason": r.result}, result=r.result)
        if req["form"] == "move":
            got = OH.move(cfg, req["campaign"], req["before"], by=PK.BY)
            return {"summary": f"Moved {req['campaign']} from {got['from']} to {got['to']}"}
        n = OH.undo(cfg, all_=req["form"] == "undo_all")
    except OH.Refused as e:
        raise _refused(str(e))
    return {"summary": f"Undid {n} move{'' if n == 1 else 's'}"}
