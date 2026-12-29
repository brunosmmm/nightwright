"""SPEC-0739: judge every part of every open order and say which stopped moving or passed its
first forecast. It reads the queue and writes only what it keeps on each order of the register
(`late_state`, `live_reported`, `unconfirmed`); events go out through `emit`, and a fired key is
recorded after its event, so a crash can repeat an event but not lose it.

SPEC-0760: a *lateness* is a fired key. Its record (`records` of the part's state) holds the event,
the actions taken on it and `owns_until`; `rows` holds the pairs the last evaluation produced.

A *unit* is what gets judged: a part of the order, or a blocker outside it."""
from __future__ import annotations

import datetime as dt
import logging

from . import escalations as ESC
from . import events as E
from . import gate_slots
from . import lease as L
from . import ordering_facts as OF
from . import orders as O
from . import project as P
from . import provenance as PV
from . import queue as Q
from . import redmain as RM
from . import split_parts as SPL
from . import store
from . import usage_forecast as UF
from . import waits as WT

STALL_S = 900
_MILESTONES = ("transition", "run.start", "run.end", "gate")
_QUIET_UNCONFIRMED = ("not_queued", "unfiled_remainder")
NOT_SERVED_ACTION = ("check `nw dashboard status`, restart the server, ask the human if that fails "
                     "or the checkout is not on the commit")
# SPEC-0856: the rule for a red main whose project has not turned automatic repair on
REPAIR_OFF = ("With the project's repair off (`nw queue sentinel status`), neither fix its red "
              "main nor run `resume-fix` unless the human answered so: record it as waiting for "
              "the human, without `--queue-owns`")
# SPEC-0760: what to do about each reason; `skills/nw-conduct/SKILL.md` has the same rows
ACTIONS = {
    "waiting_human": "make sure the human has been asked, else file an escalation; never answer "
                     "for them",
    "unfiled_remainder": "`nw order file`, land the printed line with `nw queue merge <branch> "
                         "--docs-only`, then queue the idea",
    "not_queued": "`nw queue add` it with the waits it needs; if it cannot be queued, escalate",
    "red_main": "a fix in flight and progressing: `--queue-owns`; a stuck red-base fix: a "
                "sub-agent fixes the test and `nw queue merge <branch> --fixes-red`. "
                + REPAIR_OFF,
    "not_served": NOT_SERVED_ACTION,
    "merge_held": "check which close is ahead; `--queue-owns` if it will finish, else a sub-agent "
                  "unblocks that campaign. " + REPAIR_OFF,
    "repeat_test": "a sub-agent fixes the failing test on a branch and `nw queue merge`s it "
                   "(`--fixes-red` while main is red)",
    "runner_restart": "draining: `--queue-owns`; stopped or a second event: see to the runner",
    "unneeded_wait": "`nw queue after <campaign> --remove <ref> --by conductor`",
    "no_slot": "record what holds the slots; never raise a cap, slot count or a person's priority",
    "parked": "decide the park",
    "usage_limit": "wait for the reset; never switch backends or raise a cap, a slot count or a "
                   "priority",
    "past_forecast": "check the campaign is progressing and record what remains",
    "stalled": "a sub-agent checks the campaign and unblocks it",
}
OWNS_S = 900                    # SPEC-0760: how long `--queue-owns` keeps a lateness quiet

log = logging.getLogger("orders")


def _ts(value) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
    return t if t.tzinfo else t.astimezone()


def _newest(*values) -> dt.datetime | None:
    return max(filter(None, map(_ts, values)), default=None)


# ---- latenesses (SPEC-0760) ----------------------------------------------------------------------

def _key(reason: str, subject: str) -> list:
    return [reason, "" if reason == "past_forecast" else subject]


def record_of(rec: dict, key: list) -> dict | None:
    return next((r for r in rec.get("records") or [] if r["key"] == key), None)


def _forget(rec: dict, keep) -> None:
    """Drop the fired keys `keep` refuses, and their records with them."""
    rec["fired"] = [k for k in rec.get("fired") or [] if keep(k)]
    rec["records"] = [r for r in rec.get("records") or [] if r["key"] in rec["fired"]]


