"""SPEC-0872: held-up time names a usage limit as its own cause."""
import datetime as dt
import json
from types import SimpleNamespace

import pytest

from nightwright.agentic import backend_preflight as BP
from nightwright.agentic import cli_campaign as CCA
from nightwright.agentic import forecast as FC
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.fast

BASE = dt.datetime(2026, 12, 25, 12, 0).astimezone()
NOW_M = 600


def at(m):
    return BASE + dt.timedelta(minutes=m)


def ts(m):
    return at(m).isoformat(timespec="seconds")


def ev(m, type_, **kw):
    return {"ts": ts(m), "type": type_, **kw}


def move(m, frm, to, reason="x"):
    return ev(m, "transition", **{"from": frm, "to": to, "reason": reason})


def wait(m, cause, detail=None):
    return ev(m, "wait", cause=cause, detail=detail)


def state(st, **kw):
    return {"id": "c", "kind": "implement", "state": st, "created_at": ts(0),
            "updated_at": ts(NOW_M), "project": "P", "spec": {"id": "SPEC-0001"}, **kw}


def period(start=10, end=50, backend="claude", reset=None):
    return WT.Period(at(start), at(end), backend, at(reset) if reset is not None else None)


def segs(st, ledger, now=60, runs=(), periods=(period(),), backends={"claude"}, **evidence):
    fallback = backends if callable(backends) else lambda _state: set(backends)
    return WT.segments(st, ledger, list(runs), WT.Evidence(
        periods=tuple(periods), backends=fallback, **evidence), at(now))


