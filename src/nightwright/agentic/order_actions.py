"""SPEC-0760: what follows a late order: the recorded actions, the latenesses the conductor still
owes one, filing an unfiled part and the lines to the human. It records and tells; it changes no
campaign, gate, hold, cap, wait or setting."""
from __future__ import annotations

import datetime as dt
import logging

from .. import specmeta as SM
from . import escalations as ESC
from . import events as E
from . import mailbox as M
from . import order_late as OL
from . import orders as O
from . import queue as Q
from . import remainders as RMD
from . import store

UNACTED_S = 600
QUEUE_OWNS_REASONS = ("red_main", "merge_held", "runner_restart")

log = logging.getLogger("orders")


# ---- actions -------------------------------------------------------------------------------------

def _records(doc: dict, event_id: int) -> list:
    """`(order, state, record)` of each lateness of that event, none when it has ended. One
    `not_served` event is the lateness of every unserved part (SPEC-0761)."""
    return [(order, rec, record) for order in doc["orders"]
            for rec in (order.get("late_state") or {}).values()
            for record in rec.get("records") or [] if record.get("event") == event_id]


def _record(doc: dict, event_id: int):
    """The first of `_records`, else None."""
    return next(iter(_records(doc, event_id)), None)


def act(cfg, event_id: int, text: str, *, queue_owns: bool = False, by: str = "human",
        now: str | None = None) -> dict:
    """Record what was done about the `order_late` event `event_id`; returns the `order_action`
    event. ValueError when refused, and then nothing is written."""
    if not O.enabled(cfg):
        raise O._off()
    text = (text or "").strip()
    if not text:
        raise ValueError("the action text is blank")
    now = now or store.now_iso()
    with O._lock(cfg):
        event = E.read_id(cfg, event_id)
        if not event or event.get("type") != "order_late":
            raise ValueError(f"event {event_id} is not an order_late event")
        data = event.get("data") or {}
        doc = O.load(cfg) or {"orders": []}
        found = _records(doc, event_id)
        if queue_owns:
            _own(_record(doc, event_id), data.get("reason"), now)
        for _, _, record in found:
            record["actions"].append({"at": now, "by": by, "action": text,
                                      "queue_owns": queue_owns})
        # the event first, all or none: a held events lock writes nothing
        out = E.append_all(cfg, [("order_action", {
            "by": by, "campaign": event.get("campaign"), "spec_id": event.get("spec_id"),
            "project": event.get("project"),
            "data": {**{k: data.get(k) for k in ("order", "part", "reason", "subject")},
                     "late_event": event_id, "by": by, "action": text, "queue_owns": queue_owns,
                     "ended": not found}})])[0]
        if found:
            O._save(cfg, doc)
    return out


def _own(found, reason, now: str) -> None:
    """`--queue-owns`: set `owns_until` on a current lateness, once until the part progresses."""
    if reason not in QUEUE_OWNS_REASONS:
        raise ValueError(f"--queue-owns is for {', '.join(QUEUE_OWNS_REASONS)}, not {reason}")
    if not found or not any(r is found[2] for _, _, r in OL.latenesses(found[0])):
        raise ValueError("--queue-owns: this lateness is not current")
    _, rec, record = found
    used = rec.setdefault("owns_used", [])
    if reason in used:
        raise ValueError(f"--queue-owns was already used for {reason} on this part; "
                         "act on it")
    used.append(reason)
    until = dt.datetime.fromisoformat(now) + dt.timedelta(seconds=OL.OWNS_S)
    record["owns_until"] = until.isoformat(timespec="seconds")


# ---- what the conductor still owes ---------------------------------------------------------------

def unacted(cfg, now: dt.datetime) -> list[dict]:
    """The `late_orders` rows of a ping, oldest first: current latenesses at least 600 s old with
    no action, or only a `--queue-owns` that expired. One row per event."""
    if not O.enabled(cfg):
        return []
    rows = {}
    for order in (O.load(cfg) or {}).get("orders") or []:
        for part, _, record in OL.latenesses(order):
            since, until = OL._ts(record["fired_at"]), OL._ts(record.get("owns_until"))
            age = (now - since).total_seconds()
            acts = record.get("actions") or []
            if age < UNACTED_S or any(not a.get("queue_owns") for a in acts) \
                    or (acts and until and now < until):
                continue
            rows.setdefault(record["event"], {"event": record["event"], "order": order["ref"], "part": part["id"],
                         "reason": record["key"][0], "subject": record["key"][1],
                         "age_s": int(age), "campaign": part["campaign"],
                         "project": part["project"] or order["project"]})
    return sorted(rows.values(), key=lambda r: (-r["age_s"], r["event"] or 0))


# ---- filing --------------------------------------------------------------------------------------

