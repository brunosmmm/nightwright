"""The roadmap page's two actions (SPEC-0637): `POST /api/roadmap/<SPEC-NNNN>/plan|apply`.

`add` is `nw queue add`'s own write (`queue.plan_add` / `apply_add`, `by="human"`), then an `info`
mail to the conductor. `close` mails the conductor a `request` and changes nothing else. Both are
confirmed with a plan token as SPEC-0429's answers are. Which rows allow what is
`roadmap_view.action_blocker`'s. An add reads only the row asked about (SPEC-0735). Not imported
by any queue-side module."""
from __future__ import annotations

import hashlib
import json
import time
from contextlib import nullcontext

from ... import specs as SP
from .. import roadmap_view as RV
from .. import store
from . import answers as ANS
from . import dashboard_dir
from . import idea_actions as IA
from . import parked as PK

FORMS = ("add", "close")
BOUND = ("profile", "priority", "cap_usd", "loop_max", "base", "review", "split")


def parse_request(body, *, apply: bool) -> tuple[str, str | None]:
    """`(form, plan_token)`, or a 400 `Refusal`."""
    if not isinstance(body, dict):
        raise ANS._bad("the body must be a JSON object")
    form = body.get("form")
    if form not in FORMS:
        raise ANS._bad("form must be one of add, close")
    extra = sorted(set(body) - {"form"} - ({"plan_token"} if apply else set()))
    if extra:
        raise ANS._bad(f"fields not allowed with form {form}: {', '.join(extra)}")
    token = body.get("plan_token")
    if apply and not isinstance(token, str):
        raise ANS._bad("plan_token is required: plan the action first, then confirm it")
    return form, token


def _refused(reason: str) -> ANS.Refusal:
    return ANS.Refusal(409, {"error": reason, "status": "not_applied"})


def _row(cfg, spec_id) -> dict | None:
    """The spec's row in a roadmap built now, never the cached one."""
    todo = [r for s in RV.build(cfg, with_map=False)["sections"] for r in s["rows"]]
    while todo:
        row = todo.pop()
        if row["id"] == spec_id and row["spec_status"] is not None:
            return row
        todo += row["children"]
    return None


def _check(cfg, spec_id, form) -> tuple[dict, dict | None]:
    """`(row, add plan)`, or a 409 that says why the action is not allowed now. An add reads the
    one row and calls `plan_add` here, once (SPEC-0735); a close needs the whole build."""
    from .. import queue as Q
    row = RV.add_row(cfg, spec_id) if form == "add" else _row(cfg, spec_id)
    if row is None:
        raise _refused(f"{spec_id} is finished or gone")
    why = RV.row_blocker(row, form)
    if why:
        raise _refused(why)
    if form == "add":
        try:
            return row, Q.plan_add(cfg, spec_id)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - as `action_blocker` words it
            raise _refused(str(e) or type(e).__name__)
    sent, answer = RV.close_requests(cfg).get(spec_id, (None, None))
    if sent and not answer:
        raise _refused(f"a close request for {spec_id} was sent and is not answered yet")
    return row, None


def _message(row) -> str:
    title = " ".join(str(row["title"] or "untitled").split())
    return (f"{RV.CLOSE_REQUEST}{row['id']}: {title}. Requested from the dashboard's roadmap "
            "page. Run /nw-verify and answer this message.")


def _add_effects(cfg, p, slots) -> list[str]:
    fx = [f"A campaign for {p['spec_id']} is created in QUEUED.",
          *IA.plan_lines(p), IA.slot_line(slots)]
    if p.get("split"):
        parts = "; ".join(str(x["title"]) for x in p["split"]["parts"])
        fx.append(f"The campaign first splits the spec into these parts: {parts}.")
    elif p.get("revision"):
        fx.append("The spec writer first amends the spec for the review findings."
                  if p["revision"].get("pending") else
                  "The implementer gets the review findings.")
    return fx


