"""SPEC-0751: the record of the queue order results, `<data_dir>/ordering.json`: what is open,
applied, dismissed or expired; applying and dismissing them; and the tick's refresh.

SPEC-0809: for the projects in mode `auto` the tick also applies the eligible suggestions, as
`by: ordering`. `changes` lists what it changed; every refresh compares those with the campaigns,
and `undo` takes them back.

SPEC-0837: `removed` holds, for each wait others removed, the files the two had in common then. The
tick also runs the pass while a campaign holds a wait ordering wrote, to remove a lapsed one.

SPEC-0886: `measure` holds what ordering waits cost. A refresh stores what accounting needs, and
each tick adds the time since the last one from it.

Every write is atomic and made while holding the exclusive `flock` on `<data_dir>/ordering.lock`,
held from before the facts are read. That lock is taken before any item lock or the events lock,
never inside them."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path

from . import decisions as D
from . import events as E
from . import gitops as git
from . import order_hand as OH
from . import ordering as O
from . import ordering_facts as F
from . import ordering_history as H
from . import ordering_scout as SC
from . import provenance as PV
from . import queue as Q
from . import remainders as RM
from . import store
from . import waits as W
from .ordering import AUTO_BY

SCHEMA = "nw.queue.order_record.v1"
RECORD = "ordering.json"
LOCK = "ordering.lock"
EVENT = "order_suggested"
WAIT_EDITS = ("add_wait", "drop_wait")
STATUSES = ("open", "applied", "dismissed", "expired")
UNREADABLE = "order record unreadable"
CHANGE_STATUSES = ("pending", "made", "undone", "dismissed", "replaced")
MAX_CHANGES = 10                        # per automatic pass
MAX_TICK_S = 300                        # SPEC-0886: the most one tick adds to the measured time
MEASURED = ("waited_s", "empty_s", "empty_clock_s", "avoided", "unrated")
UNDOABLE = ("QUEUED", "PARKED")         # whose changes are listed and can be undone
#: how the automatic mode writes: nothing it writes is locked (`provenance.locked`)
_AUTO = {"named": False, "by": AUTO_BY, "why": None, "for_human": False}
#: the facts of a campaign that decide a wait edit
_WAIT_BASIS = ("spec_id", "text", "diff", "added", "named", "scout_files", "depends_on")


class RecordError(ValueError):
    """The record cannot be parsed. It is never overwritten."""


class _Locked(ValueError):
    """A person set the priority or the wait an edit would replace, and the caller named no id."""


# ---- the file -----------------------------------------------------------------------------

def record_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / RECORD


def load(cfg) -> dict:
    """The record, an empty one when there is no file; RecordError when it cannot be parsed."""
    path = record_path(cfg)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(rec, dict) and rec.get("schema") == SCHEMA
                and isinstance(rec.get("watched"), list)
                and isinstance(rec.get("entries"), dict)
                and all(isinstance(e, dict) and e.get("status") in STATUSES
                        and isinstance(e.get("result"), dict)
                        for e in rec["entries"].values())
                and isinstance(rec.get("changes", []), list)
                and isinstance(rec.get("removed", {}), dict)
                and all(isinstance(v, list) for v in rec.get("removed", {}).values())
                and all(isinstance(c, dict) and c.get("status") in CHANGE_STATUSES
                        and all(isinstance(c.get(k), str) for k in ("id", "campaign", "edit"))
                        and isinstance(c.get("added"), list)
                        for c in rec.get("changes", []))):
            raise ValueError(f"not an {SCHEMA} record")
    except FileNotFoundError:
        return {"schema": SCHEMA, "key": None, "watched": [], "entries": {}}
    except (OSError, ValueError, RecursionError) as e:
        raise RecordError(f"{UNREADABLE}: {path}: {e}") from None
    return rec


def _save(cfg, rec: dict) -> None:
    store._atomic_write(record_path(cfg), json.dumps(rec, indent=2, ensure_ascii=False) + "\n")


@contextmanager
def _locked(cfg, wait: bool = True):
    """Hold the record's lock; yields False, without it, when not `wait` and it is held."""
    path = Path(cfg["data_dir"]) / LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)                                    # closing releases the lock


# ---- merging a computation ----------------------------------------------------------------

def merge(entries: dict, found: dict, now: str) -> tuple[dict, list[str]]:
    """`(entries, new ids)`: a computation's `suggestions` and `notices` merged into the record's
    entries. Pure. Entries are never removed, and only a result with no entry yet is new."""
    current = {r["id"]: (kind, r)
               for kind, key in (("suggestion", "suggestions"), ("notice", "notices"))
               for r in found[key]}
    out, new = {}, []
    for rid, entry in entries.items():
        status = entry["status"]
        kind, result = current.get(rid, (entry.get("kind"), entry.get("result")))
        if status != "dismissed":
            if rid in current:
                status = "open"
            elif status == "open":
                status = "expired"
        changed = status != entry["status"]
        out[rid] = {**entry, "status": status, "kind": kind, "result": result,
                    **({"changed_at": now} if changed else {}),
                    **({"by": None} if changed and status == "open" else {})}
    for rid, (kind, result) in current.items():
        if rid not in out:
            out[rid] = {"status": "open", "kind": kind, "result": result, "first_seen": now,
                        "changed_at": now, "by": None}
            new.append(rid)
    return out, new


def dismissed(rec: dict) -> set[str]:
    return {rid for rid, e in rec["entries"].items() if e["status"] == "dismissed"}


