"""Park questions a steward does not answer go to the human (SPEC-0718).

A PARKED campaign has a pending ask when, since it parked, the conductor mailed its steward a
question about it, or recorded a decision that it waits for the steward (which asks nothing when
the steward itself placed the hold, SPEC-0736). Asks are grouped by project and cause. Past the deadline the runner tick files one `steward_silent` escalation per
group, adds later campaigns to it, and withdraws it when the steward answers or nothing is left.
The tick never changes a campaign's state and writes no campaign note.

SPEC-0769: a steward's reply that waits on the user (`--needs-user yes`) files a `steward_asks`
record at once, one per project and cause. It lives like a `steward_silent` record, but only a
later `--needs-user no` reply withdraws it."""
from __future__ import annotations

import contextlib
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
ASKS = "steward_asks"           # SPEC-0769
KINDS = (KIND, ASKS)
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
    """The campaign ids a message carries; a non-string value of a hand-edited or foreign-written
    line is no id."""
    got = msg.get("campaigns")
    named = got if isinstance(got, list) and got else [msg.get("campaign")]
    return [c for c in named if isinstance(c, str) and c]


_CACHE: dict = {}


def records(cfg) -> list[dict]:
    """Every `steward_silent` and `steward_asks` record, newest first. Read again only when a record file changed:
    `park_view` asks for every parked campaign."""
    key, sig = str(ESC.escalations_dir(cfg)), ESC.signature(cfg)
    hit = _CACHE.get(key)
    if not hit or hit[0] != sig:
        hit = _CACHE[key] = (sig, [r for r in ESC.list_all(cfg) if r.get("kind") in KINDS])
    return hit[1]


