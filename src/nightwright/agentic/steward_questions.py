"""Park questions a steward does not answer go to the human (SPEC-0718).

A PARKED campaign has a pending ask when, since it parked, the conductor mailed its steward a
question about it, or recorded a decision that it waits for the steward (which asks nothing when
the steward itself placed the hold, SPEC-0736). Asks are grouped by project and cause. Past the deadline the runner tick files one `steward_silent` escalation per
group, adds later campaigns to it, takes off it the parks a steward answer covers or that are over,
and withdraws it when none is left. The tick never changes a campaign's state and writes no
campaign note.

SPEC-0778: a park's cause is the question's `--cause`, else a hash of the failing gate and what
failed in it (SPEC-0784), else a hash of its text. A message covers only the parks that were in
force when it named them.

SPEC-0769: a steward's reply that waits on the user (`--needs-user yes`) files a `steward_asks`
record at once, one per project and cause. It lives like a `steward_silent` record, but only a
later `--needs-user no` reply withdraws it.

SPEC-0783: the conductor records links (`nw queue decision --same-cause-as` / `--answered-by`),
each bound to one park (campaign and ledger `seq`). Parks joined by links or equal keys are one
cause class; the tick merges open records that a link connects.

SPEC-0786: a `steward_silent` record with `followed` keeps each park's unanswered asks and the
steward's answers that do not cover its parks as data, and renders its whole text from them. The
tick keeps that data current without a second notification."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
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
SCANNED = 50                    # SPEC-0786: the newest steward answers looked at for a record
SHOWN, SHOWN_OTHER = 5, 3       # answers a record shows, and how many of another cause
CUT = 300                       # characters of a shown text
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


def _gate_items(r: dict) -> list:
    """SPEC-0784: what failed in one failed gate result; [] when it says nothing to key on."""
    if r.get("infra") or r.get("infra_error") or r.get("interrupted"):
        return []
    named = (r.get("summary") or {}).get("failing") or r.get("failure_lines") or []
    return ["<timeout>", *named] if r.get("timed_out") else list(named)


def _gate_key(events, i, reason) -> str | None:
    """A key from what failed in the red gate run the park `events[i]` followed: failing tests,
    else failure lines, plus a timeout (SPEC-0784). None without such a run since the previous
    park, or when a failed required gate names nothing."""
    run = None
    for e in reversed(events[:i or 0]):
        if e.get("type") == "park":
            return None
        if e.get("type") == "gate":
            run = e
            break
    if run is None or run.get("ok") is not False:
        return None
    pairs = set()
    for r in run.get("results") or []:
        if r.get("ok") or not r.get("required", True):
            continue
        items = _gate_items(r)
        if not items:
            return None
        pairs.update((str(r.get("name")), str(t)) for t in items)
    if not pairs:
        return None
    text = json.dumps([reason or "", sorted(pairs)])
    return "gate-" + hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def _key(events, i, questions, reason, detail) -> str:
    """The cause of one park (SPEC-0778 §1): `events[i]` is its entry in the campaign's ledger (None
    without one) and `questions` are the conductor questions about it."""
    return (next((q["cause_key"] for q in questions if q.get("cause_key")), None)
            or _gate_key(events, i, reason) or cause_of(reason, detail))


def _history(cfg, cid) -> list[dict]:
    try:
        return store.read_ledger(cfg, cid, types=["park", "gate", "transition"])
    except (ValueError, OSError):
        return []


def _node(cid, events, i, questions) -> dict:
    """The park `events[i]` of `cid` as the cause classes read it: its base key, and whether a
    question's `--cause` gave it."""
    park = events[i]
    after = next((_ts(e.get("ts")) for e in events[i + 1:] if e.get("type") == "park"), None)
    mine = [q for q in questions if cid in _campaigns_of(q) and _since(q.get("ts"), park.get("ts"))
            and (after is None or _ts(q.get("ts")) < after)]
    return {"cid": cid, "seq": park.get("seq"), "parked_at": park.get("ts"),
            "key": _key(events, i, mine, park.get("reason"), park.get("detail")),
            "slug": any(q.get("cause_key") for q in mine)}


def _park_node(cfg, cid, at, questions) -> dict | None:
    """The park of `cid` in force at `at`, read from its ledger, so it is still known after the
    campaign left that park. None when it was not parked then."""
    events = _history(cfg, cid)
    when = _ts(at)
    past = [i for i, e in enumerate(events)
            if e.get("type") == "park" and when and (t := _ts(e.get("ts"))) and t <= when]
    if not past:
        return None
    i = past[-1]
    # it left that park before `at`; a move in the same second as `at` is not before it
    if any(e.get("type") == "transition" and e.get("to") != "PARKED"
           and (t := _ts(e.get("ts"))) and t < when for e in events[i + 1:]):
        return None
    return _node(cid, events, i, questions)


