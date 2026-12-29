"""SPEC-0739: late orders raise `order_late`, live ones `order_live`. A temp repo and data dir, an
injected clock (`store.now_iso`), a stand-in runner lease and forecast."""
import datetime as dt
import itertools
import json
import logging

import pytest
from click.testing import CliRunner

from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import forecast as F
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import lease as L
from nightwright.agentic import order_late as OL
from nightwright.agentic import orders as O
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet
from nightwright.agentic import redmain as RM
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import usage_forecast as UF
from nightwright.agentic import usage_limits as UL
from nightwright.cli import cli

from test_agentic_e2e import _write, make_cfg, make_repo, script

pytestmark = pytest.mark.fast

P = "Meta-Tools"
T0 = dt.datetime(2026, 12, 26, 10, 0, tzinfo=dt.timezone.utc)
_seq = itertools.count()


class Env:
    def __init__(self, cfg, repo, monkeypatch):
        self.cfg, self.repo, self.now = cfg, repo, T0
        self.lease = {"held": True, "stale": False, "draining": None, "in_flight": []}
        self.forecasts, self.holds, self.waiting, self.red = {}, {}, {}, None
        monkeypatch.setattr(S, "now_iso", lambda now=None: (now or self.now).isoformat(
            timespec="seconds"))
        monkeypatch.setattr(L, "lease_status", lambda cfg, **kw: dict(self.lease))
        monkeypatch.setattr(F, "build", lambda cfg, now=None: self.forecasts)
        monkeypatch.setattr(GS, "holding", lambda cfg, cid: self.holds.get(cid))
        monkeypatch.setattr(GS, "waiting", lambda cfg, cid, now=None: self.waiting.get(cid))
        monkeypatch.setattr(RM, "read", lambda cfg, project: self.red)
        monkeypatch.setattr(ESC, "notify", lambda cfg, rec, **kw: {"via": "test"})

    def at(self, minutes):
        self.now = T0 + dt.timedelta(minutes=minutes)

    def spec(self, sid, status="accepted", body="", **fm):
        front = "".join(f"{k}: {v}\n" for k, v in fm.items())
        _write(self.repo, f"docs/specs/{sid[-4:]}-s.md",
               f"---\nid: {sid}\ntitle: {sid} title\nstatus: {status}\n{front}---\n\n{body}\n")

    def idea(self, name="idea"):
        return OW.add_idea(self.cfg, f"{name} {next(_seq)}")[2]

    def camp(self, state="IMPLEMENTING", *, sid=None, idea=None, cid=None, **extra):
        cid = cid or f"C-{next(_seq):04d}"
        st = {"id": cid, "state": state, "project": P, "spec_id": sid,
              "created_at": self.now.isoformat(timespec="seconds"),
              "repo": {"root": str(self.repo), "base": "main"}, **extra}
        if sid:
            st["spec"] = {"id": sid, "rel_path": f"docs/specs/{sid[-4:]}-s.md"}
        if idea:
            st["idea"] = {"id": idea}
        if Q.needs_claude(st):                  # SPEC-0772: a running campaign holds its grant
            st.setdefault("slot", {"since": st["created_at"]})
        S.create_campaign(self.cfg, st, by="human")
        return cid

    def work(self, sid="SPEC-0001", state="IMPLEMENTING", *, status="accepted", fm=None,
             order=True, **extra):
        """A spec with a campaign, and its order."""
        self.spec(sid, status, **(fm or {}))
        cid = self.camp(state, sid=sid, **extra)
        if order:
            O.add(self.cfg, sid, "asked")
        return cid

    def set(self, cid, **kw):
        st = S.read_state(self.cfg, cid)
        st.update(kw)
        S.write_state(self.cfg, cid, st)

    def log(self, cid, type_, **payload):
        S.append_event(self.cfg, cid, type_, SC.with_defaults(type_, payload))

    def run(self, cid, run_id="001-implementer", timeout_s=7200):
        self.log(cid, "run.start", persona="implementer", run_id=run_id, timeout_s=timeout_s)

    def gate(self, cid, *failing, ok=False, **result):
        self.log(cid, "gate", ok=ok, results=[
            {"ok": ok, "summary": {"failing": list(failing)}, **result}])

    def raised(self, minutes=None):
        """The `order_late` events of one evaluation as `(order, reason, subject)`."""
        if minutes is not None:
            self.at(minutes)
        return sorted((e["data"]["order"], e["data"]["reason"], e["data"]["subject"])
                      for e in O.raise_due(self.cfg) if e["type"] == "order_late")

    def reasons(self, minutes=None):
        return [r for _, r, _ in self.raised(minutes)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    for extra in (repo / "docs/specs").glob("[0-9]*.md"):
        extra.unlink()
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    monkeypatch.setattr(O, "_git_cache", {})
    return Env(cfg, repo, monkeypatch)


# ---- progress --------------------------------------------------------------------------------

def test_stall_edge_milestones_and_wait_events(env):
    cid = env.work()
    assert env.raised(0) == []
    env.at(10)
    env.log(cid, "wait", cause="other", detail=None)          # not a milestone
    assert env.raised(14) == []
    assert env.raised(15.5) == [("SPEC-0001", "stalled", cid)]
    for at, kind, payload in ((20, "transition", {"from": "X", "to": "Y"}),
                              (40, "run.end", {"run_id": "r"}),
                              (60, "gate", {"ok": True, "results": []}),
                              (80, "backlog", {"ready": True, "blocked_by": []})):
        env.at(at)
        env.log(cid, kind, **payload)
        assert env.raised(at + 14) == [], kind
        assert env.reasons(at + 16) == ["stalled"], kind


def test_run_and_gate_in_flight_until_overdue(env):
    cid = env.work()
    env.run(cid, timeout_s=1800)
    assert env.raised(29) == []
    assert env.reasons(32) == ["stalled"]                       # overdue at 31 min
    env.log(cid, "run.end", run_id="001-implementer")
    env.set(cid, state="GATING")
    env.holds[cid] = {"since": (T0 + dt.timedelta(minutes=33)).isoformat()}
    assert env.raised(80) == []
    assert env.reasons(95) == ["stalled"]                       # past gate_budget_s
    env.holds.clear()
    env.waiting[cid] = {"campaign": cid}
    assert env.reasons(97) == ["no_slot"]                        # another reason: its own key


def test_repeated_test(env):
    cid = env.work(state="GATING")
    env.run(cid)
    env.gate(cid, "t::a", "t::b")
    env.gate(cid, "t::z", interrupted=True)                     # does not count
    env.at(5)
    env.gate(cid, "t::a", "t::b", "t::c")
    assert env.raised(19) == []
    assert env.raised(21) == [("SPEC-0001", "repeat_test", "t::a"),
                              ("SPEC-0001", "repeat_test", "t::b")]
    assert env.raised(23) == []


@pytest.mark.parametrize("gates", [
    [("t::a",), ("t::b",)],                       # distinct
    [("t::a",), None, ("t::a",)],                 # a passing gate in between
    [(), ()],                                     # a gate that reports no ids
])
def test_repeated_test_does_not_match(gates):
    ledger = [{"type": "gate", "ts": str(i), "ok": g is None,
               "results": [] if g is None else [{"ok": False, "summary": {"failing": list(g)}}]}
              for i, g in enumerate(gates)]
    assert OL.repeated_tests(ledger) == ([], None)


def test_repeated_test_reads_attempts():
    gate = {"type": "gate", "ok": False,
            "results": [{"ok": False, "attempts": [{"failing": ["t::a"]}]}]}
    assert OL.repeated_tests([{**gate, "ts": "1"}, {**gate, "ts": "2"}]) == (["t::a"], "2")


# ---- blockers --------------------------------------------------------------------------------

def queued_behind(env, blocker, sid="SPEC-0002", *, by=None, depends=None, order=True):
    entry = {"ref": blocker, "kind": "campaign", **({"by": by} if by else {})}
    return env.work(sid, "QUEUED", order=order, after=[entry],
                    fm={"depends_on": f"[{depends}]"} if depends else None)


def test_needed_blocker_gives_its_verdict(env):
    a = env.work("SPEC-0001", order=False)
    env.run(a)
    queued_behind(env, a, by="human")
    assert env.raised(0) == [] and env.raised(60) == []         # silent while it progresses
    env.log(a, "run.end", run_id="001-implementer")
    assert env.raised(80) == [("SPEC-0002", "stalled", a)]      # its verdict, naming the waiter


def test_blocker_in_the_same_order_gives_one_event_and_a_chain(env):
    env.spec("SPEC-0100", kind="epic")
    a = env.work("SPEC-0001", order=False, fm={"parent": "SPEC-0100"})
    env.spec("SPEC-0002", parent="SPEC-0100")
    env.spec("SPEC-0003", parent="SPEC-0100")
    b = env.camp("QUEUED", sid="SPEC-0002", after=[{"ref": a, "kind": "campaign"}])
    env.camp("QUEUED", sid="SPEC-0003", after=[{"ref": b, "kind": "campaign"}])
    O.add(env.cfg, "SPEC-0100", "asked")
    assert env.raised(20) == [("SPEC-0100", "stalled", a)]


def test_cycle_is_stalled(env):
    env.spec("SPEC-0001")
    env.spec("SPEC-0002")
    env.camp("QUEUED", sid="SPEC-0001", cid="C-a", after=[{"ref": "C-b", "kind": "campaign"}])
    env.camp("QUEUED", sid="SPEC-0002", cid="C-b", after=[{"ref": "C-a", "kind": "campaign"}])
    O.add(env.cfg, "SPEC-0001", "asked")
    assert env.raised(20) == [("SPEC-0001", "stalled", "C-a")]


def test_unneeded_wait_and_declared_dependency(env):
    env.spec("SPEC-0001")
    a = env.camp(sid="SPEC-0001")
    env.run(a)
    queued_behind(env, a, "SPEC-0002", by="conductor")
    queued_behind(env, a, "SPEC-0003", by="conductor", depends="SPEC-0001")
    queued_behind(env, a, "SPEC-0004", by="queue")
    assert env.raised(20) == [("SPEC-0002", "unneeded_wait", a)]


@pytest.mark.parametrize("agentic,judged_by_ordering", [
    ({}, True),                                                 # the default is `suggest`
    ({"ordering": {"mode": "suggest"}}, True),
    ({"ordering": {"mode": "auto"}}, True),
    ({"ordering": {"mode": "off"}}, False),
    ({"ordering": {"mode": "off"}, "project_ordering": {P: {"mode": "auto"}}}, True),
    ({"ordering": {"mode": "auto"}, "project_ordering": {P: {"mode": "off"}}}, False),
])
def test_orderings_own_wait_is_needed_while_ordering_is_on(env, agentic, judged_by_ordering):
    env.cfg.setdefault("agentic", {}).pop("ordering", None)
    env.cfg["agentic"].update(agentic)
    env.spec("SPEC-0001")
    a = env.camp(sid="SPEC-0001")
    env.run(a)
    queued_behind(env, a, "SPEC-0002", by="ordering")
    queued_behind(env, a, "SPEC-0003", by="conductor")
    queued_behind(env, a, "SPEC-0004", by="steward:Meta-Tools")
    unneeded = sorted(sid for sid, reason, _ in env.raised(20) if reason == "unneeded_wait")
    assert unneeded == ([] if judged_by_ordering else ["SPEC-0002"]) + ["SPEC-0003", "SPEC-0004"]


def test_a_just_merged_blocker_restarts_the_clock(env):
    a = env.work("SPEC-0001", order=False)
    env.run(a)
    b = queued_behind(env, a)
    env.log(b, "backlog", ready=False, blocked_by=[f"waiting on {a} (after)"])
    assert env.raised(0) == []
    env.at(120)
    env.set(a, state="MERGED")                  # the runner has not admitted the waiter yet
    assert env.raised(121) == [] and env.raised(134) == []
    assert env.reasons(137) == ["stalled"]


def test_blocker_release_known_from_the_ledger_only(env):
    a = env.work("SPEC-0001", "MERGED", order=False)
    b = queued_behind(env, a, order=False)
    env.log(b, "backlog", ready=False, blocked_by=[f"waiting on {a} (after)"])
    env.at(60)
    O.add(env.cfg, "SPEC-0002", "asked")
    assert env.raised(60) == [] and env.reasons(76) == ["stalled"]


# ---- forecast ---------------------------------------------------------------------------------

def forecast(high):
    return {"low": T0.isoformat(), "high": (T0 + dt.timedelta(minutes=high)).isoformat()}


def test_first_forecast_is_stored_once(env):
    cid = env.work()
    env.run(cid)
    env.forecasts = {cid: forecast(30)}
    assert env.raised(0) == []
    env.forecasts = {cid: forecast(500)}
    assert env.raised(29) == []
    assert env.raised(31) == [("SPEC-0001", "past_forecast", "SPEC-0001")]
    part = O.status(env.cfg, "SPEC-0001")["orders"][0]["parts"][0]
    assert part["first_forecast"] == forecast(30)
    assert part["late"]["reason"] == "past_forecast"


@pytest.mark.parametrize("trouble", ["runner_restart", "no_slot", "merge_held"])
def test_a_progressing_part_past_forecast_raises_only_past_forecast(env, trouble):
    cid = env.work(state="CLOSING" if trouble == "merge_held" else "IMPLEMENTING")
    env.forecasts = {cid: forecast(1)}
    env.run(cid, timeout_s=72000)
    if trouble == "runner_restart":
        env.lease["draining"] = {"since": T0.isoformat()}
    elif trouble == "no_slot":
        env.waiting[cid] = {"campaign": cid}
    else:
        env.log(cid, "wait", cause="merge_held", detail="x")
    got = [r for m in range(0, 120, 7) for r in env.reasons(m)]
    assert got == ["past_forecast"]


# ---- parts with no campaign ------------------------------------------------------------------

def epic(env, *items, sid="SPEC-0100"):
    env.spec(sid, kind="epic",
             body="## Breakdown / sub-specs\n\n" + "".join(f"- [ ] {i}\n" for i in items))
    O.add(env.cfg, sid, "asked")


def test_no_campaign_parts_one_at_a_time_after_dependencies(env):
    env.spec("SPEC-0009", "accepted")
    env.spec("SPEC-0001", parent="SPEC-0100", depends_on="[SPEC-0009]")
    env.spec("SPEC-0003", parent="SPEC-0100")
    env.spec("SPEC-0002", parent="SPEC-0100")
    epic(env, "second remainder", "first remainder")
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0100", "not_queued", "SPEC-0002")]
    env.spec("SPEC-0002", "done", parent="SPEC-0100")
    env.spec("SPEC-0009", "done")
    assert env.raised(22) == []                                # eligible now, clock starts
    assert env.raised(40) == [("SPEC-0100", "not_queued", "SPEC-0001")]
    env.spec("SPEC-0001", "done", parent="SPEC-0100")
    env.spec("SPEC-0003", "done", parent="SPEC-0100")
    assert env.raised(42) == []
    assert env.raised(60) == [("SPEC-0100", "unfiled_remainder", "second remainder")]


# ---- reasons ----------------------------------------------------------------------------------

def _human_hold(env, cid):
    env.set(cid, state="PARKED", park={"reason": "gates_failed", "park_request": {"by": "human"}})


def _stopped(env, cid):
    env.lease["held"] = False


def _closing_wait(env, cid):
    env.set(cid, state="CLOSING")
    env.log(cid, "wait", cause="merge_held", detail="dirty")


def _red(env, cid):
    _closing_wait(env, cid)
    env.red = {"open": True, "episode": 33}


TABLE = [
    # setup, reason, subject, cause
    (lambda env, c: env.set(c, state="PARKED", park={"reason": "human_decision"}),
     "waiting_human", "{cid}", "parked"),
    (_human_hold, "waiting_human", "{cid}", "parked"),
    (_red, "red_main", "33", "merge_held"),
    (_closing_wait, "merge_held", "dirty", "merge_held"),
    (_stopped, "runner_restart", "stopped", "runner_restart"),
    (lambda env, c: env.lease.update(draining={"since": T0.isoformat()}),
     "runner_restart", "draining", "runner_restart"),
    (lambda env, c: env.waiting.update({c: {"campaign": c}}), "no_slot", "gate", "gate_slot"),
    (lambda env, c: env.set(c, state="WAITING"), "no_slot", "campaign", "campaign_slot"),
    (lambda env, c: env.set(c, state="PARKED", park={"reason": "cost_cap"}),
     "parked", "cost_cap", "parked"),
    (lambda env, c: env.log(c, "wait", cause="gate_slot", detail=None),
     "stalled", "{cid}", "gate_slot"),
]


@pytest.mark.parametrize("setup,reason,subject,cause", TABLE)
def test_reason_table(env, setup, reason, subject, cause):
    cid = env.work()
    setup(env, cid)
    env.at(20)
    got = [e for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(e["data"]["reason"], e["data"]["subject"], e["data"]["cause"]) for e in got] == \
        [(reason, subject.format(cid=cid), cause)]
    assert (got[0]["campaign"], got[0]["spec_id"], got[0]["project"]) == (cid, "SPEC-0001", P)
    assert got[0]["data"]["idle_s"] >= 900
    assert cause in OL.WT.CAUSES


def test_all_slots_busy_is_no_slot(env, monkeypatch):
    cid = env.work(state="QUEUED")
    monkeypatch.setattr(Q, "slots_for", lambda cfg, profile_name=None: 0)
    assert env.raised(20) == [("SPEC-0001", "no_slot", "campaign")]
    assert S.read_state(env.cfg, cid)["state"] == "QUEUED"      # nothing is changed


def test_open_queued_building_parked_do_not_report_red_main(env):
    env.red = {"open": True, "episode": 33}
    env.work("SPEC-0001", "QUEUED")
    env.work("SPEC-0002", "IMPLEMENTING")
    env.work("SPEC-0003", "PARKED", park={"reason": "cost_cap"})
    assert "red_main" not in env.reasons(20)


@pytest.mark.parametrize("reason", ["red_main", "merge_held"])
def test_red_base_actions_name_the_repair_off_rule_spec_0856(reason):
    action = OL.ACTIONS[reason]
    assert OL.REPAIR_OFF in action
    for rule in ("repair off", "neither fix its red main nor run `resume-fix`",
                 "unless the human answered so", "without `--queue-owns`"):
        assert rule in action, rule


def test_not_served_carries_the_action(env, monkeypatch):
    monkeypatch.setattr(O, "_served", lambda *a, **k: False)
    env.spec("SPEC-0001", "done")
    O.add(env.cfg, "SPEC-0001", "asked")
    env.raised(0)
    env.at(20)
    got = [e for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(e["data"]["reason"], e["data"]["subject"]) for e in got] == \
        [("not_served", "SPEC-0001")]
    assert "nw dashboard status" in got[0]["data"]["action"] and got[0]["data"]["parts"] == 1


def test_a_finished_part_a_person_once_abandoned_waits_for_nobody(env, monkeypatch):
    """SPEC-0763"""
    monkeypatch.setattr(O, "_served", lambda *a, **k: False)
    monkeypatch.setattr(O, "_abandoned_by", lambda *a: "human")
    env.work("SPEC-0001", "ABANDONED", status="done")
    env.raised(0)
    assert env.reasons(20) == ["not_served"]


def test_a_restarting_server_makes_no_merged_part_late(env, monkeypatch):
    """SPEC-0761: the clock starts when a part is first seen unserved, and starts over once it was
    served; a server that stays down is reported once for all parts."""
    served = [True]
    monkeypatch.setattr(O, "_served", lambda *a, **k: served[0])
    monkeypatch.setattr(O, "_merged_product", lambda world, st: st.get("state") == "MERGED")
    for n in (1, 2, 3):
        env.work(f"SPEC-000{n}", "MERGED", status="done",
                 close={"merged_sha": f"{n}" * 40, "merged_at": T0.isoformat()})
    env.spec("SPEC-0009", "accepted")
    doc = O.load(env.cfg)                       # one open order holds all three
    parts = [p for o in doc["orders"] for p in o["parts"]]
    doc["orders"] = [{**doc["orders"][0], "live_at": None, "parts": parts,
                      "members": [m for o in doc["orders"] for m in o["members"]]}]
    O._save(env.cfg, doc)
    monkeypatch.setattr(O, "_is_open", lambda order: True)
    env.raised(6000)
    for at, up in ((6010, False), (6012, True), (6030, False), (6040, False)):
        served[0] = up
        assert env.raised(at) == [], at
    env.at(6046)
    got = [e["data"] for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(d["reason"], d["parts"], d["idle_s"]) for d in got] == [("not_served", 3, 960)]
    assert env.raised(6060) == []
    served[0] = True
    assert env.raised(6070) == []
    served[0] = False
    env.raised(6080)
    assert env.reasons(6096) == ["not_served"]              # a new outage is a new event


# ---- once, clearing, part keys ----------------------------------------------------------------

def test_once_while_late_and_again_after_progress(env):
    cid = env.work()
    assert env.reasons(16) == ["stalled"] and env.reasons(30) == []
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    assert env.reasons(32) == []
    assert env.reasons(50) == ["stalled"]


def test_part_state_survives_a_new_spec_and_folding(env):
    iid = env.idea()
    cid = env.camp(idea=iid, kind="idea")
    O.add(env.cfg, iid, "asked")
    env.forecasts = {cid: forecast(5)}
    env.run(cid, timeout_s=72000)
    assert env.reasons(10) == ["past_forecast"]
    env.forecasts = {cid: forecast(900)}
    env.spec("SPEC-0001", source_idea=iid)
    env.set(cid, spec_id="SPEC-0001")
    assert env.reasons(12) == []
    env.spec("SPEC-0100", kind="epic")
    env.spec("SPEC-0001", source_idea=iid, parent="SPEC-0100")
    assert env.reasons(14) == []
    doc = O.status(env.cfg)["orders"]
    assert [o["ref"] for o in doc] == ["SPEC-0100"]
    assert doc[0]["parts"][0]["first_forecast"] == forecast(5)


def test_shared_idea_parts_hand_over_the_idea_state():
    parts = [{"idea": "IDEA-1", "spec": s, "node": s} for s in ("SPEC-0002", "SPEC-0001")]
    keys = O.part_keys(parts)
    state = {"IDEA-1": {"fired": [1]}}
    O.adopt_part_state(state, parts, keys)
    assert keys == ["SPEC-0002", "SPEC-0001"] and state == {"SPEC-0001": {"fired": [1]}}


# ---- live, unconfirmed, callers ---------------------------------------------------------------

def types(events):
    return [e["type"] for e in events]


def test_order_live_once_also_when_a_command_closed_it(env):
    env.spec("SPEC-0005", "done")
    O.add(env.cfg, "SPEC-0005", "old")                          # closed before the first run
    cid = env.work()
    assert types(O.raise_due(env.cfg)) == []
    env.spec("SPEC-0001", "done")
    env.set(cid, state="MERGED")
    env.at(2)
    CliRunner().invoke(cli, ["order", "status"])                # closes the order
    got = O.raise_due(env.cfg)
    assert types(got) == ["order_live"] and got[0]["data"] == {"order": "SPEC-0001"}
    env.at(4)
    assert O.raise_due(env.cfg) == []


def test_events_wake_the_conductor():
    for kind in ("order_late", "order_live", "orders_unconfirmed"):
        assert kind in E.EVENT_TYPES and quiet.RULES[kind] == "wake"


def test_epics_from_before_are_unconfirmed_until_added(env):
    env.spec("SPEC-0100", kind="epic", body="## Breakdown / sub-specs\n\n- [ ] a remainder\n")
    env.spec("SPEC-0001", parent="SPEC-0100")
    got = O.raise_due(env.cfg)
    assert types(got) == ["orders_unconfirmed"] and got[0]["data"] == {"orders": ["SPEC-0100"]}
    assert env.raised(20) == []
    assert O.status(env.cfg)["orders"][0]["unconfirmed"]
    r = CliRunner().invoke(cli, ["order", "add", "SPEC-0100", "--why", "yes"])
    assert r.exit_code == 0, r.output
    assert env.raised(40) == [("SPEC-0100", "not_queued", "SPEC-0001")]
    env.spec("SPEC-0200", kind="epic")
    env.spec("SPEC-0201", parent="SPEC-0200")
    env.raised(42)
    assert env.raised(60) == [("SPEC-0200", "not_queued", "SPEC-0201")]


def test_sync_without_a_runner_and_the_throttle(env):
    cid = env.work()
    env.lease["held"] = False
    env.at(20)
    late = [e for e in E.sync(env.cfg) if e["type"] == "order_late"]
    assert [e["data"]["reason"] for e in late] == ["runner_restart"]
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    env.at(20.5)
    assert O.raise_due(env.cfg) == []                           # under 60 s: not evaluated
    assert not [e for e in E.sync(env.cfg) if e["type"] == "order_late"]


def test_two_callers_raise_no_duplicate(env):
    import threading
    env.work()
    env.at(20)
    threads = [threading.Thread(target=O.raise_due, args=(env.cfg,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(E.read_since(env.cfg, 0, types=["order_late"])) == 1


def test_off_raises_nothing_and_failures_break_nothing(env, monkeypatch, caplog):
    env.work()
    env.at(20)
    env.cfg["agentic"]["orders"] = {"enabled": False}
    assert O.raise_due(env.cfg) == []
    env.cfg["agentic"]["orders"] = {"enabled": True}

    def boom(*a, **k):
        raise RuntimeError("boom")

    with caplog.at_level(logging.ERROR, "orders"):
        monkeypatch.setattr(OL, "evaluate", boom)
        O.tick(env.cfg)
        assert "boom" in caplog.text
        caplog.clear()
        E.sync(env.cfg)
        assert "boom" in caplog.text
    assert not E.read_since(env.cfg, 0, types=["order_late"])


def test_one_failing_order_does_not_stop_the_others(env, monkeypatch):
    env.work("SPEC-0001")
    env.work("SPEC-0002")
    real = OL._Order.evaluate

    def flaky(self, emit):
        if self.order["ref"] == "SPEC-0001":
            raise RuntimeError("boom")
        real(self, emit)

    monkeypatch.setattr(OL._Order, "evaluate", flaky)
    assert [o for o, _, _ in env.raised(20)] == ["SPEC-0002"]


def test_status_shows_lateness_in_text_and_json(env):
    cid = env.work()
    env.raised(20)
    r = CliRunner().invoke(cli, ["order", "status", "SPEC-0001", "--json"])
    part = json.loads(r.output)["orders"][0]["parts"][0]
    assert part["late"] == {"reason": "stalled", "subject": cid, "cause": "other",
                            "since": (T0 + dt.timedelta(minutes=15)).isoformat(),
                            "event": 1, "action": None, "owns_until": None}
    assert part["first_forecast"] is None
    text = CliRunner().invoke(cli, ["order", "status"], env={"COLUMNS": "200"}).output
    assert "stalled" in text and "first forecast" in text


# ---- a blocker in the same order that the order does not report ----------------------------------

def late_events(env, minutes):
    env.at(minutes)
    return [(e["data"]["part"], e["data"]["reason"], e["data"]["subject"])
            for e in O.raise_due(env.cfg) if e["type"] == "order_late"]


def test_a_same_order_blocker_that_cannot_report_leaves_the_waiter_to_report(env):
    env.spec("SPEC-0009")                                       # outside the epic, stalls
    env.spec("SPEC-0100", kind="epic")
    env.spec("SPEC-0001", parent="SPEC-0100", depends_on="[SPEC-0009]")
    env.spec("SPEC-0002", parent="SPEC-0100", depends_on="[SPEC-0001]")
    env.camp("QUEUED", sid="SPEC-0002")
    O.add(env.cfg, "SPEC-0100", "asked")
    assert env.raised(0) == []
    assert late_events(env, 20) == [("SPEC-0002", "not_queued", "SPEC-0009")]
    assert env.raised(25) == []


def test_a_waiter_behind_an_eligible_part_that_is_not_the_chosen_one(env):
    env.spec("SPEC-0100", kind="epic")
    env.spec("SPEC-0001", parent="SPEC-0100")
    env.spec("SPEC-0002", parent="SPEC-0100")
    env.spec("SPEC-0003", parent="SPEC-0100", depends_on="[SPEC-0002]")
    env.camp("QUEUED", sid="SPEC-0003")
    O.add(env.cfg, "SPEC-0100", "asked")
    assert env.raised(0) == [] and env.raised(10) == []
    assert sorted(late_events(env, 20)) == [("SPEC-0001", "not_queued", "SPEC-0001"),
                                            ("SPEC-0003", "not_queued", "SPEC-0002")]
    assert env.raised(25) == [] and env.raised(40) == []
    parts = {p["id"]: p for p in O.status(env.cfg)["orders"][0]["parts"]}
    assert parts["SPEC-0003"]["late"]["subject"] == "SPEC-0002"


# ---- the runner tick, gates seen through the lease, the close train ------------------------------

def test_the_runner_tick_raises(env):
    env.work()
    env.at(20)
    O.tick(env.cfg)
    assert [e["data"]["reason"] for e in E.read_since(env.cfg, 0, types=["order_late"])] == \
        ["stalled"]


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_a_gate_known_from_the_runner_lease_until_its_budget(env, state):
    cid = env.work(state=state)
    env.log(cid, "transition", **{"from": "X", "to": state})
    env.lease["in_flight"] = [cid]                              # no slot hold
    assert env.raised(30) == [] and env.raised(59) == []
    assert env.reasons(62) == ["stalled"]                       # past gate_budget_s


def test_a_held_merge_in_the_lease_is_not_a_gate_in_flight(env):
    cid = env.work(state="CLOSING")
    env.log(cid, "transition", **{"from": "X", "to": "CLOSING"})     # the lease's budget starts
    env.log(cid, "wait", cause="merge_held", detail="dirty")
    env.lease["in_flight"] = [cid]
    assert env.raised(20) == [("SPEC-0001", "merge_held", "dirty")]


def test_a_close_queued_behind_another_campaign(env):
    head = env.work("SPEC-0001", "CLOSING", order=False)
    env.run(head)
    waiter = env.work("SPEC-0002", "CLOSING", closing={"queued_behind": head})
    assert env.raised(0) == [] and env.raised(60) == []         # silent while the head moves
    env.log(head, "run.end", run_id="001-implementer")
    assert env.raised(80) == [("SPEC-0002", "stalled", head)]
    env.set(head, state="MERGED")
    env.set(waiter, closing={"head_since": (T0 + dt.timedelta(minutes=100)).isoformat()})
    assert env.raised(110) == [] and env.raised(113) == []
    assert env.raised(116) == [("SPEC-0002", "stalled", waiter)]    # 900 s from `head_since`


# ---- waiting for the human -----------------------------------------------------------------------

def test_an_open_escalation_waits_for_the_human(env, monkeypatch):
    cid = env.work()
    monkeypatch.setattr(OL.ESC, "open_for",
                        lambda cfg, c: {"id": "ESC-7"} if c == cid else None)
    env.at(20)
    got = [e["data"] for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(d["reason"], d["subject"], d["cause"]) for d in got] == \
        [("waiting_human", "ESC-7", "other")]


def test_a_human_hold_on_a_campaign_that_is_not_parked(env):
    env.work(state="QUEUED", park_requested={"reason": "human", "by": "human"})
    env.at(20)
    got = [e["data"] for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(d["reason"], d["subject"], d["cause"]) for d in got] == \
        [("waiting_human", "SPEC-0001", "other")]


def test_abandoned_by_a_human_waits_for_the_human(env):
    cid = env.work(state="ABANDONED", order=False)
    S.append_event(env.cfg, cid, "close", SC.with_defaults("close", {"mode": "abandoned"}),
                   by="human")
    O.add(env.cfg, "SPEC-0001", "asked")
    assert env.raised(0) == []
    env.at(20)
    got = [e["data"] for e in O.raise_due(env.cfg) if e["type"] == "order_late"]
    assert [(d["reason"], d["subject"], d["cause"]) for d in got] == \
        [("waiting_human", "SPEC-0001", "other")]


# ---- unconfirmed epics and the text status -------------------------------------------------------

def test_an_unconfirmed_epic_raises_no_unfiled_remainder(env):
    env.spec("SPEC-0100", kind="epic", body="## Breakdown / sub-specs\n\n- [ ] a remainder\n")
    assert types(O.raise_due(env.cfg)) == ["orders_unconfirmed"]
    assert env.raised(20) == []
    O.add(env.cfg, "SPEC-0100", "yes")
    assert env.raised(40) == [("SPEC-0100", "unfiled_remainder", "a remainder")]


def test_text_status_shows_the_forecast_and_the_unconfirmed_marker(env):
    env.spec("SPEC-0100", kind="epic")
    env.spec("SPEC-0001", parent="SPEC-0100")
    cid = env.camp(sid="SPEC-0001")
    env.forecasts = {cid: forecast(30)}
    env.raised(0)
    text = CliRunner().invoke(cli, ["order", "status"], env={"COLUMNS": "300"}).output
    assert forecast(30)["low"] in text and forecast(30)["high"] in text
    assert "unconfirmed" in text


# ---- the replay of 2026-12-26 -----------------------------------------------------------------

def test_replay_of_2026_12_26(env):
    env.red = {"open": True, "episode": 33}
    env.work("SPEC-0001", "CLOSING")                            # finished, held by red main
    gating = env.work("SPEC-0002", "GATING")                    # two unreliable tests
    env.run(gating)
    env.gate(gating, "tests/test_a.py::a", "tests/test_b.py::b")
    env.gate(gating, "tests/test_a.py::a", "tests/test_b.py::b")
    step = env.work("SPEC-0003", "IMPLEMENTING")                # three steps behind a running one
    env.run(step)
    steps = [step]
    for sid in ("SPEC-0004", "SPEC-0005", "SPEC-0006"):
        steps.append(queued_behind(env, steps[-1], sid, by="conductor"))
    env.spec("SPEC-0007", "done",
             body="## Split remainders\n\n- roadmap page (IDEA-1699) — the page\n")
    O.add(env.cfg, "SPEC-0007", "asked")
    env.work("SPEC-0008", "PARKED", park={"reason": "human_decision"})   # unreported
    busy = env.work("SPEC-0009")
    env.run(busy)

    seen = [r for m in (0, 5, 16, 30, 45) for r in env.raised(m)]
    assert sorted(seen) == sorted([
        ("SPEC-0001", "red_main", "33"),
        ("SPEC-0002", "repeat_test", "tests/test_a.py::a"),
        ("SPEC-0002", "repeat_test", "tests/test_b.py::b"),
        ("SPEC-0004", "unneeded_wait", steps[0]),
        ("SPEC-0005", "unneeded_wait", steps[1]),
        ("SPEC-0006", "unneeded_wait", steps[2]),
        ("SPEC-0007", "unfiled_remainder", "roadmap page (IDEA-1699)"),
        ("SPEC-0008", "waiting_human", S.list_campaigns(env.cfg, spec_id="SPEC-0008")[0]["id"]),
    ])


def _held_and_red(env, cid):
    _red(env, cid)
    _human_hold(env, cid)
    env.set(cid, state="PARKED")


@pytest.mark.parametrize("setup,first", [
    (_held_and_red, "waiting_human"),
    (lambda env, c: (_red(env, c), _stopped(env, c)), "red_main"),
    (lambda env, c: (_closing_wait(env, c), _stopped(env, c)), "merge_held"),
    (lambda env, c: (env.gate(c, "t::a"), env.gate(c, "t::a"), _stopped(env, c)), "repeat_test"),
    (lambda env, c: (env.waiting.update({c: {}}), env.waiting.update({c: {"campaign": c}}),
                     _stopped(env, c)), "runner_restart"),
    (lambda env, c: (env.set(c, state="PARKED", park={"reason": "cost_cap"}),
                     env.waiting.update({c: {"campaign": c}})), "no_slot"),
])
def test_first_matching_reason_wins(env, setup, first):
    cid = env.work()
    setup(env, cid)
    assert env.reasons(20) == [first]


def test_quiet_never_holds_these(env):
    for kind in ("order_late", "order_live", "orders_unconfirmed"):
        assert quiet.classify(env.cfg, {"type": kind, "data": {}}, None) == "wake"


def test_a_held_events_lock_records_nothing_and_the_next_look_raises_it(env, monkeypatch):
    """`sync` calls this: it gives up as `sync` does, and never loses or repeats an event."""
    env.work()
    assert env.raised(0) == []
    before = O.load(env.cfg)
    monkeypatch.setattr(E, "LOCK_DEADLINE_S", 0.05)
    env.at(16)
    with E._locked(E._lock_path(env.cfg)), pytest.raises(E.EventsLocked):
        O.raise_due(env.cfg)
    assert O.load(env.cfg)["evaluated_at"] == before["evaluated_at"]
    assert [e["type"] for e in O.raise_due(env.cfg)] == ["order_late"]
    assert O.raise_due(env.cfg) == []


# ---- a wait on a built idea whose split-off parts are open (SPEC-0776) ---------------------------

def built(env, *lines, sid="SPEC-0001"):
    """An idea that is merged and has a `done` spec with the split `lines`, with no `:CAMPAIGN:` or
    `:SPEC:` link left on it."""
    iid = env.idea("built")
    env.spec(sid, "done", "## Split remainders\n\n" + "\n".join(lines), source_idea=iid)
    env.camp("MERGED", sid=sid, idea=iid, kind="idea")
    return iid


def part_line(iid):
    return f"- {iid} — Part — the rest"


def waiter_on(env, iid, *, by="human"):
    """A, in an order, waits on the idea `iid`; B, in an order, waits on A."""
    a = env.work("SPEC-0002", "QUEUED", after=[{"ref": iid, "kind": "idea", "by": by}])
    queued_behind(env, a, "SPEC-0003", by="human")
    return a


def test_a_wait_on_a_built_idea_is_judged_on_its_open_part(env):
    part = env.idea("part")
    iid = built(env, part_line(part))
    pc = env.camp(idea=part, kind="idea")
    env.run(pc)
    waiter_on(env, iid)
    assert env.raised(0) == [] and env.raised(60) == []
    env.log(pc, "run.end", run_id="001-implementer")
    assert env.raised(76) == [("SPEC-0002", "stalled", pc), ("SPEC-0003", "stalled", pc)]


def test_an_open_part_that_nobody_queued_is_not_queued(env):
    part = env.idea("part")
    waiter_on(env, built(env, part_line(part)))
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0002", "not_queued", part),
                              ("SPEC-0003", "not_queued", part)]


def test_the_parts_judged_are_the_ones_the_queue_waits_for(env):
    nested, part, later = env.idea("nested"), env.idea("part"), env.idea("later")
    sid = "SPEC-0004"                               # the part is built, its own split is not
    env.spec(sid, "done", "## Split remainders\n\n" + part_line(nested), source_idea=part)
    env.camp("MERGED", sid=sid, idea=part, kind="idea")
    iid = built(env, part_line(part), part_line(later))
    a = env.work("SPEC-0002", "QUEUED", after=[{"ref": iid, "kind": "idea", "by": "human"}])
    env.camp("QUEUED", idea=later, kind="idea", after=[{"ref": a, "kind": "campaign"}])
    [why] = Q.after_whys(env.cfg, S.read_state(env.cfg, a), {"ref": iid, "kind": "idea"})
    assert Q.waiting_on_ids([why]) == [nested]
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0002", "not_queued", nested)]


def test_an_unneeded_wait_on_a_built_idea_names_the_idea(env):
    part = env.idea("part")
    iid = built(env, part_line(part))
    env.work("SPEC-0002", "QUEUED", after=[{"ref": iid, "kind": "idea", "by": "conductor"}])
    assert env.raised(20) == [("SPEC-0002", "unneeded_wait", iid)]


def test_a_part_built_by_a_spec_campaign_is_judged_on_it(env):
    part = env.idea("part")
    iid = built(env, part_line(part))
    OW.set_property(env.cfg, Q._idea_task(env.cfg, part), "SPEC", "SPEC-0005")
    ORG.invalidate_tasks_cache()
    env.spec("SPEC-0005", source_idea=part)
    pc = env.camp(sid="SPEC-0005")                              # no idea link
    env.run(pc, timeout_s=1800)
    waiter_on(env, iid)
    assert env.raised(0) == []
    assert env.raised(32) == [("SPEC-0002", "stalled", pc), ("SPEC-0003", "stalled", pc)]


def test_a_wait_on_an_unbuilt_idea_is_judged_on_the_idea(env):
    waiter_on(env, unbuilt := env.idea("unbuilt"))
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0002", "not_queued", unbuilt),
                              ("SPEC-0003", "not_queued", unbuilt)]


def test_a_spec_of_another_project_is_looked_up_there(env):
    env.work("SPEC-0001")
    cids = {p: env.camp(sid="SPEC-0007", project=p) for p in (P, "Other")}
    run = OL._Run(env.cfg, O._World(env.cfg), env.now)
    order = OL._Order(run, O.load(env.cfg)["orders"][0])
    waiter = order.units[0]
    assert order.resolve(waiter, "SPEC-0007", "Other")["st"]["id"] == cids["Other"]
    assert order.resolve(waiter, "SPEC-0007")["st"]["id"] == cids[P]


def test_a_spec_part_of_another_project_is_judged_in_that_project(env, tmp_path):
    """The built idea and the spec part it split off are in "Other"; this project has a spec with
    the part's number too, whose campaign progresses."""
    other = tmp_path / "other"
    there = {"project": "Other", "repo": {"root": str(other), "base": "main"}}
    iid = env.idea("built")
    _write(other, "docs/specs/0001-s.md",
           f"---\nid: SPEC-0001\ntitle: t\nstatus: done\nsource_idea: {iid}\n---\n\n"
           "## Split remainders\n\n- SPEC-0007 — Part\n")
    _write(other, "docs/specs/0007-s.md",
           "---\nid: SPEC-0007\ntitle: t\nstatus: accepted\n---\n\n")
    env.camp("MERGED", sid="SPEC-0001", idea=iid, kind="idea", **there)
    env.spec("SPEC-0007")
    env.run(env.camp(sid="SPEC-0007"))
    pc = env.camp(sid="SPEC-0007", **there)
    waiter_on(env, iid)
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0002", "stalled", pc), ("SPEC-0003", "stalled", pc)]


@pytest.mark.parametrize("direct_first", [False, True])
def test_a_part_two_waits_lead_to_is_needed_if_either_is(env, direct_first):
    part = env.idea("part")
    iid = built(env, part_line(part))
    after = [{"ref": iid, "kind": "idea", "by": "human"},
             {"ref": part, "kind": "idea", "by": "conductor"}]
    env.work("SPEC-0002", "QUEUED", after=after[::-1] if direct_first else after)
    assert env.raised(0) == []
    assert env.raised(20) == [("SPEC-0002", "not_queued", part)]


# ---- usage limits (SPEC-0872) ----------------------------------------------------------------

def _limit(env, minutes=180, backend="claude"):
    """A holding period of `backend` from T0."""
    path = UL.periods_path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "id": "p", "backend": backend, "kind": "weekly", "start": T0.isoformat(),
        "until": (T0 + dt.timedelta(minutes=minutes)).isoformat(), "end": None}) + "\n")


