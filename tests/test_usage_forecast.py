"""SPEC-0900: campaign runs that are not expected to fit under the limit are held."""
import base64
import datetime as dt
import gzip
import json
import threading
import time
import types

import pytest
from fanout_support import (A, B, b_entry, drive, e2e, impl_done,  # noqa: F401
                            review as review_entry, second_reviewer, starts)
from test_agentic_e2e import make_cfg, run_cli
from test_park_judge import Runner, world  # noqa: F401
from test_usage_levels import event, run_dir
from waits import join

from nightwright.agentic import park_judge as PJ
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.agentic import usage_forecast as UF
from nightwright.agentic import usage_levels as UV
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.fast

NOW = time.time()
HOUR = 3600
FIVE, WEEK = "five_hour", "seven_day"
R1, R2, R3 = "conformance_reviewer", "adversarial_reviewer", "test_reviewer"


@pytest.fixture
def cfg(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "specs").mkdir(parents=True)
    script = tmp_path / "script.json"
    script.write_text("[]", encoding="utf-8")
    return make_cfg(tmp_path, repo, script)


def level(cfg, percent, window=FIVE, *, backend="fake", left=4 * HOUR, age=0, overage=False,
          now=None):
    now = time.time() if now is None else now
    doc = UV.load(cfg)
    doc["levels"][f"{backend}:{window}"] = {
        "percent": percent, "reset_at": now + left, "reported_at": now - age,
        "first_at": now - age, "overage": overage, "status": "allowed", "points": []}
    UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    UV.levels_path(cfg).write_text(json.dumps(doc), encoding="utf-8")


def campaign(cid, **kw):
    return {"id": cid, "spec_id": "SPEC-0001", "state": "IMPLEMENTING", "repo": {}, **kw}


def step(persona="implementer", kind="implement"):
    return Q.Step(kind, persona=persona)


def line(cfg, persona="implementer", cost=1.0, duration=100, backend="fake", at=None, run=None):
    UF.runs_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    with UF.runs_path(cfg).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": NOW if at is None else at, "campaign": "c",
                            "run_id": run or f"{persona}-{cost}-{f.tell()}", "persona": persona,
                            "backend": backend, "cost_usd": cost,
                            "duration_s": duration}) + "\n")


def journal_kinds(cfg):
    return [r["kind"] for r in Q.read_journal(cfg)]


# ---- recorded runs ----------------------------------------------------------------------------

def request(cfg, run_dir, persona="implementer", tmp_path=None):
    return R.RunRequest(persona=persona, prompt="", system_append="", cwd=run_dir.parent,
                        model="m", effort=None, max_budget_usd=1.0, timeout_s=60,
                        permission_mode="", read_only=True, allowed_tools=(), add_dirs=(),
                        json_schema={}, env={}, run_dir=run_dir, backend="claude")


def result_json(cost=1.5, **kw):
    return json.dumps({"type": "result", "result": "ok", "is_error": False,
                       **({} if cost is None else {"total_cost_usd": cost}), **kw})


def finished(cfg, name, text=None, exit_=None, cid="c1"):
    d = S.runs_dir(cfg, cid) / name
    d.mkdir(parents=True)
    (d / "result.json").write_text(result_json() if text is None else text, encoding="utf-8")
    (d / "exit.json").write_text(json.dumps(exit_ or {"exit_code": 0, "duration_s": 12}),
                                 encoding="utf-8")
    return request(cfg, d)


def test_a_local_run_adds_one_line_and_a_second_collect_none(cfg):
    req = finished(cfg, "001-implementer")
    R.collect(req, cfg)
    R.collect(req, cfg)
    [row] = UF.read_runs(cfg)
    assert {k: row[k] for k in row if k != "at"} == {
        "campaign": "c1", "run_id": "001-implementer", "persona": "implementer",
        "backend": "claude", "cost_usd": 1.5, "duration_s": 12.0}


@pytest.mark.parametrize("name,text,exit_", [
    ("no-cost", result_json(None), None),
    ("zero-cost", result_json(0), None),
    ("interrupted", None, {"exit_code": -15, "killed_by": "signal"}),
    ("usage-limit", result_json(is_error=True, result="You've hit your 5-hour limit"),
     {"exit_code": 1}),
])
def test_runs_that_add_no_line(cfg, name, text, exit_):
    R.collect(finished(cfg, name, text, exit_), cfg)
    assert UF.read_runs(cfg) == []


