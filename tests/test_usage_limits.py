"""SPEC-0867: the kept record of every usage limit (`agentic/usage_limits.py`)."""
import datetime as dt
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from nightwright.agentic import events as EV
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import store
from nightwright.agentic import usage_limits as UL

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
T0 = dt.datetime(2026, 12, 10, 10, 0).astimezone().timestamp()
CID = "SPEC-0900-20261210-aaaa"
FIVE = "You've hit your 5-hour limit ∙ resets 11:20am"
OPUS = "You've hit your Opus limit · resets 3pm"


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {}, "outbox_targets": {}, "specs_dir": str(tmp_path)}


def _iso(t):
    return PG._iso(t)


def _at(hour, minute=0):
    return dt.datetime(2026, 12, 10, hour, minute).astimezone().timestamp()


def _result(cfg, run_id, message="done", *, started=T0, took=10, is_error=True, campaign=CID,
            backend="claude", model="opus", obj=None, **kw):
    """A finished run with its run folder, as the runners leave it."""
    run_dir = store.runs_dir(cfg, campaign) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(json.dumps(
        {"backend": backend, "model": model, "started_at": _iso(started), "duration_s": took}))
    (run_dir / "result.json").write_text(json.dumps(
        {"type": "result", "result": message, "is_error": is_error, **(obj or {})}))
    return R.RunResult(exit_code=1 if is_error else 0, timed_out=False, interrupted=False,
                       duration_s=took, is_error=is_error, cost_usd=0.0, result_text=message,
                       raw_path=run_dir / "result.json", **kw)


def _cut(cfg, run_id, message=FIVE, *, at=T0, **kw):
    res = _result(cfg, run_id, message, started=at - 10, **kw)
    PG.note_usage(cfg, at, res)
    return res


def _ok(cfg, run_id, started, **kw):
    res = _result(cfg, run_id, started=started, is_error=False, **kw)
    UL.note_run(cfg, res, campaign=CID, now=started + 10)
    return res


def _events(cfg, *types):
    return EV.read_since(cfg, 0, types=list(types or ("usage_limit_started",
                                                      "usage_limit_ended")))


def _journal(cfg):
    return [r["kind"] for r in Q.read_journal(cfg)]


# ---- cuts and periods -------------------------------------------------------------------------

