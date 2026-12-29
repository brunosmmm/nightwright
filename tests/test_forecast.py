"""SPEC-0671: forecast when each queued and running campaign will land."""
import datetime as dt
import json
import math
import shutil
from pathlib import Path

import pytest
from test_agentic_e2e import make_cfg, run_cli

from nightwright.agentic import forecast as FC
from nightwright.agentic import history as H
from nightwright.agentic import lease as L
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).parent / "fixtures" / "waits_20261225"
BASE = dt.datetime(2026, 12, 25, 12, 0).astimezone()


def at(m):
    return BASE + dt.timedelta(minutes=m)


def ts(m):
    return at(m).isoformat(timespec="seconds")


def clock():
    """The real time as a minute of `at`: the CLI uses the real clock, so what it reads as
    running starts here."""
    return (dt.datetime.now().astimezone() - BASE).total_seconds() / 60


def mins(stamp):
    return (dt.datetime.fromisoformat(stamp) - BASE).total_seconds() / 60


def move(m, frm, to, reason="x"):
    return {"ts": ts(m), "type": "transition", "from": frm, "to": to, "reason": reason}


@pytest.fixture
def cfg(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    for n, status in ((1, "accepted"), (2, "proposed")):
        (repo / "docs" / "specs" / f"000{n}-s.md").write_text(
            f"---\nid: SPEC-000{n}\ntitle: S{n}\nstatus: {status}\n---\n")
    out = make_cfg(tmp_path, repo, tmp_path / "none.json", profile={"slots": 1})
    out["repo"] = str(repo)
    return out


@pytest.fixture
def runner(cfg):
    lease = L.acquire(cfg)
    yield lease
    lease.release()


def camp(cfg, cid, state, ledger=(), *, created=-60, project="P", spec="0001", **extra):
    st = {"id": cid, "kind": "implement", "spec_id": f"ID-{cid}", "project": project,
          "state": state, "created_at": ts(created), "priority": 3,
          "repo": {"root": cfg.get("repo", ""), "base": "main", "branch": f"nw/{cid}"},
          "spec": spec if isinstance(spec, dict) else {"rel_path": f"docs/specs/{spec}-s.md"},
          **extra}
    d = S.campaign_dir(cfg, cid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(st))
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ledger))
    return cid


def past(cfg, cid, *, build=60, tests=10, review=20, close=10, writing=0, project="P",
         day=1, state="MERGED", **extra):
    """A delivered campaign with the given minutes per stage, `day` days ago."""
    t = -day * 24 * 60
    steps = [("OPENING", 0), *([("SPEC_WRITING", writing)] if writing else []),
             ("IMPLEMENTING", build), ("GATING", tests), ("REVIEWING", review),
             ("CLOSING", close)]
    ledger, frm, clock = [], "QUEUED", t
    for to, took in steps:
        ledger.append(move(clock, frm, to))
        frm, clock = to, clock + took
    ledger.append(move(clock, frm, state))
    return camp(cfg, cid, state, ledger, created=t, project=project, **extra)


def history(cfg, n=5, **kw):
    for i in range(n):
        past(cfg, f"past{kw.get('project', 'P')}{i}", day=i + 1, **kw)


def running(cfg, cid, state="IMPLEMENTING", since=-10, **kw):
    if Q.needs_claude({"state": state, **kw}):
        kw.setdefault("slot", {"since": ts(since)})
    return camp(cfg, cid, state, [move(since, "QUEUED", state)], created=since, **kw)


def queued(cfg, cid, *after, **kw):
    if after:
        kw["after"] = [{"ref": a, "kind": "campaign"} for a in after]
    return camp(cfg, cid, "QUEUED", **kw)


def red(cfg, *episodes):
    """`(project, start minute, end minute or None)` rows of the events journal; an open one is
    in the project's red-base record too."""
    rows = []
    for n, (project, start, end) in enumerate(episodes):
        rows.append({"ts": ts(start), "type": "red_main", "project": project,
                     "data": {"episode": n}})
        if end is not None:
            rows.append({"ts": ts(end), "type": "red_main_cleared", "project": project,
                         "data": {"episode": n}})
    S.agentic_dir(cfg).mkdir(parents=True, exist_ok=True)
    (S.agentic_dir(cfg) / "events.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    for project, start, end in episodes:
        if end is None:
            record(cfg, project, True, start)


def record(cfg, project, open_, since):
    p = RM.path(cfg, project)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"episode": 1, "open": open_, "opened_at": ts(since)}))


def build(cfg):
    out = FC.build(cfg, at(0))
    for f in out.values():
        if f["no_time"]:
            assert f["low"] is None and f["high"] is None
        else:
            assert f["low"] <= f["high"]
    return out


def reason(forecast):
    return (forecast["no_time"] or {}).get("reason")


# ---- stage visits and counted time ----------------------------------------------------------

def visit(state, a, b):
    return H.Visit(H.PHASE_OF.get(state), state, at(a), at(b), 0)


def wait(a, b, cause, detail=None, kind="wait"):
    return {"start": at(a), "end": at(b), "kind": kind, "cause": cause, "detail": detail}