def _limited(env, state="IMPLEMENTING", **kw):
    cid = env.work(state=state)
    _limit(env, **kw)
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    return cid


def test_a_usage_limit_is_the_reason_in_place_of_stalled(env):
    _limited(env)
    env.at(20)
    events = [e for e in O.raise_due(env.cfg)]
    late = [e["data"] for e in events if e["type"] == "order_late"]
    assert [(d["reason"], d["subject"], d["cause"]) for d in late] == [
        ("usage_limit", "claude", "usage_limit")]
    action = late[0]["action"]
    assert "wait for the reset" in action and "never switch backends or raise a cap" in action
    assert not [e for e in events if "suggest" in e["type"]]


@pytest.mark.parametrize("seen,in_force", [(15, True), (1, False)])
def test_a_current_held_period_counts_as_the_limit_in_force(env, seen, in_force):
    """SPEC-0900: no limit period holds; the forecast held a step, `seen` minutes after T0."""
    cid = env.work()
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    UF.note_holds(env.cfg, {("claude", "five_hour"): {cid}},
                  (T0 + dt.timedelta(minutes=seen)).timestamp())
    assert (env.reasons(20) == ["usage_limit"]) is in_force


def test_a_usage_limit_goes_before_a_campaign_slot(env):
    _limited(env, state="WAITING")
    assert env.raised(20) == [("SPEC-0001", "usage_limit", "claude")]


