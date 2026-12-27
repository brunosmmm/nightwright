"""Park questions a steward does not answer go to the human (SPEC-0718).

A PARKED campaign has a pending ask when, since it parked, the conductor mailed its steward a
question about it, or recorded a decision that it waits for the steward (which asks nothing when
the steward itself placed the hold, SPEC-0736). Asks are grouped by project and cause. Past the deadline the runner tick files one `steward_silent` escalation per
group, adds later campaigns to it, and withdraws it when the steward answers or nothing is left.
The tick never changes a campaign's state and writes no campaign note."""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import re

from . import decisions as DEC
from . import escalations as ESC
from . import events as E
from . import mailbox as M
from . import store

KIND = "steward_silent"
BY = "tick"                     # a withdrawal by the tick; a mailbox address withdraws by hand
DEFAULT_OPTIONS = ("resume the listed campaigns", "abandon them",
                   "keep them parked for the steward")
_VARYING = re.compile(
    r"\b\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?"    # timestamps
    r"|\b[A-Za-z][\w]*(?:-[A-Za-z][\w]*)*-\d{4,}(?:-\d{8}-[0-9a-f]+)?"      # ids
    r"|\b[0-9a-f]{7,}\b"                                                    # hex strings
    r"|\d+")


def _ts(value):
    return DEC.parse_ts(value)


def _since(value, start) -> bool:
    at, since = _ts(value), _ts(start)
    return at is not None and (since is None or at >= since)


def _campaigns_of(msg: dict) -> list:
    got = msg.get("campaigns")
    return list(got) if isinstance(got, list) and got else [msg.get("campaign")]


_CACHE: dict = {}


def records(cfg) -> list[dict]:
    """Every `steward_silent` record, newest first. Read again only when a record file changed:
    `park_view` asks for every parked campaign."""
    key, sig = str(ESC.escalations_dir(cfg)), ESC.signature(cfg)
    hit = _CACHE.get(key)
    if not hit or hit[0] != sig:
        hit = _CACHE[key] = (sig, [r for r in ESC.list_all(cfg) if r.get("kind") == KIND])
    return hit[1]


def silent_record(cfg, cid, parked_at) -> dict | None:
    """The open `steward_silent` record that lists `cid`, else the one answered at or after
    `parked_at` (SPEC-0718 §5)."""
    answered = None
    for rec in records(cfg):
        if cid not in (rec.get("campaigns") or []):
            continue
        if rec.get("status") == "open":
            return rec
        if rec.get("status") == "answered" and _since(rec.get("answered_at"), parked_at):
            answered = answered or rec
    return answered


def cause_of(reason, detail) -> str:
    """The derived cause key: the park reason and detail without what differs between two parks
    of one cause (ids, timestamps, hex strings, numbers)."""
    text = " ".join(_VARYING.sub(" ", f"{reason or ''}\n{detail or ''}").split()).casefold()
    return "auto-" + hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def _park_cause(cfg, cid, at, questions) -> str | None:
    """The cause of the park of `cid` in force at `at`, read from its ledger, so it is still
    known after the campaign left that park. None when it had not parked."""
    try:
        events = store.read_ledger(cfg, cid, types=["park"])
    except (ValueError, OSError):
        return None
    when = _ts(at)
    past = [i for i, e in enumerate(events) if when and (t := _ts(e.get("ts"))) and t <= when]
    if not past:
        return None
    park = events[past[-1]]
    after = _ts(events[past[-1] + 1].get("ts")) if past[-1] + 1 < len(events) else None
    key = next((q["cause_key"] for q in questions
                if q.get("cause_key") and cid in _campaigns_of(q)
                and _since(q.get("ts"), park.get("ts"))
                and (after is None or _ts(q.get("ts")) < after)), None)
    return key or cause_of(park.get("reason"), park.get("detail"))


