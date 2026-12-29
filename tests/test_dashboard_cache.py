"""SPEC-0401: the lazy shared `SnapshotCache` — no work without callers, one build for many
concurrent callers, the `refresh_s` / `max_stale_s` rules, and a ledger-only change reaching
a new `rev` without any `events.jsonl` line."""
import json
import threading

import pytest

from fixtures.dashboard_data import ACTIVE, seed
from nightwright import org as ORG
from nightwright.agentic import events as E
from nightwright.agentic import queue as Q
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import roadmap as RM
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.agentic.dashboard import work_suggestions as WS
from waits import join, until

pytestmark = pytest.mark.fast


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Counting:
    def __init__(self, rev="r0"):
        self.calls = 0
        self.rev = rev

    def __call__(self, cfg):
        self.calls += 1
        return {"rev": self.rev, "n": self.calls}


class Mark:
    def __init__(self):
        self.value = 0
        self.calls = 0

    def __call__(self, cfg):
        self.calls += 1
        return (self.value,)


CFG = {"data_dir": "/nonexistent-nw-dashboard", "agentic": {}}


def make(**kw):
    clock, builder, mark = Clock(), Counting(), Mark()
    c = SN.SnapshotCache(CFG, clock=clock, builder=builder, watermark_fn=mark, **kw)
    return c, clock, builder, mark


def test_no_get_no_work():
    c, _clock, builder, mark = make()
    assert c.builds == 0 and c.watermark_checks == 0
    assert builder.calls == 0 and mark.calls == 0
    assert (c.refresh_s, c.max_stale_s) == (5, 30)


class GateLock:
    """The cache's lock, instrumented: counts the callers blocked on it."""
    def __init__(self):
        self.inner, self.meta, self.waiting = threading.Lock(), threading.Lock(), 0

    def acquire(self, blocking=True):
        if not blocking:
            return self.inner.acquire(blocking=False)
        with self.meta:
            self.waiting += 1
        self.inner.acquire()
        with self.meta:
            self.waiting -= 1
        return True

    def release(self):
        self.inner.release()


def test_concurrent_callers_share_one_build():
    """The first build blocks until the other 19 threads are inside `get()` waiting on the
    lock (or, without the lock, until a second build starts): exactly one build."""
    c, _clock, _builder, _mark = make()
    gate = GateLock()
    c._lock = gate
    calls = []
    start = threading.Barrier(20)

    def slow(cfg):
        calls.append(1)
        assert until(lambda: gate.waiting == 19 or len(calls) > 1)
        return {"rev": "r0"}
    c.builder = slow
    seen = []
    lock = threading.Lock()

    def worker():
        start.wait()
        for _ in range(10):
            got = c.get()
            with lock:
                seen.append(id(got))

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        join(t)
    assert len(calls) == 1 and c.builds == 1 and len(seen) == 200 and len(set(seen)) == 1
    assert c.watermark_checks == 1


def test_watermark_seen_only_after_refresh():
    c, clock, _builder, mark = make()
    first = c.get()
    mark.value = 1
    clock.t += 4.9
    assert c.get() is first and c.builds == 1 and c.watermark_checks == 1
    clock.t += 0.2                                       # past refresh_s since the last check
    second = c.get()
    assert second is not first and c.builds == 2 and c.watermark_checks == 2
    clock.t += 5.1                                       # checked again, nothing moved
    assert c.get() is second and c.builds == 2 and c.watermark_checks == 3


def test_max_stale_rebuilds_with_the_same_rev():
    c, clock, _builder, _mark = make()
    first = c.get()
    for _ in range(5):
        clock.t += 5.5
        c.get()
    assert c.builds == 1
    clock.t = 1000.0 + 30
    again = c.get()
    assert c.builds == 2 and again is not first and again["rev"] == first["rev"]


def test_watermark_is_taken_before_the_build():
    """A change that lands during a build is seen at the next check, not lost."""
    c, clock, _builder, mark = make()

    def changing(cfg):
        mark.value += 1                                  # lands while the build runs
        return {"rev": f"r{mark.value}"}
    c.builder = changing
    first = c.get()
    clock.t += c.refresh_s
    second = c.get()
    assert second is not first and c.builds == 2