def test_a_run_outside_a_campaign_is_keyed_by_its_folder(cfg, tmp_path):
    d = tmp_path / "scout" / "001"
    d.mkdir(parents=True)
    (d / "result.json").write_text(result_json(), encoding="utf-8")
    (d / "exit.json").write_text('{"exit_code": 0}', encoding="utf-8")
    R.collect(request(cfg, d), cfg)
    [row] = UF.read_runs(cfg)
    assert (row["campaign"], row["run_id"], row["duration_s"]) == (None, str(d), None)


def _remote(cfg):
    return types.SimpleNamespace(cfg=cfg, worker={"name": "w1"}, state={"id": "c1", "repo": {}})


def test_a_remote_done_frame_adds_one_line(cfg):
    req = request(cfg, S.runs_dir(cfg, "c1") / "001-implementer")
    frame = {"files": {"request.json": base64.b64encode(gzip.compress(b"{}")).decode()},
             "result": {"exit_code": 0, "is_error": False, "cost_usd": 2.0, "duration_s": 30}}
    for _ in range(2):
        RPS._finish(_remote(cfg), req, None, {"job_id": "j1", "read_only": True}, frame)
    assert [(r["campaign"], r["run_id"], r["cost_usd"], r["duration_s"])
            for r in UF.read_runs(cfg)] == [("c1", "001-implementer", 2.0, 30.0)]


def test_an_applied_remote_run_adds_one_line_without_a_duration(cfg):
    req = finished(cfg, "001-implementer")
    for _ in range(2):
        RPS._applied(_remote(cfg), req, None, "j1")
    assert [(r["cost_usd"], r["duration_s"]) for r in UF.read_runs(cfg)] == [(1.5, None)]


def test_a_long_file_keeps_the_newest_lines_of_each_persona(cfg, monkeypatch):
    monkeypatch.setattr(UF, "MAX_LINES", 6)
    monkeypatch.setattr(UF, "KEEP_LINES", 2)
    for i in range(5):
        line(cfg, cost=i + 1, run=f"i{i}", backend="claude")
    line(cfg, "spec_writer", run="w", backend="claude")
    R.collect(finished(cfg, "009-implementer"), cfg)
    assert [r["run_id"] for r in UF.read_runs(cfg)] == ["i4", "w", "009-implementer"]


def test_a_failing_write_is_journalled_and_leaves_the_run(cfg, monkeypatch):
    monkeypatch.setattr(UF, "_lines", lambda cfg_: 1 / 0)
    assert R.collect(finished(cfg, "001-implementer"), cfg).cost_usd == 1.5
    assert "usage_levels_failed" in journal_kinds(cfg)


# ---- estimates and rates ----------------------------------------------------------------------

def test_an_estimate_is_the_80th_percentile_from_ten_values_on(cfg):
    for i in range(1, 10):
        line(cfg, cost=i, duration=i * 10)
    line(cfg, cost=99, backend="claude")                        # another backend: not counted
    assert UF.estimate(UF.read_runs(cfg), "fake", "implementer") == (1.45, 960)
    line(cfg, cost=10, duration=100)
    assert UF.estimate(UF.read_runs(cfg), "fake", "implementer") == (8, 80)


@pytest.mark.parametrize("persona,want", [
    ("implementer", (1.45, 960)), ("spec_writer", (0.70, 180)),
    ("conflict_resolver", (0.70, 820)), ("spec_reviewer", (0.65, 180))])
def test_the_defaults(persona, want):
    assert UF.estimate([], "claude", persona) == want


def test_a_duration_the_lines_lack_keeps_its_default():
    rows = [{"backend": "b", "persona": "implementer", "cost_usd": 2.0, "duration_s": None}] * 10
    assert UF.estimate(rows, "b", "implementer") == (2.0, 960)


@pytest.mark.parametrize("window,values,want", [
    (FIVE, [], 1.2), (FIVE, [2.0] * 4, 1.2), (FIVE, [1.0, 1.1, 1.3, 1.5, 1.9], 1.5),
    (FIVE, [9.0] * 5, 2.4), (FIVE, [0.01] * 5, 0.6),
    (WEEK, [], 0.09), (WEEK, [0.1], 0.1), (WEEK, [5.0], 0.18)])
