"""SPEC-0507: an exclusive timeout re-gate (SPEC-0311) cannot starve: closes that re-gate
yield to it, its wait is noted on the campaign ledger, and it is bounded by
`agentic.gates.exclusive_wait_max_s`."""
import datetime as dt
import threading
from concurrent.futures import Future

import pytest
from test_agentic_queue import _gate_run, _state, opened  # noqa: F401  (opened is a fixture)
from waits import until

from nightwright.agentic import close as CL
from nightwright.agentic import gate_slots
from nightwright.agentic import gates as G
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK

pytestmark = pytest.mark.fast

NOW = dt.datetime(2026, 11, 9, 16, 0, 0).astimezone()


def _ago(seconds: float) -> str:
    return S.now_iso(dt.datetime.now().astimezone() - dt.timedelta(seconds=seconds))


def _gs(cid, entered=None):
    st = _state("GATING", id=cid)
    if entered:
        st["gate_exclusive"] = {"entered_at": entered}
    return st


def _notes(cfg, cid, since=0):
    return [e["text"] for e in S.read_ledger(cfg, cid)[since:] if e["type"] == "note"]


# ---- pure ------------------------------------------------------------------------------------

def test_exclusive_wait_max_setting():
    assert Q.exclusive_wait_max_s({}) == Q.EXCLUSIVE_WAIT_MAX_S
    for raw, want in ((600, Q.EXCLUSIVE_WAIT_MAX_S), (120, 120), (90.5, 90),
                      (0, Q.EXCLUSIVE_WAIT_MAX_S),
                      (-5, Q.EXCLUSIVE_WAIT_MAX_S), (True, Q.EXCLUSIVE_WAIT_MAX_S),
                      ("600", Q.EXCLUSIVE_WAIT_MAX_S), (None, Q.EXCLUSIVE_WAIT_MAX_S)):
        cfg = {"agentic": {"gates": {"exclusive_wait_max_s": raw}}}
        assert Q.exclusive_wait_max_s(cfg) == want, raw


@pytest.mark.parametrize("entered,expired", [
    (None, False),                                           # no marker: never expires
    ((NOW - dt.timedelta(seconds=100)).isoformat(), False),
    ((NOW - dt.timedelta(seconds=1200)).isoformat(), False),  # exactly the bound: still waits
    ((NOW - dt.timedelta(seconds=1201)).isoformat(), True),
    ("not-a-time", True),                                    # unreadable: waited forever
])
def test_expired_exclusives_table(entered, expired):
    assert Q.expired_exclusives([_gs("A", entered)], NOW, 1200) == (["A"] if expired else [])


def test_expired_exclusives_order_and_purity():
    old = (NOW - dt.timedelta(hours=2)).isoformat()
    older = (NOW - dt.timedelta(hours=3)).isoformat()
    a, b, c = _gs("A", old), _gs("B", older), _gs("C", NOW.isoformat())
    before = [dict(x) for x in (a, b, c)]
    assert Q.expired_exclusives([a, c, b], NOW, 1200) == ["B", "A"]
    assert [a, b, c] == before
    # SPEC-0311's selection itself is unchanged
    assert Q.select_gate_starts([a, c], 1, False) == []
    assert Q.select_gate_starts([c, a], 0, False) == ["A"]


# ---- the ca46 reproduction (tick level) ------------------------------------------------------

