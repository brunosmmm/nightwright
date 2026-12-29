"""SPEC-0873: while a close holds a restart, a merge of another repository that should not make the
restart later may start, and the wait names the holding close's expected end."""
import contextlib
import datetime as dt
import threading

import pytest

import waits
from test_agentic_close_inflight import Env, mk  # noqa: F401  (fixture)
from test_agentic_reexec import _Detachable, _Drain, _code_repo, _commit, _committing_tick
from nightwright.agentic import events as E
from nightwright.agentic import gate_slots
from nightwright.agentic import lease as L
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

GATE = {"name": "test", "cmd": "true", "when": "close", "required": True}


def _ago(seconds):
    return (dt.datetime.now().astimezone() - dt.timedelta(seconds=seconds)) \
        .isoformat(timespec="seconds")


def _runs(cfg, project, *durations, cid=None, tier="close", ok=True, age_s=100000):
    """A merged campaign of `project` with one gate event per duration, each newer than the one
    before it."""
    cid = cid or f"R-{project}-{len(S.list_campaigns(cfg, include_terminal=True))}"
    S.write_state(cfg, cid, {"id": cid, "project": project, "state": "MERGED",
                             "created_at": S.now_iso()})
    for i, duration in enumerate(durations):
        payload = {"gate_seq": i + 1, "ok": ok, "started_at": _ago(age_s - i),
                   "duration_s": duration, "results": []}
        if tier:
            payload["tier"] = tier
        S.append_event(cfg, cid, "gate", payload)
    return cid