def brief(out):
    mins = lambda t: int((t - BASE).total_seconds() // 60)
    return [(mins(s["start"]), mins(s["end"]), s["cause"], s["detail"]) for s in out
            if s["kind"] == "wait"]


def run(m, backend="claude", took=5):
    return {"persona": "implementer", "started_at": ts(m), "duration_s": took * 60,
            "status": "ok", "backend": backend}


def implementing(*ledger):
    return [move(0, "QUEUED", "IMPLEMENTING"), *ledger]


# ---- the causes ------------------------------------------------------------------------------

def test_causes_and_old_details():
    assert WT.CAUSES["usage_limit"] == "usage limit"
    assert WT.CAUSES["between_steps"] == "between steps"
    assert WT.CAUSES["not_recorded"] == "not recorded"
    for old in ("between_steps", "not_recorded"):
        assert WT.normalize("other", old) == (old, None)
        got = segs(state("IMPLEMENTING"), implementing(wait(0, "other", old)), periods=())
        assert brief(got) == [(0, 60, old, None)]
    assert WT.normalize("other", "runner_not_running") == ("other", "runner_not_running")


# ---- the rule --------------------------------------------------------------------------------

@pytest.mark.parametrize("cause, detail", [
    ("campaign_slot", None), ("between_steps", None), ("not_recorded", None),
    ("other", "rate_limited"), ("other", "persona_cap"),
    ("other", "between_steps"), ("other", "not_recorded")])
def test_each_replaced_cause_is_the_limit_inside_the_period(cause, detail):
    got = segs(state("IMPLEMENTING"), implementing(wait(0, cause, detail)))
    before = WT.normalize(cause, detail)
    assert brief(got) == [(0, 10, *before), (10, 50, "usage_limit", "claude"), (50, 60, *before)]


@pytest.mark.parametrize("cause, detail", [
    ("runner_restart", "draining"), ("dependency", "x"), ("temp_space", None),
    ("other", "merge_pile"), ("other", "runner_not_running"), ("parked", "cost_cap"),
    ("merge_held", "red_base"), ("gate_slot", "exclusive"), ("other", "backend_unavailable")])
def test_each_kept_cause_stays(cause, detail):
    got = segs(state("IMPLEMENTING"), implementing(wait(0, cause, detail)))
    assert brief(got) == [(0, 60, cause, detail)]


@pytest.mark.parametrize("kw", [
    {"backends": {"cursor"}},                                    # another backend
    {"periods": ()},                                             # no limit
    {"periods": WT.limit_periods([{"backend": "claude", "kind": "model", "start": ts(10),
                                   "until": ts(50), "end": None}])},
])
def test_no_change_outside_the_limit(kw):
    got = segs(state("IMPLEMENTING"), implementing(wait(0, "campaign_slot")), **kw)
    assert brief(got) == [(0, 60, "campaign_slot", None)]


@pytest.mark.parametrize("name", ["GATING", "CLOSING"])
def test_a_step_that_is_no_agent_run_is_not_limited(name):
    ledger = [move(0, "QUEUED", name), wait(0, "campaign_slot")]
    assert brief(segs(state(name), ledger)) == [(0, 60, "campaign_slot", None)]


def test_an_open_closing_with_a_conflict_to_resolve_is_limited():
    ledger = [move(0, "REVIEWING", "CLOSING")]
    got = segs(state("CLOSING", closing={"resolve": True}), ledger)
    assert (10, 50, "usage_limit", "claude") in brief(got)


def test_a_past_closing_counts_only_with_a_run_later_in_it():
    ledger = [move(0, "REVIEWING", "CLOSING"), move(55, "CLOSING", "IMPLEMENTING")]
    st = state("IMPLEMENTING", closing={"resolve": True})
    assert (10, 50, "usage_limit", "claude") not in brief(segs(st, ledger, periods=(period(),)))
    got = segs(st, ledger, runs=[run(52)])
    assert (10, 50, "usage_limit", "claude") in brief(got)


def test_queued_and_waiting_take_the_runs_of_the_next_visit():
    for first in ("QUEUED", "WAITING"):
        ledger = [move(0, "X", first), move(30, first, "IMPLEMENTING")]
        got = segs(state("IMPLEMENTING"), ledger, runs=[run(31)], backends={"cursor"})
        assert (10, 31, "usage_limit", "claude") in brief(got), first
        got = segs(state("IMPLEMENTING"), ledger, runs=[run(31, "cursor")])
        assert not [s for s in brief(got) if s[2] == "usage_limit" and s[0] < 30], first


def test_runs_that_name_no_backend_use_the_configured_one():
    ledger = implementing()
    got = segs(state("IMPLEMENTING"), ledger, runs=[run(55, backend=None)])
    assert (10, 50, "usage_limit", "claude") in brief(got)
    got = segs(state("IMPLEMENTING"), ledger, runs=[run(55, backend=None)], backends={"cursor"})
    assert not [s for s in brief(got) if s[2] == "usage_limit"]


def test_an_open_waiting_uses_the_state_it_resumes_to():
    seen = []
    ledger = [move(0, "IMPLEMENTING", "WAITING")]
    st = state("WAITING", waiting={"resume_to": "REVIEWING"})
    got = segs(st, ledger, backends=lambda s: seen.append(WT.step_state(s)) or {"claude"})
    assert seen and set(seen) == {"REVIEWING"}
    assert (10, 50, "usage_limit", "claude") in brief(got)
    st = state("WAITING", waiting={"resume_to": "GATING"})
    assert brief(segs(st, ledger)) == [(0, 60, "campaign_slot", None)]


def test_of_two_periods_the_one_ending_last_names_the_backend():
    both = (period(10, 40, "claude"), period(10, 50, "cursor"))
    got = segs(state("IMPLEMENTING"), implementing(), periods=both,
               backends={"claude", "cursor"})
    assert (10, 50, "usage_limit", "cursor") in brief(got)


def test_a_recorded_usage_limit_wait_is_kept():
    ledger = implementing(wait(0, "usage_limit", "claude"))
    assert brief(segs(state("IMPLEMENTING"), ledger, periods=())) == [
        (0, 60, "usage_limit", "claude")]


def test_periods_skip_model_limits_and_use_until_while_open():
    records = [{"backend": "claude", "kind": "weekly", "start": ts(0), "until": ts(9),
                "end": None, "reset_at": ts(8)},
               {"backend": "cursor", "kind": "unknown", "start": ts(0), "until": ts(9),
                "end": ts(5)},
               {"backend": "claude", "kind": "model", "start": ts(0), "until": ts(9)},
               {"backend": "claude", "kind": "weekly", "start": "bad", "until": ts(9)}]
    got = WT.limit_periods(records)
    assert got == (WT.Period(at(0), at(9), "claude", at(8)), WT.Period(at(0), at(5), "cursor", None))
    assert WT.holding_period(got, at(5)).backend == "claude"           # the end is not inside
    assert WT.holding_period(got, at(9)) is None
    assert WT.holding_period(got, at(1), set()) is None


# ---- personas and backends -------------------------------------------------------------------

@pytest.mark.parametrize("st, personas", [
    ("SPEC_WRITING", ("spec_writer",)), ("SPEC_REVIEW", ("spec_reviewer",)),
    ("IMPLEMENTING", ("implementer",)), ("TRIAGING", ("gate_triager",)),
    ("REVIEWING", ("conformance_reviewer", "adversarial_reviewer")), ("DIVERGENCE_TRIAGE", ("divergence_triager",)),
    ("GATING", ()), ("CLOSING", ()), ("PARKED", ()), ("OPENING", ("implementer",)),
    ("QUEUED", ("implementer",))])
def test_step_personas(st, personas):
    profile = {"reviewers": ["conformance_reviewer", "adversarial_reviewer"]}
    assert WT.step_personas(state(st), profile) == personas


def test_step_personas_of_conflicts_missing_specs_and_resumes():
    assert WT.step_personas(state("CLOSING", closing={"resolve": True}), {}) == (
        "conflict_resolver",)
    assert WT.step_personas(state("QUEUED", kind="idea", spec={}), {}) == ("spec_writer",)
    assert WT.step_personas(state("WAITING", waiting={"resume_to": "SPEC_REVIEW"}), {}) == (
        "spec_reviewer",)
    assert WT.step_personas(state("QUEUED", kind="merge"), {}) == ()


def test_any_of_several_backends_and_a_spawn_that_raises(monkeypatch):
    from nightwright.agentic import profiles as PR
    monkeypatch.setattr(PR, "resolve_profile", lambda *a, **k: {
        "reviewers": ["conformance_reviewer", "adversarial_reviewer", "test_reviewer"]})

    def spawn(cfg, st, persona):
        if persona == "test_reviewer":
            raise ValueError("no")
        return {"conformance_reviewer": "cursor", "adversarial_reviewer": "claude"}[persona], []
    monkeypatch.setattr(BP, "spawn_backend", spawn)
    got = WT.next_backends({}, state("REVIEWING"))
    assert got == {"cursor", "claude"}
    assert WT.holding_period((period(),), at(20), got).backend == "claude"

    monkeypatch.setattr(BP, "spawn_backend", lambda *a: (_ for _ in ()).throw(RuntimeError()))
    assert WT.next_backends({}, state("REVIEWING")) == set()

    monkeypatch.setattr(PR, "resolve_profile", lambda *a, **k: (_ for _ in ()).throw(ValueError()))
    assert WT.next_backends({}, state("IMPLEMENTING")) == set()      # no profile: not limited


# ---- splitting, the cache, totals ------------------------------------------------------------

def test_a_wait_is_split_at_the_period_bounds():
    got = segs(state("IMPLEMENTING"), implementing(wait(0, "campaign_slot")),
               periods=(period(10, 20), period(30, 40)))
    assert [s[:2] for s in brief(got)] == [(0, 10), (10, 20), (20, 30), (30, 40), (40, 60)]


def test_totals_split_the_limit_by_backend():
    got = segs(state("IMPLEMENTING"), implementing(wait(0, "campaign_slot")),
               periods=(period(10, 20), period(30, 40, "cursor")), backends={"claude", "cursor"})
    total = WT.totals(got)
    assert total["causes"]["usage_limit"] == 1200
    assert total["limits"] == {"claude": 600, "cursor": 600}
    assert WT._sum([total, total])["limits"] == {"claude": 1200, "cursor": 1200}


def test_a_closed_campaigns_cached_segments_follow_the_periods(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data"), "cache_dir": str(tmp_path / "cache")}
    d = S.campaign_dir(cfg, "c")
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps(state("MERGED", updated_at=ts(60))))
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        move(0, "QUEUED", "IMPLEMENTING"), wait(0, "campaign_slot"),
        move(60, "IMPLEMENTING", "MERGED")]))

    def causes():
        evidence = WT.load_evidence(cfg, [])
        evidence.backends = lambda _s: {"claude"}
        return [s["cause"] for s in WT._campaign_segments(cfg, "c", evidence, at(90))[1]]

    assert causes() == ["campaign_slot"]
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"id": "p", "backend": "claude", "kind": "weekly", "start": ts(10), "until": ts(20),
           "end": None}
    path.write_text(json.dumps(rec) + "\n")
    assert causes() == ["campaign_slot", "usage_limit", "campaign_slot"]
    first = WT.load_periods(cfg)
    assert WT.load_periods(cfg) is first                     # read again only on a change
    path.write_text(json.dumps(rec) + "\n" + json.dumps(rec) + "\n")
    assert WT.load_periods(cfg) is first                     # equal: the same object