def _stays(rec: dict, key: list, now: dt.datetime) -> bool:
    """False for a key with no record (fired before SPEC-0760) and for one whose `--queue-owns`
    has run out: both raise again when the lateness is still there."""
    record = record_of(rec, key)
    until = _ts(record.get("owns_until")) if record else None
    return bool(record) and not (until and now >= until)


def latenesses(order: dict):
    """`(part, state, record)` of each current lateness of an open order: fired and in the last
    evaluation's rows."""
    if not O._is_open(order):
        return
    keys = O.part_keys(order["parts"])
    state = dict(order.get("late_state") or {})
    O.adopt_part_state(state, order["parts"], keys)
    for key, part in zip(keys, order["parts"]):
        rec = state.get(key) or {}
        if part["state"] == "live":
            continue
        for record in rec.get("records") or []:
            if record["key"] in (rec.get("rows") or []):
                yield part, rec, record


# ---- evidence of progress ------------------------------------------------------------------------

def repeated_tests(ledger: list) -> tuple[list, str | None]:
    """`(shared failing test ids, time of the second failure)` of the last two failed gates since
    the last passing one; interrupted and host-failed results do not count."""
    failed = []
    for ev in ledger:
        if ev.get("type") != "gate":
            continue
        if ev.get("ok"):
            failed = []
            continue
        results = [r for r in ev.get("results") or []
                   if not (r.get("interrupted") or r.get("infra_error") or r.get("infra"))]
        if not any(not r.get("ok") for r in results):
            continue
        ids = set()
        for r in results:
            ids.update((r.get("summary") or {}).get("failing") or [])
            for attempt in r.get("attempts") or []:
                if not attempt.get("interrupted"):
                    ids.update(attempt.get("failing") or [])
        failed.append((ids, ev.get("ts")))
    if len(failed) < 2:
        return [], None
    shared = sorted(failed[-1][0] & failed[-2][0])
    return (shared, failed[-1][1]) if shared else ([], None)


class _Run:
    """What one evaluation reads once."""

    def __init__(self, cfg, world, now):
        self.cfg, self.world, self.now = cfg, world, now
        self.sett = E.settings(cfg)
        self.lease = L.lease_status(cfg, now=now)
        self.states = {s["id"]: s for s in world.campaigns}
        self.rows = [s for s in world.campaigns if s.get("state") not in store.TERMINAL_STATES]
        self.closing = {s["id"] for s in self.rows if s.get("state") == "CLOSING"}
        self._ledgers: dict = {}
        self._forecasts = None
        self.periods = WT.load_periods(cfg)                  # SPEC-0872

    def ledger(self, cid) -> list:
        if cid not in self._ledgers:
            self._ledgers[cid] = store.read_ledger(self.cfg, cid)
        return self._ledgers[cid]

    def age(self, since) -> float:
        t = _ts(since)
        return (self.now - t).total_seconds() if t else float("inf")

    def forecasts(self) -> dict:
        if self._forecasts is None:
            from . import forecast as F
            try:
                self._forecasts = F.build(self.cfg, self.now)
            except Exception:                                   # noqa: BLE001 - no forecast
                log.exception("order lateness: no forecast")
                self._forecasts = {}
        return self._forecasts

    def in_flight(self, st: dict) -> bool:
        """A persona run or a gate of the campaign runs and is not overdue."""
        cid = st["id"]
        run = E._open_run(self.cfg, cid)
        if run and self.age(run.get("ts")) <= float(run.get("timeout_s") or 1800) \
                + self.sett["overdue_grace_s"]:
            return True
        if gate_slots.waiting(self.cfg, cid, self.now):
            return False
        budget = self.sett["gate_budget_s"]
        hold = gate_slots.holding(self.cfg, cid)
        if hold:
            return self.age(hold.get("since")) <= budget
        state = st.get("state")
        if state not in ("GATING", "CLOSING") or not self.lease.get("held") \
                or cid not in (self.lease.get("in_flight") or ()):
            return False
        ledger = self.ledger(cid)
        if state == "CLOSING" and ((WT.in_force(ledger) or {}).get("cause") == "merge_held"
                                   or E.waits_in_close_train(st, self.closing)):
            return False
        began = _newest((st.get("closing") or {}).get("head_since"),
                        *[e.get("ts") for e in ledger if e.get("type") in ("transition", "gate")])
        return began is not None and self.age(began.isoformat()) <= budget

    def milestone(self, st: dict):
        ledger = self.ledger(st["id"])
        return _newest(st.get("created_at"), (st.get("close") or {}).get("merged_at"),
                       *[e.get("ts") for e in ledger if e.get("type") in _MILESTONES
                         or (e.get("type") == "backlog" and e.get("ready"))])