def test_a_failing_build_keeps_the_move_visible():
    c, clock, builder, mark = make()
    first = c.get()
    mark.value = 1
    clock.t += c.refresh_s
    good = c.builder

    def boom(cfg):
        raise MemoryError("once")
    c.builder = boom
    with pytest.raises(MemoryError):
        c.get()
    c.builder = good
    assert c.get() is first                              # within refresh_s of that check
    clock.t += c.refresh_s
    again = c.get()
    assert again is not first and c.builds == 2 and builder.calls == 2


def test_a_failing_watermark_never_fails_get():
    """A watermark that raises (an unreadable file) counts as a move: `get()` rebuilds at most
    once per `refresh_s` and keeps returning a snapshot."""
    clock, builder, boom = Clock(), Counting(), []

    def mark(cfg):
        if boom:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return (0,)
    c = SN.SnapshotCache(CFG, clock=clock, builder=builder, watermark_fn=mark,
                         refresh_s=5, max_stale_s=1000)
    first = c.get()
    boom.append(1)
    assert c.get() is first
    clock.t += 5
    second = c.get()
    assert second is not first and builder.calls == 2
    assert c.get() is second
    clock.t += 5
    assert c.get() is not second and builder.calls == 3


def test_a_build_slower_than_max_stale_is_not_expired_on_arrival():
    """SPEC-0656: age counts from the end of the build, or a slow build serves nobody."""
    c, clock, builder, _mark = make()

    def slow(cfg):
        clock.t += c.max_stale_s * 4
        return builder(cfg)
    c.builder = slow
    first = c.get()
    assert c.get() is first and c.builds == 1


def test_callers_get_the_previous_snapshot_while_a_rebuild_runs():
    """SPEC-0656: one builder; everyone else is served at once, and `expire()` never waits."""
    c, clock, builder, mark = make()
    first = c.get()
    entered, release = threading.Event(), threading.Event()

    def blocked(cfg):
        entered.set()
        assert release.wait(30)
        return builder(cfg)
    c.builder = blocked
    clock.t += c.max_stale_s
    t = threading.Thread(target=c.get)
    t.start()
    try:
        assert entered.wait(30)
        assert [c.get() is first for _ in range(20)] == [True] * 20
        mark.value = 1
        c.expire()                                       # a dashboard write during the build
    finally:
        release.set()
        join(t)
    assert c.builds == 2
    second = c.get()                                     # the write is seen without refresh_s
    assert c.builds == 3 and second["n"] == 3


def test_settings_feed_the_cache():
    cfg = {"data_dir": "/x", "agentic": {"dashboard": {"refresh_s": 2, "max_stale_s": 9}}}
    c = SN.SnapshotCache(cfg)
    assert (c.refresh_s, c.max_stale_s) == (2, 9)


@pytest.fixture
def fx(tmp_path):
    return seed(tmp_path)


def test_max_stale_real_build_keeps_the_rev(fx):
    """On the real fixture and `build`: nothing moved, `max_stale_s` passes, the rebuild has
    new ages and `generated_at` but the same `rev`."""
    cfg = fx["cfg"]
    clock = Clock()
    c = SN.SnapshotCache(cfg, clock=clock)
    first = c.get()
    clock.t += c.max_stale_s
    again = c.get()
    assert c.builds == 2 and again is not first and again["rev"] == first["rev"]
    assert SN.compute_rev(again) == again["rev"]


def test_ledger_only_change_yields_new_rev(fx):
    cfg = fx["cfg"]
    clock = Clock()
    c = SN.SnapshotCache(cfg, clock=clock)
    r0 = c.get()["rev"]
    ev = E.events_path(cfg).stat()
    S.append_event(cfg, ACTIVE, "run.end", SC.with_defaults("run.end", {
        "persona": "implementer", "run_id": "009-implementer", "exit_code": 0,
        "is_error": False, "timed_out": False, "interrupted": False, "cost_usd": 0.9}))
    assert E.events_path(cfg).stat().st_size == ev.st_size          # no events.jsonl line
    clock.t += 1
    assert c.get()["rev"] == r0                                      # not before refresh_s
    clock.t += c.refresh_s
    r1 = c.get()["rev"]
    assert r1 != r0 and c.builds == 2