# ---- links and cause classes (SPEC-0783) -------------------------------------------------------

def _ref(park) -> tuple | None:
    """`(campaign, park_seq)` of a park a link record names; None for a malformed one."""
    if not isinstance(park, dict):
        return None
    cid, seq = park.get("campaign"), park.get("park_seq")
    return (cid, seq) if isinstance(cid, str) and isinstance(seq, int) else None


def _graph(cfg, project, questions) -> dict:
    """The links of `project`: `edges` (pairs of parks of one cause), `nodes` (every park a link
    record names, departed ones too; no other ledger is read), `answers` (`{park: (time of
    the link, message id)}`, the newest link) and `said` (`{park: message ids}` of all links)."""
    from . import queue as Q
    edges, answers, said, named = [], {}, {}, set()
    for rec in DEC.links(cfg):
        link = rec["link"]
        park, other = _ref(link.get("park")), _ref(link.get("same_cause_as"))
        if not park:
            continue
        named.add(park)
        if other:
            named.add(other)
            edges.append((park, other))
        if mid := link.get("answered_by"):
            answers[park] = (rec.get("ts"), mid)
            said.setdefault(park, set()).add(mid)
    nodes = {}
    for cid, seq in named:
        st = store.campaign_state(cfg, cid)
        if st is None or (st.get("project") or Q.INTERNAL_PROJECT) != project:
            continue
        events = _history(cfg, cid)
        i = next((i for i, e in enumerate(events)
                  if e.get("type") == "park" and e.get("seq") == seq), None)
        if i is not None:
            nodes[(cid, seq)] = _node(cid, events, i, questions)
    return {"edges": edges, "nodes": nodes, "answers": answers, "said": said}


def _classes(graph, parks) -> dict:
    """`{(cid, seq): (cause, keys, linked)}` of `parks` and the linked parks. Two parks are in one
    class when a link connects them or their base keys are equal, transitively. `keys` are all the
    base keys of the class, `cause` the oldest `--cause` park's key, else the oldest park's, and
    `linked` says that the class holds a link."""
    nodes = {**graph["nodes"], **{(p["cid"], p["seq"]): p for p in parks}}
    root: dict = {}

    def find(x):
        while root.setdefault(x, x) != x:
            root[x] = root[root[x]]
            x = root[x]
        return x

    for ref, n in nodes.items():
        root[find(ref)] = find(n["key"])
    edges = [(a, b) for a, b in graph["edges"] if a in nodes and b in nodes]
    for a, b in edges:
        root[find(a)] = find(b)
    linked = {find(a) for a, _ in edges}
    members: dict = {}
    for ref, n in nodes.items():
        members.setdefault(find(ref), []).append(ref)
    latest = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    out = {}
    for top, refs in members.items():
        first = min((nodes[r] for r in refs),
                    key=lambda n: (not n["slug"], _ts(n["parked_at"]) or latest, n["cid"]))
        keys = frozenset(nodes[r]["key"] for r in refs)
        out.update({r: (first["key"], keys, top in linked) for r in refs})
    return out


def _park_cause(cfg, cid, at, questions, graph) -> tuple | None:
    """`(cause, keys, linked)` of the park of `cid` in force at `at`; None when it was not parked
    then."""
    node = _park_node(cfg, cid, at, questions)
    return _classes(graph, [node])[(cid, node["seq"])] if node else None


def link_of(cfg, campaign, kind, *, same_cause_as=None, answered_by=None) -> dict:
    """The `link` of a decision about `campaign`, bound to the current park of each campaign it
    names. ValueError, naming the reason, when it may not be recorded; writes nothing."""
    from . import queue as Q

    def current(cid):
        st = store.campaign_state(cfg, cid)
        if st is None:
            raise ValueError(f"no campaign {cid!r}")
        if st.get("state") != "PARKED":
            raise ValueError(f"{cid} is {st.get('state')}, not PARKED")
        park = next((e for e in reversed(store.read_ledger(cfg, cid, types=["park"]))), None)
        if park is None:
            raise ValueError(f"the ledger of {cid} has no park entry")
        return (st.get("project") or Q.INTERNAL_PROJECT,
                {"campaign": cid, "park_seq": park.get("seq"), "parked_at": park.get("ts")})

    project, mine = current(campaign)
    link = {"park": mine}
    if same_cause_as is not None:
        if same_cause_as == campaign:
            raise ValueError(f"--same-cause-as {campaign} names the campaign itself")
        other_project, link["same_cause_as"] = current(same_cause_as)
        if other_project != project:
            raise ValueError(f"{same_cause_as} is of project {other_project}, not {project}")
    if answered_by is not None:
        if kind == "ask_steward":
            raise ValueError("--kind ask_steward asks the steward; it records no answer")
        steward = f"{M._STEWARD}{project}"
        msg = next((m for m in M.read_inbox(cfg, "conductor") if m.get("id") == answered_by), None)
        if msg is None:
            raise ValueError(f"no message {answered_by!r} in the conductor's inbox")
        if msg.get("from") != steward:
            raise ValueError(f"{answered_by} is from {msg.get('from')}, not {steward}")
        if msg.get("kind") != "answer" and msg.get("re") not in {
                q["id"] for q in _conductor_questions(cfg, project)}:
            raise ValueError(f"{answered_by} is no answer: it is of kind {msg.get('kind')} and "
                             "replies to no conductor question")
        if msg.get("needs_user") == "yes":
            raise ValueError(f"{answered_by} waits on the user (needs_user: yes)")
        link["answered_by"] = answered_by
    return link