def stages(visits, segs=()):
    return [(v["stage"], v["s"] / 60, v["writing_s"] / 60)
            for v in FC.stage_visits(visits, list(segs))]


def test_stage_visits_first_pass_repeats_and_ignored_states():
    assert stages([visit("QUEUED", 0, 5), visit("OPENING", 5, 6), visit("SPEC_WRITING", 6, 16),
                   visit("SPEC_REVIEW", 16, 20)]) == [("spec", 15, 10)]
    got = stages([visit("IMPLEMENTING", 0, 10), visit("WAITING", 10, 20),
                  visit("IMPLEMENTING", 20, 25), visit("PARKED", 25, 40),
                  visit("TRIAGING", 40, 41), visit("GATING", 41, 50),
                  visit("IMPLEMENTING", 50, 60), visit("QUEUED", 60, 70),
                  visit("IMPLEMENTING", 70, 72)])
    assert got == [("build", 16, 0), ("tests", 9, 0), ("build", 10, 0), ("build", 2, 0)]


@pytest.mark.parametrize("cause, detail, counted", [
    ("parked", "cost_cap", 6), ("dependency", "SPEC-1", 6), ("campaign_slot", None, 6),
    ("merge_held", "red_base", 6), ("merge_held", "close_train", 10), ("gate_slot", None, 10),
    ("other", "between_steps", 10)])
def test_counted_time_excludes_the_causes(cause, detail, counted):
    # the wait segment is merged across the two states and reaches outside the visit
    segs = [wait(-5, 2, cause, detail), wait(8, 30, cause, detail),
            wait(2, 8, None, kind="work")]
    assert stages([visit("CLOSING", 0, 10)], segs) == [("close", counted, 0)]


def test_counted_plus_excluded_is_the_staged_time(tmp_path):
    cfg = make_cfg(tmp_path, tmp_path, tmp_path / "none.json")
    shutil.copytree(FIXTURE, S.agentic_dir(cfg), dirs_exist_ok=True)
    now = dt.datetime.fromisoformat("2026-12-25T13:10:00").astimezone()
    evidence = WT.load_evidence(cfg, live=False)
    for st in S.list_campaigns(cfg, include_terminal=True):
        state, ledger, runs, _ = WT._read(cfg, st["id"], now)
        own, _ = FC.campaign_stages(state, ledger, runs, evidence, now)
        start, end = H.visit_bounds(state, ledger, now)
        visits = H.phase_visits(state, ledger, start, end or now)
        segs = WT.segments(state, ledger, runs, evidence, now)
        staged = [v for v in visits if v.state in FC.STAGE_OF]
        excluded = sum(H._seconds(max(s["start"], v.start), min(s["end"], v.end))
                       for v in staged for s in segs if FC._excluded(s))
        total = sum(H._seconds(v.start, v.end) for v in staged)
        assert total > 0
        assert sum(v["s"] for v in own) + excluded == pytest.approx(total)


# ---- samples --------------------------------------------------------------------------------

def samples_of(cfg):
    closed = S.list_campaigns(cfg, include_terminal=True)
    return FC.load_samples(cfg, closed, WT.load_evidence(cfg, live=False), at(0))


def test_sample_selection_window_and_cache(cfg, monkeypatch):
    for i in range(35):
        past(cfg, f"a{i}", day=i + 1, build=i + 1)
    past(cfg, "w", writing=5)
    past(cfg, "handed", state="HANDED_OFF", project="O")
    past(cfg, "gone", state="ABANDONED")
    past(cfg, "merge", kind="merge")
    unread = past(cfg, "unread")
    (S.campaign_dir(cfg, unread) / "ledger.jsonl").unlink()

    got = samples_of(cfg)
    assert len(got) == 37
    window = FC.select(got, "P", False)
    assert len(window) == FC.WINDOW
    # `w` (60 minutes, a day old) and a0..a28: the older a29..a34 (30 to 35 minutes) are out
    assert sorted(x["stages"]["build"]["s"] / 60 for x in window) == [*range(1, 30), 60]
    assert [s["had_spec"] for s in FC.select(got, "P", True)] == [True]
    assert [s["project"] for s in FC.select(got, "O", False)] == ["O"]
    entries = json.loads(FC.samples_path(cfg).read_text())["campaigns"]
    assert entries["gone"] is None and entries["merge"] is None and "unread" not in entries

    real = WT._read
    monkeypatch.setattr(WT, "_read", lambda c, cid, now: pytest.fail(cid) if cid != "unread"
                        else real(c, cid, now))
    assert samples_of(cfg) == got
    monkeypatch.undo()
    for broken in ("not json", '{"schema": "other", "campaigns": {}}'):
        FC.samples_path(cfg).write_text(broken)
        assert samples_of(cfg) == got
        assert len(json.loads(FC.samples_path(cfg).read_text())["campaigns"]) == len(entries)
    FC.samples_path(cfg).unlink()
    assert samples_of(cfg) == got


def test_samples_from_an_unreadable_journal_are_not_cached(cfg):
    history(cfg)
    journal = S.agentic_dir(cfg) / "events.jsonl"
    journal.mkdir(parents=True)                     # it exists and cannot be read
    assert len(samples_of(cfg)) == 5
    assert not FC.samples_path(cfg).exists()
    journal.rmdir()
    journal.write_text("not json\n")                # a bad line is permanent: still cached
    assert len(samples_of(cfg)) == 5
    assert FC.samples_path(cfg).exists()