# ---- words -----------------------------------------------------------------------------------

def test_limit_label_with_and_without_a_reset():
    now = BASE.replace(hour=13, minute=0)
    today = now.replace(hour=16, minute=20)
    held = lambda reset, end=300: (WT.Period(now - dt.timedelta(hours=1),
                                             now + dt.timedelta(minutes=end), "claude", reset),)
    assert WT.limit_label("claude", held(today), now) == "usage limit (claude), until 4:20 pm"
    later = today + dt.timedelta(days=2)
    assert WT.limit_label("claude", held(later), now) == \
        f"usage limit (claude), until {later:%a} 4:20 pm"
    midnight = now.replace(hour=0, minute=5) + dt.timedelta(days=1)
    assert WT.limit_label("claude", held(midnight), now).endswith("12:05 am")
    for periods in (held(None), held(now - dt.timedelta(minutes=1)), ()):
        assert WT.limit_label("claude", periods, now) == "usage limit (claude)"
    assert WT.limit_label("cursor", held(today), now) == "usage limit (cursor)"
    two = held(today, 100) + held(today + dt.timedelta(hours=1), 200)   # the one ending last
    assert WT.limit_label("claude", two, now).endswith("until 5:20 pm")


def test_report_rows_and_forecast_name_the_limit(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    now = dt.datetime.now().astimezone().replace(microsecond=0)
    stamp = lambda s: (now + dt.timedelta(seconds=s)).isoformat()
    d = S.campaign_dir(cfg, "c")
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps(state("IMPLEMENTING", created_at=stamp(-3600))))
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"ts": stamp(-3600), "type": "transition", "from": "QUEUED", "to": "IMPLEMENTING"},
        {"ts": stamp(-3600), "type": "wait", "cause": "usage_limit", "detail": "claude"}]))
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "p", "backend": "claude", "kind": "weekly",
                                "start": stamp(-1800), "until": stamp(7200), "end": None,
                                "reset_at": stamp(7200)}) + "\n")
    label = WT.limit_label("claude", WT.load_periods(cfg), now)
    assert ", until " in label
    doc = WT.campaign_report(cfg, "c", now=now)
    assert doc["current"]["label"] == label and doc["limit_labels"] == {"claude": label}
    assert doc["totals"]["limits"]["claude"] > 0
    project = WT.project_report(cfg, "P", now=now)
    assert project["limit_labels"] == {"claude": label}
    row = WT.row_fields(cfg, "c", WT.load_evidence(cfg), now)
    assert row["wait_now"]["label"] == label
    today = WT.today(cfg, WT.load_evidence(cfg), now)
    assert today["limit_labels"] == {"claude": label}
    assert today["projects"][0]["limits"]["claude"] > 0
    line = FC.text_lines({"campaigns": [{
        "campaign": "c", "state": "IMPLEMENTING", "current": doc["current"],
        "forecast": {"no_time": {"text": "x"}, "main_red": False}, "project": "P"}]})[0]
    assert f"waiting: {label}" in line