def _conductor_questions(cfg, project) -> list[dict]:
    return [m for m in M.read_inbox(cfg, f"{M._STEWARD}{project}")
            if m.get("from") == "conductor" and m.get("kind") == "question"]


def _about(cfg, m, q, questions, graph) -> tuple[set, set]:
    """`(causes, campaigns)` of a steward message replying to the question `q` (or None): the causes
    it is about, and the campaigns it names itself that were parked when it was sent. A campaign the
    question or the message names counts only if it was parked at that time. A question's `--cause`
    is a cause the conductor stated, so it counts whether or not its campaigns are still parked.
    A named park brings all the keys of its class (SPEC-0783)."""
    causes = {q["cause_key"]} if q and q.get("cause_key") else set()
    for c in _campaigns_of(q) if q else []:
        if got := _park_cause(cfg, c, q.get("ts"), questions, graph):
            causes |= got[1]
    own = set()
    if not (q and m.get("campaign_from")):      # an inferred stamp adds nothing to the question
        for c in _campaigns_of(m):
            if got := _park_cause(cfg, c, m.get("ts"), questions, graph):
                own.add(c)
                causes |= got[1]
    return causes, own


def _replies(cfg, project, questions) -> list[tuple]:
    """`(time, message, question or None)` of each message of the project's steward that answers
    something: it replies to a conductor question, or is of kind `answer`. A reply that waits on
    the user (SPEC-0769) answers nothing. In inbox order."""
    steward = f"{M._STEWARD}{project}"
    by_id = {q["id"]: q for q in questions}
    out = []
    for m in M.read_inbox(cfg, "conductor"):
        at = _ts(m.get("ts"))
        if m.get("from") != steward or at is None or m.get("needs_user") == "yes":
            continue
        q = by_id.get(m.get("re"))
        if q or m.get("kind") == "answer":
            out.append((at, m, q))
    return out


def _answers(cfg, project, since, questions, graph) -> list[tuple]:
    """`(time, message, causes)` of each answer of the project's steward since `since`. A steward
    who answered about one campaign has answered for that campaign's cause."""
    return [(at, m, _about(cfg, m, q, questions, graph)[0])
            for at, m, q in _replies(cfg, project, questions) if not since or at >= since]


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
    if _settled(cfg, cid, _parked_at(cfg, st)[1], all_records, covering):
        return None
    return _park_row(cfg, st)


def _park_row(cfg, st: dict) -> dict:
    """The park of one PARKED campaign, as `_judge` reads it."""
    from . import queue as Q
    park, cid = st.get("park") or {}, st.get("id")
    held = Q.hold_of(st)
    project = st.get("project") or Q.INTERNAL_PROJECT
    last, parked_at = _parked_at(cfg, st)
    events = store.read_ledger(cfg, cid, types=["park", "gate", "note"])
    notes = [e for e in events if e.get("type") == "note"
             and (e.get("seq") or 0) > ((last or {}).get("seq") or 0)
             and isinstance(e.get("decision"), dict)]
    at = max((i for i, e in enumerate(events) if e.get("type") == "park"), default=None)
    return {"cid": cid, "project": project, "parked_at": parked_at,
            "reason": park.get("reason"), "detail": park.get("detail"),
            "spec_id": st.get("spec_id"), "idea_id": Q._idea_id_of(st), "notes": notes,
            "events": events, "park_index": at,
            "own_hold": bool(held) and Q._holder(held) == f"{M._STEWARD}{project}"}


def _asks_steward(decision: dict) -> bool:
    return decision.get("kind") == "ask_steward" or (
        decision.get("kind") == "wait" and decision.get("waits_on") == "steward")