# ---- units and their blockers --------------------------------------------------------------------

def _unit(run: _Run, key, *, part=None, st=None, project=None, spec=None, idea=None) -> dict:
    return {"key": key, "part": part, "st": st, "project": project, "spec": spec, "idea": idea,
            "state": part["state"] if part else None}


def _blockers(run: _Run, st: dict) -> list[tuple[str, bool, str | None, str | None]]:
    """`(ref, needed, project, spec)` of what the campaign waits on; `project` and `spec` are
    those of a split-off part (SPEC-0776), None for anything else."""
    state = st.get("state")
    if E.waits_in_close_train(st, run.closing):
        return [(st["closing"]["queued_behind"], True, None, None)]
    if state != "QUEUED" or st.get("kind") == "merge" or st.get("kind") in RM.RED_KINDS:
        return []
    deps = [Q._canon_id(d) for d in Q._spec_meta(st)["depends_on"]]
    out = {}

    def add(ref, needed, project=None, spec=None):
        was_needed, was_project, was_spec = out.get(ref) or (False, None, None)
        out[ref] = (bool(needed or was_needed), project or was_project, spec or was_spec)

    for entry in Q.live_after(run.cfg, st):
        if Q.after_met(run.cfg, st, entry)[0]:
            continue
        ref = entry["ref"] if entry["kind"] == "campaign" else Q._canon_id(entry["ref"])
        named = (run.states.get(ref) or {}).get("spec_id")
        needed = (ref in deps or (named and Q._canon_id(named) in deps)
                  or PV.locked(entry) or entry.get("by") == "queue"
                  # SPEC-0837: ordering judges its own waits, and removes a lapsed one itself
                  or OF.keeps_wait(run.cfg, st.get("project") or Q.INTERNAL_PROJECT, entry))
        # SPEC-0776: a needed wait on a built idea is a wait on the split-off parts still open; an
        # unneeded one keeps the idea, the ref `queue after --remove` takes
        parts = SPL.held_after_built(run.cfg, st, ref) if needed and entry["kind"] == "idea" else []
        for part in parts:
            add(part["ref"], True, O._project(part["at"]), part["spec"])
        if not parts:
            add(ref, needed)
    for dep in deps:
        if Q._dep_blocker(run.cfg, st, dep, st.get("spec_id")):
            add(dep, True)
    return [(ref, *rest) for ref, rest in out.items()]