def test_print_waits_ranks_one_line_per_limited_backend(monkeypatch):
    said = []
    monkeypatch.setattr(CCA, "console", SimpleNamespace(
        print=lambda text, **kw: said.append(str(text))))
    causes = dict.fromkeys(WT.CAUSES, 0)
    causes.update(usage_limit=900, campaign_slot=600)
    total = {"work_s": 0, "wait_s": 1500, "causes": causes,
             "limits": {"claude": 800, "cursor": 100}}
    label = "usage limit (claude), until 4:20 pm"
    seg = {"kind": "wait", "cause": "usage_limit", "detail": "claude"}
    CCA.print_waits({"campaign": "c", "totals": total, "gaps": [], "limit_labels": {
        "claude": label}, "current": {"label": label, "cause": "usage_limit", "detail": "claude"},
        "segments": [{**seg, "start": "A", "end": "B"}, {**seg, "start": "B", "end": "C"}]})
    assert said[1:] == [f"  {label}: 13m 20s", "  no free campaign slot: 10m 00s",
                        "  usage limit (cursor): 1m 40s", "A  B  usage limit (claude)",
                        f"B  C  {label}"]
    said.clear()
    CCA.print_waits({"project": "P", "totals": total, "gaps": [], "limit_labels": {},
                     "campaigns": [{"campaign": "c", "state": "X", "totals": total}]})
    assert said[-1].endswith("mostly usage limit (claude) 13m 20s")

    current = {"label": label, "cause": "usage_limit", "detail": "claude"}
    for clipped in ({"until": "B", "segments": [{**seg, "start": "A", "end": "B"}]},
                    {"segments": [{**seg, "detail": "cursor", "start": "A", "end": "B"}]}):
        said.clear()                  # an older segment never carries the current wait's label
        CCA.print_waits({"campaign": "c", "totals": total, "gaps": [], "current": current,
                         "limit_labels": {"claude": label}, **clipped})
        assert said[-1] == f"A  B  usage limit ({clipped['segments'][0]['detail']})"