def silent_record(cfg, cid, parked_at) -> dict | None:
    """The open steward record that lists `cid`, else the one answered at or after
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


def _conductor_questions(cfg, project) -> list[dict]:
    return [m for m in M.read_inbox(cfg, f"{M._STEWARD}{project}")
            if m.get("from") == "conductor" and m.get("kind") == "question"]


def _causes(cfg, m, q, questions) -> set:
    """The causes a steward message is about: of the question it replies to and of the campaigns
    both name."""
    named = [(c, q.get("ts")) for c in _campaigns_of(q) if c] if q else []
    if m.get("kind") == "answer":
        named += [(c, m.get("ts")) for c in _campaigns_of(m) if c]
    causes = {q["cause_key"]} if q and q.get("cause_key") else set()
    return causes | {k for c, when in named if (k := _park_cause(cfg, c, when, questions))}


def _answers(cfg, project, since) -> list[tuple]:
    """`(time, message, causes)` of each message of the project's steward since `since` that
    answers something: it replies to a conductor question, or is of kind `answer`. A steward who
    answered about one campaign has answered for that campaign's cause. A reply that waits on the
    user (SPEC-0769) answers nothing."""
    steward = f"{M._STEWARD}{project}"
    questions = _conductor_questions(cfg, project)
    by_id = {q["id"]: q for q in questions}
    out = []
    for m in M.read_inbox(cfg, "conductor"):
        at = _ts(m.get("ts"))
        if m.get("from") != steward or at is None or (since and at < since) \
                or m.get("needs_user") == "yes":
            continue
        q = by_id.get(m.get("re"))
        if not q and m.get("kind") != "answer":
            continue
        out.append((at, m, _causes(cfg, m, q, questions)))
    return out


def _covering(cfg) -> list[dict]:
    """The steward replies that a named human-only record covers (SPEC-0769 §3)."""
    return [m for m in M.read_inbox(cfg, "conductor") if m.get("covered_by")]


def _covered_by(cfg, cid, parked_at, all_records, covering) -> str | None:
    """The id of the record that a reply about this park of `cid` named, while it is open or once
    it was answered after the park."""
    by_id = {r["id"]: r for r in all_records}
    for m in covering:
        if cid not in (m.get("covered_campaigns") or []) or not _since(m.get("ts"), parked_at):
            continue
        rec = by_id.get(m.get("covered_by")) or {}
        if rec.get("status") == "open" or (
                rec.get("status") == "answered" and _since(rec.get("answered_at"), parked_at)):
            return rec["id"]
    return None


def _settled(cfg, cid, parked_at, all_records, covering) -> bool:
    """The human already has, or had, this park."""
    if _covered_by(cfg, cid, parked_at, all_records, covering):
        return True
    for rec in all_records:
        status = rec.get("status")
        withdrawn = rec.get("withdrawn") or {}
        if rec.get("kind") in KINDS:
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


def _parked_at(cfg, st: dict) -> tuple[dict | None, str | None]:
    """The newest `park` ledger entry of `st` and the time it parked."""
    last = next((e for e in E.park_entries(cfg, st.get("id")) if e.get("type") == "park"), None)
    return last, (last or {}).get("ts") or (st.get("park") or {}).get("since")


def _park_of(cfg, st: dict, all_records, covering) -> dict | None:
    """What the ask rules need of one PARKED campaign, or None when no steward can be asked: the
    park is the human's or the queue's, or has no project."""
    from . import queue as Q
    park, cid = st.get("park") or {}, st.get("id")
    held = Q.hold_of(st)
    if (st.get("state") != "PARKED" or park.get("auto")
            or (held and Q._holder(held) == "human")
            or Q.park_owner(park.get("reason")) == "human"):
        return None
    last, parked_at = _parked_at(cfg, st)
    if _settled(cfg, cid, parked_at, all_records, covering):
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
    covering = _covering(cfg)
    rows = [p for st in listed if (p := _park_of(cfg, st, all_records, covering))]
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


def _drop(cfg, esc_id, gone, reason) -> None:
    """Take the campaigns `gone` off an open record; an empty one is withdrawn."""
    def prune(r):
        if r.get("status") != "open":
            raise ValueError(f"{r['id']} is {r.get('status')}, not open")
        r["campaigns"] = [c for c in r["campaigns"] if c not in gone]
        r["question"] = _text(r)
    if not ESC._mutate(cfg, esc_id, prune)["campaigns"]:
        ESC.withdraw(cfg, esc_id, reason, BY)


def _answered_by(cfg, rec: dict) -> str | None:
    """The id of the steward's message that ends the open record, or None. A `steward_silent`
    record ends on any answer; a `steward_asks` record only on a later `--needs-user no` reply."""
    steward, project = rec.get("steward"), rec.get("project")
    listed = set(rec.get("campaigns") or [])
    asked = set(rec.get("questions") or [])
    if rec.get("kind") == ASKS:
        questions = _conductor_questions(cfg, project)
        by_id = {q["id"]: q for q in questions}
        for m in M.read_inbox(cfg, "conductor", after_seq=rec.get("after_seq") or 0):
            if m.get("from") == steward and m.get("needs_user") == "no" and (
                    m.get("re") in asked or listed & set(_campaigns_of(m))
                    or rec.get("cause_key") in _causes(cfg, m, by_id.get(m.get("re")), questions)):
                return m["id"]
        return None
    # a question asked again while the record is open may not be joined to it yet
    asked |= {q["id"] for q in M.read_inbox(cfg, steward)
              if q.get("from") == "conductor" and q.get("kind") == "question"
              and listed & set(_campaigns_of(q)) and _since(q.get("ts"), rec.get("asked_at"))}
    for _, m, causes in _answers(cfg, project, _ts(rec.get("asked_at"))):
        if m.get("re") in asked or (
                m.get("kind") == "answer"
                and (listed & set(_campaigns_of(m)) or rec.get("cause_key") in causes)):
            return m["id"]
    return None


def _replaced(cfg, rec: dict) -> dict:
    """`{cid: reason}` of the campaigns of an open `steward_silent` record that the human already
    has elsewhere (SPEC-0769): an open `steward_asks` record, or a record a steward reply named."""
    listed = rec.get("campaigns") or []
    out = {c: f"replaced by {r['id']}" for r in records(cfg)
           if r.get("kind") == ASKS and r.get("status") == "open"
           for c in r.get("campaigns") or [] if c in listed}
    covering = _covering(cfg)
    if covering:
        all_records = ESC.list_all(cfg)
        for c in listed:
            at = (rec.get("parks") or {}).get(c, {}).get("at")
            if by := _covered_by(cfg, c, at, all_records, covering):
                out[c] = f"covered by {by}"
    return out


def _settle(cfg, rec: dict) -> None:
    """Withdraw an open record the steward answered; drop the campaigns that left the park."""
    if mid := _answered_by(cfg, rec):
        ESC.withdraw(cfg, rec["id"], f"{rec.get('steward')} answered ({mid})", BY)
        return
    replaced = _replaced(cfg, rec) if rec.get("kind") == KIND else {}
    gone = [c for c in rec.get("campaigns") or []
            if c in replaced or _left(cfg, c, (rec.get("parks") or {}).get(c, {}).get("at"))]
    if gone:
        why = sorted({replaced[c] for c in gone if c in replaced})
        _drop(cfg, rec["id"], gone, "; ".join(why) or "no listed campaign is parked any more")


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
    _open(cfg, project, KIND, extra, options,
          mail.get("recommendation") if mail else None)


def _open(cfg, project, kind, extra, options, recommend, replaces=None) -> str:
    """File the conductor's human-only record of `kind` with the fields `extra`; its id."""
    plan = ESC.plan_escalate(cfg, None, question=_text(extra), options=options,
                             recommend=recommend, frm="conductor", kind=kind, topic="scope",
                             project=project, another=True)
    if replaces:                    # never joined into the record it replaces
        plan.update(existing=None, replaces=replaces)
    return ESC.apply_escalate(cfg, {**plan, **extra})["id"]