def test_too_little_history(cfg, runner):
    history(cfg, 4)
    running(cfg, "c1")
    got = build(cfg)["c1"]
    assert reason(got) == "too_little_history" and got["samples"] == 4
    assert "4 past campaigns" in got["no_time"]["text"]


# ---- remaining time -------------------------------------------------------------------------

def sample(build=60, tests=10, review=20, close=10, spec=0, writing=0, visits=1, project="P"):
    row = {"spec": spec, "build": build, "tests": tests, "review": review, "close": close}
    out = {k: {"s": float(v), "visits": visits if v else 0} for k, v in row.items()}
    out["spec"]["writing_s"] = float(writing)
    return {"project": project, "finished_at": ts(0), "had_spec": bool(writing), "stages": out}


def own(*visits):
    return [{"stage": stage, "s": float(s)} for stage, s in visits]


def pos(state, visits=(), **extra):
    return FC.position({"state": state, "kind": "implement", **extra}, own(*visits), False)


def test_quantile():
    assert FC.quantile([10], 0.8) == 10
    assert FC.quantile([40, 0, 20, 10, 30], 0.2) == 8
    assert FC.quantile([0, 10], 0.8) == 8


def test_remaining_first_visit_later_visit_and_queued():
    s = sample(build=60, visits=2)
    assert FC.remaining(s, pos("IMPLEMENTING", [("build", 25)])) == (35 + 40, 10)
    assert FC.remaining(s, pos("IMPLEMENTING", [("build", 60)])) is None       # s_k > v
    # sent back: half a sample's build time, and the stages already visited are redone once
    sent_back = pos("IMPLEMENTING", [("build", 50), ("tests", 10), ("review", 20), ("build", 4)])
    assert FC.remaining(s, sent_back) == (30 - 4 + 5 + 10 + 10, 10)
    assert FC.remaining(sample(build=0), sent_back) is None
    assert FC.remaining(s, pos("QUEUED", [("build", 50)])) == (100, 10)
    assert FC.remaining(s, pos("CLOSING", [("close", 3)])) == (7, 7)


def test_remaining_of_a_waiting_campaign():
    resume = {"waiting": {"resume_to": "IMPLEMENTING"}}
    interrupted = pos("WAITING", [("build", 25)], **resume)
    assert (interrupted["v"], interrupted["first"]) == (25, True)
    again = pos("WAITING", [("build", 25), ("tests", 5)], **resume)
    assert (again["v"], again["first"]) == (0, False)
    fresh = pos("WAITING", [("spec", 1)], **resume)
    assert (fresh["v"], fresh["first"]) == (0, True)


def test_spec_stage_is_dropped_unless_it_lies_ahead():
    s = sample(spec=30)
    s["stages"]["spec"]["writing_s"] = 20.0
    assert FC.remaining(s, pos("QUEUED")) == (100, 10)
    assert FC.remaining(s, pos("OPENING", [("spec", 1)])) == (100, 10)
    assert FC.remaining(s, pos("SPEC_REVIEW", [("spec", 4)])) == (106, 10)
    proposed = FC.position({"state": "OPENING", "kind": "implement"}, own(("spec", 4)), False, True)
    assert FC.remaining(s, proposed) == (106, 10)
    writes = FC.position({"state": "QUEUED", "kind": "idea"}, [], False)
    assert writes["writes"] and FC.remaining(s, writes) == (130, 10)


def test_beyond_history_and_occupancy():
    rows = [sample(build=b) for b in (10, 20, 30, 40, 50)]
    values, why, n = FC.estimate(rows, "P", pos("IMPLEMENTING", [("build", 5)]))
    assert why is None and n == 5
    assert [round(total) for total, _ in values] == [13 + 40, 37 + 40]
    late = pos("IMPLEMENTING", [("build", 35)])
    assert FC.estimate(rows, "P", late)[1:] == ("beyond_history", 2)
    # too few usable samples in all projects: the median of the later stages
    assert FC.occupancy(rows, late) == ((40, 10), (40, 10))
    others = rows + [sample(build=b, project="O") for b in (100, 110)]
    values = FC.occupancy(others, late)
    assert values[0][0] > 40 and values[1][0] > values[0][0]
    assert FC.occupancy(rows[:4], late) is None


# ---- the simulation -------------------------------------------------------------------------

def job(cid, state="QUEUED", take="queued", took=(10, 20), after=(), floor=None, priority=3,
        **extra):
    return {"st": {"id": cid, "state": state, "priority": priority, "created_at": cid, **extra},
            "take": take, "took": took, "after": set(after), "floor": floor}


def held(cid, **kw):
    return job(cid, kw.pop("state", "IMPLEMENTING"), "running", **kw)