def compute(cfg, rec: dict | None, *, progress=None) -> tuple[dict, dict]:
    """`(facts, computation)` now, without the results `rec` has as dismissed. Brings `rec`'s
    removal baselines up to date; with no `rec` they are taken now."""
    facts, schedule = F.gather(cfg, progress=progress)
    facts["dismissed"] = dismissed(rec) if rec else set()
    known = (rec or {}).get("removed") or {}
    if facts["campaigns"]:              # none when every mode is off: the baselines are kept
        known = O.baselines(facts, known)
    facts["removed"] = known
    if rec is not None:
        rec["removed"] = known
    return facts, O.compute(facts, schedule)


# ---- refresh ------------------------------------------------------------------------------

def _head(root, base) -> str:
    if not root or not Path(root).is_dir():
        return ""
    return git.git(root, "rev-parse", "--verify", "-q", f"{base}^{{commit}}",
                   check=False).stdout.strip()


def change_key(cfg, watched=()) -> str:
    """A hash of what moves the results and is cheap to read: the settings, the live campaigns,
    the split records of those and of `watched`, the base branch heads and the order scout's
    answers (SPEC-0757)."""
    agentic = (cfg or {}).get("agentic") or {}
    live = sorted(store.list_campaigns(cfg), key=lambda s: s["id"])
    needs = [Q.needs_claude(st) for st in live]        # SPEC-0886: the stored slot counts
    rows, bases, merged_base = [], set(), {}
    for st in live:
        project = st.get("project") or Q.INTERNAL_PROJECT
        if project not in merged_base:
            merged_base[project] = F._merge_settings(cfg, project)[0]
        repo = st.get("repo") or {}
        bases.add((str(repo.get("root") or ""),
                   str(merged_base[project] or repo.get("base") or "main")))
        rows.append([st["id"], st.get("state"), Q._priority(st), st.get("priority_set"),
                     st.get("after"), st.get("after_removed"), RM._spec_id(st),
                     Q._idea_id_of(st), st.get("place")])     # SPEC-0809: a move or its undo
    parts = []
    for cid in sorted({s["id"] for s in live} | {str(w) for w in watched}):
        try:
            raw = (store.campaign_dir(cfg, cid) / RM.RECORD).read_bytes()
        except FileNotFoundError:
            continue
        parts.append([cid, hashlib.sha256(raw).hexdigest()])
    blob = json.dumps([agentic.get("ordering"), agentic.get("project_ordering"), rows, parts,
                       Q.slots_for(cfg), needs,
                       [[root, base, _head(root, base)] for root, base in sorted(bases)],
                       SC.answers(cfg)],
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _refresh_locked(cfg, progress=None) -> dict:
    """Compute, merge, append the events, then write the record (a crash between the last two
    repeats an event; none is lost). The caller holds the lock."""
    rec = load(cfg)
    _guarded(cfg, _accrue, cfg, rec)               # SPEC-0886: from what was stored until now
    key = change_key(cfg, rec["watched"])          # before the facts: a later change shows
    recovered = _reconcile(cfg, rec)               # before computing: what it dismisses counts
    facts, found = compute(cfg, rec, progress=progress)
    rec["entries"], new = merge(rec["entries"], found, store.now_iso())
    rec["key"], rec["watched"] = key, sorted(facts["campaigns"])
    rec.setdefault("removed", {})
    _guarded(cfg, _remeasure, cfg, rec, facts, found)
    for rid in new:
        result = rec["entries"][rid]["result"]
        target = facts["campaigns"].get(result["target"]) or {}
        E.append(cfg, EVENT, campaign=result["target"], spec_id=target.get("spec_id"),
                 project=result["project"], by="nw",
                 data={"result_id": rid, "rule": result["rule"],
                       "kind": rec["entries"][rid]["kind"], "other": result["other"],
                       "reason": result["reason"]})
    _save(cfg, rec)
    for change in recovered:
        _decide(cfg, change, "ordering.apply", "queue", change["reason"], edit_text(change))
    return {"record": rec, "found": found, "facts": facts,
            "problems": facts.get("problems") or [], "new": new}


def refresh(cfg, *, wait: bool = True, progress=None) -> dict | None:
    """Bring the record up to date; None when not `wait` and the lock is held."""
    with _locked(cfg, wait) as held:
        return _refresh_locked(cfg, progress) if held else None


def on_tick(cfg, pool, progress=None) -> None:
    """The runner's refresh: only when the change key moved, never waiting for the lock, never
    raising. A key that failed is kept on the pool and not tried again. While a project is in
    mode `auto`, or a QUEUED campaign holds a wait ordering keeps (SPEC-0837), the automatic pass
    (SPEC-0809) runs under the same lock, and the tick also refreshes until a pass is complete for
    this key. After a refresh the runner may start an
    order scout call (SPEC-0757), outside the lock."""
    key = ""
    try:
        _guarded(cfg, _measure_tick, cfg)           # SPEC-0886: also when nothing changed
        try:
            rec = load(cfg)
        except RecordError:
            rec = None                              # the refresh raises it, once per key
        key = change_key(cfg, rec["watched"] if rec else ())
        passes = _any_auto(cfg) or _any_own_wait(cfg)
        if key == pool.ordering_failed or (
                rec and "removed" in rec            # SPEC-0837: an older record is computed anew
                and key == rec.get("key") and (not passes or key == rec.get("auto_key"))):
            return
        with _locked(cfg, wait=False) as held:
            done = _refresh_locked(cfg, progress) if held else None
            if done and passes:
                done = _auto_pass(cfg, done, progress)
        if done and pool.runner_since:              # a one-shot tick would not outlive the call
            SC.start(cfg, done["facts"])
    except Exception as e:                          # noqa: BLE001 — never let it cost the tick
        if key != pool.ordering_failed:
            _journal_failed(cfg, e)
        pool.ordering_failed = key


def _journal_failed(cfg, e: Exception) -> None:
    Q.journal(cfg, "ordering_failed", error=f"{type(e).__name__}: {e}")


# ---- measuring (SPEC-0886) ----------------------------------------------------------------

def _guarded(cfg, fn, *args) -> None:
    """A measurement failure is journaled and costs the caller nothing."""
    try:
        fn(*args)
    except Exception as e:                          # noqa: BLE001
        _journal_failed(cfg, e)


def _measure_tick(cfg) -> None:
    with _locked(cfg, wait=False) as held:
        if not held:
            return
        try:
            rec = load(cfg)
        except RecordError:
            return                                  # the refresh reports it
        if _accrue(cfg, rec):
            _save(cfg, rec)


def _day(measure: dict, project: str, at: float) -> dict:
    day = date.fromtimestamp(at).isoformat()
    return measure.setdefault("days", {}).setdefault(project, {}).setdefault(
        day, dict.fromkeys(MEASURED, 0))


def _accrue(cfg, rec: dict) -> bool:
    """Add the time since the last tick to what the stored waits cost; whether `rec` changed.
    Nothing is added under a usage limit, since the queue then admits nothing."""
    measure = rec.get("measure")
    if not measure or not measure.get("waits"):
        return False
    now = time.time()
    seconds = max(0.0, min(now - (measure.get("last") or now), MAX_TICK_S))
    measure["last"] = now
    if W.holding_period(W.load_periods(cfg), datetime.fromtimestamp(now).astimezone()):
        return True
    empty = max(0, measure.get("free_slots", 0) - measure.get("slot_items", 0))
    held = {w["campaign"]: w["project"] for w in measure["waits"] if w["only_own"]}
    idle = set()
    for i, cid in enumerate(sorted(held)):
        row = _day(measure, held[cid], now)
        row["waited_s"] += seconds
        if i < empty:
            row["empty_s"] += seconds
            idle.add(held[cid])
    for project in idle:
        _day(measure, project, now)["empty_clock_s"] += seconds
    if idle:
        clock = measure.setdefault("clock", {})
        day = date.fromtimestamp(now).isoformat()
        clock[day] = clock.get(day, 0) + seconds
    return True


def _own_waits(facts: dict) -> list[dict]:
    """The own waits in force on QUEUED campaigns, as `_accrue` and the avoided count need them."""
    campaigns = facts["campaigns"]
    if not campaigns:
        return []
    files = O._files(facts)
    prints = {cid: O.footprint(campaigns[cid], parts) for cid, parts in files.items()}
    out = []
    for cid, entry in campaigns.items():
        if entry.get("state") != "QUEUED":
            continue
        after = O._after_nodes(campaigns, entry)
        own = {a["ref"] for a in entry.get("after") or [] if O.own_wait(a) and after.get(a["ref"])}
        only = (not any(found for ref, found in after.items() if ref not in own)
                and not O._dep_nodes(campaigns, entry))
        for ref in sorted(own):
            nodes = sorted(after[ref])
            shared = set().union(*(prints[cid][0] & prints[n][0]
                                   for n in nodes if n in prints and cid in prints))
            known = (((facts.get("history") or {}).get(entry["project"]) or {}).get("files")
                     or {})
            rates = [known[p]["conflicts"] / known[p]["samples"] for p in shared
                     if p in known and known[p]["samples"] >= O.CHEAP_SAMPLES]
            out.append({"campaign": cid, "ref": ref, "project": entry["project"], "on": nodes,
                        "files": sorted(shared), "rate": max(rates, default=None),
                        "only_own": only,
                        "shared_only": all(O._shared_only(facts, files, prints, cid, n)
                                           for n in nodes)})
    return out


def _state_of(cfg, cid: str):
    try:
        return store.read_state(cfg, cid).get("state")
    except (ValueError, OSError):
        return None


def _remeasure(cfg, rec: dict, facts: dict, found: dict) -> None:
    """Store what accounting needs from fresh facts, count the waits that ended with a merge and
    the cheap pairs that are in flight together."""
    measure = rec.get("measure") or {}
    now = time.time()
    waits = _own_waits(facts)
    current = {(w["campaign"], w["ref"]) for w in waits}
    for w in measure.get("waits") or ():
        if ((w["campaign"], w["ref"]) in current or not w["shared_only"]
                or _state_of(cfg, w["campaign"]) == "ABANDONED"      # it never ran
                or not all(_state_of(cfg, n) == "MERGED" for n in w["on"])):
            continue
        row = _day(measure, w["project"], now)
        if w["rate"] is None:
            row["unrated"] += 1
        else:
            row["avoided"] += w["rate"]
    together = measure.get("together") or {}
    for notice in found["notices"]:
        if notice.get("cheap"):
            together.setdefault(" ".join(sorted(notice["cheap"])),
                                {"project": notice["project"], "pair": notice["cheap"],
                                 "files": notice["files"], "at": None})
    for row in together.values():
        if row["at"] is None and all(
                _state_of(cfg, c) not in (None, "QUEUED", "MERGED", "ABANDONED")
                for c in row["pair"]):
            row["at"] = now
    if not (measure or waits or together):
        return                                      # a record with nothing measured stays as is
    measure.update({"last": now, "waits": waits, "together": together,
                    "slot_items": sum(bool(e.get("slot_item"))
                                      for e in facts["campaigns"].values()),
                    "free_slots": facts.get("free_slots", 0)})
    rec["measure"] = measure


def lapsed_facts(cfg) -> tuple[list, dict]:
    """`(released, lapsed)` of `ordering.compute`, from the changes that removed a held or cheap
    wait and still stand."""
    try:
        changes = load(cfg).get("changes") or []
    except RecordError:
        return [], {}
    released, lapsed = [], {}
    for change in changes:
        if change["status"] in ("undone", "dismissed") or not change.get("why"):
            continue
        released += change.get("cheap") or []
        lapsed.update({f"{x} {y}": change["at"] for x, y in change.get("pairs") or ()})
    return released, lapsed


def _measured(cfg, rec: dict, project, days: int) -> dict:
    measure = rec.get("measure") or {}
    now = time.time()
    first = (date.fromtimestamp(now) - timedelta(days=days - 1)).isoformat()
    sums = dict.fromkeys(MEASURED, 0)
    for name, by_day in (measure.get("days") or {}).items():
        if project and name != project:
            continue
        for day, row in by_day.items():
            if day >= first:
                for key in MEASURED:
                    sums[key] += row.get(key, 0)
    if not project:                                 # two projects idle at once are one hour
        sums["empty_clock_s"] = sum(s for day, s in (measure.get("clock") or {}).items()
                                    if day >= first)
    pairs = [p for p in (measure.get("together") or {}).values()
             if p["at"] is not None and p["at"] >= now - days * 86400
             and (not project or p["project"] == project)]
    history, conflicted, repair = H.load(cfg), 0, 0.0
    for pair in pairs:
        rows = [history.get(c) for c in pair["pair"]]
        if any(r is None or r["merged"] is None for r in rows):
            continue
        a, b = sorted(rows, key=lambda r: r["merged"])
        if H.conflict_after(b, a["merged"], pair["files"]):
            conflicted += 1
            repair += H.repair_after(b, a["merged"])
    return {"days": days, "waited_h": round(sums["waited_s"] / 3600, 2),
            "empty_slot_h": round(sums["empty_s"] / 3600, 2),
            "empty_clock_h": round(sums["empty_clock_s"] / 3600, 2),
            "conflicts_avoided": round(sums["avoided"], 2), "unrated_waits": sums["unrated"],
            "run_together": len(pairs), "together_conflicted": conflicted,
            "repair_h": round(repair / 3600, 2)}


# ---- the automatic mode (SPEC-0809) -------------------------------------------------------

def _any_auto(cfg) -> bool:
    return any(F.mode_for(cfg, project)[0] == "auto" for project in
               {st.get("project") or Q.INTERNAL_PROJECT for st in store.list_campaigns(cfg)})


def _any_own_wait(cfg) -> bool:
    return any(F.keeps_wait(cfg, st.get("project") or Q.INTERNAL_PROJECT, entry)
               for st in store.list_campaigns(cfg) if st.get("state") == "QUEUED"
               for entry in Q.after_entries(st))


def _forms(campaigns: dict, ref, project, own) -> set[str]:
    """Every id of the work `ref` means for campaign `own` of `project`, upper case."""
    want = str(ref).upper()
    out = {want}
    for cid, entry in campaigns.items():
        theirs = O.names(entry)
        if cid != own and want in theirs and (entry.get("project") == project
                                              or not O._SPEC_LIKE_RE.match(want)):
            out |= theirs
    return out


def _waits_touched(edit: str, other, added) -> list[tuple]:
    """`[("add"|"drop", ref)]` of a wait edit."""
    return ([("drop", other)] if edit == "drop_wait" else []) + [("add", ref) for ref in added]


def _basis(facts: dict, edit: str, campaign: str, project, other, added) -> str:
    """A hash of the facts that decide this kind of edit."""
    campaigns = facts["campaigns"]
    if edit == "prioritize":
        chain = O._chains(campaigns, O._graph(campaigns)).get(campaign, set()) - {campaign}
        rows = [{"id": c, "priority": campaigns[c].get("priority"),
                 "for_human": campaigns[c].get("for_human")} for c in sorted(chain)]
    else:
        needs, rows = facts.get("needs") or {}, []
        for ref in sorted({str(r) for _op, r in _waits_touched(edit, other, added)}):
            theirs = O.resolve(campaigns, ref, project, campaign)
            pair = [campaigns.get(c) or {} for c in (campaign, theirs)]
            rows.append([ref, [[e.get(k) for k in _WAIT_BASIS] for e in pair],
                         (needs.get(campaign) or {}).get(theirs),
                         (needs.get(theirs) or {}).get(campaign)])
    blob = json.dumps(rows, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _edit_of(result: dict) -> tuple:
    """`(kind, campaign, dropped ref, added refs)` of a suggestion."""
    ((kind, args),) = result["edit"].items()
    if kind == "add_wait":
        return kind, args["campaign"], None, [args["ref"]]
    if kind == "drop_wait":
        return kind, args["campaign"], args["ref"], list(args["add"])
    return kind, args["campaign"], None, []


def _made_before(changes: list, facts: dict, result: dict) -> bool:
    """Whether an undone or dismissed change made the same edit, whoever undid it."""
    campaigns, project = facts["campaigns"], result["project"]
    kind, cid, dropped, added = _edit_of(result)
    mine = _waits_touched(kind, dropped, added)
    for change in changes:
        if change["status"] not in ("undone", "dismissed") or change["campaign"] != cid:
            continue
        if kind == "prioritize":
            if change["edit"] == "prioritize":
                return True
            continue
        for op, ref in _waits_touched(change["edit"], change.get("other"), change["added"]):
            theirs = _forms(campaigns, ref, project, cid)
            if any(o == op and theirs & _forms(campaigns, r, project, cid) for o, r in mine):
                return True
    return False


def _reversed(changes: list, facts: dict, result: dict) -> list:
    """The earlier changes `result` would reverse: of each pair it touches (for a priority, of
    its campaign) only the newest change counts."""
    campaigns, project = facts["campaigns"], result["project"]
    kind, cid, dropped, added = _edit_of(result)
    if kind == "prioritize":
        newest = next((c for c in reversed(changes)
                       if c["edit"] == "prioritize" and c["campaign"] == cid), None)
        if newest is None:
            return []
        step = result["edit"][kind]["priority"] - campaigns[cid]["priority"]
        return [newest] if step * (newest["to"] - newest["from"]) < 0 else []
    own = O.names(campaigns[cid])
    out = []
    for op, ref in _waits_touched(kind, dropped, added):
        forms = _forms(campaigns, ref, project, cid)
        for change in reversed(changes):
            theirs_own = O.names(campaigns.get(change["campaign"]) or {"id": change["campaign"]})
            hits = []
            for was, other in _waits_touched(change["edit"], change.get("other"),
                                             change["added"]):
                theirs = _forms(campaigns, other, project, change["campaign"])
                if change["campaign"] == cid and forms & theirs:
                    hits.append(was != op)
                elif forms & theirs_own and own & theirs:          # the other way round
                    hits.append(was == op == "add")
            if hits:
                # SPEC-0886: a wait removed as held or cheap is no edit to hold back against
                if any(hits) and not change.get("why"):
                    out.append(change)
                break
    return out


def _eligible(rec: dict, facts: dict, result: dict) -> bool:
    """Checks 1 to 4 of SPEC-0809, from the record and the facts. Ordering's own lapsed wait
    (SPEC-0837) is removed in `suggest` mode too, and is no reversal to hold back."""
    changes = rec.get("changes") or []
    own = bool(result.get("own_lapsed"))
    if ((not own and (facts.get("modes") or {}).get(result["project"]) != "auto")
            or result.get("never_automatic") or result.get("locked")
            or any(c["id"] == result["id"] for c in changes)
            or _made_before(changes, facts, result)):
        return False
    return own or all(_basis(facts, c["edit"], c["campaign"], c.get("project"), c.get("other"),
                      c["added"]) != c.get("basis")
               for c in _reversed(changes, facts, result))


def _as_campaign(state: dict, aliases) -> dict:
    """A campaign state as `ordering._removed` reads it."""
    return {**state, "spec_id": RM._spec_id(state) or None,
            "idea": {"id": Q._idea_id_of(state)}, "aliases": list(aliases or ())}


def _allowed(cfg, facts: dict, result: dict) -> bool:
    """Checks 5 to 8 of SPEC-0809, from the campaign state as it is now. The caller holds the
    order lock and the target's item lock."""
    campaigns, project = facts["campaigns"], result["project"]
    kind, cid, dropped, added = _edit_of(result)
    state = store.read_state(cfg, cid)
    own = bool(result.get("own_lapsed"))        # SPEC-0837: it moves no place
    if state.get("state") != "QUEUED" or (not own and OH.place_of(state)):
        return False
    if own and not any(e["ref"] == dropped and O.own_wait(e) for e in Q.after_entries(state)):
        return False
    if kind == "prioritize":
        if PV.edit_locked(state, None, "priority"):
            return False
        then = {**state, "priority": result["edit"][kind]["priority"]}
        now_key, then_key = Q.admission_key(state), Q.admission_key(then)
        return all((now_key < Q.admission_key(s)) == (then_key < Q.admission_key(s))
                   for s in store.list_campaigns(cfg)
                   if s["id"] != cid and s.get("state") == "QUEUED" and OH.place_of(s))
    target = _as_campaign(state, campaigns[cid].get("aliases"))

    def allows(ref) -> bool:
        found = O.resolve(campaigns, ref, project, cid)
        then = {"id": str(ref), "spec_id": str(ref)}
        now = then
        if found is not None:
            then = campaigns[found]
            now = _as_campaign(store.read_state(cfg, found), then.get("aliases"))
        # SPEC-0837: a removal the facts did not have was made during the pass
        had = {key for key, _ in O.removals_between(campaigns[cid], then)}
        return (not O._removed(target, now)
                and all(key in had for key, _ in O.removals_between(target, now)))

    if dropped is not None and PV.edit_locked(target, dropped, "remove_wait"):
        return False
    return all(map(allows, added))


def _apply_auto(cfg, rec: dict, facts: dict, result: dict) -> dict | None:
    """Apply one eligible suggestion and record it: the change, or None when the state no longer
    allows it. The record is `pending` while the campaign is edited."""
    kind, cid, dropped, _added = _edit_of(result)
    with store.order_lock(cfg), store.item_lock(cfg, cid):
        if not _allowed(cfg, facts, result):
            return None
        plan, _write = _plan_edit(cfg, result, **_AUTO)
        change = {"id": result["id"], "campaign": cid, "other": dropped,
                  "project": result["project"], "edit": kind, "reason": result["reason"],
                  "at": store.now_iso(), "from": None, "to": None, "added": [],
                  "status": "pending", "by": None}
        if result.get("why"):                                        # SPEC-0886
            change.update({k: result[k] for k in ("why", "cheap", "pairs")})
        if kind == "prioritize":
            change.update({"from": plan["from"], "to": plan["to"]})
        else:
            had = {e["ref"] for e in plan["from"]}
            change["added"] = [e["ref"] for e in plan["to"] if e["ref"] not in had]
            if kind == "add_wait":
                if not change["added"]:
                    return None                     # it already waits
                change["other"] = change["added"][0]
        change["basis"] = _basis(facts, kind, cid, result["project"], change["other"],
                                 change["added"])
        rec.setdefault("changes", []).append(change)
        _save(cfg, rec)
        _apply_one(cfg, result, write=True, **_AUTO)
        change["status"] = "made"
        rec["entries"][result["id"]].update(status="applied", by=AUTO_BY,
                                            changed_at=store.now_iso())
        _save(cfg, rec)
    return change


def _auto_pass(cfg, done: dict, progress=None) -> dict:
    """Apply the first eligible suggestion, compute again, and repeat, at most `MAX_CHANGES`
    times; `auto_key` marks a complete pass. The caller holds the record's lock."""
    made, skipped = 0, set()
    while True:
        rec, facts = done["record"], done["facts"]
        result = next((r for r in done["found"]["suggestions"]
                       if r["id"] not in skipped and _eligible(rec, facts, r)), None)
        if result is None:
            rec["auto_key"] = rec["key"]
            break
        if made >= MAX_CHANGES:
            rec.pop("auto_key", None)               # the next tick continues
            break
        skipped.add(result["id"])                   # one try for each result in a pass
        try:
            change = _apply_auto(cfg, rec, facts, result)
        except (ValueError, OSError, KeyError) as e:
            _journal_failed(cfg, e)                 # the refresh settles a `pending` record
            done = _refresh_locked(cfg, progress)
            continue
        if change is None:
            continue
        made += 1
        _decide(cfg, change, "ordering.apply", "queue", change["reason"], edit_text(change))
        done = _refresh_locked(cfg, progress)
    _save(cfg, rec)
    return done


def edit_text(change: dict) -> str:
    cid = change["campaign"]
    if change["edit"] == "prioritize":
        return f"prioritize {cid} {change['from']} -> {change['to']}"
    if change["edit"] == "add_wait":
        return f"add_wait {cid} after {change['other']}"
    added = f", add {', '.join(change['added'])}" if change["added"] else ""
    return f"drop_wait {cid} after {change['other']}{added}"


def _decide(cfg, change: dict, rule: str, by: str, rationale: str, action: str) -> None:
    """The `reorder` decision of a change; called with no item lock held. A failure is
    journaled and does not undo the change."""
    try:
        D.record(cfg, kind="reorder", rule=rule, rationale=rationale, by=by,
                 campaign=change["campaign"], action=action)
    except (ValueError, OSError) as e:
        _journal_failed(cfg, e)


def _judge(change: dict, state: dict, campaigns: dict) -> tuple:
    """`(a person's record or None, whether the campaign still holds what nw wrote)`."""
    if change["edit"] == "prioritize":
        got = state.get("priority_set")
        return (got if got and PV.locked(got) else None,
                Q._priority(state) == change["to"] and (got or {}).get("by") == AUTO_BY)
    after = Q.after_entries(state)
    removed = state.get("after_removed") or []
    by_ref = {e["ref"]: e for e in after}
    project = state.get("project") or Q.INTERNAL_PROJECT

    def of(records, ref):
        return PV._naming(records, _forms(campaigns, ref, project, state["id"]))

    ours = all((by_ref.get(ref) or {}).get("by") == AUTO_BY for ref in change["added"])
    if change["edit"] == "add_wait":
        hits = of(after, change["other"]) + of(removed, change["other"])
    else:
        hits = of(after, change["other"])
        for ref in change["added"]:
            hits += of(after, ref) + of(removed, ref)
        ours = ours and change["other"] not in by_ref
    return next((r for r in hits if PV.locked(r)), None), ours


def _ref_campaigns(cfg) -> dict:
    return F.ref_entries(cfg, F.ref_states(cfg))


def _reconcile(cfg, rec: dict) -> list[dict]:
    """Compare the `made` and `pending` changes with their campaigns, in `rec`; the `pending`
    ones found written, which have no decision yet."""
    open_ = [c for c in rec.get("changes") or [] if c["status"] in ("pending", "made")]
    if not open_:
        return []
    campaigns, recovered = _ref_campaigns(cfg), []
    for change in open_:
        pending = change["status"] == "pending"
        try:
            state = store.read_state(cfg, change["campaign"])
        except ValueError:
            state = None
        if not pending and (state is None or state.get("state") in F._GONE):
            continue
        person, ours = _judge(change, state, campaigns) if state else (None, False)
        entry = rec["entries"].get(change["id"])
        if pending:
            if not ours:
                rec["changes"].remove(change)
                continue
            change["status"] = "made"
            recovered.append(change)
            if entry:
                entry.update(status="applied", by=AUTO_BY, changed_at=store.now_iso())
        if person is not None:
            by = person.get("by") or "human"
            change.update(status="dismissed", by=by)
            if entry:
                entry.update(status="dismissed", by=by, changed_at=store.now_iso())
        elif not ours:
            change["status"] = "replaced"
    return recovered


def listed_changes(cfg, rec: dict, project=None) -> list[dict]:
    """The `made` changes of campaigns still QUEUED or PARKED, newest first."""
    out = []
    for change in reversed(rec.get("changes") or []):
        if change["status"] != "made" or (project and change.get("project") != project):
            continue
        try:
            state = store.read_state(cfg, change["campaign"])
        except ValueError:
            continue
        if state.get("state") in UNDOABLE:
            out.append(change)
    return out


def _undoable(change: dict, state: dict, campaigns: dict) -> None:
    """ValueError when `change` can no longer be undone."""
    if state.get("state") not in UNDOABLE:
        raise ValueError(f"{change['campaign']} is {state.get('state')}; it already started")
    if change["status"] in ("replaced", "dismissed"):
        raise ValueError("changed since nw made it")
    if change["status"] != "made":
        raise ValueError(f"it is {change['status']}")
    person, ours = _judge(change, state, campaigns)
    if person is not None or not ours:
        raise ValueError("changed since nw made it")


def _change(rec: dict, rid: str) -> dict:
    found = next((c for c in rec.get("changes") or [] if c["id"] == rid), None)
    if found is None:
        raise ValueError("unknown id")
    return found


def check_undo(cfg, rid: str) -> dict:
    """The change `rid` when it can be undone now; ValueError with the reason. Writes nothing."""
    change = _change(load(cfg), rid)
    _undoable(change, store.read_state(cfg, change["campaign"]), _ref_campaigns(cfg))
    return change


def _undo_one(cfg, change: dict, campaigns: dict, *, by, why, for_human) -> None:
    """Write back what `change` replaced, as `by`; ValueError when it cannot be."""
    cid = change["campaign"]
    given = {"by": by, "why": why or f"undo of order change {change['id']}",
             "for_human": for_human}
    with store.order_lock(cfg), store.item_lock(cfg, cid):
        _undoable(change, store.read_state(cfg, cid), campaigns)      # again, under the locks
        if change["edit"] == "prioritize":
            Q.apply_prioritize(cfg, Q.plan_prioritize(cfg, cid, change["from"], **given))
            return
        add = [change["other"]] if change["edit"] == "drop_wait" else []
        Q.apply_after(cfg, Q.plan_after(cfg, cid, add=add, remove=change["added"], **given))


def undo(cfg, ids=(), *, all_: bool = False, project=None, by="human", why=None,
         for_human=False) -> dict:
    """Undo the named changes; without ids the newest listed one, `all_` every listed one,
    newest first. `{"items": [{id, status, …}], "problems": […]}`. ValueError, with nothing
    written, for an actor the decision log refuses."""
    D.validate_request("reorder", "ordering.undo", "undo", by)
    with _locked(cfg):
        state = _refresh_locked(cfg)
        rec = state["record"]
        listed = listed_changes(cfg, rec, project)
        wanted = list(dict.fromkeys(ids)) or [c["id"] for c in (listed if all_ else listed[:1])]
        campaigns = _ref_campaigns(cfg) if wanted else {}
        items = []
        for rid in wanted:
            item = {"id": rid, "status": "refused"}
            items.append(item)
            try:
                change = _change(rec, rid)
                if project and change.get("project") != project:
                    raise ValueError(f"not a change of {project}")
                item.update(target=change["campaign"], other=change.get("other"))
                _undo_one(cfg, change, campaigns, by=by, why=why, for_human=for_human)
            except (ValueError, OSError, KeyError) as e:
                item["reason"] = str(e)
                continue
            item["status"] = "undone"
            change.update(status="undone", by=by)
            if entry := rec["entries"].get(rid):
                entry.update(status="dismissed", by=by, changed_at=store.now_iso())
            _save(cfg, rec)
            _decide(cfg, change, "ordering.undo", by, why or f"undo: {change['reason']}",
                    f"undo {edit_text(change)}")
    return {"items": items, "problems": state["problems"]}


# ---- apply and dismiss --------------------------------------------------------------------

def _plan_edit(cfg, result: dict, *, named: bool, by, why, for_human):
    """`(plan, apply function)` of a result's edit; ValueError when it cannot be made. To write
    it the caller holds the item lock of the campaign the edit names."""
    ((kind, args),) = result["edit"].items()
    cid = args["campaign"]
    st = store.read_state(cfg, cid)
    if st.get("state") != "QUEUED":
        raise ValueError(f"{cid} is {st.get('state')}; only QUEUED campaigns take a suggestion")
    # the result's `locked` is as old as the facts: a person may have set the priority since
    if kind == "prioritize" and not named and PV.priority_locked(st):
        raise _Locked("locked; name its id to apply it")
    given = {"by": by, "why": why or f"order suggestion {result['id']}: {result['reason']}",
             "for_human": for_human}
    if kind == "add_wait":
        return Q.plan_after(cfg, cid, add=[args["ref"]], **given), Q.apply_after
    if kind == "drop_wait":                             # SPEC-0759: one edit
        if not named and any(PV.locked(e) for e in Q.after_entries(st)
                             if e["ref"] == args["ref"]):
            raise _Locked("locked; name its id to apply it")
        return (Q.plan_after(cfg, cid, add=args["add"], remove=[args["ref"]], **given),
                Q.apply_after)
    return Q.plan_prioritize(cfg, cid, args["priority"], **given), Q.apply_prioritize


def _apply_one(cfg, result: dict, *, write: bool, **given) -> None:
    edit = result.get("edit")
    if not isinstance(edit, dict) or len(edit) != 1 or not set(edit) <= {*WAIT_EDITS,
                                                                         "prioritize"}:
        raise ValueError(f"unknown edit {', '.join(edit or ()) or edit!r}")
    ((kind, args),) = edit.items()
    # to write, the state is read again under the item lock; a dry run takes none, which would
    # create the lock file. SPEC-0802: a priority change takes the order lock before it
    with store.order_lock(cfg) if write and kind == "prioritize" else nullcontext(), \
            store.item_lock(cfg, args["campaign"]) if write else nullcontext():
        plan, write_plan = _plan_edit(cfg, result, **given)
        if write:
            write_plan(cfg, plan)


def _why_gone(rec: dict, found: dict, rid: str, project) -> str:
    if any(r["id"] == rid for r in found["notices"]):
        return "a notice has no edit to apply"
    entry = rec["entries"].get(rid)
    if entry is None:
        return "unknown id"
    if entry["status"] == "dismissed":
        return "dismissed"
    if project and entry["result"].get("project") != project:
        return f"not a suggestion of {project}"
    return "no longer a current suggestion"


def _apply_found(cfg, rec, facts, found, ids, *, project, write, by, why,
                 for_human) -> list[dict]:
    """Apply one computation's suggestions. After a wait edit, a removal is computed again first
    (SPEC-0759): from fresh facts when writing, else from `facts` with the edits made in them."""
    edited = False
    current = {r["id"]: r for r in found["suggestions"]
               if not project or r["project"] == project}
    items = []
    for rid in ids or list(current):
        result = current.get(rid)
        if result is None:
            items.append({"id": rid, "status": "refused",
                          "reason": _why_gone(rec, found, rid, project)})
            continue
        item = {"id": rid, "target": result["target"], "other": result.get("other")}
        items.append(item)
        held = [w for w, key in (("never automatic", "never_automatic"), ("locked", "locked"))
                if result.get(key)]
        if held and not ids:
            item.update(status="skipped", reason=f"{', '.join(held)}; name its id to apply it")
            continue
        if edited and "drop_wait" in result["edit"]:
            again = compute(cfg, rec)[1] if write else O.compute(facts)
            result = next((r for r in again["suggestions"] if r["id"] == rid), None)
            if result is None:
                item.update(status="skipped", reason="no longer safe after an earlier edit")
                continue
        try:
            _apply_one(cfg, result, write=write, named=bool(ids), by=by, why=why,
                       for_human=for_human)
        except _Locked as e:
            item.update(status="skipped", reason=str(e))
            continue
        except (ValueError, OSError, KeyError) as e:
            item.update(status="refused", reason=str(e))
            continue
        item["status"] = "applied" if write else "would apply"
        if set(result["edit"]) & set(WAIT_EDITS):
            edited = True
            if not write:
                facts = O.with_edit(facts, result["edit"], PV.record(
                    by, at=store.now_iso(), why=why, for_human=for_human))
        if write:
            rec["entries"][rid].update(status="applied", by=by, changed_at=store.now_iso())
            _save(cfg, rec)
    return items


def apply(cfg, ids=(), *, project=None, write=False, by="human", why=None,
          for_human=False) -> dict:
    """Recompute, then apply the named suggestions, or every current one of `project`.
    `{"items": [{id, status, …}], "problems": […]}`. Without `write` nothing is written."""
    ids = list(dict.fromkeys(ids))
    given = {"project": project, "write": write, "by": by, "why": why, "for_human": for_human}
    if write:
        with _locked(cfg):
            state = _refresh_locked(cfg)
            items = _apply_found(cfg, state["record"], state["facts"], state["found"], ids,
                                 **given)
        return {"items": items, "problems": state["problems"]}
    problems = []
    try:
        rec = load(cfg)
    except RecordError as e:
        rec, problems = None, [str(e)]
    facts, found = compute(cfg, rec)
    items = _apply_found(cfg, rec or {"entries": {}}, facts, found, ids, **given)
    return {"items": items, "problems": problems + (facts.get("problems") or [])}


def dismiss(cfg, ids, *, by="human") -> list[dict]:
    """Set the `open` entry of each id to `dismissed`; an already dismissed one is not an error."""
    with _locked(cfg):
        rec = _refresh_locked(cfg)["record"]
        items = []
        for rid in dict.fromkeys(ids):
            entry = rec["entries"].get(rid)
            if entry and entry["status"] == "open":
                entry.update(status="dismissed", by=by, changed_at=store.now_iso())
                items.append({"id": rid, "status": "dismissed"})
            elif entry and entry["status"] == "dismissed":
                items.append({"id": rid, "status": "already dismissed"})
            else:
                items.append({"id": rid, "status": "refused",
                              "reason": f"it is {entry['status']}" if entry else "unknown id"})
        _save(cfg, rec)
    return items


def stats(cfg, project=None, days: int = 7) -> dict:
    """The record's entries counted by rule and status, with totals, and under `measured` what
    the waits of the last `days` cost and bought (SPEC-0886)."""
    rules: dict = {}
    totals = dict.fromkeys(STATUSES, 0)
    rec = load(cfg)
    for entry in rec["entries"].values():
        if project and entry["result"].get("project") != project:
            continue
        row = rules.setdefault(str(entry["result"].get("rule")), dict.fromkeys(STATUSES, 0))
        row[entry["status"]] += 1
        totals[entry["status"]] += 1
    return {"rules": dict(sorted(rules.items())), "totals": totals,
            "measured": _measured(cfg, rec, project, days)}