def _judge(cfg, project, members) -> None:
    """Set on each park of `members`, all of `project`: its `cause`, the id of the newest steward
    message that covers it (`answer`, else None) and what is still pending."""
    if not members:
        return
    questions = _conductor_questions(cfg, project)
    graph = _graph(cfg, project, questions)
    for p in members:
        p["all_questions"] = [m for m in questions if p["cid"] in _campaigns_of(m)
                              and _since(m.get("ts"), p["parked_at"])]
        at = p["park_index"]
        p["seq"] = None if at is None else p["events"][at].get("seq")
        p["key"] = _key(p["events"], at, p["all_questions"], p["reason"], p["detail"])
        p["slug"] = any(q.get("cause_key") for q in p["all_questions"])
    classes = _classes(graph, members)
    for p in members:
        p["cause"], p["keys"], _ = classes[(p["cid"], p["seq"])]
    starts = [_ts(p["parked_at"]) for p in members]     # older answers cover none of these
    answers = _answers(cfg, project, None if None in starts else min(starts), questions, graph)
    replied = {m.get("re") for _, m, _ in answers}
    sent = {m.get("id"): m.get("ts") for m in M.read_inbox(cfg, "conductor")} \
        if graph["answers"] else {}
    for p in members:
        last, by = max(((at, m["id"]) for at, m, causes in answers if p["keys"] & causes),
                       key=lambda a: a[0], default=(None, None))
        parked = _ts(p["parked_at"])
        covered = last is not None and (parked is None or last >= parked)
        # SPEC-0783 §3: a recorded answer covers this park whatever the message's age, up to the
        # later of the message and the link
        if linked := graph["answers"].get((p["cid"], p["seq"])):
            upto = max(filter(None, (_ts(linked[0]), _ts(sent.get(linked[1])))), default=None)
            if upto and (not covered or upto > last):
                last, by, covered = upto, linked[1], True
        p["answer"] = by if covered else None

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
        p["unanswered"] = [                                     # SPEC-0786 §1
            {"id": m["id"], "seq": m["seq"], "at": m["ts"], "text": m["text"]}
            for m in p["questions"]
        ] or [{"at": e["ts"], "text": e.get("text")}
              for e in sorted(decided, key=lambda e: _ts(e["ts"]))[:1]]
        p["asked"] = next((m.get("text") for m in p["questions"]),
                          next((e.get("text") for e in decided), None))
        latest = p["notes"][-1] if p["notes"] else None
        p["waits_steward"] = bool(
            p["asked_at"] or (latest and _asks_steward(latest["decision"])
                              and newer(latest.get("ts"))))


def parks(cfg, listed, all_records=None) -> dict:
    """`{cid: park}` for every parked campaign a steward can be asked about, each with `cause`,
    `questions` and `asked_at` (both empty when nothing is pending: never asked, or answered)."""
    all_records = ESC.list_all(cfg) if all_records is None else all_records
    covering = _covering(cfg)
    rows = [p for st in listed if (p := _park_of(cfg, st, all_records, covering))]
    projects: dict = {}
    for p in rows:
        projects.setdefault(p["project"], []).append(p)
    for project, members in projects.items():
        _judge(cfg, project, members)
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
                                            *(e["ref"] for e in Q.live_after(cfg, st))}))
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


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def _time(value) -> str:
    at = _ts(value)
    return at.isoformat(" ", "minutes") if at else str(value)


def _unanswered(rec: dict) -> list[dict]:
    """The unanswered asks of the listed campaigns, oldest first; a question that several parks
    hold is one item. A park moved in from a record of the old form has its `asked` text and no
    time."""
    items: dict = {}
    for cid in rec["campaigns"]:
        park = rec["parks"][cid]
        asks = park.get("unanswered") or ([park["asked"]] if park.get("asked") else [])
        for ask in asks:
            key = ask["seq"] if "seq" in ask else (cid, ask.get("at"), ask.get("text"))
            item = items.setdefault(key, {"cids": []})
            item.update(ask)
            item["cids"].append(cid)
    latest = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    return sorted(items.values(),                   # in one second, a mail before a decision
                  key=lambda i: (_ts(i.get("at")) or latest, "seq" not in i, i.get("seq") or 0))