def _plan(cfg, row, form, p, slots=None) -> tuple[dict, str, list[str]]:
    """`(what the token is bound to, summary, effects)` for `_check`'s row and add plan `p`.
    Writes nothing. `slots` (SPEC-0724) words an add's slot sentence; counted here when the
    caller has none."""
    from .. import queue as Q
    sid = row["id"]
    try:
        sha = hashlib.sha256(SP.resolve_spec_path(cfg, sid).read_bytes()).hexdigest()
    except (ValueError, OSError, SystemExit) as e:
        raise _refused(str(e))
    if form == "add":
        bound = {k: p.get(k) for k in BOUND}
        summary, effects = f"Add {sid} to the queue", _add_effects(cfg, p,
                                                                   slots or Q.slot_counts(cfg))
    else:
        text = _message(row)
        bound = {"message": text}
        summary = f"Ask the conductor to check and close {sid}"
        effects = [f"Sends the conductor this message: {text}",
                   f"The status of {sid} does not change now.",
                   "The conductor runs the /nw-verify audit and closes it only if the audit "
                   "passes."]
    record = {"id": f"roadmap:{sid}", "created": sha, "status": form,
              "answered_at": json.dumps(bound, sort_keys=True, default=str)}
    return record, summary, effects


def _canon(form) -> str:
    return json.dumps({"form": form})


def plan(cfg, spec_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/plan`: what would happen, and the token that confirms it. Writes nothing."""
    now = time.time() if now is None else now
    form, _ = parse_request(body, apply=False)
    from .. import queue as Q
    add = form == "add"
    # SPEC-0735: one campaign scan and one read of each input for an add; `apply` reads afresh
    with store.one_listing(hold_terminal=True) if add else nullcontext(), \
            Q.read_once(reuse_parsed=True) if add else nullcontext():
        row, p = _check(cfg, spec_id, form)
        slots = Q.slot_counts(cfg) if add else None
        record, summary, effects = _plan(cfg, row, form, p, slots)
    token, _exp = ANS.mint_token(csrf, identity, record, _canon(form), now)
    return {"summary": summary, "effects": effects, "plan_token": token,
            **({"slots": slots} if slots else {})}


def _confirm(cfg, spec_id, form, token, identity, csrf, now) -> tuple[dict, dict | None]:
    """The conditions first, then the token; `(row, add plan)`."""
    row, p = _check(cfg, spec_id, form)
    record, _, _ = _plan(cfg, row, form, p)
    try:
        ANS.check_token(csrf, token, identity, record, _canon(form), now)
    except ANS.Refusal as r:
        if r.result != "bad_plan_token":
            raise
        raise ANS.Refusal(409, {"error": "the spec or the plan changed since the preview: "
                                         "preview it again", "status": "changed",
                                "reason": "bad_plan_token"}, result="bad_plan_token")
    return row, p


def apply(cfg, spec_id, body, identity, csrf, now: float | None = None) -> dict:
    """`POST …/apply`: check again, then the write."""
    from .. import queue as Q
    now = time.time() if now is None else now
    form, token = parse_request(body, apply=True)
    if form == "close":
        d = dashboard_dir(cfg)
        d.mkdir(parents=True, exist_ok=True)
        with store._flocked(d / "roadmap-close.lock"):      # two confirms send one mail
            row, _ = _confirm(cfg, spec_id, form, token, identity, csrf, now)
            sent, err = PK._mail(cfg, None, _message(row), "request")
        if not sent:
            raise ANS.Refusal(500, {"error": f"the message was not sent: {err}"})
        return {"summary": "Request sent to the conductor",
                **({"mail_error": err} if err else {})}
    _, p = _confirm(cfg, spec_id, form, token, identity, csrf, now)
    return add_apply(cfg, p, spec_id)


def add_apply(cfg, p, spec_id) -> dict:
    """The write of a confirmed add, with the conductor mail (also SPEC-0870's)."""
    from .. import queue as Q
    try:
        state = Q.apply_add(cfg, p, by=PK.BY)
    except ValueError as e:                     # the guard under `add_lock`: a second campaign
        raise _refused(str(e))
    cid = state["id"]
    _, err = PK._mail(cfg, cid, f"The human added {spec_id} to the queue from the dashboard as "
                                f"{cid}. Already applied; nothing to do.", "info")
    return {"summary": f"Added to queue as {cid}", "campaign": cid,
            **({"mail_error": err} if err else {})}