def _answers(cfg, project, since) -> list[tuple]:
    """`(time, message, causes)` of each message of the project's steward since `since` that
    answers something: it replies to a conductor question, or is of kind `answer`. A steward who
    answered about one campaign has answered for that campaign's cause."""
    steward = f"{M._STEWARD}{project}"
    questions = [m for m in M.read_inbox(cfg, steward)
                 if m.get("from") == "conductor" and m.get("kind") == "question"]
    by_id = {q["id"]: q for q in questions}
    out = []
    for m in M.read_inbox(cfg, "conductor"):
        at = _ts(m.get("ts"))
        if m.get("from") != steward or at is None or (since and at < since):
            continue
        q = by_id.get(m.get("re"))
        if not q and m.get("kind") != "answer":
            continue
        named = [(c, q.get("ts")) for c in _campaigns_of(q) if c] if q else []
        if m.get("kind") == "answer":
            named += [(c, m.get("ts")) for c in _campaigns_of(m) if c]
        causes = {q["cause_key"]} if q and q.get("cause_key") else set()
        causes |= {k for c, when in named if (k := _park_cause(cfg, c, when, questions))}
        out.append((at, m, causes))
    return out


def _settled(cfg, cid, parked_at, all_records) -> bool:
    """The human already has, or had, this park."""
    for rec in all_records:
        status = rec.get("status")
        withdrawn = rec.get("withdrawn") or {}
        if rec.get("kind") == KIND:
            # a record the human answered or withdrew is not filed again for the same park
            if cid in (rec.get("campaigns") or []) and (
                    (status == "answered" and _since(rec.get("answered_at"), parked_at))
                    or (status == "withdrawn" and withdrawn.get("by") != BY
                        and _since(withdrawn.get("at"), parked_at))):
                return True
        elif rec.get("campaign") == cid and (
                (status == "open" and _since(rec.get("created"), parked_at))
                or (status == "answered" and _since(rec.get("answered_at"), parked_at))):
            return True
    return False


def _park_of(cfg, st: dict, all_records) -> dict | None:
    """What the ask rules need of one PARKED campaign, or None when no steward can be asked: the
    park is the human's or the queue's, or has no project."""
    from . import queue as Q
    park, cid = st.get("park") or {}, st.get("id")
    held = Q.hold_of(st)
    if (st.get("state") != "PARKED" or park.get("auto")
            or (held and Q._holder(held) == "human")
            or Q.park_owner(park.get("reason")) == "human"):
        return None
    led = E.park_entries(cfg, cid)
    last = next((e for e in led if e.get("type") == "park"), None)
    parked_at = (last or {}).get("ts") or park.get("since")
    if _settled(cfg, cid, parked_at, all_records):
        return None
    notes = [e for e in store.read_ledger(cfg, cid, types=["note"])
             if (e.get("seq") or 0) > ((last or {}).get("seq") or 0)
             and isinstance(e.get("decision"), dict)]
    return {"cid": cid, "project": st.get("project") or Q.INTERNAL_PROJECT, "parked_at": parked_at,
            "reason": park.get("reason"), "detail": park.get("detail"),
            "spec_id": st.get("spec_id"), "idea_id": Q._idea_id_of(st), "notes": notes,
            "own_hold": bool(held) and Q._holder(held)
            == f"{M._STEWARD}{st.get('project') or Q.INTERNAL_PROJECT}"}


def _asks_steward(decision: dict) -> bool:
    return decision.get("kind") == "ask_steward" or (
        decision.get("kind") == "wait" and decision.get("waits_on") == "steward")