def _followed_text(rec: dict) -> str:
    """The text of a `steward_silent` record with `followed` (SPEC-0786 §2); sets `intro`, its
    first line."""
    items = _unanswered(rec)
    times = [i["at"] for i in items if _ts(i.get("at"))]
    since = f" since {_time(min(times, key=_ts))}" if times else ""
    presence = ("its mailbox was followed when this was filed" if rec["followed"]
                else "nobody was following its mailbox when this was filed")
    rec["intro"] = (f"No recorded answer from {rec['steward']}{since} for these parks "
                    f"({presence}). Parked for one cause ({rec['cause_key']}):")
    out = [rec["intro"], *(rec["parks"][c]["line"] for c in rec["campaigns"])]
    if items:
        out.append("Unanswered:")
    full = min((i for i in items if "seq" in i), key=lambda i: i["seq"], default=None)
    for i in items:
        text = i.get("text") if i is full else _one_line(i.get("text"))[:CUT]
        cids = ", ".join(i["cids"])
        if not i.get("at"):
            out.append(f"- time not recorded, {cids}: {text}")
        elif "seq" in i:
            out.append(f"- {i['id']}, {_time(i['at'])}, {cids}: {text}")
        else:
            out.append(f"- no question was mailed about {cids}; the conductor recorded at "
                       f"{_time(i['at'])} that it waits for the steward: {text}")
    for same, title in ((True, "The steward did answer, about the same cause:"),
                        (False, "Other answers of the steward, not recorded as about these "
                                "parks:")):
        if got := [a for a in rec.get("answers") or [] if a["same"] is same]:
            out.append(title)
            out += [f"- {a['id']}, {_time(a['at'])}, "
                    f"{', '.join(a['campaigns']) or 'no campaign'}: {a['text']}" for a in got]
    if rec.get("answers_more"):
        out.append(f"({rec['answers_more']} more answers not shown)")
    return "\n".join(out)


def _shown_answers(cfg, project, rec: dict) -> dict:
    """`{answers, answers_more}` of a `steward_silent` record (SPEC-0786 §3): the newest answers
    of its steward about the cause of a listed park, whatever their age, then other ones sent since
    the earliest listed park."""
    questions = _conductor_questions(cfg, project)
    graph = _graph(cfg, project, questions)
    wanted = set().union(*(keys for _, keys, _ in _listed(cfg, rec, questions, graph)))
    linked = {mid for ref, (_, keys, _) in _classes(graph, []).items() if keys & wanted
              for mid in graph["said"].get(ref, ())}
    since = min((t for p in _listed_parks(rec) if (t := _ts(p.get("at")))), default=None)
    same, other = [], []
    newest = sorted(_replies(cfg, project, questions)[-SCANNED:],
                    key=lambda r: (r[0], r[1].get("seq") or 0), reverse=True)
    for at, m, q in newest:
        about = m.get("id") in linked or bool(_about(cfg, m, q, questions, graph)[0] & wanted)
        if not about and since and at < since:
            continue
        named = [] if q and m.get("campaign_from") else _campaigns_of(m)
        (same if about else other).append({
            "id": m.get("id"), "at": m.get("ts"),
            "campaigns": named or (_campaigns_of(q) if q else []),
            "text": _one_line(m.get("text"))[:CUT], "same": about})
    shown = same[:SHOWN]
    shown += other[:min(SHOWN_OTHER, SHOWN - len(shown))]
    return {"answers": shown, "answers_more": len(same) + len(other) - len(shown)}


def _text(rec: dict) -> str:
    if "followed" in rec:
        return _followed_text(rec)
    listed = [rec["parks"][c] for c in rec["campaigns"]]
    asked = rec.get("asked")    # a `steward_asks` record, or one filed before SPEC-0778
    if not asked:               # the listed campaigns' questions only: a mail before a decision
        kept = [p["asked"] for p in listed if p.get("asked")]
        first = min((a for a in kept if "seq" in a), key=lambda a: a["seq"],
                    default=kept[0] if kept else None)
        asked = f"The conductor asked: {first['text'] if first else '(no question was mailed)'}"
    return "\n".join([rec["intro"], *(p["line"] for p in listed), asked])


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
    """The id of the steward's later `--needs-user no` message that ends the open `steward_asks`
    record, or None."""
    steward = rec.get("steward")
    listed = set(rec.get("campaigns") or [])
    asked = set(rec.get("questions") or [])
    questions = _conductor_questions(cfg, rec.get("project"))
    by_id = {q["id"]: q for q in questions}
    graph = _graph(cfg, rec.get("project"), questions)
    classes = _listed(cfg, rec, questions, graph)
    # SPEC-0783 §3: once a listed park is linked, a match by cause takes the listed parks' keys
    # too, and never ends a record that lists a park newer than the reply
    linked = any(holds for _, _, holds in classes)
    keys = {rec.get("cause_key")}
    if linked:
        keys = keys.union(*(k for _, k, _ in classes))
    for m in M.read_inbox(cfg, "conductor", after_seq=rec.get("after_seq") or 0):
        if m.get("from") != steward or m.get("needs_user") != "no":
            continue
        causes, own = _about(cfg, m, by_id.get(m.get("re")), questions, graph)
        if m.get("re") in asked or listed & own or (keys & causes and not (linked and any(
                not _since(m.get("ts"), p.get("at")) for p in _listed_parks(rec)))):
            return m["id"]
    return None