# ---- a reply that waits on the user (SPEC-0769) -----------------------------------------------

def _named_record(cfg, text) -> str | None:
    """The first ESC id `text` names that is an open human-only record without a campaign and not
    a steward record."""
    open_ = {r["id"]: r for r in ESC.list_all(cfg, "open")}
    return next((i for i in re.findall(r"\bESC-\d+\b", text or "")
                 if (r := open_.get(i)) and not r.get("campaign") and ESC.human_only(r)
                 and r.get("kind") not in KINDS), None)


def asks(cfg, project, cids, *, text, re_=None, options=(), recommend=None) -> dict:
    """Open or join the `steward_asks` records of one reply about the parked campaigns `cids` of
    `project`. Returns `{escalations: [ids], covered_by, covered_campaigns}`; the last two are
    set, and nothing is filed, when the text names a record that already asks the human."""
    with E._locked(ESC.escalations_dir(cfg) / ".steward-asks.lock"):
        return _asks(cfg, project, cids, text, re_, list(options), recommend)


def _asks(cfg, project, cids, text, re_, options, recommend) -> dict:
    steward = f"{M._STEWARD}{project}"
    now = store.now_iso()
    listed = store.list_campaigns(cfg)
    states = {st.get("id"): st for st in listed}
    questions = _conductor_questions(cfg, project)
    rows = parks(cfg, listed)
    open_asks = [r for r in ESC.list_all(cfg, "open")
                 if r.get("kind") == ASKS and r.get("project") == project]

    def member(cid):
        st = states.get(cid) or store.read_state(cfg, cid)
        park = st.get("park") or {}
        _, parked_at = _parked_at(cfg, st)
        mine = [q for q in questions
                if cid in _campaigns_of(q) and _since(q.get("ts"), parked_at)]
        pending = (rows.get(cid) or {}).get("questions") or []
        # a campaign an open record already lists for this park stays with that record
        cause = next((r["cause_key"] for r in open_asks
                      if (r.get("parks") or {}).get(cid, {}).get("at") == parked_at), None) \
            or _park_cause(cfg, cid, now, mine) or cause_of(park.get("reason"), park.get("detail"))
        return {"cid": cid, "cause": cause, "parked_at": parked_at, "reason": park.get("reason"),
                "detail": park.get("detail"), "questions": pending}

    groups: dict = {}
    for cid in cids:
        if not ESC.open_for(cfg, cid):
            p = member(cid)
            groups.setdefault(p["cause"], []).append(p)
    for cause, members in groups.items():
        have = {p["cid"] for p in members}
        members += [member(p["cid"]) for p in rows.values()
                    if p["project"] == project and p["cause"] == cause and p["asked_at"]
                    and p["cid"] not in have and not ESC.open_for(cfg, p["cid"])]
    out = {"escalations": [], "covered_by": None, "covered_campaigns": []}
    if groups and (named := _named_record(cfg, text)):
        out.update(covered_by=named,
                   covered_campaigns=[p["cid"] for ms in groups.values() for p in ms])
        return out
    replied = next((q for q in questions if q["id"] == re_), None)
    said = f"{steward} says: {text}"
    for cause, members in groups.items():
        same = next((r for r in open_asks if r.get("cause_key") == cause), None)
        out["escalations"].append(_file_asks(cfg, project, cause, members, same, said, now,
                                             replied, options, recommend))
    return out