def parks(cfg, listed, all_records=None) -> dict:
    """`{cid: park}` for every parked campaign a steward can be asked about, each with `cause`,
    `questions` and `asked_at` (both empty when nothing is pending: never asked, or answered)."""
    all_records = ESC.list_all(cfg) if all_records is None else all_records
    rows = [p for st in listed if (p := _park_of(cfg, st, all_records))]
    if not rows:
        return {}
    projects: dict = {}
    for p in rows:
        mail = M.read_inbox(cfg, f"{M._STEWARD}{p['project']}")
        p["all_questions"] = [m for m in mail if m.get("from") == "conductor"
                              and m.get("kind") == "question" and p["cid"] in _campaigns_of(m)
                              and _since(m.get("ts"), p["parked_at"])]
        p["cause"] = next((m["cause_key"] for m in p["all_questions"] if m.get("cause_key")),
                          None) or cause_of(p["reason"], p["detail"])
        projects.setdefault(p["project"], []).append(p)
    for project, members in projects.items():
        starts = [_ts(p["parked_at"]) for p in members]     # older answers cover none of these
        answers = _answers(cfg, project, None if None in starts else min(starts))
        replied = {m.get("re") for _, m, _ in answers}
        for p in members:
            last = max((at for at, _, causes in answers if p["cause"] in causes), default=None)
            parked = _ts(p["parked_at"])
            covered = last is not None and (parked is None or last >= parked)

            def newer(value):
                return _since(value, p["parked_at"]) and (last is None or _ts(value) > last)
            p["questions"] = [m for m in p.pop("all_questions")
                              if m["id"] not in replied and newer(m.get("ts"))]
            # after an answer about this park, a `wait` on the steward is a note about that
            # answer: only a new question or `ask_steward` starts a new clock. A hold the steward
            # placed asks it nothing by itself (SPEC-0736): only a mailed question does
            decided = [e for e in p["notes"] if not p["own_hold"]
                       and _asks_steward(e["decision"]) and newer(e.get("ts"))
                       and (not covered or e["decision"].get("kind") == "ask_steward")]
            times = [(_ts(x["ts"]), x["ts"]) for x in [*p["questions"], *decided]]
            p["asked_at"] = min(times)[1] if times else None
            p["asked"] = next((m.get("text") for m in p["questions"]),
                              next((e.get("text") for e in decided), None))
            latest = p["notes"][-1] if p["notes"] else None
            p["waits_steward"] = bool(
                p["asked_at"] or (latest and _asks_steward(latest["decision"])
                                  and newer(latest.get("ts"))))
    return {p["cid"]: p for p in rows}


def _waiters(cfg, listed) -> list[tuple[str, set]]:
    """`(project, refs)` of every queued campaign that waits on something. The first link of any
    chain onto a parked campaign is such a waiter."""
    from . import queue as Q
    out = []
    for st in listed:
        if st.get("state") != "QUEUED":
            continue
        try:
            ready, blocked = Q.backlog_readiness(cfg, st)
        except (ValueError, OSError):
            continue
        if not ready:
            out.append((st.get("project"), {*Q.waiting_on_ids(blocked),
                                            *(e["ref"] for e in Q.after_entries(st))}))
    return out


def deadlines(cfg, listed, rows: dict) -> dict:
    """`{(project, cause): datetime}` for the groups with a pending ask; {} when the hand-over is
    off."""
    sett = E.settings(cfg)
    base, short = sett["steward_answer_s"], sett["steward_answer_waiting_s"]
    groups: dict = {}
    for p in rows.values():
        if p["asked_at"]:
            groups.setdefault((p["project"], p["cause"]), []).append(p)
    if not base or not groups:
        return {}
    waiters = _waiters(cfg, listed)
    out = {}
    for key, members in groups.items():
        behind = any({p["cid"], p["idea_id"]} & refs or (p["spec_id"] in refs and project == key[0])
                     for p in members for project, refs in waiters if refs)
        first = min(_ts(p["asked_at"]) for p in members)
        out[key] = first + dt.timedelta(seconds=min(base, short) if behind else base)
    return out


# ---- the tick --------------------------------------------------------------------------------

def _left(cfg, cid, parked_at) -> bool:
    """`cid` left the park it was listed for."""
    st = ESC._campaign_state(cfg, cid)
    if st is None or st.get("state") != "PARKED":
        return True
    since = _ts(parked_at)
    return since is not None and any(
        e.get("to") != "PARKED" and (t := _ts(e.get("ts"))) is not None and t > since
        for e in store.read_ledger(cfg, cid, types=["transition"]))


def _text(rec: dict) -> str:
    return "\n".join([rec["intro"], *(rec["parks"][c]["line"] for c in rec["campaigns"]),
                      rec["asked"]])


def _line(p: dict) -> str:
    detail = " ".join(str(p["detail"] or "").split())[:300]
    return f"- {p['cid']}: {p['reason']}" + (f": {detail}" if detail else "")