class _Order:
    def __init__(self, run: _Run, order: dict):
        self.run, self.order = run, order
        self.state = order.setdefault("late_state", {})
        keys = O.part_keys(order["parts"])
        O.adopt_part_state(self.state, order["parts"], keys)
        for rec in self.state.values():
            if rec.get("fired"):
                _forget(rec, lambda k, rec=rec: _stays(rec, k, run.now))
        self.units = [_unit(run, k, part=p, st=run.states.get(p["campaign"]),
                            project=p["project"] or order["project"], spec=p["spec"],
                            idea=p["idea"])
                      for k, p in zip(keys, order["parts"])]
        self.picked = None              # the one part without a campaign that is judged now
        self.waited: set = set()        # keys judged as a needed blocker: their clocks run on

    def rec(self, unit) -> dict:
        key = unit["key"] if unit["part"] else f"ext:{unit['key']}"
        return self.state.setdefault(key, {})

    def _working(self, waiter: dict, ref: str, project: str) -> dict | None:
        """The part of this order that `ref` names, else the unit of its unfinished campaign."""
        run = self.run
        for u in self.units:
            p = u["part"]
            if u is not waiter and (ref in (p["campaign"], p["idea"])
                                    or (ref == p["spec"] and u["project"] == project)):
                return u
        hits = [s for s in run.rows if s["id"] == ref] or [
            s for s in run.rows
            if (s.get("spec_id") == ref and O._project(s) == project)
            or (Q._idea_id_of(s) and Q._canon_id(Q._idea_id_of(s)) == ref)]
        if not hits:
            return None
        st = Q._pick_campaign(hits)
        for u in self.units:
            if u["part"]["campaign"] == st["id"]:
                return u
        return _unit(run, st["id"], st=st, project=O._project(st), spec=st.get("spec_id"))

    def resolve(self, waiter: dict, ref: str, project: str | None = None,
                spec: str | None = None) -> dict | None:
        """The unit that `ref` names: a part of this order, else a live campaign, else the same
        for its `spec`, else a spec or idea without one. `project` is where a spec ref is looked
        up, the waiter's when None."""
        run, project = self.run, project or waiter["project"]
        found = self._working(waiter, ref, project)
        if not found and spec:
            found = self._working(waiter, spec, project)
        if found:
            return found
        if ref in run.world.specs.get(project, {}):
            return _unit(run, ref, project=project, spec=ref)
        if ref in run.world.by_idea or ref.startswith("IDEA-"):
            return _unit(run, ref, project=project, idea=ref)
        return None

    def depends_on(self, unit) -> list[str]:
        fm = self.run.world.specs.get(unit["project"], {}).get(unit["spec"], ({}, ""))[0]
        return O._ids(fm.get("depends_on"))

    def merged(self, project, sid) -> bool:
        world = self.run.world
        fm = world.specs.get(project, {}).get(sid, ({}, ""))[0]
        return str(fm.get("status") or "") in ("done", "superseded") or any(
            O._merged_product(world, s) for s in world.by_spec.get((project, sid), []))

    def chosen(self) -> dict | None:
        """The one part without a campaign that is judged now: every `depends_on` merged, the
        lowest spec id first, then parts without a spec in Breakdown order."""
        eligible = [(i, u) for i, u in enumerate(self.units)
                    if not u["st"] and u["state"] in ("unfiled", "not_queued")
                    and all(self.merged(u["project"], d) for d in self.depends_on(u))]
        if not eligible:
            return None
        body = self.run.world.specs.get(self.order["project"], {}) \
            .get(self.order["ref"], ({}, ""))[1]
        lines = [(ref and Q._canon_id(ref), " ".join(item.split()).casefold())
                 for _, ref, item in O._breakdown(body)]

        def rank(pair):
            i, u = pair
            if u["spec"]:
                return 0, u["spec"], i
            title = " ".join(str(u["part"]["title"] or "").split()).casefold()
            at = next((n for n, (ref, item) in enumerate(lines)
                       if (u["idea"] and ref == u["idea"]) or (title and title in item)),
                      len(lines))
            return 1, at, i
        return min(eligible, key=rank)[1]

    # ---- judging -----------------------------------------------------------------------------

    def judged(self, unit: dict) -> bool:
        """Whether `unit` is a part this order judges for itself, so that it reports itself."""
        if not unit["part"] or unit["state"] == "live":
            return False
        return bool(unit["st"]) or unit["state"] == "merged" or unit is self.picked

    def judge(self, unit: dict, chain=()) -> dict:
        """`{progress, late, idle, unit, stands, cycle, unneeded, repeat}`: `unit` is the one the
        verdict comes from, `stands` that a part of this order reports it itself."""
        run, rec, st = self.run, self.rec(unit), unit["st"]
        verdict = {"unit": unit, "stands": False, "cycle": False, "unneeded": [], "repeat": []}
        needed, unneeded, head_since = [], [], None
        if st:
            found = _blockers(run, st)
            head_since = (st.get("closing") or {}).get("head_since")
        else:
            found = [(d, True, None, None) for d in self.depends_on(unit)
                     if not self.merged(unit["project"], d)]
        for ref, is_needed, project, spec in found:
            blocker = self.resolve(unit, ref, project, spec)
            if blocker is None:
                continue
            (needed if is_needed else unneeded).append((ref, blocker))
        if not st or st.get("state") != "PARKED":     # a park releases nothing
            self._release(rec, st, bool(needed or unneeded), head_since)
        verdict["unneeded"] = sorted(ref for ref, _ in unneeded)
        if needed:
            chain = (*chain, unit["key"])
            got = []
            for _, blocker in sorted(needed, key=lambda n: n[0]):
                self.waited.add(blocker["key"])
                if blocker["key"] in chain:
                    return {**verdict, **self._own(unit, rec), "cycle": True}
                sub = self.judge(blocker, chain)
                if sub["cycle"]:
                    return {**verdict, **self._own(unit, rec), "cycle": True}
                got.append((sub, blocker))
            stopped = [(s, b) for s, b in got if not s["progress"]]
            if not stopped:
                return {**verdict, "progress": True, "late": False, "idle": run.now}
            sub, blocker = stopped[0]
            return {**sub, "stands": sub["stands"] or self.judged(blocker)}
        return {**verdict, **self._own(unit, rec)}

    def _release(self, rec: dict, st, blocked: bool, head_since) -> None:
        """Remember when the last blocker went away: the 900 s start there."""
        if blocked:
            rec["blocked"], rec["released_at"] = True, None
            return
        had = rec.get("blocked")
        if st and not had and not rec.get("released_at") and st.get("state") == "QUEUED":
            last = next((e for e in reversed(self.run.ledger(st["id"]))
                         if e.get("type") == "backlog"), None)
            had = bool(last and Q.waiting_on_ids(last.get("blocked_by")))
        if had:
            rec["released_at"] = head_since or self.run.now.isoformat(timespec="seconds")
        rec["blocked"] = False

    def _own(self, unit: dict, rec: dict) -> dict:
        """The unit's own clock."""
        run, st = self.run, unit["st"]
        repeat, again = repeated_tests(run.ledger(st["id"])) if st else ([], None)
        released = rec.get("released_at")
        if repeat:
            idle = _newest(again, released)
        elif st and run.in_flight(st):
            idle = run.now
        elif st:
            idle = _newest(run.milestone(st), released)
        else:                                       # counts from when it was first judged
            seen = rec.setdefault("since", run.now.isoformat(timespec="seconds"))
            idle = _newest(seen, released)
        if st:
            rec.pop("since", None)
        if unit["state"] == "merged":
            # SPEC-0761: "merged" means not served now, which any restart of the server is for some
            # seconds. The clock starts when that is first seen, not at a merge long ago.
            idle = _newest(idle, rec.setdefault("unserved_since",
                                                run.now.isoformat(timespec="seconds")))
        idle = idle or run.now
        late = (run.now - idle).total_seconds() >= STALL_S
        return {"progress": not repeat and not late, "late": late, "idle": idle, "repeat": repeat}

    # ---- reasons -----------------------------------------------------------------------------

    def _wait_cause(self, st) -> str:
        cause = (WT.in_force(self.run.ledger(st["id"])) or {}).get("cause") if st else None
        return cause if cause in WT.CAUSES else "other"

    def _limit(self, st) -> str | None:
        """SPEC-0872: the backend of the `usage_limit` wait in force while its period holds, or
        while the forecast holds a step on it (SPEC-0900)."""
        ledger = self.run.ledger(st["id"]) if st else []
        hold = WT.limit_of(ledger, self.run.periods, self.run.now)
        if hold:
            return hold[0]
        wait = WT.in_force(ledger) or {}
        if wait.get("cause") != "usage_limit":
            return None
        backend = wait.get("detail")
        held = UF.current_holds(self.run.cfg, self.run.now)
        return backend if any(b == backend for b, _ in held) else None

    def reasons(self, v: dict, past: bool) -> list[tuple[str, str, str]]:
        """`(reason, subject, cause)` of a late part that does not progress: the first match."""
        run, unit = self.run, v["unit"]
        cfg, st, part, key = run.cfg, unit["st"], unit["part"], unit["key"]
        cid, state = (st["id"], st.get("state")) if st else (None, None)
        if v["cycle"]:
            return [("stalled", cid or key, self._wait_cause(st))]
        parked = state == "PARKED"
        held = Q.hold_of(st) if st else None
        escalation = ESC.open_for(cfg, cid) if st else None
        if (escalation or (held and Q._holder(held) == "human")
                or (part and part["abandoned_by"] == "human" and unit["state"] != "merged")
                or (parked and Q.park_view(cfg, st, run.now, run.sett)["owner"] == "human")):
            subject = escalation["id"] if escalation else cid if parked else key
            return [("waiting_human", subject, "parked" if parked else "other")]
        if unit["state"] == "unfiled":
            return [("unfiled_remainder", part["title"] or key, "other")]
        if not st and unit["state"] in ("not_queued", None):
            return [("not_queued", key, "other")]
        if state == "CLOSING":
            project = O._project(st)
            red = RM.read(cfg, project)
            try:
                conf = P.project_config(cfg, project)
            except (ValueError, OSError):
                conf = None
            if RM.holding(cfg, project, st, red, project_cfg=conf):
                return [("red_main", str(red.get("episode")), "merge_held")]
        if unit["state"] == "merged":
            sha = ((st or {}).get("close") or {}).get("merged_sha")
            return [("not_served", sha or unit["spec"] or key, "other")]
        if state == "CLOSING":
            wait = WT.in_force(run.ledger(cid)) or {}
            if wait.get("cause") == "merge_held" and wait.get("detail") != "red_base":
                return [("merge_held", wait.get("detail") or "close", "merge_held")]
        if v["repeat"]:
            return [("repeat_test", test, "other") for test in v["repeat"]]
        if run.lease.get("draining"):
            return [("runner_restart", "draining", "runner_restart")]
        if not run.lease.get("held") or run.lease.get("stale"):
            return [("runner_restart", "stopped", "runner_restart")]
        if v["unneeded"]:
            return [("unneeded_wait", v["unneeded"][0], "dependency")]
        if st and gate_slots.waiting(cfg, cid, run.now):
            return [("no_slot", "gate", "gate_slot")]
        if backend := self._limit(st):
            return [("usage_limit", backend, "usage_limit")]
        if state == "WAITING" or Q._wants_slot(st or {}) or (
                state == "QUEUED" and E._occupied(run.rows, run.lease) >= Q.slots_for(cfg)
                and Q.backlog_readiness(cfg, st)[0]):
            return [("no_slot", "campaign", "campaign_slot")]
        if parked:
            return [("parked", str((st.get("park") or {}).get("reason")), "parked")]
        if past:
            return [("past_forecast", key, self._wait_cause(st))]
        return [("stalled", cid or key, self._wait_cause(st))]

    # ---- one order ---------------------------------------------------------------------------

    def forecast(self, unit: dict, rec: dict) -> bool:
        """Store the first forecast with a time; True when the unmerged part is past it."""
        if unit["st"] and not rec.get("first_forecast"):
            got = self.run.forecasts().get(unit["st"]["id"]) or {}
            if got.get("high"):
                rec["first_forecast"] = {"low": got.get("low"), "high": got["high"]}
        high = _ts((rec.get("first_forecast") or {}).get("high"))
        return bool(high and self.run.now > high and unit["state"] != "merged")

    def part(self, unit: dict, emit) -> None:
        run, rec, part = self.run, self.rec(unit), unit["part"]
        rec["late"], rec["rows"] = None, []
        if unit["state"] != "merged" and rec.pop("unserved_since", None):    # served again
            _forget(rec, lambda k: k[0] != "not_served")
        if not self.judged(unit):
            return
        past = self.forecast(unit, rec)
        v = self.judge(unit)
        if v["progress"]:
            backend = self._limit(unit["st"]) if past else None        # SPEC-0872
            _forget(rec, lambda k: k[0] == "past_forecast" or k == _key("usage_limit", backend))
            rec["owns_used"] = []
            rows = [("past_forecast", unit["key"], self._wait_cause(unit["st"]))] if past else []
            if backend:
                rows = [("usage_limit", backend, "usage_limit")]
        else:
            rows = self.reasons(v, past) if v["late"] or past else []
        fired = rec.setdefault("fired", [])
        if not rows:
            return
        rec["rows"] = [_key(r, s) for r, s, _ in rows]
        reason, subject, cause = rows[0]
        since = (v["idle"] + dt.timedelta(seconds=STALL_S) if v["late"] and not v["progress"]
                 else _ts(rec["first_forecast"]["high"]) if past else run.now)
        rec["late"] = {"reason": reason, "subject": subject, "cause": cause,
                       "since": min(since, run.now).isoformat(timespec="seconds")}
        if v["stands"] and not v["progress"]:
            return
        for reason, subject, cause in rows:
            if self.order.get("unconfirmed") and reason in _QUIET_UNCONFIRMED:
                continue
            fire = _key(reason, subject)
            if fire in fired:
                continue
            idle = v["idle"] if not v["progress"] else run.now
            data = {"order": self.order["ref"], "part": part["id"], "reason": reason,
                    "subject": subject, "cause": cause,
                    "idle_s": max(0, int((run.now - idle).total_seconds()))}
            data["action"] = ACTIONS[reason]
            if reason in (rec.get("owns_used") or []):
                data["again"] = True
            record = {"key": fire, "part": part["id"], "event": None,
                      "fired_at": run.now.isoformat(timespec="seconds"), "actions": [],
                      "owns_until": None}
            emit("order_late", data, records=[record], campaign=part["campaign"],
                 spec_id=part["spec"], project=unit["project"])
            fired.append(fire)
            rec.setdefault("records", []).append(record)

    def evaluate(self, emit) -> None:
        self.picked = self.chosen()
        for unit in self.units:
            self.part(unit, emit)
        for unit in self.units:         # the clock of a part nobody looks at starts over
            if not self.judged(unit) and unit["key"] not in self.waited:
                self.rec(unit).pop("since", None)