def test_ca46_reproduction(opened, monkeypatch):
    """The campaign SPEC-0476-20261109-ca46 state of 2026-11-09 15:44: B's gate (SPEC-0490) is
    in flight; X (IDEA-1039) has waited exclusive since 14:54; CA (ca46) enters exclusive behind
    it; K is CLOSING with a close that re-gates. Before SPEC-0507, K's close started beside the
    pending exclusives (keeping the drain going) and CA waited with nothing on its ledger. Now:
    K yields, CA and X each get one note naming what they wait for, and the order is B, X, CA,
    then K."""
    cfg, base_id, _ctx = opened
    base = S.read_state(cfg, base_id)
    ids, started, events = {}, [], {k: threading.Event() for k in ("B", "X", "CA", "K")}

    def clone(name, state, **over):
        ids[name] = f"{base_id}-{name}"
        S.write_state(cfg, ids[name], dict(base, id=ids[name], state=state,
                                           counters=dict(base["counters"]), **over))

    def name_of(state):
        return next(k for k, v in ids.items() if v == state["id"])

    def fake_gate(ctx, state):
        name = name_of(state)
        started.append(name)
        events[name].wait(10)
        return Q.StepResult(state["id"], Q.Step("gate"), "GATING",
                            gate_run=_gate_run(1, ("test", True, True, False)))

    def fake_close(ctx, state):
        started.append(f"{name_of(state)}:close")
        events["K"].wait(10)
        return Q.StepResult(state["id"], Q.Step("close"), state["state"], error="faked")

    def finish(name):
        events[name].set()
        pool.flights[ids[name]].tasks[0][1].result(10)

    monkeypatch.setattr(Q, "_do_gate", fake_gate)
    monkeypatch.setattr(Q, "_do_prepare_close", fake_close)
    S.write_state(cfg, base_id, dict(base, state="PARKED", park={
        "reason": "x", "detail": "", "resume_to": "IMPLEMENTING"}))
    pool = Q.StepPool()
    try:
        clone("B", "GATING")
        Q.tick(cfg, pool=pool)
        assert until(lambda: started == ["B"])
        clone("X", "GATING", gate_exclusive={"entered_at": _ago(120)})   # within SPEC-0523's bound
        clone("CA", "GATING", gate_exclusive={"entered_at": _ago(60)})
        clone("K", "CLOSING")
        for _ in range(3):                                   # the runner keeps ticking
            Q.tick(cfg, pool=pool)
        assert started == ["B"]                              # no close joins the drain
        ca_notes, x_notes = _notes(cfg, ids["CA"]), _notes(cfg, ids["X"])
        assert len(ca_notes) == 1 and len(x_notes) == 1      # once per marker, not per tick
        assert ids["B"] in ca_notes[0] and f"queued behind exclusive re-gate(s) {ids['X']}" \
            in ca_notes[0]
        assert ids["B"] in x_notes[0] and "queued behind" not in x_notes[0]
        assert any("close re-gate waits for exclusive" in t for t in _notes(cfg, ids["K"]))
        finish("B")
        Q.tick(cfg, pool=pool)                               # B drained: the oldest goes alone
        assert until(lambda: started == ["B", "X"])
        Q.tick(cfg, pool=pool)
        assert started == ["B", "X"]
        finish("X")
        Q.tick(cfg, pool=pool)
        assert until(lambda: started == ["B", "X", "CA"])
        Q.tick(cfg, pool=pool)
        assert started == ["B", "X", "CA"]                   # K still yields to the running CA
        finish("CA")
        Q.tick(cfg, pool=pool)
        assert until(lambda: started == ["B", "X", "CA", "K:close"])
    finally:
        for e in events.values():
            e.set()
        pool.shutdown()


# ---- expiry ----------------------------------------------------------------------------------

def _fly(pool, ctx, state, kind):
    from concurrent.futures import Future
    fl = Q._Flight(state, ctx)
    fl.tasks.append((Q.Step(kind), Future(), None))
    pool.flights[state["id"]] = fl


def test_expired_exclusive_starts_non_exclusively(opened):
    cfg, cid, ctx = opened
    st = S.read_state(cfg, cid)
    st.update(state="GATING", gate_exclusive={"entered_at": _ago(Q.EXCLUSIVE_WAIT_MAX_S + 60)})
    S.write_state(cfg, cid, st)
    n0 = len(S.read_ledger(cfg, cid))
    pool = Q.StepPool()
    _fly(pool, ctx, _state("GATING", id="B"), "gate")       # a normal gate still running
    busy = [S.read_state(cfg, cid), _gs("C")]
    assert Q._gate_starts(ctx, pool, busy, set(), {"B"}) == {cid, "C"}
    assert not Q.gate_exclusive(busy[0]) and not Q.gate_exclusive(S.read_state(cfg, cid))
    notes = _notes(cfg, cid, n0)
    assert len(notes) == 1 and "starting non-exclusively" in notes[0] and "B" in notes[0]
    assert f"(max {Q.EXCLUSIVE_WAIT_MAX_S}s)" in notes[0]


def test_no_expiry_beside_a_running_exclusive_gate(opened):
    cfg, cid, ctx = opened
    st = S.read_state(cfg, cid)
    st.update(state="GATING", gate_exclusive={"entered_at": _ago(Q.EXCLUSIVE_WAIT_MAX_S + 60)})
    S.write_state(cfg, cid, st)
    before = (S.read_state(cfg, cid)["gate_exclusive"], len(S.read_ledger(cfg, cid)))
    pool = Q.StepPool()
    _fly(pool, ctx, _state("GATING", id="B", gate_exclusive={"entered_at": _ago(10)}), "gate")
    assert Q._gate_starts(ctx, pool, [S.read_state(cfg, cid)], set(), {"B"}) == set()
    assert (S.read_state(cfg, cid)["gate_exclusive"], len(S.read_ledger(cfg, cid))) == before


def test_configured_bound_applies(opened):
    cfg, cid, ctx = opened
    cfg = dict(cfg, agentic={**(cfg.get("agentic") or {}), "gates": {"exclusive_wait_max_s": 30}})
    ctx.cfg = cfg
    st = S.read_state(cfg, cid)
    st.update(state="GATING", gate_exclusive={"entered_at": _ago(90)})
    S.write_state(cfg, cid, st)
    pool = Q.StepPool()
    _fly(pool, ctx, _state("GATING", id="B"), "gate")
    assert Q._gate_starts(ctx, pool, [S.read_state(cfg, cid)], set(), {"B"}) == {cid}
    assert "(max 30s)" in _notes(cfg, cid)[-1]