def test_the_rate(window, values, want):
    assert UF.rate({f"claude:{window}": values}, "claude", window) == pytest.approx(want)


def report(levels, percent, at, reset, closed):
    old = UV._apply(levels, "claude", {"window": FIVE, "percent": percent, "reset_at": reset,
                                       "at": at, "status": "allowed", "overage": False})
    if old is not None:
        closed.append(("claude", FIVE, old))


@pytest.mark.parametrize("last,cost,want", [(50.0, 20, [2.0]), (30.0, 10, [2.0]),
                                            (29.0, 20, []), (50.0, 9, [])])
def test_an_ended_window_leaves_an_observation(cfg, last, cost, want):
    levels, closed = {}, []
    report(levels, 20.0, 2000, 9000, closed)
    report(levels, 10.0, 1000, 9000, closed)                    # an earlier report, read late
    report(levels, last, 3000, 9000, closed)
    assert levels[f"claude:{FIVE}"]["first_percent"] == 10.0
    report(levels, 1.0, 10000, 20000, closed)
    line(cfg, cost=cost, backend="claude", at=2500)
    line(cfg, cost=500, backend="claude", at=3500)              # after its latest report
    line(cfg, cost=500, backend="fake", at=2500)
    doc = {"rates": {}}
    UF.observe(cfg, doc, closed)
    assert doc["rates"].get(f"claude:{FIVE}", []) == want


def test_only_the_newest_observations_are_kept(cfg):
    line(cfg, cost=40, backend="claude", at=1500)
    old = {"first_percent": 0, "percent": 40, "first_at": 1000, "reported_at": 2000}
    doc = {"rates": {f"claude:{FIVE}": [9.0] * 20}}
    UF.observe(cfg, doc, [("claude", FIVE, old)])
    assert doc["rates"][f"claude:{FIVE}"] == [9.0] * 19 + [1.0]


# ---- the fit ----------------------------------------------------------------------------------
# an implementer is expected to take 1.45 * 1.2 = 1.74 points of the 5-hour limit

def admit(cfg, cid="c1", ids=(), now=None, gate=None, s=None):
    gate = gate or PG.Gate(cfg, list(ids), now)
    return gate, gate.admit(campaign(cid), s or step())


@pytest.mark.parametrize("percent,fits", [(97.26, True), (97.27, False)])
def test_a_step_starts_at_99_percent_at_most(cfg, percent, fits):
    level(cfg, percent)
    gate, got = admit(cfg)
    assert (got is not None) is fits
    assert (gate.holds.get("c1") or {}).get("held_by") == (None if fits else "usage_forecast")


def test_either_window_holds(cfg):
    level(cfg, 10)
    level(cfg, 98.9, WEEK)                                      # 1.45 * 0.09 = 0.13 points
    gate, got = admit(cfg)
    assert got is None
    assert gate.holds["c1"] == {"held_by": "usage_forecast", "backend": "fake", "window": WEEK}


@pytest.mark.parametrize("left,fits", [(480, True), (959, False)])
def test_use_after_a_near_reset_does_not_count(cfg, left, fits):
    level(cfg, 98, left=left)                                   # half of 1.74 fits, all not
    assert (admit(cfg)[1] is not None) is fits


def test_a_window_past_its_reset_starts_from_zero(cfg):
    level(cfg, 100, left=-5)
    assert admit(cfg)[1] is not None


def test_live_runs_count_spec_reviews_included(cfg, monkeypatch):
    level(cfg, 96)                                              # 96 + 1.74 fits alone
    now = time.time()
    monkeypatch.setattr(PG, "live_runs", lambda *a: [("x", "001", "spec_reviewer", now),
                                                     ("y", "001", "implementer", now)])
    monkeypatch.setattr(UF.Fit, "_run_backend", lambda self, *a: "fake")
    assert admit(cfg)[1] is None
    monkeypatch.setattr(UF.Fit, "_run_backend", lambda self, *a: "claude")     # other backend
    assert admit(cfg)[1] is not None