def evaluate(cfg, world, doc: dict, now: dt.datetime, emit) -> None:
    """Judge the register: `emit(type, data, **envelope)` for every new event, an `order_late`
    with the `records` the caller gives the event's id. A failure on one order does not stop the
    others."""
    orders = doc["orders"]
    if not doc.get("evaluated_at"):                     # the first evaluation
        found = []
        for order in orders:
            if order.get("live_at"):
                order["live_reported"] = order["live_at"]
            if order["source"] == "epic" and O._is_open(order) and not order.get("confirmed"):
                order["unconfirmed"] = True
                found.append(order["ref"])
        if found:
            emit("orders_unconfirmed", {"orders": found})
    run = _Run(cfg, world, now)
    unserved = []

    def one_unserved(type_, data, **envelope):
        """One server serves every part, so one evaluation reports it once (SPEC-0761)."""
        if type_ == "order_late" and data["reason"] == "not_served":
            unserved.append((data, envelope))
        else:
            emit(type_, data, **envelope)
    for order in orders:
        try:
            if order.get("live_at") and order.get("live_reported") != order["live_at"]:
                emit("order_live", {"order": order["ref"]}, project=order["project"])
                order["live_reported"] = order["live_at"]
            if O._is_open(order):
                _Order(run, order).evaluate(one_unserved)
        except (Exception, SystemExit):                 # noqa: BLE001
            log.exception("order %s: lateness evaluation failed", order.get("ref"))
    if unserved:
        data, envelope = min(unserved, key=lambda u: u[0]["idle_s"])        # the newest merge
        # SPEC-0760: the one event is the lateness of each of those parts
        records = [r for _, e in unserved for r in e["records"]]
        emit("order_late", {**data, "parts": len(unserved)}, **{**envelope, "records": records})