def _settle(cfg, rec: dict) -> None:
    """Withdraw an open record the steward answered; drop the campaigns that left the park."""
    steward = rec.get("steward")
    listed = rec.get("campaigns") or []
    # a question asked again while the record is open may not be joined to it yet
    asked = {*(rec.get("questions") or []),
             *(q["id"] for q in M.read_inbox(cfg, steward)
               if q.get("from") == "conductor" and q.get("kind") == "question"
               and set(listed) & set(_campaigns_of(q))
               and _since(q.get("ts"), rec.get("asked_at")))}
    for _, m, causes in _answers(cfg, rec.get("project"), _ts(rec.get("asked_at"))):
        if m.get("re") in asked or (
                m.get("kind") == "answer"
                and (set(listed) & set(_campaigns_of(m)) or rec.get("cause_key") in causes)):
            ESC.withdraw(cfg, rec["id"], f"{steward} answered ({m['id']})", BY)
            return
    gone = [c for c in listed if _left(cfg, c, (rec.get("parks") or {}).get(c, {}).get("at"))]
    if not gone:
        return

    def prune(r):
        if r.get("status") != "open":
            raise ValueError(f"{r['id']} is {r.get('status')}, not open")
        r["campaigns"] = [c for c in r["campaigns"] if c not in gone]
        r["question"] = _text(r)
    if not ESC._mutate(cfg, rec["id"], prune)["campaigns"]:
        ESC.withdraw(cfg, rec["id"], "no listed campaign is parked any more", BY)


def _join(cfg, esc_id, members) -> None:
    """Add `members` and their question ids to an open record; no second notification."""
    def add(r):
        if r.get("status") != "open":
            raise ValueError(f"{esc_id} is {r.get('status')}, not open")
        for p in members:
            if p["cid"] not in r["campaigns"]:
                r["campaigns"].append(p["cid"])
                r["parks"][p["cid"]] = {"at": p["parked_at"], "line": _line(p)}
            r["questions"] += [m["id"] for m in p["questions"] if m["id"] not in r["questions"]]
        r["question"] = _text(r)
    ESC._mutate(cfg, esc_id, add)