def file(cfg, ref: str, *, title: str | None = None, now: str | None = None) -> dict:
    """File the unfiled part of the open order `ref` as an idea, or report the one it has:
    `{idea, order, spec, line}`, `line` the tracked form to write into the spec."""
    if not O.enabled(cfg):
        raise O._off()
    now = now or store.now_iso()
    with O._lock(cfg), Q.read_once(reuse_parsed=True):
        world, doc = O._refresh(cfg, now)
        hits = [o for o in O._matching(doc, ref) if O._is_open(o)]
        if not hits:
            raise ValueError(f"no open order {ref!r}")
        if len(hits) > 1:
            raise ValueError(f"{ref} names {len(hits)} orders; pass the order's ref")
        order, lines = hits[0], {}
        O._expand(world, order["members"], lines)
        line = _pick(order["ref"], list(lines.values()), title)
        if line["entry"] is None:
            raise ValueError(f"malformed line in {line['spec']}: {line['title']}")
        front = world.specs[line["project"]][line["spec"]][0]
        idea = RMD.file_line(cfg, line["project"], line["spec"], front, line["entries"],
                             line["entry"]["title"])
    entry = line["entry"]
    tracked = (f"- [ ] existing {idea} — {line['title']}" if line["breakdown"]
               else f"- {idea} — {entry['title']} — {entry['scope']}")
    return {"idea": idea, "order": order["ref"], "spec": line["spec"], "line": tracked}


def _pick(ref: str, lines: list, title: str | None) -> dict:
    if title:
        key = SM._title_key(title)
        hits = [line for line in lines if line["key"] == key]
        if not hits:
            raise ValueError(f"order {ref} has no unfiled part titled {title!r}")
    else:
        hits = [line for line in lines if not line["idea"]] or lines
        if not hits:
            raise ValueError(f"order {ref} has no unfiled part")
    if len(hits) > 1:
        names = "; ".join(f"{h['title']} ({h['spec']})" for h in hits)
        raise ValueError(f"order {ref} has several unfiled parts, pass --title: {names}"
                         if not title else f"{title!r} is ambiguous: {names}")
    return hits[0]


# ---- lines to the human --------------------------------------------------------------------------

def due_lines(doc: dict, events: list, now: dt.datetime) -> list[tuple[str, str, str]]:
    """`(order, project, text)` of the lines this evaluation owes; sets `late_told` on each
    order (the reason of the line sent, kept until it has no current lateness)."""
    out = [(e["data"]["order"], e["project"], f"{e['data']['order']} is live")
           for e in events if e["type"] == "order_live"]
    fired_at = now.isoformat(timespec="seconds")
    # SPEC-0761: an outage is reported once, so only the order its event names gets a line for it
    outage = {e["id"]: e["data"]["order"] for e in events
              if e["type"] == "order_late" and e["data"]["reason"] == "not_served"}
    for order in doc["orders"]:
        try:
            current = list(OL.latenesses(order))
            if not current:
                order.pop("late_told", None)
                continue
            raised = [(rec["late"]["since"], record["key"][0], part)
                      for part, rec, record in current if record["fired_at"] == fired_at
                      and outage.get(record.get("event"), order["ref"]) == order["ref"]]
            if not raised:
                continue
            human = sorted((r for r in raised if r[1] == "waiting_human"), key=lambda r: r[0])
            told = order.get("late_told")
            if told and not (human and told != "waiting_human"):
                continue
            since, reason, part = human[0] if human else min(raised, key=lambda r: r[0])
            minutes = max(0, int((now - OL._ts(since)).total_seconds() // 60))
            order["late_told"] = reason
            out.append((order["ref"], order["project"],
                        f"{order['ref']} is late: {part['id']} {reason} for {minutes} min. "
                        f"Next: {OL.ACTIONS[reason]}"))
        except Exception:                               # noqa: BLE001 - one order, one line
            log.exception("order %s: no line", order.get("ref"))
    return out


def send_lines(cfg, lines: list) -> None:
    """Each line to the notifier and to the project's steward mailbox; a failing channel is
    logged and stops neither the other nor the caller."""
    for ref, project, text in lines:
        try:
            got = ESC.notify(cfg, {"id": ref, "question": text}, title=f"nw: order {ref}",
                             urgency="normal")
            if got.get("error"):
                log.warning("order %s: notification failed: %s", ref, got["error"])
        except (Exception, SystemExit):                 # noqa: BLE001
            log.exception("order %s: notification failed", ref)
        try:
            M.send(cfg, to=f"steward:{project}", frm="conductor", text=text, kind="info")
        except (Exception, SystemExit):                 # noqa: BLE001
            log.exception("order %s: steward mail failed", ref)
