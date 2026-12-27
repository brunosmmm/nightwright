"""SPEC-0751: the record of the queue order results, `<data_dir>/ordering.json`: what is open,
applied, dismissed or expired; applying and dismissing them; and the tick's refresh.

Every write is atomic and made while holding the exclusive `flock` on `<data_dir>/ordering.lock`,
held from before the facts are read. That lock is taken before any item lock or the events lock,
never inside them."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path

from . import events as E
from . import gitops as git
from . import ordering as O
from . import ordering_facts as F
from . import ordering_scout as SC
from . import provenance as PV
from . import queue as Q
from . import remainders as RM
from . import store

SCHEMA = "nw.queue.order_record.v1"
RECORD = "ordering.json"
LOCK = "ordering.lock"
EVENT = "order_suggested"
WAIT_EDITS = ("add_wait", "drop_wait")
STATUSES = ("open", "applied", "dismissed", "expired")
UNREADABLE = "order record unreadable"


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
                        for e in rec["entries"].values())):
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
    """`(facts, computation)` now, without the results `rec` has as dismissed."""
    facts, schedule = F.gather(cfg, progress=progress)
    facts["dismissed"] = dismissed(rec) if rec else set()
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
                     Q._idea_id_of(st)])
    parts = []
    for cid in sorted({s["id"] for s in live} | {str(w) for w in watched}):
        try:
            raw = (store.campaign_dir(cfg, cid) / RM.RECORD).read_bytes()
        except FileNotFoundError:
            continue
        parts.append([cid, hashlib.sha256(raw).hexdigest()])
    blob = json.dumps([agentic.get("ordering"), agentic.get("project_ordering"), rows, parts,
                       [[root, base, _head(root, base)] for root, base in sorted(bases)],
                       SC.answers(cfg)],
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _refresh_locked(cfg, progress=None) -> dict:
    """Compute, merge, append the events, then write the record (a crash between the last two
    repeats an event; none is lost). The caller holds the lock."""
    rec = load(cfg)
    key = change_key(cfg, rec["watched"])          # before the facts: a later change shows
    facts, found = compute(cfg, rec, progress=progress)
    rec["entries"], new = merge(rec["entries"], found, store.now_iso())
    rec["key"], rec["watched"] = key, sorted(facts["campaigns"])
    for rid in new:
        result = rec["entries"][rid]["result"]
        target = facts["campaigns"].get(result["target"]) or {}
        E.append(cfg, EVENT, campaign=result["target"], spec_id=target.get("spec_id"),
                 project=result["project"], by="nw",
                 data={"result_id": rid, "rule": result["rule"],
                       "kind": rec["entries"][rid]["kind"], "other": result["other"],
                       "reason": result["reason"]})
    _save(cfg, rec)
    return {"record": rec, "found": found, "facts": facts,
            "problems": facts.get("problems") or [], "new": new}


def refresh(cfg, *, wait: bool = True, progress=None) -> dict | None:
    """Bring the record up to date; None when not `wait` and the lock is held."""
    with _locked(cfg, wait) as held:
        return _refresh_locked(cfg, progress) if held else None


def on_tick(cfg, pool, progress=None) -> None:
    """The runner's refresh: only when the change key moved, never waiting for the lock, never
    raising. A key that failed is kept on the pool and not tried again. After a refresh the
    runner may start an order scout call (SPEC-0757), outside the lock."""
    key = ""
    try:
        try:
            rec = load(cfg)
        except RecordError:
            rec = None                              # `refresh` raises it, once per key
        key = change_key(cfg, rec["watched"] if rec else ())
        if key == pool.ordering_failed or (rec and key == rec.get("key")):
            return
        done = refresh(cfg, wait=False, progress=progress)
        if done and pool.runner_since:              # a one-shot tick would not outlive the call
            SC.start(cfg, done["facts"])
    except Exception as e:                          # noqa: BLE001 — never let it cost the tick
        if key != pool.ordering_failed:
            Q.journal(cfg, "ordering_failed", error=f"{type(e).__name__}: {e}")
        pool.ordering_failed = key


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


def stats(cfg, project=None) -> dict:
    """The record's entries counted by rule and status, with totals."""
    rules: dict = {}
    totals = dict.fromkeys(STATUSES, 0)
    for entry in load(cfg)["entries"].values():
        if project and entry["result"].get("project") != project:
            continue
        row = rules.setdefault(str(entry["result"].get("rule")), dict.fromkeys(STATUSES, 0))
        row[entry["status"]] += 1
        totals[entry["status"]] += 1
    return {"rules": dict(sorted(rules.items())), "totals": totals}