def test_simulate_slot_order_and_full_slots():
    jobs = [held("r", took=(30, 40)), job("b"), job("a", priority=1),
            job("w", "WAITING", "waiting", waiting={"resume_to": "IMPLEMENTING"})]
    assert FC.simulate(jobs, 1, 0) == {"r": 30, "a": 40, "w": 50, "b": 60}
    assert FC.simulate(jobs, 1, 1) == {"r": 40, "a": 60, "w": 80, "b": 100}
    assert FC.simulate(jobs, 2, 0) == {"r": 30, "a": 10, "w": 20, "b": 30}
    assert FC.simulate(jobs, 0, 0) == {"r": 30}


def test_simulate_gating_holds_no_slot():
    jobs = [held("g", state="GATING", took=(100, 100)), job("a")]
    assert FC.simulate(jobs, 1, 0) == {"g": 100, "a": 10}
    jobs = [job("w", "WAITING", "waiting", waiting={"resume_to": "GATING"}), job("a")]
    assert FC.simulate(jobs, 1, 0) == {"w": 10, "a": 10}


def test_simulate_chains_blockers_and_endless_holders():
    jobs = [job("a", priority=5), job("b", after="a"), job("c", after="b"),
            job("d", after="c"), job("x", after=["unscheduled"])]
    assert FC.simulate(jobs, 3, 0) == {"a": 10, "b": 20, "c": 30, "d": 40}
    jobs = [held("r", took=None), job("a")]
    assert FC.simulate(jobs, 1, 0) == {"r": math.inf}
    assert FC.simulate([held("r", floor=(50, 60))], 1, 1) == {"r": 60}


def test_rounding_is_outward():
    assert mins(FC._rounded(at(0), 61, False)) == 0
    assert mins(FC._rounded(at(0), 61, True)) == 5
    assert mins(FC._rounded(at(0), 300, True)) == mins(FC._rounded(at(0), 300, False)) == 5


# ---- the whole forecast ---------------------------------------------------------------------

def test_queue_slots_priority_and_dependencies(cfg, runner):
    history(cfg)
    running(cfg, "run")
    queued(cfg, "low", created=-50, priority=4)
    queued(cfg, "high", created=-5, priority=1)
    queued(cfg, "dep", "low")
    got = build(cfg)
    assert all(reason(f) is None for f in got.values()), got
    assert mins(got["run"]["low"]) == 90 and got["run"]["samples"] == 5
    assert mins(got["high"]["low"]) == 90 + 100          # after the running one ends
    assert got["high"]["high"] < got["low"]["low"] < got["dep"]["low"]
    assert got["low"]["high"] < got["dep"]["high"]


def test_no_time_reasons(cfg, runner):
    history(cfg)
    history(cfg, 5, project="O", build=500)
    running(cfg, "old", since=-900)
    camp(cfg, "park", "PARKED")
    queued(cfg, "held", park_requested={"by": "me", "reason": "human"})
    camp(cfg, "wheld", "WAITING", park_requested={"reason": "human"})
    queued(cfg, "merge", kind="merge")
    camp(cfg, "split", "SPEC_WRITING", kind="split")
    queued(cfg, "lost", "nowhere")
    queued(cfg, "prop", spec="0002")
    queued(cfg, "behind", "park")
    queued(cfg, "behind2", "behind")
    got = build(cfg)
    assert {c: reason(f) for c, f in got.items()} == {
        "old": "beyond_history", "park": "parked", "held": "held", "wheld": "held",
        "merge": "kind_not_forecast", "split": "kind_not_forecast",
        "lost": "blocker_not_scheduled", "prop": "blocker_not_scheduled",
        "behind": "blocker_no_time", "behind2": "blocker_no_time"}
    assert "nowhere" in got["lost"]["no_time"]["text"]


def test_no_slot_and_an_empty_history(cfg, runner):
    running(cfg, "run")
    queued(cfg, "next")
    got = build(cfg)
    assert reason(got["run"]) == reason(got["next"]) == "too_little_history"
    history(cfg)
    running(cfg, "run", "SPEC_WRITING", kind="split")   # no sample wrote a spec: no end
    assert reason(build(cfg)["next"]) == "no_slot"


def test_cycles_and_dependents_of_stuck_blockers_name_the_blocker(cfg, runner):
    history(cfg)
    queued(cfg, "a", "b")
    queued(cfg, "b", "a")
    got = build(cfg)                                        # a free slot, and a cycle
    assert reason(got["a"]) == reason(got["b"]) == "blocker_no_time"
    running(cfg, "run", "SPEC_WRITING", kind="split")       # never ends: the slot never frees
    queued(cfg, "first")
    queued(cfg, "second", "first")
    got = build(cfg)
    assert reason(got["first"]) == "no_slot"
    assert reason(got["second"]) == "blocker_no_time"
    assert "first" in got["second"]["no_time"]["text"]


def test_blocker_no_time_says_whether_a_parked_campaign_is_behind_it(cfg, runner):
    history(cfg)
    camp(cfg, "park", "PARKED")
    queued(cfg, "direct", "park")
    queued(cfg, "chain", "direct")
    queued(cfg, "hold", park_requested={"by": "me", "reason": "human"})
    queued(cfg, "other", "hold")
    queued(cfg, "other2", "other")
    got = build(cfg)
    flags = {c: f["no_time"].get("parked") for c, f in got.items()}
    assert flags == {"park": None, "direct": True, "chain": True,
                     "hold": None, "other": False, "other2": False}
    assert reason(got["chain"]) == "blocker_no_time"
    assert got["direct"]["no_time"]["text"] == "blocked by park, which has no estimate"
    assert got["chain"]["no_time"]["text"] == "blocked by direct, which has no estimate"