# ---- a day with a limit (AC9) ----------------------------------------------------------------

def test_other_is_under_five_percent_of_held_up_time_on_a_day_with_a_limit():
    """Recorded `rate_limited`, `between_steps`, `not_recorded` and `persona_cap` waits inside
    a limit; held-up time is all waiting except `parked` and `dependency`."""
    ledger = [move(0, "QUEUED", "IMPLEMENTING"),
              wait(0, "other", "rate_limited"), wait(100, "other", "between_steps"),
              wait(200, "other", "not_recorded"), wait(300, "other", "persona_cap"),
              wait(400, "other", "temp_pressure"), wait(405, "campaign_slot"),
              move(500, "IMPLEMENTING", "PARKED"), move(600, "PARKED", "IMPLEMENTING")]
    before = WT.totals(segs(state("IMPLEMENTING"), ledger, now=600, periods=()))
    after = WT.totals(segs(state("IMPLEMENTING"), ledger, now=600, periods=(period(0, 500),)))

    def share(total):
        held = sum(v for c, v in total["causes"].items() if c not in ("parked", "dependency"))
        return total["causes"]["other"] / held

    assert share(before) > 0.2                 # the fixture holds the `other` waits
    assert share(after) < 0.05


# ---- reading the files -----------------------------------------------------------------------

def test_a_run_record_names_its_backend_through_the_cached_read(tmp_path, monkeypatch):
    """The run's `backend` reaches `segments` through `_read` and `_campaign_segments`."""
    cfg = {"data_dir": str(tmp_path / "data"), "cache_dir": str(tmp_path / "cache")}
    monkeypatch.setattr(WT, "next_backends", lambda cfg, st: {"claude"})
    d = S.campaign_dir(cfg, "c")
    run_dir = d / "runs" / "001-implementer"
    run_dir.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps(state("MERGED", updated_at=ts(60))))
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        move(0, "QUEUED", "IMPLEMENTING"),
        ev(40, "run.start", persona="implementer", run_id="001-implementer"),
        ev(45, "run.end", run_id="001-implementer"), move(60, "IMPLEMENTING", "MERGED")]))
    (run_dir / "run.json").write_text(json.dumps({
        "persona": "implementer", "started_at": ts(40), "duration_s": 300,
        "backend": "cursor"}))
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "p", "backend": "claude", "kind": "weekly",
                                "start": ts(0), "until": ts(30), "end": None}) + "\n")

    for doc in (WT.campaign_report(cfg, "c", now=at(90))["totals"],
                WT.totals(WT._campaign_segments(cfg, "c", WT.load_evidence(cfg), at(90))[1])):
        assert doc["limits"] == {}                   # its run was on cursor, not limited
    (run_dir / "run.json").write_text(json.dumps({
        "persona": "implementer", "started_at": ts(40), "duration_s": 300}))
    assert WT.campaign_report(cfg, "c", now=at(90))["totals"]["limits"] == {"claude": 1800}


def test_an_unreadable_limit_record_is_a_gap_not_an_error(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data")}

    def broken(cfg):
        raise ValueError("boom")
    monkeypatch.setattr(WT, "load_periods", broken)
    evidence = WT.load_evidence(cfg, [])
    assert "usage limits: ValueError: boom" in evidence.gaps and evidence.periods == ()


def test_no_periods_file_is_no_limit(tmp_path):
    assert WT.load_periods({"data_dir": str(tmp_path / "data")}) == ()