def _listed_parks(rec: dict) -> list[dict]:
    return [(rec.get("parks") or {}).get(c, {}) for c in rec.get("campaigns") or []]


def _listed(cfg, rec: dict, questions, graph) -> list[tuple]:
    """`(cause, keys, linked)` of each park the record lists."""
    return [got for cid, park in zip(rec.get("campaigns") or [], _listed_parks(rec))
            if (got := _park_cause(cfg, cid, park.get("at"), questions, graph))]


def _move(cfg, target, source) -> None:
    """Move the campaigns and question ids of the open record `source` into the open record
    `target`, then withdraw `source` without a mail (SPEC-0783 §4). The target is written first,
    so a tick that stops in between finishes on the next one."""
    moved = ESC.read(cfg, source)
    if moved.get("status") != "open":
        return

    def add(r):
        if r.get("status") != "open":
            raise ValueError(f"{target} is {r.get('status')}, not open")
        for cid in moved["campaigns"]:
            new = moved["parks"][cid]
            if cid not in r["campaigns"]:
                r["campaigns"].append(cid)
                r["parks"][cid] = new
            else:                                   # a mail replaces a decision's text
                entry = r["parks"][cid]
                if "asked" in entry and "seq" not in (entry["asked"] or {}) and new.get("asked"):
                    entry["asked"] = new["asked"]
        r["questions"] += [q for q in moved["questions"] if q not in r["questions"]]
        r["question"] = _text(r)
    ESC._mutate(cfg, target, add)
    ESC.withdraw(cfg, source, f"merged into {target}", BY, notify=False)


def _merge(cfg) -> None:
    """Make one record of each set of open records whose listed parks are in one cause class that
    holds a link: into the oldest `steward_asks`, else the oldest `steward_silent`. A
    `steward_asks` record is never merged away."""
    projects: dict = {}
    for rec in reversed(ESC.list_all(cfg, "open")):             # oldest first
        if rec.get("kind") in KINDS:
            projects.setdefault(rec.get("project"), []).append(rec)
    for project, recs in projects.items():
        if len(recs) < 2:
            continue
        try:
            questions = _conductor_questions(cfg, project)
            graph = _graph(cfg, project, questions)
            if not graph["edges"]:
                continue
            sets: list = []                             # (class keys, positions in `recs`)
            for n, rec in enumerate(recs):
                keys = set().union(*(k for _, k, holds in _listed(cfg, rec, questions, graph)
                                     if holds))
                if not keys:
                    continue
                hit = [s for s in sets if s[0] & keys]
                sets = [s for s in sets if not s[0] & keys]
                sets.append((keys.union(*(k for k, _ in hit)),
                             sorted([n, *(i for _, at in hit for i in at)])))
            for _, at in sets:
                found = [recs[i] for i in at]
                target = next((r for r in found if r.get("kind") == ASKS), found[0])
                for rec in found:
                    if rec is not target and rec.get("kind") == KIND:
                        _move(cfg, target["id"], rec["id"])
        except Exception as e:                                  # noqa: BLE001
            _failed(cfg, f"{project}/merge", e)


def _answered_parks(cfg, project, cids) -> dict:
    """`{cid: message id}` of the parked campaigns `cids` whose park a steward answer covers, with
    no question or `ask_steward` since (SPEC-0778 §3)."""
    rows = [_park_row(cfg, {**st, "id": c}) for c in cids
            if (st := ESC._campaign_state(cfg, c)) and st.get("state") == "PARKED"]
    _judge(cfg, project, rows)
    return {p["cid"]: p["answer"] for p in rows if p["answer"] and not p["asked_at"]}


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
    """Withdraw an open `steward_asks` record the steward ended; drop the campaigns that left the
    park, and from a `steward_silent` record those replaced or answered."""
    silent = rec.get("kind") == KIND
    if not silent and (mid := _answered_by(cfg, rec)):
        ESC.withdraw(cfg, rec["id"], f"{rec.get('steward')} answered ({mid})", BY)
        return
    listed = rec.get("campaigns") or []
    replaced = _replaced(cfg, rec) if silent else {}
    gone = [c for c in listed
            if c in replaced or _left(cfg, c, (rec.get("parks") or {}).get(c, {}).get("at"))]
    answered = _answered_parks(cfg, rec.get("project"),
                               [c for c in listed if c not in gone]) if silent else {}
    if gone or answered:
        why = sorted({replaced[c] for c in gone if c in replaced})
        if answered:
            why.append(f"{rec.get('steward')} answered ({', '.join(sorted(set(answered.values())))})")
        _drop(cfg, rec["id"], {*gone, *answered},
              "; ".join(why) or "no listed campaign is parked any more")