class _Short(_Drain):
    """`_Drain` with a detachable runner and close gates per project (`gates[project]`)."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.runner = _Detachable()
        self.gates: dict = {}
        self.broken: set = set()
        monkeypatch.setattr(Q._Ctx, "project", lambda ctx, st: self._project(st))

    def _project(self, st):
        if st.get("project") in self.broken:
            raise Q.ProjectConfigError("unreadable")
        return {"_root": str(self.repo), "gates": self.gates.get(st.get("project"), [GATE])}

    def close_of(self, cid, project, duration=None):
        """A CLOSING campaign of `project` in its own repository, with 3 recorded close runs of
        `duration` seconds (None: none, so its duration is unknown)."""
        if duration is not None:
            _runs(self.cfg, project, duration, duration, duration)
        self.add(cid, "close", project=project)

    def hold(self, duration=1000, cid="C-hold"):
        """A close in flight before the drain: the one that holds the restart."""
        self.close_of(cid, "holder", duration)
        assert self.tick(draining=False) == [cid]
        self.pool.mark_restart_set()

    def edit(self, cid, **fields):
        st = S.read_state(self.cfg, cid)
        st.update(fields)
        S.write_state(self.cfg, cid, st)

    def same_repo(self, cid, other):
        self.edit(cid, repo=S.read_state(self.cfg, other)["repo"])

    def waited(self, cid):
        return [(e["cause"], e["detail"])
                for e in S.read_ledger(self.cfg, cid, types=["wait"])]

    def started_in_drain(self):
        return [r for r in Q.read_journal(self.cfg) if r["kind"] == "close_started_in_drain"]


@pytest.fixture
def short(tmp_path, monkeypatch):
    d = _Short(tmp_path, monkeypatch)
    yield d
    d.close()


# ---- the estimate ----------------------------------------------------------------------------

def test_close_duration_is_the_median_of_the_newest_passing_close_runs(short):
    cfg, pcfg = short.cfg, {"gates": [GATE]}
    # written first (the least recently updated), yet its runs are the newest ones
    _runs(cfg, "p", 10, 20, 30, 40, 50, cid="R-new", age_s=1000)
    _runs(cfg, "p", 9000, 9000, 60, 70, 80, 90, 100, cid="R-old", age_s=5000)
    _runs(cfg, "p", 1, 1, 1, tier=None, age_s=10)               # loop runs
    _runs(cfg, "p", 2, 2, 2, ok=False, age_s=10)                # failed runs
    _runs(cfg, "other", 3, 3, 3, age_s=10)                      # another project
    assert Q.close_duration_s(cfg, "p", pcfg) == 55             # 10..100: not the two 9000s
    assert Q.close_duration_s(cfg, "other", pcfg) == 3


def test_close_duration_needs_three_runs_and_is_zero_with_no_close_gates(short):
    cfg, pcfg = short.cfg, {"gates": [GATE]}
    assert Q.close_duration_s(cfg, "p", pcfg) is None
    _runs(cfg, "p", 7, 9)
    _runs(cfg, "p", None)                       # a value that is null does not count
    assert Q.close_duration_s(cfg, "p", pcfg) is None
    _runs(cfg, "p", 30)
    assert Q.close_duration_s(cfg, "p", pcfg) == 9
    loop_only = {"gates": [{**GATE, "when": "loop"}]}
    assert Q.close_duration_s(cfg, "p", loop_only) == 0
    assert Q.close_duration_s(cfg, "nothing", {"gates": []}) == 0


def test_close_duration_reads_the_most_recently_updated_campaigns_only(short, monkeypatch):
    cfg = short.cfg
    for cid, updated, duration in (("R-a", "2026-01-02T00:00:00+00:00", 5),
                                   ("R-b", "2026-01-01T00:00:00+00:00", 500)):
        _runs(cfg, "p", duration, duration, duration, cid=cid)
        with monkeypatch.context() as m:
            m.setattr(S, "now_iso", lambda now=None, v=updated: v)
            S.write_state(cfg, cid, S.read_state(cfg, cid))
    monkeypatch.setattr(Q, "CLOSE_SAMPLE_CAMPAIGNS", 1)
    assert Q.close_duration_s(cfg, "p", {"gates": [GATE]}) == 5


# ---- the expected end -------------------------------------------------------------------------

def _row_end(short, cid="C-hold"):
    return {r["campaign"]: r for r in Q._restart_blockers(short.pool)}[cid]["until"]


def test_a_close_row_has_the_time_it_was_submitted_plus_the_estimate(short):
    short.hold(1000)
    started = dt.datetime.fromisoformat(short.pool.flights["C-hold"].started_at)
    assert dt.datetime.fromisoformat(_row_end(short)) == started + dt.timedelta(seconds=1000)
    assert short.pool.close_durations == {"holder": 1000}
    _runs(short.cfg, "holder", *[5] * 10, age_s=10)     # kept until the exec
    assert dt.datetime.fromisoformat(_row_end(short)) == started + dt.timedelta(seconds=1000)


def test_a_close_row_of_unknown_duration_or_unreadable_config_has_no_end(short):
    short.hold(None)
    assert _row_end(short) is None
    short.pool.close_durations.clear()
    _runs(short.cfg, "holder", 10, 10, 10)
    short.broken.add("holder")
    short.pool.flights["C-hold"].ctx._projects = {}
    assert _row_end(short) is None and short.pool.close_durations == {}
    short.broken.clear()
    assert _row_end(short) is not None


def test_a_row_of_another_kind_has_no_until(short):
    short.begin("C-gate", "gate")
    assert Q._restart_blockers(short.pool) == [{"campaign": "C-gate", "kind": "gate"}]


def test_the_latest_until_is_by_time_and_skips_unknown_ends():
    early, late = "2026-12-28T20:00:00+02:00", "2026-12-28T19:00:00+00:00"
    assert Q._latest_until([{"until": late}, {"until": None}, {"until": early}, {}]) == late
    assert Q._latest_until([{"until": None}, {}]) is None
    assert Q._latest_until([]) is None


def test_drain_info_passes_until_on():
    lease = {"held": True, "draining": {"reason": "code_changed", "since": _ago(5),
                                        "until": "2026-12-28T19:40:00+00:00"}}
    assert E._drain_info(lease)["until"] == "2026-12-28T19:40:00+00:00"
    lease["draining"]["until"] = None
    assert E._drain_info(lease)["until"] is None
    del lease["draining"]["until"]                      # the shutdown drain writes none
    assert "until" not in E._drain_info(lease)


def test_restart_wait_text_names_the_expected_end_of_a_close():
    now = dt.datetime(2026, 12, 28, 19, 0).astimezone()

    def text(until, **extra):
        return Q.restart_wait_text([{"campaign": "A", "kind": "close", "until": until, **extra}],
                                   now=now)

    head = "waiting for the runner restart, blocked by the close of A"
    assert text(now.replace(minute=40).isoformat()) == f"{head} (expected to end 19:40)"
    past = now.replace(hour=18, minute=40).isoformat()
    assert text(past) == f"{head} (overdue, expected to end 18:40)"
    assert text(now.isoformat()) == f"{head} (overdue, expected to end 19:00)"
    assert text(None) == f"{head} (end unknown)"
    in_utc = now.replace(minute=40).astimezone(dt.timezone.utc).isoformat()
    assert text(in_utc) == f"{head} (expected to end 19:40)"        # shown in local time
    assert Q.restart_wait_text([{"campaign": "A", "kind": "close"},
                                {"campaign": "B", "kind": "gate"},
                                {"campaign": "C", "kind": "spec_review"}], now=now) == \
        f"{head}, the gate of B, the spec review of C"


# ---- which closes a draining tick starts ------------------------------------------------------

def test_a_shorter_close_of_another_repository_starts_and_is_journaled(short):
    short.hold(1000)
    short.close_of("C-short", "short", 10)
    assert short.tick() == ["C-short"]
    assert short.report.restart_deferred == [] and short.waited("C-short") == []
    row, = short.started_in_drain()
    assert (row["campaign"], row["close_duration_s"], row["docs_only"]) == ("C-short", 10, False)
    assert row["hold_until"] == _row_end(short)
    assert not short.pool.flights["C-short"].done()


def test_a_project_with_no_close_gates_needs_no_slot(short):
    short.cfg["agentic"]["gates"]["slots"] = 1          # the holding close has it
    short.gates["bare"] = []
    short.hold(1000)
    short.close_of("C-bare", "bare")
    assert short.tick() == ["C-bare"]
    assert short.started_in_drain()[0]["close_duration_s"] == 0


def test_one_free_slot_starts_one_close(short):
    short.cfg["agentic"]["gates"]["slots"] = 2
    short.hold(1000)
    short.close_of("C-a", "short", 10)
    short.close_of("C-b", "short")
    started = short.tick()
    assert len(started) == 1 and len(short.report.restart_deferred) == 1
    assert sorted(started + short.report.restart_deferred) == ["C-a", "C-b"]


NOT_STARTED = ["live_record", "slot_full", "not_head", "unknown", "ends_at", "ends_after",
               "hold_unknown", "overdue", "no_root", "red_base", "exclusive", "stop"]


@pytest.mark.parametrize("case", NOT_STARTED)
def test_a_close_that_may_make_the_restart_later_does_not_start(short, monkeypatch, case):
    short.hold(None if case == "hold_unknown" else 1000)
    duration = {"unknown": None, "ends_at": 1000, "ends_after": 2000}.get(case, 10)
    short.close_of("C-short", "short", duration)
    kwargs = {}
    if case == "live_record":
        short.add("C-parked", "close")
        short.same_repo("C-parked", "C-short")
        short.edit("C-parked", state="PARKED")
        RJ.create(short.cfg, job_id="C-parked-gate-001-a1", campaign="C-parked", worker="box",
                  attempt=1, seq=1, submitted_at=0.0, deadline_at=0.0, tier="close")
    if case == "not_head":
        short.add("C-first", "close")
        short.plan.pop("C-first")
        short.same_repo("C-first", "C-short")
        short.edit("C-first", closing={"entered_at": "2026-01-01T00:00:00+00:00"})
        short.edit("C-short", closing={"entered_at": "2026-01-02T00:00:00+00:00"})
    if case == "overdue":
        short.pool.flights["C-hold"].started_at = _ago(3600)
    if case == "no_root":
        short.edit("C-short", repo={})
    if case == "red_base":
        monkeypatch.setattr(Q, "_still_held", lambda *a: True)
    if case == "exclusive":
        monkeypatch.setattr(Q, "_exclusive_held", lambda *a, **k: ["C-x"])
    if case == "stop":
        stop = threading.Event()
        stop.set()
        kwargs = {"stop": stop}
    full = contextlib.nullcontext()
    if case == "slot_full":
        short.cfg["agentic"]["gates"]["slots"] = 2      # the holding close and `other`
        full = gate_slots.acquire(short.cfg, "other")
    with full:
        report = Q.tick(short.cfg, pool=short.pool, draining=True, runner=short.runner, **kwargs)
    assert report.started == []
    assert report.restart_deferred == ["C-short"]
    if case != "stop":                                  # a stopping tick records no waits
        assert short.waited("C-short") == [("runner_restart", "draining")]
    assert short.started_in_drain() == []


def _sides(short, monkeypatch, close, gate):
    """Predict `close` for a close step and `gate` for a gate step, as `close_on_worker` off does."""
    monkeypatch.setattr(Q, "_gate_side", lambda ctx, st, kind, pcfg=None:
                        {"close": close, "gate": gate}[kind])


@pytest.mark.parametrize("close,gate,full,starts", [
    ("local", "remote", "local", False),
    ("remote", "local", "remote", False),
    ("local", "remote", "remote", True),
    ("remote", "local", "local", True),
])
def test_the_free_slot_is_looked_for_on_the_side_of_the_close_step(short, monkeypatch, close,
                                                                   gate, full, starts):
    _sides(short, monkeypatch, close, gate)
    box = 1 if full == "remote" else 4
    monkeypatch.setattr(Q.workers, "gate_pools",
                        lambda cfg, now=None: [(Q.workers.LOCAL, 4), ("box", box)])
    short.cfg["agentic"]["gates"]["slots"] = 1 if full == "local" else 4
    real = gate_slots.occupancy
    rows = [{"campaign": "other"}] if full == "remote" else []
    monkeypatch.setattr(gate_slots, "occupancy", lambda cfg: {
        **real(cfg), "workers": {"box": {"slots": box, "held": rows}}})
    short.hold(1000)
    short.close_of("C-short", "short", 10)
    local = gate_slots.acquire(short.cfg, "other") if full == "local" \
        else contextlib.nullcontext()
    with local:
        assert short.tick() == (["C-short"] if starts else [])
    assert short.report.restart_deferred == ([] if starts else ["C-short"])
    assert short.waited("C-short") == ([] if starts else [("runner_restart", "draining")])
    assert len(short.started_in_drain()) == int(starts)


@pytest.mark.parametrize("close,gate,starts", [("local", "remote", False),
                                               ("remote", "local", True)])
def test_the_exclusive_yield_is_that_of_the_side_of_the_close_step(short, monkeypatch, close,
                                                                   gate, starts):
    _sides(short, monkeypatch, close, gate)
    monkeypatch.setattr(Q.workers, "gate_pools",
                        lambda cfg, now=None: [(Q.workers.LOCAL, 4), ("box", 4)])
    short.hold(1000)
    monkeypatch.setattr(Q, "_exclusive_held", lambda ctx, pool, busy, side="local":
                        ["C-x"] if side == "local" else [])     # after the holder started
    short.close_of("C-short", "short", 10)
    assert short.tick() == (["C-short"] if starts else [])
    assert len(short.started_in_drain()) == int(starts)


@pytest.mark.parametrize("other", [2000, None])
def test_the_hold_end_is_the_latest_known_end_of_the_holding_closes(short, other):
    short.close_of("C-hold", "holder", 1000)
    short.close_of("C-hold2", "holder2", other)
    assert short.tick(draining=False) == ["C-hold", "C-hold2"]
    short.pool.mark_restart_set()
    short.close_of("C-short", "short", 1500 if other else 10)    # 1500: after the earlier end
    assert short.tick() == ["C-short"]
    latest = "C-hold2" if other else "C-hold"
    assert short.started_in_drain()[0]["hold_until"] == _row_end(short, latest)


def test_a_close_of_the_holders_repository_keeps_its_train_wait(short):
    short.hold(1000)
    short.close_of("C-same", "short", 10)
    short.same_repo("C-same", "C-hold")
    assert short.tick() == []
    assert short.report.restart_deferred == []          # so no `restart_wait` for it
    assert short.waited("C-same") == [("merge_held", "close_train")]
    assert short.started_in_drain() == []


def _docs_only(short, cid="C-docs", project="docs", duration=None):
    short.close_of(cid, project, duration)
    short.edit(cid, kind="merge", merge={"docs_only": True})


@pytest.mark.parametrize("case", ["hold_unknown", "overdue", "slot_full", "longer"])
def test_a_docs_only_merge_needs_neither_an_end_nor_a_slot(short, case):
    short.hold(None if case == "hold_unknown" else 1000)
    if case == "overdue":
        short.pool.flights["C-hold"].started_at = _ago(3600)
    if case == "slot_full":
        short.cfg["agentic"]["gates"]["slots"] = 1
    duration = 5000 if case == "longer" else None
    _docs_only(short, duration=duration)
    assert short.tick() == ["C-docs"]
    row, = short.started_in_drain()
    assert row["docs_only"] is True and row["close_duration_s"] == duration
    assert (row["hold_until"] is None) == (case == "hold_unknown")


def test_a_docs_only_merge_waits_for_a_live_close_record_of_its_repository(short):
    short.hold(None)
    _docs_only(short)
    RJ.create(short.cfg, job_id="C-docs-gate-001-a1", campaign="C-docs", worker="box",
              attempt=1, seq=1, submitted_at=0.0, deadline_at=0.0, tier="close")
    assert short.tick() == [] and short.report.restart_deferred == ["C-docs"]


def test_a_docs_only_merge_behind_a_running_close_of_its_repository_waits(short):
    short.hold(None)
    _docs_only(short)
    short.same_repo("C-docs", "C-hold")
    assert short.tick() == [] and short.waited("C-docs") == [("merge_held", "close_train")]


def test_started_closes_do_not_move_the_hold_end_and_nothing_starts_after_the_holder(short):
    short.hold(1000)
    _docs_only(short, project="slow", duration=5000)    # starts, and would end after the holder
    assert short.tick() == ["C-docs"]
    short.close_of("C-mid", "mid", 2000)                # fits only a moved hold end
    short.close_of("C-fits", "fits", 500)
    assert short.tick() == ["C-fits"]
    assert short.report.restart_deferred == ["C-mid"]
    short.finish("C-hold", "C-fits")
    short.close_of("C-late", "late", 1)
    _docs_only(short, cid="C-docs2", project="slow")
    assert short.tick() == []
    assert sorted(short.report.restart_deferred) == ["C-docs2", "C-late", "C-mid"]
    assert short.pool.try_detach_all() is None          # the started one is still running
    short.finish("C-docs")
    assert short.tick() == []
    assert short.pool.try_detach_all() == []


def test_a_started_close_attached_to_a_remote_job_is_detached_for_the_exec(short, monkeypatch):
    short.hold(1000)
    short.close_of("C-short", "short", 10)
    assert short.tick() == ["C-short"]
    short.finish("C-hold")
    assert short.tick() == [] and short.pool.try_detach_all() is None
    detach = threading.Event()
    monkeypatch.setitem(RG._ATTACHED, "C-short", detach)
    assert short.pool.try_detach_all() is not None and detach.is_set()
    assert short.pool.flights == {}
    short.events["C-short"].set()


def test_a_live_record_of_an_unreadable_campaign_blocks_no_repository(short):
    short.hold(1000)
    short.close_of("C-short", "short", 10)
    RJ.create(short.cfg, job_id="C-gone-gate-001-a1", campaign="C-gone", worker="box",
              attempt=1, seq=1, submitted_at=0.0, deadline_at=0.0, tier="close")
    assert Q._live_close_roots(short.cfg) == set()


@pytest.mark.parametrize("case", ["other_kind", "not_detachable"])
def test_no_close_starts_without_a_holding_close_or_a_detachable_runner(short, case):
    if case == "other_kind":
        short.begin("C-gate", "gate")
    else:
        short.runner = None                             # the FakeRunner: it cannot detach
        short.hold(1000)
    short.close_of("C-short", "short", 10)
    _docs_only(short)
    assert short.tick() == []
    assert sorted(short.report.restart_deferred) == ["C-docs", "C-short"]
    assert short.started_in_drain() == []


def test_the_runner_names_the_end_and_execs_after_the_started_close(short, monkeypatch, tmp_path):
    root = _code_repo(tmp_path)
    short.runner = _Detachable()
    short.close_of("C-hold", "holder", 1000)
    seen = {"execs": []}

    def after(n, report, pool):
        if n == 1:
            assert [r["campaign"] for r in report.started] == ["C-hold"]
            _commit(root, "src/nightwright/x.py", "A = 9\n", "code")
            short.close_of("C-short", "short", 10)
        elif n == 2:
            assert [r["campaign"] for r in report.started] == ["C-short"]
        elif n == 3:
            seen["lease"] = L.read_lease(short.cfg)
            short.finish("C-hold")
        elif n == 6:
            assert not seen["execs"] and "C-short" in pool.flights
            short.finish("C-short")

    _committing_tick(monkeypatch, root, short, after)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: seen["execs"].append(set(short.ended)))
    Q.run(short.cfg, max_ticks=500, poll_interval_s=0, reexec=True, code_root=root,
          runner=short.runner)
    assert seen["execs"] == [{"C-hold", "C-short"}]
    draining = seen["lease"]["draining"]
    row, = draining["blockers"]
    assert row["campaign"] == "C-hold" and row["until"] is not None
    assert draining["until"] == row["until"]
    assert E._drain_info({**seen["lease"], "held": True})["until"] == row["until"]


def test_a_started_close_merges_before_the_restart(mk, tmp_path, monkeypatch):
    env = mk()
    a = env.add()
    env.to_closing(a)
    for project, duration in ((env.st(a).get("project"), 5), ("holder", 1000)):
        _runs(env.cfg, project, duration, duration, duration)
    other = tmp_path / "elsewhere"
    other.mkdir()
    S.write_state(env.cfg, "H", {**env.st(a), "id": "H", "project": "holder",
                                 "repo": {"root": str(other)}})
    hidden, release = {a}, threading.Event()
    real_plan, real_project = Q.plan_step, Q._Ctx.project
    real_close, real_apply = Q._do_prepare_close, Q._apply

    def held_close(ctx, st):
        if st["id"] != "H":
            return real_close(ctx, st)
        assert release.wait(waits.WAIT_S)
        return Q.StepResult("H", Q.Step("none"), st["state"])

    monkeypatch.setattr(Q, "plan_step", lambda st, *args, **kw:
                        Q.Step("none") if st["id"] in hidden else real_plan(st, *args, **kw))
    monkeypatch.setattr(Q._Ctx, "project", lambda ctx, st:
                        {"_root": str(other), "gates": [GATE]} if st.get("project") == "holder"
                        else real_project(ctx, st))
    monkeypatch.setattr(Q, "_do_prepare_close", held_close)
    monkeypatch.setattr(Q, "_apply", lambda ctx, st, res:
                        {"campaign": "H"} if st["id"] == "H" else real_apply(ctx, st, res))
    try:
        env.tick()
        assert list(env.pool.flights) == ["H"]
        env.pool.mark_restart_set()
        hidden.clear()
        env.runner.detachable = True
        env.tick(draining=True)
        assert [s["campaign"] for s in env.reports[-1].started] == [a]
        env.settle(a)
        env.tick(draining=True)
        assert env.state(a) == "MERGED" and (env.repo / "feature-a.txt").exists()
        assert "H" in env.pool.flights and env.pool.try_detach_all() is None    # no exec yet
        assert [r["campaign"] for r in Q.read_journal(env.cfg)
                if r["kind"] == "close_started_in_drain"] == [a]
        # the close's gate event says so; the loop's does not
        assert [e.get("tier") for e in S.read_ledger(env.cfg, a, types=["gate"])] == \
            [None, "close"]
    finally:
        release.set()