# ---- notes once ------------------------------------------------------------------------------

def test_deferral_note_once_per_marker_across_runner_restarts(opened, monkeypatch):
    cfg, cid, ctx = opened
    journaled = []
    monkeypatch.setattr(Q, "journal", lambda cfg_, kind, **kw: journaled.append(kind))
    st = S.read_state(cfg, cid)
    st.update(state="GATING", gate_exclusive={"entered_at": _ago(5)})
    S.write_state(cfg, cid, st)
    n0 = len(S.read_ledger(cfg, cid))
    pool = Q.StepPool()
    _fly(pool, ctx, _state("GATING", id="B"), "gate")
    for _ in range(3):
        Q._note_gate_deferred(ctx, pool, S.read_state(cfg, cid), [])
    Q._note_gate_deferred(ctx, Q.StepPool(), S.read_state(cfg, cid), [])   # a new runner
    notes = _notes(cfg, cid, n0)
    assert notes == ["exclusive re-gate waiting: 1 gate step(s) in flight (B)"]
    assert S.read_state(cfg, cid)["gate_exclusive"]["noted"] is True
    assert journaled.count("gate_timeout_deferred") == 2      # runner memory: once per runner
    # a fresh marker (a resume re-sets it) is noted again
    st = S.read_state(cfg, cid)
    st["gate_exclusive"] = {"entered_at": _ago(1)}
    S.write_state(cfg, cid, st)
    Q._note_gate_deferred(ctx, pool, S.read_state(cfg, cid), [])
    assert len(_notes(cfg, cid, n0)) == 2


def test_close_deferral_note_once(opened, monkeypatch):
    cfg, cid, ctx = opened
    journaled = []
    monkeypatch.setattr(Q, "journal", lambda cfg_, kind, **kw: journaled.append((kind, kw)))
    n0 = len(S.read_ledger(cfg, cid))
    pool = Q.StepPool()
    st = S.read_state(cfg, cid)
    for _ in range(3):
        Q._note_close_deferred(ctx, pool, st, ["X", "Y"])
    assert _notes(cfg, cid, n0) == ["close re-gate waits for exclusive re-gate(s) X, Y"]
    assert journaled == [("close_deferred_for_exclusive", {"campaign": cid, "exclusive": ["X", "Y"]})]


def test_exclusive_held_counts_pending_and_running(opened):
    _cfg, _cid, ctx = opened
    pool = Q.StepPool()
    assert Q._exclusive_held(ctx, pool, [_gs("A"), _state("CLOSING", id="K")]) == []
    assert Q._exclusive_held(ctx, pool, [_gs("A", _ago(1))]) == ["A"]
    _fly(pool, ctx, _state("GATING", id="R", gate_exclusive={"entered_at": _ago(1)}), "gate")
    assert Q._exclusive_held(ctx, pool, [_gs("A")]) == ["R"]


# ---- SPEC-0523: exclusivity is advisory and short ----------------------------------------------

def _six_waiting(opened, monkeypatch):
    """The 2026-11-09 21:50 queue: SPEC-0476-20261109-ca46 (CA) holds an exclusive re-gate whose
    marker entered at 21:15; six other campaigns are GATING. Returns (cfg, ids, started, release,
    journaled)."""
    cfg, base_id, _ctx = opened
    base = S.read_state(cfg, base_id)
    ids, started, release, journaled = {}, [], threading.Event(), []
    real_journal = Q.journal

    def spy(cfg_, kind, **kw):
        journaled.append((kind, kw))
        return real_journal(cfg_, kind, **kw)

    def fake_gate(ctx, state):
        started.append(next(k for k, v in ids.items() if v == state["id"]))
        release.wait(10)
        return Q.StepResult(state["id"], Q.Step("gate"), "GATING",
                            gate_run=_gate_run(1, ("test", True, True, False)))

    monkeypatch.setattr(Q, "_do_gate", fake_gate)
    monkeypatch.setattr(Q, "journal", spy)
    S.write_state(cfg, base_id, dict(base, state="PARKED", park={
        "reason": "x", "detail": "", "resume_to": "IMPLEMENTING"}))
    for name in ("CA", "W1", "W2", "W3", "W4", "W5", "W6"):
        ids[name] = f"{base_id}-{name}"
        over = {"gate_exclusive": {"entered_at": _ago(35 * 60)}} if name == "CA" else {}
        S.write_state(cfg, ids[name], dict(base, id=ids[name], state="GATING",
                                           counters=dict(base["counters"]), **over))
    return cfg, ids, started, release, journaled


