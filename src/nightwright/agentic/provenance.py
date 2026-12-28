"""SPEC-0669: who set each `after` wait and priority, and why; and the one rule for what an
automatic writer may not change. Pure: campaign states in, records and booleans out."""
from __future__ import annotations

import datetime as dt

PRIORITY_DEFAULT = 3
#: the keys a record adds to an `after` entry (`source` only on entries)
ENTRY_KEYS = ("by", "at", "why", "for_human", "source")
SOURCE_OPTION = "option"            # `--after` or `nw queue after`
SOURCE_IDEA_AFTER = "idea_after"    # an idea's `:AFTER:` property


def ordered(rec: dict) -> dict | None:
    """SPEC-0701: the campaign's `ordered` record for a command relaying a person's order, else
    None. `at` is taken to the microsecond: it tells one command from the next."""
    if not rec.get("for_human"):
        return None
    return {"by": rec.get("by"), "at": dt.datetime.now().astimezone().isoformat(),
            "why": rec.get("why")}


def record(by, *, at, why=None, for_human=False) -> dict:
    return {"by": by, "at": at, "why": why or None, "for_human": bool(for_human)}


def locked(rec) -> bool:
    """True when the value was set by a person, on a person's behalf, from an idea's `:AFTER:`,
    or before records existed (no `by`)."""
    rec = rec if isinstance(rec, dict) else {}
    by = rec.get("by")
    return (not by or by == "human" or bool(rec.get("for_human"))
            or rec.get("source") == SOURCE_IDEA_AFTER)


def ordered_wait(rec) -> bool:
    """SPEC-0818: whether the human ordered this wait. An `:AFTER:` property alone is not an
    order (agents and filers write it too), nor is a record from before `by`."""
    rec = rec if isinstance(rec, dict) else {}
    return bool(rec.get("for_human")) or (rec.get("by") == "human"
                                          and rec.get("source") == SOURCE_OPTION)


def for_human(state: dict) -> bool:
    """SPEC-0749: whether a person ordered this campaign: it has the `ordered` record, or its
    priority or one of its waits was set on a person's behalf (records from before SPEC-0701)."""
    records = [state.get("priority_set"), *(state.get("after") or [])]
    return bool(state.get("ordered")) or any(
        isinstance(r, dict) and r.get("for_human") for r in records)


def any_for_human(entries) -> bool:
    """Whether one of the queue order facts' campaign entries is `for_human`."""
    return any(e.get("for_human") for e in entries)


def priority_locked(state: dict) -> bool:
    if "priority_set" in state:
        rec = state["priority_set"]
        return rec is not None and locked(rec)
    # queued before SPEC-0669: any priority someone moved off the default
    return state.get("priority", PRIORITY_DEFAULT) != PRIORITY_DEFAULT


def _names(campaign) -> set[str]:
    """The ids `campaign` (a state, or a bare ref for a prerequisite without one) goes by."""
    if not isinstance(campaign, dict):
        return {str(campaign).upper()} if campaign else set()
    ids = (campaign.get("id"), campaign.get("spec_id"), (campaign.get("idea") or {}).get("id"))
    return {str(i).upper() for i in ids if i}


def _naming(records, names: set[str]) -> list:
    """The `after` entries / `after_removed` records whose ref is one of `names`."""
    out = []
    for e in records or ():
        e = e if isinstance(e, dict) else {"ref": e}       # a legacy bare-string entry
        if str(e.get("ref") or "").upper() in names:
            out.append(e)
    return out


def edit_locked(campaign: dict, waited_on, edit: str) -> bool:
    """Whether an automatic writer must leave this change alone. `edit`: `priority` (of
    `campaign`; `waited_on` unused), `remove_wait` or `add_wait` of "`campaign` waits after
    `waited_on`" (a campaign state, or a bare ref)."""
    if edit == "priority":
        return priority_locked(campaign)
    if edit == "remove_wait":
        return any(locked(e) for e in _naming(campaign.get("after"), _names(waited_on)))
    if edit == "add_wait":
        other = waited_on if isinstance(waited_on, dict) else {}
        hits = (_naming(campaign.get("after_removed"), _names(waited_on))
                + _naming(other.get("after_removed"), _names(campaign)))
        return any(locked(r) for r in hits)
    raise ValueError(f"unknown edit {edit!r}")