def _file(cfg, project, cause, members, now) -> None:
    steward = f"{M._STEWARD}{project}"
    members = sorted(members, key=lambda p: (_ts(p["asked_at"]), p["cid"]))
    asked_at = members[0]["asked_at"]
    mails = sorted((m for p in members for m in p["questions"]), key=lambda m: m["seq"])
    mail = next((m for m in mails if m.get("options")), None)
    options = list(mail["options"]) if mail else list(DEFAULT_OPTIONS)
    minutes = max(0, int((now - _ts(asked_at)).total_seconds() // 60))
    followed = E.reader_holder(cfg, f"mailbox:{steward}") is not None
    asked = (mails[0]["text"] if mails else members[0]["asked"]) or "(no question was mailed)"
    extra = {
        "campaigns": [p["cid"] for p in members], "cause_key": cause, "steward": steward,
        "asked_at": asked_at, "questions": list(dict.fromkeys(m["id"] for m in mails)),
        "parks": {p["cid"]: {"at": p["parked_at"], "line": _line(p)} for p in members},
        "intro": f"{steward} has not answered for {minutes} min (" + (
            "its mailbox is followed" if followed else "nobody is following its mailbox")
        + f"). Parked for one cause ({cause}):",
        "asked": f"The conductor asked: {asked}"}
    plan = ESC.plan_escalate(cfg, None, question=_text(extra), options=options,
                             recommend=mail.get("recommendation") if mail else None,
                             frm="conductor", kind=KIND, topic="scope", project=project,
                             another=True)
    ESC.apply_escalate(cfg, {**plan, **extra})


def _failed(cfg, what, e) -> None:
    from . import queue as Q
    Q.journal(cfg, "steward_question_failed", what=what, error=f"{type(e).__name__}: {e}"[:300])


def tick(cfg, now=None) -> None:
    """Once per runner tick, outside any item lock: prune and withdraw, then join or file. A
    failure is journaled and retried on the next tick."""
    now = now or dt.datetime.now().astimezone()
    try:
        for rec in records(cfg):
            if rec.get("status") == "open":
                try:
                    _settle(cfg, rec)
                except Exception as e:                      # noqa: BLE001
                    _failed(cfg, rec["id"], e)
        listed = store.list_campaigns(cfg)
        if not any(st.get("state") == "PARKED" for st in listed):
            return
        all_records = ESC.list_all(cfg)
        rows = parks(cfg, listed, all_records)
        open_recs = [r for r in all_records if r.get("kind") == KIND and r.get("status") == "open"]
        groups: dict = {}
        for p in rows.values():
            if p["asked_at"]:
                groups.setdefault((p["project"], p["cause"]), []).append(p)
        due = deadlines(cfg, listed, rows)
    except Exception as e:                                  # noqa: BLE001
        _failed(cfg, "scan", e)
        return
    for (project, cause), members in groups.items():
        try:
            covered = {c for r in open_recs for c in r.get("campaigns") or []}
            same = next((r for r in open_recs if r.get("project") == project
                         and r.get("cause_key") == cause), None)
            if same:
                news = [p for p in members if p["cid"] not in covered
                        or (p["cid"] in same["campaigns"]
                            and {m["id"] for m in p["questions"]} - set(same["questions"]))]
                if news:
                    _join(cfg, same["id"], news)
                continue
            fresh = [p for p in members if p["cid"] not in covered]
            deadline = due.get((project, cause))
            if fresh and deadline and now >= deadline:
                _file(cfg, project, cause, fresh, now)
        except Exception as e:                              # noqa: BLE001
            _failed(cfg, f"{project}/{cause}", e)


# ---- whom a park waits for --------------------------------------------------------------------

def waits_for(cfg, st: dict, owner: str, rows: dict, due: dict, *, answered=None) -> dict:
    """`{who, followed, asks_human_at, escalation_id}` of one parked campaign. `owner` and
    `answered` are what `queue.park_view` says of it."""
    from . import queue as Q
    cid, park = st.get("id"), st.get("park") or {}
    held = Q.hold_of(st)
    silent = silent_record(cfg, cid, park.get("since"))
    p = rows.get(cid)
    out = {"who": "conductor", "followed": None, "asks_human_at": None, "escalation_id": None}
    if held and Q._holder(held) == "human":
        out["who"] = "human"
    elif isinstance(park.get("auto"), dict) and park["auto"].get("rule"):
        out["who"] = "queue"
    elif owner == "human":
        out["who"] = "human"
    elif not answered and p and p["waits_steward"]:
        out["who"] = f"{M._STEWARD}{p['project']}"
        deadline = due.get((p["project"], p["cause"])) if p["asked_at"] else None
        out["asks_human_at"] = store.now_iso(deadline) if deadline else None
    if out["who"].startswith(M._STEWARD):
        out["followed"] = E.reader_holder(cfg, f"mailbox:{out['who']}") is not None
    elif out["who"] == "conductor":
        out["followed"] = E.reader_holder(cfg, "conductor") is not None
    if silent and silent.get("status") == "open":
        out["escalation_id"] = silent["id"]
    elif out["who"] == "human":
        # not `open_for`: it reads the open records alone, and a failing open-records read must
        # fail only the escalations section, not the payload the parks come from (SPEC-0403)
        rec = next((r for r in ESC.list_all(cfg) if r.get("status") == "open"
                    and r.get("campaign") == cid and ESC._live(cfg, r)), None)
        out["escalation_id"] = rec["id"] if rec else None
    return out


def waits_text(w: dict, now=None) -> str:
    """The words the CLI and the dashboard show for `waits_for`."""
    text = {"human": "you", "queue": "the queue"}.get(w["who"], w["who"])
    if w.get("followed") is False:
        text += " (nobody following)"
    at = _ts(w.get("asks_human_at"))
    if at:
        left = (at - (now or dt.datetime.now().astimezone())).total_seconds()
        text += f" · asks you in {math.ceil(left / 60)} min" if left > 0 else " · asks you now"
    return text