def test_the_live_listing_reads_ledgers_and_the_run_folder_backend(cfg):
    level(cfg, 96, backend="claude")
    level(cfg, 10)
    S.append_event(cfg, "x", "run.start", {
        "persona": "implementer", "run_id": "001-implementer", "model": "m", "effort": "low",
        "max_budget_usd": 1.0, "timeout_s": 60, "permission_mode": "", "prompt_sha256": "0"})
    d = S.runs_dir(cfg, "x") / "001-implementer"
    d.mkdir(parents=True)
    (d / "request.json").write_text('{"backend": "claude"}', encoding="utf-8")
    assert [r[:3] for r in PG.live_runs(cfg, ["x"])] == [("x", "001-implementer", "implementer")]
    fit = UF.Fit(cfg, ["x"], time.time())
    fit._load()
    assert [r[0] for r in fit.live] == ["claude"]


def test_admitted_steps_count_until_given_back(cfg):
    level(cfg, 96)
    gate, first = admit(cfg, "c1")
    assert first is not None
    assert admit(cfg, "c2", gate=gate)[1] is None
    gate.release_admit_charge("c1")                             # it will not run after all
    assert admit(cfg, "c2", gate=gate)[1] is not None


def test_a_later_smaller_step_starts_when_an_earlier_one_is_held(cfg):
    level(cfg, 98)                                              # 0.78 fits, 1.74 does not
    gate, big = admit(cfg, "c1")
    _, small = admit(cfg, "c2", gate=gate, s=step("triager", "triage"))
    assert big is None and small is not None


@pytest.mark.parametrize("cap", [None, 5])
def test_a_fan_out_is_trimmed_in_profile_order(cfg, cap):
    if cap:
        cfg["agentic"]["workers"] = {"max_personas": cap}
    level(cfg, 97)                                              # two of 0.78 fit
    s = Q.Step("review", persona=R1, personas=(R1, R2, R3))
    gate, got = admit(cfg, s=s)
    assert (got.personas, got.held, got.held_why) == ((R1, R2), (R3,), "usage_forecast")
    assert gate.holds["c1"]["waiting"] == [R3]
    assert gate.taken == (2 if cap else 0)


def test_the_cap_and_the_forecast_trim_together(cfg):
    cfg["agentic"]["workers"] = {"max_personas": 2}
    level(cfg, 98)
    s = Q.Step("review", persona=R1, personas=(R1, R2, R3))
    gate, got = admit(cfg, s=s)
    assert (got.personas, got.held, got.held_why) == ((R1,), (R2, R3), "usage_forecast")
    assert gate.taken == 1


def test_the_spec_review_is_held_by_the_same_rule(cfg):
    level(cfg, 98.5)
    gate = PG.Gate(cfg, [])
    assert gate.usage_holds(campaign("c1")) is True
    assert gate.holds["c1"]["held_by"] == "usage_forecast"
    level(cfg, 90)
    assert PG.Gate(cfg, []).usage_holds(campaign("c1")) is False


@pytest.mark.parametrize("off", ["overage", "disabled", "no_level", "other_backend"])
def test_nothing_is_held_when_off(cfg, off):
    if off == "overage":
        level(cfg, 99, overage=False)
        level(cfg, 99, WEEK, overage=True)
    elif off == "disabled":
        cfg["agentic"]["usage_hold"] = False
        level(cfg, 99)
    elif off == "other_backend":
        level(cfg, 99, backend="claude")
    assert admit(cfg)[1] is not None
    assert PG.Gate(cfg, []).usage_holds(campaign("c1")) is False


def test_a_window_without_a_rate_or_a_number_is_left_out(cfg):
    """SPEC-0899 also keeps windows such as Cursor's `rate_limit`: they hold nothing, and do
    not stop the other windows from holding."""
    level(cfg, 100, "rate_limit")
    assert admit(cfg)[1] is not None
    level(cfg, None, "primary")
    level(cfg, 99)
    gate, got = admit(cfg)
    assert got is None and gate.holds["c1"]["window"] == FIVE
    line(cfg, cost=40, backend="claude", at=1500)
    old = {"first_percent": 0, "percent": 40, "first_at": 1000, "reported_at": 2000}
    doc = {"rates": {}}
    UF.observe(cfg, doc, [("claude", "rate_limit", old), ("claude", FIVE, old)])
    assert doc["rates"] == {f"claude:{FIVE}": [1.0]}