@pytest.mark.parametrize("queued", [1, 15])
def test_one_snapshot_loads_the_org_ideas_once(fx, monkeypatch, queued):
    """SPEC-0656: the cost of a build does not grow with the number of queued ideas."""
    cfg, loads = fx["cfg"], []
    # SPEC-0870: the build's cost only; the background suggestion thread loads the ideas itself
    monkeypatch.setattr(WS, "_start", lambda *a: None)
    for held in list(WS._HELD.values()):        # nor one an earlier test left running
        if held.thread is not None:
            join(held.thread)
    monkeypatch.setattr(ORG, "load_tasks", lambda *a, **k: loads.append(1) or [])
    for n in range(queued):
        S.create_campaign(cfg, {
            "id": f"IDEA-{800 + n}-20261103-abcd", "kind": "idea", "spec_id": None,
            "project": "Meta-Tools", "state": "QUEUED", "idea": {"id": f"IDEA-{800 + n}"},
            "repo": {"base": "main"}, "park": None, "created_at": fx["now"].isoformat(),
            "counters": {"loops": 0, "runs": 0, "parks": 0},
            "cost": {"total_usd": 0, "cap_usd": 10.0}})
    doc = SN.build(cfg)
    assert doc["backlog"]["count"] == queued
    assert "not found" in doc["backlog"]["top"][0]["blocked_by"][0]
    assert len(loads) == 1


def test_views_parse_the_org_files_again_only_after_a_change(tmp_path, monkeypatch):
    """SPEC-0656: a later view reuses the parse; an org write is still seen by the next one,
    and any reader outside the dashboard views parses afresh."""
    org = tmp_path / "ideas.org"
    org.write_text("#+TODO: IDEA | PROMOTED\n* IDEA One\n:PROPERTIES:\n:ID: IDEA-0801\n:END:\n")
    cfg = {"org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
           "org_idea_keywords": ["IDEA", "|", "PROMOTED"]}
    parses, real = [], ORG.orgparse.load
    monkeypatch.setattr(ORG.orgparse, "load",
                        lambda f, *a, **k: (parses.append(1) if isinstance(f, str) else None)
                        or real(f, *a, **k))
    ORG.invalidate_tasks_cache()

    def view():
        with Q.read_once(reuse_parsed=True):
            return [t.properties.get("ID") for t in Q._ideas(cfg)]
    assert view() == view() == ["IDEA-0801"] and len(parses) == 1
    with open(org, "a") as f:
        f.write("* IDEA Two\n:PROPERTIES:\n:ID: IDEA-0802\n:END:\n")
    assert view() == ["IDEA-0801", "IDEA-0802"] and len(parses) == 2
    with Q.read_once():
        Q._ideas(cfg)
    assert len(parses) == 3


def test_a_request_never_waits_for_a_slow_refresh():
    """SPEC-0659: `peek()` hands out the previous snapshot while the refresh it started runs,
    starts no second one, and serves the new one afterwards."""
    c, clock, builder, _mark = make()
    first = c.peek()
    entered, release = threading.Event(), threading.Event()

    def blocked(cfg):
        entered.set()
        assert release.wait(30)
        return builder(cfg)
    c.builder = blocked
    clock.t += c.max_stale_s
    try:
        assert c.peek(wait_s=0) is first
        assert entered.wait(30)
        job = c._refresh
        assert [c.peek(wait_s=0) is first for _ in range(20)] == [True] * 20
        assert c._refresh is job
    finally:
        release.set()
        join(job.thread)
    assert c.peek() is not first and c.builds == 2


def test_a_quick_refresh_is_fresh_and_its_failure_reaches_the_request():
    c, clock, _builder, mark = make()
    first = c.peek()
    assert c.peek() is first and c._refresh is None          # nothing due: no thread
    mark.value = 1
    c.expire()
    second = c.peek(wait_s=30)
    assert second is not first and c.builds == 2

    def boom(cfg):
        raise MemoryError("once")
    c.builder = boom
    mark.value = 2
    clock.t += c.refresh_s
    with pytest.raises(MemoryError):
        c.peek(wait_s=30)
    assert c.peek() is second                                # within refresh_s of that check


def _with_roadmap():
    """A cache, its roadmap cache and the order their builds run in; both block on `release`."""
    c, clock, _builder, mark = make()
    road = c.roadmap = SN.SnapshotCache(CFG, clock=clock, builder=Counting(), watermark_fn=mark)
    order, release = [], threading.Event()

    def blocked(name):
        def build(cfg):
            order.append(name)
            assert release.wait(30)
            return {"rev": name, "n": order.count(name)}
        return build
    return c, road, clock, order, release, blocked