def test_in_flight_exclusive_past_bound_releases_waiting_gates(opened, monkeypatch):
    """CA's exclusive gate step is in flight with a marker older than the bound: at the next
    tick all six waiting campaigns start their gates beside it, and `gate_exclusive_lapsed` is
    journaled once (not per tick)."""
    from concurrent.futures import Future
    cfg, ids, started, release, journaled = _six_waiting(opened, monkeypatch)
    _cfg, _base, ctx = opened
    pool = Q.StepPool()
    try:
        fl = Q._Flight(S.read_state(cfg, ids["CA"]), ctx)
        fl.tasks.append((Q.Step("gate"), Future(), None))       # running, never finishes here
        pool.flights[ids["CA"]] = fl
        Q.tick(cfg, pool=pool)
        six = {"W1", "W2", "W3", "W4", "W5", "W6"}
        assert until(lambda: set(started) == six)
        Q.tick(cfg, pool=pool)
        lapsed = [kw for k, kw in journaled if k == "gate_exclusive_lapsed"]
        assert len(lapsed) == 1 and lapsed[0]["campaign"] == ids["CA"]
        assert lapsed[0]["bound_s"] == Q.EXCLUSIVE_WAIT_MAX_S and lapsed[0]["age_s"] >= 35 * 60
        assert sorted(started) == sorted(six)                  # CA's own step is not restarted
    finally:
        release.set()
        pool.shutdown()


def test_reexec_releases_pending_exclusive_and_waiting_gates(opened, monkeypatch):
    """After a runner re-exec nothing is in flight and CA's marker (35 min old) is pending: the
    first tick clears it (SPEC-0507 note) and starts CA and the six others together."""
    cfg, ids, started, release, journaled = _six_waiting(opened, monkeypatch)
    pool = Q.StepPool()
    try:
        Q.tick(cfg, pool=pool)
        assert until(lambda: set(started) == set(ids))
        assert not Q.gate_exclusive(S.read_state(cfg, ids["CA"]))
        assert [kw["campaign"] for k, kw in journaled if k == "gate_exclusive_expired"] \
            == [ids["CA"]]
        assert any("starting non-exclusively" in t for t in _notes(cfg, ids["CA"]))
    finally:
        release.set()
        pool.shutdown()


def test_fresh_exclusive_still_runs_first_but_holds_at_most_the_bound(opened):
    """The ordering SPEC-0311 still buys: a fresh exclusive gate step holds the others; the same
    step past `EXCLUSIVE_WAIT_MAX_S` (from its marker) holds nobody."""
    from concurrent.futures import Future
    _cfg, _cid, ctx = opened
    now = dt.datetime.now().astimezone()
    pool = Q.StepPool()
    st = _state("GATING", id="R", gate_exclusive={"entered_at": _ago(Q.EXCLUSIVE_WAIT_MAX_S - 30)})
    fl = Q._Flight(st, ctx)
    fl.tasks.append((Q.Step("gate"), Future(), None))
    pool.flights["R"] = fl
    assert Q._gates_in_flight(ctx, pool, now=now) == (1, True)
    later = now + dt.timedelta(seconds=60)
    assert Q._gates_in_flight(ctx, pool, now=later) == (1, False)
    assert Q.select_gate_starts([_gs("C")], *Q._gates_in_flight(ctx, pool, now=later)) == ["C"]


# ---- SPEC-0667: the exclusive rule applies per side ------------------------------------------

FELL = {"reason": "transport", "detail": "down"}            # a `gate_local`: the step is local


def _worker(cfg, **over):
    rec = {"name": "box", "ssh": "box", "slots": 4, "info": {"features": ["async"]}, **over}
    WK.update(cfg, lambda records: records.__setitem__(slice(None), [rec]))


def _clones(opened):
    """(cfg, ids, clone): campaigns sharing the opened worktree; the original is parked."""
    cfg, base_id, _ctx = opened
    base = S.read_state(cfg, base_id)
    S.write_state(cfg, base_id, dict(base, state="PARKED", park={
        "reason": "x", "detail": "", "resume_to": "IMPLEMENTING"}))
    ids = {}

    def clone(name, state="GATING", **over):
        ids[name] = f"{base_id}-{name}"
        S.write_state(cfg, ids[name], dict(base, id=ids[name], state=state,
                                           counters=dict(base["counters"]), **over))
        return ids[name]

    return cfg, ids, clone


def _fake_steps(monkeypatch, ids):
    """Gate and close steps that only record their start and wait for `release`."""
    started, release = [], threading.Event()

    def name_of(state):
        return next(k for k, v in ids.items() if v == state["id"])

    def fake_gate(ctx, state):
        started.append(name_of(state))
        release.wait(10)
        return Q.StepResult(state["id"], Q.Step("gate"), "GATING",
                            gate_run=_gate_run(1, ("test", True, True, False)))

    def fake_close(ctx, state):
        started.append(f"{name_of(state)}:close")
        release.wait(10)
        return Q.StepResult(state["id"], Q.Step("close"), "CLOSING", error="faked")

    monkeypatch.setattr(Q, "_do_gate", fake_gate)
    monkeypatch.setattr(Q, "_do_prepare_close", fake_close)
    return started, release


def _flight(pool, ctx, cid, side, kind="gate", **state):
    fl = Q._Flight(_state("GATING" if kind == "gate" else "CLOSING", id=cid, **state), ctx)
    fl.tasks.append((Q.Step(kind), Future(), None))
    fl.side = side
    pool.flights[cid] = fl
    return fl