def _asked(p: dict) -> dict | None:
    """What a record keeps of the question about one park: the oldest mailed one, else the
    decision's text."""
    if p["questions"]:
        first = min(p["questions"], key=lambda m: m["seq"])
        return {"seq": first["seq"], "text": first["text"]}
    return {"text": p["asked"]} if p.get("asked") else None


def _entry(p: dict) -> dict:
    return {"at": p["parked_at"], "line": _line(p), "asked": _asked(p),
            "unanswered": p["unanswered"]}


def _lists(rec: dict, p: dict) -> bool:
    """`rec` lists this very park: the same campaign and park time."""
    return p["cid"] in (rec.get("campaigns") or []) \
        and (rec.get("parks") or {}).get(p["cid"], {}).get("at") == p["parked_at"]


def _join(cfg, esc_id, members) -> None:
    """Add `members` and their question ids to an open record; no second notification."""
    def add(r):
        if r.get("status") != "open":
            raise ValueError(f"{esc_id} is {r.get('status')}, not open")
        for p in members:
            if p["cid"] not in r["campaigns"]:
                r["campaigns"].append(p["cid"])
                r["parks"][p["cid"]] = _entry(p)
            else:                                       # a first mail replaces a decision's text
                entry, new = r["parks"][p["cid"]], _asked(p)
                if "asked" in entry and "seq" not in (entry["asked"] or {}) and new:
                    entry["asked"] = new
                entry["unanswered"] = p["unanswered"]
            r["questions"] += [m["id"] for m in p["questions"] if m["id"] not in r["questions"]]
        r["question"] = _text(r)
    ESC._mutate(cfg, esc_id, add)


def _file(cfg, project, cause, members) -> None:
    steward = f"{M._STEWARD}{project}"
    members = sorted(members, key=lambda p: (_ts(p["asked_at"]), p["cid"]))
    asked_at = members[0]["asked_at"]
    mails = sorted((m for p in members for m in p["questions"]), key=lambda m: m["seq"])
    mail = next((m for m in mails if m.get("options")), None)
    options = list(mail["options"]) if mail else list(DEFAULT_OPTIONS)
    extra = {
        "campaigns": [p["cid"] for p in members], "cause_key": cause, "steward": steward,
        "asked_at": asked_at, "questions": list(dict.fromkeys(m["id"] for m in mails)),
        "parks": {p["cid"]: _entry(p) for p in members},
        "followed": E.reader_holder(cfg, f"mailbox:{steward}") is not None}
    extra.update(_shown_answers(cfg, project, extra))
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
    open_asks = [r for r in reversed(ESC.list_all(cfg, "open"))       # oldest first
                 if r.get("kind") == ASKS and r.get("project") == project]

    def home(p):
        """The oldest open record that lists this very park, or None."""
        return next((r for r in open_asks if _lists(r, p)), None)

    def member(cid):
        st = states.get(cid) or store.read_state(cfg, cid)
        park = st.get("park") or {}
        _, parked_at = _parked_at(cfg, st)
        mine = [q for q in questions
                if cid in _campaigns_of(q) and _since(q.get("ts"), parked_at)]
        pending = (rows.get(cid) or {}).get("questions") or []
        node = _park_node(cfg, cid, now, mine) or {
            "seq": None, "key": cause_of(park.get("reason"), park.get("detail")), "slug": False}
        return {**node, "cid": cid, "parked_at": parked_at, "reason": park.get("reason"),
                "detail": park.get("detail"), "questions": pending}

    # one set of classes for the named parks and the project's waiting ones (SPEC-0783 §2)
    pool = {**{c: member(c) for c in cids},
            **{c: p for c, p in rows.items() if p["project"] == project}}
    classes = _classes(_graph(cfg, project, questions), pool.values())

    def cause_in(p):
        return classes[(p["cid"], p["seq"])][0]

    def classed(cid):
        cause, keys, _ = classes[(cid, pool[cid]["seq"])]
        return {**member(cid), "cause": cause, "keys": keys}

    groups: dict = {}
    for cid in cids:
        if not ESC.open_for(cfg, cid):
            p = classed(cid)
            groups.setdefault(p["cause"], []).append(p)
    for cause, members in groups.items():
        have = {p["cid"] for p in members}
        members += [classed(p["cid"]) for p in rows.values()
                    if p["project"] == project and p["asked_at"] and cause_in(p) == cause
                    and p["cid"] not in have and not ESC.open_for(cfg, p["cid"])]
    out = {"escalations": [], "covered_by": None, "covered_campaigns": []}
    if groups and (named := _named_record(cfg, text)):
        out.update(covered_by=named,
                   covered_campaigns=[p["cid"] for ms in groups.values() for p in ms])
        return out
    replied = next((q for q in questions if q["id"] == re_), None)
    said = f"{steward} says: {text}"
    # SPEC-0778 §3: a group joins the oldest record that lists a park of its class or has one of
    # its keys; a listed park stays in its record, which a reply that names it still reaches
    targets: dict = {}                  # record id or new cause -> (record, cause, {cid: park})
    for cause, members in groups.items():
        of_class = [p for p in pool.values() if cause_in(p) == cause]
        same = next((r for r in open_asks if r.get("cause_key") in members[0]["keys"]
                     or any(_lists(r, p) for p in of_class)), None)
        for p in members:
            listing = home(p)
            if listing and listing is not same and p["cid"] not in cids:
                continue                # only pending, and already with the human elsewhere
            rec = listing or same
            key, stored = (rec["id"], rec.get("cause_key")) if rec else (cause, cause)
            targets.setdefault(key, (rec, stored, {}))[2][p["cid"]] = p
    for rec, cause, members in targets.values():
        out["escalations"].append(_file_asks(cfg, project, cause, list(members.values()), rec,
                                             said, now, replied, options, recommend))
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