def test_runner_not_running(cfg):
    history(cfg)
    running(cfg, "run")
    camp(cfg, "park", "PARKED")
    queued(cfg, "lost", "nowhere")
    got = build(cfg)
    assert {c: reason(f) for c, f in got.items()} == {
        "run": "runner_not_running", "lost": "runner_not_running", "park": "parked"}


def test_proposed_spec_counts_review_time(cfg, runner):
    for i in range(5):
        past(cfg, f"w{i}", day=i + 1, writing=30)
    camp(cfg, "c", "SPEC_REVIEW", [move(0, "QUEUED", "SPEC_REVIEW")], created=0, spec="0002")
    assert reason(build(cfg)["c"]) == "beyond_history"      # a review of no length
    for i in range(5):                                      # 15 minutes of OPENING each
        cid = past(cfg, f"w{i}", day=i + 1, writing=30)
        d = S.campaign_dir(cfg, cid) / "ledger.jsonl"
        rows = [json.loads(line) for line in d.read_text().splitlines()]
        rows[0]["ts"] = (dt.datetime.fromisoformat(rows[0]["ts"])
                         - dt.timedelta(minutes=15)).isoformat()
        d.write_text("".join(json.dumps(r) + "\n" for r in rows))
    FC.samples_path(cfg).unlink()
    assert mins(build(cfg)["c"]["low"]) == 15 + 100


# ---- sample kinds, slot holders, blockers ---------------------------------------------------

def test_idea_campaigns_are_samples_and_are_forecast(cfg, runner):
    for i in range(5):
        past(cfg, f"idea{i}", day=i + 1, writing=30, kind="idea")
        past(cfg, f"plain{i}", day=i + 1, build=500)
    Path(cfg["org_ideas_file"]).write_text(
        "#+TODO: IDEA | DROPPED\n* IDEA An idea\n:PROPERTIES:\n:ID: IDEA-900\n:END:\n")
    queued(cfg, "new", kind="idea", spec_id=None, spec={}, idea={"id": "IDEA-900"})
    got = build(cfg)["new"]
    assert reason(got) is None and got["samples"] == 5
    assert mins(got["low"]) == mins(got["high"]) == 30 + 100


def test_a_past_spec_writing_visit_selects_the_writing_samples(cfg, runner):
    for i in range(5):
        past(cfg, f"w{i}", day=i + 1, writing=30, build=100)
        past(cfg, f"plain{i}", day=i + 1, build=20)
    camp(cfg, "c", "IMPLEMENTING", [move(-30, "QUEUED", "SPEC_WRITING"),
                                    move(-10, "SPEC_WRITING", "IMPLEMENTING")], created=-30)
    got = build(cfg)["c"]
    assert got["samples"] == 5
    assert mins(got["low"]) == mins(got["high"]) == 90 + 40


@pytest.mark.parametrize("state, since, kind, why, starts", [
    ("IMPLEMENTING", -900, "implement", "beyond_history", 40),     # the median of later stages
    ("CLOSING", 0, "merge", "kind_not_forecast", 0)])      # SPEC-0772: it holds no slot
def test_a_holder_without_a_time_still_occupies_its_slot(cfg, runner, state, since, kind, why,
                                                         starts):
    history(cfg)
    running(cfg, "hold", state, since=since, kind=kind)
    queued(cfg, "next")
    got = build(cfg)
    assert reason(got["hold"]) == why and reason(got["next"]) is None
    assert mins(got["next"]["low"]) == mins(got["next"]["high"]) == starts + 100


def test_blockers_named_by_spec_id_and_idea_id(cfg, runner):
    history(cfg)
    (Path(cfg["repo"]) / "docs" / "specs" / "0007-s.md").write_text(
        "---\nid: SPEC-0007\ntitle: S7\nstatus: accepted\n---\n")
    running(cfg, "byspec", spec_id="SPEC-0007", spec="0007")
    running(cfg, "byidea", kind="idea", spec_id=None, idea={"id": "IDEA-901"},
            spec={"id": "SPEC-0009"})
    queued(cfg, "d1", after=[{"ref": "SPEC-0007", "kind": "spec"}])
    queued(cfg, "d2", after=[{"ref": "IDEA-901", "kind": "idea"}])
    for cid, ref in (("d1", "SPEC-0007"), ("d2", "IDEA-901")):
        assert Q.waiting_on_ids(Q.backlog_readiness(cfg, S.read_state(cfg, cid))[1]) == [ref]
    got = build(cfg)
    assert all(reason(f) is None for f in got.values()), got
    assert mins(got["d1"]["low"]) == 90 + 100 and mins(got["d2"]["low"]) == 90 + 200