def _file_asks(cfg, project, cause, members, same, said, now, replied, options,
               recommend) -> str:
    """One cause of one reply: join the open record `same`, replace it when the reply brings other
    options, else file a new one."""
    steward = f"{M._STEWARD}{project}"
    cids = [p["cid"] for p in members]
    qids = [q["id"] for p in members for q in p["questions"]]
    if replied and (set(cids) & set(_campaigns_of(replied)) or not any(_campaigns_of(replied))):
        qids.insert(0, replied["id"])
    qids = list(dict.fromkeys(qids))
    parked = {p["cid"]: {"at": p["parked_at"], "line": _line(p)} for p in members}
    seq = M._last_seq(M._inbox_path(cfg, "conductor"))
    extra = {"campaigns": cids, "cause_key": cause, "steward": steward, "asked_at": now,
             "questions": qids, "parks": parked, "after_seq": seq,
             "intro": f"{steward} waits for you. Parked for one cause ({cause}):", "asked": said}
    differs = same is not None and bool(options) and (
        options != [o["label"] for o in same.get("options") or []]
        or (recommend is not None and recommend != same.get("recommendation")))

    def both(r) -> dict:
        """What the record `r` and this reply hold together."""
        had = f"\n{said}\n" in f"\n{r['asked']}\n"
        return {"campaigns": list(dict.fromkeys([*r["campaigns"], *cids])),
                "parks": {**r["parks"], **parked},
                "questions": list(dict.fromkeys([*r["questions"], *qids])),
                "asked": r["asked"] if had else f"{r['asked']}\n{said}"}

    if same is not None and not differs:
        def add(r):
            if r.get("status") != "open":
                raise ValueError(f"{r['id']} is {r.get('status')}, not open; send again")
            r.update(both(r), after_seq=seq)
            r["question"] = _text(r)
        rec = ESC._mutate(cfg, same["id"], add)
        esc_id, now_listed = rec["id"], rec["campaigns"]
    else:
        if same is not None:
            extra.update(both(ESC.read(cfg, same["id"])))
        esc_id = _open(cfg, project, ASKS, extra, options or list(DEFAULT_OPTIONS),
                       recommend if options else None, replaces=(same or {}).get("id"))
        now_listed = extra["campaigns"]
        if same is not None:
            with contextlib.suppress(ValueError):               # closed meanwhile
                ESC.withdraw(cfg, same["id"], f"replaced by {esc_id}", BY)
    for rec in ESC.list_all(cfg, "open"):
        if rec.get("kind") == KIND and rec.get("project") == project \
                and (gone := set(now_listed) & set(rec.get("campaigns") or [])):
            with contextlib.suppress(ValueError):               # closed meanwhile; the tick
                _drop(cfg, rec["id"], gone, f"replaced by {esc_id}")        # does the same
    return esc_id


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
        # `steward_asks` first: a later campaign of the cause joins it (SPEC-0769)
        open_recs = sorted((r for r in all_records
                            if r.get("kind") in KINDS and r.get("status") == "open"),
                           key=lambda r: r.get("kind") != ASKS)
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
