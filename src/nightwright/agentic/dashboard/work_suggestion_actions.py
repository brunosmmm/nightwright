"""SPEC-0870 §4: the writes of the suggested work rows, `POST /api/suggest/<key>/plan|apply`.

The body is `{"form": …}` plus `plan_token` on apply. The token binds the key, the form, the caller
and, for `add`, `close` and `cleanup`, what the plan showed. Not imported by any queue-side
module."""
from __future__ import annotations

import hashlib
import json
import time

from ... import specs as SP
from .. import suggest as S
from . import answers as ANS
from . import parked as PK
from . import roadmap_actions as RA
from . import work_suggestions as WS

FORMS = ("not_now", "never", "unhide", "add", "close", "cleanup")
BY = "human"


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


def _refused(reason) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": str(reason) or type(reason).__name__,
                             "status": "not_applied"})


def _add_plan(cfg, key: str) -> tuple[dict, dict]:
    """`(add plan, what the token binds)` for a suggested spec entry."""
    from .. import queue as Q
    entry = S.current_entry(cfg, key)
    if entry["kind"] != "spec" or entry["action"] != "work":
        raise ValueError(f"{key} is not a suggested spec to queue")
    plan_ = Q.plan_add(cfg, entry["spec_id"])
    sha = hashlib.sha256(SP.resolve_spec_path(cfg, entry["spec_id"]).read_bytes()).hexdigest()
    return plan_, {**{k: plan_.get(k) for k in RA.BOUND}, "sha": sha}


def _close_entry(cfg, key: str) -> dict:
    entry = S.current_entry(cfg, key)
    if entry["action"] != "close" or not entry["idea_id"]:
        raise ValueError(f"{key} is not a built entry with an idea to close")
    return entry


def _reason(entry: dict) -> str:
    """REF is the first spec in `built_by`, else its first commit, as the row says it."""
    built = entry["built_by"]
    return f"already built: {next((r for r in built if '-' in r), built[0])}"


def _check(cfg, key: str, form: str) -> tuple[object, dict, str, list[str]]:
    """`(what apply needs, what the token is bound to, summary, effects)`; writes nothing."""
    from .. import queue as Q
    if form == "add":
        got, bound = _add_plan(cfg, key)
        return got, bound, f"Add {key} to the queue", RA._add_effects(cfg, got, Q.slot_counts(cfg))
    if form == "close":
        got = _close_entry(cfg, key)
        reason = _reason(got)
        return (got, {"idea": got["idea_id"], "reason": reason}, f"Close {got['idea_id']}",
                [f"{got['idea_id']} is closed as dropped, {reason}."])
    if form == "cleanup":
        got = S.cleanup_group(cfg, key)
        members = got["check"]["members"]
        bound = {"path": got["path"],
                 "members": [[m["id"], m["verdict"], m["built_by"]] for m in members]}
        return (got, bound, f"File a clean-up for {got['path']}",
                [f"One idea is filed for {got['path']}.",
                 f"Its {len(members)} members that are wanted or built are closed; the unclear "
                 "ones stay.", "Nothing is queued."])
    say = {"not_now": "Hide for 14 days", "never": "Hide until its text changes",
           "unhide": "Show again"}[form]
    return None, {}, f"{say}: {key}", []


def _token_record(key: str, form: str, bound: dict) -> tuple[dict, str]:
    return ({"id": f"suggest:{key}", "created": "", "status": form,
             "answered_at": json.dumps(bound, sort_keys=True, default=str)},
            json.dumps({"form": form}))


def plan(cfg, key, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    form, _ = parse_request(body, apply=False)
    try:
        _, bound, summary, effects = _check(cfg, key, form)
    except (Exception, SystemExit) as e:        # noqa: BLE001 - a refusal with its reason
        raise _refused(e)
    record, canon = _token_record(key, form, bound)
    token, _exp = ANS.mint_token(csrf, identity, record, canon, now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def apply(cfg, key, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check again, then the token, then the write."""
    now = time.time() if now is None else now
    form, token = parse_request(body, apply=True)
    try:
        got, bound, _, _ = _check(cfg, key, form)
        record, canon = _token_record(key, form, bound)
        try:
            ANS.check_token(csrf, token, identity, record, canon, now)
        except ANS.Refusal as r:
            raise ANS.Refusal(409, {"error": "the confirmation does not fit this request or is "
                                             "too old: preview it again", "status": "changed",
                                    "reason": r.result}, result=r.result)
        out = _write(cfg, key, form, got)
    except ANS.Refusal:
        raise
    except (Exception, SystemExit) as e:        # noqa: BLE001 - a refusal with its reason
        raise _refused(e)
    WS.drop(cfg, key)
    return out


def _write(cfg, key: str, form: str, got) -> dict:
    if form in ("not_now", "never"):
        S.hide(cfg, key, by=BY, never=form == "never")
        return {"summary": "Hidden"}
    if form == "unhide":
        S.unhide(cfg, key)
        return {"summary": "Shown again"}
    if form == "add":
        return RA.add_apply(cfg, got, got["spec_id"])
    if form == "close":
        from ... import explore as EX
        EX.close_idea(cfg, got["idea_id"], "drop", reason=_reason(got))
        return {"summary": f"Closed {got['idea_id']}"}
    from .. import suggest_filing as SF
    done = SF.file_cleanup(cfg, key)
    return {"summary": f"Filed {done['idea_id']}", "idea_id": done["idea_id"],
            "closed": [{"id": i, "how": how} for i, how in done["closed"]],
            "left": [{"id": i, "error": error, "command": command}
                     for i, error, command in done["left"]]}