def test_unreadable_ledger_of_a_live_campaign(cfg, runner):
    history(cfg)
    history(cfg, 5, project="O", build=500)        # occupancy is over all projects
    running(cfg, "bad")
    queued(cfg, "next")
    ledger = S.campaign_dir(cfg, "bad") / "ledger.jsonl"
    ledger.unlink()
    ledger.mkdir()                                  # reading it raises OSError
    got = build(cfg)
    assert reason(got["bad"]) == "ledger_unreadable"
    assert reason(got["next"]) is None
    assert (mins(got["next"]["low"]), mins(got["next"]["high"])) == (100 + 100, 540 + 100)
    rows = {r["campaign"]: r for r in FC.report(cfg, now=at(0))["campaigns"]}
    assert rows["bad"]["current"] is None


def test_stale_lease_is_no_runner(cfg, runner):
    history(cfg)
    running(cfg, "run")
    runner.heartbeat(dt.datetime.now().astimezone() - dt.timedelta(hours=1))
    status = L.lease_status(cfg)
    assert status["held"] and status["stale"]
    assert reason(build(cfg)["run"]) == "runner_not_running"


# ---- red main -------------------------------------------------------------------------------

def test_red_main_holds_a_long_closing_campaign(cfg, runner):
    history(cfg)
    camp(cfg, "held", "CLOSING", [move(-200, "QUEUED", "CLOSING"),
                                  {"ts": ts(-200), "type": "close_held", "episode": 3}],
         created=-200)
    running(cfg, "fix", kind="fixforward", since=0)
    running(cfg, "rev", "CLOSING", kind="revert", since=0)
    running(cfg, "fixes", "CLOSING", fixes_red=True, since=0)
    history(cfg, project="O")
    running(cfg, "other", project="O", since=0)
    red(cfg, ("P", -3000, -2700), ("P", -2000, -1700), ("P", -1000, -700), ("P", -200, None))
    got = build(cfg)
    assert got["held"]["main_red"] and reason(got["held"]) is None
    assert mins(got["held"]["low"]) == 100 + 10          # 300 past, 200 elapsed, 10 to close
    for cid in ("fix", "rev", "fixes", "other"):
        assert not got[cid]["main_red"] and reason(got[cid]) is None
    assert mins(got["other"]["low"]) == mins(got["other"]["high"]) == 100
    assert mins(got["fixes"]["high"]) == 10


def test_red_main_episode_fallbacks(cfg):
    now, since = at(0), at(-50)
    mine = [(at(-900), at(-800), 1)]                        # 100 minutes
    other = [(at(-700), at(-500), 2), (at(-400), at(-100), 3)]
    opened = (since, None, 4)
    assert FC.red_wait({"P": mine}, "P", None, now) is None
    assert FC.red_wait({"P": mine + [opened], "O": other}, "P", since, now) == pytest.approx(
        ((140 - 50) * 60, (260 - 50) * 60))
    assert FC.red_wait({"P": mine + [opened]}, "P", since, now) is False

    # no longer than the 50 minutes elapsed, the last one exactly as long: never counted
    short = [(at(-300), at(-290), 5), (at(-280), at(-270), 6), (at(-240), at(-190), 7)]
    long = mine + other
    want = pytest.approx(((140 - 50) * 60, (260 - 50) * 60))
    assert FC.red_wait({"P": short + long + [opened]}, "P", since, now) == want
    assert FC.red_wait({"P": short + mine + [opened], "O": other}, "P", since, now) == want
    assert FC.red_wait({"P": short + other + [opened]}, "P", since, now) is False

    # three long episodes of its own: the far longer ones of another project change nothing
    far = [(at(-90000), at(-80000), 8), (at(-70000), at(-60000), 9), (at(-50000), at(-40000), 10)]
    assert FC.red_wait({"P": long + [opened], "O": far}, "P", since, now) == want


def test_red_record_says_whether_main_is_red(cfg, runner):
    history(cfg)
    running(cfg, "run", since=0)
    past_episodes = [("P", -3000, -2700), ("P", -2000, -1700), ("P", -1000, -700)]
    red(cfg, *past_episodes, ("P", -200, None))
    record(cfg, "P", False, -200)               # closed, the clear missing from the journal
    got = build(cfg)["run"]
    assert not got["main_red"] and mins(got["low"]) == 100
    red(cfg, *past_episodes)
    record(cfg, "P", True, -200)                # open, the opening missing from the journal
    got = build(cfg)["run"]
    assert got["main_red"] and mins(got["low"]) == 100 + 10


def test_main_red_beyond_history(cfg, runner):
    history(cfg)
    running(cfg, "run")
    red(cfg, ("P", -200, None))
    got = build(cfg)["run"]
    assert reason(got) == "main_red_beyond_history" and got["main_red"]


# ---- the commands ---------------------------------------------------------------------------

def tree(cfg):
    return {str(p): p.read_bytes() for p in S.agentic_dir(cfg).rglob("*")
            if p.is_file() and p.suffix != ".lock"}


def seeded(cfg):
    history(cfg)
    running(cfg, "run", since=clock())
    camp(cfg, "park", "PARKED", project="O", created=clock() - 60)


def test_jobs_can_leave_the_sample_cache_unwritten(cfg):
    history(cfg)
    queued(cfg, "q1")
    (job,) = FC.jobs(cfg, at(0), keep_samples=False)
    assert job["took"] and not FC.samples_path(cfg).exists()
    FC.jobs(cfg, at(0))
    assert FC.samples_path(cfg).exists()


