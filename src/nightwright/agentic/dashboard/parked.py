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

from ... import worknames as WN
from .. import escalations as ESC
from .. import followups
from .. import mailbox as MB
from .. import steward_questions as SQ
from .. import store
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


def last_review_keys(st: dict, events) -> list[str]:
    """The `finding_key`s of the findings recorded in the REVIEWING visit of the newest
    `review_outcome`: what the last finished review found, whatever happened after it."""
    end = max((i for i, e in enumerate(events) if e.get("type") == "review_outcome"), default=None)
    if end is None:
        return []
    moves = [(i, e) for i, e in enumerate(events) if e.get("type") == "transition"]
    start = max((i for i, e in moves if i < end and e.get("to") == "REVIEWING"), default=0)
    stop = min((i for i, e in moves if i > end), default=len(events))
    keys = [followups.finding_key(st.get("spec_id"), str(e.get("title") or ""),
                                  [str(f) for f in e.get("files") or [] if f is not None])
            for e in events[start:stop]
            if e.get("type") == "finding" and e.get("severity") != "info"]
    return list(dict.fromkeys(keys))


def _human_hold(park: dict) -> bool:
    held = park.get("park_request")
    return bool(held) and (held.get("by") or "human") == "human"


def waits_on(park: dict, decision: dict | None, answered: bool = False) -> str:
    """Whose move it is. `queue`: it resumes by itself (`park.auto`). `you`: the park or its
    hold (SPEC-0631) is the human's, exactly when the home page lists it under "Needs you"
    (SPEC-0704). `steward`: the conductor's last `wait` says so. A `human_decision` park the
    human has `answered` is the conductor's."""
    from .. import queue as Q
    if _human_hold(park):
        return "you"
    if isinstance(park.get("auto"), dict) and park["auto"].get("rule"):
        return "queue"
    if Q.park_owner(park.get("reason")) == "human":
        return "conductor" if answered else "you"
    left = decision and decision["kind"] == "wait" and decision.get("waits_on") == "steward"
    return "steward" if left else "conductor"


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
            decision = {"kind": d.get("kind"), "waits_on": d.get("waits_on"), "by": e.get("author") or e.get("by"),
                        "at": e.get("ts"), "text": CP.clean(e.get("text"))}
    try:
        esc = ESC.open_for(cfg, cid)
    except (ValueError, OSError):
        esc = None
    rounds = [{k: e.get(k) for k in ("loop", "score", "pass_score", "major", "must_fix")}
              for e in events if e.get("type") == "review_outcome"]
    try:
        loop_max = H.loop_max(cfg, st)
    except Exception:                       # noqa: BLE001 - a broken profile hides one figure
        loop_max = None
    hold = Q.hold_line(st)
    answered = bool(Q.answered_park(cfg, st, parked_at))
    owner = ("human" if _human_hold(park) else "conductor" if answered
             else Q.park_owner(park.get("reason")))
    move = waits_on(park, decision, answered)
    # SPEC-0718: the same record `queue.park_view` reads; a human hold wins over both
    silent = None if _human_hold(park) else SQ.silent_record(cfg, cid, parked_at)
    applied = {}
    if silent and silent.get("status") == "open":
        owner, move, esc = "human", "you", silent
    elif silent:
        owner, move, applied = "conductor", "conductor", {"answered": silent["id"]}
    open_ = store.list_campaigns(cfg)
    rows = SQ.parks(cfg, open_)
    waits = SQ.waits_for(cfg, {**st, "id": cid}, owner, rows, SQ.deadlines(cfg, open_, rows),
                         answered=answered or applied.get("answered"))
    return {**({"hold": hold} if hold else {}), "parked_at": parked_at, **applied,
            "owner": owner, "waits_on": move, "decision": decision,
            "waits_for": waits, "waits_for_text": SQ.waits_text(waits),
            "resume_at": (park.get("auto") or {}).get("resume_at"),
            "question": {"id": esc["id"], "text": CP.clean(esc.get("question"))} if esc else None,
            "last_review": last_review_keys(st, events),
            "word": _word(cfg, cid, parked_at), "rounds": rounds,
            "loops": int((st.get("counters") or {}).get("loops", 0) or 0), "loop_max": loop_max,
            "estimated_usd": (st.get("cost") or {}).get("estimated_usd"),
            "resume_to": park.get("resume_to") or "IMPLEMENTING", "modes": modes_of(cid, st)}


# ---- requests -------------------------------------------------------------------------------

def _text(v, name, n, **kw) -> str:
    v = ANS._str(v, name, n, **kw)
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        raise ANS._bad(f"{name} is not valid text")
    return v.strip()


def _amount(v) -> float | None:
    if v is None:
        return None
    try:
        cap = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan
    except OverflowError:
        cap = math.nan
    if not math.isfinite(cap) or cap <= 0:
        raise ANS._bad("raise_cap must be a positive amount in USD")
    return cap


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
        f["note"] = None if note is None else \
            _text(note, "note", ANS.NOTE_MAX, empty_ok=True) or None
        f["raise_cap"] = _amount(body.get("raise_cap"))
    elif form == "abandon":
        f["keep_worktree"] = body.get("keep_worktree", False)
        if not isinstance(f["keep_worktree"], bool):
            raise ANS._bad("keep_worktree must be true or false")
    else:
        f["text"] = _text(body.get("text"), "text", ANS.TEXT_MAX)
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


