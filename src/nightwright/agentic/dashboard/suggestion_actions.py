"""The home page's two answers to a queue order suggestion (SPEC-0799):
`POST /api/order/<result id>/plan|apply`, and the form `undo` for a change the automatic mode made
(SPEC-0809: `nw queue order undo <id>`).

The form `apply` is `nw queue order apply <id> --yes` and the form `dismiss` is `... dismiss <id>`
(`ordering_store`, `by="human"`), confirmed with a plan token as SPEC-0429's answers are. An
applied one sends the conductor an `info` mail. Not imported by any queue-side module."""
from __future__ import annotations

import json
import logging
import time

from .. import ordering_store as OS
from . import answers as ANS
from . import parked as PK

log = logging.getLogger(__name__)

FORMS = ("apply", "dismiss", "undo")


def parse_request(body, *, apply: bool) -> tuple[str, str | None]:
    """`(form, plan_token)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    form = body.get("form")
    if form not in FORMS:
        raise ANS._bad("form must be one of " + ", ".join(FORMS))
    extra = sorted(set(body) - {"form"} - ({"plan_token"} if apply else set()))
    if extra:
        raise ANS._bad(f"fields not allowed with form {form}: {', '.join(extra)}")
    token = body.get("plan_token")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return form, token


def _refused(reason: str) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": reason, "status": "not_applied"})


def _load(cfg) -> dict:
    try:
        return OS.load(cfg)
    except OS.RecordError as e:
        raise _refused(str(e))


def _bound(rid: str, form: str) -> tuple[dict, str]:
    """What the token is bound to: the result id, a fingerprint of the deciding facts, and the
    form."""
    return ({"id": f"order:{rid}", "created": "", "status": form, "answered_at": ""},
            json.dumps({"form": form}))


def _item(items: list[dict], wanted: tuple) -> dict:
    """The one item, when it came out as `wanted`; else a 409 with its reason."""
    item = items[0]
    if item["status"] not in wanted:
        raise _refused(item.get("reason") or item["status"])
    return item


def _refresh_after_refusal(cfg) -> None:
    """So that a result or change that is gone leaves the page."""
    try:
        OS.refresh(cfg, wait=False)
    except Exception as e:                      # noqa: BLE001 - the refusal is the answer
        log.warning("order record not refreshed: %s: %s", type(e).__name__, e)


def plan(cfg, rid, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Edits no campaign."""
    now = time.time() if now is None else now
    form, _ = parse_request(body, apply=False)
    entry = _load(cfg)["entries"].get(rid)
    if form == "dismiss":
        if entry is None or entry["status"] != "open":
            raise _refused(f"it is {entry['status']}" if entry else "unknown id")
        summary = f"Dismiss the suggestion for {entry['result'].get('target')}"
        effects = ["No campaign is changed."]
    elif form == "undo":
        try:
            change = OS.check_undo(cfg, rid)
        except ValueError as e:
            _refresh_after_refusal(cfg)
            raise _refused(str(e))
        summary = f"Undo the change to {change['campaign']}"
        effects = [change["reason"]]
    else:
        try:
            item = _item(OS.apply(cfg, [rid], write=False)["items"], ("would apply",))
        except ANS.Refusal:
            _refresh_after_refusal(cfg)
            raise
        summary = f"Apply the suggestion for {item['target']}"
        effects = [entry["result"]["reason"]] if entry else []
    record, canon = _bound(rid, form)
    token, _exp = ANS.mint_token(csrf, identity, record, canon, now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def _changed(result: dict) -> str:
    ((kind, args),) = result["edit"].items()
    cid = args["campaign"]
    if kind == "add_wait":
        return f"{cid} now waits for {args['ref']}"
    if kind == "drop_wait":
        also = f" and waits for {', '.join(args['add'])} instead" if args["add"] else ""
        return f"{cid} no longer waits for {args['ref']}{also}"
    return f"{cid} now has priority {args['priority']}"


def apply(cfg, rid, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check the token, then the write."""
    now = time.time() if now is None else now
    form, token = parse_request(body, apply=True)
    _load(cfg)
    record, canon = _bound(rid, form)
    try:
        ANS.check_token(csrf, token, identity, record, canon, now)
    except ANS.Refusal as r:
        raise ANS.Refusal(r.status, {"error": "the confirmation does not fit this request or is "
                                              "too old: try again",
                                     "reason": r.result}, result=r.result)
    try:
        if form == "dismiss":
            _item(OS.dismiss(cfg, [rid], by=PK.BY), ("dismissed", "already dismissed"))
            return {"summary": "Suggestion dismissed"}
        if form == "undo":
            item = _item(OS.undo(cfg, [rid], by=PK.BY)["items"], ("undone",))
            return _mailed(cfg, rid, item["target"], f"Undone: {item['target']}",
                           f"The human undid order change {rid} from the dashboard. Already "
                           "undone; nothing to do.")
        item = _item(OS.apply(cfg, [rid], write=True, by=PK.BY)["items"], ("applied",))
    except OS.RecordError as e:
        raise _refused(str(e))
    done = _changed(_load(cfg)["entries"][rid]["result"])
    return _mailed(cfg, rid, item["target"], f"Applied: {done}",
                   f"The human applied order suggestion {rid} from the dashboard: {done}. "
                   "Already applied; nothing to do.")


def _mailed(cfg, rid, cid, summary: str, mail: str) -> dict:
    """The answer of a write, after the conductor's `info` mail."""
    _, err = PK._mail(cfg, cid, mail, "info")
    return {"summary": summary, "campaign": cid, **({"mail_error": err} if err else {})}