def test_only_a_dashboard_write_makes_a_request_wait_for_its_refresh(monkeypatch):
    """SPEC-0755: with a recent document at hand a request takes it almost at once; after a write
    it waits for the refresh that shows the result."""
    c, clock, builder, _mark = make()
    first = c.peek()
    release, waited = threading.Event(), []

    def blocked(cfg):
        assert release.wait(30)
        return builder(cfg)
    c.builder = blocked
    real = threading.Thread.join
    monkeypatch.setattr(threading.Thread, "join", lambda self, t=None: (
        waited.append(t) if self.name == "nw-dashboard-refresh" else real(self, t)) and None)
    clock.t += c.max_stale_s
    assert c.peek() is first and waited == [SN.PEEK_SOON_S]
    c.expire()                              # the stream's tick
    assert c.peek() is first and waited[1:] == [SN.PEEK_SOON_S]
    c.expire(wrote=True)
    assert c.peek() is first and waited[2:] == [SN.PEEK_WAIT_S]
    monkeypatch.undo()
    release.set()
    join(c._refresh.thread)


@pytest.mark.parametrize("which", [0, 1], ids=["snapshot", "roadmap"])
def test_concurrent_peeks_during_a_blocked_rebuild_share_one_build(which):
    """SPEC-0663: every one of them gets the previous document."""
    c, road, clock, order, release, blocked = _with_roadmap()
    cache = (c, road)[which]
    first = cache.peek()
    cache.builder = blocked("again")
    clock.t += cache.max_stale_s
    got = []
    callers = [threading.Thread(target=lambda: got.append(cache.peek(wait_s=0.05)), daemon=True)
               for _ in range(8)]
    try:
        for t in callers:
            t.start()
        for t in callers:
            join(t)
        assert len(got) == 8 and all(doc is first for doc in got)
        assert until(lambda: order == ["again"])
    finally:
        release.set()
        join(cache._refresh.thread)
    assert order == ["again"] and cache.builds == 2


def test_warm_builds_the_snapshot_then_the_roadmap_without_a_request():
    """SPEC-0663: while it runs, `peek()` raises `Loading` at once."""
    c, road, _clock, order, release, blocked = _with_roadmap()
    c.builder, road.builder = blocked("snapshot"), blocked("roadmap")
    c.warm()
    try:
        for cache in (c, road):
            with pytest.raises(SN.Loading):
                cache.peek()
        assert until(lambda: order == ["snapshot"])
    finally:
        release.set()
    assert until(lambda: road.builds == 1 and not road._warming)
    assert order == ["snapshot", "roadmap"] and c.builds == 1
    assert c.peek()["rev"] == "snapshot" and road.peek()["rev"] == "roadmap"


@pytest.mark.parametrize("error", [ValueError, SystemExit])
def test_a_failed_warm_up_reaches_the_next_request_and_the_roadmap_still_builds(capsys, error):
    c, road, _clock, order, release, blocked = _with_roadmap()

    def boom(cfg):
        raise error("no snapshot")
    c.builder, road.builder = boom, blocked("roadmap")
    release.set()
    c.warm()
    assert until(lambda: road.builds == 1 and not road._warming)
    assert order == ["roadmap"]
    assert f"warm-up failed: {error.__name__}: no snapshot" in capsys.readouterr().err
    with pytest.raises(error, match="no snapshot"):
        c.peek()


def _queue_ideas(fx, queued):
    for n in range(queued):
        S.create_campaign(fx["cfg"], {
            "id": f"IDEA-{800 + n}-20261103-abcd", "kind": "idea", "spec_id": None,
            "project": "Meta-Tools", "state": "QUEUED", "idea": {"id": f"IDEA-{800 + n}"},
            "repo": {"base": "main"}, "park": None, "created_at": fx["now"].isoformat(),
            "counters": {"loops": 0, "runs": 0, "parks": 0},
            "cost": {"total_usd": 0, "cap_usd": 10.0}})


def _draining_count(cfg, monkeypatch):
    monkeypatch.setattr(E.L, "lease_status", lambda *a, **k: {
        "held": True, "pid": 1, "stale": False,
        "draining": {"since": "2020-01-01T00:00:00+00:00", "reason": "code"}})
    assert [c for c in E.watchdog_checks(cfg) if c[1] == "runner_draining"]


