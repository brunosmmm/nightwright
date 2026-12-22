"""A parked campaign on the dashboard (SPEC-0629): the drilldown's `handover` block, and
`POST /api/campaigns/<cid>/plan|apply`.

Resume and abandon are the CLI's own writes (`queue.plan_resume` / `apply_resume`, `plan_abandon` /
`apply_abandon`, `by="human"`), confirmed with a plan token as SPEC-0429's answers are. `ask` mails
the conductor and changes no campaign. Not imported by any queue-side module."""
from __future__ import annotations

import datetime as dt
import json
import math
import time

from .. import mailbox as MB
from . import answers as ANS
from . import campaign as CP

FIELDS = {"resume": ("mode", "note", "raise_cap"), "abandon": ("keep_worktree",), "ask": ("text",)}
MODES = ("continue", "review", "fresh")
BY = "human"


# ---- the handover block ---------------------------------------------------------------------

def _when(ts):
    try:
        return dt.datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


def _since(ts, start) -> bool:
    a, b = _when(ts), _when(start)
    try:
        return bool(a and b and a >= b)
    except TypeError:                       # one naive, one aware
        return False


def _word(cfg, cid, parked_at) -> dict | None:
    """The newest steward answer to the conductor about this campaign since it parked."""
    for m in reversed(MB.read_inbox(cfg, "conductor")):
        if m.get("campaign") == cid and m.get("kind") == "answer" \
                and str(m.get("from") or "").startswith("steward:") \
                and _since(m.get("ts"), parked_at):
            return {"from": m["from"], "at": m.get("ts"), "text": CP.clean(m.get("text"))}
    return None


def modes_of(cid, st: dict) -> list[str]:
    """The resume modes the queue would accept for this park."""
    from .. import queue as Q
    park = st.get("park") or {}
    out = ["continue"]
    if st.get("kind") != "merge" and park.get("resume_to") != "REVIEWING" and st.get("last_review"):
        try:
            Q.reject_resume_target(cid, park.get("reason"), "REVIEWING")
            out.append("review")
        except ValueError:
            pass
    if int((st.get("counters") or {}).get("loops", 0) or 0) > 0:
        out.append("fresh")
    return out


def handover(cfg, cid, st: dict, events) -> dict | None:
    from .. import history as H
    from .. import queue as Q
    if st.get("state") != "PARKED":
        return None
    park = st.get("park") or {}
    at = max((i for i, e in enumerate(events)
              if e.get("type") == "transition" and e.get("to") == "PARKED"), default=None)
    parked_at = events[at].get("ts") if at is not None else park.get("since")
    decision = None
    for e in events[at + 1:] if at is not None else ():
        d = e.get("decision")
        if isinstance(d, dict):
            decision = {"kind": d.get("kind"), "by": e.get("author") or e.get("by"),
                        "at": e.get("ts"), "text": CP.clean(e.get("text"))}
    owner = Q.park_owner(park.get("reason"))
    waits = "you" if owner == "human" or (decision or {}).get("kind") == "wait" else "conductor"
    rounds = [{k: e.get(k) for k in ("loop", "score", "pass_score", "major", "must_fix")}
              for e in events if e.get("type") == "review_outcome"]
    try:
        loop_max = H.loop_max(cfg, st)
    except Exception:                       # noqa: BLE001 - a broken profile hides one figure
        loop_max = None
    return {"parked_at": parked_at, "owner": owner, "waits_on": waits, "decision": decision,
            "word": _word(cfg, cid, parked_at), "rounds": rounds,
            "loops": int((st.get("counters") or {}).get("loops", 0) or 0), "loop_max": loop_max,
            "estimated_usd": (st.get("cost") or {}).get("estimated_usd"),
            "resume_to": park.get("resume_to") or "IMPLEMENTING", "modes": modes_of(cid, st)}


# ---- requests -------------------------------------------------------------------------------