def test_a_limited_item_waiting_for_a_gate_slot_stays_no_slot(env):
    cid = _limited(env)
    env.waiting[cid] = {"campaign": cid}
    assert env.raised(20) == [("SPEC-0001", "no_slot", "gate")]


def test_a_usage_limit_goes_after_the_runner(env):
    _limited(env)
    env.lease["draining"] = {"since": T0.isoformat()}
    assert env.raised(20) == [("SPEC-0001", "runner_restart", "draining")]


def test_a_limited_item_past_its_forecast_not_yet_stalled_reports_the_limit(env):
    cid = env.work()
    env.forecasts = {cid: forecast(1)}
    _limit(env)
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    assert env.raised(5) == [("SPEC-0001", "usage_limit", "claude")]
    part = O.status(env.cfg, "SPEC-0001")["orders"][0]["parts"][0]
    assert part["late"]["reason"] == "usage_limit" and part["late"]["cause"] == "usage_limit"
    (_, _, first), = OL.latenesses(O.load(env.cfg)["orders"][0])
    assert env.raised(10) == []                                 # raised once, and its record stays
    (_, _, record), = OL.latenesses(O.load(env.cfg)["orders"][0])
    assert record == first


def test_a_progressing_part_past_forecast_reports_past_forecast_once_the_limit_ends(env):
    cid = env.work()
    env.forecasts = {cid: forecast(1)}
    _limit(env, minutes=8)
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    assert env.reasons(5) == ["usage_limit"]
    assert env.reasons(10) == ["past_forecast"]
    assert env.reasons(12) == []
    (_, _, record), = OL.latenesses(O.load(env.cfg)["orders"][0])
    assert record["key"] == ["past_forecast", ""]


def test_a_limited_item_that_is_neither_stalled_nor_past_forecast_raises_nothing(env):
    _limited(env)
    assert env.raised(5) == []


def test_a_limit_of_another_backend_is_not_the_reason(env):
    cid = env.work()
    _limit(env, backend="cursor")
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    assert env.raised(20) == [("SPEC-0001", "stalled", cid)]


def test_an_ended_limit_is_not_the_reason(env):
    cid = env.work()
    env.forecasts = {cid: forecast(1)}
    _limit(env, minutes=2)
    env.log(cid, "wait", cause="usage_limit", detail="claude")
    assert env.reasons(5) == ["past_forecast"]
    assert env.reasons(20) == []                                # the same past_forecast key