def _brief(st: dict, target: str) -> str | None:
    """What a `loop_exhausted` park still asks for. The queue drops the implementer's brief at
    that park, so without this the next implementer run would not be told what to fix."""
    park = st.get("park") or {}
    if park.get("reason") != "loop_exhausted" or target != "IMPLEMENTING" \
            or (st.get("pending_brief") or {}).get("fix_brief") or not park.get("detail"):
        return None
    return f"What the campaign parked on, still to be fixed: {park['detail']}"


def _plan(cfg, cid, st, form, f) -> tuple[dict, str, list[str]]:
    from .. import queue as Q
    esc = ESC.open_for(cfg, cid)
    asked = [f"Withdraws the open question {esc['id']} without an answer: "
             f"{CP.clean(esc.get('question')).splitlines()[0]}"] if esc else []
    try:
        if form == "abandon":
            p = Q.plan_abandon(cfg, cid, keep_worktree=f["keep_worktree"], by=BY)
            fx = ["This cannot be undone from the dashboard.",
                  "The worktree and any uncommitted changes in it are deleted."
                  if p["remove_worktree"] else "The worktree stays on disk."]
            if p.get("branch"):
                fx.append(f"The branch {p['branch']} is kept.")
            return p, "Abandon this campaign", fx + asked
        cap_now = (st.get("cost") or {}).get("cap_usd")
        if f["raise_cap"] is not None and cap_now is not None and f["raise_cap"] <= float(cap_now):
            raise ANS._bad(f"the new cap must be above the current ${float(cap_now):.2f}")
        to = "REVIEWING" if f["mode"] == "review" else None
        brief = _brief(st, to or (st.get("park") or {}).get("resume_to") or "IMPLEMENTING")
        note = "\n\n".join(x for x in (brief, f["note"]) if x) or None
        p = Q.plan_resume(cfg, cid, to=to, note=note, raise_cap=f["raise_cap"],
                          reset_loops=f["mode"] == "fresh", by=BY)
        p["human_note"] = f["note"]     # SPEC-0795: without nightwright's `brief`
    except ValueError as e:
        raise ANS._bad(str(e))
    step = str(p["to"]).replace("_", " ").lower()
    fx = [f"Starts again at {step}."]
    if p["reset_loops"]:
        fx.append("The fix-loop count goes back to 0.")
    if p["raise_cap"] is not None:
        fx.append(f"The cost cap becomes ${p['raise_cap']:.2f}.")
    if brief:
        fx.append("The implementer is told what the campaign parked on.")
    if f["note"]:
        fx.append("Your note goes to the implementer." if p["to"] == "IMPLEMENTING" else
                  "Your note is kept for the next run that takes a fix brief.")
    spent = float((st.get("cost") or {}).get("total_usd") or 0)
    cap = p["raise_cap"] if p["raise_cap"] is not None else cap_now
    if cap is not None and spent >= float(cap):
        fx.append(f"It has spent ${spent:.2f} of a ${float(cap):.2f} cap, so expect it to stop "
                  "at the cap again.")
    if p["waits_for_slot"]:
        fx.append("All slots are busy, so it waits for the next free one.")
    fx += asked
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


def _mail(cfg, cid, text, kind) -> tuple[bool, str | None]:
    """`(delivered, error)`. The inbox line is written before the conductor is woken, so a
    failure after it is a delivered message nobody was woken for."""
    try:
        before = max((m["seq"] for m in MB.read_inbox(cfg, "conductor")), default=0)
        MB.send(cfg, to="conductor", frm=BY, text=text, kind=kind, campaign=cid)
        return True, None
    except Exception as e:                  # noqa: BLE001 - reported, never raised past a write
        try:
            there = any(m.get("from") == BY and m.get("text") == text
                        for m in MB.read_inbox(cfg, "conductor", after_seq=before))
        except Exception:                   # noqa: BLE001
            there = False
        return there, f"{type(e).__name__}: {e}"


def apply(cfg, cid, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: re-plan, then the CLI's write, then an `info` mail to the conductor."""
    from .. import queue as Q
    now = time.time() if now is None else now
    form, f, canon, token = parse_request(body, apply=True)
    _parked(cid, _read(cfg, cid))
    if form == "ask":
        sent, err = _mail(cfg, cid, f["text"], "request")
        if not sent:
            raise ANS.Refusal(500, {"error": f"the message was not sent: {err}"})
        return {"summary": "Sent to the conductor", **({"mail_error": err} if err else {})}
    with store.item_lock(cfg, cid):         # what the token vouches for is what is written
        st = _read(cfg, cid)
        _parked(cid, st)
        try:
            ANS.check_token(csrf, token, identity, _as_record(cid, st), canon, now)
        except ANS.Refusal as r:
            if r.result != "bad_plan_token":
                raise
            raise ANS.Refusal(409, {"error": "the campaign or this request changed since the "
                                             "preview: preview it again", "status": "changed",
                                    "reason": "bad_plan_token"}, result="bad_plan_token")
        p, _, _ = _plan(cfg, cid, st, form, f)
        try:
            after = (Q.apply_resume if form == "resume" else Q.apply_abandon)(cfg, p)
        except ValueError as e:
            raise ANS.Refusal(409, {"error": str(e), "status": "not_applied"})
        if form == "resume":                    # SPEC-0859: the human's own resume
            from .. import git_net
            git_net.human_resumed(cfg, cid)
    state = (after or {}).get("state")
    done = "Resumed" if form == "resume" else "Abandoned"
    detail = f" ({f['mode']}, to {p['to']})" if form == "resume" else ""
    _, err = _mail(cfg, cid, f"The human {done.lower()} {WN.campaign_ref(cfg, cid)} from the "
                             f"dashboard{detail}. "
                             "Already applied; nothing to do.", "info")
    out = {"summary": done, "state": state}
    if err:
        out["mail_error"] = err
    return out