def _refresh(cfg, rows: dict) -> None:
    """Make the data of the open records with `followed` current (SPEC-0786 §4): the pending asks
    of their listed parks, as `rows` has them, and the steward's answers. A record is written only
    when one of them changed; nothing is filed, mailed or notified."""
    for rec in ESC.list_all(cfg, "open"):
        if rec.get("kind") != KIND or "followed" not in rec:
            continue
        try:
            answers = _shown_answers(cfg, rec.get("project"), rec)
            pending = {c: p["unanswered"] for c in rec["campaigns"]
                       if (p := rows.get(c)) and p["asked_at"]}
            if all(rec[k] == v for k, v in answers.items()) and all(
                    rec["parks"][c].get("unanswered") == v for c, v in pending.items()):
                continue

            def update(r):
                if r.get("status") != "open":
                    raise ValueError(f"{r['id']} is {r.get('status')}, not open")
                for cid in set(r["campaigns"]) & set(pending):
                    r["parks"][cid]["unanswered"] = pending[cid]
                r.update(answers)
                r["question"] = _text(r)
            ESC._mutate(cfg, rec["id"], update)
        except Exception as e:                                  # noqa: BLE001
            _failed(cfg, rec["id"], e)


def tick(cfg, now=None) -> None:
    """Once per runner tick, outside any item lock: prune and withdraw, then join or file, then
    refresh the records' text. A failure is journaled and retried on the next tick."""
    now = now or dt.datetime.now().astimezone()
    try:
        for rec in records(cfg):
            if rec.get("status") == "open":
                try:
                    _settle(cfg, rec)
                except Exception as e:                      # noqa: BLE001
                    _failed(cfg, rec["id"], e)
        _merge(cfg)                                             # SPEC-0783 §4
        listed = store.list_campaigns(cfg)
        if not any(st.get("state") == "PARKED" for st in listed):
            return
        all_records = ESC.list_all(cfg)
        rows = parks(cfg, listed, all_records)
        # `steward_asks` first: a later campaign of the cause joins it (SPEC-0769); then the oldest
        open_recs = sorted((r for r in reversed(all_records)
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
            mine = [r for r in open_recs if r.get("project") == project]
            of_class = [p for p in rows.values()
                        if p["project"] == project and p["cause"] == cause]
            same = next((r for r in mine if r.get("cause_key") in members[0]["keys"]
                         or any(_lists(r, p) for p in of_class)), None)
            for r in mine:          # a park already listed stays in its record
                news = [p for p in members if (r is same and p["cid"] not in covered)
                        or (_lists(r, p)
                            and {m["id"] for m in p["questions"]} - set(r["questions"]))]
                if news:
                    _join(cfg, r["id"], news)
            if same:
                continue
            fresh = [p for p in members if p["cid"] not in covered]
            deadline = due.get((project, cause))
            if fresh and deadline and now >= deadline:
                _file(cfg, project, cause, fresh)
        except Exception as e:                              # noqa: BLE001
            _failed(cfg, f"{project}/{cause}", e)
    try:
        _refresh(cfg, rows)
    except Exception as e:                                  # noqa: BLE001
        _failed(cfg, "refresh", e)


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