def test_gate_side_table(opened, monkeypatch):
    cfg, cid, ctx = opened
    st = S.read_state(cfg, cid)
    gates = [{"name": "a", "when": "loop", "cmd": "true"},
             {"name": "b", "when": "close", "cmd": "true"}]
    pcfg = {**ctx.project(st), "gates": gates}

    def sides(state=st, project=pcfg, config=cfg):
        return tuple(Q._gate_side(Q._Ctx(config), state, kind, project)
                     for kind in ("gate", "close"))

    assert sides() == ("local", "local")                      # rule 4: no worker at all
    _worker(cfg)
    assert sides() == ("remote", "remote")                    # rule 6
    for over in ({"cooldown_until": _ago(-600)}, {"draining": True}, {"enabled": False},
                 {"info": {"features": []}}):
        _worker(cfg, **over)
        assert sides() == ("local", "local"), over
    _worker(cfg)
    assert sides(dict(st, gate_local=FELL)) == ("local", "remote")                 # rule 2
    assert sides(dict(st, closing={"gate_local": FELL})) == ("remote", "local")    # rule 3
    off = dict(cfg, agentic={**cfg["agentic"], "workers": {"close_on_worker": False}})
    assert sides(config=off) == ("remote", "local")
    for policy in ("pr", "draft-pr"):                         # rule 3 is for `merge` only
        assert sides(project={**pcfg, "merge": {"policy": policy}}, config=off) \
            == ("remote", "remote"), policy
    assert sides(project={**pcfg, "remote_gates": False}) == ("local", "local")    # rule 5
    assert sides(project={**pcfg, "gates": [gates[0], dict(gates[1], remote=False)]}) \
        == ("remote", "local")
    untracked = Q.Path(st["repo"]["worktree"]) / "untracked.txt"
    untracked.write_text("x")
    assert sides() == ("local", "local")
    untracked.unlink()
    job = RJ.gate_job_id(cid, 1, 1)
    RJ.create(cfg, job_id=job, campaign=cid, worker="box", attempt=1, seq=1, submitted_at=0,
              deadline_at=10**10, tier="loop", commit="c", head="h", tree="t")
    _worker(cfg, draining=True)
    assert sides() == ("remote", "local")                     # rule 1: to be adopted
    RJ.update(cfg, job, state="lost")
    _worker(cfg)
    assert sides() == ("local", "remote")                     # rule 2: the next attempt is local


def test_local_exclusive_holds_no_remote_step(opened, monkeypatch):
    """The 2026-12-25 case: a `remote_gates: false` exclusive re-gate runs and a second one is
    pending; a remote merge close and a remote loop gate start in that tick."""
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    orig = Q._Ctx.project
    monkeypatch.setattr(Q._Ctx, "project", lambda self, st: (
        {**orig(self, st), "remote_gates": False} if "-L" in st.get("id", "") else orig(self, st)))
    started, release = _fake_steps(monkeypatch, ids)
    pool = Q.StepPool()
    try:
        clone("L1", gate_exclusive={"entered_at": _ago(60)})
        Q.tick(cfg, pool=pool)
        assert until(lambda: started == ["L1"])
        clone("L2", gate_exclusive={"entered_at": _ago(30)})     # pending behind L1
        clone("K", "CLOSING", kind="merge")
        clone("G")
        Q.tick(cfg, pool=pool)
        assert until(lambda: set(started) == {"L1", "K:close", "G"})
        assert pool.flights[ids["G"]].side == pool.flights[ids["K"]].side == "remote"
        assert pool.flights[ids["L1"]].side == "local"
        assert not any("waits for exclusive" in t for t in _notes(cfg, ids["K"]))
    finally:
        release.set()
        pool.shutdown()


def test_local_exclusive_starts_beside_remote_flights(opened):
    cfg, cid, ctx = opened
    pool = Q.StepPool()
    _flight(pool, ctx, "R1", "remote")
    _flight(pool, ctx, "R2", "remote", kind="close")
    busy = [_gs("A", _ago(1))]
    assert Q._gate_starts(ctx, pool, busy, set(), set()) == {"A"}
    _flight(pool, ctx, "L", "local")
    assert Q._gate_starts(ctx, pool, busy, set(), set()) == set()


@pytest.mark.parametrize("running", [False, True])
def test_remote_exclusive_holds_only_remote_steps(opened, monkeypatch, running):
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    started, release = _fake_steps(monkeypatch, ids)
    pool = Q.StepPool()
    ctx = Q._Ctx(cfg)
    try:
        _flight(pool, ctx, "LF", "local")                        # in flight on the other side
        _flight(pool, ctx, "RF", "remote",
                **({"gate_exclusive": {"entered_at": _ago(5)}} if running else {}))
        if not running:
            clone("X", gate_exclusive={"entered_at": _ago(30)})  # pending: waits for RF
        clone("R")
        clone("RC", "CLOSING", kind="merge")
        clone("L", gate_local=FELL)
        clone("LC", "CLOSING", kind="merge", closing={"gate_local": FELL})
        Q.tick(cfg, pool=pool)
        assert until(lambda: set(started) == {"L", "LC:close"})
        assert ids["R"] not in pool.flights and ids["RC"] not in pool.flights   # never submitted
        holder = "RF" if running else ids["X"]
        assert _notes(cfg, ids["RC"]) == [f"close re-gate waits for exclusive re-gate(s) {holder}"]
        if not running:
            note = _notes(cfg, ids["X"])
            assert note == ["exclusive re-gate waiting: 1 gate step(s) in flight (RF)"]
    finally:
        release.set()
        pool.shutdown()