def test_the_config_key(cfg):
    assert UF.hold_on(cfg) and UF.hold_on({})
    for good in (True, False):
        Q.validate_runner_cfg({"agentic": {"usage_hold": good}})
    for bad in ("false", 0, None):
        with pytest.raises(ValueError, match="usage_hold"):
            Q.validate_runner_cfg({"agentic": {"usage_hold": bad}})
        assert UF.hold_on({"agentic": {"usage_hold": bad}})


def test_a_failing_forecast_holds_nothing(cfg, monkeypatch):
    level(cfg, 99)
    monkeypatch.setattr(UF.Fit, "_load", lambda self: 1 / 0)
    assert admit(cfg)[1] is not None
    assert "usage_levels_failed" in journal_kinds(cfg)


@pytest.mark.parametrize("case,starts_", [
    ("stale", 1), ("fresh", 0), ("five_hour_too", 0), ("live", 0)])
def test_the_probe(cfg, monkeypatch, case, starts_):
    level(cfg, 99, WEEK, age=0 if case == "fresh" else 3700, left=90 * HOUR)
    level(cfg, 99 if case == "five_hour_too" else 10)
    if case == "live":
        monkeypatch.setattr(PG, "live_runs",
                            lambda *a: [("x", "001", "implementer", time.time())])
        monkeypatch.setattr(UF.Fit, "_run_backend", lambda self, *a: "fake")
    gate = PG.Gate(cfg, [])
    got = [admit(cfg, c, gate=gate)[1] for c in ("c1", "c2", "c3")]
    assert sum(g is not None for g in got) == starts_


# ---- holds, periods and words -----------------------------------------------------------------

def periods(cfg):
    return UV.load(cfg)["holds"]


def held_tick(cfg, now, *cids):
    gate = PG.Gate(cfg, [], now)
    for cid in cids:
        admit(cfg, cid, gate=gate)
    gate.flush()


def test_one_period_per_stretch_of_holding(cfg):
    now = time.time()
    level(cfg, 99)
    held_tick(cfg, now, "c1")
    held_tick(cfg, now + 20, "c1", "c2")
    [p] = periods(cfg)
    assert (p["backend"], p["window"], p["held"], p["campaigns"], p["end"]) \
        == ("fake", FIVE, 2, ["c1", "c2"], None)
    held_tick(cfg, now + 40)                                    # a tick with no hold at all
    assert periods(cfg)[0]["end"] == PG._iso(now + 40)
    held_tick(cfg, now + 60, "c2")
    assert [(q["held"], q["end"]) for q in periods(cfg)][1:] == [(1, None)]


def test_only_the_newest_periods_are_kept(cfg, monkeypatch):
    monkeypatch.setattr(UF, "KEEP_PERIODS", 2)
    now = time.time()
    for i in range(3):
        UF.note_holds(cfg, {("fake", FIVE): {"c1"}}, now + i * 20)
        UF.note_holds(cfg, {}, now + i * 20 + 10)
    assert [p["start"] for p in periods(cfg)] == [PG._iso(now + 20), PG._iso(now + 40)]


def advice(cfg, now):
    [entry] = UV.view(cfg, dt.datetime.fromtimestamp(now).astimezone())
    return entry["advice"]


def test_the_view_says_how_many_steps_are_held_while_a_period_is_current(cfg):
    now = time.time()
    level(cfg, 99, now=now)
    assert advice(cfg, now) is None
    held_tick(cfg, now, "c1")
    assert advice(cfg, now).startswith("1 step held: not expected to fit under the 5-hour "
                                       "limit, which resets ")
    held_tick(cfg, now + 20, "c1", "c2")
    words = advice(cfg, now + 20)
    assert words.startswith("2 steps held:")
    assert words.endswith("More slots would not start the held steps sooner.")
    # a runner that stopped while holding
    assert advice(cfg, now + 20 + PG.HOLDS_FRESH_S + 1) is None
    later = now + 20 + PG.HOLDS_FRESH_S + 100
    held_tick(cfg, later, "c1")
    old, new = periods(cfg)
    assert (old["end"], new["start"], new["end"]) == (PG._iso(now + 20), PG._iso(later), None)


def test_queue_list_says_it(cfg, monkeypatch):
    level(cfg, 99)
    held_tick(cfg, time.time(), "c1")
    text = run_cli(cfg, monkeypatch, ["queue", "list"]).output
    assert "1 step held: not expected to fit" in text
    doc = json.loads(run_cli(cfg, monkeypatch, ["queue", "list", "--json"]).output)
    assert "1 step held" in json.dumps(doc)