def parse_request(body, *, apply: bool) -> tuple[str, dict, str, str | None]:
    """`(form, fields, canonical request, plan_token)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    form = body.get("form")
    if not isinstance(form, str) or form not in FIELDS:
        raise ANS._bad("form must be one of resume, abandon, ask")
    if form == "ask" and not apply:
        raise ANS._bad("a question has no plan: apply it")
    token_ok = apply and form != "ask"
    extra = sorted(set(body) - {"form", *FIELDS[form]} - ({"plan_token"} if token_ok else set()))
    if extra:
        raise ANS._bad(f"fields not allowed with form {form}: {', '.join(extra)}")
    f: dict = {}
    if form == "resume":
        f["mode"] = body.get("mode")
        if f["mode"] not in MODES:
            raise ANS._bad("mode must be one of " + ", ".join(MODES))
        note = body.get("note")
        note = "" if note is None else ANS._str(note, "note", ANS.NOTE_MAX, empty_ok=True)
        f["note"] = note.strip() or None
        cap = body.get("raise_cap")
        if cap is not None and (isinstance(cap, bool) or not isinstance(cap, (int, float))
                                or not math.isfinite(cap) or cap <= 0):
            raise ANS._bad("raise_cap must be a positive amount in USD")
        f["raise_cap"] = None if cap is None else float(cap)
    elif form == "abandon":
        f["keep_worktree"] = body.get("keep_worktree", False)
        if not isinstance(f["keep_worktree"], bool):
            raise ANS._bad("keep_worktree must be true or false")
    else:
        f["text"] = ANS._str(body.get("text"), "text", ANS.TEXT_MAX).strip()
    token = body.get("plan_token")
    if token_ok and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    canon = json.dumps({"form": form, **f}, sort_keys=True, separators=(",", ":"))
    return form, f, canon, token


def _read(cfg, cid) -> dict:
    st = CP.read_state(cfg, cid)
    if st is None:
        raise ANS.Refusal(404, {"error": "no such campaign"})
    return st


def _parked(cid, st) -> None:
    if st.get("state") != "PARKED":
        raise ANS.Refusal(409, {"error": f"{cid} is {st.get('state')} now, not parked",
                                "status": "not_parked", "campaign_state": st.get("state")})


def _as_record(cid, st) -> dict:
    """What the plan token is bound to, in the shape `answers.mint_token` signs."""
    return {"id": f"campaign:{cid}", "created": st.get("updated_at"), "status": st.get("state"),
            "answered_at": json.dumps(st.get("park"), sort_keys=True)}


def _plan(cfg, cid, st, form, f) -> tuple[dict, str, list[str]]:
    from .. import queue as Q
    try:
        if form == "abandon":
            p = Q.plan_abandon(cfg, cid, keep_worktree=f["keep_worktree"], by=BY)
            fx = ["This cannot be undone from the dashboard.",
                  "The worktree and any uncommitted changes in it are deleted."
                  if p["remove_worktree"] else "The worktree stays on disk."]
            if p.get("branch"):
                fx.append(f"The branch {p['branch']} is kept.")
            return p, "Abandon this campaign", fx
        cap_now = (st.get("cost") or {}).get("cap_usd")
        if f["raise_cap"] is not None and cap_now is not None and f["raise_cap"] <= float(cap_now):
            raise ANS._bad(f"the new cap must be above the current ${float(cap_now):.2f}")
        p = Q.plan_resume(cfg, cid, to="REVIEWING" if f["mode"] == "review" else None,
                          note=f["note"], raise_cap=f["raise_cap"],
                          reset_loops=f["mode"] == "fresh", by=BY)
    except ValueError as e:
        raise ANS._bad(str(e))
    step = str(p["to"]).replace("_", " ").lower()
    fx = [f"Starts again at {step}."]
    if p["reset_loops"]:
        fx.append("The fix-loop count goes back to 0.")
    if p["raise_cap"] is not None:
        fx.append(f"The cost cap becomes ${p['raise_cap']:.2f}.")
    if p["note"]:
        fx.append("Your note goes to the next implementer run.")
    if p["waits_for_slot"]:
        fx.append("All slots are busy, so it waits for the next free one.")
    return p, "Resume this campaign", fx


def plan(cfg, cid, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    form, f, canon, _ = parse_request(body, apply=False)
    st = _read(cfg, cid)
    _parked(cid, st)
    _, summary, effects = _plan(cfg, cid, st, form, f)
    token, _exp = ANS.mint_token(csrf, identity, _as_record(cid, st), canon, now)
    return {"summary": summary, "effects": effects, "plan_token": token}


def _mail(cfg, cid, text, kind) -> str | None:
    try:
        MB.send(cfg, to="conductor", frm=BY, text=text, kind=kind, campaign=cid)
    except (ValueError, OSError) as e:
        return str(e)
    return None


def apply(cfg, cid, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: re-plan, then the CLI's write, then an `info` mail to the conductor."""
    from .. import queue as Q
    now = time.time() if now is None else now
    form, f, canon, token = parse_request(body, apply=True)
    st = _read(cfg, cid)
    if form == "ask":
        err = _mail(cfg, cid, f["text"], "request")
        if err:
            raise ANS.Refusal(500, {"error": f"the message was not sent: {err}"})
        return {"summary": "Sent to the conductor"}
    _parked(cid, st)
    try:
        ANS.check_token(csrf, token, identity, _as_record(cid, st), canon, now)
    except ANS.Refusal as r:
        if r.result == "bad_plan_token":
            r.body["error"] = "the campaign or this request changed since the preview: check it again"
        raise
    p, _, _ = _plan(cfg, cid, st, form, f)
    try:
        after = (Q.apply_resume if form == "resume" else Q.apply_abandon)(cfg, p)
    except ValueError as e:                 # it moved between the check and the write
        raise ANS.Refusal(409, {"error": str(e), "status": "not_parked"})
    state = (after or {}).get("state")
    done = "Resumed" if form == "resume" else "Abandoned"
    detail = f" ({f['mode']}, to {p['to']})" if form == "resume" else ""
    err = _mail(cfg, cid, f"The human {done.lower()} {cid} from the dashboard{detail}. "
                          "Already applied; nothing to do.", "info")
    out = {"summary": done, "state": state}
    if err:
        out["mail_error"] = err
    return out