def _remote_down(monkeypatch, mode, cfg, cid):
    """Stub the remote side so the run falls back to the laptop; the `adopt` argument."""
    def record(state):
        job = RJ.gate_job_id(cid, 1, 1)
        RJ.create(cfg, job_id=job, campaign=cid, worker="box", attempt=1, seq=1, submitted_at=0,
                  deadline_at=10**10, tier="loop", commit="c", head="h", tree="t")
        return RJ.update(cfg, job, state=state)

    down = RG.RemoteFailure("connect", "down")

    def run(*a, **kw):
        if mode == "lost":
            return RG.Outcome(None, 0.0, down, lost=record("lost"))
        return RG.Outcome(None, 0.0, down)

    def follow(*a, **kw):                       # the real `adopt` ends the record itself
        raise down

    monkeypatch.setattr(RG, "run", run)
    monkeypatch.setattr(RG, "_follow", follow)
    monkeypatch.setattr(RG, "_cancel", lambda *a: None)
    if mode == "empty":
        _worker(cfg, cooldown_until=_ago(-600))
    return record("attached") if mode == "adopt" else None


@pytest.mark.parametrize("mode,reason", [
    ("transport", "transport"), ("lost", "no_retry_pool"), ("adopt", "adopt_fell_back"),
    ("empty", "no_placeable_worker"), ("slot", "transport")])
def test_refused_fallback_runs_nothing(opened, monkeypatch, tmp_path, mode, reason):
    cfg, cid, ctx = opened
    _worker(cfg)
    st = S.read_state(cfg, cid)
    ran = tmp_path / "ran"
    pcfg = {**ctx.project(st), "gates": [{"name": "t", "cmd": f"touch {ran}", "required": True}]}
    adopt = _remote_down(monkeypatch, mode, cfg, cid)
    answers = [True, False] if mode == "slot" else [False]     # "slot": refused once it is held
    run = G.run_all(pcfg, st, cfg, seq=1, adopt=adopt, may_run_local=lambda: answers.pop(0))
    assert run.yielded["reason"] == reason and run.yielded["where"] == "local"
    assert run.interrupted and not run.ok and not run.results and not answers
    assert not ran.exists() and RJ.live(cfg, cid) == []
    occupancy = gate_slots.occupancy(cfg)
    assert occupancy["held"] == [] and occupancy["workers"]["box"]["held"] == []
    # admitted as local (no check): the same fall-back runs
    adopt = _remote_down(monkeypatch, "transport" if mode == "slot" else mode, cfg, cid) \
        if mode != "adopt" else None
    run = G.run_all(pcfg, st, cfg, seq=2, adopt=adopt)
    assert run.ok and run.yielded is None and ran.exists()


def test_fallback_with_nothing_exclusive_is_counted_from_then(opened):
    _cfg, _cid, ctx = opened
    pool = Q.StepPool()
    fl = _flight(pool, ctx, "A", "remote")
    fl.started_at = _ago(10**5)                       # already past the hold bound
    check = Q._fallback_check(ctx, pool, fl.state, "gate")
    assert check() is True and fl.side == "local"
    since = fl.local_since
    assert since and check() is True and fl.local_since == since
    busy = [_gs("X", _ago(1))]
    assert Q._gate_starts(ctx, pool, busy, set(), set()) == set()       # X waits for it
    fl.local_since = _ago(10**5)
    assert Q._gate_starts(ctx, pool, busy, set(), set()) == {"X"}


def _yield_then_run(opened, monkeypatch, name, state, **over):
    """A remote step that falls back beside a running local exclusive re-gate, then runs."""
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    calls = []                                    # one per run sent to the worker
    monkeypatch.setattr(RG, "run", lambda *a, **kw: (calls.append(a[0]), RG.Outcome(
        None, 0.0, RG.RemoteFailure("connect", "down")))[1])
    journaled = []
    real = Q.journal
    monkeypatch.setattr(Q, "journal", lambda c, k, **kw: (journaled.append(k), real(c, k, **kw)))
    pool = Q.StepPool()
    ctx = Q._Ctx(cfg)
    _flight(pool, ctx, "R", "local", gate_exclusive={"entered_at": _ago(5)})
    cid = clone(name, state, **over)

    def step():
        Q.tick(cfg, pool=pool)
        if cid in pool.flights:
            pool.flights[cid].tasks[0][1].result(30)
            Q._harvest(pool, Q.TickReport())

    return cfg, cid, pool, step, journaled, calls