def test_held_by(cfg):
    level(cfg, 99)
    held_tick(cfg, time.time(), "c1")
    assert PG.held_by(cfg, {"id": "c1"}) == "usage_forecast"


# ---- the tick ---------------------------------------------------------------------------------

@pytest.mark.parametrize("priorities,first", [((3, 1), "c-new"), ((3, 3), "c-old")])
def test_the_tick_gives_the_room_to_the_earlier_campaign(e2e, monkeypatch, priorities, first):
    cfg, cid, repo, runner = e2e({})
    base = S.read_state(cfg, cid)
    base.update(state="IMPLEMENTING", slot=True)
    base.pop("base_update", None)
    S.write_state(cfg, cid, {**base, "state": "ABANDONED"})
    for name, created, prio in (("c-old", "2026-01-01T00:00:00+00:00", priorities[0]),
                                ("c-new", "2026-02-01T00:00:00+00:00", priorities[1])):
        S.campaign_dir(cfg, name).mkdir(parents=True)
        S.write_state(cfg, name, {**base, "id": name, "created_at": created, "priority": prio})
    level(cfg, 97)                                              # room for one implementer
    asked = []
    monkeypatch.setattr(Q, "plan_step", lambda st, *a, **k: step())
    monkeypatch.setattr(Q, "_prepare_run",
                        lambda ctx, st, *a, **k: (asked.append(st["id"]), None, 0.0))
    monkeypatch.setattr(Q, "_submit", lambda *a: None)
    Q.tick(cfg, pool=Q.StepPool(), runner=runner)
    assert asked == [first]
    [held] = {"c-old", "c-new"} - {first}
    st = S.read_state(cfg, held)
    assert PG.held_by(cfg, st) == "usage_forecast"              # the detectors skip it
    assert [(e["cause"], e["detail"]) for e in S.read_ledger(cfg, held, types=["wait"])] \
        == [("usage_limit", "fake")]
    assert periods(cfg)[0]["campaigns"] == [held]
    assert WT.in_force(S.read_ledger(cfg, held))["cause"] == "usage_limit"


def test_the_park_judge_is_held(world):
    world.park()
    level(world.cfg, 99)
    runner = world.tick(Runner())
    assert not runner.requests and not world.events("run.start")
    level(world.cfg, 10)
    assert world.tick(Runner()).requests


def test_a_held_reviewer_runs_later_without_a_retry(e2e):
    cfg, cid, repo, runner = e2e({"implementer": [impl_done()], A: [review_entry("pass")],
                                  B: [b_entry("pass")]})
    for _ in range(8):
        Q.tick(cfg, runner=runner)
        if S.read_state(cfg, cid)["state"] == "REVIEWING":
            break
    level(cfg, 98)                                              # one reviewer of 0.78 fits
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert starts(cfg, cid) == ["001-implementer", f"002-{A}", f"003-{B}"]
    notes = [e["text"] for e in S.read_ledger(cfg, cid, types=["note"])]
    assert f"usage limit: {B} wait for room under the usage limit" in notes
    assert not st["counters"].get("review_retries_by_persona")


def test_an_adopted_fan_out_keeps_what_its_run_start_records(e2e):
    cfg, cid, repo, runner = e2e({})
    ctx, st = Q._Ctx(cfg), S.read_state(cfg, cid)
    assert Q._adopted_held(ctx, st, (A,), {"held": [B]}) == (B,)
    assert Q._adopted_held(ctx, st, (A,), {}) == ()                     # no record, no cap
    cfg["agentic"]["workers"] = {"max_personas": 1}
    assert Q._adopted_held(Q._Ctx(cfg), st, (A,), {"held": []}) == ()   # nothing was held
    assert Q._adopted_held(Q._Ctx(cfg), st, (A,), {}) == (B,)           # a run.start from before

@pytest.mark.parametrize("read", ["note_run", "follow"])
def test_a_window_ending_in_a_stream_teaches_the_rate(cfg, tmp_path, read):
    line(cfg, cost=20, backend="claude", at=NOW - 500)
    d = run_dir(tmp_path, event(NOW - 1000, seven=0.10, reset7=NOW + 10),
                event(NOW - 100, seven=0.30, reset7=NOW + 10),
                event(NOW - 50, seven=0.01, reset7=NOW + 9000))
    if read == "note_run":
        UV.note_run(cfg, d)
    else:
        UV.follow(cfg, [d])
    assert UV.load(cfg)["rates"] == {f"claude:{WEEK}": [1.0]}