def test_slot_key_places_waiting_before_queued():
    base = {"priority": 3, "created_at": ts(0), "waiting": {"since": ts(5)}}
    waiting = {**base, "id": "w", "state": "WAITING"}
    queued_ = {**base, "id": "q", "state": "QUEUED"}
    assert Q.slot_key(waiting, False) == (3, 0, 1, 0, ts(5), "w")
    assert Q.slot_key(queued_, True) == (3, 1, 1, 0, ts(0), "q")
    assert Q.slot_order([waiting], [queued_]) == [waiting, queued_]


def test_cli_forecast(cfg, runner, monkeypatch):
    seeded(cfg)
    before = tree(cfg)
    text = run_cli(cfg, monkeypatch, ["queue", "forecast"])
    assert text.exit_code == 0, text.output
    first, second = text.output.splitlines()
    assert first.startswith("P  run  no idea / ID-run  IMPLEMENTING  lands ")
    assert second.startswith("O  park  no idea / ID-park  PARKED  no estimate (parked)")
    assert "waiting: parked" in second
    doc = json.loads(run_cli(cfg, monkeypatch, ["queue", "forecast", "--json"]).output)
    assert doc["schema"] == "nw.forecast.v1" and doc["project"] is None and doc["generated_at"]
    assert set(doc["campaigns"][0]) == {"campaign", "project", "spec_id", "state", "current",
                                        "forecast", "changed"}
    assert set(doc["campaigns"][0]["forecast"]) == {"low", "high", "no_time", "samples",
                                                    "main_red"}
    assert doc["campaigns"][1]["forecast"]["low"] is None
    one = run_cli(cfg, monkeypatch, ["queue", "forecast", "--project", "O", "--json"])
    assert [r["campaign"] for r in json.loads(one.output)["campaigns"]] == ["park"]
    bad = run_cli(cfg, monkeypatch, ["queue", "forecast", "--project", "nope"])
    assert bad.exit_code != 0 and "unknown project" in bad.output
    assert tree(cfg) == before


def test_cli_forecast_orders_by_low_and_says_main_is_red(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "aa", since=clock())                       # about 100 minutes to go
    running(cfg, "zz", "CLOSING", since=clock())            # about 10

    def lines():
        text = run_cli(cfg, monkeypatch, ["queue", "forecast"])
        assert text.exit_code == 0, text.output
        return text.output.splitlines()

    green = lines()
    assert [line.split()[1] for line in green] == ["zz", "aa"]
    assert not any("main branch red" in line for line in green)
    red(cfg, ("P", -3000, -2700), ("P", -2000, -1700), ("P", -1000, -700),
        ("P", clock() - 200, None))
    assert all(line.endswith("main branch red") for line in lines())


def test_cli_roadmap(cfg, runner, monkeypatch):
    seeded(cfg)
    before = tree(cfg)
    with monkeypatch.context() as m:
        m.setattr(FC, "build", lambda *a, **k: {})      # the rows without a landing time
        plain = run_cli(cfg, m, ["queue", "roadmap"]).output.splitlines()
    assert plain and not any("lands " in line for line in plain)
    text = run_cli(cfg, monkeypatch, ["queue", "roadmap"])
    assert text.exit_code == 0, text.output
    assert "lands " in text.output and "no estimate (parked)" in text.output
    raw = run_cli(cfg, monkeypatch, ["queue", "roadmap", "--json"])
    assert json.loads(raw.output) == RV.build(cfg)
    monkeypatch.setattr(FC, "build", lambda *a, **k: 1 / 0)
    failed = run_cli(cfg, monkeypatch, ["queue", "roadmap"])
    assert failed.exit_code == 0, failed.output
    assert failed.output.splitlines()[:len(plain)] == plain
    assert "the forecast failed" in failed.output
    assert tree(cfg) == before


def test_roadmap_nested_rows_get_a_range():
    row = {"id": "A", "title": "t", "state": "QUEUED", "spec_status": "accepted",
           "campaign": "c1", "project": "Meta-Tools", "frees": 0, "also_needs": [], "cycle": [],
           "park_reason": None, "hold": None, "blocked_by": [], "ticked_not_closed": False,
           "parts": None, "note": None, "children": []}
    doc = {"summary": {"queued": 2, "running": 0, "slots": {"free": 1}, "ideas": 0,
                       "finished": 0},
           "sections": [{"title": "S", "rows": [{**row, "children": [
               {**row, "id": "B", "campaign": "c2"}]}]}]}
    none = {"no_time": {"reason": "no_slot", "text": "why"}}
    lines = RV.text_lines(doc, {"c1": none, "c2": none})
    assert sum("no estimate (why)" in line for line in lines) == 2


# ---- usage limits (SPEC-0872) ----------------------------------------------------------------

def limit(cfg, monkeypatch, *, reset=90, backend="claude"):
    """A holding period of `backend` from minute 0, with every persona on claude."""
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "p", "backend": backend, "kind": "weekly", "start": ts(0),
                                "until": ts(240), "end": None,
                                "reset_at": None if reset is None else ts(reset)}) + "\n")
    monkeypatch.setattr(WT, "next_backends", lambda cfg, st: {"claude"})