def _gate_events(cfg, cid):
    return [e for e in S.read_ledger(cfg, cid) if e["type"] == "gate"]


def test_loop_gate_yields_then_runs_locally(opened, monkeypatch):
    cfg, cid, pool, step, journaled, calls = _yield_then_run(opened, monkeypatch, "G", "GATING")
    before = S.read_state(cfg, cid)["counters"]
    try:
        step()
        st = S.read_state(cfg, cid)
        assert st["state"] == "GATING" and st["gate_local"]["reason"] == "transport"
        assert st["counters"] == before and not _gate_events(cfg, cid)
        assert _notes(cfg, cid) == ["remote gate fell back (transport); the local run waits for "
                                    "exclusive re-gate(s) R"]
        assert journaled.count("gate_fallback_yielded") == 1 and calls == ["box"]
        step()
        assert cid not in pool.flights and not _gate_events(cfg, cid)    # held, no spin
        del pool.flights["R"]
        step()
        (event,) = _gate_events(cfg, cid)
        assert event["placement"]["reason"] == "transport"
        assert calls == ["box"]                     # the second run never tried the worker
        assert not S.read_state(cfg, cid).get("gate_local")
    finally:
        pool.shutdown()


def test_close_yields_then_gates_locally(opened, monkeypatch):
    monkeypatch.setattr(CL, "spec_guard", lambda *a: (True, None, []))
    monkeypatch.setattr(CL, "spec_dod", lambda *a: (True, None))
    monkeypatch.setattr(CL, "finish_close", lambda *a, **kw: CL.CloseOutcome("CLOSING",
                                                                             retry=True))
    orig = Q._Ctx.project                          # a close gate that passes on this tree
    monkeypatch.setattr(Q._Ctx, "project", lambda self, st: {
        **orig(self, st), "gates": [{"name": "t", "cmd": "true", "required": True}]})
    cfg, cid, pool, step, journaled, calls = _yield_then_run(opened, monkeypatch, "K", "CLOSING")
    try:
        step()
        st = S.read_state(cfg, cid)
        assert st["state"] == "CLOSING" and st["closing"]["gate_local"]["reason"] == "transport"
        assert not st["counters"].get("close_attempts") and not _gate_events(cfg, cid)
        assert any("remote gate fell back (transport)" in t for t in _notes(cfg, cid))
        assert journaled.count("gate_fallback_yielded") == 1 and calls == ["box"]
        del pool.flights["R"]
        step()
        (event,) = _gate_events(cfg, cid)
        assert event["placement"]["reason"] == "transport"
        assert calls == ["box"]                     # the second close never tried the worker
        st = S.read_state(cfg, cid)                 # the base moved: the redo may go to a worker
        assert st["state"] == "CLOSING" and "gate_local" not in st["closing"]
    finally:
        pool.shutdown()


def test_remote_exclusive_fallback_regates_alone(opened, monkeypatch):
    old = _ago(60)
    cfg, cid, pool, step, _journaled, _calls = _yield_then_run(
        opened, monkeypatch, "X", "GATING", gate_exclusive={"entered_at": old})
    del pool.flights["R"]
    _flight(pool, Q._Ctx(cfg), "L", "local")                 # a normal local gate step
    try:
        step()
        st = S.read_state(cfg, cid)
        assert st["gate_exclusive"]["entered_at"] > old and st["gate_local"]
        assert any("the local run re-gates alone" in t for t in _notes(cfg, cid))
        step()
        assert cid not in pool.flights and not _gate_events(cfg, cid)
        del pool.flights["L"]
        step()
        assert len(_gate_events(cfg, cid)) == 1
    finally:
        pool.shutdown()


def test_single_shot_tick_yields_and_returns(opened, monkeypatch):
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    monkeypatch.setattr(RG, "run", lambda *a, **kw: RG.Outcome(
        None, 0.0, RG.RemoteFailure("connect", "down")))
    clone("X", gate_local=FELL, gate_exclusive={"entered_at": _ago(5)})
    clone("G")
    Q.tick(cfg)
    assert S.read_state(cfg, ids["G"])["gate_local"] and not _gate_events(cfg, ids["G"])
    assert len(_gate_events(cfg, ids["X"])) == 1
    Q.tick(cfg)
    assert len(_gate_events(cfg, ids["G"])) == 1