def test_the_listing_has_spec_reviews_the_cap_does_not_count(cfg):
    S.append_event(cfg, "x", "run.start", {
        "persona": "spec_reviewer", "run_id": "001-spec_reviewer", "model": "m", "effort": "low",
        "max_budget_usd": 1.0, "timeout_s": 60, "permission_mode": "", "prompt_sha256": "0"})
    assert [r[2] for r in PG.live_runs(cfg, ["x"])] == ["spec_reviewer"]
    assert PG.live_persona_runs(cfg, ["x"]) == 0


def test_a_live_run_without_a_request_file_uses_the_configured_backend(cfg, monkeypatch):
    S.campaign_dir(cfg, "x").mkdir(parents=True)
    S.write_state(cfg, "x", campaign("x"))
    fit = UF.Fit(cfg, [], NOW)
    assert fit._run_backend("x", "001-implementer", "implementer") == "fake"
    assert fit._run_backend("gone", "001-implementer", "implementer") == "claude"


@pytest.mark.parametrize("ran,share", [(None, 100 / 960), (0, 100 / 960), (760, 0.5),
                                       (5000, 1.0)])
def test_the_share_of_a_run_before_the_reset(cfg, ran, share):
    fit = UF.Fit(cfg, [], NOW)
    fit.rows, fit.rates = [], {}
    rec = {"reset_at": NOW + 100}
    assert fit._points("claude", FIVE, rec, "implementer", ran) == pytest.approx(1.74 * share)


def test_a_fan_out_with_no_room_is_held_whole(cfg):
    level(cfg, 99)
    gate, got = admit(cfg, s=Q.Step("review", persona=R1, personas=(R1, R2)))
    assert got is None
    assert gate.holds["c1"]["waiting"] == [R1, R2]


def test_a_step_held_before_prepare_gives_its_points_back(cfg, monkeypatch):
    level(cfg, 96)
    gate, _ = admit(cfg, "c1")
    monkeypatch.setattr(PG.Gate, "backend_fault", lambda self, *a, **k: "down")
    assert Q._hold_local_backend_before_prepare(gate, campaign("c1"), "implementer", step())
    assert gate._fit_arg.admitted == {}


@pytest.mark.parametrize("stopped_by", ["precheck", "backend"])
def test_a_spec_review_that_will_not_run_gives_its_room_back(e2e, monkeypatch, stopped_by):
    cfg, cid, repo, runner = e2e({})
    base = {**S.read_state(cfg, cid), "state": "IMPLEMENTING", "slot": True}
    base.pop("base_update", None)
    S.write_state(cfg, cid, {**base, "state": "ABANDONED"})
    for name, created in (("c-old", "2026-01-01T00:00:00+00:00"),
                          ("c-new", "2026-02-01T00:00:00+00:00")):
        S.campaign_dir(cfg, name).mkdir(parents=True)
        S.write_state(cfg, name, {**base, "id": name, "created_at": created})
    level(cfg, 98)                                  # one spec review, or one triager, fits
    asked = []
    monkeypatch.setattr(Q, "plan_step", lambda st, *a, **k: (
        step("spec_reviewer", "spec_review") if st["id"] == "c-old"
        else step("triager", "triage")))
    if stopped_by == "precheck":
        monkeypatch.setattr(Q, "_spec_review_precheck", lambda *a: object())
        monkeypatch.setattr(Q, "_apply", lambda *a: {})
    else:
        monkeypatch.setattr(Q, "_spec_review_precheck", lambda *a: None)
        monkeypatch.setattr(PG.Gate, "backend_fault", lambda self, state, personas, **k: (
            "down" if personas == ("spec_reviewer",) else None))
    monkeypatch.setattr(Q, "_prepare_run",
                        lambda ctx, st, *a, **k: (asked.append(st["id"]), None, 0.0))
    monkeypatch.setattr(Q, "_submit", lambda *a: None)
    Q.tick(cfg, pool=Q.StepPool(), runner=runner)
    assert asked == ["c-new"]