@pytest.mark.parametrize("queued", [1, 15])
@pytest.mark.parametrize("view", ["backlog_view", "queue_payload", "graph_view",
                                  "_refresh_backlog", "runner_draining"])
def test_a_queue_view_loads_the_org_ideas_once(fx, monkeypatch, view, queued):
    """SPEC-0663: the CLI views and the two readiness loops."""
    _queue_ideas(fx, queued)
    loads = []
    monkeypatch.setattr(ORG, "load_tasks", lambda *a, **k: loads.append(1) or [])
    if view == "runner_draining":
        _draining_count(fx["cfg"], monkeypatch)
    else:
        getattr(Q, view)(fx["cfg"])
    assert len(loads) == 1


@pytest.mark.parametrize("snapshot_fails", [False, True], ids=["built", "failed"])
def test_warm_calls_after_once_when_the_snapshot_and_roadmap_were_attempted(monkeypatch,
                                                                            snapshot_fails):
    """SPEC-0797."""
    c, road, _clock, order, release, blocked = _with_roadmap()
    monkeypatch.setattr(SN, "warn", lambda msg: None)

    def boom(cfg):
        release.wait()
        raise ValueError("no snapshot")
    c.builder = boom if snapshot_fails else blocked("snapshot")
    road.builder = blocked("roadmap")
    seen = []
    c.warm(after=lambda: seen.append((list(order), c._warming, road._warming)))
    try:
        assert not seen
    finally:
        release.set()
    assert until(lambda: seen)
    built = ["roadmap"] if snapshot_fails else ["snapshot", "roadmap"]
    assert seen == [(built, False, False)]


@pytest.mark.parametrize("error", [ValueError, SystemExit])
def test_a_failing_after_of_warm_is_reported_and_leaves_no_cache_warming(monkeypatch, error):
    """SPEC-0797."""
    c, road, _clock, order, release, blocked = _with_roadmap()
    said = []
    monkeypatch.setattr(SN, "warn", said.append)
    release.set()

    def after():
        raise error("no ideas")
    c.warm(after=after)
    assert until(lambda: said)
    assert said == [f"nw serve: dashboard warm-up failed: {error.__name__}: no ideas"]
    assert not c._warming and not road._warming


def test_a_warning_that_cannot_be_written_does_not_end_the_warm_up(monkeypatch):
    """SPEC-0663: Rich exits on a broken stderr; no cache may stay warming."""
    c, road, _clock, order, release, blocked = _with_roadmap()

    def boom(cfg):
        raise ValueError("no snapshot")

    def dead(msg):
        raise SystemExit(1)
    monkeypatch.setattr(SN, "warn", dead)
    c.builder, road.builder = boom, blocked("roadmap")
    release.set()
    c.warm()
    assert until(lambda: road.builds == 1 and not road._warming)
    assert order == ["roadmap"] and not c._warming


def test_the_roadmap_cache_marks_an_old_document_and_drops_one_over_a_day_old():
    """SPEC-0716: the body is encoded again, with the mark; the held one is left alone."""
    clock, wall = Clock(), Clock(5000.0)
    release, built = threading.Event(), []
    release.set()

    def builder(cfg):
        assert release.wait(30)
        built.append(1)
        doc = {"n": len(built)}
        return RM.Roadmap(doc, json.dumps(doc).encode(), "same")
    road = RM._RoadmapCache(CFG, clock=clock, wall=wall, builder=builder, watermark_fn=Mark())

    def pass_time(s):
        clock.t += s
        wall.t += s
    first = road.peek()
    release.clear()
    pass_time(3600)
    old = road.peek(wait_s=0)
    assert old.rev == "held-5000-same"
    assert old.doc == {"n": 1, "held": True, "saved_at": 5000.0} == json.loads(old.body)
    assert road.peek(wait_s=0) is old and road.held() is old        # encoded once
    assert first.doc == {"n": 1} and road._cached is first
    release.set()
    join(road._refresh.thread)
    new = road.peek()
    assert (new.rev, new.doc) == ("same", {"n": 2}) and road.held() is None
    release.clear()
    pass_time(SN.MAX_AGE_S + 1)
    with pytest.raises(SN.Loading):
        road.peek(wait_s=0)
    release.set()
    join(road._refresh.thread)