def _single_shot_close(opened, monkeypatch, finish=None):
    """A remote close that falls back, run by ticks without a pool. Ids ending in `-L` are
    local by their project."""
    orig = Q._Ctx.project

    def project(self, st):
        pcfg = {**orig(self, st), "gates": [{"name": "t", "cmd": "true", "required": True}]}
        return {**pcfg, "remote_gates": False} if st.get("id", "").endswith("-L") else pcfg

    park = CL.CloseOutcome("PARKED", park={"reason": "human", "detail": "stub",
                                           "resume_to": "CLOSING"})
    monkeypatch.setattr(Q._Ctx, "project", project)
    monkeypatch.setattr(CL, "spec_guard", lambda *a: (True, None, []))
    monkeypatch.setattr(CL, "spec_dod", lambda *a: (True, None))
    monkeypatch.setattr(CL, "finish_close", finish or (lambda *a, **kw: park))
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    calls = []
    monkeypatch.setattr(RG, "run", lambda *a, **kw: (calls.append(a[0]), RG.Outcome(
        None, 0.0, RG.RemoteFailure("connect", "down")))[1])
    return cfg, ids, clone, calls, park


def _yield_note(holder):
    return ("remote gate fell back (transport); the local run waits for exclusive re-gate(s) "
            f"{holder}")


def test_single_shot_close_yields_to_a_pending_exclusive(opened, monkeypatch):
    cfg, ids, clone, calls, _park = _single_shot_close(opened, monkeypatch)
    for name, age in (("X1", 30), ("X2", 5)):                # X1 runs in this tick, X2 waits
        clone(name, gate_local=FELL, gate_exclusive={"entered_at": _ago(age)})
    clone("K", "CLOSING")
    Q.tick(cfg)
    st = S.read_state(cfg, ids["K"])
    assert st["state"] == "CLOSING" and st["closing"]["gate_local"] and calls == ["box"]
    assert not _gate_events(cfg, ids["K"]) and _yield_note(ids["X2"]) in _notes(cfg, ids["K"])


def test_single_shot_close_ignores_a_finished_exclusive(opened, monkeypatch):
    cfg, ids, clone, calls, _park = _single_shot_close(opened, monkeypatch)
    clone("X", gate_local=FELL, gate_exclusive={"entered_at": _ago(5)})   # done before K runs
    clone("K", "CLOSING")
    Q.tick(cfg)
    assert len(_gate_events(cfg, ids["X"])) == 1 and len(_gate_events(cfg, ids["K"])) == 1
    assert calls == ["box"] and not any("fell back" in t for t in _notes(cfg, ids["K"]))


def test_single_shot_close_yields_to_an_exclusive_of_this_tick(opened, monkeypatch):
    cfg, ids, clone, _calls, _park = _single_shot_close(opened, monkeypatch)
    monkeypatch.setattr(Q, "_do_gate", lambda ctx, st: Q.StepResult(
        st["id"], Q.Step("gate"), "GATING",
        gate_run=_gate_run(1, ("t", True, False, True))))    # times out: marked exclusive
    clone("L")
    clone("K", "CLOSING")
    Q.tick(cfg)
    assert Q.gate_exclusive(S.read_state(cfg, ids["L"]))
    assert not _gate_events(cfg, ids["K"]) and _yield_note(ids["L"]) in _notes(cfg, ids["K"])


def test_single_shot_redo_predicts_the_close_anew(opened, monkeypatch):
    """The first close is local (`closing.gate_local`); the base moves, so the redo is remote
    and checks its fall-back against a re-gate that became pending meanwhile."""
    outcomes = []

    def finish(*a, **kw):
        if outcomes:
            return park
        outcomes.append("moved")
        clone("X", gate_local=FELL, gate_exclusive={"entered_at": _ago(5)})
        return CL.CloseOutcome("CLOSING", retry=True)

    cfg, ids, clone, calls, park = _single_shot_close(opened, monkeypatch, finish)
    clone("K", "CLOSING", closing={"gate_local": FELL})
    Q.tick(cfg)
    assert calls == ["box"] and len(_gate_events(cfg, ids["K"])) == 1   # the first run only
    assert _yield_note(ids["X"]) in _notes(cfg, ids["K"])


def test_lapsed_pending_exclusive_blocks_no_fallback(opened):
    _cfg, _cid, ctx = opened
    pool = Q.StepPool()
    Q._publish_local_blocked(ctx, pool, [_gs("A", _ago(1))])
    fl = _flight(pool, ctx, "R", "remote")
    check = Q._fallback_check(ctx, pool, fl.state, "gate")
    assert check() is False and fl.side == "remote"
    Q._publish_local_blocked(ctx, pool, [_gs("A", _ago(Q.EXCLUSIVE_WAIT_MAX_S + 60))])
    assert check() is True and fl.side == "local"


def test_remote_expiry_names_remote_flights_only(opened):
    cfg, ids, clone = _clones(opened)
    _worker(cfg)
    clone("X", gate_exclusive={"entered_at": _ago(Q.EXCLUSIVE_WAIT_MAX_S + 60)})
    ctx, pool = Q._Ctx(cfg), Q.StepPool()
    _flight(pool, ctx, "LF", "local")
    _flight(pool, ctx, "RF", "remote")
    busy = [S.read_state(cfg, ids["X"])]
    assert Q._gate_starts(ctx, pool, busy, set(), {"LF", "RF"}) == {ids["X"]}
    (note,) = _notes(cfg, ids["X"])
    assert "for 1 gate step(s) (RF)" in note