def test_bad_and_cut_lines_are_skipped_and_the_next_line_starts_anew(cfg):
    UF.runs_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    UF.runs_path(cfg).write_text('not json\n[1]\n{"backend": "claude"}\n{"cut', encoding="utf-8")
    assert UF.read_runs(cfg) == []
    R.collect(finished(cfg, "001-implementer"), cfg)
    assert [r["run_id"] for r in UF.read_runs(cfg)] == ["001-implementer"]


def test_concurrent_collects_of_one_run_add_one_line(cfg):
    req = finished(cfg, "001-implementer")
    result = R.collect(req)                                     # no cfg: nothing recorded
    assert UF.read_runs(cfg) == []
    threads = [threading.Thread(target=UF.note_run, args=(cfg, req, result)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        join(t)
    assert len(UF.read_runs(cfg)) == 1


def test_a_window_from_before_first_percent_leaves_no_observation(cfg):
    line(cfg, cost=40, backend="claude", at=1500)
    old = {"percent": 90, "first_at": 1000, "reported_at": 2000}
    doc = {"rates": {}}
    UF.observe(cfg, doc, [("claude", FIVE, old)])
    assert doc["rates"] == {} and "usage_levels_failed" not in journal_kinds(cfg)


@pytest.mark.parametrize("call", ["observe", "note_holds"])
def test_a_failing_observation_or_period_write_is_journalled(cfg, monkeypatch, call):
    if call == "observe":
        monkeypatch.setattr(UF, "read_runs", lambda cfg_: 1 / 0)
        UF.observe(cfg, {"rates": {}}, [("claude", FIVE, {})])
    else:
        monkeypatch.setattr(UV, "_save", lambda *a: 1 / 0)
        UF.note_holds(cfg, {("claude", FIVE): {"c1"}}, NOW)
    assert "usage_levels_failed" in journal_kinds(cfg)


@pytest.mark.parametrize("priorities,first", [((3, 1), "c-new"), ((3, 3), "c-old")])
def test_the_earlier_park_judge_is_asked_first(e2e, monkeypatch, priorities, first):
    cfg, cid, repo, runner = e2e({})
    base = S.read_state(cfg, cid)
    base.pop("base_update", None)
    S.write_state(cfg, cid, {**base, "state": "ABANDONED"})
    park = {"reason": "spec_status", "resume_to": "CLOSING", "detail": "x"}
    for name, created, prio in (("c-old", "2026-01-01T00:00:00+00:00", priorities[0]),
                                ("c-new", "2026-02-01T00:00:00+00:00", priorities[1])):
        S.campaign_dir(cfg, name).mkdir(parents=True)
        S.write_state(cfg, name, {**base, "id": name, "state": "PARKED", "park": park,
                                  "created_at": created, "priority": prio})
    level(cfg, 98)                                              # room for one judge
    asked = []
    monkeypatch.setattr(PJ, "due", lambda *a: "spec_status")
    monkeypatch.setattr(PJ, "new_record", lambda *a: {})
    monkeypatch.setattr(Q, "_prepare_run",
                        lambda ctx, st, *a, **k: (asked.append(st["id"]), None, 0.0))
    monkeypatch.setattr(Q, "_submit", lambda *a: None)
    Q.tick(cfg, pool=Q.StepPool(), runner=runner)
    assert asked == [first]


@pytest.mark.parametrize("last,want", [(20.0, [0.5]), (19.9, [])])
def test_the_weekly_rise_an_observation_needs(cfg, last, want):
    line(cfg, cost=20, backend="claude", at=1500)
    old = {"first_percent": 10.0, "percent": last, "first_at": 1000, "reported_at": 2000}
    doc = {"rates": {}}
    UF.observe(cfg, doc, [("claude", WEEK, old)])
    assert doc["rates"].get(f"claude:{WEEK}", []) == want


def test_the_slot_reservations_of_reviewers_the_forecast_held_are_released(cfg, monkeypatch):
    released = []
    monkeypatch.setattr(PG.Gate, "release_campaign_reservations",
                        lambda self, cid, personas=(): released.append((cid, tuple(personas))))
    level(cfg, 97)
    admit(cfg, s=Q.Step("review", persona=R1, personas=(R1, R2, R3)))
    assert released == [("c1", (R3,))]