def lands(cfg, cid):
    got = build(cfg)[cid]
    return mins(got["low"]), mins(got["high"])


def test_stage_times_leave_limit_time_out():
    st = {"id": "c", "state": "MERGED", "created_at": ts(0)}
    ledger = [move(0, "QUEUED", "IMPLEMENTING"),
              {"ts": ts(0), "type": "wait", "cause": "usage_limit", "detail": "claude"},
              {"ts": ts(20), "type": "wait", "cause": "between_steps", "detail": None},
              move(60, "IMPLEMENTING", "MERGED")]
    stages, _ = FC.campaign_stages(st, ledger, [], WT.Evidence(), at(100))
    assert [(v["stage"], v["s"]) for v in stages] == [("build", 40 * 60)]


def test_no_agent_step_of_a_limited_backend_starts_before_the_reset(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "run")
    queued(cfg, "wait")
    before = lands(cfg, "run"), lands(cfg, "wait")
    assert before[0] == (90, 90)
    limit(cfg, monkeypatch)
    assert lands(cfg, "run") == (180, 180)           # the reset, then the remaining 90
    assert lands(cfg, "wait")[0] >= 180              # it takes the slot as before
    limit(cfg, monkeypatch, backend="cursor")        # a limit of another backend holds nothing
    assert (lands(cfg, "run"), lands(cfg, "wait")) == before


def test_a_limit_with_no_known_reset_holds_until_its_end(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "run")
    limit(cfg, monkeypatch, reset=None)
    assert lands(cfg, "run") == (330, 330)           # `until` (240), then the remaining 90


def test_a_step_that_is_no_agent_run_ends_after_the_reset_and_the_stages_ahead(
        cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "run", "GATING", since=-5)
    assert lands(cfg, "run") == (35, 35)
    limit(cfg, monkeypatch)
    assert lands(cfg, "run") == (110, 110)           # 90 to the reset, 20 of review
    limit(cfg, monkeypatch, reset=5)                 # its own time is later than that
    assert lands(cfg, "run") == (35, 35)
    limit(cfg, monkeypatch, backend="cursor")        # the review's backend is not limited
    assert lands(cfg, "run") == (35, 35)


@pytest.mark.parametrize("state, limited, lands_at", [
    ("IMPLEMENTING", "REVIEWING", 110),          # the reset, then the review
    ("SPEC_WRITING", "REVIEWING", 110),
    ("SPEC_WRITING", "IMPLEMENTING", 170),       # the reset, then build (60) and review
])
def test_a_later_stage_of_a_limited_backend_starts_after_the_reset(
        cfg, runner, monkeypatch, state, limited, lands_at):
    """The next step's own backend is not limited."""
    history(cfg, writing=1)
    running(cfg, "run", state, since=-5)
    limit(cfg, monkeypatch, backend="cursor")
    monkeypatch.setattr(WT, "next_backends",
                        lambda c, st: {"cursor" if st["state"] == limited else "claude"})
    (job,) = FC.jobs(cfg, at(0), limits=True)
    assert job["hold"] == 0.0 and job["floor"] == (lands_at * 60, lands_at * 60)


def test_a_merge_request_has_no_review_ahead_to_hold(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "run", "GATING", since=-5, kind="merge")

    def floor():
        (job,) = FC.jobs(cfg, at(0), limits=True)
        return job["floor"], job.get("hold")

    before = floor()
    limit(cfg, monkeypatch)
    assert floor() == before == (None, None)


def test_a_step_with_no_agent_stage_ahead_is_not_held(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "run", "CLOSING", since=-5)
    limit(cfg, monkeypatch)
    assert lands(cfg, "run") == (5, 5)


def test_only_build_holds_jobs_for_a_limit(cfg, runner, monkeypatch):
    """Ordering facts read `jobs` without `limits`."""
    history(cfg)
    running(cfg, "run")

    def inputs(**kw):
        return [(j["st"]["id"], j.get("hold"), j["took"], j["floor"])
                for j in FC.jobs(cfg, at(0), **kw)]

    before = inputs()
    limit(cfg, monkeypatch)
    assert inputs() == before
    assert [hold for _, hold, *_ in inputs(limits=True)] == [90 * 60]


def test_ordering_facts_and_their_schedule_ignore_the_hold(cfg, runner, monkeypatch):
    """A tests step and a queued campaign: `build` would hold both."""
    history(cfg)
    running(cfg, "run", "GATING", since=-5)
    queued(cfg, "q1")
    real = FC.jobs
    monkeypatch.setattr(FC, "jobs", lambda c, now=None, *a, **kw: real(c, at(0), *a, **kw))

    def ordering():
        facts, schedule = OF.gather(cfg)
        return facts, schedule({}, {})

    before = ordering()
    assert set(before[0]["campaigns"]) >= {"run", "q1"} and set(before[1]) == {"run", "q1"}
    held_before = lands(cfg, "run"), lands(cfg, "q1")
    limit(cfg, monkeypatch)
    assert lands(cfg, "run") != held_before[0] and lands(cfg, "q1") != held_before[1]
    assert ordering() == before