def test_an_account_cut_opens_one_period(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer")
    [p] = UL.read_periods(cfg)
    assert (p["backend"], p["kind"], p["model"], p["source"]) == \
        ("claude", "five_hour", None, "live")
    assert p["reset_at"] == _iso(_at(11, 20))                   # no margin, no cap
    assert p["until"] == _iso(_at(11, 20) + PG.RESET_MARGIN_S)  # the pause taken
    assert (p["start"], p["end"], p["resumed_at"]) == (_iso(T0), None, None)
    assert p["cut_runs"] == [{"campaign": CID, "run": "001-implementer"}]


def test_a_reset_past_the_pause_cap_is_still_recorded(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", f"Claude AI usage limit reached|{int(T0) + 90000}")
    [p] = UL.read_periods(cfg)
    assert p["reset_at"] == _iso(int(T0) + 90000)
    assert p["until"] == _iso(T0 + PG.USAGE_PAUSE_S)


def test_a_cut_extends_within_30_minutes_and_opens_a_new_period_later(tmp_path):
    cfg = _cfg(tmp_path)
    msg = "You've hit your session limit"                       # names no reset
    _cut(cfg, "001-implementer", msg, at=T0)
    edge = T0 + PG.USAGE_PAUSE_S + UL.EXTEND_S
    _cut(cfg, "002-implementer", msg, at=edge)
    [p] = UL.read_periods(cfg)
    assert [r["run"] for r in p["cut_runs"]] == ["001-implementer", "002-implementer"]
    assert p["until"] == _iso(edge + PG.USAGE_PAUSE_S) and p["reset_at"] is None
    late = edge + PG.USAGE_PAUSE_S + UL.EXTEND_S + 1
    _cut(cfg, "003-implementer", msg, at=late)
    first, second = UL.read_periods(cfg)
    assert first["end"] == first["until"] and second["end"] is None
    assert second["start"] == _iso(late) and first["id"] != second["id"]
    assert [e["type"] for e in _events(cfg)] == \
        ["usage_limit_started", "usage_limit_ended", "usage_limit_started"]


def test_a_cut_after_a_resume_opens_a_new_period(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You've hit your session limit")
    _ok(cfg, "002-implementer", T0 + 60)
    _cut(cfg, "003-implementer", "You've hit your session limit", at=T0 + 300)
    assert [len(p["cut_runs"]) for p in UL.read_periods(cfg)] == [1, 1]


def test_a_run_noted_twice_counts_once(tmp_path):
    cfg = _cfg(tmp_path)
    res = _cut(cfg, "001-implementer")
    assert Q._usage_paused(cfg, res) is True
    PG.note_usage(cfg, T0 + 5000, res)                          # even long afterwards
    [p] = UL.read_periods(cfg)
    assert len(p["cut_runs"]) == 1
    assert [e["type"] for e in _events(cfg)] == ["usage_limit_started"]


def test_the_queue_note_and_given_identity(tmp_path):
    cfg = _cfg(tmp_path)
    res = _result(cfg, "001-implementer", FIVE)
    Q._note_rate_limit(SimpleNamespace(cfg=cfg), {"id": CID}, res, T0, "implementer")
    other = _result(cfg, "check-7", FIVE)
    PG.note_usage(cfg, result=other, campaign="SPEC-0901-x", run="check-7")
    runs = [r for p in UL.read_periods(cfg) for r in p["cut_runs"]]
    assert runs == [{"campaign": CID, "run": "001-implementer"},
                    {"campaign": "SPEC-0901-x", "run": "check-7"}]


def test_a_pause_with_no_run_records_nothing(tmp_path):
    cfg = _cfg(tmp_path)
    PG.note_usage(cfg, T0)
    assert PG.usage_until(cfg, T0) is not None
    assert not UL.periods_path(cfg).exists()


# ---- kinds and models -------------------------------------------------------------------------

@pytest.mark.parametrize("message,backend,kind,obj", [
    ("5-hour limit reached ∙ resets 3am", "claude", "five_hour", None),
    ("You've hit your session limit", "claude", "five_hour", None),
    ("You've hit your weekly limit · resets 3am", "claude", "weekly", None),
    ("You're out of usage", "cursor", "credits", None),
    ("", "cursor", "credits", {"cost_error": "feature_unavailable"}),
    ("You've hit your usage limit", "cursor", "unknown", None),
    ("You've hit your usage limit", "pi", "unknown", None),
])
def test_kinds_and_backends(tmp_path, message, backend, kind, obj):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", message, backend=backend, obj=obj)
    [p] = UL.read_periods(cfg)
    assert (p["backend"], p["kind"]) == (backend, kind)


@pytest.mark.parametrize("message,backend", [("You've hit your weekly limit", "claude"),
                                             ("You're out of usage", "cursor")])
def test_backend_of_a_run_without_a_record_is_read_from_the_wording(tmp_path, message, backend):
    cfg = _cfg(tmp_path)
    res = _result(cfg, "001-implementer", message)
    (res.raw_path.parent / "run.json").unlink()
    PG.note_usage(cfg, T0, res)
    assert UL.read_periods(cfg)[0]["backend"] == backend


@pytest.mark.parametrize("message,until,persona", [
    (OPUS, _at(15), "implementer"), (OPUS, _at(15), "spec_reviewer"),
    ("Opus weekly limit reached", T0 + PG.USAGE_PAUSE_S, "implementer")])
def test_a_models_limit_is_recorded_and_starts_no_pause(tmp_path, message, until, persona):
    cfg = _cfg(tmp_path)
    res = _result(cfg, "001-implementer", message, started=T0 - 10)
    assert Q._usage_paused(cfg, res) is False
    Q._note_rate_limit(SimpleNamespace(cfg=cfg), {"id": CID}, res, T0 - 10, persona)
    [p] = UL.read_periods(cfg)
    assert (p["kind"], p["model"], p["backend"]) == ("model", "opus", "claude")
    assert p["until"] == _iso(until)
    assert not PG.usage_path(cfg).exists()


@pytest.mark.parametrize("message", ["API Error: 429 sonnet rate limit", "it broke",
                                     "I read about the opus limit\nand then failed"])
def test_other_failures_are_no_models_limit(tmp_path, message):
    cfg = _cfg(tmp_path)
    UL.note_run(cfg, _result(cfg, "001-implementer", message))
    assert UL.read_periods(cfg) == []


# ---- resume and close -------------------------------------------------------------------------

def test_the_first_successful_run_afterwards_sets_resumed_at(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer")
    _ok(cfg, "002-implementer", T0 - 60)                        # started before the cut
    _ok(cfg, "003-implementer", T0 + 60, backend="cursor")      # another backend
    assert UL.read_periods(cfg)[0]["resumed_at"] is None
    _ok(cfg, "004-implementer", T0 + 600)
    _ok(cfg, "005-implementer", T0 + 900)
    [p] = UL.read_periods(cfg)
    assert p["resumed_at"] == _iso(T0 + 600) == p["end"]        # earlier than `until`
    assert [e["type"] for e in _events(cfg)] == ["usage_limit_started", "usage_limit_ended"]


def test_a_models_period_resumes_only_on_that_model(tmp_path):
    cfg = _cfg(tmp_path)
    UL.note_run(cfg, _result(cfg, "001-implementer", OPUS, started=T0 - 10), now=T0)
    _ok(cfg, "002-implementer", T0 + 60, model="sonnet")
    assert UL.read_periods(cfg)[0]["end"] is None
    _ok(cfg, "003-implementer", T0 + 120, model="claude-opus-5")
    assert UL.read_periods(cfg)[0]["resumed_at"] == _iso(T0 + 120)


def test_a_period_no_run_closes_ends_at_until_and_a_later_success_fills_resumed_at(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You've hit your session limit")
    until = T0 + PG.USAGE_PAUSE_S
    UL.tick(cfg, now=until + UL.EXTEND_S)
    assert UL.read_periods(cfg)[0]["end"] is None
    UL.tick(cfg, now=until + UL.EXTEND_S + 1)
    UL.tick(cfg, now=until + UL.EXTEND_S + 60)
    [p] = UL.read_periods(cfg)
    assert p["end"] == _iso(until) and p["resumed_at"] is None
    later = until + 3 * 3600
    _ok(cfg, "002-implementer", later)
    [p] = UL.read_periods(cfg)
    assert p["resumed_at"] == _iso(later) and p["end"] == _iso(until)
    assert p["recovery"][-1]["what"] == "work_resumed"
    [ended] = _events(cfg, "usage_limit_ended")
    assert ended["data"]["resumed_at"] is None


def test_a_spec_review_resumes(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer")
    wt = tmp_path / "wt"
    wt.mkdir()
    for args in (["init", "-q", "-b", "nw/x"], ["-c", "user.name=t", "-c", "user.email=t@t",
                                                 "commit", "-q", "--allow-empty", "-m", "i"]):
        subprocess.run(["git", "-C", str(wt), *args], check=True)
    ok = _result(cfg, "002-spec_reviewer", started=T0 + 60, is_error=False)
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event(),
                          runner=SimpleNamespace(run=lambda req, **kw: ok))
    req = SimpleNamespace(persona="spec_reviewer", run_dir=ok.raw_path.parent,
                          resume_session=None)
    state = {"id": CID, "state": "SPEC_REVIEW", "spec": {"rel_path": "s.md"},
             "repo": {"worktree": str(wt), "branch": "nw/x"}}
    res = Q._do_spec_review(ctx, state, Q.Step("spec_review", persona="spec_reviewer"),
                            "002-spec_reviewer", req, 1.0)
    assert res.error is None
    assert UL.read_periods(cfg)[0]["resumed_at"] == _iso(T0 + 60)


def test_a_spec_review_by_hand_resumes(tmp_path, monkeypatch):
    from test_spec_review_cwd import _review, _setup
    repo, cfg, spy = _setup(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    now = time.time()
    UL.note_cut(cfg, campaign=CID, run="001-implementer",
                backend=os.environ.get("NW_AGENTIC_RUNNER") or R.resolve_runner(cfg),
                kind="unknown", model=None, at=now - 100, reset=None, until=now + 800, now=now)
    r = _review(cfg, monkeypatch, "SPEC-0001", "--json")
    assert r.exit_code == 0, r.output
    assert UL.read_periods(cfg)[0]["resumed_at"] is not None


@pytest.mark.parametrize("change", [{"interrupted": True}, {"exit_code": 1}])
def test_an_unsuccessful_run_resumes_nothing(tmp_path, change):
    from dataclasses import replace
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer")
    res = _result(cfg, "002-implementer", started=T0 + 60, is_error=False)
    UL.note_run(cfg, replace(res, **change))
    assert UL.read_periods(cfg)[0]["end"] is None


# ---- events and recovery ----------------------------------------------------------------------

def test_events_once_per_period_with_runs_cut_and_recovery(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    _cut(cfg, "001-implementer")
    _cut(cfg, "002-implementer", at=T0 + 60)
    _campaign(cfg, "SPEC-0901-20261210-bbbb")                   # not cut
    for by, when, cid in (("conductor", T0 + 300, CID), ("human", T0 + 320, CID),
                          ("queue", T0 + 330, CID),
                          ("human", T0 + 310, "SPEC-0901-20261210-bbbb"),
                          ("queue", T0 - 300, CID)):
        store.append_event(cfg, cid, "resume", {"to": "IMPLEMENTING", "note": None,
                                                "cap_usd": None, "loops_reset": False,
                                                "ts": _iso(when)}, by=by)
    rows = [("start", T0 - 900, None), ("stop", T0 + 100, "signal"), ("start", T0 + 120, None),
            ("stop", T0 + 200, "code_changed"), ("start", T0 + 210, None),
            ("crash", T0 + 400, None), ("start", T0 + 420, None),
            ("start", T0 + 500, None)]                          # after a silent death
    monkeypatch.setattr(Q, "read_journal", lambda cfg, **kw: [
        {"kind": k, "ts": _iso(t), "reason": r} for k, t, r in rows])
    _ok(cfg, "003-implementer", T0 + 600)
    UL.tick(cfg, now=T0 + 90000)
    [started] = _events(cfg, "usage_limit_started")
    assert started["data"] == {"backend": "claude", "kind": "five_hour", "model": None,
                               "reset_at": _iso(_at(11, 20)),
                               "until": _iso(_at(11, 20) + PG.RESET_MARGIN_S)}
    [ended] = _events(cfg, "usage_limit_ended")
    data = ended["data"]
    assert data["runs_cut"] == 2 and data["end"] == data["resumed_at"] == _iso(T0 + 600)
    assert data["start"] == _iso(T0)
    assert [(r["by"], r["what"], r["ts"]) for r in data["recovery"]] == [
        ("runner", "restarted", _iso(T0 + 120)), ("conductor", "resumed", _iso(T0 + 300)),
        ("human", "resumed", _iso(T0 + 320)), ("runner", "resumed", _iso(T0 + 330)),
        ("runner", "restarted", _iso(T0 + 420)), ("runner", "restarted", _iso(T0 + 500)),
        ("runner", "work_resumed", _iso(T0 + 600))]
    assert UL.read_periods(cfg)[0]["recovery"] == data["recovery"]


# ---- failures ---------------------------------------------------------------------------------

def test_a_failure_while_recording_changes_nothing_else(tmp_path, monkeypatch):
    plain, broken = _cfg(tmp_path / "a"), _cfg(tmp_path / "b")
    PG.note_usage(plain, T0, _result(plain, "001-implementer", FIVE))

    def boom(*a, **kw):
        raise OSError("disk full")
    res = _result(broken, "001-implementer", FIVE)
    monkeypatch.setattr(UL, "_append", boom)
    PG.note_usage(broken, T0, res)
    assert PG.usage_path(broken).read_text() == PG.usage_path(plain).read_text()
    Q._note_rate_limit(SimpleNamespace(cfg=broken), {"id": CID},
                       _result(broken, "002-implementer", OPUS), T0, "implementer")
    assert _journal(broken).count("usage_limit_record_failed") >= 2
    monkeypatch.setattr(UL, "_backfill_locked", boom)
    UL.tick(broken, now=T0)
    assert _journal(broken)[-1] == "usage_limit_record_failed"


def test_a_failed_backfill_leaves_no_file_and_the_next_tick_tries_again(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)

    def boom(*a, **kw):
        raise OSError("unreadable")
    with monkeypatch.context() as m:
        m.setattr(UL, "_old_waits", boom)
        UL.tick(cfg, now=T0)
    assert not UL.periods_path(cfg).exists()
    assert _journal(cfg) == ["usage_limit_record_failed"]
    UL.tick(cfg, now=T0)
    assert UL.periods_path(cfg).exists()


def test_a_failing_recovery_or_event_still_closes_the_period(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)

    def boom(*a, **kw):
        raise OSError("no")
    monkeypatch.setattr(EV, "append", boom)
    _cut(cfg, "001-implementer")
    monkeypatch.setattr(UL, "recovery", boom)
    _ok(cfg, "002-implementer", T0 + 60)
    [p] = UL.read_periods(cfg)
    assert p["end"] == _iso(T0 + 60) and p["recovery"] == []
    assert _journal(cfg).count("usage_limit_record_failed") == 3   # two events, one recovery


def test_damaged_lines_and_runs_that_say_nothing_are_skipped(tmp_path):
    cfg = _cfg(tmp_path)
    assert UL.read_periods(cfg) == []
    _cut(cfg, "001-implementer")
    with open(UL.periods_path(cfg), "a") as f:
        f.write('{torn\n[1]\n{"no": "id"}\n')
    assert len(UL.read_periods(cfg)) == 1
    from dataclasses import replace
    model = _result(cfg, "002-implementer", OPUS)
    UL.note_run(cfg, replace(model, timed_out=True))
    UL.note_run(cfg, replace(model, raw_path=None))
    UL.note_run(cfg, None)
    PG.note_usage(cfg, T0, replace(model, raw_path=None))
    ok = _result(cfg, "003-implementer", started=T0 + 60, is_error=False)
    (ok.raw_path.parent / "run.json").write_text("{}")           # names no backend
    UL.note_run(cfg, ok, started=T0 + 60)
    [p] = UL.read_periods(cfg)
    assert len(p["cut_runs"]) == 1 and p["end"] is None
    assert not _journal(cfg)


def test_a_record_is_not_glued_to_a_torn_last_line(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You've hit your session limit")
    with open(UL.periods_path(cfg), "a") as f:
        f.write('{torn')
    _cut(cfg, "002-implementer", "You've hit your session limit", at=T0 + 60)
    assert len(UL.read_periods(cfg)[0]["cut_runs"]) == 2


@pytest.mark.parametrize("via", ["tick", "resume", "cut"])
def test_a_closed_periods_event_is_appended_when_a_later_write_fails(tmp_path, monkeypatch, via):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You've hit your session limit")
    _cut(cfg, "002-implementer", "You've hit your weekly limit")
    real, written = UL._append, []

    def second_fails(cfg, period):
        written.append(period)
        if len(written) == 2:
            raise OSError("disk full")
        real(cfg, period)
    monkeypatch.setattr(UL, "_append", second_fails)
    if via == "tick":
        UL.tick(cfg, now=T0 + 90000)
    elif via == "resume":
        _ok(cfg, "003-implementer", T0 + 60)
    else:           # the stale period is closed, then the new one cannot be written
        _cut(cfg, "003-implementer", "You've hit your session limit", at=T0 + 90000)
    assert len(_events(cfg, "usage_limit_ended")) == 1
    assert "usage_limit_record_failed" in _journal(cfg)


def test_a_run_of_no_campaign_and_a_cut_under_a_later_pause(tmp_path):
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", f"Claude AI usage limit reached|{int(T0) + 7200}")
    run_dir = store.agentic_dir(cfg) / "spec-reviews" / "r1"
    run_dir.mkdir(parents=True)
    res = R.RunResult(exit_code=1, timed_out=False, interrupted=False, duration_s=1,
                      is_error=True, cost_usd=None, result_text="You're out of usage",
                      raw_path=run_dir / "result.json")
    PG.note_usage(cfg, T0 + 10, res)                            # the pause already ends later
    second = UL.read_periods(cfg)[1]
    assert second["cut_runs"] == [{"campaign": None, "run": "r1"}]
    assert second["until"] == _iso(T0 + 10 + PG.USAGE_PAUSE_S)


def test_concurrent_cuts_share_one_period(tmp_path):
    cfg = _cfg(tmp_path)
    runs = [_result(cfg, f"{n:03d}-implementer", FIVE, started=T0 - 10) for n in range(8)]
    threads = [threading.Thread(target=PG.note_usage, args=(cfg, T0, r)) for r in runs]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    [p] = UL.read_periods(cfg)
    assert len(p["cut_runs"]) == 8
    assert len(_events(cfg, "usage_limit_started")) == 1


def _harvest_check(cfg, tmp_path, res):
    """`postcheck.harvest` of a finished check run whose result is `res`."""
    from concurrent.futures import Future
    from nightwright.agentic import postcheck as PC
    run_dir = tmp_path / "data" / "checks" / "check-7"
    run_dir.mkdir(parents=True)
    (run_dir / "child.json").write_text("{}")
    fut = Future()
    fut.set_result(res)
    job = {"future": fut, "cid": CID, "key": "k", "run_dir": run_dir, "budget": 0.5,
           "date": "2026-12-10", "settings": {"check_usd": 5, "attempts": 3, "retry_hours": 1}}
    PC.harvest(cfg, SimpleNamespace(check=job))


def test_a_post_merge_check_run_is_recorded_under_its_campaign(tmp_path):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    _harvest_check(cfg, tmp_path, _result(cfg, "001-implementer", FIVE))
    assert UL.read_periods(cfg)[0]["cut_runs"] == [{"campaign": CID, "run": "check-7"}]


def test_a_successful_post_merge_check_resumes(tmp_path):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    _cut(cfg, "001-implementer")
    _harvest_check(cfg, tmp_path, _result(cfg, "002-check", started=T0 + 60, is_error=False))
    assert UL.read_periods(cfg)[0]["resumed_at"] == _iso(T0 + 60)


def _stub_backend(monkeypatch):
    """`select_runner` gives a runner that succeeds and writes the run record as the real ones
    do; returns the kinds asked for."""
    kinds = []

    def run(req, **kw):
        return R.write_run_record(req, R.RunResult(
            exit_code=0, timed_out=False, interrupted=False, duration_s=1.0, is_error=False,
            cost_usd=0.0, raw_path=req.run_dir / "result.json"), _iso(T0 + 60))

    def select(cfg, runner=None):
        kinds.append(runner)
        return SimpleNamespace(run=run)
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    monkeypatch.setattr(R, "select_runner", select)
    return kinds


def _resumed_cursor_run(cfg, kinds, folder):
    assert kinds == ["cursor"]
    [record] = (Path(cfg["data_dir"]) / folder).glob("*/run.json")
    assert json.loads(record.read_text())["backend"] == "cursor"
    assert UL.read_periods(cfg)[0]["resumed_at"] == _iso(T0 + 60)


def test_a_suggestion_check_names_its_backend_and_resumes(tmp_path, monkeypatch):
    from nightwright.agentic import suggest as S
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You're out of usage", backend="cursor")
    kinds = _stub_backend(monkeypatch)
    monkeypatch.setattr(S.C, "checkout", lambda cfg, base: tmp_path)
    monkeypatch.setattr(S.C, "commit_subjects", lambda base: [])
    monkeypatch.setattr(S.C, "prompt_for", lambda cand, subjects: "p")
    S.check(cfg, {"model": "haiku", "call_usd": 0.1, "daily_usd": 1.0}, "cursor",
            {"key": "k", "project": "P", "spec_id": "SPEC-0001"}, None)
    _resumed_cursor_run(cfg, kinds, S.C.RUNS)


def test_an_order_scout_call_names_its_backend_and_resumes(tmp_path, monkeypatch):
    from nightwright.agentic import ordering_scout as OS
    cfg = _cfg(tmp_path)
    _cut(cfg, "001-implementer", "You're out of usage", backend="cursor")
    kinds = _stub_backend(monkeypatch)
    OS.call(cfg, dict(OS.DEFAULTS), "cursor",
            {"project": "P", "estimate": [], "pairs": [], "prompt": "p"})
    _resumed_cursor_run(cfg, kinds, OS.RUNS)


@pytest.mark.parametrize("env,backend", [(None, "claude"), ("cursor", "cursor")])
def test_a_post_merge_check_request_names_its_backend(tmp_path, monkeypatch, env, backend):
    from nightwright.agentic import postcheck as PC
    if env:
        monkeypatch.setenv("NW_AGENTIC_RUNNER", env)
    else:
        monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    state = {"id": CID, "repo": {"root": str(tmp_path)}, "spec": {"rel_path": "s.md"},
             "close": {"merged_sha": "abc"}}
    req = PC.request(_cfg(tmp_path), state, {"key": "AC1"},
                     {"model": "m", "timeout_s": 60, "allowed_tools": []}, tmp_path / "run",
                     budget=1.0, code_sha=None)
    assert req.backend == backend


# ---- the run record ---------------------------------------------------------------------------

def _request(tmp_path, **kw):
    run_dir = tmp_path / "c" / "runs" / "001-implementer"
    run_dir.mkdir(parents=True, exist_ok=True)
    return R.RunRequest(persona="implementer", prompt="p", system_append="", cwd=tmp_path,
                        model="m", effort=None, max_budget_usd=1.0, timeout_s=60,
                        permission_mode="dontAsk", read_only=False, allowed_tools=(),
                        add_dirs=(), json_schema={}, env={}, run_dir=run_dir, **kw)


@pytest.mark.parametrize("kw,backend", [({"backend": "cursor"}, "cursor"),
                                        ({"runner": "pi"}, "pi"),
                                        ({"pi_provider": "anthropic"}, "pi"), ({}, "claude")])
def test_a_new_run_record_names_its_backend(tmp_path, kw, backend):
    R._error_result(_request(tmp_path, **kw), "x", _iso(T0), 1.0)
    rec = json.loads((tmp_path / "c" / "runs" / "001-implementer" / "run.json").read_text())
    assert rec["backend"] == backend


def test_the_backend_survives_adoption_and_a_remote_job(tmp_path):
    req = _request(tmp_path, backend="cursor")
    (req.run_dir / "request.json").write_text(json.dumps(R._request_doc(req, _iso(T0))))
    assert R.rebuild_request(req.run_dir).backend == "cursor"
    job = R.request_to_job(req, tmp_path)
    assert R.request_from_job(job, tmp_path, req.run_dir).backend == "cursor"


@pytest.mark.parametrize("host", [None, "cursor"])
def test_a_built_request_carries_the_spawn_backend(tmp_path, monkeypatch, host):
    from test_agentic_personas import _cfg as pcfg, _project_cfg, _state
    from nightwright.agentic import backend_preflight as BP
    from nightwright.agentic import personas as PS
    from nightwright.agentic import project
    from nightwright.agentic.profiles import resolve_profile
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    cfg = pcfg(tmp_path)
    if host:
        cfg.setdefault("agentic", {})["runner"] = host
    st = _state(tmp_path)
    monkeypatch.setattr(project, "project_config",
                        lambda c, p: {**_project_cfg(), "_root": str(tmp_path)})
    req = PS.build_request(cfg, resolve_profile(cfg), _project_cfg(), st, "implementer",
                           run_dir=tmp_path / "run")
    assert req.backend == (host or "claude") == BP.spawn_backend(cfg, st, "implementer")[0]


# ---- backfill ---------------------------------------------------------------------------------

def _campaign(cfg, cid=CID, state="IMPLEMENTING"):
    store.create_campaign(cfg, {"id": cid, "spec_id": "SPEC-0900", "project": "Meta-Tools",
                                "profile": "balanced", "state": state,
                                "repo": {"base": "main"}, "cost": {"total_usd": 0.0,
                                                                   "cap_usd": 10.0}})


def _failed(cfg, run_id, error, at, **data):
    EV.append(cfg, "run_failed", campaign=CID, ts=_iso(at),
              data={"persona": "implementer", "run_id": run_id, "transient": True,
                    "error": error, **data})


def _wait(cfg, at, detail="rate_limited"):
    store.append_event(cfg, CID, "wait", {"cause": "other", "detail": detail, "ts": _iso(at)})


def _history(cfg):
    _campaign(cfg)
    day = 86400
    session = "You've hit your session limit"
    _failed(cfg, "001-implementer", session, T0 - 3 * day)
    _failed(cfg, "002-implementer", session, T0 - 3 * day + 600)
    _wait(cfg, T0 - 3 * day + 700)
    _wait(cfg, T0 - 3 * day + 4000, "between_steps")            # ends the rate_limited wait
    _failed(cfg, "003-implementer", "You're out of usage", T0 - 2 * day)
    _failed(cfg, "004-implementer", OPUS, T0 - day)
    _failed(cfg, "005-implementer", "tests failed", T0 - day)
    _failed(cfg, "006-implementer", "API Error: 429 rate limit", T0 - day)
    _wait(cfg, T0 - day / 2)                                    # a short backoff alone
    _wait(cfg, T0 - day / 2 + 60, "between_steps")


def test_backfill_builds_the_past_periods_once_without_events(tmp_path):
    cfg = _cfg(tmp_path)
    _history(cfg)
    before = len(EV.read_since(cfg, 0))
    UL.tick(cfg, now=T0)
    assert len(EV.read_since(cfg, 0)) == before
    a, b, c = UL.read_periods(cfg)
    assert (a["backend"], a["kind"], [r["run"] for r in a["cut_runs"]]) == \
        ("claude", "five_hour", ["001-implementer", "002-implementer"])
    assert a["until"] == a["end"] == _iso(T0 - 3 * 86400 + 4000)    # the last wait's end
    assert (b["backend"], b["kind"]) == ("cursor", "credits")
    assert b["until"] == _iso(T0 - 2 * 86400 + PG.USAGE_PAUSE_S)
    assert (c["kind"], c["model"]) == ("model", "opus")
    assert c["reset_at"] == c["until"] == _iso(_at(15) - 86400)     # relative to the event
    assert {p["source"] for p in (a, b, c)} == {"backfill"}
    assert all(p["resumed_at"] is None for p in (a, b, c))
    _failed(cfg, "007-implementer", "You're out of usage", T0 - 100)
    UL.tick(cfg, now=T0)
    _ok(cfg, "008-implementer", T0 + 60)                        # no resume of an old period
    assert UL.read_periods(cfg) == [a, b, c]


def test_backfill_splits_limits_more_than_30_minutes_past_until(tmp_path):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    session = "You've hit your session limit"
    first = T0 - 5 * 3600
    second = first + PG.USAGE_PAUSE_S + UL.EXTEND_S             # the last moment that extends
    third = second + PG.USAGE_PAUSE_S + UL.EXTEND_S + 1
    for run, at in (("001", first), ("002", second), ("003", third)):
        _failed(cfg, f"{run}-implementer", session, at)
    UL.tick(cfg, now=T0)
    a, b = UL.read_periods(cfg)
    assert [r["run"] for r in a["cut_runs"]] == ["001-implementer", "002-implementer"]
    assert [r["run"] for r in b["cut_runs"]] == ["003-implementer"]
    assert (a["start"], a["until"]) == (_iso(first), _iso(second + PG.USAGE_PAUSE_S))
    assert (b["start"], b["until"]) == (_iso(third), _iso(third + PG.USAGE_PAUSE_S))


@pytest.mark.parametrize("state", ["MERGED", "HANDED_OFF", "ABANDONED"])
def test_backfill_reads_the_waits_of_finished_campaigns(tmp_path, state):
    cfg = _cfg(tmp_path)
    _campaign(cfg, state=state)
    _failed(cfg, "001-implementer", "You're out of usage", T0 - 86400)
    _wait(cfg, T0 - 86400 + 60)
    _wait(cfg, T0 - 86400 + 7200, "between_steps")
    UL.tick(cfg, now=T0)
    [p] = UL.read_periods(cfg)
    assert p["until"] == p["end"] == _iso(T0 - 86400 + 7200)


def test_a_closed_backfilled_period_lists_the_recovery_a_tick_would_have_seen(tmp_path):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    at = T0 - 86400
    _failed(cfg, "001-implementer", "You're out of usage", at)
    last = at + PG.USAGE_PAUSE_S + UL.EXTEND_S
    for when in (last, last + 1):
        store.append_event(cfg, CID, "resume", {"to": "IMPLEMENTING", "note": None,
                                                "cap_usd": None, "loops_reset": False,
                                                "ts": _iso(when)}, by="conductor")
    UL.tick(cfg, now=T0)
    [p] = UL.read_periods(cfg)
    assert p["recovery"] == [{"ts": _iso(last), "by": "conductor", "what": "resumed",
                              "campaign": CID}]


def test_a_backfilled_period_still_open_resumes_and_a_timeout_is_no_limit(tmp_path):
    cfg = _cfg(tmp_path)
    _campaign(cfg)
    _failed(cfg, "001-implementer", "You've hit your session limit", T0 - 100)
    _failed(cfg, "001-implementer", "You've hit your session limit", T0 - 90)     # said twice
    _failed(cfg, "002-implementer", "usage limit", T0 - 90000, timed_out=True)
    _failed(cfg, None, "usage limit", T0 - 90000)                               # names no run
    UL.tick(cfg, now=T0)
    [p] = UL.read_periods(cfg)
    assert p["cut_runs"] == [{"campaign": CID, "run": "001-implementer"}]
    assert p["end"] is None and p["until"] == _iso(T0 - 100 + PG.USAGE_PAUSE_S)
    _ok(cfg, "003-implementer", T0 + 60)
    [p] = UL.read_periods(cfg)
    assert p["end"] == p["resumed_at"] == _iso(T0 + 60)
    assert _events(cfg) == []


def test_a_live_cut_before_the_first_tick_backfills_first(tmp_path):
    cfg = _cfg(tmp_path)
    _history(cfg)
    _cut(cfg, "010-implementer")
    UL.tick(cfg, now=T0 + 1)
    assert [p["source"] for p in UL.read_periods(cfg)] == \
        ["backfill", "backfill", "backfill", "live"]


def test_the_first_queue_tick_writes_the_file_even_when_empty(tmp_path):
    cfg = _cfg(tmp_path)
    Q.tick(cfg, runner=SimpleNamespace(run=None))
    assert UL.periods_path(cfg).read_text() == ""


# ---- the map ----------------------------------------------------------------------------------

def test_the_map_holds_the_new_record():
    specs = ROOT / "docs" / "specs" / "map"
    records = yaml.safe_load((specs / "_records.yaml").read_text())
    by_name = {r["name"]: r for r in records["records"]}
    assert by_name["Usage limit"]["where"] == "usage limits file"
    assert "which backend ran it" in by_name["Agent run"]["fields"]
    assert ["Usage limit", "Agent run", "cut"] in records["links"]
    queue = yaml.safe_load((specs / "queue.yaml").read_text())
    assert "src/nightwright/agentic/usage_limits.py" in queue["owns"]
